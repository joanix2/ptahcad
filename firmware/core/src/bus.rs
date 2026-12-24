//! A bus of serial servos, Feetech STS and compatible: who speaks, and when.
//!
//! Every [`CYCLE`] ms the master gives all its goals in one packet, then asks all the servos
//! for what they feel; they answer one after the other. A servo that does not answer is
//! counted, and does not hold up the others.

use heapless::Vec;

/// Servos on one bus.
pub const ON_BUS: usize = 16;
/// Between two rounds, ms.
pub const CYCLE: u32 = 10;
/// The longest that is said or heard in one round.
pub const LONGEST: usize = 256;
/// Steps of a whole turn.
pub const STEPS: f32 = 4096.0;

const EVERYBODY: u8 = 0xFE;
const SYNC_READ: u8 = 0x82;
const SYNC_WRITE: u8 = 0x83;
const TORQUE: u8 = 40;
const GOAL: u8 = 41; // acceleration, goal, time, speed: seven bytes
const FEELS: u8 = 56; // position, speed, load, volts, temperature, ..., current
const FELT: usize = 15;
const FORGET: u32 = 9; // ms in a round to hear the answers

/// What a servo feels.
#[derive(Debug, Clone, Copy, PartialEq, Default)]
pub struct Feeling {
    /// Its angle, degrees, from 0 to 360.
    pub angle: f32,
    /// Degrees a second.
    pub speed: f32,
    /// Its motor current, A.
    pub amps: f32,
    /// Its supply, V.
    pub volts: f32,
    /// Its temperature, °C.
    pub celsius: u8,
}

/// A servo of the bus.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct Member {
    /// Its number.
    pub id: u8,
    /// The angle asked for, degrees; `None`: free.
    pub goal: Option<f32>,
    /// What it said last.
    pub feels: Option<Feeling>,
    /// Rounds without an answer since.
    pub missed: u8,
    held: Option<bool>, // the torque it was told, if it is known to have heard
}

/// The one who speaks first.
#[derive(Debug, Default)]
pub struct Master {
    /// The servos, in the order of the program.
    pub members: Vec<Member, ON_BUS>,
    out: Vec<u8, LONGEST>,
    heard: Vec<u8, LONGEST>,
    since: u32,
    started: bool,
    asked: Option<Vec<u8, 64>>, // to be sent as it is
    raw: bool,                  // what is heard answers it
    /// The answer to what was sent as it is, until it is taken.
    pub answer: Option<Vec<u8, 64>>,
}

/// Writes a packet: `id`, `instruction` and its parameters, with its head and its check.
fn packet(out: &mut Vec<u8, LONGEST>, id: u8, instruction: u8, parameters: &[u8]) {
    let length = parameters.len() as u8 + 2;
    let sum = parameters
        .iter()
        .fold(id.wrapping_add(length).wrapping_add(instruction), |a, b| {
            a.wrapping_add(*b)
        });
    let _ = out.extend_from_slice(&[0xFF, 0xFF, id, length, instruction]);
    let _ = out.extend_from_slice(parameters);
    let _ = out.push(!sum);
}

/// The numbers of these servos have their sign in bit 15.
fn signed(low: u8, high: u8) -> f32 {
    let size = f32::from(u16::from_le_bytes([low, high & 0x7F]));
    if high & 0x80 != 0 { -size } else { size }
}

impl Feeling {
    fn read(b: &[u8; FELT]) -> Self {
        Self {
            angle: signed(b[0], b[1]) * 360.0 / STEPS,
            speed: signed(b[2], b[3]) * 360.0 / STEPS,
            volts: f32::from(b[6]) * 0.1,
            celsius: b[7],
            amps: signed(b[13], b[14]) * 0.0065,
        }
    }
}

impl Master {
    /// A bus with nobody on it.
    pub const fn new() -> Self {
        Self {
            members: Vec::new(),
            out: Vec::new(),
            heard: Vec::new(),
            since: 0,
            started: false,
            asked: None,
            raw: false,
            answer: None,
        }
    }

