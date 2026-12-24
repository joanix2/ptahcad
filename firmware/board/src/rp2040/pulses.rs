//! The pulses of the servos, on pins or behind chains: once told, they go on by themselves.

use heapless::Vec;
use ptahcad_core::brain::Outputs;
use ptahcad_core::chain::LONGEST;
use ptahcad_core::program::{At, CHAINS, Pin, Program, SERVOS, Wire};

use super::{HZ, blocks, chain::Chain, pins::Io};
use crate::Refused;

/// One of the two outputs of a counter that goes round.
#[derive(Clone, Copy)]
struct Pulse {
    counter: usize,
    second: bool,
    per_us: f32,
}

impl Pulse {
    /// A pulse every `period` ms on a pin; none until it is told how long they are.
    fn new(pin: &Pin<'_>, period: f32) -> Option<Self> {
        let cycles = (period * (HZ / 1000) as f32) as u32;
        let divide = u8::try_from(cycles / 0x1_0000 + 1).ok()?;
        pin.function.strip_prefix("PWM")?;
        let io = Io::named(pin.pin)?;
        let (counter, second) = (usize::from(io.0 / 2 % 8), io.0 % 2 != 0);
        let pwm = blocks().PWM;
        let round = pwm.ch(counter);
        // SAFETY: any count will do.
        unsafe {
            round.div().write(|w| w.int().bits(divide));
            round
                .top()
                .write(|w| w.bits(cycles / u32::from(divide) - 1));
        }
        round.csr().write(|w| w.en().set_bit());
        Io::function(pin)?;
        Some(Self {
            counter,
            second,
            per_us: HZ as f32 / f32::from(divide) / 1e6,
        })
    }

    /// How long the pulses are, µs; `None`: no pulse. The next one has this length.
    fn set(&self, us: Option<f32>) {
        let count = (us.unwrap_or(0.0) * self.per_us + 0.5) as u16;
        let pwm = blocks().PWM;
        // SAFETY: any count will do.
        pwm.ch(self.counter).cc().modify(|_, w| unsafe {
            if self.second {
                w.b().bits(count)
            } else {
                w.a().bits(count)
            }
        });
    }
}

/// The pulses of all the servos.
#[derive(Default)]
pub struct Pulses {
    pins: [Option<Pulse>; SERVOS],
    places: [Option<(u8, u8)>; SERVOS], // the chain and the output of each servo
    chains: Vec<Chain, CHAINS>,
}

impl Pulses {
    /// Prepares what makes them.
    pub fn start(&mut self, p: &Program<'static>) -> Result<(), Refused> {
        for (k, servo) in p.servos.iter().enumerate() {
            let Wire::Pulses { at, period, .. } = servo.wire else {
                continue;
            };
            match at {
                At::Pin(pin) => {
                    let made = Pulse::new(&pin, period);
                    let why = "no pulse of the chip on this pin";
                    self.pins[k] = Some(made.ok_or((pin.net, why))?);
                }
                At::Place { on, place } => self.places[k] = Some((on as u8, place)),
            }
        }
        for (k, chain) in p.chains.iter().enumerate() {
            let pulses = p.servos.iter().filter_map(|s| match s.wire {
                Wire::Pulses {
                    at: At::Place { on, .. },
                    low,
                    high,
                    period,
                    ..
                } if on == k => Some((low.max(high), period)),
                _ => None,
            });
            let (longest, period) = pulses.fold((0.0, 20.0), |(l, _), (pulse, period)| {
                (f32::max(l, pulse), period)
            });
            let _ = self.chains.push(Chain::new(k, chain, longest, period)?);
        }
        Ok(())
    }

    /// The pulses that have just changed.
    pub fn put(&mut self, out: &Outputs) {
        for (k, pulse) in self.pins.iter().enumerate() {
            if let Some(pulse) = pulse
                && out.fresh >> k & 1 != 0
            {
                pulse.set(out.pulses[k]);
            }
        }
        for (c, chain) in self.chains.iter_mut().enumerate() {
            let mut pulses = [None; LONGEST];
            let mut fresh = false;
            for (k, place) in self.places.iter().enumerate() {
                if let Some((on, place)) = *place
                    && usize::from(on) == c
                {
                    pulses[usize::from(place)] = out.pulses[k];
                    fresh |= out.fresh >> k & 1 != 0;
                }
            }
            if fresh {
                chain.tell(&pulses);
            }
        }
    }
}
