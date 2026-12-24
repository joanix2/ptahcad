//! The pins, by their names.

use ptahcad_core::program::{Pin, Pull};
use stm32_metapac::gpio::{Gpio, vals};

use super::{address, feed};

/// A pin.
#[derive(Clone, Copy)]
pub struct Io {
    port: Gpio,
    n: usize,
}

impl Io {
    /// `PB12`; `None` when the chip has no such pin.
    pub fn named(name: &str) -> Option<Self> {
        let port = name.get(1..2)?;
        let mut whole = *b"GPIO?";
        whole[4] = port.as_bytes()[0];
        let whole = core::str::from_utf8(&whole).ok()?;
        let n = name.get(2..)?.parse().ok().filter(|&n| n < 16)?;
        feed(whole);
        // SAFETY: the address of a port of this chip.
        let port = unsafe { Gpio::from_ptr(address(whole)? as *mut ()) };
        Some(Self { port, n })
    }

    /// Gives a pin to a peripheral.
    pub(super) fn function(pin: &Pin<'_>) -> Option<Self> {
        let io = Self::named(pin.pin)?;
        io.port
            .afr(io.n / 8)
            .modify(|w| w.set_afr(io.n % 8, pin.select));
        io.port
            .ospeedr()
            .modify(|w| w.set_ospeedr(io.n, vals::Ospeedr::MEDIUM_SPEED));
        io.mode(vals::Moder::ALTERNATE);
        Some(io)
    }

    fn mode(self, mode: vals::Moder) {
        self.port.moder().modify(|w| w.set_moder(self.n, mode));
    }

    /// Driven, at this level from the start.
    pub fn output(self, high: bool) {
        self.set(high);
        self.mode(vals::Moder::OUTPUT);
    }

    /// Read; at this level when nothing drives it.
    pub fn input(self, pull: Pull) {
        let pull = match pull {
            Pull::None => vals::Pupdr::FLOATING,
            Pull::Up => vals::Pupdr::PULL_UP,
            Pull::Down => vals::Pupdr::PULL_DOWN,
        };
        self.port.pupdr().modify(|w| w.set_pupdr(self.n, pull));
        self.mode(vals::Moder::INPUT);
    }

    /// Left to the converter.
    pub fn analog(self) {
        self.mode(vals::Moder::ANALOG);
    }

    /// Drives it.
    pub fn set(self, high: bool) {
        self.port.bsrr().write(|w| {
            if high {
                w.set_bs(self.n, true);
            } else {
                w.set_br(self.n, true);
            }
        });
    }

    /// Its level.
    pub fn read(self) -> bool {
        self.port.idr().read().idr(self.n) == vals::Idr::HIGH
    }
}
