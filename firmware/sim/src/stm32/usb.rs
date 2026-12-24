//! The USB of the chip (RM0091, chapter 30).

use crate::usb::{Answer, Socket};

const CTR_RX: u16 = 1 << 15;
const DTOG_RX: u16 = 1 << 14;
const SETUP: u16 = 1 << 11;
const CTR_TX: u16 = 1 << 7;
const DTOG_TX: u16 = 1 << 6;
const RESET: u16 = 1 << 10;
/// The bits of an endpoint that change when a 1 is written.
const TOGGLES: u16 = 0x7070;
/// Those that take what is written.
const PLAIN: u16 = 0x070F;

const DISABLED: u16 = 0;
const STALL: u16 = 1;
const NAK: u16 = 2;
const VALID: u16 = 3;

/// The USB on the side of the chip.
#[derive(Debug)]
pub struct Usb {
    endpoints: [u16; 8],
    control: u16,
    events: u16,
    address: u16,
    table: u16,
    battery: u16,
    /// The memory where packets wait.
    pub memory: Vec<u8>,
}

impl Default for Usb {
    fn default() -> Self {
        Self {
            endpoints: [0; 8],
            control: 3,
            events: 0,
            address: 0,
            table: 0,
            battery: 0,
            memory: vec![0; 1024],
        }
    }
}

impl Usb {
    /// The chip starts again.
    pub fn reset(&mut self) {
        *self = Self::default();
    }

    /// Reads a register.
    pub fn read(&self, offset: u32) -> u16 {
        match offset {
            0..0x20 => self.endpoints[(offset / 4) as usize],
            0x40 => self.control,
            0x44 => {
                let done = |e: &u16| e & (CTR_RX | CTR_TX) != 0;
                self.events
                    | self.endpoints.iter().position(done).map_or(0, |k| {
                        let heard = self.endpoints[k] & CTR_RX != 0;
                        1 << 15 | u16::from(heard) << 4 | (self.endpoints[k] & 15)
                    })
            }
            0x4C => self.address,
            0x50 => self.table,
            0x58 => self.battery,
            _ => 0,
        }
    }

    /// Writes a register.
    pub fn write(&mut self, offset: u32, value: u16) {
        match offset {
            0..0x20 => {
                let e = &mut self.endpoints[(offset / 4) as usize];
                let done = *e & value & (CTR_RX | CTR_TX);
                *e = done | *e & SETUP | (*e ^ value) & TOGGLES | value & PLAIN;
            }
            0x40 => {
                self.control = value;
                if value & 1 != 0 {
                    (self.events, self.endpoints) = (0, [0; 8]);
                }
            }
            0x44 => self.events &= value,
            0x4C => self.address = value,
            0x50 => self.table = value & 0xFFF8,
            0x58 => self.battery = value,
            _ => {}
        }
    }

    fn half(&self, at: usize) -> usize {
        usize::from(u16::from_le_bytes([self.memory[at], self.memory[at + 1]]))
    }

    /// The register of an endpoint of the device at this address, once it is used.
    fn endpoint(&self, address: u8, number: u8, heard: bool) -> Option<usize> {
        if !self.shown() || self.address != u16::from(address) | 0x80 {
            return None;
        }
        let shift = if heard { 12 } else { 4 };
        (0..8).find(|&k| {
            let e = self.endpoints[k];
            e & 15 == u16::from(number) && e >> shift & 3 != DISABLED
        })
    }

    fn state(&mut self, k: usize, heard: bool, state: u16) {
        let shift = if heard { 12 } else { 4 };
        self.endpoints[k] = self.endpoints[k] & !(3 << shift) | state << shift;
    }
}

impl Socket for Usb {
    fn shown(&self) -> bool {
        self.battery >> 15 != 0 && self.control & 3 == 0
    }

    fn cable_reset(&mut self) {
        self.events |= RESET;
        self.address = 0;
        for e in &mut self.endpoints {
            *e &= CTR_RX | CTR_TX;
        }
    }

    fn hear(&mut self, address: u8, number: u8, setup: bool, odd: bool, data: &[u8]) -> Answer {
        let Some(k) = self.endpoint(address, number, true) else {
            return Answer::Nothing;
        };
        let e = self.endpoints[k];
        match e >> 12 & 3 {
            // The program has not taken the packet before: this one is thrown away, and the
            // computer hears nothing (30.5.2, « Control transfers »).
            _ if setup && e & CTR_RX != 0 => return Answer::Nothing,
            _ if setup => {}
            STALL => return Answer::Refused,
            NAK => return Answer::Wait,
            _ if (e & DTOG_RX != 0) != odd => return Answer::Taken, // heard twice: thrown away
            _ => {}
        }
        let entry = usize::from(self.table) + 8 * k;
        let (at, count) = (self.half(entry + 4), self.half(entry + 6));
        let blocks = count >> 10 & 31;
        let room = if count >> 15 != 0 {
            32 * (blocks + 1)
        } else {
            2 * blocks
        };
        assert!(data.len() <= room, "a packet too long for its place");
        self.memory[at..at + data.len()].copy_from_slice(data);
        let told = (count & 0xFC00 | data.len()) as u16;
        self.memory[entry + 6..entry + 8].copy_from_slice(&told.to_le_bytes());
        self.state(k, true, NAK);
        let e = &mut self.endpoints[k];
        *e |= CTR_RX;
        if setup {
            *e |= SETUP | DTOG_RX | DTOG_TX;
            self.state(k, false, NAK);
        } else {
            *e = (*e & !SETUP) ^ DTOG_RX;
        }
        Answer::Taken
    }

    fn say(&mut self, address: u8, number: u8) -> Answer {
        let Some(k) = self.endpoint(address, number, false) else {
            return Answer::Nothing;
        };
        match self.endpoints[k] >> 4 & 3 {
            VALID => {}
            STALL => return Answer::Refused,
            _ => return Answer::Wait,
        }
        let entry = usize::from(self.table) + 8 * k;
        let (at, count) = (self.half(entry), self.half(entry + 2) & 0x3FF);
        let data = self.memory[at..at + count].to_vec();
        let odd = self.endpoints[k] & DTOG_TX != 0;
        self.state(k, false, NAK);
        self.endpoints[k] = (self.endpoints[k] | CTR_TX) ^ DTOG_TX;
        Answer::Said(data, odd)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    const REQUEST: [u8; 8] = [0x80, 6, 0, 1, 0, 0, 18, 0];

    /// A device that is there, and whose endpoint 0 hears.
    fn there() -> Usb {
        let mut out = Usb::default();
        out.write(0x40, 0);
        out.write(0x58, 1 << 15);
        out.write(0x4C, 0x80);
        out.write(0, VALID << 12 | 1 << 9 | NAK << 4);
        out.memory[4..8].copy_from_slice(&[64, 0, 0, 0x84]); // 64 bytes from 64
        out
    }

    #[test]
    fn a_request_never_replaces_a_packet_that_the_program_has_not_taken() {
        let mut usb = there();
        assert!(matches!(usb.hear(0, 0, false, false, &[7]), Answer::Taken));
        let early = usb.hear(0, 0, true, false, &REQUEST);
        assert!(matches!(early, Answer::Nothing), "the chip must be silent");
        assert_eq!((usb.memory[64], usb.read(0) & SETUP), (7, 0));

        usb.write(0, CTR_TX | 1 << 9); // the program has taken it
        assert!(matches!(
            usb.hear(0, 0, true, false, &REQUEST),
            Answer::Taken
        ));
        assert_eq!(usb.memory[64..72], REQUEST);
    }
}
