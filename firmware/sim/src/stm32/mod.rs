//! An STM32F072: its memory and its peripherals, as the reference manual of the STM32F0x2
//! describes them (RM0091). What a program of a board uses is there; the use of
//! anything else, or of a peripheral without its clock, stops the machine and says so.
//!
//! The addresses, the clocks and the functions of the pins are those that ST publishes, read
//! in the crate `stm32-metapac`: they are not those that the program believes.

use std::collections::HashMap;

use stm32_metapac::metadata::ir::{Array, BitOffset, BlockItemInner};
use stm32_metapac::metadata::{METADATA, PeripheralRegisters};

use crate::Chip;
use crate::cpu::{Memory, Stop};
use crate::outside::Outside;
use usb::Usb;

pub mod usb;

/// The clock, once the program has started it.
const HZ: u64 = 48_000_000;
/// Where the text of the board is in the memory of the chip, and the room it has.
const TEXT: usize = 58 * 1024;
const ROOM: usize = 4096;
const FLASH: u32 = 0x0800_0000;
const RAM: u32 = 0x2000_0000;
const LOADER: u32 = 0x1FFF_C800;
const LOADS: u32 = LOADER + 0x400;
const CALIBRATED: u32 = 0x1FFF_F7BA;
const NUMBER: u32 = 0x1FFF_F7AC;
/// The reference inside the chip, V.
const REFERENCE: f32 = 1.22;
const PAGE: usize = 2048;
/// What the memory holds before the program writes there.
pub(crate) const NEVER: u8 = 0xA5;

/// What a pin may be used for: `("TIM2", "CH3", 2)`.
type Function = (&'static str, &'static str, Option<u8>);

struct Owner {
    name: &'static str,
    base: u32,
    clock: Option<(u32, u32)>, // offset of the register of its clock, and its bit
}

#[derive(Debug, Clone, Default)]
struct Timer {
    running: bool,
    next: u64,         // the next update
    lengths: [u32; 4], // of the pulses of this period, in counts
    period: u64,       // in cycles
}

#[derive(Debug, Default)]
struct Spi {
    ready_at: u64,
    heard: Vec<u8>,
}

#[derive(Debug, Default)]
struct Converter {
    busy_until: u64,
    reading: Option<u32>,
}

/// The chip.
pub struct Stm32 {
    flash: Vec<u8>,
    ram: Vec<u8>,
    words: HashMap<u32, u32>,
    owners: HashMap<u32, Owner>,
    functions: HashMap<&'static str, Vec<Function>>,
    timers: HashMap<&'static str, Timer>,
    spis: HashMap<&'static str, Spi>,
    converter: Converter,
    keys: u8,
    counter_from: u64,
    watchdog: Option<u64>,
    /// The USB, on the side of the chip.
    usb: Usb,
    outside: Outside,
    outputs: HashMap<u32, u32>, // the pins of each port that are high
}

/// The offset of a register in its block, and the bit of one of its fields.
fn field(r: &PeripheralRegisters, register: &str, name: &str) -> Option<(u32, u32)> {
    let block = r.ir.blocks.iter().find(|b| b.name == r.block)?;
    let item = block
        .items
        .iter()
        .find(|i| i.name.eq_ignore_ascii_case(register))?;
    let BlockItemInner::Register(register) = &item.inner else {
        return None;
    };
    let set =
        r.ir.fieldsets
            .iter()
            .find(|s| Some(s.name) == register.fieldset)?;
    let found = set
        .fields
        .iter()
        .find(|f| f.name.eq_ignore_ascii_case(name))?;
    let BitOffset::Regular(at) = &found.bit_offset else {
        return None;
    };
    assert!(!matches!(found.array, Some(Array::Cursed(_))));
    Some((item.byte_offset, at.offset))
}

