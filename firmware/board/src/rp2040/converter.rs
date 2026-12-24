//! The converter: what four of the pins are at, against the supply of the chip.

use ptahcad_core::program::Pin;

use super::{blocks, pins::Io};

/// The pin of the first input.
const FIRST: u8 = 26;
/// The supply that everything is measured against, V. This chip has nothing to measure it.
const SUPPLY: f32 = 3.3;

/// An input of the converter.
#[derive(Clone, Copy)]
pub struct Channel(u8);

impl Channel {
    /// The one of a pin, left to the converter.
    pub fn new(pin: &Pin<'_>) -> Option<Self> {
        let io = Io::named(pin.pin).filter(|io| io.0 >= FIRST)?;
        io.analog();
        Some(Self(io.0 - FIRST))
    }
}

/// The converter, running.
pub struct Converter;

impl Converter {
    /// Starts it.
    pub fn new() -> Self {
        let adc = blocks().ADC;
        adc.cs().write(|w| w.en().set_bit());
        while adc.cs().read().ready().bit_is_clear() {}
        Self
    }

    /// Before a round of measures: nothing to know on this chip.
    pub fn begin(&mut self) {}

    /// The voltage of a channel, V; it takes 2 µs.
    pub fn read(&self, channel: Channel) -> f32 {
        let adc = blocks().ADC;
        adc.cs().write(|w| {
            // SAFETY: one of the four pins of the converter.
            unsafe { w.ainsel().bits(channel.0) };
            w.en().set_bit();
            w.start_once().set_bit()
        });
        while adc.cs().read().ready().bit_is_clear() {}
        f32::from(adc.result().read().result().bits()) / 4095.0 * SUPPLY
    }
}
