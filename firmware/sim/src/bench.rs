//! A board on the bench: the simulated chip, what is wired to it, and a computer at the end
//! of the cable that speaks as `message.rs` says.

use ptahcad_core::brain::Mode;
use ptahcad_core::frame::{Deframer, ON_WIRE, encode};
use ptahcad_core::message::Refusal;
use ptahcad_core::program::{At, Program, Wire};
use ptahcad_core::talk::Ended;

use crate::outside::{Pulse, Registers, Switch};
use crate::plug::Plug;
use crate::sensor::Sensor;
use crate::usb::{Computer, Trouble};
use crate::{Chip, Machine};

/// What a servo is told.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct Told {
    /// It has started.
    pub on: bool,
    /// The angle, degrees.
    pub angle: f32,
}

/// What the motion sensor says, in the frame of the robot.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct Posture {
    /// It answers.
    pub ready: bool,
    /// Turning, rad/s.
    pub gyro: [f32; 3],
    /// Where down is.
    pub down: [f32; 3],
    /// Acceleration and gravity, m/s².
    pub accel: [f32; 3],
}

/// A report of the board.
#[derive(Debug, Clone, PartialEq)]
pub struct State {
    /// Its own time, ms.
    pub ms: u32,
    /// What stopped something, until it is cleared.
    pub wrong: u32,
    /// What is wrong now.
    pub now_wrong: u32,
    /// Frames that arrived broken.
    pub lost: u16,
    /// What each group does.
    pub modes: Vec<Mode>,
    /// The outputs that the computer commands.
    pub switches: Vec<bool>,
    /// What each sensor says.
    pub inputs: Vec<bool>,
    /// The measures.
    pub measures: Vec<f32>,
    /// The motion sensor, when there is one.
    pub posture: Option<Posture>,
    /// The servos.
    pub servos: Vec<Told>,
}

/// Bytes, read one after the other.
struct Bytes<'a>(&'a [u8]);

impl Bytes<'_> {
    fn take<const N: usize>(&mut self) -> Option<[u8; N]> {
        let (head, rest) = self.0.split_first_chunk::<N>()?;
        self.0 = rest;
        Some(*head)
    }

    fn word(&mut self) -> Option<u32> {
        self.take().map(u32::from_le_bytes)
    }

    fn scaled(&mut self, per_unit: f32) -> Option<f32> {
        let raw = self.take().map(i16::from_le_bytes)?;
        Some(f32::from(raw) / per_unit)
    }

    fn vector(&mut self, per_unit: f32) -> Option<[f32; 3]> {
        Some([
            self.scaled(per_unit)?,
            self.scaled(per_unit)?,
            self.scaled(per_unit)?,
        ])
    }
}

fn mode(code: u8) -> Option<Mode> {
    let all = [
        Mode::Off,
        Mode::Open,
        Mode::Active,
        Mode::Holding,
        Mode::Fault,
    ];
    all.into_iter().find(|m| *m as u8 == code)
}

impl State {
    /// Reads a report of this board; servos on pulses only.
    fn read(board: &Program<'_>, payload: &[u8]) -> Option<Self> {
        let mut b = Bytes(payload);
        let (ms, wrong, now_wrong) = (b.word()?, b.word()?, b.word()?);
        let lost = u16::from_le_bytes(b.take()?);
        let modes = board.groups.iter().map(|_| mode(b.take::<1>()?[0]));
        let modes = modes.collect::<Option<_>>()?;
        let mut levels = |n: usize| (0..n).map(|_| Some(b.take::<1>()?[0] != 0)).collect();
        let switches: Option<Vec<bool>> = levels(board.switches.len());
        let inputs: Option<Vec<bool>> = levels(board.inputs.len());
        let (switches, inputs) = (switches?, inputs?);
        let measures = board
            .measures
            .iter()
            .map(|_| b.take().map(f32::from_le_bytes));
        let measures = measures.collect::<Option<_>>()?;
        let posture = if board.imu.is_some() {
            Some(Posture {
                ready: b.take::<1>()?[0] != 0,
                gyro: b.vector(1000.0)?,
                down: b.vector(10_000.0)?,
                accel: b.vector(200.0)?,
            })
        } else {
            None
        };
        let servos = board.servos.iter().map(|_| {
            Some(Told {
                on: b.take::<1>()?[0] != 0,
                angle: b.scaled(100.0)?,
            })
        });
        let servos = servos.collect::<Option<_>>()?;
        b.0.is_empty().then_some(Self {
            ms,
            wrong,
            now_wrong,
            lost,
            modes,
            switches,
            inputs,
            measures,
            posture,
            servos,
        })
    }
}