fn owners() -> HashMap<u32, Owner> {
    let rcc = METADATA.peripherals.iter().find(|p| p.name == "RCC");
    let rcc = rcc.and_then(|p| p.registers.as_ref()).expect("a clock");
    let mut out = HashMap::new();
    for p in METADATA.peripherals {
        let clock = p
            .rcc
            .as_ref()
            .and_then(|r| r.enable.as_ref())
            .and_then(|e| field(rcc, e.register, e.field));
        let base = p.address as u32;
        if base >= 0x4000_0000 && base.is_multiple_of(0x400) {
            let name = p.name;
            out.entry(base >> 10).or_insert(Owner { name, base, clock });
        }
    }
    out
}

fn functions() -> HashMap<&'static str, Vec<Function>> {
    let mut out: HashMap<&'static str, Vec<Function>> = HashMap::new();
    for p in METADATA.peripherals {
        for pin in p.pins {
            out.entry(pin.pin)
                .or_default()
                .push((p.name, pin.signal, pin.af));
        }
    }
    out
}

impl Stm32 {
    fn word(&self, at: u32) -> u32 {
        self.words.get(&at).copied().unwrap_or(0)
    }

    fn base(&self, name: &str) -> u32 {
        self.owners
            .values()
            .find(|o| o.name == name)
            .map_or(0, |o| o.base)
    }

    /// Whether the program has started the 48 MHz clock.
    pub fn fast(&self) -> bool {
        self.word(0x4002_1004) >> 2 & 3 == 3
    }

    // ---- pins ------------------------------------------------------------------------------

    fn mode(&self, pin: &str) -> (u32, u32, u32) {
        let (port, n) = (u32::from(pin.as_bytes()[1] - b'A'), &pin[2..]);
        let (base, n) = (0x4800_0000 + port * 0x400, n.parse::<u32>().unwrap());
        (self.word(base) >> (2 * n) & 3, base, n)
    }

    /// Looks at the outputs of a port after a change.
    fn drive(&mut self, base: u32) -> Result<(), Stop> {
        let (modes, levels) = (self.word(base), self.word(base + 0x14));
        let high = (0..16).fold(0, |out, n| {
            out | u32::from(modes >> (2 * n) & 3 == 1 && levels >> n & 1 != 0) << n
        });
        let old = self.outputs.insert(base, high).unwrap_or(0);
        let port = char::from(b'A' + ((base - 0x4800_0000) / 0x400) as u8);
        for n in (0..16).filter(|n| (old ^ high) >> n & 1 != 0) {
            if let Some(pin) = self.pin(&format!("P{port}{n}")) {
                let now = self.outside.now;
                self.outside.edge(pin, high >> n & 1 != 0, now)?;
            }
        }
        Ok(())
    }

    /// Whether a pin is given to this peripheral.
    fn serves(&self, pin: &str, name: &str, signal: &str) -> bool {
        let (mode, base, n) = self.mode(pin);
        let select = self.word(base + 0x20 + n / 8 * 4) >> (n % 8 * 4) & 15;
        let known = self.functions.get(pin).into_iter().flatten();
        mode == 2
            && known
                .filter(|f| f.0 == name && f.1 == signal)
                .any(|f| f.2 == Some(select as u8))
    }

    fn levels(&self, base: u32) -> u32 {
        let port = char::from(b'A' + ((base - 0x4800_0000) / 0x400) as u8);
        let pulls = self.word(base + 0x0C);
        let outside = |n: u32| {
            let there = self.outside.voltage(&format!("P{port}{n}"));
            there.map_or(pulls >> (2 * n) & 3 == 1, |v| v > self.outside.supply / 2.0)
        };
        (0..16).fold(0, |out, n| {
            let level = match self.word(base) >> (2 * n) & 3 {
                1 => self.word(base + 0x14) >> n & 1 != 0,
                0 => outside(n),
                _ => false,
            };
            out | u32::from(level) << n
        })
    }

    // ---- time ------------------------------------------------------------------------------

