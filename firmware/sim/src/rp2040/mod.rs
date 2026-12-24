//! An RP2040 with 2 MB beside it, as on a Raspberry Pi Pico, as its datasheet describes it.
//! What a program of a board uses is there; the use of anything else, or of a block that is
//! still held or without its clock, stops the machine and says so.
//!
//! The addresses are those of the datasheet, written here a second time: they are not those
//! that the program believes. Its time is that of the processor at full speed from the first
//! instruction on: the real chip only starts a little slower.

mod i2c;
mod machines;
mod memory;
mod usb;

use std::collections::{HashMap, VecDeque};

use crate::Chip;
use crate::cpu::{Memory, Stop};
use crate::outside::Outside;
use crate::stm32::{NEVER, number, untouched};
use i2c::I2c;
use machines::{Dma, Pio};
use memory::{Beside, FLASH, ROM, SIZE};
use usb::Usb;

/// The clock, once the program has started it.
const HZ: u64 = 125_000_000;
const PER_US: u64 = HZ / 1_000_000;
const CRYSTAL: u64 = 12_000_000;
const RAM: u32 = 0x2000_0000;
const RAM_SIZE: usize = 264 * 1024;
/// Where the ROM puts the first code of the memory, and the stack under it.
const FIRST: u32 = 0x2004_1F00;
/// Where the text of the board is in the memory, and the room it has.
const TEXT: usize = SIZE - 8 * 1024;
const ROOM: usize = 4096;

const SSI: u32 = 0x1800_0000;
const CLOCKS: u32 = 0x4000_8000;
const RESETS: u32 = 0x4000_C000;
const PSM: u32 = 0x4001_0000;
const IO: u32 = 0x4001_4000;
const IO_BESIDE: u32 = 0x4001_8000;
const PADS: u32 = 0x4001_C000;
const PADS_BESIDE: u32 = 0x4002_0000;
const XOSC: u32 = 0x4002_4000;
const PLL_SYS: u32 = 0x4002_8000;
const PLL_USB: u32 = 0x4002_C000;
const SPI0: u32 = 0x4003_C000;
const SPI1: u32 = 0x4004_0000;
const I2C0: u32 = 0x4004_4000;
const I2C1: u32 = 0x4004_8000;
const ADC: u32 = 0x4004_C000;
const PWM: u32 = 0x4005_0000;
const TIMER: u32 = 0x4005_4000;
const WATCHDOG: u32 = 0x4005_8000;
const DMA: u32 = 0x5000_0000;
const USB_MEMORY: u32 = 0x5010_0000;
const USB: u32 = 0x5011_0000;
const PIO0: u32 = 0x5020_0000;

/// The blocks that are here: their address, their name, and the bit that holds them.
const BLOCKS: [(u32, &str, Option<u32>); 23] = [
    (SSI, "SSI", None),
    (CLOCKS, "CLOCKS", None),
    (RESETS, "RESETS", None),
    (PSM, "PSM", None),
    (IO, "IO_BANK0", Some(5)),
    (IO_BESIDE, "IO_QSPI", Some(6)),
    (PADS, "PADS_BANK0", Some(8)),
    (PADS_BESIDE, "PADS_QSPI", Some(9)),
    (XOSC, "XOSC", None),
    (PLL_SYS, "PLL_SYS", Some(12)),
    (PLL_USB, "PLL_USB", Some(13)),
    (SPI0, "SPI0", Some(16)),
    (SPI1, "SPI1", Some(17)),
    (I2C0, "I2C0", Some(3)),
    (I2C1, "I2C1", Some(4)),
    (ADC, "ADC", Some(0)),
    (PWM, "PWM", Some(14)),
    (TIMER, "TIMER", Some(21)),
    (WATCHDOG, "WATCHDOG", None),
    (DMA, "DMA", Some(2)),
    (USB_MEMORY, "the memory of the USB", Some(24)),
    (USB, "USB", Some(24)),
    (PIO0, "PIO0", Some(10)),
];
/// Every block that can be held.
const ALL: u32 = 0x01FF_FFFF;