/// The board, the computer, and what they said.
pub struct Bench<'a, C: Chip> {
    /// The board, as its text says it.
    pub board: Program<'a>,
    /// The chip.
    pub machine: Machine<C>,
    computer: Computer,
    wire: Deframer,
    number: u8,
    /// The names that the board gives on the USB.
    pub names: Vec<String>,
    /// What it answered to `Hello`: its protocol, the lines of its text, and what is wrong.
    pub hello: Option<(u8, u16, u8, String)>,
    /// The lines of its text.
    pub lines: Vec<String>,
    /// Its reports, from the first to the last.
    pub states: Vec<State>,
    /// The commands done, or refused.
    pub done: Vec<(u8, Option<Refusal>)>,
    /// What the devices on two wires answered, by the number of the command.
    pub heard: Vec<(u8, Option<Ended>, Vec<u8>)>,
}

impl<'a, C: Chip> Bench<'a, C> {
    /// Switches the board on, all being well around it, and plugs in its cable.
    pub fn new(program: &[u8], text: &'a str) -> Result<Self, Trouble> {
        let mut board = Program::new();
        let _ = board.load(text); // the board says itself what is wrong
        let mut machine = Machine::<C>::new(program, text)?;
        // What is wired to the chip: the net of each pin is what the text says of it.
        let pin = |name: &str| machine.chip.pin(name).unwrap_or("nowhere");
        let registers = board.chains.iter().map(|c| {
            let pins = [c.data.pin, c.clock.pin, c.latch.pin].map(pin);
            Registers::new(c.name, pins, c.outputs)
        });
        let switches = board.muxes.iter().map(|m| {
            let select = m.select.iter().map(|p| pin(p.pin)).collect();
            Switch::new(pin(m.pin.pin), select)
        });
        let plugs = board.plugs.iter().map(|p| {
            let pins = [p.data.pin, p.clock.pin].map(pin);
            Plug::new(p.name, pins, p.speed, C::HZ)
        });
        let (registers, switches) = (registers.collect(), switches.collect());
        let plugs = plugs.collect();
        let sensor = board.imu.map(|i| {
            let pins = [i.select.pin, i.clock.pin, i.out.pin, i.input.pin].map(pin);
            (Sensor::default(), pins)
        });
        let outside = machine.chip.outside_mut();
        (outside.registers, outside.switches, outside.sensor) = (registers, switches, sensor);
        outside.plugs = plugs;
        for fault in &board.faults {
            let volts = if fault.well { 3.3 } else { 0.0 };
            wire(&mut machine, fault.pin.pin, Some(volts));
        }
        for k in 0..board.measures.len() {
            let volts = well(&board, k);
            wire_measure(&mut machine, &board, k, volts);
        }
        let computer = Computer::plug(&mut machine)?;
        let names = computer.names.clone();
        Ok(Self {
            board,
            machine,
            computer,
            wire: Deframer::new(),
            number: 0,
            names,
            hello: None,
            lines: Vec::new(),
            states: Vec::new(),
            done: Vec::new(),
            heard: Vec::new(),
        })
    }

    /// Plugs the cable in again, after the board has started again.
    pub fn plug(&mut self) -> Result<(), Trouble> {
        self.computer = Computer::plug(&mut self.machine)?;
        self.names.clone_from(&self.computer.names);
        self.wire = Deframer::new();
        Ok(())
    }

