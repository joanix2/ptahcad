//! The processor: an ARM Cortex-M0 or M0+, as the ARMv6-M manual describes it (DDI 0419).
//!
//! The program of the boards uses no interrupts, so none is taken: they only wake it up. An
//! exception stops the machine and says where. Cycles are those of the manuals of the two
//! processors (DDI 0432, DDI 0484); each chip says what a jump costs, and what it waits for
//! its memory.

use std::collections::HashMap;

/// What the processor reads and writes.
pub trait Memory {
    /// Cycles of a jump, besides the one of the instruction.
    const JUMP: u64;
    /// Reads 1, 2 or 4 bytes.
    fn read(&mut self, at: u32, size: u32) -> Result<u32, Stop>;
    /// Writes 1, 2 or 4 bytes.
    fn write(&mut self, at: u32, size: u32, value: u32) -> Result<(), Stop>;
    /// Reads an instruction.
    fn fetch(&mut self, at: u32) -> Result<u16, Stop>;
    /// Whether something wakes the processor up.
    fn awake(&mut self) -> bool {
        true
    }
    /// A breakpoint: the chip puts some where its own memory does something by itself.
    fn trap(&mut self, _which: u8, _r: &mut [u32; 16]) -> Result<(), Stop> {
        Err(Stop::Fault("a breakpoint".into()))
    }
}

/// Why the machine stopped.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum Stop {
    /// The program asked for a reset.
    Reset,
    /// The program left for the loader of the chip.
    Loader,
    /// The program did what no chip accepts.
    Fault(String),
}

/// The registers and the flags.
#[derive(Debug, Clone, Default)]
pub struct Cpu {
    /// R0 to R15; 13 is the stack, 14 where to come back, 15 the next instruction.
    pub r: [u32; 16],
    n: bool,
    z: bool,
    c: bool,
    v: bool,
    primask: bool,
    /// It waits for something to happen.
    pub asleep: bool,
    /// Since the start.
    pub cycles: u64,
    /// The lowest place of the stack.
    pub deepest: u32,
    /// Cycles spent at each instruction, when somebody asks for it.
    pub profile: Option<HashMap<u32, u64>>,
}

const SP: usize = 13;
const LR: usize = 14;
const PC: usize = 15;

fn sign(v: u32, bits: u32) -> u32 {
    ((v << (32 - bits)) as i32 >> (32 - bits)) as u32
}

impl Cpu {
    /// Starts as after a reset, with this stack, at this instruction.
    pub fn start(&mut self, stack: u32, entry: u32) -> Result<(), Stop> {
        let (cycles, profile) = (self.cycles, self.profile.take());
        *self = Self {
            cycles,
            profile,
            deepest: u32::MAX,
            ..Self::default()
        };
        self.r[SP] = stack & !3;
        self.jump(entry, 0)
    }

    fn jump(&mut self, to: u32, cost: u64) -> Result<(), Stop> {
        if to & 1 == 0 {
            return Err(Stop::Fault(format!("a jump to {to:#010x}, not Thumb code")));
        }
        self.r[PC] = to & !1;
        self.cycles += cost;
        Ok(())
    }

    fn nz(&mut self, v: u32) -> u32 {
        (self.n, self.z) = (v >> 31 != 0, v == 0);
        v
    }

    fn add(&mut self, a: u32, b: u32, carry: bool) -> u32 {
        let wide = u64::from(a) + u64::from(b) + u64::from(carry);
        let out = wide as u32;
        self.c = wide >> 32 != 0;
        self.v = (a ^ out) & (b ^ out) & 0x8000_0000 != 0;
        self.nz(out)
    }

    fn sub(&mut self, a: u32, b: u32) -> u32 {
        self.add(a, !b, true)
    }

    fn shift(&mut self, kind: u16, v: u32, by: u32) -> u32 {
        // kind: 0 left, 1 right, 2 right with the sign, 3 round
        if by == 0 {
            return self.nz(v);
        }
        let out = match kind {
            0 => {
                self.c = by <= 32 && (u64::from(v) << by) >> 32 & 1 != 0;
                if by < 32 { v << by } else { 0 }
            }
            1 => {
                self.c = by <= 32 && (u64::from(v) >> (by - 1)) & 1 != 0;
                if by < 32 { v >> by } else { 0 }
            }
            2 => {
                let by = by.min(32);
                self.c = (i64::from(v as i32) >> (by - 1)) & 1 != 0;
                (i64::from(v as i32) >> by) as u32
            }
            _ => {
                let out = v.rotate_right(by & 31);
                self.c = out >> 31 != 0;
                out
            }
        };
        self.nz(out)
    }

