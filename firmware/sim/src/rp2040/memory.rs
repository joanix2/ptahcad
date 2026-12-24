//! The memory beside the chip (a W25Q16JV), its cache, and the ROM that starts the chip and
//! writes this memory (datasheet of the RP2040, 2.6.3, 2.8 and 4.10).

use std::collections::VecDeque;

use super::HZ;
use crate::cpu::Stop;

/// Where the processor sees the memory beside, and its size.
pub const FLASH: u32 = 0x1000_0000;
/// 2 MB.
pub const SIZE: usize = 2 * 1024 * 1024;
/// The size of the ROM.
pub const ROM: u32 = 0x4000;

/// Where the ROM keeps its functions.
const TABLE: usize = 0x100;
const LOOKUP: usize = 0x200;
const FUNCTIONS: usize = 0x300;
/// The names of the functions that are here, in the order of [`Beside::call`].
const NAMES: [&[u8; 2]; 6] = [b"IF", b"EX", b"RE", b"RP", b"FC", b"UB"];
/// The function that finds the others in the table: `r0` is the table, `r1` the name.
const FINDS: [u16; 11] = [
    0x8802, //       ldrh r2, [r0]
    0x2A00, //       cmp r2, #0
    0xD003, //       beq none
    0x428A, //       cmp r2, r1
    0xD003, //       beq found
    0x3004, //       adds r0, #4
    0xE7F8, //       b the start
    0x2000, // none: movs r0, #0
    0x4770, //       bx lr
    0x8840, // found: ldrh r0, [r0, #2]
    0x4770, //       bx lr
];

/// Two lines of 8 bytes for each of its places.
const PLACES: usize = 1024;
/// What a line takes to come, cycles: 28 beats of a clock at half the speed.
const MISSES: u64 = 56;
/// How long the memory may take to erase a sector and to write a page, µs, at worst.
const ERASES: u64 = 400_000;
const WRITES: u64 = 3_000;
/// Its number.
const NUMBER: [u8; 8] = [0xE6, 0x60, 0x58, 0x38, 0x83, 0x2C, 0x51, 0x27];

/// The ROM: pointers at its start, a table of functions, and functions that are breakpoints:
/// the machine does by itself what they do.
pub fn rom() -> Vec<u8> {
    let mut out = vec![0; ROM as usize];
    let mut put = |at: usize, half: u16| out[at..at + 2].copy_from_slice(&half.to_le_bytes());
    put(0x14, TABLE as u16);
    put(0x18, LOOKUP as u16 | 1);
    for (k, name) in NAMES.iter().enumerate() {
        let at = FUNCTIONS + 4 * k;
        put(TABLE + 4 * k, u16::from_le_bytes(**name));
        put(TABLE + 4 * k + 2, at as u16 | 1);
        put(at, 0xBE00 | k as u16); // a breakpoint
        put(at + 2, 0x4770); // and back
    }
    for (k, &half) in FINDS.iter().enumerate() {
        put(LOOKUP + 2 * k, half);
    }
    out
}

/// The check of the first code (2.8.1.3.1).
fn check(bytes: &[u8]) -> u32 {
    bytes.iter().fold(0xFFFF_FFFF, |crc, &b| {
        (0..8).fold(crc ^ u32::from(b) << 24, |crc, _| {
            crc << 1 ^ if crc >> 31 != 0 { 0x04C1_1DB7 } else { 0 }
        })
    })
}

/// The memory beside the chip, and what links it to the processor.
#[derive(Debug)]
pub struct Beside {
    bytes: Vec<u8>,
    /// The processor sees it.
    seen: bool,
    /// It listens to orders.
    listens: bool,
    lines: Vec<[u32; 2]>,
    recent: Vec<u8>,
    registers: [u32; 64],
    order: Vec<u8>,
    answers: VecDeque<u32>,
}

impl Beside {
    /// With this inside.
    pub fn new(bytes: Vec<u8>) -> Self {
        Self {
            bytes,
            seen: false,
            listens: false,
            lines: vec![[u32::MAX; 2]; PLACES],
            recent: vec![0; PLACES],
            registers: [0; 64],
            order: Vec::new(),
            answers: VecDeque::new(),
        }
    }

    /// The chip starts: the first code, if its check is right.
    pub fn first(&mut self) -> Result<Vec<u8>, Stop> {
        (self.seen, self.listens) = (false, true);
        self.lines.fill([u32::MAX; 2]);
        self.registers = [0; 64];
        let (first, sum) = self.bytes[..256].split_at(252);
        if check(first).to_le_bytes() != *sum {
            let why = "the first code of the memory is not right: the chip waits for a program";
            return Err(Stop::Fault(why.into()));
        }
        Ok(self.bytes[..256].to_vec())
    }

