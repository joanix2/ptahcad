//! The converter: what the pins are at, against the supply, and the supply against what the
//! chip knows.

use ptahcad_core::program::Pin;
use stm32_metapac::adc::vals::{Ckmode, SampleTime};
use stm32_metapac::{ADC1, VREFINTCAL};

use super::{feed, pins::Io};

/// The channel of the reference inside the chip, and the supply it was measured with.
const REFERENCE: Channel = Channel(17);
const KNOWN: f32 = 3.3;

/// An input of the converter.
#[derive(Clone, Copy)]
pub struct Channel(u8);

impl Channel {
    /// The one of a pin, left to the converter.
    pub fn new(pin: &Pin<'_>) -> Option<Self> {
        let (_, number) = pin.function.split_once('_')?;
        let number = number.strip_prefix("IN")?.parse().ok().filter(|&n| n < 16);
        Io::named(pin.pin)?.analog();
        number.map(Self)
    }
}

/// The converter, running.
pub struct Converter {
    known: f32, // what the reference read when the chip was made
    supply: f32,
}

impl Converter {
    /// Starts it.
    pub fn new() -> Self {
        feed("ADC1");
        ADC1.cfgr2().write(|w| w.set_ckmode(Ckmode::PCLK_DIV4)); // 12 MHz
        ADC1.cr().write(|w| w.set_adcal(true));
        while ADC1.cr().read().adcal() {}
        cortex_m::asm::delay(32); // it takes four of its cycles to be ready to start
        ADC1.cr().write(|w| w.set_aden(true));
        while !ADC1.isr().read().adrdy() {}
        ADC1.ccr().write(|w| w.set_vrefen(true));
        // 6 us to follow the pin: enough behind 40 kohm.
        ADC1.smpr().write(|w| w.set_smp(SampleTime::CYCLES71_5));
        let known = VREFINTCAL.data().read();
        Self {
            known: if (1000..2000).contains(&known) {
                f32::from(known)
            } else {
                0.0
            },
            supply: KNOWN,
        }
    }

    /// Reads a channel, up to 4095; it takes 7 us.
    fn raw(channel: Channel) -> f32 {
        ADC1.chselr()
            .write(|w| w.set_chsel_x(usize::from(channel.0), true));
        ADC1.cr().modify(|w| w.set_adstart(true));
        while !ADC1.isr().read().eoc() {}
        f32::from(ADC1.dr().read().data())
    }

    /// Before a round of measures: the supply.
    pub fn begin(&mut self) {
        if self.known > 0.0 {
            self.supply = KNOWN * self.known / Self::raw(REFERENCE).max(1.0);
        }
    }

    /// The voltage of a channel, V.
    pub fn read(&self, channel: Channel) -> f32 {
        Self::raw(channel) / 4095.0 * self.supply
    }
}