    /// A timer starts a new period: the lengths that wait are taken, and the pulses go out.
    fn update(&mut self, name: &'static str) {
        let base = self.base(name);
        let divide = u64::from(self.word(base + 0x28)) + 1;
        let whole = u64::from(self.word(base + 0x2C)) + 1;
        let lengths = [0, 1, 2, 3].map(|k| self.word(base + 0x34 + 4 * k));
        let timer = self.timers.get_mut(name).expect("a timer");
        let began = timer.next;
        timer.period = divide * whole;
        timer.next += timer.period;
        timer.lengths = lengths;
        let brake = METADATA
            .peripherals
            .iter()
            .find(|p| p.name == name)
            .and_then(|p| p.registers.as_ref())
            .is_some_and(|r| r.block.contains("ADV") || r.block.contains("CMP"));
        if brake && self.word(base + 0x44) >> 15 & 1 == 0 {
            return;
        }
        let pins: Vec<_> = self.functions.keys().copied().collect();
        for pin in pins {
            for (k, &length) in lengths.iter().enumerate() {
                for (second, bit) in [("", 0), ("N", 2)] {
                    let on = self.word(base + 0x20) >> (4 * k + bit) & 1 != 0;
                    let modes = self.word(base + 0x18 + 4 * (k as u32 / 2));
                    let pulses = modes >> (8 * (k % 2) + 4) & 7 == 6;
                    let signal = format!("CH{}{second}", k + 1);
                    if on && pulses && length > 0 && self.serves(pin, name, &signal) {
                        self.outside.pulse(pin, began, u64::from(length) * divide);
                    }
                }
            }
        }
    }

    // ---- registers -------------------------------------------------------------------------

    fn owner(&self, at: u32) -> Result<(&'static str, u32), Stop> {
        let owner = self
            .owners
            .get(&(at >> 10))
            .ok_or_else(|| Stop::Fault(format!("nothing at {at:#010x}")))?;
        if let Some((register, bit)) = owner.clock
            && self.word(0x4002_1000 + register) >> bit & 1 == 0
        {
            let name = owner.name;
            return Err(Stop::Fault(format!("{name} is used without its clock")));
        }
        Ok((owner.name, at - owner.base))
    }

    fn look(&mut self, at: u32, size: u32) -> Result<u32, Stop> {
        let (name, offset) = self.owner(at)?;
        let value = match (name, offset) {
            _ if name.starts_with("GPIO") && offset == 0x10 => self.levels(at - 0x10),
            ("USB", _) => u32::from(self.usb.read(offset)),
            ("FLASH", 0x0C) => self.word(at),
            ("ADC1", _) => self.converted(at, offset),
            ("IWDG", 0x0C) => 0,
            _ if name.starts_with("SPI") => self.exchanged(name, at, offset),
            _ => self.word(at & !3) >> (8 * (at & 3)),
        };
        Ok(if size < 4 {
            value & ((1 << (8 * size)) - 1)
        } else {
            value
        })
    }

