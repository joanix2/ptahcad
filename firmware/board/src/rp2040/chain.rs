//! A chain of shift registers, told by one of the small machines of the chip (PIO). The
//! machine reads a list again and again, and nobody has to help it: a channel carries the
//! list to it, and a second channel starts the first one again on the list to read next.
//! To change the pulses, a list that is not being read is written, then becomes the next one.

use core::sync::atomic::{Ordering, compiler_fence};

use ptahcad_core::chain::{CHANGES, Change, LONGEST, Teller};
use ptahcad_core::program::{self, CHAINS};
use rp2040_hal::pac::pio0::SM;

use super::{HZ, blocks, pins::Io};
use crate::Refused;

/// The machine makes one step for this many of the chip: 64 ns, and its clock for the
/// registers is high as long.
const DIVIDE: u32 = 8;
/// One being read, one to read next, and one to write.
const LISTS: usize = 3;
/// The request that is always there.
const AT_ONCE: u8 = 0x3F;

/// A list, and a word that nothing reads: a channel that has finished stands there.
type List = [Change; CHANGES + 1];
static mut LISTS_OF: [[List; LISTS]; CHAINS] = [[[Change {
    outputs: 0,
    steps: 0,
}; CHANGES + 1]; LISTS]; CHAINS];
/// Where the list to read next starts.
static mut NEXT: [u32; CHAINS] = [0; CHAINS];

/// What the machine does for each change: it takes the outputs, says them to the registers
/// from the farthest to the nearest, shows them, and waits (datasheet of the RP2040, 3.4). In
/// all, `7 + 2 * outputs` steps, and those that it is told to wait.
const fn steps(at: u16, outputs: u16) -> [u16; 9] {
    const UP: u16 = 1 << 12; // the clock of the registers
    [
        0x80A0,                 //       pull
        0xE020 | (outputs - 1), //       set x, outputs - 1
        0x6001,                 // each: out pins, 1
        0x0040 | (at + 2) | UP, //       jmp x-- each
        0x80A0,                 //       pull
        0xA027,                 //       mov x, osr
        0xE001,                 //       set pins, 1
        0xE000,                 //       set pins, 0
        0x0040 | (at + 8),      // wait: jmp x-- wait
    ]
}

/// Makes the pin that it starts from an output.
const DRIVE: u16 = 0xE081; // set pindirs, 1

/// A chain at work.
pub struct Chain {
    k: usize,
    outputs: usize,
    teller: Teller,
}

/// The machine of a chain.
fn machine(k: usize) -> &'static SM {
    // SAFETY: the address of the block, that nothing else uses.
    unsafe { &*rp2040_hal::pac::PIO0::ptr() }.sm(k)
}

/// Where a list of a chain starts.
fn list(k: usize, n: usize) -> *mut List {
    // SAFETY: inside the lists. Nothing makes a reference to them: a channel reads them too.
    unsafe { (&raw mut LISTS_OF).cast::<List>().add(k * LISTS + n) }
}

fn next(k: usize) -> *mut u32 {
    // SAFETY: inside the array, read by a channel too.
    unsafe { (&raw mut NEXT).cast::<u32>().add(k) }
}

impl Chain {
    /// Starts the chain `k`, without any pulse, for pulses of `longest` µs at most, every
    /// `period` ms.
    pub fn new(
        k: usize,
        chain: &program::Chain<'static>,
        longest: f32,
        period: f32,
    ) -> Result<Self, Refused> {
        let outputs = chain.outputs;
        let rate = HZ / DIVIDE;
        let teller = Teller {
            per_us: rate as f32 / 1e6,
            least: 7 + 2 * outputs as u32,
            turn: (period * (rate / 1000) as f32) as u32,
        };
        if !teller.follows(longest, outputs) {
            return Err((
                chain.data.net,
                "pulses too long or too often for this chain",
            ));
        }
        let name = |pin: &program::Pin<'static>| {
            let block = pin.function == "PIO0";
            let io = Io::named(pin.pin).filter(|_| block);
            io.ok_or((pin.net, "a chain is told by pins of the block PIO0"))
        };
        let (data, clock, latch) = (name(&chain.data)?, name(&chain.clock)?, name(&chain.latch)?);

