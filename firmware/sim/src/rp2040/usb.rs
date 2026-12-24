//! The USB of the chip (4.1 of its datasheet), as a device.

use super::number;
use crate::usb::{Answer, Socket};

const SETUP: u32 = 1 << 17;
const RESET: u32 = 1 << 19;

const FULL: u32 = 1 << 15;
const ODD: u32 = 1 << 13;
const STALL: u32 = 1 << 11;
const AVAILABLE: u32 = 1 << 10;

/// The USB on the side of the chip.
#[derive(Debug)]
pub struct Usb {
    registers: [u32; 64],
    /// The memory that it shares with the processor.
    pub memory: Vec<u8>,
}

impl Default for Usb {
    fn default() -> Self {
        Self {
            registers: [0; 64],
            memory: vec![0; 4096],
        }
    }
}

/// Registers, by their place: four bytes each.
const ADDRESS: usize = 0;
const MAIN: usize = 0x40 / 4;
const CONTROL: usize = 0x4C / 4;
const STATUS: usize = 0x50 / 4;
const BUFFERS: usize = 0x58 / 4;
const ARMED: usize = 0x68 / 4;
const WIRES: usize = 0x74 / 4;
const ENABLED: usize = 0x90 / 4;

impl Usb {
    /// Reads a register.
    pub fn look(&self, offset: u32) -> u32 {
        match offset {
            0x8C => self.raw(),
            0x98 => self.raw() & self.registers[ENABLED],
            _ => self.registers[(offset / 4) as usize % 64],
        }
    }

    /// Writes a register.
    pub fn put(&mut self, offset: u32, value: u32) {
        let register = &mut self.registers[(offset / 4) as usize % 64];
        match offset {
            0x50 | 0x58 => *register &= !value, // what is written there is forgotten
            _ => *register = value,
        }
    }

    /// What happened: a buffer, a reset of the cable, a request.
    fn raw(&self) -> u32 {
        let status = self.registers[STATUS];
        let buffers = u32::from(self.registers[BUFFERS] != 0) << 4;
        buffers | u32::from(status & RESET != 0) << 12 | u32::from(status & SETUP != 0) << 16
    }

    /// It asks for the attention of the processor.
    pub fn asks(&self) -> bool {
        self.raw() & self.registers[ENABLED] != 0
    }

    fn word(&self, at: usize) -> u32 {
        number(&self.memory[at..at + 4])
    }

    fn put_word(&mut self, at: usize, value: u32) {
        self.memory[at..at + 4].copy_from_slice(&value.to_le_bytes());
    }

    fn here(&self, address: u8) -> bool {
        self.shown() && self.registers[ADDRESS] & 0x7F == u32::from(address)
    }

    /// Where the buffer of an endpoint is, once it is used; `heard`: from the computer.
    fn buffer(&self, number: u8, heard: bool) -> Option<usize> {
        if number == 0 {
            return Some(0x100);
        }
        let control = self.word(8 * usize::from(number) + 4 * usize::from(heard));
        (control >> 31 != 0).then_some((control & 0xFFC0) as usize)
    }

    /// A buffer has served.
    fn served(&mut self, number: u8, heard: bool) {
        let bit = 2 * u32::from(number) + u32::from(heard);
        self.registers[BUFFERS] |= 1 << bit;
    }

    fn refuses(&self, number: u8, heard: bool, control: u32) -> bool {
        let armed = number != 0 || self.registers[ARMED] >> u32::from(heard) & 1 != 0;
        control & STALL != 0 && armed
    }
}

/// Where the state of the buffer of an endpoint is.
fn state(number: u8, heard: bool) -> usize {
    0x80 + 8 * usize::from(number) + 4 * usize::from(heard)
}

impl Socket for Usb {
    fn shown(&self) -> bool {
        self.registers[MAIN] & 3 == 1
            && self.registers[CONTROL] >> 16 & 1 != 0
            && self.registers[WIRES] & 0b1001 == 0b1001
    }

    fn cable_reset(&mut self) {
        self.registers[STATUS] |= RESET;
        self.registers[ADDRESS] = 0;
    }

    fn hear(&mut self, address: u8, number: u8, setup: bool, odd: bool, data: &[u8]) -> Answer {
        if !self.here(address) {
            return Answer::Nothing;
        }
        if setup {
            self.memory[..8].copy_from_slice(data);
            self.registers[STATUS] |= SETUP;
            self.registers[ARMED] = 0;
            return Answer::Taken;
        }
        let Some(at) = self.buffer(number, true) else {
            return Answer::Nothing;
        };
        let control = self.word(state(number, true));
        if self.refuses(number, true, control) {
            return Answer::Refused;
        }
        if control & AVAILABLE == 0 {
            return Answer::Wait;
        }
        if (control & ODD != 0) != odd {
            return Answer::Taken; // heard twice: thrown away
        }
        let room = (control & 0x3FF) as usize;
        assert!(data.len() <= room, "a packet too long for its place");
        self.memory[at..at + data.len()].copy_from_slice(data);
        let told = control & !(AVAILABLE | 0x3FF) | FULL | data.len() as u32;
        self.put_word(state(number, true), told);
        self.served(number, true);
        Answer::Taken
    }

    fn say(&mut self, address: u8, number: u8) -> Answer {
        let Some(at) = self.buffer(number, false).filter(|_| self.here(address)) else {
            return Answer::Nothing;
        };
        let control = self.word(state(number, false));
        if self.refuses(number, false, control) {
            return Answer::Refused;
        }
        if control & AVAILABLE == 0 || control & FULL == 0 {
            return Answer::Wait;
        }
        let data = self.memory[at..at + (control & 0x3FF) as usize].to_vec();
        self.put_word(state(number, false), control & !(AVAILABLE | FULL));
        self.served(number, false);
        Answer::Said(data, control & ODD != 0)
    }
}