const PINS: [&str; 30] = [
    "GP0", "GP1", "GP2", "GP3", "GP4", "GP5", "GP6", "GP7", "GP8", "GP9", "GP10", "GP11", "GP12",
    "GP13", "GP14", "GP15", "GP16", "GP17", "GP18", "GP19", "GP20", "GP21", "GP22", "GP23", "GP24",
    "GP25", "GP26", "GP27", "GP28", "GP29",
];
/// Functions of a pin.
const BY_SPI: u32 = 1;
const BY_I2C: u32 = 3;
const BY_PWM: u32 = 4;
const BY_PROGRAM: u32 = 5;
const BY_PIO0: u32 = 6;
const BY_NOTHING: u32 = 31;

#[derive(Debug, Default)]
struct Spi {
    ready_at: u64,
    heard: VecDeque<u8>,
}

/// A counter that makes two pulses at each turn.
#[derive(Debug, Clone, Copy, Default)]
struct Round {
    running: bool,
    next: u64,
}

/// The chip.
pub struct Rp2040 {
    rom: Vec<u8>,
    ram: Vec<u8>,
    beside: Beside,
    words: HashMap<u32, u32>,
    /// The pins that follow the program, and those that follow the small machines.
    ours: u32,
    theirs: u32,
    /// The pins of each block that speaks on two wires: its data, its clock.
    pairs: [[u32; 2]; 2],
    high: u32, // the pins that are driven high
    low: u32,  // and those that are held low
    out: u32,
    drives: u32,
    spis: [Spi; 2],
    i2cs: [I2c; 2],
    rounds: [Round; 8],
    /// The last measure and the one before, which is still there while the last one is made.
    measured: [u32; 2],
    measures_until: u64,
    crystal_from: Option<u64>,
    ticks_from: Option<u64>,
    alarm: Option<u64>,
    rung: u32,
    bites_at: Option<u64>,
    pending: u32,
    enabled: u32,
    dma: Dma,
    pio: Pio,
    usb: Usb,
    outside: Outside,
}

/// A register of a block that nothing here knows.
fn unknown(name: &str, offset: u32) -> Stop {
    Stop::Fault(format!("{name} is not simulated at {offset:#x}"))
}

impl Rp2040 {
    fn word(&self, at: u32) -> u32 {
        self.words.get(&at).copied().unwrap_or(0)
    }

    /// The block of an address, its offset there, and what a write does there: 0 a plain
    /// write, 1 to change bits, 2 to set them, 3 to clear them.
    fn block(&self, at: u32) -> Result<(u32, &'static str, u32, u32), Stop> {
        let (base, offset, how) = (at & !0x3FFF, at & 0xFFF, at >> 12 & 3);
        let found = BLOCKS.iter().find(|b| b.0 == base);
        let &(_, name, held) =
            found.ok_or_else(|| Stop::Fault(format!("nothing at {at:#010x}")))?;
        if held.is_some_and(|bit| self.word(RESETS) >> bit & 1 != 0) {
            return Err(Stop::Fault(format!("{name} is used while it is held")));
        }
        Ok((base, name, offset, how))
    }

    /// The turns of a PLL in a second, once it has locked.
    fn locks(&self, base: u32) -> Option<u64> {
        let times = u64::from(self.word(base + 8) & 0xFFF);
        let turns = CRYSTAL * times / u64::from((self.word(base) & 63).max(1));
        let runs = self.word(base + 4) & 0b10_0001 == 0 && self.stable();
        (runs && (750_000_000..=1_600_000_000).contains(&turns)).then_some(turns)
    }

    /// The frequency that a PLL gives.
    fn pll(&self, base: u32) -> Option<u64> {
        let post = self.word(base + 12);
        let divide = (post >> 16 & 7) * (post >> 12 & 7);
        let gives = self.word(base + 4) >> 3 & 1 == 0 && divide > 0;
        let turns = self.locks(base).filter(|_| gives)?;
        Some(turns / u64::from(divide))
    }

    /// The crystal beats: a ms after it was asked to.
    fn stable(&self) -> bool {
        self.crystal_from
            .is_some_and(|from| self.outside.now >= from + HZ / 1000)
    }

    /// Whether a clock of the chip runs from the PLL of the USB, at 48 MHz.
    fn at_48_mhz(&self, control: u32) -> bool {
        let control = self.word(CLOCKS + control);
        control >> 11 & 1 != 0 && control >> 5 & 7 == 0 && self.pll(PLL_USB) == Some(48_000_000)
    }