    /// Adds a servo; `false` when the bus is full.
    pub fn add(&mut self, id: u8) -> bool {
        self.members
            .push(Member {
                id,
                goal: None,
                feels: None,
                missed: 0,
                held: None,
            })
            .is_ok()
    }

    /// The power was cut: nothing that was said holds any more.
    pub fn forget(&mut self) {
        for m in &mut self.members {
            *m = Member {
                id: m.id,
                goal: None,
                feels: None,
                missed: 0,
                held: None,
            };
        }
        self.started = false;
        self.raw = false;
        self.heard.clear();
    }

    /// Sends bytes as they are in the next round.
    pub fn ask(&mut self, bytes: &[u8]) -> bool {
        self.asked = Vec::from_slice(bytes).ok();
        self.asked.is_some()
    }

    /// To be called every ms while the servos have their power, with what was heard since;
    /// what must be said now.
    pub fn tick(&mut self, now: u32, heard: &[u8]) -> &[u8] {
        for &b in heard {
            if self.heard.push(b).is_err() {
                self.heard.clear();
            }
        }
        self.listen();
        self.out.clear();
        let elapsed = now.wrapping_sub(self.since);
        if self.started && elapsed == FORGET && self.raw {
            self.answer = Vec::from_slice(&self.heard[..self.heard.len().min(64)]).ok();
            self.raw = false;
        }
        if !self.started || elapsed >= CYCLE {
            (self.since, self.started) = (now, true);
            self.heard.clear();
            if let Some(bytes) = self.asked.take() {
                self.raw = true;
                let _ = self.out.extend_from_slice(&bytes);
            } else {
                self.round();
            }
        }
        &self.out
    }

    /// One round: the torque of those for whom it changes, the goals, then the question.
    fn round(&mut self) {
        let mut said: Vec<u8, LONGEST> = Vec::new();
        let _ = said.extend_from_slice(&[GOAL, 7]);
        for m in &self.members {
            if let Some(angle) = m.goal {
                let steps = libm::roundf(angle * STEPS / 360.0).clamp(0.0, STEPS - 1.0) as u16;
                let [low, high] = steps.to_le_bytes();
                // As fast as it can: the goals themselves move little by little.
                let _ = said.extend_from_slice(&[m.id, 0, low, high, 0, 0, 0, 0]);
            }
        }
        if said.len() > 2 {
            packet(&mut self.out, EVERYBODY, SYNC_WRITE, &said);
        }
        said.clear();
        let _ = said.extend_from_slice(&[TORQUE, 1]);
        for m in &mut self.members {
            let hold = m.goal.is_some();
            if m.held != Some(hold) && m.feels.is_some() {
                let _ = said.extend_from_slice(&[m.id, u8::from(hold)]);
                m.held = Some(hold);
            }
        }
        if said.len() > 2 {
            packet(&mut self.out, EVERYBODY, SYNC_WRITE, &said);
        }
        said.clear();
        let _ = said.extend_from_slice(&[FEELS, FELT as u8]);
        for m in &mut self.members {
            m.missed = m.missed.saturating_add(1); // until it answers
            if m.missed > 20 {
                (m.feels, m.held) = (None, None); // it may have started again: say all again
            }
            let _ = said.push(m.id);
        }
        if said.len() > 2 {
            packet(&mut self.out, EVERYBODY, SYNC_READ, &said);
        }
    }