    fn holds(&self, condition: u16) -> bool {
        let yes = match condition >> 1 {
            0 => self.z,
            1 => self.c,
            2 => self.n,
            3 => self.v,
            4 => self.c && !self.z,
            5 => self.n == self.v,
            6 => self.n == self.v && !self.z,
            _ => true,
        };
        yes != (condition & 1 != 0)
    }

    /// Does one instruction.
    pub fn step<M: Memory>(&mut self, m: &mut M) -> Result<(), Stop> {
        let (at, before) = (self.r[PC], self.cycles);
        self.execute(at, m)?;
        if let Some(profile) = &mut self.profile {
            *profile.entry(at).or_default() += self.cycles - before;
        }
        Ok(())
    }

    fn execute<M: Memory>(&mut self, at: u32, m: &mut M) -> Result<(), Stop> {
        let i = m.fetch(at)?;
        self.r[PC] = at.wrapping_add(2);
        self.cycles += 1;
        let pc = at.wrapping_add(4); // what the instruction reads as the program counter
        let low = |shift: u16| usize::from(i >> shift & 7);
        let unknown = || Stop::Fault(format!("no such instruction: {i:#06x} at {at:#010x}"));
        match i >> 11 {
            // Shifts, additions and values written in the instruction.
            0b00000..=0b00010 => {
                let kind = i >> 11 & 3;
                let by = u32::from(i >> 6 & 31);
                let by = if by == 0 && kind != 0 { 32 } else { by };
                self.r[low(0)] = self.shift(kind, self.r[low(3)], by);
            }
            0b00011 => {
                let b = if i >> 10 & 1 != 0 {
                    u32::from(i >> 6 & 7)
                } else {
                    self.r[low(6)]
                };
                let a = self.r[low(3)];
                self.r[low(0)] = if i >> 9 & 1 != 0 {
                    self.sub(a, b)
                } else {
                    self.add(a, b, false)
                };
            }
            0b00100..=0b00111 => {
                let (d, v) = (low(8), u32::from(i & 0xFF));
                match i >> 11 & 3 {
                    0 => self.r[d] = self.nz(v),
                    1 => {
                        self.sub(self.r[d], v);
                    }
                    2 => self.r[d] = self.add(self.r[d], v, false),
                    _ => self.r[d] = self.sub(self.r[d], v),
                }
            }
            0b01000 if i >> 10 & 1 == 0 => self.compute(i),
            0b01000 => {
                let (d, s) = (low(0) | usize::from(i >> 4 & 8), usize::from(i >> 3 & 15));
                let v = if s == PC { pc } else { self.r[s] };
                let old = if d == PC { pc } else { self.r[d] };
                match i >> 8 & 3 {
                    1 => {
                        self.sub(old, v);
                    }
                    3 => {
                        if i >> 7 & 1 != 0 {
                            self.r[LR] = at.wrapping_add(2) | 1;
                        }
                        self.jump(v, M::JUMP)?;
                    }
                    kind => {
                        let v = if kind == 0 { old.wrapping_add(v) } else { v };
                        match d {
                            PC => self.jump(v | 1, M::JUMP)?,
                            SP => self.r[SP] = v & !3,
                            _ => self.r[d] = v,
                        }
                    }
                }
            }
            // Loads and stores.
            0b01001 => {
                let from = (pc & !3) + u32::from(i & 0xFF) * 4;
                self.r[low(8)] = self.load(m, from, 4)?;
            }
            0b01010 | 0b01011 => {
                let to = self.r[low(3)].wrapping_add(self.r[low(6)]);
                let t = low(0);
                match i >> 9 & 7 {
                    0 => self.store(m, to, 4, self.r[t])?,
                    1 => self.store(m, to, 2, self.r[t])?,
                    2 => self.store(m, to, 1, self.r[t])?,
                    3 => self.r[t] = sign(self.load(m, to, 1)?, 8),
                    4 => self.r[t] = self.load(m, to, 4)?,
                    5 => self.r[t] = self.load(m, to, 2)?,
                    6 => self.r[t] = self.load(m, to, 1)?,
                    _ => self.r[t] = sign(self.load(m, to, 2)?, 16),
                }
            }
            0b01100..=0b10001 => {
                let size = [4, 1, 2][usize::from((i >> 12) - 6)];
                let to = self.r[low(3)].wrapping_add(u32::from(i >> 6 & 31) * size);
                if i >> 11 & 1 != 0 {
                    self.r[low(0)] = self.load(m, to, size)?;
                } else {
                    self.store(m, to, size, self.r[low(0)])?;
                }
            }
            0b10010 | 0b10011 => {
                let to = self.r[SP].wrapping_add(u32::from(i & 0xFF) * 4);
                if i >> 11 & 1 != 0 {
                    self.r[low(8)] = self.load(m, to, 4)?;
                } else {
                    self.store(m, to, 4, self.r[low(8)])?;
                }
            }
            0b10100 => self.r[low(8)] = (pc & !3) + u32::from(i & 0xFF) * 4,
            0b10101 => self.r[low(8)] = self.r[SP].wrapping_add(u32::from(i & 0xFF) * 4),
            0b10110 | 0b10111 => self.other(i, at, m)?,
            // Many registers at once.
            0b11000 | 0b11001 => {
                let (base, load) = (low(8), i >> 11 & 1 != 0);
                let mut to = self.r[base];
                for k in (0..8).filter(|k| i >> k & 1 != 0) {
                    if load {
                        self.r[k] = self.load(m, to, 4)?;
                    } else {
                        self.store(m, to, 4, self.r[k])?;
                    }
                    to = to.wrapping_add(4);
                }
                if !(load && i >> base & 1 != 0) {
                    self.r[base] = to;
                }
            }
            // Jumps.
            0b11010 | 0b11011 => {
                let condition = i >> 8 & 15;
                if condition >= 14 {
                    return Err(Stop::Fault(format!("the program gave up at {at:#010x}")));
                }
                if self.holds(condition) {
                    self.jump(
                        pc.wrapping_add(sign(u32::from(i & 0xFF) << 1, 9)) | 1,
                        M::JUMP,
                    )?;
                }
            }
            0b11100 => {
                self.jump(
                    pc.wrapping_add(sign(u32::from(i & 0x7FF) << 1, 12)) | 1,
                    M::JUMP,
                )?;
            }
            0b11110 => {
                let j = u32::from(m.fetch(at.wrapping_add(2))?);
                self.r[PC] = at.wrapping_add(4);
                self.long(u32::from(i), j, pc, M::JUMP)
                    .ok_or_else(unknown)?;
            }
            _ => return Err(unknown()),
        }
        self.deepest = self.deepest.min(self.r[SP]);
        Ok(())
    }

