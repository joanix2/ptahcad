//! A serial interface on three wires, for the motion sensor.

use ptahcad_core::program::Pin;
use stm32_metapac::spi::{Spi as Block, vals};

use super::{SPI_SPEED, address, feed, pins::Io};

/// The interface, ready to speak.
pub struct Spi(Block);

impl Spi {
    /// The one that the pin of the clock belongs to.
    pub fn new(clock: &Pin<'_>, out: &Pin<'_>, input: &Pin<'_>) -> Option<Self> {
        let name = clock.function.split_once('_')?.0;
        let at = address(name)?;
        feed(name);
        for pin in [clock, out, input] {
            Io::function(pin)?;
        }
        // SAFETY: the address of a serial interface of this chip.
        let spi = unsafe { Block::from_ptr(at as *mut ()) };
        spi.cr2().write(|w| {
            w.set_ds(vals::Ds::BITS8);
            w.set_frxth(vals::Frxth::QUARTER); // a byte is enough to be told
        });
        spi.cr1().write(|w| {
            w.set_mstr(vals::Mstr::MASTER);
            w.set_cpol(vals::Cpol::IDLE_HIGH);
            w.set_cpha(vals::Cpha::SECOND_EDGE);
            w.set_br(SPI_SPEED);
            w.set_ssm(true);
            w.set_ssi(true);
            w.set_spe(true);
        });
        Some(Self(spi))
    }

    /// Says a byte; what came back meanwhile.
    pub fn byte(&self, out: u8) -> u8 {
        while !self.0.sr().read().txe() {}
        self.0.dr8().write_value(out);
        while !self.0.sr().read().rxne() {}
        self.0.dr8().read()
    }
}
