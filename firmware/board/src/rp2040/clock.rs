//! Time, from the timer of the chip, and sleep until the next ms or the next word on the USB.

use cortex_m::peripheral::NVIC;
use rp2040_hal::pac::Interrupt::{TIMER_IRQ_0, USBCTRL_IRQ};

use super::blocks;

/// Counts the ms.
pub struct Clock {
    next: u32, // µs
    /// Since the start.
    pub ms: u32,
}

fn now() -> u32 {
    blocks().TIMER.timerawl().read().bits()
}

impl Clock {
    /// Starts from zero.
    pub fn new() -> Self {
        blocks().TIMER.inte().write(|w| w.alarm_0().set_bit());
        for wakes in [TIMER_IRQ_0, USBCTRL_IRQ] {
            // SAFETY: interrupts are off for the whole program: they only end a sleep.
            unsafe { NVIC::unmask(wakes) };
        }
        Self {
            next: now().wrapping_add(1000),
            ms: 0,
        }
    }

    /// `true` when a ms has passed; none is lost.
    pub fn tick(&mut self) -> bool {
        let passed = now().wrapping_sub(self.next) < u32::MAX / 2;
        if passed {
            self.next = self.next.wrapping_add(1000);
            self.ms = self.ms.wrapping_add(1);
        }
        passed
    }

    /// Sleeps until the next ms, or until something comes on the USB.
    pub fn rest(&self) {
        let timer = blocks().TIMER;
        timer.intr().write(|w| w.alarm_0().clear_bit_by_one());
        NVIC::unpend(TIMER_IRQ_0);
        NVIC::unpend(USBCTRL_IRQ);
        // SAFETY: any time will do.
        timer.alarm0().write(|w| unsafe { w.bits(self.next) });
        // An alarm set for a time that has just passed would never ring.
        let left = self.next.wrapping_sub(now());
        if (1..=1000).contains(&left) {
            cortex_m::asm::wfi();
        }
    }
}
