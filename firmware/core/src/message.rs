//! What the computer and the board say to each other. A payload starts with its kind and a
//! number that comes back in the answer; numbers are little-endian.
//!
//! From the computer: [`Command`]. From the board: [`Answer`] says the kinds, and
//! `firmware/README.md` gives every field.

use heapless::Vec;

use crate::frame::LONGEST;

/// Changes when a frame no longer means the same thing.
pub const PROTOCOL: u8 = 1;

/// What the computer asks.
#[derive(Debug, Clone, Copy, PartialEq)]
pub enum Command<'a> {
    /// Who are you: answered by the lines of the program of the board.
    Hello,
    /// Angles to reach in `over` ms, straight from where the servos are told to be.
    Goals {
        /// How long the move lasts, ms.
        over: u16,
        /// `index: u8, angle: i16` (hundredths of a degree), as many times as needed.
        goals: Goals<'a>,
    },
    /// Leave every servo free, now.
    Stop,
    /// Forget the faults; the servos stay free until the next goals.
    Clear,
    /// Start again; `loader`: in the loader of the chip, to receive a new program by USB.
    Reboot {
        /// Wait for a new program.
        loader: bool,
    },
    /// Where the zero of a servo is, hundredths of a degree; `keep`: also after a power cut.
    Trim {
        /// The servo, in the order of the program.
        index: u8,
        /// Added to every angle of this servo.
        angle: i16,
        /// Written in the memory of the board.
        keep: bool,
    },
    /// Bytes for a servo bus, as they are; the bus must be free. Its answer comes back.
    Raw {
        /// The bus, in the order of the program.
        bus: u8,
        /// A whole packet.
        bytes: &'a [u8],
    },
    /// Gives its power to a group and leaves its servos free: they say where they are while
    /// they are turned by hand.
    Open {
        /// The group, in the order of the program.
        group: u8,
    },
    /// Turns one of the outputs on or off, after `delay` seconds.
    Switch {
        /// The output, in the order of the program.
        index: u8,
        /// Its new state.
        on: bool,
        /// Seconds to wait: a computer that asks for its own power to be cut needs some.
        delay: u16,
    },
    /// Speaks to a device on two wires, then hears it. What it said comes back.
    Talk {
        /// The plug, in the order of the program.
        plug: u8,
        /// The number of the device, on seven bits.
        address: u8,
        /// The next one goes on with this one, as if they were one: the device waits.
        more: bool,
        /// How many bytes to hear, once all is said.
        hear: u8,
        /// What to say.
        say: &'a [u8],
    },
}

/// The goals of a frame, read as they are used.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct Goals<'a>(&'a [u8]);

impl Iterator for Goals<'_> {
    type Item = (usize, f32);

    /// The next servo and its angle in degrees.
    fn next(&mut self) -> Option<Self::Item> {
        let (&[index, low, high], rest) = self.0.split_first_chunk::<3>()?;
        self.0 = rest;
        Some((
            usize::from(index),
            f32::from(i16::from_le_bytes([low, high])) / 100.0,
        ))
    }
}

impl<'a> Command<'a> {
    /// The command of a payload and its number; `None` when it means nothing.
    pub fn read(payload: &'a [u8]) -> Option<(u8, Self)> {
        let (&[kind, number], body) = payload.split_first_chunk::<2>()?;
        let command = match (kind, body) {
            (0x01, []) => Self::Hello,
            (0x02, [low, high, goals @ ..]) if goals.len() % 3 == 0 => Self::Goals {
                over: u16::from_le_bytes([*low, *high]),
                goals: Goals(goals),
            },
            (0x03, []) => Self::Stop,
            (0x04, []) => Self::Clear,
            (0x05, &[loader]) => Self::Reboot {
                loader: loader != 0,
            },
            (0x06, &[index, low, high, keep]) => Self::Trim {
                index,
                angle: i16::from_le_bytes([low, high]),
                keep: keep != 0,
            },
            (0x07, [bus, bytes @ ..]) => Self::Raw { bus: *bus, bytes },
            (0x08, &[index, on, low, high]) => Self::Switch {
                index,
                on: on != 0,
                delay: u16::from_le_bytes([low, high]),
            },
            (0x09, &[group]) => Self::Open { group },
            (0x0A, &[plug, address, more, hear, ref say @ ..]) => Self::Talk {
                plug,
                address,
                more: more != 0,
                hear,
                say,
            },
            _ => return None,
        };
        Some((number, command))
    }
}

