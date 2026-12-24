//! What is around a chip: the voltages that come to its pins, the chips of the board that are
//! wired to them, and what was seen there, as an oscilloscope would.

use std::collections::HashMap;

use crate::cpu::Stop;
use crate::plug::Plug;
use crate::sensor::Sensor;

/// The shortest that a shift register follows, ns: its clock high or low, and what it is told
/// before the clock rises (SN74HC595, between its values for 2 V and for 4.5 V).
const FOLLOWS: u64 = 40;
/// How long the voltage behind a switch takes to come, µs.
const COMES: u64 = 200;

/// A pulse seen on an output.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct Pulse {
    /// When it began, µs since the start.
    pub at: f64,
    /// How long it lasted, µs.
    pub us: f64,
}

/// An output that changes.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Edge {
    /// The pin.
    pub pin: &'static str,
    /// When, in cycles since the start.
    pub at: u64,
    /// Its new level; a pin that is no longer driven is low.
    pub high: bool,
}

/// A level, and since when.
#[derive(Debug, Clone, Copy, Default)]
struct Level {
    high: bool,
    since: u64,
}

/// Shift registers one behind the other (74HC595).
#[derive(Debug)]
pub struct Registers {
    name: String,
    pins: [&'static str; 3], // data, clock, latch
    levels: [Level; 3],
    held: u64, // the bits that wait
    shown: Vec<Level>,
}

impl Registers {
    /// On these pins: data, clock, latch.
    pub fn new(name: &str, pins: [&'static str; 3], outputs: usize) -> Self {
        Self {
            name: name.into(),
            pins,
            levels: [Level::default(); 3],
            held: 0,
            shown: vec![Level::default(); outputs],
        }
    }

    /// The name of an output: `SERVOS.3`.
    pub fn output(name: &str, place: usize) -> String {
        format!("{name}.{place}")
    }
}

/// A switch that brings one of several voltages to a pin (74HC4051).
#[derive(Debug)]
pub struct Switch {
    /// The pin where it brings them.
    pub pin: &'static str,
    /// The pins that say which one, the lowest bit first.
    pub select: Vec<&'static str>,
    /// The voltages, V.
    pub volts: Vec<f32>,
    here: usize,
    before: usize,
    since: u64,
}

impl Switch {
    /// Between these pins.
    pub fn new(pin: &'static str, select: Vec<&'static str>) -> Self {
        Self {
            pin,
            volts: vec![0.0; 1 << select.len()],
            select,
            here: 0,
            before: 0,
            since: 0,
        }
    }
}

/// What is around a chip, and its time.
#[derive(Debug)]
pub struct Outside {
    hz: u64,
    /// Cycles since the start.
    pub now: u64,
    /// Cycles that the processor waited for a memory.
    pub waited: u64,
    /// When something happens next without the program.
    pub soonest: u64,
    /// When the watchdog was last told that all is well.
    fed: Option<u64>,
    /// The longest that it waited, in cycles: the slowest turn of the loop of the program.
    pub slowest: u64,
    /// How many times the watchdog started the chip again.
    pub bites: u32,
    /// The motion sensor and the pins that it is wired to: select, clock, out, in.
    pub sensor: Option<(Sensor, [&'static str; 4])>,
    /// The voltage that comes from outside on each pin, V.
    pub volts: HashMap<&'static str, f32>,
    /// The supply, V.
    pub supply: f32,
    /// The shift registers.
    pub registers: Vec<Registers>,
    /// The switches of voltages.
    pub switches: Vec<Switch>,
    /// The plugs for devices on two wires.
    pub plugs: Vec<Plug>,
    /// The pulses seen on each output.
    pub pulses: HashMap<String, Vec<Pulse>>,
    /// The outputs that changed, one after the other, but those of the shift registers.
    pub edges: Vec<Edge>,
}

impl Outside {
    /// Nothing wired, for a processor at this speed.
    pub fn new(hz: u64) -> Self {
        Self {
            hz,
            now: 0,
            waited: 0,
            soonest: 0,
            fed: None,
            slowest: 0,
            bites: 0,
            sensor: None,
            volts: HashMap::new(),
            supply: 3.3,
            registers: Vec::new(),
            switches: Vec::new(),
            plugs: Vec::new(),
            pulses: HashMap::new(),
            edges: Vec::new(),
        }
    }

    /// The chip starts again.
    pub fn reset(&mut self) {
        (self.fed, self.soonest) = (None, 0);
        if let Some((sensor, _)) = &mut self.sensor {
            sensor.select(false);
        }
    }

    /// A number of cycles, in µs.
    pub fn us(&self, cycles: u64) -> f64 {
        cycles as f64 * 1e6 / self.hz as f64
    }

    /// The program says that all is well.
    pub fn feed(&mut self) {
        if let Some(last) = self.fed.replace(self.now) {
            self.slowest = self.slowest.max(self.now - last);
        }
    }

    /// The voltage that comes to a pin; `None` when nothing is wired there.
    pub fn voltage(&self, pin: &str) -> Option<f32> {
        if let Some(s) = self.switches.iter().find(|s| s.pin == pin) {
            let come = self.now - s.since >= COMES * self.hz / 1_000_000;
            return Some(s.volts[if come { s.here } else { s.before }]);
        }
        for plug in &self.plugs {
            if let Some(wire) = plug.pins.iter().position(|p| *p == pin) {
                return Some(if plug.high(wire) { self.supply } else { 0.0 });
            }
        }
        self.volts.get(pin).copied()
    }

    /// The chip leaves all the wires of the plugs at once.
    pub fn leave(&mut self) {
        for plug in &mut self.plugs {
            plug.leave(self.now);
        }
    }

    /// The chip holds a pin low, or no longer does: only a plug makes a difference between a
    /// pin that is left and one that is high.
    pub fn pull(&mut self, pin: &str, low: bool, at: u64) -> Result<(), Stop> {
        for plug in &mut self.plugs {
            if let Some(wire) = plug.pins.iter().position(|p| *p == pin) {
                return plug.pull(wire, low, at);
            }
        }
        Ok(())
    }

    /// One byte to the motion sensor, and one back; it only hears what comes on its pins.
    pub fn exchange(&mut self, byte: u8) -> u8 {
        let us = self.now * 1_000_000 / self.hz;
        let Some((sensor, _)) = &mut self.sensor else {
            return 0xFF;
        };
        sensor.at(us);
        sensor.exchange(byte)
    }

    /// A pulse on an output.
    pub fn pulse(&mut self, output: &str, from: u64, cycles: u64) {
        let pulse = Pulse {
            at: self.us(from),
            us: self.us(cycles),
        };
        if let Some(seen) = self.pulses.get_mut(output) {
            seen.push(pulse);
        } else {
            self.pulses.insert(output.into(), vec![pulse]);
        }
    }

    /// The program changes the level of a pin.
    pub fn edge(&mut self, pin: &'static str, high: bool, at: u64) -> Result<(), Stop> {
        if let Some(plug) = self.plugs.iter().find(|p| p.pins.contains(&pin)) {
            let why = format!(
                "{pin} is driven high, and a device of {} may hold it",
                plug.name
            );
            return if high { Err(Stop::Fault(why)) } else { Ok(()) };
        }
        let wire = |r: &Registers| r.pins.iter().position(|p| *p == pin);
        let found = self.registers.iter().enumerate();
        let found = found.filter_map(|(k, r)| Some((k, wire(r)?))).next();
        if let Some((k, wire)) = found {
            return self.shift(k, wire, high, at);
        }
        self.edges.push(Edge { pin, at, high });
        if let Some((sensor, pins)) = &mut self.sensor
            && pins[0] == pin
        {
            sensor.select(!high);
        }
        for s in &mut self.switches {
            if let Some(bit) = s.select.iter().position(|p| *p == pin) {
                if at - s.since > COMES * self.hz / 1_000_000 {
                    s.before = s.here;
                }
                s.here = s.here & !(1 << bit) | usize::from(high) << bit;
                s.since = at;
            }
        }
        Ok(())
    }

    /// One of the three wires of a chain changes.
    fn shift(&mut self, k: usize, wire: usize, high: bool, at: u64) -> Result<(), Stop> {
        let r = &mut self.registers[k];
        let [data, clock, latch] = r.levels;
        if r.levels[wire].high == high {
            return Ok(());
        }
        let hz = self.hz;
        let short = |since: u64| (at - since) * 1_000_000_000 < FOLLOWS * hz;
        let late = |why: &str| Err(Stop::Fault(format!("the chain {} {why}", r.name)));
        match (wire, high) {
            (0, _) if clock.high && short(clock.since) => {
                return late("is told something else as its clock rises");
            }
            (1, true) if short(data.since) || short(clock.since) => {
                return late("has no time to hear");
            }
            (1, false) if short(clock.since) => return late("has a clock too fast"),
            (2, true) if short(clock.since) || short(latch.since) => {
                return late("has no time to show what it was told");
            }
            _ => {}
        }
        r.levels[wire] = Level { high, since: at };
        if wire == 1 && high {
            r.held = r.held << 1 | u64::from(data.high);
        }
        if wire != 2 || !high {
            return Ok(());
        }
        let mut ended = Vec::new();
        for (place, level) in r.shown.iter_mut().enumerate() {
            let now = r.held >> place & 1 != 0;
            if level.high && !now {
                ended.push((Registers::output(&r.name, place), level.since));
            }
            if level.high != now {
                *level = Level {
                    high: now,
                    since: at,
                };
            }
        }
        for (output, since) in ended {
            self.pulse(&output, since, at - since);
        }
        Ok(())
    }
}