    /// Since the timer has its tick, µs.
    fn micros(&self) -> u64 {
        self.ticks_from
            .map_or(0, |from| (self.outside.now - from) / PER_US)
    }

    // ---- pins --------------------------------------------------------------------------------

    fn function(&self, pin: u32) -> u32 {
        self.word(IO + 8 * pin + 4) & 31
    }

    fn pad(&self, pin: u32) -> u32 {
        self.words
            .get(&(PADS + 4 + 4 * pin))
            .copied()
            .unwrap_or(0x56)
    }

    /// Who drives each pin, after a change of their functions.
    fn roles(&mut self) {
        (self.ours, self.theirs, self.pairs) = (0, 0, [[0; 2]; 2]);
        for pin in 0..30 {
            match self.function(pin) {
                BY_PROGRAM => self.ours |= 1 << pin,
                BY_PIO0 => self.theirs |= 1 << pin,
                // Two by two: the data then the clock of the first block, then of the other.
                BY_I2C => self.pairs[(pin / 2 % 2) as usize][(pin % 2) as usize] |= 1 << pin,
                _ => {}
            }
        }
    }

    /// The pins that are driven.
    fn driving(&self) -> u32 {
        self.ours & self.drives | self.theirs & self.pio.drives
    }

    /// Looks at the pins after a change that happened at this time.
    fn show(&mut self, at: u64) -> Result<(), Stop> {
        let levels = self.ours & self.out | self.theirs & self.pio.out;
        let high = self.driving() & levels;
        let mut changed = high ^ self.high;
        self.high = high;
        while changed != 0 {
            let pin = changed.trailing_zeros();
            changed &= changed - 1;
            let up = high >> pin & 1 != 0;
            self.outside.edge(PINS[pin as usize], up, at)?;
        }
        let mut low = self.driving() & !levels;
        for (pins, block) in self.pairs.iter().zip(&self.i2cs) {
            for (wire, held) in pins.iter().zip(block.holds) {
                low |= if held { *wire } else { 0 };
            }
        }
        let mut changed = low ^ self.low;
        self.low = low;
        while changed != 0 {
            let pin = changed.trailing_zeros();
            changed &= changed - 1;
            let held = low >> pin & 1 != 0;
            self.outside.pull(PINS[pin as usize], held, at)?;
        }
        Ok(())
    }

    /// The level of a pin that the chip does not drive.
    fn level(&self, pin: u32) -> bool {
        let there = self.outside.voltage(PINS[pin as usize]);
        there.map_or(self.pad(pin) >> 3 & 1 != 0, |v| {
            v > self.outside.supply / 2.0
        })
    }

    /// What a block that speaks on two wires sees there.
    fn wires(&self, block: usize) -> [bool; 2] {
        self.pairs[block].map(|pins| (0..30).all(|n| pins >> n & 1 == 0 || self.level(n)))
    }

    /// What the program reads on the pins.
    fn levels(&self) -> u32 {
        let driven = self.driving();
        (0..30).fold(0, |all, pin| {
            let level = if driven >> pin & 1 != 0 {
                self.high >> pin & 1 != 0
            } else {
                self.level(pin)
            };
            all | u32::from(level && self.pad(pin) >> 6 & 1 != 0) << pin
        })
    }

    // ---- the registers -----------------------------------------------------------------------

