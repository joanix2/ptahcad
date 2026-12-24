//! The cable: what the USB of a chip answers, and what a computer does at the other end. It
//! says hello to the device, then opens its serial port.

use std::collections::VecDeque;

use crate::cpu::Stop;
use crate::{Chip, Machine};

/// What the device answers to a token.
pub enum Answer {
    /// It is not there.
    Nothing,
    /// Not now.
    Wait,
    /// Never.
    Refused,
    /// It has it.
    Taken,
    /// A packet, and its parity.
    Said(Vec<u8>, bool),
}

/// The USB of a chip, seen from the cable.
pub trait Socket {
    /// Whether the device shows itself.
    fn shown(&self) -> bool;
    /// The computer resets the cable.
    fn cable_reset(&mut self);
    /// The computer sends a packet; `setup`: the start of a request.
    fn hear(&mut self, address: u8, number: u8, setup: bool, odd: bool, data: &[u8]) -> Answer;
    /// The computer asks for a packet, and says that it got it.
    fn say(&mut self, address: u8, number: u8) -> Answer;
}

/// What went wrong on the cable.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum Trouble {
    /// The machine stopped.
    Stopped(Stop),
    /// The device does not show itself, or no longer answers.
    Silent(&'static str),
    /// The device refused a request.
    Refused(&'static str),
}

impl From<Stop> for Trouble {
    fn from(stop: Stop) -> Self {
        Self::Stopped(stop)
    }
}

/// A computer, once the cable is plugged in.
#[derive(Debug, Default)]
pub struct Computer {
    address: u8,
    longest: usize, // packet of a request
    speak: u8,      // the endpoint where it writes, and the parity of the next packet
    odd_out: bool,
    listen: u8,
    odd_in: bool,
    waiting: VecDeque<u8>,
    /// What the device said on its serial port.
    pub heard: Vec<u8>,
    /// The names that the device gives: who made it, what it is, its number.
    pub names: Vec<String>,
}

/// Between two tries, µs.
const TRY: u32 = 20;
/// A device that says nothing is asked again in the next frame, µs…
const FRAME: u32 = 1000;
/// … and the computer gives up when this many tries in a row stay without an answer (USB 2.0,
/// 10.2.6).
const SILENT: u32 = 3;

impl Computer {
    /// Plugs the cable in: finds the device, names it, and opens its serial port.
    pub fn plug(m: &mut Machine<impl Chip>) -> Result<Self, Trouble> {
        let mut out = Self {
            longest: 8,
            ..Self::default()
        };
        let mut tries = 0;
        while !m.chip.usb().shown() {
            m.run(1000)?;
            tries += 1;
            if tries > 500 {
                return Err(Trouble::Silent("it does not show itself"));
            }
        }
        m.run(20_000)?;
        m.chip.usb().cable_reset();
        m.run(10_000)?;
        let first = out.ask(m, [0x80, 6, 0, 1, 0, 0, 8, 0], "its first words")?;
        out.longest = usize::from(first[7]);
        m.chip.usb().cable_reset();
        m.run(10_000)?;
        out.tell(m, [0, 5, 7, 0, 0, 0, 0, 0], &[], "an address")?;
        out.address = 7;
        m.run(2000)?;
        let device = out.ask(m, [0x80, 6, 0, 1, 0, 0, 18, 0], "what it is")?;
        assert_eq!(first, device[..8], "it says the same thing twice");
        let head = out.ask(m, [0x80, 6, 0, 2, 0, 0, 9, 0], "how it works")?;
        let whole = out.ask(
            m,
            [0x80, 6, 0, 2, 0, 0, head[2], head[3]],
            "how it works, whole",
        )?;
        for k in [device[14], device[15], device[16]] {
            let text = out.ask(m, [0x80, 6, k, 3, 9, 4, 255, 0], "its names")?;
            let halves = text[2..].chunks_exact(2);
            let halves: Vec<u16> = halves.map(|b| u16::from_le_bytes([b[0], b[1]])).collect();
            out.names.push(String::from_utf16_lossy(&halves));
        }
        // The two endpoints of the interface that carries data (class 10).
        let (mut at, mut class) = (0, 0);
        while at < whole.len() {
            let d = &whole[at..at + usize::from(whole[at])];
            match d[1] {
                4 => class = d[5],
                5 if class == 10 && d[2] >> 7 == 0 => out.speak = d[2],
                5 if class == 10 => out.listen = d[2] & 15,
                _ => {}
            }
            at += d.len();
        }
        out.tell(m, [0, 9, whole[5], 0, 0, 0, 0, 0], &[], "to work")?;
        let speed = [0, 0xC2, 1, 0, 0, 0, 8];
        out.tell(m, [0x21, 0x20, 0, 0, 0, 0, 7, 0], &speed, "a speed")?;
        out.open(m, true)?;
        Ok(out)
    }

    /// Opens the port, or closes it.
    pub fn open(&mut self, m: &mut Machine<impl Chip>, on: bool) -> Result<(), Trouble> {
        let on = if on { 3 } else { 0 };
        self.tell(m, [0x21, 0x22, on, 0, 0, 0, 0, 0], &[], "to open the port")
    }

    /// Tries until the device has something else to say than "wait".
    fn until<C: Chip>(
        m: &mut Machine<C>,
        what: &'static str,
        mut token: impl FnMut(&mut C::Usb) -> Answer,
    ) -> Result<Option<(Vec<u8>, bool)>, Trouble> {
        let mut silent = 0;
        for _ in 0..500_000 / TRY {
            match token(m.chip.usb()) {
                Answer::Nothing => {
                    silent += 1;
                    if silent == SILENT {
                        return Err(Trouble::Silent(what));
                    }
                    m.run(FRAME)?;
                }
                Answer::Refused => return Err(Trouble::Refused(what)),
                Answer::Taken => {
                    m.run(TRY)?;
                    return Ok(None);
                }
                Answer::Said(data, odd) => {
                    m.run(TRY)?;
                    return Ok(Some((data, odd)));
                }
                Answer::Wait => {
                    silent = 0;
                    m.run(TRY)?;
                }
            }
        }
        Err(Trouble::Silent(what))
    }

    /// A request whose answer comes back.
    fn ask(
        &self,
        m: &mut Machine<impl Chip>,
        request: [u8; 8],
        what: &'static str,
    ) -> Result<Vec<u8>, Trouble> {
        let (address, wanted) = (self.address, u16::from_le_bytes([request[6], request[7]]));
        Self::until(m, what, |u| u.hear(address, 0, true, false, &request))?;
        let (mut out, mut expected) = (Vec::new(), true);
        loop {
            let (data, odd) = Self::until(m, what, |u| u.say(address, 0))?.unwrap_or_default();
            assert_eq!(odd, expected, "a packet is missing");
            expected = !expected;
            out.extend(&data);
            if data.len() < self.longest || out.len() >= usize::from(wanted) {
                break;
            }
        }
        Self::until(m, what, |u| u.hear(address, 0, false, true, &[]))?;
        Ok(out)
    }

    /// A request that carries something.
    fn tell(
        &self,
        m: &mut Machine<impl Chip>,
        request: [u8; 8],
        data: &[u8],
        what: &'static str,
    ) -> Result<(), Trouble> {
        let address = self.address;
        Self::until(m, what, |u| u.hear(address, 0, true, false, &request))?;
        if !data.is_empty() {
            Self::until(m, what, |u| u.hear(address, 0, false, true, data))?;
        }
        let end = Self::until(m, what, |u| u.say(address, 0))?.unwrap_or_default();
        assert_eq!(end, (Vec::new(), true), "the end of a request is empty");
        Ok(())
    }

    /// Says these bytes on the serial port, as soon as it can.
    pub fn send(&mut self, bytes: &[u8]) {
        self.waiting.extend(bytes);
    }

    /// Lets the machine run for this long, µs, and talks with it meanwhile.
    pub fn run(&mut self, m: &mut Machine<impl Chip>, us: u32) -> Result<(), Trouble> {
        for _ in 0..us.div_ceil(2 * TRY) {
            if !self.waiting.is_empty() {
                let n = self.waiting.len().min(64);
                let packet: Vec<u8> = self.waiting.iter().take(n).copied().collect();
                let (at, to, odd) = (self.address, self.speak, self.odd_out);
                if let Answer::Taken = m.chip.usb().hear(at, to, false, odd, &packet) {
                    self.odd_out = !odd;
                    self.waiting.drain(..n);
                }
            }
            m.run(TRY)?;
            if let Answer::Said(data, odd) = m.chip.usb().say(self.address, self.listen) {
                assert_eq!(odd, self.odd_in, "a packet is missing");
                self.odd_in = !odd;
                self.heard.extend(data);
            }
            m.run(TRY)?;
        }
        Ok(())
    }
}
