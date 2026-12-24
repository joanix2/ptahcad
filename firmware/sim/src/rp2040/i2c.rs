//! The blocks of the chip that speak on two wires (I2C, 4.3 of its datasheet), as the one who
//! calls.

use std::collections::{HashMap, VecDeque};

use crate::cpu::Stop;
use crate::plug::{CLOCK, DATA};

/// How much waits, to be said as well as to be read.
const DEPTH: usize = 16;
/// Between two looks at a wire that someone holds, in cycles: 1 µs.
const LOOKS: u64 = 125;

/// Its registers.
const CONTROL: u32 = 0x00;
const TARGET: u32 = 0x04;
const COMMAND: u32 = 0x10;
const SLOW_HIGH: u32 = 0x14;
const SLOW_LOW: u32 = 0x18;
const FAST_HIGH: u32 = 0x1C;
const FAST_LOW: u32 = 0x20;
const SEEN: u32 = 0x34;
const FEW: u32 = 0x3C;
const FORGET_ABORT: u32 = 0x54;
const FORGET_STOP: u32 = 0x60;
const ENABLE: u32 = 0x6C;
const STATUS: u32 = 0x70;
const HOLD: u32 = 0x7C;
const WHY: u32 = 0x80;
const ENABLED: u32 = 0x9C;
const SPIKES: u32 = 0xA0;

/// What it has seen.
const NOTHING_LEFT: u32 = 1 << 4;
const ABORTED: u32 = 1 << 6;
const STOPPED: u32 = 1 << 9;

/// Why it gave up: nobody has this number, a byte was not taken, someone else holds the data.
const NOBODY: u32 = 1;
const REFUSED: u32 = 1 << 3;
const LOST: u32 = 1 << 12;

/// What a command asks, beside a byte.
const READS: u32 = 1 << 8;
const STOPS: u32 = 1 << 9;
const STARTS: u32 = 1 << 10;

/// What a turn of the clock is for.
#[derive(Debug, Clone, Copy, Default, PartialEq, Eq)]
enum Turn {
    #[default]
    Bit,
    Start,
    Stop,
}

/// Where the wires are.
#[derive(Debug, Clone, Copy, Default, PartialEq, Eq)]
enum Phase {
    /// Left, both of them.
    #[default]
    Rest,
    /// The data is low, then the clock will be: everyone listens.
    Started,
    /// The clock has just fallen.
    Fell,
    /// It is low, and the data has its level.
    Low,
    /// It is left: it rises, unless someone holds it.
    Left,
    /// It is high.
    High,
    /// It is held low until there is something to do.
    Held,
    /// The data is left at the end: it rises, unless someone holds it.
    Ended,
}

/// How long things last on the wires, in cycles.
struct Times {
    /// The clock low, then high.
    low: u64,
    high: u64,
    /// The clock high around a start or an end, and before a start that no end precedes.
    edge: u64,
    again: u64,
    /// The data stays after the clock has fallen.
    hold: u64,
}

/// A block.
#[derive(Debug, Default)]
pub struct I2c {
    words: HashMap<u32, u32>,
    say: VecDeque<u32>,
    heard: VecDeque<u8>,
    seen: u32,
    why: u32,
    phase: Phase,
    turn: Turn,
    command: Option<u32>,
    heard_last: bool, // the last command was to hear, not to say
    calls: bool,      // the byte is the number of the one that is called
    byte: u8,
    bits: u32,
    taken: bool,
    /// What it holds low: the data, the clock.
    pub holds: [bool; 2],
    /// When it does something next.
    pub next: Option<u64>,
}

fn fault<T>(why: &str) -> Result<T, Stop> {
    Err(Stop::Fault(format!("an I2C block {why}")))
}

impl I2c {
    fn word(&self, at: u32) -> u32 {
        self.words.get(&at).copied().unwrap_or(0)
    }

    fn on(&self) -> bool {
        self.word(ENABLE) & 1 != 0
    }

    /// What its settings make of the wires.
    fn times(&self) -> Times {
        let slow = self.word(CONTROL) >> 1 & 3 == 1;
        let (low, high) = if slow {
            (SLOW_LOW, SLOW_HIGH)
        } else {
            (FAST_LOW, FAST_HIGH)
        };
        let (low, high) = (u64::from(self.word(low)), u64::from(self.word(high)));
        Times {
            low: low + 1,
            high: high + u64::from(self.word(SPIKES)) + 7,
            edge: high,
            again: if slow { low } else { high },
            hold: u64::from(self.word(HOLD)),
        }
    }

