//! What works in the chip beside its processor: the channels that carry words (DMA, 2.5 of the
//! datasheet) and the small machines that drive pins (PIO, 3).

use std::collections::VecDeque;

use crate::cpu::Stop;

/// The request that is always there.
const AT_ONCE: u32 = 0x3F;

/// The registers of a channel.
const READ: usize = 0;
const WRITE: usize = 1;
const COUNT: usize = 2;
const CONTROL: usize = 3;
/// The order in which each of its four views shows them; the last one starts the channel.
const VIEWS: [[usize; 4]; 4] = [
    [READ, WRITE, COUNT, CONTROL],
    [CONTROL, READ, WRITE, COUNT],
    [CONTROL, COUNT, READ, WRITE],
    [CONTROL, WRITE, COUNT, READ],
];

#[derive(Debug, Clone, Copy, Default)]
struct Channel {
    registers: [u32; 4], // the count is the one of the next start
    left: u32,
}

/// Something to carry: the channel, from, to, and how many bytes.
pub type Job = (usize, u32, u32, u32);

/// The channels.
#[derive(Debug, Default)]
pub struct Dma {
    channels: [Channel; 12],
    /// They are at work: what they write themselves does not start them a second time.
    pub busy: bool,
}

impl Dma {
    fn place(offset: u32) -> Option<(usize, usize, bool)> {
        let (k, view, n) = (offset / 0x40, offset / 0x10 % 4, offset / 4 % 4);
        (k < 12).then(|| (k as usize, VIEWS[view as usize][n as usize], n == 3))
    }

    /// Reads a register.
    pub fn look(&self, offset: u32) -> Option<u32> {
        let (k, which, _) = Self::place(offset)?;
        let c = &self.channels[k];
        Some(match which {
            COUNT => c.left,
            CONTROL => c.registers[CONTROL] | u32::from(c.left > 0) << 24,
            _ => c.registers[which],
        })
    }

    /// Writes a register.
    pub fn put(&mut self, offset: u32, value: u32) -> Option<()> {
        let (k, which, starts) = Self::place(offset)?;
        self.channels[k].registers[which] = value;
        if starts && value != 0 {
            self.start(k);
        }
        Some(())
    }

    fn start(&mut self, k: usize) {
        let c = &mut self.channels[k];
        if c.registers[CONTROL] & 1 != 0 && c.left == 0 {
            c.left = c.registers[COUNT];
        }
    }

    /// What can be carried now; `ready`: whether a request is there.
    pub fn next(&self, ready: impl Fn(u32) -> bool) -> Option<Job> {
        let find = |(k, c): (usize, &Channel)| {
            let control = c.registers[CONTROL];
            let request = control >> 15 & 0x3F;
            let goes = c.left > 0 && (request == AT_ONCE || ready(request));
            let size = 1 << (control >> 2 & 3);
            goes.then(|| (k, c.registers[READ], c.registers[WRITE], size))
        };
        self.channels.iter().enumerate().find_map(find)
    }

    /// It is carried.
    pub fn done(&mut self, (k, _, _, size): Job) {
        let c = &mut self.channels[k];
        let control = c.registers[CONTROL];
        for (bit, which) in [(4, READ), (5, WRITE)] {
            if control >> bit & 1 != 0 {
                c.registers[which] += size;
            }
        }
        c.left -= 1;
        let then = (control >> 11 & 15) as usize;
        if c.left == 0 && then != k {
            self.start(then);
        }
    }
}

/// A small machine.
#[derive(Debug, Default)]
struct Small {
    on: bool,
    at: usize,
    x: u32,
    y: u32,
    shifted: u32,
    words: VecDeque<u32>,
    waits: bool, // for a word
    next: u64,
    divide: u32,
    settings: u32,
    shift: u32,
    pins: u32,
}

/// A block of four of them.
#[derive(Debug, Default)]
pub struct Pio {
    steps: [u16; 32],
    machines: [Small; 4],
    /// The pins that they put high.
    pub out: u32,
    /// The pins that they drive.
    pub drives: u32,
}

/// How many words wait for a machine at most.
const ROOM: usize = 4;

/// Puts these bits on `count` pins from `base` on.
fn lay(old: u32, base: u32, count: u32, bits: u32) -> u32 {
    (0..count).fold(old, |all, n| {
        let pin = (base + n) % 32;
        all & !(1 << pin) | (bits >> n & 1) << pin
    })
}

impl Pio {
    /// Whether there is room for a word for this machine.
    pub fn room(&self, k: u32) -> bool {
        let machine = self.machines.get(k as usize);
        machine.is_some_and(Small::room)
    }

    /// The time of the next step.
    pub fn next(&self) -> Option<u64> {
        let runs = self.machines.iter().filter(|m| m.on && !m.waits);
        runs.map(|m| m.next).min()
    }

    /// Reads a register.
    pub fn look(&self, offset: u32) -> Option<u32> {
        let each = |f: &dyn Fn(&Small) -> bool| {
            let bits = self.machines.iter().enumerate();
            bits.fold(0, |all, (k, m)| all | u32::from(f(m)) << k)
        };
        Some(match offset {
            0 => each(&|m| m.on),
            4 => {
                let (none, full) = (each(&|m| m.words.is_empty()), each(&|m| !m.room()));
                none << 24 | full << 16 | 0xF << 8
            }
            0xC8..0x128 => {
                let m = &self.machines[((offset - 0xC8) / 0x18) as usize];
                match (offset - 0xC8) % 0x18 {
                    0 => m.divide,
                    4 => m.settings,
                    8 => m.shift,
                    0xC => m.at as u32,
                    0x10 => self.steps[m.at].into(),
                    _ => m.pins,
                }
            }
            _ => return None,
        })
    }

