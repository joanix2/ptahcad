//! Two wires and the devices that are plugged into them (I2C), as the standard describes them
//! (UM10204): everyone only holds a wire low or leaves it, and the board pulls it up. The
//! devices follow the wires, whoever moves them, and what is too fast for them stops the
//! machine.

use crate::cpu::Stop;

/// The wire of the data.
pub const DATA: usize = 0;
/// The wire of the clock.
pub const CLOCK: usize = 1;

/// The shortest times of the standard, ns.
#[derive(Debug, Clone, Copy)]
struct Limits {
    /// The clock low, then high.
    low: u64,
    high: u64,
    /// The data is there before the clock rises, and stays after it has fallen.
    ready: u64,
    stays: u64,
    /// From a start to the first clock.
    begins: u64,
    /// The clock is high before a start that nothing ended, or before the end.
    again: u64,
    ends: u64,
    /// Between the end and the next start.
    rests: u64,
}

/// Up to 100 kHz, what all the devices follow.
const SLOW: Limits = Limits {
    low: 4700,
    high: 4000,
    ready: 250,
    stays: 300,
    begins: 4000,
    again: 4700,
    ends: 4000,
    rests: 4700,
};
/// Up to 400 kHz.
const FAST: Limits = Limits {
    low: 1300,
    high: 600,
    ready: 100,
    stays: 300,
    begins: 600,
    again: 600,
    ends: 600,
    rests: 1300,
};

/// What a device does.
#[derive(Debug, Clone, Copy, Default, PartialEq, Eq)]
enum Doing {
    /// Nothing: it waits for a start.
    #[default]
    Nothing,
    /// It hears the number of the one that is called.
    Called,
    /// It takes what it is told; at first, the place where it goes.
    Takes,
    /// It says what it holds.
    Says,
}

/// A device like most sensors: 256 places of one byte, or more. The first byte that it is told,
/// or the first two when one is not enough, is the place where the next ones go, or where it
/// starts to say what it holds.
#[derive(Debug, Clone)]
pub struct Device {
    /// Its number, on seven bits.
    pub address: u8,
    /// What it holds.
    pub memory: Vec<u8>,
    /// All that it was told the last time.
    pub told: Vec<u8>,
    place: usize,
    doing: Doing,
    byte: u8,
    bits: u32, // of this byte, the answer to it being the ninth
    holds: bool,
}

impl Device {
    /// With this number, holding zeros.
    pub fn new(address: u8) -> Self {
        Self {
            address,
            memory: vec![0; 256],
            told: Vec::new(),
            place: 0,
            doing: Doing::Nothing,
            byte: 0,
            bits: 0,
            holds: false,
        }
    }

    /// It holds these bytes from this place on.
    pub fn hold(&mut self, place: usize, bytes: &[u8]) {
        let end = place + bytes.len();
        if end > self.memory.len() {
            self.memory.resize(end, 0);
        }
        self.memory[place..end].copy_from_slice(bytes);
    }

    /// The place where it is, and it goes to the next one; after the last, the first.
    fn here(&mut self) -> usize {
        let here = self.place % self.memory.len();
        self.place = here + 1;
        here
    }

    /// It was told a byte: a part of the place, or what goes there.
    fn take(&mut self) {
        self.told.push(self.byte);
        let places = if self.memory.len() > 256 { 2 } else { 1 };
        match self.told.len() {
            1 => self.place = usize::from(self.byte),
            n if n <= places => self.place = self.place << 8 | usize::from(self.byte),
            _ => {
                let here = self.here();
                self.memory[here] = self.byte;
            }
        }
    }

    fn go(&mut self, doing: Doing) {
        (self.doing, self.byte, self.bits, self.holds) = (doing, 0, 0, false);
    }

    /// The clock rises: the data is read.
    fn rise(&mut self, data: bool) {
        self.bits += 1;
        match self.doing {
            Doing::Called | Doing::Takes if self.bits <= 8 => {
                self.byte = self.byte << 1 | u8::from(data);
            }
            // Nobody wants the next byte.
            Doing::Says if self.bits == 9 && data => self.go(Doing::Nothing),
            _ => {}
        }
    }

    /// The clock falls: the data may change.
    fn fall(&mut self) {
        match (self.doing, self.bits) {
            (Doing::Called, 8) if self.byte >> 1 != self.address => self.go(Doing::Nothing),
            (Doing::Called, 8) => self.holds = true,
            (Doing::Called, 9) if self.byte & 1 == 0 => {
                self.told.clear();
                self.go(Doing::Takes);
            }
            (Doing::Takes, 8) => {
                self.take();
                self.holds = true;
            }
            (Doing::Takes, 9) => self.go(Doing::Takes),
            (Doing::Called | Doing::Says, 9) => {
                self.go(Doing::Says);
                let here = self.here();
                self.byte = self.memory[here];
                self.holds = self.byte >> 7 == 0;
            }
            (Doing::Says, 8) => self.holds = false,
            (Doing::Says, n) => self.holds = self.byte >> (7 - n) & 1 == 0,
            _ => {}
        }
    }
}