    /// Reads a register.
    pub fn look(&mut self, offset: u32, now: u64) -> Result<u32, Stop> {
        Ok(match offset {
            COMMAND => {
                let Some(byte) = self.heard.pop_front() else {
                    return fault("is asked for a byte that has not come");
                };
                self.wake(now);
                byte.into()
            }
            SEEN => {
                let few = self.say.len() <= self.word(FEW) as usize;
                let still = self.word(CONTROL) >> 8 & 1 != 0 && self.command.is_some();
                self.seen
                    | if few && !still && self.on() {
                        NOTHING_LEFT
                    } else {
                        0
                    }
            }
            FORGET_ABORT => {
                (self.seen, self.why) = (self.seen & !ABORTED, 0);
                0
            }
            FORGET_STOP => {
                self.seen &= !STOPPED;
                0
            }
            STATUS => {
                let works = u32::from(self.phase != Phase::Rest);
                let room = u32::from(self.say.len() < DEPTH);
                let none = u32::from(self.say.is_empty());
                let some = u32::from(!self.heard.is_empty());
                works | room << 1 | none << 2 | some << 3 | works << 5
            }
            WHY => self.why,
            ENABLED => u32::from(self.on()),
            CONTROL | TARGET | SLOW_HIGH..=FAST_LOW | FEW | ENABLE | HOLD | SPIKES => {
                self.word(offset)
            }
            _ => return fault(&format!("is not simulated at {offset:#x}")),
        })
    }

    /// Writes a register.
    pub fn put(&mut self, offset: u32, value: u32, now: u64) -> Result<(), Stop> {
        match offset {
            COMMAND if !self.on() => return fault("is told something while it is off"),
            COMMAND if self.seen & ABORTED != 0 => {} // it is lost
            COMMAND if self.say.len() == DEPTH => return fault("has no room for a command"),
            COMMAND => {
                self.say.push_back(value);
                self.wake(now);
            }
            ENABLE => {
                if value > 1 {
                    return fault("is not simulated when it gives up by itself");
                }
                if value == 0 && self.phase != Phase::Rest {
                    return fault("is switched off while it speaks");
                }
                self.words.insert(ENABLE, value);
                if value == 1 {
                    self.ready()?;
                } else {
                    self.say.clear();
                    self.heard.clear();
                }
            }
            FEW => drop(self.words.insert(FEW, value & 0xFF)),
            CONTROL | TARGET | SLOW_HIGH..=FAST_LOW | HOLD | SPIKES => {
                if self.on() {
                    return fault("is set up while it is on");
                }
                self.words.insert(offset, value);
            }
            _ => return fault(&format!("is not simulated at {offset:#x}")),
        }
        Ok(())
    }

    /// Whether its settings make sense, as it is switched on.
    fn ready(&self) -> Result<(), Stop> {
        let control = self.word(CONTROL);
        if control & 0b111_1001 != 0b110_0001 || !matches!(control >> 1 & 3, 1 | 2) {
            return fault("is not set up to call devices");
        }
        let slow = control >> 1 & 3 == 1;
        let (low, high) = if slow {
            (SLOW_LOW, SLOW_HIGH)
        } else {
            (FAST_LOW, FAST_HIGH)
        };
        let (low, high) = (self.word(low), self.word(high));
        let counts = (8..=0xFFFF).contains(&low) && (6..=65_525).contains(&high);
        if !counts || self.word(SPIKES) == 0 || !(1..=low - 2).contains(&self.word(HOLD)) {
            return fault("has times that it cannot make");
        }
        Ok(())
    }

    /// Something has changed: it looks again at what it has to do.
    fn wake(&mut self, now: u64) {
        if matches!(self.phase, Phase::Rest | Phase::Held) && self.next.is_none() {
            self.next = Some(now);
        }
    }

    /// Whether the next command goes on with the byte that has just passed.
    fn goes_on(&self) -> bool {
        let (now, then) = (self.command.unwrap_or(0), self.say.front());
        now & STOPS == 0 && then.is_some_and(|c| c & STARTS == 0 && (c ^ now) & READS == 0)
    }

    /// The level of the data for this bit; `None` when it is for the others to say.
    fn says(&self) -> Option<bool> {
        let reads = !self.calls && self.command.unwrap_or(0) & READS != 0;
        match (self.turn, self.bits) {
            (Turn::Start, _) => Some(true),
            (Turn::Stop, _) => Some(false),
            (Turn::Bit, 8) => reads.then(|| !self.goes_on()),
            (Turn::Bit, n) => (!reads).then(|| self.byte >> (7 - n) & 1 != 0),
        }
    }

    fn then(&mut self, phase: Phase, at: u64) {
        (self.phase, self.next) = (phase, Some(at));
    }