/// The kinds of what the board says.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
#[repr(u8)]
pub enum Answer {
    /// The versions, the number of lines of its program, and what is wrong with it.
    Hello = 0x81,
    /// One line of its program.
    Line = 0x82,
    /// Everything it measures, many times a second.
    State = 0x83,
    /// What a servo bus answered to `Raw`.
    Raw = 0x84,
    /// A command was done (0), or why it was not.
    Done = 0x85,
    /// What a device on two wires answered to `Talk`.
    Heard = 0x86,
}

/// Why a command was not done.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
#[repr(u8)]
pub enum Refusal {
    /// It means nothing to this program.
    Unknown = 1,
    /// No such servo, bus, plug or output.
    Nowhere = 2,
    /// Something is wrong, or was: the state says what. `Clear` once it is mended.
    Fault = 3,
    /// Not while the servos hold.
    Busy = 4,
    /// The memory of the board did not take it.
    Memory = 5,
    /// It still speaks to a device.
    Speaking = 6,
}

/// A payload being written.
#[derive(Debug, Default)]
pub struct Packet(Vec<u8, LONGEST>);

impl Packet {
    /// Starts with its kind and a number.
    pub fn new(kind: Answer, number: u8) -> Self {
        let mut out = Self(Vec::new());
        out.byte(kind as u8);
        out.byte(number);
        out
    }

    /// One byte. What does not fit is left out: a payload has a known length, and the
    /// computer refuses a short one.
    pub fn byte(&mut self, v: u8) {
        let _ = self.0.push(v);
    }

    /// Bytes as they are.
    pub fn bytes(&mut self, v: &[u8]) {
        let _ = self.0.extend_from_slice(v);
    }

    /// A real, scaled and rounded into 16 bits; what is beyond them stays at the end.
    pub fn scaled(&mut self, v: f32, per_unit: f32) {
        self.bytes(&(libm::roundf(v * per_unit) as i16).to_le_bytes());
    }

    /// The payload.
    pub fn payload(&self) -> &[u8] {
        &self.0
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn goals_are_read_in_degrees() {
        let payload = [2, 9, 0x20, 0x00, 0, 0x10, 0x27, 4, 0xF0, 0xD8];
        let (number, command) = Command::read(&payload).unwrap();
        assert_eq!(number, 9);
        let Command::Goals { over, goals } = command else {
            panic!("{command:?}")
        };
        assert_eq!(over, 32);
        assert_eq!(
            goals.collect::<std::vec::Vec<_>>(),
            [(0, 100.0), (4, -100.0)]
        );
    }

    #[test]
    fn the_other_commands() {
        for (payload, command) in [
            (&[1, 7][..], Command::Hello),
            (&[3, 7], Command::Stop),
            (&[4, 7], Command::Clear),
            (&[5, 7, 1], Command::Reboot { loader: true }),
            (
                &[6, 7, 2, 0x9C, 0xFF, 1],
                Command::Trim {
                    index: 2,
                    angle: -100,
                    keep: true,
                },
            ),
            (
                &[7, 7, 1, 0xFF, 0xFF],
                Command::Raw {
                    bus: 1,
                    bytes: &[0xFF, 0xFF],
                },
            ),
            (
                &[8, 7, 0, 0, 20, 0],
                Command::Switch {
                    index: 0,
                    on: false,
                    delay: 20,
                },
            ),
            (&[9, 7, 1], Command::Open { group: 1 }),
            (
                &[10, 7, 0, 0x29, 0, 2, 0x8F],
                Command::Talk {
                    plug: 0,
                    address: 0x29,
                    more: false,
                    hear: 2,
                    say: &[0x8F],
                },
            ),
        ] {
            assert_eq!(Command::read(payload), Some((7, command)));
        }
    }

    #[test]
    fn nonsense_is_refused() {
        for payload in [
            &[][..],
            &[1],
            &[2, 0, 1],
            &[2, 0, 1, 0, 5],
            &[5, 0],
            &[99, 0],
            &[10, 0, 0, 0x29, 0],
            &[3, 0, 0],
        ] {
            assert_eq!(Command::read(payload), None, "{payload:?}");
        }
    }

    #[test]
    fn a_number_too_big_stays_at_the_end() {
        let mut p = Packet::new(Answer::State, 3);
        p.scaled(1.5, 100.0);
        p.scaled(1e9, 1.0);
        p.scaled(-1e9, 1.0);
        assert_eq!(p.payload(), [0x83, 3, 150, 0, 0xFF, 0x7F, 0, 0x80]);
    }
}