    fn put(&mut self, at: u32, size: u32, value: u32) -> Result<(), Stop> {
        let (name, offset) = self.owner(at)?;
        // A smaller write leaves the rest of the word as it is.
        let (aligned, shift) = (at & !3, 8 * (at & 3));
        let mask = if size < 4 {
            ((1 << (8 * size)) - 1) << shift
        } else {
            u32::MAX
        };
        let whole = self.word(aligned) & !mask | value << shift & mask;
        match (name, offset) {
            ("RCC", 0x34) => {
                let ready = whole >> 16 & 1;
                self.words.insert(at, whole & !(1 << 17) | ready << 17);
            }
            ("RCC", 0x04) => {
                let slow = self.word(0x4002_2000) & 7 == 0;
                if whole & 3 == 3 && (slow || self.word(0x4002_1034) >> 17 & 1 == 0) {
                    let why = "48 MHz without its source, or without a wait for the memory";
                    return Err(Stop::Fault(why.into()));
                }
                self.words.insert(at, whole & !12 | (whole & 3) << 2);
            }
            ("FLASH", _) => self.memorise(at, offset, whole),
            ("IWDG", 0) => match whole {
                0xCCCC | 0xAAAA if whole == 0xCCCC || self.watchdog.is_some() => {
                    let count = u64::from(self.word(at + 8)).max(1);
                    let divide = 4_u64 << self.word(at + 4).min(6);
                    self.watchdog = Some(self.outside.now + count * divide * HZ / 40_000);
                    self.outside.feed();
                    self.outside.soonest = self.outside.now;
                }
                _ => {}
            },
            ("USB", _) => {
                if !self.fast() {
                    return Err(Stop::Fault("the USB needs the 48 MHz clock".into()));
                }
                self.usb.write(offset, value as u16);
            }
            ("ADC1", _) => self.convert(at, offset, whole)?,
            _ if name.starts_with("GPIO") => {
                let base = at - offset;
                match offset {
                    0x18 => {
                        let old = self.word(base + 0x14);
                        let new = old & !(whole >> 16) | whole & 0xFFFF;
                        self.words.insert(base + 0x14, new);
                    }
                    0x28 => {
                        let old = self.word(base + 0x14);
                        self.words.insert(base + 0x14, old & !whole);
                    }
                    _ => {
                        self.words.insert(aligned, whole);
                    }
                }
                self.drive(base)?;
            }
            _ if name.starts_with("SPI") && offset == 0x0C => {
                self.exchange(name, at, size, value)?
            }
            _ if name.starts_with("TIM") => {
                self.words.insert(aligned, whole);
                let running = self.word(at - offset) & 1 != 0;
                let now = self.outside.now;
                let timer = self.timers.entry(name).or_default();
                if (running && !timer.running) || (offset == 0x14 && whole & 1 != 0) {
                    timer.next = now;
                }
                timer.running = running;
                self.outside.soonest = now;
                if offset == 0x14 {
                    self.words.remove(&aligned);
                }
            }
            ("RCC" | "CRS" | "SYSCFG" | "IWDG", _) => {
                self.words.insert(aligned, whole);
            }
            _ if name.starts_with("SPI") => {
                self.words.insert(aligned, whole);
            }
            _ => {
                return Err(Stop::Fault(format!("{name} is not simulated")));
            }
        }
        Ok(())
    }

    // ---- the converter ---------------------------------------------------------------------

    fn convert(&mut self, at: u32, offset: u32, whole: u32) -> Result<(), Stop> {
        match offset {
            0x08 => {
                let old = self.word(at);
                let mut new = old | whole & 0b101;
                if whole >> 31 != 0 {
                    if old & 1 != 0 {
                        return Err(Stop::Fault("the converter calibrates when it is on".into()));
                    }
                    self.converter.busy_until = self.outside.now + 83 * 4;
                    new |= 1 << 31;
                }
                if whole & 0b100 != 0 {
                    if old & 1 == 0 {
                        return Err(Stop::Fault("the converter starts before it is on".into()));
                    }
                    self.converter.reading = Some(self.reading());
                    let slow = [15, 75, 135, 285, 415, 555, 715, 2395];
                    let sampling = slow[(self.word(at + 0x0C) & 7) as usize] + 125;
                    self.converter.busy_until = self.outside.now + sampling * 4 / 10;
                }
                self.words.insert(at, new);
            }
            0 => {}
            _ => {
                self.words.insert(at, whole);
            }
        }
        Ok(())
    }

    /// What the converter reads on its channel.
    fn reading(&self) -> u32 {
        let base = self.base("ADC1");
        let channel = self.word(base + 0x28).trailing_zeros();
        let volts = if channel == 17 {
            if self.word(base + 0x308) >> 22 & 1 == 0 {
                0.0 // the reference is off
            } else {
                REFERENCE
            }
        } else {
            let signal = format!("IN{channel}");
            let pins = self.functions.iter();
            let pin = pins
                .filter(|(_, all)| all.iter().any(|f| f.0 == "ADC1" && f.1 == signal))
                .map(|(pin, _)| *pin)
                .next();
            let wired = pin.filter(|pin| self.mode(pin).0 == 3);
            wired.and_then(|p| self.outside.voltage(p)).unwrap_or(0.0)
        };
        (volts / self.outside.supply * 4095.0)
            .round()
            .clamp(0.0, 4095.0) as u32
    }

