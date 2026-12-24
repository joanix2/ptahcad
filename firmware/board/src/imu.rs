//! The motion sensor, on its four wires.

use ptahcad_core::attitude::{Sample, Vector, lsm6ds3 as sensor};
use ptahcad_core::program;

use crate::Refused;
use crate::chip::{Io, Spi};

/// Between the order to start again and the next one, ms.
const RESTARTS: u32 = 50;

enum State {
    /// Nothing asked yet, or no answer: again from this time on.
    Waiting(u32),
    /// Read when it has something.
    Running,
}

/// The sensor and what it said last.
pub struct Imu {
    spi: Spi,
    select: Io,
    axes: [Vector; 3],
    state: State,
    asked: bool, // to start again
    last: u32,
}

impl Imu {
    /// Prepares the wires.
    pub fn new(imu: &program::Imu<'static>) -> Result<Self, Refused> {
        let select = Io::named(imu.select.pin);
        let select = select.ok_or((imu.select.net, "the chip has no such pin"))?;
        select.output(true);
        let spi = Spi::new(&imu.clock, &imu.out, &imu.input);
        Ok(Self {
            spi: spi.ok_or((imu.clock.net, "the chip has no such serial interface"))?,
            select,
            axes: imu.axes,
            state: State::Waiting(RESTARTS),
            asked: false,
            last: 0,
        })
    }

    fn write(&self, (address, value): (u8, u8)) {
        self.select.set(false);
        self.spi.byte(address);
        self.spi.byte(value);
        self.select.set(true);
    }

    fn read<const N: usize>(&self, address: u8) -> [u8; N] {
        self.select.set(false);
        self.spi.byte(address | sensor::READ);
        let mut out = [0; N];
        out.iter_mut().for_each(|b| *b = self.spi.byte(0));
        self.select.set(true);
        out
    }

    /// To be called every ms: a new reading, and the seconds since the last one.
    pub fn poll(&mut self, now: u32) -> Option<(Sample, f32)> {
        if let State::Waiting(until) = self.state {
            if now.wrapping_sub(until) > u32::MAX / 2 {
                return None;
            }
            if !self.asked {
                self.write(sensor::RESET);
            } else if sensor::NAMES.contains(&self.read::<1>(sensor::WHO)[0]) {
                sensor::SETUP.iter().for_each(|&s| self.write(s));
                (self.state, self.last) = (State::Running, now);
                return None;
            }
            self.asked = !self.asked;
            self.state = State::Waiting(now.wrapping_add(RESTARTS));
            return None;
        }
        if self.read::<1>(sensor::STATUS)[0] & 3 != 3 {
            // It lost its power, or a wire: say all again.
            if now.wrapping_sub(self.last) > 1000 {
                (self.state, self.asked) = (State::Waiting(now), false);
            }
            return None;
        }
        let sample = sensor::sample(&self.read(sensor::DATA), &self.axes);
        let dt = now.wrapping_sub(self.last) as f32 / 1000.0;
        self.last = now;
        Some((sample, dt))
    }
}