    /// Takes the whole answers out of what was heard.
    fn listen(&mut self) {
        if self.raw {
            return;
        }
        let size = FELT + 6;
        let mut at = 0;
        while at + size <= self.heard.len() {
            let p = &self.heard[at..at + size];
            let sum = p[2..size - 1].iter().fold(0_u8, |a, b| a.wrapping_add(*b));
            let good =
                p[0] == 0xFF && p[1] == 0xFF && p[3] == FELT as u8 + 2 && !sum == p[size - 1];
            if !good {
                at += 1;
                continue;
            }
            let (id, mut data) = (p[2], [0; FELT]);
            data.copy_from_slice(&p[5..5 + FELT]);
            if let Some(m) = self.members.iter_mut().find(|m| m.id == id) {
                (m.feels, m.missed) = (Some(Feeling::read(&data)), 0);
            }
            at += size;
        }
        let rest: Vec<u8, LONGEST> = Vec::from_slice(&self.heard[at..]).unwrap_or_default();
        self.heard = rest;
    }
}

/// Servos as the tests need them, built from the memory table of the STS3215.
#[cfg(test)]
pub(crate) mod fake {
    /// A servo that goes at once where it is told.
    pub(crate) struct Servo {
        pub(crate) id: u8,
        pub(crate) memory: [u8; 80],
    }

    impl Servo {
        pub(crate) fn new(id: u8, steps: u16) -> Self {
            let mut memory = [0; 80];
            memory[56..58].copy_from_slice(&steps.to_le_bytes());
            (memory[62], memory[63], memory[69]) = (74, 31, 10);
            Self { id, memory }
        }
    }

    /// The servos of a bus: they hear packets, and answer.
    pub(crate) fn hear(servos: &mut [Servo], said: &[u8]) -> Vec<u8> {
        let mut answers = Vec::new();
        let mut at = 0;
        while at < said.len() {
            assert_eq!(said[at..at + 2], [0xFF, 0xFF], "a packet starts here");
            let (id, length) = (said[at + 2], usize::from(said[at + 3]));
            let whole = &said[at + 2..at + 4 + length];
            let sum = whole[..whole.len() - 1]
                .iter()
                .fold(0_u8, |a, b| a.wrapping_add(*b));
            assert_eq!(!sum, whole[whole.len() - 1], "its check is right");
            let (instruction, p) = (whole[2], &whole[3..whole.len() - 1]);
            match instruction {
                0x01 => answers.extend(answer(id, &[])),
                0x82 => {
                    let (from, n) = (usize::from(p[0]), usize::from(p[1]));
                    for wanted in &p[2..] {
                        if let Some(s) = servos.iter().find(|s| s.id == *wanted) {
                            answers.extend(answer(s.id, &s.memory[from..from + n]));
                        }
                    }
                }
                0x83 => {
                    let (from, n) = (usize::from(p[0]), usize::from(p[1]));
                    for one in p[2..].chunks(n + 1) {
                        if let Some(s) = servos.iter_mut().find(|s| s.id == one[0]) {
                            s.memory[from..from + n].copy_from_slice(&one[1..]);
                            if s.memory[40] == 1 {
                                s.memory.copy_within(42..44, 56);
                            }
                        }
                    }
                }
                other => panic!("instruction {other}"),
            }
            at += 4 + length;
        }
        answers
    }

    fn answer(id: u8, data: &[u8]) -> Vec<u8> {
        let mut out = vec![0xFF, 0xFF, id, data.len() as u8 + 2, 0];
        out.extend(data);
        let sum = out[2..].iter().fold(0_u8, |a, b| a.wrapping_add(*b));
        out.push(!sum);
        out
    }
}

#[cfg(test)]
mod tests {
    use super::fake::{Servo, hear};
    use super::*;

    fn bus(ids: &[u8]) -> Master {
        let mut m = Master::new();
        assert!(ids.iter().all(|&id| m.add(id)));
        m
    }

    /// Runs the bus for some ms; the answers come 2 ms after the question, cut in two.
    fn run(m: &mut Master, servos: &mut [Servo], from: u32, ms: u32) {
        let mut late: std::vec::Vec<(u32, std::vec::Vec<u8>)> = std::vec::Vec::new();
        for now in from..from + ms {
            let heard: std::vec::Vec<u8> = late
                .iter()
                .filter(|(t, _)| *t == now)
                .flat_map(|(_, b)| b.clone())
                .collect();
            let said = m.tick(now, &heard).to_vec();
            if !said.is_empty() {
                let answers = hear(servos, &said);
                let half = answers.len() / 2;
                late.push((now + 2, answers[..half].to_vec()));
                late.push((now + 3, answers[half..].to_vec()));
            }
        }
    }