    fn converted(&mut self, at: u32, offset: u32) -> u32 {
        let done = self.outside.now >= self.converter.busy_until;
        let base = at - offset;
        match offset {
            0 => {
                let on = self.word(base + 8) & 1;
                on | u32::from(done && self.converter.reading.is_some()) << 2
            }
            8 if done => {
                let cr = self.word(at) & !(1 << 31 | 1 << 2);
                self.words.insert(at, cr);
                cr
            }
            0x40 if done => self.converter.reading.take().unwrap_or(0),
            _ => self.word(at),
        }
    }

    // ---- the serial interfaces -------------------------------------------------------------

    fn exchange(&mut self, name: &'static str, at: u32, size: u32, value: u32) -> Result<(), Stop> {
        let base = at - 0x0C;
        let (cr1, cr2) = (self.word(base), self.word(base + 4));
        if cr1 >> 6 & 1 == 0 || cr1 >> 2 & 1 == 0 {
            return Err(Stop::Fault(format!("{name} speaks before it is ready")));
        }
        if size != 1 || cr2 >> 8 & 15 != 7 {
            return Err(Stop::Fault(format!("{name} is only simulated with bytes")));
        }
        let wired = |pin: &str, signal: &str| self.serves(pin, name, signal);
        let [heard, said] = match &self.outside.sensor {
            Some((_, [_, clock, out, input])) if wired(clock, "SCK") => {
                [wired(input, "MOSI"), wired(out, "MISO")]
            }
            _ => [false; 2],
        };
        let mut answer = 0xFF;
        if (heard || said) && (cr1 & 3 == 0 || cr1 & 3 == 3) {
            answer = self
                .outside
                .exchange(if heard { value as u8 } else { 0xFF });
        }
        let spi = self.spis.entry(name).or_default();
        spi.heard.push(if said { answer } else { 0xFF });
        spi.ready_at = self.outside.now + 8 * (2 << (cr1 >> 3 & 7));
        Ok(())
    }

    fn exchanged(&mut self, name: &'static str, at: u32, offset: u32) -> u32 {
        let quarter = self.word(at - offset + 4) >> 12 & 1 != 0;
        let now = self.outside.now;
        let spi = self.spis.entry(name).or_default();
        let done = now >= spi.ready_at;
        match offset {
            0x08 => {
                let ready = done && spi.heard.len() >= if quarter { 1 } else { 2 };
                u32::from(ready) | u32::from(done) << 1 | u32::from(!done) << 7
            }
            0x0C if !spi.heard.is_empty() => u32::from(spi.heard.remove(0)),
            _ => self.word(at),
        }
    }

    // ---- the memory that stays -------------------------------------------------------------

    fn memorise(&mut self, at: u32, offset: u32, whole: u32) {
        match (offset, whole) {
            (0x04, 0x4567_0123) => self.keys = 1,
            (0x04, 0xCDEF_89AB) if self.keys == 1 => {
                self.keys = 0;
                let cr = self.word(at + 0x0C);
                self.words.insert(at + 0x0C, cr & !0x80);
            }
            (0x04, _) => self.keys = 0,
            (0x0C, _) => {
                let sr = self.word(at);
                self.words.insert(at, sr & !whole);
            }
            (0x10, _) => {
                let locked = self.word(at) & 0x80 != 0;
                if locked {
                    return;
                }
                self.words.insert(at, whole & !0x40);
                if whole & 0x42 == 0x42 {
                    let page = (self.word(at + 4) - FLASH) as usize / PAGE * PAGE;
                    self.flash[page..page + PAGE].fill(0xFF);
                    self.wait(30_000);
                }
            }
            _ => {
                self.words.insert(at, whole);
            }
        }
    }

