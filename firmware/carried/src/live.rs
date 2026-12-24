//! A board that runs in the computer, at the end of a cable whose other end is real: a program
//! talks to it as it will talk to the board itself, looks at its pins, and changes what comes
//! to them. Things are called by the names that the text of the board gives them.

use std::fmt::Write as _;

use ptahcad_core::program::{Pull, Says};
use ptahcad_sim::Chip;
use ptahcad_sim::bench::Bench;
use ptahcad_sim::plug::Device;

/// What is seen of a pulse once it has ended, µs: two turns of the slowest servos.
const SEEN: f64 = 50_000.0;

/// A board that runs, whatever its chip.
pub trait Live {
    /// Unplugs the cable and plugs it in again.
    fn plug(&mut self) -> Result<(), String>;
    /// Takes these bytes, runs for this long, ms, and gives what the board said; why not, once
    /// the board has stopped or has started again: the cable is then to be plugged in again.
    fn exchange(&mut self, ms: u32, bytes: &[u8]) -> Result<Vec<u8>, String>;
    /// What its pins do, a line each: the kind, the name, and a number between tabs. The pulse
    /// of a servo in µs, 0 without any; what has power and what is lit, 1.
    fn look(&self) -> String;
    /// Puts a measure at a value in its own unit; a sensor at 1 or 0; a fault at 1 for wrong,
    /// at 0 for well. `false` when nothing has this name.
    fn touch(&mut self, name: &str, value: f32) -> bool;
    /// What the motion sensor feels, along the axes of the robot (forward, left, up): turning,
    /// rad/s, then acceleration with gravity, m/s². `false` when the board has none.
    fn feel(&mut self, turning: [f32; 3], accel: [f32; 3]) -> bool;
    /// Plugs a device on two wires in, with this number, unless it is there; it now holds these
    /// bytes from this place on. `false` when no plug has this name.
    fn attach(&mut self, plug: &str, address: u8, place: usize, holds: &[u8]) -> bool;
    /// All that a device was told the last time.
    fn told(&self, plug: &str, address: u8) -> Option<&[u8]>;
}

/// A board that runs, once switched on.
pub type Running = Box<dyn Live>;

struct Board<C: Chip> {
    bench: Bench<'static, C>,
    starts: u32,
}

/// Switches on a board with this program and this text, its cable plugged in.
pub fn switch_on<C: Chip + 'static>(program: &[u8], text: &'static str) -> Result<Running, String> {
    let bench = Bench::<C>::new(program, text).map_err(|t| format!("{t:?}"))?;
    let starts = bench.machine.starts;
    Ok(Box::new(Board { bench, starts }))
}

impl<C: Chip> Board<C> {
    fn seen_from(&self) -> f64 {
        self.bench.machine.us() - SEEN
    }
}

impl<C: Chip> Live for Board<C> {
    fn plug(&mut self) -> Result<(), String> {
        self.bench.plug().map_err(|t| format!("{t:?}"))?;
        self.starts = self.bench.machine.starts;
        Ok(())
    }

    fn exchange(&mut self, ms: u32, bytes: &[u8]) -> Result<Vec<u8>, String> {
        let said = self.bench.exchange(ms, bytes);
        let said = said.map_err(|t| format!("{t:?}"))?;
        let from = self.seen_from();
        let outside = self.bench.machine.chip.outside_mut();
        outside.edges.clear();
        for seen in outside.pulses.values_mut() {
            seen.drain(..seen.partition_point(|p| p.at < from));
        }
        if self.bench.machine.starts != self.starts {
            return Err("the board has started again".into());
        }
        Ok(said)
    }

    fn look(&self) -> String {
        let (b, from, mut out) = (&self.bench, self.seen_from(), String::new());
        for (k, servo) in b.board.servos.iter().enumerate() {
            let us = b.pulses(k, from).last().map_or(0.0, |p| p.us);
            let _ = writeln!(out, "servo\t{}\t{us:.1}", servo.name);
        }
        for (k, group) in b.board.groups.iter().enumerate() {
            let _ = writeln!(out, "group\t{group}\t{}", u8::from(b.powered(k)));
        }
        let lit = |pin: &str| u8::from(b.machine.chip.driven(pin) == Some(true));
        for switch in &b.board.switches {
            let _ = writeln!(out, "switch\t{}\t{}", switch.name, lit(switch.pin.pin));
        }
        for light in &b.board.lights {
            let name = match light.says {
                Says::Status => "status",
                Says::Alarm => "alarm",
            };
            let _ = writeln!(out, "light\t{name}\t{}", lit(light.pin.pin));
        }
        out
    }

    fn touch(&mut self, name: &str, value: f32) -> bool {
        let b = &mut self.bench;
        let volts = |on: bool| Some(if on { 3.3 } else { 0.0 });
        if let Some(k) = b.board.measures.iter().position(|m| m.name == name) {
            let m = &b.board.measures[k];
            let volts = (value - m.offset) / m.scale;
            b.wire_measure(k, volts);
        } else if let Some(i) = b.board.inputs.iter().find(|i| i.name == name) {
            // A sensor that joins its pin to a rail, and leaves it alone the rest of the time.
            let (pin, on) = (i.pin.pin, value > 0.5);
            let rest = matches!((i.pull, on), (Pull::Up, true) | (Pull::Down, false));
            b.wire(pin, if rest { None } else { volts(on) });
        } else if let Some(f) = b.board.faults.iter().find(|f| f.name == name) {
            let (pin, well) = (f.pin.pin, f.well);
            b.wire(pin, volts((value > 0.5) != well));
        } else {
            return false;
        }
        true
    }

    fn feel(&mut self, turning: [f32; 3], accel: [f32; 3]) -> bool {
        let outside = self.bench.machine.chip.outside_mut();
        let (Some(imu), Some((sensor, _))) = (self.bench.board.imu, &mut outside.sensor) else {
            return false;
        };
        let along = |v: [f32; 3]| [0, 1, 2].map(|k| (0..3).map(|a| imu.axes[a][k] * v[a]).sum());
        (sensor.gyro, sensor.accel) = (along(turning), along(accel));
        true
    }

    fn attach(&mut self, plug: &str, address: u8, place: usize, holds: &[u8]) -> bool {
        let plugs = &mut self.bench.machine.chip.outside_mut().plugs;
        let Some(plug) = plugs.iter_mut().find(|p| p.name == plug) else {
            return false;
        };
        let there = plug.devices.iter().position(|d| d.address == address);
        let k = there.unwrap_or_else(|| {
            plug.devices.push(Device::new(address));
            plug.devices.len() - 1
        });
        plug.devices[k].hold(place, holds);
        true
    }

    fn told(&self, plug: &str, address: u8) -> Option<&[u8]> {
        let plugs = &self.bench.machine.chip.outside().plugs;
        let plug = plugs.iter().find(|p| p.name == plug)?;
        let device = plug.devices.iter().find(|d| d.address == address)?;
        Some(&device.told)
    }
}