    fn look(&mut self, at: u32, size: u32) -> Result<u32, Stop> {
        let (base, name, offset, how) = self.block(at)?;
        let now = self.outside.now;
        if base == USB_MEMORY {
            let k = offset as usize;
            return Ok(number(&self.usb.memory[k..k + size as usize]));
        }
        if how != 0 || size != 4 {
            return Err(Stop::Fault(format!("a strange read of {name}")));
        }
        Ok(match (base, offset) {
            (SSI, _) => self.beside.look(offset),
            (RESETS, 8) => !self.word(RESETS) & ALL,
            (CLOCKS, 0x38) => 1 << (self.word(CLOCKS + 0x30) & 3),
            (CLOCKS, 0x44) => 1 << (self.word(CLOCKS + 0x3C) & 1),
            (CLOCKS, 0x08 | 0x14 | 0x20 | 0x2C | 0x50 | 0x5C | 0x68 | 0x74) => 1,
            (XOSC, 4) => {
                let runs = u32::from(self.crystal_from.is_some()) << 12;
                runs | u32::from(self.stable()) << 31
            }
            (PLL_SYS | PLL_USB, 0) => {
                let locks = u32::from(self.locks(base).is_some());
                self.word(at) & !(1 << 31) | locks << 31
            }
            (TIMER, 0x28) => self.micros() as u32,
            (TIMER, 0x24) => (self.micros() >> 32) as u32,
            (TIMER, 0x34) => self.rung,
            (TIMER, 0x40) => self.rung & self.word(TIMER + 0x38),
            (ADC, 0) => {
                let on = self.word(at) & 1;
                self.word(at) & !(1 << 2 | 1 << 8)
                    | (on & u32::from(now >= self.measures_until)) << 8
            }
            (ADC, 4) => self.measured[usize::from(now < self.measures_until)],
            (SPI0 | SPI1, _) => self.said(base, offset),
            (I2C0 | I2C1, _) => {
                self.outside.soonest = now; // room for a byte may be what it waited for
                self.i2cs[usize::from(base == I2C1)].look(offset, now)?
            }
            (DMA, _) => self.dma.look(offset).ok_or(unknown(name, offset))?,
            (PIO0, _) => self.pio.look(offset).ok_or(unknown(name, offset))?,
            (USB, _) => self.usb.look(offset),
            _ => self.word(at),
        })
    }

    fn put(&mut self, at: u32, size: u32, value: u32) -> Result<(), Stop> {
        let (base, name, offset, how) = self.block(at)?;
        if base == USB_MEMORY {
            let k = offset as usize;
            self.usb.memory[k..k + size as usize]
                .copy_from_slice(&value.to_le_bytes()[..size as usize]);
            return Ok(());
        }
        if size != 4 {
            return Err(Stop::Fault(format!("a strange write to {name}")));
        }
        let at = base + offset;
        let old = match base {
            PIO0 => self.pio.look(offset).unwrap_or(0),
            USB => self.usb.look(offset),
            _ => self.word(at),
        };
        let value = match how {
            0 => value,
            1 => old ^ value,
            2 => old | value,
            _ => old & !value,
        };
        let now = self.outside.now;
        // What follows may change what happens next.
        self.outside.soonest = now;
        match (base, offset) {
            (SSI, _) => self.beside.put(offset, value)?,
            (RESETS, 0) => {
                self.words.insert(at, value);
                let held = value & !old;
                for &(block, _, bit) in &BLOCKS {
                    if bit.is_some_and(|bit| held >> bit & 1 != 0) {
                        self.words.retain(|at, _| at & !0x3FFF != block);
                    }
                }
                if held >> 24 & 1 != 0 {
                    self.usb = Usb::default();
                }
                for (bit, block) in (3..).zip(&mut self.i2cs) {
                    if held >> bit & 1 != 0 {
                        *block = I2c::default();
                    }
                }
                self.roles();
                self.show(now)?;
            }
            (PSM | PADS_BESIDE, _) => {
                self.words.insert(at, value);
            }
            (IO_BESIDE, _) => {
                self.words.insert(at, value);
                if offset == 0x0C {
                    self.beside.select(value >> 8 & 3);
                }
            }
            (IO, _) => {
                self.words.insert(at, value);
                self.roles();
                self.show(now)?;
            }
            (PADS, _) => {
                self.words.insert(at, value);
            }
            (XOSC, _) => {
                self.words.insert(at, value);
                if offset == 0 && value >> 12 & 0xFFF == 0xFAB {
                    self.crystal_from.get_or_insert(now);
                }
            }
            (CLOCKS | PLL_SYS | PLL_USB, _) => {
                self.words.insert(at, value);
                let fast = self.word(CLOCKS + 0x3C) & 1 != 0;
                if fast && self.pll(PLL_SYS) != Some(HZ) {
                    let why = "the clock of the processor is not the 125 MHz that is expected";
                    return Err(Stop::Fault(why.into()));
                }
            }
            (WATCHDOG, _) => self.watch(offset, value)?,
            (TIMER, 0x10) => {
                self.words.insert(at, value);
                let us = self.micros();
                let left = value.wrapping_sub(us as u32);
                // An alarm for the µs that runs may come too late: then for the next turn.
                let left = if left == 0 { 1 << 32 } else { u64::from(left) };
                let from = self
                    .ticks_from
                    .ok_or(Stop::Fault("the timer has no tick".into()))?;
                self.alarm = Some(from + (us + left) * PER_US);
            }
            (TIMER, 0x34) => self.rung &= !value,
            (TIMER, 0x38) => {
                self.words.insert(at, value);
            }
            (ADC, 0) => self.measure(value)?,
            (SPI0 | SPI1, _) => self.exchange(base, name, offset, value)?,
            (I2C0 | I2C1, _) => self.i2cs[usize::from(base == I2C1)].put(offset, value, now)?,
            (PWM, _) => {
                self.words.insert(at, value);
                let round = (offset / 0x14) as usize;
                if round < 8 && offset % 0x14 == 0 {
                    let running = value & 1 != 0;
                    if running && !self.rounds[round].running {
                        self.rounds[round].next = now;
                    }
                    self.rounds[round].running = running;
                }
            }
            (DMA, _) => {
                self.dma.put(offset, value).ok_or(unknown(name, offset))?;
                self.carry()?;
            }
            (PIO0, _) => {
                self.pio.put(offset, value, now)?;
                self.show(now)?;
                self.carry()?;
            }
            (USB, _) => {
                if !self.at_48_mhz(0x54) {
                    return Err(Stop::Fault("the USB needs its 48 MHz clock".into()));
                }
                self.usb.put(offset, value);
            }
            _ => return Err(unknown(name, offset)),
        }
        Ok(())
    }