    fn load(&mut self, m: &mut impl Memory, at: u32, size: u32) -> Result<u32, Stop> {
        self.cycles += 1;
        m.read(at, size)
    }

    fn store(&mut self, m: &mut impl Memory, at: u32, size: u32, v: u32) -> Result<(), Stop> {
        self.cycles += 1;
        m.write(at, size, v)
    }

    /// Between two registers.
    fn compute(&mut self, i: u16) {
        let d = usize::from(i & 7);
        let (a, b) = (self.r[d], self.r[usize::from(i >> 3 & 7)]);
        let out = match i >> 6 & 15 {
            0 => self.nz(a & b),
            1 => self.nz(a ^ b),
            2 => self.shift(0, a, b & 0xFF),
            3 => self.shift(1, a, b & 0xFF),
            4 => self.shift(2, a, b & 0xFF),
            5 => self.add(a, b, self.c),
            6 => self.add(a, !b, self.c),
            7 => self.shift(3, a, b & 0xFF),
            8 => {
                self.nz(a & b);
                return;
            }
            9 => self.sub(0, b),
            10 => {
                self.sub(a, b);
                return;
            }
            11 => {
                self.add(a, b, false);
                return;
            }
            12 => self.nz(a | b),
            13 => self.nz(a.wrapping_mul(b)),
            14 => self.nz(a & !b),
            _ => self.nz(!b),
        };
        self.r[d] = out;
    }

