//! The pulses of the servos, made by the timers: once told, they go on by themselves.

use ptahcad_core::brain::Outputs;
use ptahcad_core::program::{At, Pin, Program, SERVOS, Wire};
use stm32_metapac::timer::{TimAdv, vals::Ocm};

use super::{HZ, address, brakes, feed, pins::Io};
use crate::Refused;

/// The output of a timer. All the timers have the same registers at the same places; the
/// small ones have fewer.
#[derive(Clone, Copy)]
struct Pulse {
    timer: TimAdv,
    channel: usize,
    per_us: f32,
}

/// `TIM1_CH2N`: the timer, its channel from 0, and whether this is its second output.
fn output(function: &str) -> Option<(&str, usize, bool)> {
    let (timer, channel) = function.split_once('_')?;
    let channel = channel.strip_prefix("CH")?;
    let second = channel.ends_with('N');
    let channel: usize = channel.trim_end_matches('N').parse().ok()?;
    (1..=4)
        .contains(&channel)
        .then_some((timer, channel - 1, second))
}

impl Pulse {
    /// A pulse every `period` ms on a pin; none until it is told how long they are.
    fn new(pin: &Pin<'_>, period: f32) -> Option<Self> {
        let (name, channel, second) = output(pin.function)?;
        let at = address(name)?;
        feed(name);
        // SAFETY: the address of a timer of this chip.
        let timer = unsafe { TimAdv::from_ptr(at as *mut ()) };
        let cycles = (period * (HZ / 1000) as f32) as u32;
        let divide = cycles / 0x1_0000 + 1;
        timer.psc().write_value((divide - 1) as u16);
        timer
            .arr()
            .write(|w| w.set_arr((cycles / divide - 1) as u16));
        timer.ccmr_output(channel / 2).modify(|w| {
            w.set_ocm(channel % 2, Ocm::PWM_MODE1);
            w.set_ocpe(channel % 2, true); // a new length waits for the next pulse
        });
        timer.ccer().modify(|w| {
            if second {
                w.set_ccne(channel, true);
            } else {
                w.set_cce(channel, true);
            }
        });
        if brakes(name) {
            timer.bdtr().modify(|w| w.set_moe(true));
        }
        timer.egr().write(|w| w.set_ug(true));
        timer.cr1().modify(|w| {
            w.set_arpe(true);
            w.set_cen(true);
        });
        Io::function(pin)?;
        let per_us = HZ as f32 / divide as f32 / 1e6;
        Some(Self {
            timer,
            channel,
            per_us,
        })
    }

    /// How long the pulses are, µs; `None`: no pulse.
    fn set(&self, us: Option<f32>) {
        let count = (us.unwrap_or(0.0) * self.per_us + 0.5) as u16;
        self.timer.ccr(self.channel).write(|w| w.set_ccr(count));
    }
}

/// The pulses of all the servos.
#[derive(Default)]
pub struct Pulses([Option<Pulse>; SERVOS]);

impl Pulses {
    /// Prepares the timers of the board.
    pub fn start(&mut self, p: &Program<'static>) -> Result<(), Refused> {
        if let Some(chain) = p.chains.first() {
            return Err((chain.data.net, "this chip does not drive chains"));
        }
        for (pulse, servo) in self.0.iter_mut().zip(&p.servos) {
            if let Wire::Pulses {
                at: At::Pin(pin),
                period,
                ..
            } = servo.wire
            {
                let made = Pulse::new(&pin, period);
                *pulse = Some(made.ok_or((pin.net, "no timer of the chip on this pin"))?);
            }
        }
        Ok(())
    }

    /// The pulses that have just changed.
    pub fn put(&mut self, out: &Outputs) {
        for (k, pulse) in self.0.iter().enumerate() {
            if let Some(pulse) = pulse
                && out.fresh >> k & 1 != 0
            {
                pulse.set(out.pulses[k]);
            }
        }
    }
}