    /// Puts a voltage on a pin, from outside, or leaves it alone.
    pub fn wire(&mut self, pin: &str, volts: Option<f32>) {
        wire(&mut self.machine, pin, volts);
    }

    /// Puts a voltage where a measure is read.
    pub fn wire_measure(&mut self, measure: usize, volts: f32) {
        wire_measure(&mut self.machine, &self.board, measure, volts);
    }

    /// Opens the port of the computer, or closes it.
    pub fn open(&mut self, on: bool) -> Result<(), Trouble> {
        self.computer.open(&mut self.machine, on)
    }

    /// Sends these bytes as they are.
    pub fn noise(&mut self, bytes: &[u8]) {
        self.computer.send(bytes);
    }

    /// Sends a command; its number.
    pub fn say(&mut self, kind: u8, body: &[u8]) -> u8 {
        self.number = self.number.wrapping_add(1);
        let payload = [&[kind, self.number], body].concat();
        let mut out = [0; ON_WIRE];
        let n = encode(&payload, &mut out).expect("a short command");
        self.computer.send(&out[..n]);
        self.number
    }

    /// Asks for angles, in `over` ms.
    pub fn goals(&mut self, over: u16, goals: &[(usize, f32)]) -> u8 {
        let mut body = over.to_le_bytes().to_vec();
        for &(k, angle) in goals {
            body.push(k as u8);
            body.extend(((angle * 100.0).round() as i16).to_le_bytes());
        }
        self.say(2, &body)
    }

    /// Lets it run for this long, ms, and reads what it says.
    pub fn run(&mut self, ms: u32) -> Result<(), Trouble> {
        self.computer.run(&mut self.machine, ms * 1000)?;
        for b in std::mem::take(&mut self.computer.heard) {
            let Some(payload) = self.wire.push(b).map(<[u8]>::to_vec) else {
                continue;
            };
            let (kind, number, body) = (payload[0], payload[1], &payload[2..]);
            match kind {
                0x81 => {
                    let why = String::from_utf8_lossy(&body[4..]).into_owned();
                    let lines = u16::from_le_bytes([body[1], body[2]]);
                    self.hello = Some((body[0], lines, body[3], why));
                }
                0x82 => self.lines.push(String::from_utf8_lossy(body).into_owned()),
                0x83 => self.states.push(
                    State::read(&self.board, body).ok_or(Trouble::Silent("a report cut short"))?,
                ),
                0x85 => self.done.push((number, refusal(body[0]))),
                0x86 => self
                    .heard
                    .push((number, ended(body[1]), body[2..].to_vec())),
                _ => {}
            }
        }
        Ok(())
    }

    /// Says something to a device on two wires, then hears so many bytes from it: how it ended,
    /// and what it said; `None` when the board does not answer in time. `more`: the next words
    /// go on with these.
    pub fn talk(
        &mut self,
        (plug, address): (usize, u8),
        say: &[u8],
        hear: u8,
        more: bool,
    ) -> Result<Option<(Ended, Vec<u8>)>, Trouble> {
        let body = [&[plug as u8, address, u8::from(more), hear], say].concat();
        let number = self.say(10, &body);
        self.answer(number)
    }

    /// What a device answers to this command, as `talk` says it.
    pub fn answer(&mut self, number: u8) -> Result<Option<(Ended, Vec<u8>)>, Trouble> {
        for _ in 0..1000 {
            self.run(1)?;
            if let Some(k) = self.heard.iter().position(|h| h.0 == number) {
                let (_, ended, said) = self.heard.remove(k);
                return Ok(ended.map(|e| (e, said)));
            }
        }
        Ok(None)
    }

    /// The cable for a computer that is not this one: takes these bytes, lets the board run for
    /// this long, ms, and gives what it said.
    pub fn exchange(&mut self, ms: u32, bytes: &[u8]) -> Result<Vec<u8>, Trouble> {
        self.computer.send(bytes);
        self.computer.run(&mut self.machine, ms * 1000)?;
        Ok(std::mem::take(&mut self.computer.heard))
    }