    fn watch(&mut self, offset: u32, value: u32) -> Result<(), Stop> {
        let now = self.outside.now;
        self.words.insert(WATCHDOG + offset, value);
        let load = u64::from(self.word(WATCHDOG + 4) & 0xFF_FFFF);
        let bites_at = now + load * PER_US / 2; // it goes down twice in a µs
        match offset {
            0 => {
                if self.word(PSM + 8) & 0x1_FFFC != 0x1_FFFC && value >> 30 != 0 {
                    let why = "the watchdog would leave a part of the chip as it is";
                    return Err(Stop::Fault(why.into()));
                }
                if value >> 31 != 0 {
                    return Err(Stop::Reset);
                }
                let on = value >> 30 & 1 != 0;
                self.bites_at = on.then(|| self.bites_at.unwrap_or(bites_at));
                if on && self.ticks_from.is_none() {
                    return Err(Stop::Fault("the watchdog has no tick".into()));
                }
            }
            4 if self.bites_at.is_some() => {
                self.bites_at = Some(bites_at);
                self.outside.feed();
            }
            0x2C => {
                let crystal = self.word(CLOCKS + 0x30) & 3 == 2 || self.crystal_from.is_some();
                if value >> 9 & 1 != 0 && value & 0x1FF == 12 && crystal {
                    self.ticks_from.get_or_insert(now);
                } else {
                    return Err(Stop::Fault("the tick is not a µs".into()));
                }
            }
            _ => {}
        }
        Ok(())
    }

    fn measure(&mut self, value: u32) -> Result<(), Stop> {
        let now = self.outside.now;
        self.words.insert(ADC, value);
        if value >> 2 & 1 == 0 {
            return Ok(());
        }
        if value & 1 == 0 || !self.at_48_mhz(0x60) || now < self.measures_until {
            let why = "the converter is started before it is ready";
            return Err(Stop::Fault(why.into()));
        }
        let pin = 26 + (value >> 12 & 7);
        let free = pin < 30 && self.pad(pin) & 0b100_1100 == 0 && self.function(pin) == BY_NOTHING;
        if !free {
            let why = "the converter reads a pin that does something else";
            return Err(Stop::Fault(why.into()));
        }
        let volts = self.outside.voltage(PINS[pin as usize]).unwrap_or(0.0);
        let part = volts / self.outside.supply * 4095.0;
        self.measured = [part.round().clamp(0.0, 4095.0) as u32, self.measured[0]];
        self.measures_until = now + 96 * HZ / 48_000_000;
        Ok(())
    }

    // ---- the serial interfaces ---------------------------------------------------------------