    /// Does what it has to do now; the levels of the data and of the clock.
    pub fn step(&mut self, at: u64, [data, clock]: [bool; 2]) -> Result<(), Stop> {
        let t = self.times();
        self.next = None;
        match self.phase {
            Phase::Rest if self.say.is_empty() || !self.on() => {}
            Phase::Rest if !(data && clock) => self.then(Phase::Rest, at + LOOKS),
            Phase::Rest => {
                self.command = self.say.pop_front();
                self.start(at + t.edge);
            }
            Phase::Started => self.fall(at + t.hold),
            // The answer to a byte that was heard depends on what comes next.
            Phase::Fell if self.waits() => self.phase = Phase::Held,
            Phase::Fell => {
                self.holds[DATA] = self.says() == Some(false);
                self.then(Phase::Low, at + t.low - t.hold);
            }
            Phase::Low => {
                self.holds[CLOCK] = false;
                self.then(Phase::Left, at);
            }
            Phase::Left if !clock => self.then(Phase::Left, at + LOOKS),
            Phase::Left => {
                let lasts = match self.turn {
                    Turn::Bit => t.high,
                    Turn::Start => t.again,
                    Turn::Stop => t.edge,
                };
                self.then(Phase::High, at + lasts);
                if self.turn == Turn::Bit {
                    self.sample(data);
                }
            }
            Phase::High => match self.turn {
                Turn::Bit => {
                    self.bits += 1;
                    self.fall(at + t.hold);
                }
                Turn::Start => self.start(at + t.edge),
                Turn::Stop => {
                    self.holds[DATA] = false;
                    self.then(Phase::Ended, at);
                }
            },
            Phase::Ended if !data => self.then(Phase::Ended, at + LOOKS),
            Phase::Ended => {
                self.seen |= STOPPED;
                self.then(Phase::Rest, at + t.low);
            }
            Phase::Held if self.bits == 8 => self.then(Phase::Fell, at),
            Phase::Held => self.go_on(at)?,
        }
        Ok(())
    }

    /// Whether it cannot answer yet to the byte that it has heard.
    fn waits(&self) -> bool {
        let hears = !self.calls && self.command.unwrap_or(0) & (READS | STOPS) == READS;
        self.turn == Turn::Bit && self.bits == 8 && hears && self.say.is_empty()
    }

    /// The clock is high: the data is read.
    fn sample(&mut self, data: bool) {
        match self.says() {
            Some(true) if !data && self.bits < 8 => {
                self.give_up(LOST);
                (self.holds, self.phase, self.next) = ([false; 2], Phase::Rest, None);
            }
            None if self.bits < 8 => {
                self.byte = self.byte << 1 | u8::from(data);
                if self.bits == 7 {
                    self.heard.push_back(self.byte);
                }
            }
            None => self.taken = !data,
            _ => {}
        }
    }

    fn give_up(&mut self, why: u32) {
        self.why |= why;
        self.seen |= ABORTED;
        self.say.clear();
        self.heard.clear();
        self.command = None;
    }

    /// A start: the data falls while the clock is high; the number comes next.
    fn start(&mut self, until: u64) {
        self.holds[DATA] = true;
        let reads = self.command.unwrap_or(0) & READS != 0;
        self.byte = (self.word(TARGET) as u8) << 1 | u8::from(reads);
        (self.calls, self.bits, self.turn) = (true, 0, Turn::Bit);
        self.then(Phase::Started, until);
    }

    /// The clock falls; after the answer to a byte, what comes next is chosen.
    fn fall(&mut self, until: u64) {
        self.holds[CLOCK] = true;
        self.then(Phase::Fell, until);
        if self.bits < 9 {
            return;
        }
        let command = self.command.unwrap_or(0);
        let hears = !self.calls && command & READS != 0;
        if !hears && !self.taken {
            self.give_up(if self.calls { NOBODY } else { REFUSED });
            self.turn = Turn::Stop;
            return;
        }
        self.bits = 0;
        if self.calls {
            (self.calls, self.byte) = (false, command as u8);
        } else {
            (self.command, self.heard_last) = (None, hears);
            if command & STOPS != 0 {
                self.turn = Turn::Stop;
            } else {
                self.phase = Phase::Held;
            }
        }
    }

    /// The clock is low between two bytes: the next command, once there is one.
    fn go_on(&mut self, at: u64) -> Result<(), Stop> {
        let Some(&command) = self.say.front() else {
            return Ok(());
        };
        let reads = command & READS != 0;
        if reads && self.heard.len() == DEPTH {
            if self.word(CONTROL) >> 9 & 1 == 0 {
                return fault("hears a byte that it has no room for");
            }
            return Ok(()); // the clock stays low until there is room
        }
        self.command = self.say.pop_front();
        self.byte = command as u8;
        let again = command & STARTS != 0 || reads != self.heard_last;
        self.turn = if again { Turn::Start } else { Turn::Bit };
        self.then(Phase::Fell, at);
        Ok(())
    }
}