    /// Runs and asks for the same angles again and again, as a computer does.
    pub fn hold(&mut self, ms: u32, goals: &[(usize, f32)]) -> Result<(), Trouble> {
        for _ in 0..ms.div_ceil(20) {
            self.goals(20, goals);
            self.run(20)?;
        }
        Ok(())
    }

    /// The last report.
    pub fn state(&self) -> &State {
        self.states.last().expect("the board says nothing")
    }

    /// Where the pulses of a servo come out: a pin, or an output of a chain.
    pub fn output(&self, servo: usize) -> Option<String> {
        match self.board.servos[servo].wire {
            Wire::Pulses {
                at: At::Pin(pin), ..
            } => Some(pin.pin.into()),
            Wire::Pulses {
                at: At::Place { on, place },
                ..
            } => Some(Registers::output(self.board.chains[on].name, place.into())),
            Wire::Bus { .. } => None,
        }
    }

    /// The pulses of a servo since `from`, µs.
    pub fn pulses(&self, servo: usize, from: f64) -> &[Pulse] {
        let seen = self.output(servo);
        let seen = seen.and_then(|o| self.machine.chip.outside().pulses.get(&o));
        seen.map_or(&[][..], |s| &s[s.partition_point(|p| p.at < from)..])
    }

    /// The pins that give a group its power.
    fn feeds(&self, group: usize) -> impl Iterator<Item = &str> {
        let feeds = self.board.enables.iter();
        let feeds = feeds.filter(move |e| e.groups.is_empty() || e.groups.contains(&group));
        feeds.map(|e| e.pin.pin)
    }

    /// Whether the board gives its power to a group, on the pins themselves.
    pub fn powered(&self, group: usize) -> bool {
        let on = |pin| self.machine.chip.driven(pin) == Some(true);
        self.feeds(group).any(on)
    }

    /// Whether a group has its power: always, when the board cannot cut it.
    pub fn live(&self, group: usize) -> bool {
        self.powered(group) || self.feeds(group).next().is_none()
    }
}

fn wire<C: Chip>(machine: &mut Machine<C>, pin: &str, volts: Option<f32>) {
    let Some(pin) = machine.chip.pin(pin) else {
        return;
    };
    let wires = &mut machine.chip.outside_mut().volts;
    match volts {
        Some(volts) => wires.insert(pin, volts),
        None => wires.remove(pin),
    };
}

fn wire_measure<C: Chip>(m: &mut Machine<C>, board: &Program<'_>, measure: usize, volts: f32) {
    match board.measures[measure].at {
        At::Pin(pin) => wire(m, pin.pin, Some(volts)),
        At::Place { on, place } => {
            m.chip.outside_mut().switches[on].volts[usize::from(place)] = volts;
        }
    }
}

fn refusal(code: u8) -> Option<Refusal> {
    let all = [
        Refusal::Unknown,
        Refusal::Nowhere,
        Refusal::Fault,
        Refusal::Busy,
        Refusal::Memory,
        Refusal::Speaking,
    ];
    all.into_iter().find(|r| *r as u8 == code)
}

fn ended(code: u8) -> Option<Ended> {
    let all = [Ended::Well, Ended::Nobody, Ended::Refused, Ended::Stuck];
    all.into_iter().find(|e| *e as u8 == code)
}

/// The voltage where a measure is read when all is well: in the middle of its guards.
pub fn well(board: &Program<'_>, measure: usize) -> f32 {
    let m = &board.measures[measure];
    let guards = board.guards.iter().filter(|g| g.measure == measure);
    let (low, high) = guards.fold((f32::MIN, f32::MAX), |(low, high), g| {
        (low.max(g.lowest), high.min(g.highest))
    });
    let volts = |v: f32| (v - m.offset) / m.scale;
    match (low > f32::MIN, high < f32::MAX) {
        (true, true) => volts((low + high) / 2.0).min(3.2),
        _ => 0.0,
    }
}