    fn exchange(&mut self, base: u32, name: &str, offset: u32, value: u32) -> Result<(), Stop> {
        if offset != 8 {
            self.words.insert(base + offset, value);
            return Ok(());
        }
        let (control, on) = (self.word(base), self.word(base + 4) >> 1 & 1 != 0);
        let divide = u64::from(self.word(base + 0x10)) * (1 + u64::from(control >> 8 & 0xFF));
        if !on || control & 15 != 7 || divide < 2 {
            return Err(Stop::Fault(format!("{name} speaks before it is ready")));
        }
        if HZ / divide > 10_000_000 {
            let why = format!("{name} speaks too fast for the motion sensor");
            return Err(Stop::Fault(why));
        }
        // The pins of an interface go four by four: what it hears, a select, clock, what it says.
        let which = u32::from(base == SPI1);
        let does = |pin: &str, signal: u32| {
            let pin = PINS.iter().position(|p| *p == pin).map(|k| k as u32);
            pin.is_some_and(|n| self.function(n) == BY_SPI && n / 8 % 2 == which && n % 4 == signal)
        };
        let [heard, said] = match &self.outside.sensor {
            Some((_, [_, clock, out, input])) if does(clock, 2) => [does(input, 3), does(out, 0)],
            _ => [false; 2],
        };
        let agrees = matches!(control >> 6 & 3, 0 | 3);
        let mut answer = 0xFF;
        if (heard || said) && agrees {
            let byte = if heard { value as u8 } else { 0xFF };
            answer = self.outside.exchange(byte);
        }
        let now = self.outside.now;
        let spi = &mut self.spis[which as usize];
        spi.heard.push_back(if said { answer } else { 0xFF });
        spi.ready_at = spi.ready_at.max(now) + 8 * divide;
        Ok(())
    }

    fn said(&mut self, base: u32, offset: u32) -> u32 {
        let now = self.outside.now;
        let spi = &mut self.spis[usize::from(base == SPI1)];
        let done = now >= spi.ready_at;
        match offset {
            // Nothing left to say, room for more, something to read, busy.
            0x0C => {
                let some = done && !spi.heard.is_empty();
                0b11 | u32::from(some) << 2 | u32::from(!done) << 4
            }
            8 => spi.heard.pop_front().map_or(0, u32::from),
            _ => self.word(base + offset),
        }
    }

    /// The channels carry all that they can at once.
    fn carry(&mut self) -> Result<(), Stop> {
        if self.dma.busy {
            return Ok(());
        }
        self.dma.busy = true;
        while let Some(job) = self.dma.next(|request| self.pio.room(request)) {
            let (_, from, to, size) = job;
            let word = self.read(from, size)?;
            self.write(to, size, word)?;
            self.dma.done(job);
        }
        self.dma.busy = false;
        Ok(())
    }

    // ---- time --------------------------------------------------------------------------------

    /// A counter starts a new turn: the lengths that wait are taken, and the pulses go out.
    fn round(&mut self, k: usize) {
        let base = PWM + 0x14 * k as u32;
        let divide = u64::from(self.word(base + 4) >> 4 & 0xFF);
        let whole = u64::from(self.word(base + 0x10) & 0xFFFF) + 1;
        let lengths = self.word(base + 0x0C);
        let began = self.rounds[k].next;
        self.rounds[k].next += divide.max(1) * whole;
        for pin in (0..30_u32).filter(|n| (n / 2 % 8) as usize == k) {
            let length = u64::from(lengths >> (16 * (pin % 2)) & 0xFFFF).min(whole);
            if self.function(pin) == BY_PWM && length > 0 {
                self.outside
                    .pulse(PINS[pin as usize], began, length * divide);
            }
        }
    }

    /// The lines that ask for the attention of the processor: the first alarm and the USB.
    fn lines(&self) -> u32 {
        self.rung & self.word(TIMER + 0x38) & 1 | u32::from(self.usb.asks()) << 5
    }

    // ---- what the program itself drives --------------------------------------------------------

    fn direct(&mut self, offset: u32) -> Result<u32, Stop> {
        Ok(match offset {
            0 => 0, // the first processor
            0x04 => self.levels(),
            0x10 => self.out,
            0x20 => self.drives,
            _ => return Err(unknown("SIO", offset)),
        })
    }

