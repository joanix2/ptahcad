//! A serial interface on three wires, for the motion sensor.

use ptahcad_core::program::Pin;
use rp2040_hal::pac::{SPI0, SPI1, spi0::RegisterBlock};

use super::pins::Io;

/// The interface, ready to speak.
pub struct Spi(&'static RegisterBlock);

impl Spi {
    /// The one that the pin of the clock belongs to. 125 MHz / 2 / 11: 5.7 MHz, and the
    /// sensor takes 10.
    pub fn new(clock: &Pin<'_>, out: &Pin<'_>, input: &Pin<'_>) -> Option<Self> {
        let at = match clock.function.split_once('_')?.0 {
            "SPI0" => SPI0::ptr(),
            "SPI1" => SPI1::ptr(),
            _ => return None,
        };
        // SAFETY: the address of a serial interface of this chip.
        let spi = unsafe { &*at };
        for pin in [clock, out, input] {
            Io::function(pin)?;
        }
        // SAFETY: values of the datasheet.
        unsafe {
            spi.sspcpsr().write(|w| w.bits(2));
            spi.sspcr0().write(|w| {
                w.dss().bits(7); // 8 bits
                w.spo().set_bit(); // the clock rests high
                w.sph().set_bit(); // read when it rises
                w.scr().bits(10)
            });
        }
        spi.sspcr1().write(|w| w.sse().set_bit());
        Some(Self(spi))
    }

    /// Says a byte; what came back meanwhile.
    pub fn byte(&self, out: u8) -> u8 {
        while self.0.sspsr().read().tnf().bit_is_clear() {}
        // SAFETY: a byte for a frame of 8 bits.
        self.0
            .sspdr()
            .write(|w| unsafe { w.data().bits(out.into()) });
        while self.0.sspsr().read().rne().bit_is_clear() {}
        self.0.sspdr().read().data().bits() as u8
    }
}