/// A level, and since when, in cycles.
#[derive(Debug, Clone, Copy)]
struct Level {
    high: bool,
    since: u64,
}

/// The wires of a plug, and what is on them.
#[derive(Debug)]
pub struct Plug {
    /// Its name.
    pub name: String,
    /// The pins of the chip: the data, the clock.
    pub pins: [&'static str; 2],
    /// The devices.
    pub devices: Vec<Device>,
    stuck: [bool; 2],
    chip: [bool; 2],
    levels: [Level; 2],
    limits: Limits,
    hz: u64,
    began: Option<u64>, // the last start, until the end
    ended: u64,
}

impl Plug {
    /// Without any device, at so many bits a second, for a chip with so many cycles a second.
    pub fn new(name: &str, pins: [&'static str; 2], speed: u32, hz: u64) -> Self {
        let level = Level {
            high: true,
            since: 0,
        };
        Self {
            name: name.into(),
            pins,
            devices: Vec::new(),
            stuck: [false; 2],
            chip: [false; 2],
            levels: [level; 2],
            limits: if speed > 100_000 { FAST } else { SLOW },
            hz,
            began: None,
            ended: 0,
        }
    }

    /// The level of a wire.
    pub fn high(&self, wire: usize) -> bool {
        let held = wire == DATA && self.devices.iter().any(|d| d.holds);
        !(self.chip[wire] || self.stuck[wire] || held)
    }

    /// The chip holds a wire low, or leaves it.
    pub fn pull(&mut self, wire: usize, low: bool, at: u64) -> Result<(), Stop> {
        let clock = self.levels[CLOCK];
        if wire == DATA && !clock.high && self.short(clock.since, at, self.limits.stays) {
            return self.fast("the data changes as the clock falls");
        }
        self.chip[wire] = low;
        self.follow(at, true)
    }

    /// Something broken holds a wire low for ever, or no longer does.
    pub fn stick(&mut self, wire: usize, low: bool, at: u64) {
        self.stuck[wire] = low;
        let _ = self.follow(at, false);
    }

    /// The chip starts again, and leaves the wires whatever was being said.
    pub fn leave(&mut self, at: u64) {
        self.chip = [false; 2];
        let _ = self.follow(at, false);
    }

    fn short(&self, since: u64, at: u64, ns: u64) -> bool {
        (at - since) * 1_000_000_000 < ns * self.hz
    }

    fn fast(&self, why: &str) -> Result<(), Stop> {
        Err(Stop::Fault(format!("on {}, {why}", self.name)))
    }

    /// The levels after a change, and what the devices make of it.
    fn follow(&mut self, at: u64, checked: bool) -> Result<(), Stop> {
        let [data, clock] = self.levels;
        let now = self.high(CLOCK);
        if clock.high != now {
            if checked {
                self.check_clock(at, now)?;
            }
            self.levels[CLOCK] = Level {
                high: now,
                since: at,
            };
            for d in &mut self.devices {
                if now {
                    d.rise(data.high);
                } else {
                    d.fall();
                }
            }
        }
        let now = self.high(DATA);
        if data.high == now {
            return Ok(());
        }
        self.levels[DATA] = Level {
            high: now,
            since: at,
        };
        if !self.levels[CLOCK].high {
            return Ok(());
        }
        // The data only changes under a high clock for a start or for the end.
        let before = clock.since;
        let l = self.limits;
        let short = match (now, self.began) {
            (true, _) => self.short(before, at, l.ends),
            (false, Some(_)) => self.short(before, at, l.again),
            (false, None) => self.short(self.ended, at, l.rests),
        };
        if short && checked {
            return self.fast("a start or an end comes too early");
        }
        for d in &mut self.devices {
            d.go(if now { Doing::Nothing } else { Doing::Called });
        }
        self.began = (!now).then_some(at);
        if now {
            self.ended = at;
        }
        Ok(())
    }

    fn check_clock(&self, at: u64, rises: bool) -> Result<(), Stop> {
        let ([data, clock], l) = (self.levels, self.limits);
        if rises {
            if self.short(clock.since, at, l.low) || self.short(data.since, at, l.ready) {
                return self.fast("the clock rises too early");
            }
            return Ok(());
        }
        let started = self.began.filter(|&began| began >= clock.since);
        let short = match started {
            Some(began) => self.short(began, at, l.begins),
            None => self.short(clock.since, at, l.high),
        };
        if short {
            return self.fast("the clock falls too early");
        }
        Ok(())
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    /// A clock of 1 MHz: a cycle is a µs.
    const HZ: u64 = 1_000_000;

    /// Someone who moves the wires by hand, 5 µs at a time.
    struct Hand {
        plug: Plug,
        at: u64,
    }

    impl Hand {
        fn new() -> Self {
            let mut plug = Plug::new("TEST", ["data", "clock"], 100_000, HZ);
            plug.devices.push(Device::new(0x29));
            plug.devices[0].hold(0, &std::array::from_fn::<u8, 256, _>(|k| k as u8));
            Self { plug, at: 100 }
        }

        fn wire(&mut self, wire: usize, high: bool) {
            self.at += 5;
            self.plug.pull(wire, !high, self.at).unwrap();
        }

        fn start(&mut self) {
            self.wire(DATA, true);
            self.wire(CLOCK, true);
            self.wire(DATA, false);
            self.wire(CLOCK, false);
        }

        fn stop(&mut self) {
            self.wire(DATA, false);
            self.wire(CLOCK, true);
            self.wire(DATA, true);
        }

        fn bit(&mut self, high: bool) -> bool {
            self.wire(DATA, high);
            self.wire(CLOCK, true);
            let seen = self.plug.high(DATA);
            self.wire(CLOCK, false);
            seen
        }

        /// Says a byte; whether someone took it.
        fn say(&mut self, byte: u8) -> bool {
            for k in (0..8).rev() {
                self.bit(byte >> k & 1 != 0);
            }
            !self.bit(true)
        }

        fn hear(&mut self, last: bool) -> u8 {
            let byte = (0..8).fold(0, |all, _| all << 1 | u8::from(self.bit(true)));
            self.bit(last);
            byte
        }
    }

    #[test]
    fn a_device_takes_then_says() {
        let mut h = Hand::new();
        h.start();
        assert!(h.say(0x29 << 1));
        assert!([0x10, 7, 8].map(|b| h.say(b)).iter().all(|taken| *taken));
        h.stop();
        let d = &h.plug.devices[0];
        assert_eq!(
            (&d.memory[0x0F..0x13], &d.told[..]),
            (&[0x0F, 7, 8, 0x12][..], &[0x10, 7, 8][..])
        );
        h.start();
        h.say(0x29 << 1);
        h.say(0x10);
        h.start(); // nothing ended the first part
        assert!(h.say(0x29 << 1 | 1));
        assert_eq!([h.hear(false), h.hear(false), h.hear(true)], [7, 8, 0x12]);
        h.stop();
        assert!(h.plug.high(DATA) && h.plug.high(CLOCK));
    }

    #[test]
    fn a_device_with_many_places_hears_its_place_in_two_bytes() {
        let mut h = Hand::new();
        h.plug.devices[0].hold(0x10F, &[0xEA, 0xCC]);
        h.start();
        assert!([0x29 << 1, 1, 0x0E, 5].map(|b| h.say(b)).iter().all(|t| *t));
        h.stop();
        h.start();
        assert!([0x29 << 1, 1, 0x0E].map(|b| h.say(b)).iter().all(|t| *t));
        h.start();
        h.say(0x29 << 1 | 1);
        let said = [h.hear(false), h.hear(false), h.hear(false), h.hear(true)];
        assert_eq!(said, [5, 0xEA, 0xCC, 0]); // the first place comes after the last
        h.stop();
    }

    #[test]
    fn nobody_answers_to_another_number() {
        let mut h = Hand::new();
        h.start();
        assert!(!h.say(0x2A << 1));
        h.stop();
    }

    #[test]
    fn a_device_cut_in_a_byte_holds_the_wire_for_some_clocks() {
        let mut h = Hand::new();
        h.plug.devices[0].hold(0, &[0; 256]);
        h.start();
        h.say(0x29 << 1 | 1);
        h.bit(true);
        h.plug.leave(h.at);
        assert!(!h.plug.high(DATA)); // it still says the rest of its byte
        let clocks = (0..9).take_while(|_| {
            let free = h.plug.high(DATA);
            h.wire(CLOCK, false);
            h.wire(CLOCK, true);
            !free
        });
        assert!(clocks.count() < 9);
        h.wire(CLOCK, false);
        h.stop();
        h.start();
        assert!(h.say(0x29 << 1));
    }

    #[test]
    fn too_fast_is_said() {
        let mut h = Hand::new();
        h.start();
        h.plug.pull(CLOCK, false, h.at + 4).unwrap_err();
    }
}