    /// The processor waits for the memory, and is told that it is done.
    fn wait(&mut self, us: u64) {
        self.outside.waited += us * HZ / 1_000_000;
        let sr = self.word(0x4002_200C);
        self.words.insert(0x4002_200C, sr | 0x20);
    }

    fn burn(&mut self, at: u32, size: u32, value: u32) -> Result<(), Stop> {
        let cr = self.word(0x4002_2010);
        if size != 2 || cr & 1 == 0 || cr & 0x80 != 0 {
            return Err(Stop::Fault(format!(
                "a write at {at:#010x}, in the program"
            )));
        }
        let k = (at - FLASH) as usize;
        if self.flash[k..k + 2] == [0xFF; 2] || value == 0 {
            self.flash[k..k + 2].copy_from_slice(&(value as u16).to_le_bytes());
            self.wait(54);
        } else {
            let sr = self.word(0x4002_200C);
            self.words.insert(0x4002_200C, sr | 4);
        }
        Ok(())
    }
}

pub(crate) fn number(bytes: &[u8]) -> u32 {
    bytes
        .iter()
        .rev()
        .fold(0, |out, &b| out << 8 | u32::from(b))
}

impl Chip for Stm32 {
    const HZ: u64 = HZ;
    const KNOWS_ITS_SUPPLY: bool = true;
    type Usb = Usb;

    fn new(program: &[u8], text: &str) -> Self {
        let mut flash = program.to_vec();
        assert!(flash.len() <= TEXT && text.len() <= ROOM, "it does not fit");
        flash.resize(TEXT, 0xFF);
        flash.extend(text.as_bytes());
        flash.resize(64 * 1024, 0xFF);
        Self {
            flash,
            ram: vec![NEVER; 16 * 1024],
            words: HashMap::new(),
            owners: owners(),
            functions: functions(),
            timers: HashMap::new(),
            spis: HashMap::new(),
            converter: Converter::default(),
            keys: 0,
            counter_from: 0,
            watchdog: None,
            usb: Usb::default(),
            outside: Outside::new(HZ),
            outputs: HashMap::new(),
        }
    }

    fn reset(&mut self) -> Result<(u32, u32), Stop> {
        self.words.clear();
        for (at, v) in [
            (0x4002_1000, 0x83),        // the first clock runs
            (0x4002_1014, 0x14),        // the memory has its clock
            (0x4002_1034, 0x80),        //
            (0x4002_2010, 0x80),        // the memory is locked
            (0x4800_0000, 0x2800_0000), // the pins of the debugger
            (0x4000_6C04, 0x2022_BB7F), // the clock follows the USB
        ] {
            self.words.insert(at, v);
        }
        self.timers.clear();
        self.spis.clear();
        self.converter = Converter::default();
        self.watchdog = None;
        self.usb.reset();
        let ports: Vec<_> = self.outputs.keys().copied().collect();
        for port in ports {
            self.drive(port)?;
        }
        self.outside.reset();
        Ok((self.read(FLASH, 4)?, self.read(FLASH + 4, 4)?))
    }

    fn catch_up(&mut self) -> Result<(), Stop> {
        let now = self.outside.now;
        if self.watchdog.is_some_and(|until| now >= until) {
            self.outside.bites += 1;
            return Err(Stop::Reset);
        }
        let names: Vec<_> = self.timers.keys().copied().collect();
        for name in names {
            while self.timers[name].running && self.timers[name].next <= now {
                self.update(name);
            }
        }
        let updates = self.timers.values().filter(|t| t.running).map(|t| t.next);
        self.outside.soonest = updates.chain(self.watchdog).min().unwrap_or(u64::MAX);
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
        METADATA.pins.iter().map(|p| p.name).find(|p| *p == name)
    }

    fn driven(&self, pin: &str) -> Option<bool> {
        let (mode, base, n) = self.mode(pin);
        (mode == 1).then(|| self.word(base + 0x14) >> n & 1 != 0)
    }

