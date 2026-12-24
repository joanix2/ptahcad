//! Two wires for devices: a block of the chip speaks on them by itself. Nothing here waits
//! for a device, which may hold the wires for as long as it likes.

use ptahcad_core::program::{Pin, Pull};
use ptahcad_core::talk::Ended;
use rp2040_hal::pac::{I2C0, I2C1, i2c0::RegisterBlock};

use super::{HZ, blocks, pins::Io};

/// What a device takes at most, and what the counters of the block can still count.
const SPEEDS: core::ops::RangeInclusive<u32> = 10_000..=400_000;
/// Half a period of the clock when the program makes it by hand, 5 µs: any device follows.
const HALF: u32 = HZ / 200_000;
/// After as many clocks, a device has said its byte, and leaves the data for the answer.
const CLOCKS: usize = 9;
/// Why the block gave up: nobody has this number.
const NOBODY: u32 = 1;
/// The device did not take a byte.
const REFUSED: u32 = 1 << 3;
/// All the reasons, beside a count.
const REASONS: u32 = 0x1_FFFF;

/// The wires of a plug, and the block that speaks on them.
pub struct I2c {
    block: &'static RegisterBlock,
    reset: u32, // its bit among the blocks that can be put to rest
    data: (Io, u8),
    clock: (Io, u8),
    speed: u32,
}

/// A wire held low by the program, or left: the board pulls it up.
fn wire(io: Io, high: bool) {
    match high {
        true => io.input(Pull::Up),
        false => io.output(false),
    }
    cortex_m::asm::delay(HALF);
}

