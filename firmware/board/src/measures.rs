//! The voltages: those on the pins every ms, those behind a switch one after the other.

use heapless::Vec;
use ptahcad_core::program::{At, MUXES, OTHERS, Pin, Program};

use crate::Refused;
use crate::chip::{Channel, Converter, Io};

/// What is said keeps this part of what it was a ms before: the noise goes, and a change is
/// followed in a few ms, however often it is read.
const KEEPS: f32 = 0.75;

/// A switch that brings several voltages to one pin, one at a time.
struct Mux {
    channel: Channel,
    select: Vec<Io, 4>,
    used: u16, // the places that are measured
    here: u8,
}

impl Mux {
    /// Goes to the next place that is measured: its voltage has a ms to come.
    fn next(&mut self) {
        let places = 1 << self.select.len();
        let next = (1..=places).map(|k| (self.here + k) % places);
        if let Some(next) = next.into_iter().find(|k| self.used >> k & 1 != 0) {
            self.here = next;
        }
        for (k, io) in self.select.iter().enumerate() {
            io.set(self.here >> k & 1 != 0);
        }
    }
}

/// Where a measure is read.
#[derive(Clone, Copy)]
enum Source {
    Pin(Channel),
    Place { on: usize, place: u8 },
}

/// The converter, and where each measure is read.
pub struct Measures {
    converter: Converter,
    sources: Vec<Source, OTHERS>,
    muxes: Vec<Mux, MUXES>,
    known: u32, // the measures that were read once
}

impl Source {
    /// How much a reading counts in what is said.
    fn part(self, muxes: &[Mux]) -> f32 {
        let every = match self {
            Self::Pin(_) => 1,
            Self::Place { on, .. } => muxes[on].used.count_ones(),
        };
        1.0 - (0..every).fold(1.0, |kept, _| kept * KEEPS)
    }
}

impl Measures {
    /// Prepares the pins and the converter.
    pub fn new(program: &Program<'static>) -> Result<Self, Refused> {
        let channel = |pin: &Pin<'static>| {
            Channel::new(pin).ok_or((pin.net, "the chip measures nothing on this pin"))
        };
        let mut out = Self {
            converter: Converter::new(),
            sources: Vec::new(),
            muxes: Vec::new(),
            known: 0,
        };
        for m in &program.muxes {
            let mut mux = Mux {
                channel: channel(&m.pin)?,
                select: Vec::new(),
                used: 0,
                here: 0,
            };
            for pin in &m.select {
                let io = Io::named(pin.pin).ok_or((pin.net, "the chip has no such pin"))?;
                io.output(false);
                let _ = mux.select.push(io);
            }
            let _ = out.muxes.push(mux);
        }
        for m in &program.measures {
            let source = match &m.at {
                At::Pin(pin) => Source::Pin(channel(pin)?),
                &At::Place { on, place } => {
                    out.muxes[on].used |= 1 << place;
                    Source::Place { on, place }
                }
            };
            let _ = out.sources.push(source);
        }
        out.muxes.iter_mut().for_each(Mux::next);
        Ok(out)
    }

    /// To be called every ms: the voltages that were measured, V.
    pub fn poll(&mut self, volts: &mut [f32; OTHERS]) {
        if self.sources.is_empty() {
            return;
        }
        self.converter.begin();
        for (k, source) in self.sources.iter().enumerate() {
            let channel = match *source {
                Source::Pin(channel) => channel,
                Source::Place { on, place } if self.muxes[on].here == place => {
                    self.muxes[on].channel
                }
                Source::Place { .. } => continue,
            };
            let now = self.converter.read(channel);
            let known = self.known >> k & 1 != 0;
            let part = if known { source.part(&self.muxes) } else { 1.0 };
            volts[k] += (now - volts[k]) * part;
            self.known |= 1 << k;
        }
        self.muxes.iter_mut().for_each(Mux::next);
    }
}
