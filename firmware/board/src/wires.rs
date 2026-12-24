//! The pins that the board uses, but for those of its converter and of its motion sensor.

use ptahcad_core::brain::{Inputs, Outputs};
use ptahcad_core::program::{GROUPS, OTHERS, Pin, Program, Pull};

use crate::Refused;
use crate::chip::{Io, Pulses};

/// The pins of the program of the board.
pub struct Wires {
    pulses: Pulses,
    faults: [Option<Io>; OTHERS],
    inputs: [Option<Io>; OTHERS],
    enables: [Option<Io>; GROUPS],
    switches: [Option<Io>; OTHERS],
    lights: [Option<Io>; OTHERS],
    /// What the chip cannot do.
    pub refused: Option<Refused>,
}

/// An array with what is said for the first places, and nothing in the others.
fn fill<T: Copy, const N: usize>(values: impl Iterator<Item = Option<T>>) -> [Option<T>; N] {
    let mut out = [None; N];
    out.iter_mut().zip(values).for_each(|(o, v)| *o = v);
    out
}

impl Wires {
    /// Prepares the pins. Outputs start low, but the switches that start on.
    pub fn new(p: &Program<'static>) -> Self {
        let mut refused = None;
        let mut named = |pin: &Pin<'static>| {
            let io = Io::named(pin.pin);
            if io.is_none() {
                refused = refused.or(Some((pin.net, "the chip has no such pin")));
            }
            io
        };
        let mut out = |pin: &Pin<'static>, on: bool| named(pin).inspect(|io| io.output(on));
        let enables = fill(p.enables.iter().map(|e| out(&e.pin, false)));
        let switches = fill(p.switches.iter().map(|s| out(&s.pin, s.on)));
        let lights = fill(p.lights.iter().map(|l| out(&l.pin, false)));
        let mut read = |pin: &Pin<'static>, pull| named(pin).inspect(|io| io.input(pull));
        let faults = fill(p.faults.iter().map(|f| read(&f.pin, Pull::None)));
        let inputs = fill(p.inputs.iter().map(|i| read(&i.pin, i.pull)));
        let mut pulses = Pulses::default();
        if let Err(why) = pulses.start(p) {
            refused = refused.or(Some(why));
        }
        Self {
            pulses,
            faults,
            inputs,
            enables,
            switches,
            lights,
            refused,
        }
    }

    /// Reads the levels.
    pub fn look(&self, inputs: &mut Inputs) {
        let look = |levels: &mut [bool], pins: &[Option<Io>]| {
            for (level, pin) in levels.iter_mut().zip(pins) {
                *level = pin.is_some_and(|io| io.read());
            }
        };
        look(&mut inputs.levels, &self.faults);
        look(&mut inputs.says, &self.inputs);
    }

    /// Puts out what was decided.
    pub fn put(&mut self, out: &Outputs) {
        let put = |pins: &[Option<Io>], values: &[bool]| {
            for (io, &on) in pins.iter().zip(values) {
                if let Some(io) = io {
                    io.set(on);
                }
            }
        };
        if out.fresh != 0 {
            self.pulses.put(out);
        }
        put(&self.enables, &out.enables);
        put(&self.switches, &out.switches);
        put(&self.lights, &out.lights);
    }
}