    fn drive(&mut self, offset: u32, value: u32) -> Result<(), Stop> {
        let change = |old: u32| match offset & 0xF {
            0 => value,
            4 => old | value,
            8 => old & !value,
            _ => old ^ value,
        };
        match offset {
            0x10 | 0x14 | 0x18 | 0x1C => self.out = change(self.out & 0x3FFF_FFFF),
            0x20 | 0x24 | 0x28 | 0x2C => self.drives = change(self.drives & 0x3FFF_FFFF),
            _ => return Err(unknown("SIO", offset)),
        }
        self.show(self.outside.now)
    }
}

impl Chip for Rp2040 {
    const HZ: u64 = HZ;
    const KNOWS_ITS_SUPPLY: bool = false;
    type Usb = Usb;

    fn new(program: &[u8], text: &str) -> Self {
        assert!(
            program.len() <= TEXT && text.len() <= ROOM,
            "it does not fit"
        );
        let mut flash = program.to_vec();
        flash.resize(TEXT, 0xFF);
        flash.extend(text.as_bytes());
        flash.resize(SIZE, 0xFF);
        Self {
            rom: memory::rom(),
            ram: vec![NEVER; RAM_SIZE],
            beside: Beside::new(flash),
            words: HashMap::new(),
            ours: 0,
            theirs: 0,
            pairs: Default::default(),
            high: 0,
            low: 0,
            out: 0,
            drives: 0,
            spis: Default::default(),
            i2cs: Default::default(),
            rounds: Default::default(),
            measured: [0; 2],
            measures_until: 0,
            crystal_from: None,
            ticks_from: None,
            alarm: None,
            rung: 0,
            bites_at: None,
            pending: 0,
            enabled: 0,
            dma: Dma::default(),
            pio: Pio::default(),
            usb: Usb::default(),
            outside: Outside::new(HZ),
        }
    }

    fn reset(&mut self) -> Result<(u32, u32), Stop> {
        self.words.clear();
        // The ROM has used the memory beside the chip; the rest is held.
        self.words.insert(RESETS, ALL & !(1 << 6 | 1 << 9));
        (self.out, self.drives, self.low) = (0, 0, 0);
        (self.ours, self.theirs, self.pairs) = (0, 0, [[0; 2]; 2]);
        (self.spis, self.i2cs, self.rounds) = Default::default();
        (self.measured, self.measures_until) = ([0; 2], 0);
        (self.crystal_from, self.ticks_from, self.alarm) = (None, None, None);
        (self.rung, self.bites_at) = (0, None);
        (self.pending, self.enabled) = (0, 0);
        (self.dma, self.pio, self.usb) = Default::default();
        self.outside.leave();
        self.show(self.outside.now)?;
        self.outside.reset();
        let first = self.beside.first()?;
        let k = (FIRST - RAM) as usize;
        self.ram[k..k + first.len()].copy_from_slice(&first);
        Ok((FIRST, FIRST | 1))
    }

    fn catch_up(&mut self) -> Result<(), Stop> {
        let now = self.outside.now;
        if self.bites_at.is_some_and(|at| now >= at) {
            self.outside.bites += 1;
            return Err(Stop::Reset);
        }
        if self.alarm.take_if(|at| now >= *at).is_some() {
            self.rung |= 1;
        }
        for k in 0..self.rounds.len() {
            while self.rounds[k].running && self.rounds[k].next <= now {
                self.round(k);
            }
        }
        while let Some(at) = self.pio.next().filter(|at| *at <= now) {
            self.pio.step(at)?;
            self.show(at)?;
            self.carry()?;
        }
        for k in 0..self.i2cs.len() {
            while let Some(at) = self.i2cs[k].next.filter(|at| *at <= now) {
                let wires = self.wires(k);
                self.i2cs[k].step(at, wires)?;
                self.show(at)?;
            }
        }
        let rounds = self.rounds.iter().filter(|r| r.running).map(|r| r.next);
        let [first, second] = [0, 1].map(|k| self.i2cs[k].next);
        let others = [self.bites_at, self.alarm, self.pio.next(), first, second];
        let next = rounds.chain(others.into_iter().flatten()).min();
        self.outside.soonest = next.unwrap_or(u64::MAX);
        Ok(())
    }

    fn outside(&self) -> &Outside {
        &self.outside
    }

    fn outside_mut(&mut self) -> &mut Outside {
        &mut self.outside
    }

    fn usb(&mut self) -> &mut Usb {
        &mut self.usb
    }