    fn hang(&mut self, at: u32) {
        let k = (at - FLASH) as usize;
        self.flash[k..k + 2].copy_from_slice(&0xE7FE_u16.to_le_bytes());
    }

    fn untouched(&self) -> usize {
        untouched(&self.ram)
    }
}

/// The longest part of a memory that nothing ever wrote.
pub(crate) fn untouched(ram: &[u8]) -> usize {
    let runs = ram.chunk_by(|a, b| a == b && *a == NEVER);
    let runs = runs.filter(|r| r[0] == NEVER).map(<[u8]>::len);
    runs.max().unwrap_or(0)
}

impl Memory for Stm32 {
    // The memory of the chip is slower than its clock: one more for each jump.
    const JUMP: u64 = 3;

    fn read(&mut self, at: u32, size: u32) -> Result<u32, Stop> {
        if !at.is_multiple_of(size) {
            return Err(Stop::Fault(format!("a crooked read at {at:#010x}")));
        }
        let (k, n) = (at as usize, size as usize);
        match at {
            0..0x1_0000 => Ok(number(&self.flash[k..k + n])),
            FLASH..0x0801_0000 => {
                let k = k - FLASH as usize;
                Ok(number(&self.flash[k..k + n]))
            }
            RAM..0x2000_4000 => {
                let k = k - RAM as usize;
                Ok(number(&self.ram[k..k + n]))
            }
            LOADER => Ok(RAM + 0x4000),
            0x1FFF_C804 => Ok(LOADS | 1),
            CALIBRATED => Ok((REFERENCE / 3.3 * 4095.0).round() as u32),
            NUMBER..0x1FFF_F7B8 => Ok(0x3230_3252 + (at - NUMBER)),
            0x4000_6000..0x4000_6400 => Ok(number(&self.usb.memory[k - 0x4000_6000..][..n])),
            0x4000_0000..0x4800_1800 => self.look(at, size),
            0xE000_E018 => {
                let whole = self.word(0xE000_E014) + 1;
                let past = (self.outside.now - self.counter_from) % u64::from(whole);
                Ok(whole - 1 - past as u32)
            }
            0xE000_ED00 => Ok(0x410C_C200),
            0xE000_E000..0xE000_F000 => Ok(self.word(at)),
            _ => Err(Stop::Fault(format!(
                "a read at {at:#010x}, where nothing is"
            ))),
        }
    }

    fn write(&mut self, at: u32, size: u32, value: u32) -> Result<(), Stop> {
        if !at.is_multiple_of(size) {
            return Err(Stop::Fault(format!("a crooked write at {at:#010x}")));
        }
        let (k, n) = (at as usize, size as usize);
        match at {
            FLASH..0x0801_0000 => return self.burn(at, size, value),
            RAM..0x2000_4000 => {
                let k = k - RAM as usize;
                self.ram[k..k + n].copy_from_slice(&value.to_le_bytes()[..n]);
            }
            0x4000_6000..0x4000_6400 => {
                self.usb.memory[k - 0x4000_6000..][..n].copy_from_slice(&value.to_le_bytes()[..n]);
            }
            0x4000_0000..0x4800_1800 => return self.put(at, size, value),
            0xE000_E018 => self.counter_from = self.outside.now,
            0xE000_ED0C => {
                if value == 0x05FA_0004 {
                    return Err(Stop::Reset);
                }
            }
            0xE000_E000..0xE000_F000 => {
                self.words.insert(at, value);
            }
            _ => {
                let why = format!("a write at {at:#010x}, where nothing is");
                return Err(Stop::Fault(why));
            }
        }
        Ok(())
    }

    fn fetch(&mut self, at: u32) -> Result<u16, Stop> {
        match at {
            FLASH..0x0801_0000 => {
                let k = (at - FLASH) as usize;
                Ok(u16::from_le_bytes([self.flash[k], self.flash[k + 1]]))
            }
            LOADS => Err(Stop::Loader),
            _ => Err(Stop::Fault(format!("the program ran away to {at:#010x}"))),
        }
    }
}