        let (pio, sm) = (blocks().PIO0, machine(k));
        let program = steps(9 * k as u16, outputs as u16);
        // SAFETY: values of the datasheet, on a machine that is stopped.
        unsafe {
            for (n, &step) in program.iter().enumerate() {
                pio.instr_mem(9 * k + n).write(|w| w.bits(step.into()));
            }
            sm.sm_clkdiv().write(|w| w.int().bits(DIVIDE as u16));
            sm.sm_execctrl().write(|w| {
                w.wrap_bottom().bits(9 * k as u8);
                w.wrap_top().bits(9 * k as u8 + 8)
            });
            sm.sm_shiftctrl().write(|w| w.out_shiftdir().clear_bit());
            for io in [data, clock, latch] {
                sm.sm_pinctrl().write(|w| {
                    w.set_base().bits(io.0);
                    w.set_count().bits(1)
                });
                sm.sm_instr().write(|w| w.bits(DRIVE.into()));
            }
            sm.sm_pinctrl().write(|w| {
                w.out_base().bits(data.0);
                w.out_count().bits(1);
                w.set_base().bits(latch.0);
                w.set_count().bits(1);
                w.sideset_base().bits(clock.0);
                w.sideset_count().bits(1)
            });
            sm.sm_instr().write(|w| w.bits(9 * k as u32)); // a jump to the first step
        }
        for pin in [&chain.data, &chain.clock, &chain.latch] {
            Io::function(pin);
        }

        let mut out = Self { k, outputs, teller };
        out.write(0, &[None; LONGEST]);
        out.carry();
        // SAFETY: a bit for each machine.
        pio.ctrl()
            .modify(|r, w| unsafe { w.sm_enable().bits(r.sm_enable().bits() | 1 << k) });
        Ok(out)
    }

    /// Starts the two channels.
    fn carry(&self) {
        let (dma, pio) = (blocks().DMA, blocks().PIO0);
        let (carries, again) = (dma.ch(2 * self.k), dma.ch(2 * self.k + 1));
        // SAFETY: addresses of the lists and of the blocks of this chip.
        unsafe {
            again
                .ch_read_addr()
                .write(|w| w.bits(next(self.k) as usize as u32));
            let starts = carries.ch_al3_read_addr_trig().as_ptr() as usize as u32;
            again.ch_write_addr().write(|w| w.bits(starts));
            again.ch_trans_count().write(|w| w.bits(1));
            again.ch_al1_ctrl().write(|w| {
                // Without a start: it waits for the end of the other channel.
                w.bits(Self::settings(false, 2 * self.k as u32 + 1, AT_ONCE))
            });
            carries
                .ch_read_addr()
                .write(|w| w.bits(list(self.k, 0) as usize as u32));
            let to = pio.txf(self.k).as_ptr() as usize as u32;
            carries.ch_write_addr().write(|w| w.bits(to));
            carries
                .ch_trans_count()
                .write(|w| w.bits(2 * (self.outputs as u32 + 2)));
            carries
                .ch_ctrl_trig()
                .write(|w| w.bits(Self::settings(true, 2 * self.k as u32 + 1, self.k as u8)));
        }
    }

    /// The settings of a channel of words: whether it goes along what it reads, the channel
    /// that it starts at its end, and what it waits for between two words.
    const fn settings(along: bool, then: u32, paced: u8) -> u32 {
        const ON: u32 = 1;
        const FIRST: u32 = 1 << 1;
        const WORDS: u32 = 2 << 2;
        const QUIET: u32 = 1 << 21;
        ON | FIRST | WORDS | (along as u32) << 4 | then << 11 | (paced as u32) << 15 | QUIET
    }

    fn write(&mut self, n: usize, pulses: &[Option<f32>]) {
        let changes = self.teller.changes(&pulses[..self.outputs]);
        for (k, change) in changes.iter().enumerate() {
            let told = Change {
                // The machine says the highest bit first.
                outputs: change.outputs << (32 - self.outputs),
                steps: change.steps - self.teller.least,
            };
            // SAFETY: a list has room for all the changes, and this one is not being read.
            unsafe { list(self.k, n).cast::<Change>().add(k).write_volatile(told) };
        }
        compiler_fence(Ordering::SeqCst); // the list is whole before it is the next one
        // SAFETY: a word that a channel reads at once.
        unsafe { next(self.k).write_volatile(list(self.k, n) as usize as u32) };
    }

    /// The pulse of each output, µs, from the next turn on.
    pub fn tell(&mut self, pulses: &[Option<f32>; LONGEST]) {
        let reading = blocks().DMA.ch(2 * self.k).ch_read_addr().read().bits() as usize;
        // SAFETY: this program is the only one to write it.
        let waits = unsafe { next(self.k).read_volatile() } as usize;
        let free = (0..LISTS).find(|&n| {
            let from = list(self.k, n) as usize;
            let there = from..from + size_of::<List>();
            !there.contains(&reading) && waits != from
        });
        if let Some(free) = free {
            self.write(free, pulses);
        }
    }
}