    /// The stack, signs, bytes in another order, and the masks.
    fn other<M: Memory>(&mut self, i: u16, at: u32, m: &mut M) -> Result<(), Stop> {
        let (d, v) = (usize::from(i & 7), self.r[usize::from(i >> 3 & 7)]);
        match i >> 5 & 0x7F {
            0b000_0000..=0b000_0011 => {
                self.r[SP] = self.r[SP].wrapping_add(u32::from(i & 0x7F) * 4);
            }
            0b000_0100..=0b000_0111 => {
                self.r[SP] = self.r[SP].wrapping_sub(u32::from(i & 0x7F) * 4);
            }
            0b001_0000..=0b001_0111 => {
                self.r[d] = match i >> 6 & 3 {
                    0 => sign(v, 16),
                    1 => sign(v, 8),
                    2 => v & 0xFFFF,
                    _ => v & 0xFF,
                }
            }
            0b010_0000..=0b010_1111 => {
                let many = (i & 0x1FF).count_ones();
                let mut to = self.r[SP].wrapping_sub(many * 4);
                self.r[SP] = to;
                for k in (0..8).filter(|k| i >> k & 1 != 0) {
                    m.write(to, 4, self.r[k])?;
                    to += 4;
                }
                if i >> 8 & 1 != 0 {
                    m.write(to, 4, self.r[LR])?;
                }
                self.cycles += u64::from(many);
            }
            0b011_0011 => self.primask = i >> 4 & 1 != 0,
            0b101_0000 | 0b101_0001 => {
                self.r[d] = if i >> 6 & 1 == 0 {
                    v.swap_bytes()
                } else {
                    v.swap_bytes().rotate_left(16)
                };
            }
            0b101_0110 | 0b101_0111 => self.r[d] = sign(v.swap_bytes() >> 16, 16),
            0b110_0000..=0b110_1111 => {
                let mut from = self.r[SP];
                for k in (0..8).filter(|k| i >> k & 1 != 0) {
                    self.r[k] = m.read(from, 4)?;
                    from += 4;
                    self.cycles += 1;
                }
                if i >> 8 & 1 != 0 {
                    let to = m.read(from, 4)?;
                    self.r[SP] = from + 4;
                    self.jump(to, M::JUMP)?;
                } else {
                    self.r[SP] = from;
                }
            }
            0b111_0000..=0b111_0111 => m.trap((i & 0xFF) as u8, &mut self.r)?,
            _ if i == 0xBF30 => self.asleep = !m.awake(), // until something happens
            0b111_1000..=0b111_1111 => {}                 // hints: yield, nothing
            _ => {
                let why = format!("no such instruction: {i:#06x} at {at:#010x}");
                return Err(Stop::Fault(why));
            }
        }
        Ok(())
    }

    /// The instructions of 32 bits: calls, special registers, barriers.
    fn long(&mut self, i: u32, j: u32, pc: u32, jump: u64) -> Option<()> {
        if j & 0xD000 == 0xD000 {
            let s = i >> 10 & 1;
            let (i1, i2) = (!(j >> 13 ^ s) & 1, !(j >> 11 ^ s) & 1);
            let to = s << 24 | i1 << 23 | i2 << 22 | (i & 0x3FF) << 12 | (j & 0x7FF) << 1;
            self.r[LR] = pc | 1;
            self.r[PC] = pc.wrapping_add(sign(to, 25));
            self.cycles += jump + 1;
            return Some(());
        }
        self.cycles += 3;
        match (i, j) {
            (0xF3BF, 0x8F40..=0x8F6F) => Some(()),
            (0xF3EF, _) if j >> 12 == 8 => {
                self.r[(j >> 8 & 15) as usize] = match j & 0xFF {
                    0..=3 => {
                        u32::from(self.n) << 31
                            | u32::from(self.z) << 30
                            | u32::from(self.c) << 29
                            | u32::from(self.v) << 28
                    }
                    8 => self.r[SP],
                    16 => u32::from(self.primask),
                    20 => 0,
                    _ => return None,
                };
                Some(())
            }
            (0xF380..=0xF38F, _) if j >> 8 == 0x88 => {
                let v = self.r[(i & 15) as usize];
                match j & 0xFF {
                    8 => self.r[SP] = v & !3,
                    16 => self.primask = v & 1 != 0,
                    20 => {}
                    _ => return None,
                }
                Some(())
            }
            _ => None,
        }
    }
}