    /// Bytes, as the processor sees them.
    pub fn bytes(&self, at: u32, n: usize) -> &[u8] {
        &self.bytes[(at - FLASH) as usize..][..n]
    }

    /// Puts an instruction somewhere.
    pub fn write(&mut self, at: usize, half: u16) {
        self.bytes[at..at + 2].copy_from_slice(&half.to_le_bytes());
    }

    /// The processor reads there: the cycles that it waits.
    pub fn cached(&mut self, at: u32) -> Result<u64, Stop> {
        let line = at >> 3;
        let place = line as usize % PLACES;
        let ways = &mut self.lines[place];
        if ways[0] == line || ways[1] == line {
            self.recent[place] = u8::from(ways[1] == line);
            return Ok(0);
        }
        if !self.seen {
            let why = format!("a read at {at:#010x}, in a memory that is being used");
            return Err(Stop::Fault(why));
        }
        let old = 1 - self.recent[place];
        ways[usize::from(old)] = line;
        self.recent[place] = old;
        Ok(MISSES)
    }

    // ---- the link ------------------------------------------------------------------------------

    /// Reads a register of the link.
    pub fn look(&mut self, offset: u32) -> u32 {
        match offset {
            // Nothing left to say, room for more, something to read.
            0x28 => 0b110 | u32::from(!self.answers.is_empty()) << 3,
            0x60 => self.answers.pop_front().unwrap_or(0),
            _ => self.registers[(offset / 4) as usize % 64],
        }
    }

    /// Writes a register of the link.
    pub fn put(&mut self, offset: u32, value: u32) -> Result<(), Stop> {
        if offset == 0x60 {
            if !self.listens {
                return Err(Stop::Fault("an order to a memory that is read".into()));
            }
            let answer = self.say(value as u8);
            self.answers.push_back(u32::from(answer));
            return Ok(());
        }
        self.registers[(offset / 4) as usize % 64] = value;
        if offset == 8 {
            self.order.clear();
            self.answers.clear();
            // Four wires, and addresses without an order before them: the processor sees it.
            let (frames, order) = (self.registers[0], self.registers[0xF4 / 4]);
            let four = frames >> 21 & 3 == 2;
            self.seen = value & 1 != 0 && four && order >> 8 & 3 == 0 && order & 3 == 2;
            self.listens = !self.seen;
        }
        Ok(())
    }

    /// The wire that selects the memory: 0 the link does it, 2 low, 3 high.
    pub fn select(&mut self, how: u32) {
        if how != 2 {
            self.order.clear();
        }
    }

    /// A byte of an order, and what the memory says meanwhile.
    fn say(&mut self, byte: u8) -> u8 {
        self.order.push(byte);
        let k = self.order.len();
        match self.order[0] {
            0x35 if k > 1 => 2,                            // its four wires work
            0x4B if (6..14).contains(&k) => NUMBER[k - 6], // its number
            _ => 0xFF,
        }
    }

    /// A function of the ROM; the cycles that it takes.
    pub fn call<'a>(
        &mut self,
        which: u8,
        r: &[u32; 16],
        page: impl Fn(u32, u32) -> Option<&'a [u8]>,
    ) -> Result<u64, Stop> {
        let wrong = |why: &str| Err(Stop::Fault(format!("the ROM {why}")));
        let (at, count) = (r[0] as usize, r[2] as usize);
        match which {
            0 => self.seen = false,
            1 => {
                (self.seen, self.listens) = (false, true);
                self.registers[0] = 7 << 16; // one byte at a time, on one wire
            }
            2 | 3 if self.seen => return wrong("writes a memory that is read"),
            2 => {
                let count = r[1] as usize;
                if !at.is_multiple_of(4096) || !count.is_multiple_of(4096) || at + count > SIZE {
                    return wrong("erases a part of a sector");
                }
                self.bytes[at..at + count].fill(0xFF);
                return Ok(count as u64 / 4096 * ERASES * HZ / 1_000_000);
            }
            3 => {
                let Some(data) = page(r[1], r[2]) else {
                    return wrong("writes what is in the memory that it writes");
                };
                if !at.is_multiple_of(256) || !count.is_multiple_of(256) || at + count > SIZE {
                    return wrong("writes a part of a page");
                }
                for (b, new) in self.bytes[at..at + count].iter_mut().zip(data) {
                    *b &= new;
                }
                return Ok(count as u64 / 256 * WRITES * HZ / 1_000_000);
            }
            4 => {
                self.lines.fill([u32::MAX; 2]);
                self.order.clear();
            }
            5 => return Err(Stop::Loader),
            _ => return wrong("has no such function"),
        }
        Ok(100)
    }
}