    fn pin(&self, name: &str) -> Option<&'static str> {
        PINS.into_iter().find(|p| *p == name)
    }

    fn driven(&self, pin: &str) -> Option<bool> {
        let n = PINS.iter().position(|p| *p == pin)?;
        (self.driving() >> n & 1 != 0).then(|| self.high >> n & 1 != 0)
    }

    fn hang(&mut self, at: u32) {
        self.beside.write((at - FLASH) as usize, 0xE7FE);
    }

    fn untouched(&self) -> usize {
        untouched(&self.ram)
    }
}

impl Memory for Rp2040 {
    const JUMP: u64 = 1;

    fn read(&mut self, at: u32, size: u32) -> Result<u32, Stop> {
        if !at.is_multiple_of(size) {
            return Err(Stop::Fault(format!("a crooked read at {at:#010x}")));
        }
        let (k, n) = (at as usize, size as usize);
        match at {
            RAM..0x2004_2000 => {
                let k = k - RAM as usize;
                Ok(number(&self.ram[k..k + n]))
            }
            FLASH..0x1020_0000 => {
                self.outside.waited += self.beside.cached(at)?;
                Ok(number(self.beside.bytes(at, n)))
            }
            0..ROM => Ok(number(&self.rom[k..k + n])),
            0xD000_0000..0xD000_0200 if size == 4 => self.direct(at - 0xD000_0000),
            0xE000_E100 | 0xE000_E180 => Ok(self.enabled),
            0xE000_E200 | 0xE000_E280 => {
                self.pending |= self.lines();
                Ok(self.pending)
            }
            0xE000_ED00 => Ok(0x410C_C601),
            0xE000_E000..0xE000_F000 => Ok(self.word(at)),
            _ => self.look(at, size),
        }
    }

    fn write(&mut self, at: u32, size: u32, value: u32) -> Result<(), Stop> {
        if !at.is_multiple_of(size) {
            return Err(Stop::Fault(format!("a crooked write at {at:#010x}")));
        }
        let (k, n) = (at as usize, size as usize);
        match at {
            RAM..0x2004_2000 => {
                let k = k - RAM as usize;
                self.ram[k..k + n].copy_from_slice(&value.to_le_bytes()[..n]);
                Ok(())
            }
            FLASH..0x1020_0000 | 0..ROM => Err(Stop::Fault(format!(
                "a write at {at:#010x}, in the program"
            ))),
            0xD000_0000..0xD000_0200 if size == 4 => self.drive(at - 0xD000_0000, value),
            0xE000_E100 => {
                self.enabled |= value;
                Ok(())
            }
            0xE000_E180 => {
                self.enabled &= !value;
                Ok(())
            }
            0xE000_E280 => {
                self.pending &= !value;
                Ok(())
            }
            0xE000_ED0C => {
                let why = "the processor starts again alone, and leaves the rest as it is";
                Err(Stop::Fault(why.into()))
            }
            0xE000_E000..0xE000_F000 => {
                self.words.insert(at, value);
                Ok(())
            }
            _ => self.put(at, size, value),
        }
    }

    fn fetch(&mut self, at: u32) -> Result<u16, Stop> {
        let bytes = match at {
            FLASH..0x1020_0000 => {
                self.outside.waited += self.beside.cached(at)?;
                self.beside.bytes(at, 2)
            }
            RAM..0x2004_2000 => &self.ram[(at - RAM) as usize..][..2],
            0..ROM => &self.rom[at as usize..][..2],
            _ => {
                let why = format!("the program runs away to {at:#010x}");
                return Err(Stop::Fault(why));
            }
        };
        Ok(u16::from_le_bytes([bytes[0], bytes[1]]))
    }

    fn awake(&mut self) -> bool {
        self.pending |= self.lines();
        self.pending & self.enabled != 0
    }

    fn trap(&mut self, which: u8, r: &mut [u32; 16]) -> Result<(), Stop> {
        if r[15] > ROM {
            return Err(Stop::Fault("a breakpoint".into()));
        }
        let page = |at: u32, n: u32| {
            let k = at.checked_sub(RAM).map(|k| k as usize);
            k.and_then(|k| self.ram.get(k..k + n as usize))
        };
        self.outside.waited += self.beside.call(which, r, page)?;
        Ok(())
    }
}
