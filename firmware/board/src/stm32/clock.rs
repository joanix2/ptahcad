//! Time, from the counter of the processor.

use cortex_m::peripheral::SYST;
use cortex_m::peripheral::syst::SystClkSource;

use super::HZ;

const WHOLE: u32 = 0x00FF_FFFF;

/// Counts the ms.
pub struct Clock {
    last: u32,
    cycles: u32,
    /// Since the start.
    pub ms: u32,
}

impl Clock {
    /// Starts from zero.
    pub fn new() -> Self {
        // SAFETY: nothing else uses this counter, and there is one clock.
        let mut counter = unsafe { cortex_m::Peripherals::steal() }.SYST;
        counter.set_clock_source(SystClkSource::Core);
        counter.set_reload(WHOLE);
        counter.clear_current();
        counter.enable_counter();
        Self {
            last: SYST::get_current(),
            cycles: 0,
            ms: 0,
        }
    }

    /// `true` when a ms has passed: none is lost, as long as this is called ten times a second.
    pub fn tick(&mut self) -> bool {
        let now = SYST::get_current(); // it counts down
        self.cycles += self.last.wrapping_sub(now) & WHOLE;
        self.last = now;
        let passed = self.cycles >= HZ / 1000;
        if passed {
            self.cycles -= HZ / 1000;
            self.ms = self.ms.wrapping_add(1);
        }
        passed
    }

    /// Between two turns of the loop: this chip has no time to spare.
    pub fn rest(&self) {}
}