impl I2c {
    /// The one that both pins belong to, or why there is none.
    pub fn new(data: &Pin<'_>, clock: &Pin<'_>, speed: u32) -> Result<Self, &'static str> {
        let (block, reset) = match (data.function, clock.function) {
            ("I2C0_SDA", "I2C0_SCL") => (I2C0::ptr(), 1 << 3),
            ("I2C1_SDA", "I2C1_SCL") => (I2C1::ptr(), 1 << 4),
            _ => return Err("the chip has no such plug for devices"),
        };
        if !SPEEDS.contains(&speed) {
            return Err("devices are spoken to from 10 to 400 kHz");
        }
        let named = |pin: &Pin<'_>| Io::named(pin.pin).map(|io| (io, pin.select));
        let (Some(data), Some(clock)) = (named(data), named(clock)) else {
            return Err("the chip has no such pin");
        };
        let two = Self {
            // SAFETY: the address of a block of this chip.
            block: unsafe { &*block },
            reset,
            data,
            clock,
            speed,
        };
        two.start();
        Ok(two)
    }

    /// The block from its reset, at the speed of the plug, then on its wires.
    fn start(&self) {
        let (resets, bit) = (blocks().RESETS, self.reset);
        // SAFETY: the bit of this block, and the others as they are.
        unsafe {
            resets.reset().modify(|r, w| w.bits(r.bits() | bit));
            resets.reset().modify(|r, w| w.bits(r.bits() & !bit));
        }
        while resets.reset_done().read().bits() & bit == 0 {}
        let period = HZ / self.speed;
        let low = period * 3 / 5; // the wires are slow to rise: more time low than high
        let (low, high) = (low as u16, (period - low) as u16);
        self.block.ic_con().write(|w| {
            w.master_mode().enabled();
            w.ic_slave_disable().slave_disabled();
            // Up to 100 kHz, a new start needs more time: the block makes it from the same counts.
            match self.speed {
                ..=100_000 => w.speed().standard(),
                _ => w.speed().fast(),
            };
            w.ic_restart_en().enabled();
            w.tx_empty_ctrl().enabled(); // "nothing left" once the last byte is said
            w.rx_fifo_full_hld_ctrl().enabled() // the device waits when nobody listens
        });
        // SAFETY: counts of the clock of the processor, within what the registers hold.
        unsafe {
            let b = self.block;
            b.ic_ss_scl_lcnt().write(|w| w.ic_ss_scl_lcnt().bits(low));
            b.ic_ss_scl_hcnt().write(|w| w.ic_ss_scl_hcnt().bits(high));
            b.ic_fs_scl_lcnt().write(|w| w.ic_fs_scl_lcnt().bits(low));
            b.ic_fs_scl_hcnt().write(|w| w.ic_fs_scl_hcnt().bits(high));
            // Shorter than 50 ns, it is noise.
            b.ic_fs_spklen()
                .write(|w| w.ic_fs_spklen().bits((HZ / 20_000_000) as u8));
            // A bit stays 300 ns after the clock has fallen.
            let stays = (HZ / 1000 * 3 / 10_000 + 1) as u16;
            b.ic_sda_hold().write(|w| w.ic_sda_tx_hold().bits(stays));
            b.ic_tx_tl().write(|w| w.tx_tl().bits(0));
        }
        for (io, select) in [self.data, self.clock] {
            io.lend(select, Pull::Up);
        }
    }

    /// Takes the wires back: whoever was speaking is told that it is over, and forgets it.
    pub fn free(&self) {
        let (data, clock) = (self.data.0, self.clock.0);
        wire(data, true);
        wire(clock, true);
        // The end, as many times as it takes: a device in the middle of a byte holds the data
        // low for some clocks, and the end is not heard until it leaves it.
        for _ in 0..CLOCKS {
            wire(clock, false);
            wire(data, false);
            wire(clock, true);
            wire(data, true);
            if data.read() {
                break;
            }
        }
        self.start();
    }

    /// Whether nobody holds the wires.
    pub fn idle(&self) -> bool {
        self.data.0.read() && self.clock.0.read()
    }

    /// What follows is for this device.
    pub fn call(&self, address: u8) {
        self.block.ic_enable().write(|w| w.enable().disabled());
        // SAFETY: a number on seven bits.
        self.block
            .ic_tar()
            .write(|w| unsafe { w.ic_tar().bits(address.into()) });
        self.block.ic_enable().write(|w| w.enable().enabled());
    }

    fn room(&self) -> bool {
        self.block.ic_status().read().tfnf().bit_is_set()
    }

    /// Says a byte, the `last` one or not; `false` when it must wait.
    pub fn say(&self, byte: u8, last: bool) -> bool {
        let room = self.room();
        if room {
            // SAFETY: a byte.
            self.block
                .ic_data_cmd()
                .write(|w| unsafe { w.dat().bits(byte).stop().bit(last) });
        }
        room
    }

    /// Asks for a byte, the `last` one or not; `false` when it must wait.
    pub fn ask(&self, last: bool) -> bool {
        let room = self.room();
        if room {
            self.block
                .ic_data_cmd()
                .write(|w| w.cmd().read().stop().bit(last));
        }
        room
    }

    /// A byte that the device said.
    pub fn hear(&self) -> Option<u8> {
        let some = self.block.ic_status().read().rfne().bit_is_set();
        some.then(|| self.block.ic_data_cmd().read().dat().bits())
    }

    /// Whether all is said, and taken: the device waits for the rest.
    pub fn said(&self) -> bool {
        let seen = || self.block.ic_raw_intr_stat().read();
        seen().tx_empty().bit_is_set() && seen().tx_abrt().bit_is_clear()
    }

    /// How it ended, once the wires are free.
    pub fn ended(&self) -> Option<Ended> {
        let seen = self.block.ic_raw_intr_stat().read();
        let why = self.block.ic_tx_abrt_source().read().bits() & REASONS;
        let given_up = seen.tx_abrt().bit_is_set();
        if given_up && why & !(NOBODY | REFUSED) != 0 {
            return Some(Ended::Stuck); // someone else pulls on the wires
        }
        if seen.stop_det().bit_is_clear() {
            return None;
        }
        self.block.ic_clr_stop_det().read();
        self.block.ic_clr_tx_abrt().read();
        Some(match given_up {
            false => Ended::Well,
            true if why & NOBODY != 0 => Ended::Nobody,
            true => Ended::Refused,
        })
    }
}
