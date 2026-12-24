//! The program of a PtahCAD board (ADR-035). What it decides is in the crate `ptahcad-core`;
//! `chip` is what is proper to a chip, chosen when the program is built: its clock, its pins,
//! its pulses, its converter, its USB, its memory. The rest is here, the same for all.
//!
//! One loop does everything, without interrupts: nothing happens twice at once, and what
//! runs on the board is what runs on the simulated chip. Every ms the board looks, decides
//! and puts out; in between it talks. A watchdog starts it again if the loop stops, and the
//! servos then have no power.

#![no_std]
#![no_main]

#[cfg(feature = "rp2040")]
#[path = "rp2040/mod.rs"]
mod chip;
#[cfg(feature = "stm32f072")]
#[path = "stm32/mod.rs"]
mod chip;
mod imu;
mod link;
mod measures;
mod plugs;
mod store;
mod wires;

use cortex_m_rt::entry;
use ptahcad_core::brain::{Brain, Inputs, Wish};

use crate::chip::Clock;
use crate::imu::Imu;
use crate::link::Link;
use crate::measures::Measures;
use crate::plugs::Plugs;
use crate::wires::Wires;

/// What the chip cannot do: the net of the board that asks for it, and why.
type Refused = (&'static str, &'static str);

/// What went wrong while the program was running: start again, everything off.
#[panic_handler]
fn panic(_: &core::panic::PanicInfo<'_>) -> ! {
    chip::restart(false)
}

#[entry]
fn main() -> ! {
    static mut BRAIN: Brain<'static> = Brain::new();
    chip::start();
    let mut clock = Clock::new();
    let brain = BRAIN;
    brain.load(store::text());
    if let Some(trims) = store::trims() {
        brain.set_trims(&trims);
    }
    let mut wires = Wires::new(&brain.program);
    let measures = Measures::new(&brain.program);
    let imu = brain.program.imu.map(|imu| Imu::new(&imu)).transpose();
    let plugs = Plugs::new(&brain.program);
    let refused = wires.refused.or(measures.as_ref().err().copied());
    let refused = refused.or(imu.as_ref().err().copied());
    let refused = refused.or(plugs.as_ref().err().copied());
    let (mut measures, mut imu) = (measures.ok(), imu.ok().flatten());
    let mut plugs = plugs.ok();
    if let Some((net, why)) = refused {
        brain.refuse(net, why);
        (measures, imu, plugs) = (None, None, None);
    }
    let mut link = Link::new(brain.program.name);
    let mut inputs = Inputs::default();
    chip::watch();
    loop {
        link.poll(brain);
        if let Some(plugs) = &mut plugs {
            plugs.poll(brain, clock.ms);
        }
        if !clock.tick() {
            if !plugs.as_ref().is_some_and(Plugs::busy) {
                clock.rest();
            }
            continue;
        }
        chip::alive();
        if let Some(measures) = &mut measures {
            measures.poll(&mut inputs.volts);
        }
        wires.look(&mut inputs);
        wires.put(brain.tick(clock.ms, &inputs));
        if let Some(imu) = &mut imu
            && let Some((sample, dt)) = imu.poll(clock.ms)
        {
            brain.moved(sample, dt);
        }
        match brain.wish() {
            Some(Wish::Keep) => {
                let well = store::keep(&brain.trims());
                brain.kept(well);
            }
            Some(Wish::Restart) => chip::restart(false),
            Some(Wish::Loader) => chip::restart(true),
            None => {}
        }
    }
}