    /// Writes a register.
    pub fn put(&mut self, offset: u32, value: u32, now: u64) -> Result<(), Stop> {
        match offset {
            0 => {
                for (k, m) in self.machines.iter_mut().enumerate() {
                    let on = value >> k & 1 != 0;
                    if on && !m.on {
                        m.next = now + m.cycles();
                    }
                    m.on = on;
                }
            }
            0x10..0x20 => {
                let m = &mut self.machines[((offset - 0x10) / 4) as usize];
                if !m.room() {
                    return Err(Stop::Fault("a small machine loses a word".into()));
                }
                m.words.push_back(value);
                if std::mem::take(&mut m.waits) {
                    m.next = m.next.max(now) + m.cycles();
                }
            }
            0x48..0xC8 => self.steps[((offset - 0x48) / 4) as usize] = value as u16,
            0xC8..0x128 => {
                let k = ((offset - 0xC8) / 0x18) as usize;
                let m = &mut self.machines[k];
                match (offset - 0xC8) % 0x18 {
                    0 => m.divide = value,
                    4 => m.settings = value,
                    8 => m.shift = value,
                    0x10 => {
                        self.run(k, value as u16, false)?;
                    }
                    0x14 => m.pins = value,
                    _ => {}
                }
            }
            _ => {
                let why = format!("PIO0 is not simulated at {offset:#x}");
                return Err(Stop::Fault(why));
            }
        }
        Ok(())
    }

    /// The machines whose step comes at this time make it.
    pub fn step(&mut self, at: u64) -> Result<(), Stop> {
        for k in 0..self.machines.len() {
            let m = &self.machines[k];
            if m.on && !m.waits && m.next <= at {
                let steps = self.run(k, self.steps[m.at], true)?;
                let m = &mut self.machines[k];
                m.next += steps * m.cycles();
            }
        }
        Ok(())
    }

    /// One instruction (3.4), of its program or not; how many steps it takes. A wait that is a
    /// jump to itself is made in one go.
    fn run(&mut self, k: usize, step: u16, own: bool) -> Result<u64, Stop> {
        let m = &mut self.machines[k];
        let step = u32::from(step);
        let unknown = || Stop::Fault(format!("a small machine does not know {step:#06x}"));
        let (field, first, count) = (step >> 8 & 31, step >> 5 & 7, step & 31);
        let bits = if count == 0 { 32 } else { count };
        // The bits beside the instruction: first the pins at its side, then how long it waits.
        let side = m.field(29, 3);
        if m.settings >> 29 & 3 != 0 || side > 5 {
            return Err(unknown());
        }
        let waits = u64::from(field & ((1 << (5 - side)) - 1));
        self.out = lay(self.out, m.field(10, 5), side, field >> (5 - side));

        let (bottom, top) = (m.settings >> 7 & 31, m.settings >> 12 & 31);
        let here = m.at;
        let mut to = if here as u32 == top {
            bottom
        } else {
            (here as u32 + 1) % 32
        };
        let mut steps = 1;
        match (step >> 13, first) {
            (0b000, 0) => to = count,
            (0b000, 0b010 | 0b100) => {
                let what = if first == 0b010 { &mut m.x } else { &mut m.y };
                if own && count as usize == here && waits == 0 {
                    steps += u64::from(*what);
                    *what = 0;
                }
                if *what != 0 {
                    to = count;
                }
                *what = what.wrapping_sub(1);
            }
            (0b011, _) => {
                let left = m.shift >> 19 & 1 == 0;
                let all = u64::from(m.shifted);
                let value = if left {
                    (all << bits >> 32) as u32
                } else {
                    (all & ((1 << bits) - 1)) as u32
                };
                m.shifted = if left {
                    (all << bits) as u32
                } else {
                    (all >> bits) as u32
                };
                let (base, wide) = (m.field(0, 5), m.field(20, 6));
                match first {
                    0 => self.out = lay(self.out, base, wide, value),
                    1 => m.x = value,
                    2 => m.y = value,
                    3 => {}
                    4 => self.drives = lay(self.drives, base, wide, value),
                    _ => return Err(unknown()),
                }
            }
            (0b100, 0b101) => match m.words.pop_front() {
                Some(word) => m.shifted = word,
                None => {
                    m.waits = true;
                    return Ok(0);
                }
            },
            (0b101, _) => {
                let value = match count & 7 {
                    1 => m.x,
                    2 => m.y,
                    3 => 0,
                    7 => m.shifted,
                    _ => return Err(unknown()),
                };
                let value = match count >> 3 {
                    0 => value,
                    1 => !value,
                    2 => value.reverse_bits(),
                    _ => return Err(unknown()),
                };
                match first {
                    1 => m.x = value,
                    2 => m.y = value,
                    7 => m.shifted = value,
                    _ => return Err(unknown()),
                }
            }
            (0b111, _) => {
                let (base, wide) = (m.field(5, 5), m.field(26, 3));
                match first {
                    0 => self.out = lay(self.out, base, wide, count),
                    1 => m.x = count,
                    2 => m.y = count,
                    4 => self.drives = lay(self.drives, base, wide, count),
                    _ => return Err(unknown()),
                }
            }
            _ => return Err(unknown()),
        }
        if own || step >> 13 == 0 {
            m.at = to as usize;
        }
        Ok(steps + waits)
    }
}

impl Small {
    fn room(&self) -> bool {
        self.words.len() < ROOM
    }

    /// A part of the register that says which pins it drives.
    fn field(&self, low: u32, bits: u32) -> u32 {
        self.pins >> low & ((1 << bits) - 1)
    }

    /// The cycles of the processor in one of its steps.
    fn cycles(&self) -> u64 {
        match self.divide >> 16 {
            0 => 0x1_0000,
            n => n.into(),
        }
    }
}
