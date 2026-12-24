//! The pins, by their names.

use ptahcad_core::program::{Pin, Pull};

use super::blocks;

/// What makes a pin follow the program itself.
const PROGRAM: u8 = 5;
/// What makes a pin follow nothing.
const NOTHING: u8 = 31;

/// A pin.
#[derive(Clone, Copy)]
pub struct Io(pub(super) u8);

impl Io {
    /// `GP12` as on a Pico, `GPIO12` as on the chip; `None` when it has no such pin.
    pub fn named(name: &str) -> Option<Self> {
        let number = name.strip_prefix("GPIO").or(name.strip_prefix("GP"))?;
        number.parse().ok().filter(|&n| n < 30).map(Self)
    }

    fn give(self, to: u8) {
        blocks()
            .IO_BANK0
            .gpio(self.0.into())
            .gpio_ctrl()
            // SAFETY: a function of the table of the datasheet, or nothing.
            .write(|w| unsafe { w.funcsel().bits(to) });
    }

    fn pad(self, reads: bool, pull: Pull) {
        blocks().PADS_BANK0.gpio(self.0.into()).write(|w| {
            w.ie().bit(reads);
            w.schmitt().set_bit();
            w.pue().bit(pull == Pull::Up);
            w.pde().bit(pull == Pull::Down);
            w.drive()._4m_a()
        });
    }

    /// Gives a pin to a block of the chip.
    pub(super) fn function(pin: &Pin<'_>) -> Option<Self> {
        let io = Self::named(pin.pin)?;
        io.lend(pin.select, Pull::None);
        Some(io)
    }

    /// Gives it to a block of the chip; at this level when nothing drives it.
    pub(super) fn lend(self, to: u8, pull: Pull) {
        self.pad(true, pull);
        self.give(to);
    }

    /// Driven, at this level from the start.
    pub fn output(self, high: bool) {
        self.set(high);
        // SAFETY: a bit for each pin.
        let drive = blocks().SIO;
        drive
            .gpio_oe_set()
            .write(|w| unsafe { w.bits(1 << self.0) });
        self.pad(true, Pull::None);
        self.give(PROGRAM);
    }

    /// Read; at this level when nothing drives it.
    pub fn input(self, pull: Pull) {
        // SAFETY: a bit for each pin.
        blocks()
            .SIO
            .gpio_oe_clr()
            .write(|w| unsafe { w.bits(1 << self.0) });
        self.pad(true, pull);
        self.give(PROGRAM);
    }

    /// Left to the converter.
    pub fn analog(self) {
        self.pad(false, Pull::None);
        self.give(NOTHING);
    }

    /// Drives it.
    pub fn set(self, high: bool) {
        let (sio, bit) = (blocks().SIO, 1 << self.0);
        // SAFETY: a bit for each pin.
        unsafe {
            if high {
                sio.gpio_out_set().write(|w| w.bits(bit));
            } else {
                sio.gpio_out_clr().write(|w| w.bits(bit));
            }
        }
    }

    /// Its level.
    pub fn read(self) -> bool {
        blocks().SIO.gpio_in().read().bits() >> self.0 & 1 != 0
    }
}