    #[test]
    fn a_ping_is_the_packet_of_the_manual() {
        let mut out = Vec::new();
        packet(&mut out, 1, 0x01, &[]);
        assert_eq!(out, [0xFF, 0xFF, 0x01, 0x02, 0x01, 0xFB]);
    }

    #[test]
    fn servos_say_where_they_are_before_they_hold() {
        let mut servos = [Servo::new(1, 1024), Servo::new(7, 3072)];
        let mut m = bus(&[1, 7]);
        run(&mut m, &mut servos, 0, 20);
        assert_eq!(m.members[0].feels.unwrap().angle, 90.0);
        let other = m.members[1].feels.unwrap();
        assert_eq!((other.angle, other.volts, other.celsius), (270.0, 7.4, 31));
        assert!((other.amps - 0.065).abs() < 1e-6);
        assert_eq!(servos[0].memory[40], 0); // free
        m.members[0].goal = Some(100.0);
        run(&mut m, &mut servos, 20, 40);
        assert_eq!(servos[0].memory[40], 1);
        assert_eq!(servos[1].memory[40], 0);
        assert!((m.members[0].feels.unwrap().angle - 100.0).abs() < 0.05);
        m.members[0].goal = None;
        run(&mut m, &mut servos, 60, 20);
        assert_eq!(servos[0].memory[40], 0);
    }

    #[test]
    fn a_silent_servo_is_counted_and_holds_nobody_up() {
        let mut servos = [Servo::new(1, 1024)];
        let mut m = bus(&[1, 2]);
        run(&mut m, &mut servos, 0, 300);
        assert_eq!(m.members[0].missed, 0);
        assert!(m.members[1].missed > 20);
        assert!(m.members[1].feels.is_none());
    }

    #[test]
    fn a_servo_that_starts_again_is_told_again() {
        let mut servos = [Servo::new(1, 1024)];
        let mut m = bus(&[1]);
        run(&mut m, &mut servos, 0, 20);
        m.members[0].goal = Some(90.0);
        run(&mut m, &mut servos, 20, 20);
        assert_eq!(servos[0].memory[40], 1);
        run(&mut m, &mut [], 40, 400); // unplugged
        servos[0] = Servo::new(1, 1024);
        run(&mut m, &mut servos, 440, 40);
        assert_eq!(servos[0].memory[40], 1);
    }

    #[test]
    fn noise_is_skipped() {
        let mut m = bus(&[1]);
        let mut servos = [Servo::new(1, 512)];
        let said = m.tick(0, &[]).to_vec();
        let mut heard = vec![0xFF, 0x00, 0xFF];
        heard.extend(hear(&mut servos, &said));
        m.tick(1, &heard);
        assert_eq!(m.members[0].feels.unwrap().angle, 45.0);
    }

    #[test]
    fn bytes_are_passed_as_they_are() {
        let mut servos = [Servo::new(5, 512)];
        let mut m = bus(&[5]);
        assert!(m.ask(&[0xFF, 0xFF, 5, 2, 1, 0xF7]));
        assert!(!m.ask(&[0; 65]));
        assert!(m.ask(&[0xFF, 0xFF, 5, 2, 1, 0xF7]));
        run(&mut m, &mut servos, 0, 12);
        assert_eq!(m.answer.as_deref(), Some(&[0xFF, 0xFF, 5, 2, 0, 0xF8][..]));
        assert_eq!(m.members[0].feels, None); // no round was made
        run(&mut m, &mut servos, 12, 12);
        assert!(m.members[0].feels.is_some());
    }
}
