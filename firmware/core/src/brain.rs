//! What the board does: goals become pulses and packets, and what goes wrong stops what must
//! stop. It knows no hardware: it is given the time and what is measured, and says what to
//! put out.
//!
//! A group of servos goes from one [`Mode`] to the next. Goals switch its power on, then its
//! servos start one after the other. Without goals they stay where they are, and are left
//! free later. A fault leaves the group free until the computer says that it has seen it;
//! what is wrong while the servos are free only keeps them from starting.

use heapless::{Deque, Vec};

use crate::attitude::{Attitude, Sample};
use crate::bus::{Master, ON_BUS};
use crate::message::{Answer, Command, PROTOCOL, Packet, Refusal};
use crate::program::{BUSES, GROUPS, OTHERS, Program, Reach, SERVOS, Says, WRONGS, Wire, Wrong};
use crate::talk::{self, Ended, Exchange};

/// What a group of servos does.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
#[repr(u8)]
pub enum Mode {
    /// Free, without power.
    Off = 0,
    /// Free, with power: they can be turned by hand and say where they are.
    Open = 1,
    /// Going where they are told.
    Active = 2,
    /// The computer is silent: they stay where they are.
    Holding = 3,
    /// Free, without power, until the fault is cleared.
    Fault = 4,
}

/// How long a bus servo may take to say where it is, once it has its power, ms.
const WAKES: u32 = 1500;
/// A fault must last this long, ms.
const SURE: u32 = 3;
/// Between two looks at where a servo must be, ms: it takes a new pulse every 20 ms, and the
/// smallest chips count slowly. A servo that stops does it at once.
const LOOKS: u32 = 4;
/// The last bit of `wrong`: servos that do not answer. Before it, a bit for each fault pin of
/// the program, then one for each of its guards, whatever the chip.
const ABSENT: u32 = 1 << WRONGS;

/// What the board asks of the chip itself.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Wish {
    /// Start again.
    Restart,
    /// Start in the loader, to receive a new program.
    Loader,
    /// Keep the trims in the memory that stays.
    Keep,
}

/// What is measured, once a ms.
#[derive(Debug, Clone, Default)]
pub struct Inputs {
    /// The level of each fault pin.
    pub levels: [bool; OTHERS],
    /// The voltage of each measure, V.
    pub volts: [f32; OTHERS],
    /// What each sensor says.
    pub says: [bool; OTHERS],
}

/// What to put out.
#[derive(Debug, Clone, PartialEq)]
pub struct Outputs {
    /// The pulse of each servo on pulses, µs; `None`: no pulse.
    pub pulses: [Option<f32>; SERVOS],
    /// The pulses that have just changed, one bit each.
    pub fresh: u32,
    /// The power of the servos, in the order of the program.
    pub enables: [bool; GROUPS],
    /// The other outputs.
    pub switches: [bool; OTHERS],
    /// The lights.
    pub lights: [bool; OTHERS],
}

#[derive(Debug, Clone, Copy)]
struct Group {
    mode: Mode,
    since: u32,        // of its power
    last: Option<u32>, // goals for it, or a wish to have it open
}

/// A servo between two goals.
#[derive(Debug, Clone, Copy)]
struct Joint {
    trim: f32,
    from: f32,
    to: Option<f32>,
    start: u32,
    over: f32, // ms
    on: bool,  // it has started
}

impl Joint {
    const FREE: Self = Self {
        trim: 0.0,
        from: 0.0,
        to: None,
        start: 0,
        over: 0.0,
        on: false,
    };

    fn at(&self, now: u32) -> f32 {
        let Some(to) = self.to else { return self.from };
        let done = now.wrapping_sub(self.start) as f32;
        if done >= self.over {
            to
        } else {
            self.from + (to - self.from) * done / self.over
        }
    }

    /// Stops where it is.
    fn freeze(&mut self, now: u32) {
        (self.from, self.over) = (self.at(now), 0.0);
        if self.to.is_some() {
            self.to = Some(self.from);
        }
    }
}

/// What a device answered to, and how it went: the number of the command, the plug.
type Heard = (u8, u8, Ended);

/// The program at work.
pub struct Brain<'a> {
    /// The board.
    pub program: Program<'a>,
    /// Where down is.
    pub attitude: Attitude,
    wrong_text: Option<Wrong>,
    groups: Vec<Group, GROUPS>,
    joints: [Joint; SERVOS],
    places: Vec<(usize, usize), SERVOS>, // bus and place on it, of each bus servo
    masters: Vec<Master, BUSES>,
    measured: [f32; OTHERS],
    said: [bool; OTHERS],  // by the sensors
    beyond: [u32; OTHERS], // since when each guard is out of its limits; 0: it is not
    raised: [u32; OTHERS], // the same for the fault pins
    wrong: u32,            // what stopped somebody, until it is cleared
    now_wrong: u32,        // what is wrong now
    next_start: u32,
    switches: [bool; OTHERS],
    later: [Option<(u32, bool)>; OTHERS],
    linked: Option<u32>,
    number: u8,
    lost: u32,
    reported: u32,
    line: Option<usize>,
    hello: Option<u8>,
    done: Deque<(u8, u8), 16>,
    raw: Option<(u8, usize)>,
    talk: Option<Exchange>, // to be said to a device
    talking: bool,          // its answer is not there yet
    heard: Option<(Heard, Vec<u8, { talk::LONGEST }>)>,
    wish: Option<Wish>,
    out: Outputs,
    keeper: u8, // the number of the command that asked to keep the trims
    now: u32,
}

fn passed(now: u32, since: u32, ms: f32) -> bool {
    now.wrapping_sub(since) as f32 >= ms
}

impl Default for Brain<'_> {
    fn default() -> Self {
        Self::new()
    }
}

impl<'a> Brain<'a> {
    /// A board without a program: it moves nothing.
    pub const fn new() -> Self {
        Self {
            program: Program::new(),
            attitude: Attitude::new(),
            wrong_text: None,
            groups: Vec::new(),
            joints: [Joint::FREE; SERVOS],
            places: Vec::new(),
            masters: Vec::new(),
            measured: [0.0; OTHERS],
            said: [false; OTHERS],
            beyond: [0; OTHERS],
            raised: [0; OTHERS],
            wrong: 0,
            now_wrong: 0,
            next_start: 0,
            switches: [false; OTHERS],
            later: [None; OTHERS],
            linked: None,
            number: 0,
            lost: 0,
            reported: 0,
            line: None,
            hello: None,
            done: Deque::new(),
            raw: None,
            talk: None,
            talking: false,
            heard: None,
            wish: None,
            out: Outputs {
                pulses: [None; SERVOS],
                fresh: 0,
                enables: [false; GROUPS],
                switches: [false; OTHERS],
                lights: [false; OTHERS],
            },
            keeper: 0,
            now: 0,
        }
    }

    /// Takes the text of the board, once, before anything else; everything is off. A text
    /// that means nothing leaves a board that moves nothing, and says why when it is asked.
    pub fn load(&mut self, text: &'a str) {
        self.wrong_text = self.program.load(text).err();
        for _ in &self.program.groups {
            let _ = self.groups.push(Group {
                mode: Mode::Off,
                since: 0,
                last: None,
            });
        }
        for _ in &self.program.buses {
            let _ = self.masters.push(Master::new());
        }
        for s in &self.program.servos {
            let mut place = (usize::MAX, 0);
            if let Wire::Bus { bus, id, .. } = s.wire {
                place = (bus, self.masters[bus].members.len());
                if !self.masters[bus].add(id) {
                    place = (usize::MAX, ON_BUS); // never answers: said as an absent servo
                }
            }
            let _ = self.places.push(place);
        }
        for (state, s) in self.switches.iter_mut().zip(&self.program.switches) {
            *state = s.on;
        }
    }

    /// The chip cannot do what the text asks on this net: nothing moves, as with a text that
    /// means nothing.
    pub fn refuse(&mut self, net: &str, why: &'static str) {
        let on = |line: &str| {
            line.split_ascii_whitespace()
                .any(|word| word.starts_with(net))
        };
        let line = self.program.lines().position(on).map_or(1, |k| k + 1);
        let line = u8::try_from(line).unwrap_or(u8::MAX);
        self.wrong_text = Some(Wrong { line, why });
        self.program.clear();
        self.groups.clear();
        self.places.clear();
        self.masters.clear();
    }

    /// Whether the board does what its text says.
    pub fn ready(&self) -> bool {
        self.wrong_text.is_none()
    }

    /// The mode of a group.
    pub fn mode(&self, group: usize) -> Mode {
        self.groups[group].mode
    }

    /// The trims, to be kept or given back after a power cut, degrees.
    pub fn trims(&self) -> [f32; SERVOS] {
        self.joints.map(|j| j.trim)
    }

    /// Gives back the trims kept in the memory.
    pub fn set_trims(&mut self, trims: &[f32; SERVOS]) {
        for (joint, &trim) in self.joints.iter_mut().zip(trims) {
            joint.trim = trim;
        }
    }

    /// What the chip must do, once.
    pub fn wish(&mut self) -> Option<Wish> {
        self.wish.take()
    }

    /// Whether the memory took the trims.
    pub fn kept(&mut self, well: bool) {
        let result = if well { Ok(()) } else { Err(Refusal::Memory) };
        self.say_done(self.keeper, result);
    }

    /// Frames that arrived broken since the start.
    pub fn set_lost(&mut self, lost: u32) {
        self.lost = lost;
    }

    // ---- what the computer says -----------------------------------------------------------

    /// Takes the payload of a frame.
    pub fn receive(&mut self, payload: &[u8]) {
        let Some((number, command)) = Command::read(payload) else {
            let number = payload.get(1).copied().unwrap_or(0);
            return self.say_done(number, Err(Refusal::Unknown));
        };
        self.number = number;
        let result = match command {
            Command::Hello => {
                (self.hello, self.line) = (Some(number), Some(0));
                return;
            }
            Command::Goals { over, goals } => match self.goals(over, goals) {
                Ok(()) => return, // the reports show it: no answer to each of them
                refused => refused,
            },
            Command::Stop => {
                (0..self.groups.len()).for_each(|g| self.leave(g, Mode::Off));
                Ok(())
            }
            Command::Clear => {
                self.wrong = 0;
                for g in self.groups.iter_mut().filter(|g| g.mode == Mode::Fault) {
                    g.mode = Mode::Off;
                }
                Ok(())
            }
            Command::Reboot { loader } => {
                (0..self.groups.len()).for_each(|g| self.leave(g, Mode::Off));
                self.wish = Some(if loader { Wish::Loader } else { Wish::Restart });
                Ok(())
            }
            Command::Trim { index, angle, keep } => {
                match self.trim(usize::from(index), angle, keep) {
                    Ok(()) if keep => return, // said once the memory has taken it
                    result => result,
                }
            }
            Command::Raw { bus, bytes } => match self.pass(number, usize::from(bus), bytes) {
                Ok(()) => return, // the answer of the servo is the answer
                refused => refused,
            },
            Command::Talk {
                plug,
                address,
                more,
                hear,
                say,
            } => match self.talk(number, plug, address, more, hear, say) {
                Ok(()) => return, // the answer of the device is the answer
                refused => refused,
            },
            Command::Open { group } => self.open(usize::from(group)),
            Command::Switch { index, on, delay } => {
                let index = usize::from(index);
                if index < self.program.switches.len() {
                    let when = self.now.wrapping_add(u32::from(delay) * 1000);
                    self.later[index] = Some((when, on));
                    Ok(())
                } else {
                    Err(Refusal::Nowhere)
                }
            }
        };
        self.say_done(number, result);
    }

    fn say_done(&mut self, number: u8, result: Result<(), Refusal>) {
        let _ = self
            .done
            .push_back((number, result.map_or_else(|why| why as u8, |()| 0)));
    }

    fn goals(&mut self, over: u16, goals: crate::message::Goals<'_>) -> Result<(), Refusal> {
        let mut result = Ok(());
        self.linked = Some(self.now);
        for (index, angle) in goals {
            let Some(&servo) = self.program.servos.get(index) else {
                result = Err(Refusal::Nowhere);
                continue;
            };
            match self.groups[servo.group].mode {
                _ if self.stopped(servo.group) => {
                    result = Err(Refusal::Fault);
                    continue;
                }
                Mode::Off => self.power(servo.group, Mode::Active),
                _ => self.groups[servo.group].mode = Mode::Active,
            }
            self.groups[servo.group].last = Some(self.now);
            let joint = &mut self.joints[index];
            joint.from = joint.at(self.now);
            let to = angle.clamp(servo.lowest, servo.highest);
            joint.to = Some(to);
            joint.start = self.now;
            joint.over = f32::from(over).max((to - joint.from).abs() / servo.fastest * 1000.0);
        }
        result
    }

    fn trim(&mut self, index: usize, angle: i16, keep: bool) -> Result<(), Refusal> {
        if index >= self.program.servos.len() {
            return Err(Refusal::Nowhere);
        }
        if keep
            && self
                .groups
                .iter()
                .any(|g| matches!(g.mode, Mode::Active | Mode::Holding))
        {
            return Err(Refusal::Busy); // the chip stops for a while when it writes
        }
        self.joints[index].trim = f32::from(angle) / 100.0;
        if keep {
            (self.wish, self.keeper) = (Some(Wish::Keep), self.number);
        }
        Ok(())
    }

    fn open(&mut self, group: usize) -> Result<(), Refusal> {
        match self.groups.get(group).map(|g| g.mode) {
            None => Err(Refusal::Nowhere),
            Some(_) if self.stopped(group) => Err(Refusal::Fault),
            Some(Mode::Active | Mode::Holding) => Err(Refusal::Busy),
            Some(mode) => {
                if mode == Mode::Off {
                    self.power(group, Mode::Open);
                }
                self.groups[group].last = Some(self.now);
                Ok(())
            }
        }
    }

    fn pass(&mut self, number: u8, bus: usize, bytes: &[u8]) -> Result<(), Refusal> {
        if bus >= self.masters.len() {
            return Err(Refusal::Nowhere);
        }
        let servos = self.program.servos.iter();
        let on_it: Vec<usize, SERVOS> = servos
            .filter(|s| matches!(s.wire, Wire::Bus { bus: b, .. } if b == bus))
            .map(|s| s.group)
            .collect();
        for group in on_it {
            self.open(group)?;
        }
        if !self.masters[bus].ask(bytes) {
            return Err(Refusal::Unknown);
        }
        self.raw = Some((number, bus));
        Ok(())
    }

    // ---- devices on two wires ------------------------------------------------------------------

    fn talk(
        &mut self,
        number: u8,
        plug: u8,
        address: u8,
        more: bool,
        hear: u8,
        say: &[u8],
    ) -> Result<(), Refusal> {
        let (plug, hear) = (usize::from(plug), usize::from(hear));
        if plug >= self.program.plugs.len() {
            return Err(Refusal::Nowhere);
        }
        if self.talking {
            return Err(Refusal::Speaking);
        }
        let nothing = say.is_empty() && hear == 0;
        if address > 0x7F || hear > talk::LONGEST || nothing {
            return Err(Refusal::Unknown);
        }
        let say = Vec::from_slice(say).map_err(|_| Refusal::Unknown)?;
        self.talking = true;
        self.talk = Some(Exchange {
            number,
            plug,
            address,
            say,
            hear,
            more,
        });
        Ok(())
    }

    /// What is to be said to a device now, once.
    pub fn to_say(&mut self) -> Option<Exchange> {
        self.talk.take()
    }

    /// What a device answered.
    pub fn heard(&mut self, to: &Exchange, ended: Ended, bytes: Vec<u8, { talk::LONGEST }>) {
        self.heard = Some(((to.number, to.plug as u8, ended), bytes));
        self.talking = false;
    }

    // ---- power -------------------------------------------------------------------------------

    fn power(&mut self, group: usize, mode: Mode) {
        self.groups[group] = Group {
            mode,
            since: self.now,
            last: Some(self.now),
        };
        for (joint, servo) in self.joints.iter_mut().zip(&self.program.servos) {
            if servo.group == group {
                *joint = Joint {
                    trim: joint.trim,
                    ..Joint::FREE
                };
            }
        }
    }

    fn leave(&mut self, group: usize, mode: Mode) {
        if self.groups[group].mode == Mode::Fault && mode == Mode::Off {
            return; // a fault is only left by `Clear`
        }
        self.groups[group].mode = mode;
        for (k, servo) in self.program.servos.iter().enumerate() {
            if servo.group == group {
                let trim = self.joints[k].trim;
                self.joints[k] = Joint {
                    trim,
                    ..Joint::FREE
                };
            }
        }
        for (bus, master) in self.masters.iter_mut().enumerate() {
            let mut on_it = self
                .program
                .servos
                .iter()
                .filter(|s| matches!(s.wire, Wire::Bus { bus: b, .. } if b == bus));
            if on_it.all(|s| matches!(self.groups[s.group].mode, Mode::Off | Mode::Fault)) {
                master.forget();
            }
        }
    }

    fn powered(&self, group: usize) -> bool {
        !matches!(self.groups[group].mode, Mode::Off | Mode::Fault)
    }

    fn rise(&self, group: usize) -> f32 {
        let feeds = self
            .program
            .enables
            .iter()
            .filter(|e| e.groups.is_empty() || e.groups.contains(&group));
        feeds.map(|e| e.rise).fold(0.0, f32::max)
    }

    /// Whether something keeps a group from starting: a fault, or what is wrong now.
    fn stopped(&self, group: usize) -> bool {
        let pins = self.program.faults.iter().map(|f| f.reach);
        let guards = self.program.guards.iter().map(|g| g.reach);
        let reaches = |(k, reach): (usize, Reach)| {
            self.now_wrong >> k & 1 != 0 && (reach == Reach::All || reach == Reach::Group(group))
        };
        self.groups[group].mode == Mode::Fault || pins.chain(guards).enumerate().any(reaches)
    }

    fn stop(&mut self, reach: Reach) {
        match reach {
            Reach::Nobody => {}
            Reach::Group(g) => self.leave(g, Mode::Fault),
            Reach::All => (0..self.groups.len()).for_each(|g| self.leave(g, Mode::Fault)),
        }
    }

    // ---- every ms ----------------------------------------------------------------------------

    /// Takes a reading of the motion sensor, `dt` seconds after the last one.
    pub fn moved(&mut self, sample: Sample, dt: f32) {
        self.attitude.update(sample, dt);
    }

    /// One ms has passed: what is measured, and what to put out.
    pub fn tick(&mut self, now: u32, inputs: &Inputs) -> &Outputs {
        self.now = now;
        self.watch(inputs);
        self.silence();
        for (k, later) in self.later.iter_mut().enumerate() {
            if let Some((_, on)) = later.take_if(|(when, _)| now.wrapping_sub(*when) < u32::MAX / 2)
            {
                self.switches[k] = on;
            }
        }
        self.start();
        self.put_out();
        &self.out
    }

    /// Looks for what is wrong.
    fn watch(&mut self, inputs: &Inputs) {
        self.now_wrong = 0;
        self.said = inputs.says;
        for (k, m) in self.program.measures.iter().enumerate() {
            self.measured[k] = inputs.volts[k] * m.scale + m.offset;
        }
        for k in 0..self.program.faults.len() {
            let f = self.program.faults[k];
            let bad = self.watched(f.reach, f.blind) && inputs.levels[k] != f.well;
            if self.lasts(bad, k, false, SURE as f32) {
                self.raise(k, f.reach);
            }
        }
        for k in 0..self.program.guards.len() {
            let g = self.program.guards[k];
            let v = self.measured[g.measure];
            let bad = self.watched(g.reach, g.blind) && (v < g.lowest || v > g.highest);
            if self.lasts(bad, k, true, g.after) {
                self.raise(self.program.faults.len() + k, g.reach);
            }
        }
    }

    /// Whether what concerns these servos is looked at: always when `blind` is negative, else
    /// once they have had their power for this long, ms.
    fn watched(&self, reach: Reach, blind: f32) -> bool {
        let on = |g: &Group| {
            !matches!(g.mode, Mode::Off | Mode::Fault) && passed(self.now, g.since, blind)
        };
        blind < 0.0
            || match reach {
                Reach::Group(g) => on(&self.groups[g]),
                _ => self.groups.iter().any(on),
            }
    }

    fn lasts(&mut self, bad: bool, k: usize, guard: bool, ms: f32) -> bool {
        let since = if guard {
            &mut self.beyond[k]
        } else {
            &mut self.raised[k]
        };
        if !bad {
            *since = 0;
            return false;
        }
        if *since == 0 {
            *since = self.now.max(1);
        }
        passed(self.now, *since, ms)
    }

    fn raise(&mut self, bit: usize, reach: Reach) {
        self.now_wrong |= 1 << bit;
        let moving = match reach {
            Reach::Nobody => false,
            Reach::Group(g) => self.powered(g),
            Reach::All => (0..self.groups.len()).any(|g| self.powered(g)),
        };
        if moving {
            self.wrong |= 1 << bit;
            self.stop(reach);
        }
    }

    /// Without goals, stay; then let go.
    fn silence(&mut self) {
        let (now, times) = (self.now, self.program.times);
        for g in 0..self.groups.len() {
            let Some(last) = self.groups[g].last else {
                continue;
            };
            match self.groups[g].mode {
                Mode::Active if passed(now, last, times.silence) => {
                    self.groups[g].mode = Mode::Holding;
                    for (joint, servo) in self.joints.iter_mut().zip(&self.program.servos) {
                        if servo.group == g {
                            joint.freeze(now);
                        }
                    }
                }
                Mode::Holding | Mode::Open if passed(now, last, times.silence + times.release) => {
                    self.leave(g, Mode::Off);
                }
                _ => {}
            }
        }
    }

    /// Starts the servos that have a goal, one after the other.
    fn start(&mut self) {
        let now = self.now;
        for k in 0..self.program.servos.len() {
            let servo = self.program.servos[k];
            let group = self.groups[servo.group];
            if self.joints[k].on || self.joints[k].to.is_none() || group.mode != Mode::Active {
                continue;
            }
            let rise = self.rise(servo.group);
            if !passed(now, group.since, rise) || now.wrapping_sub(self.next_start) > u32::MAX / 2 {
                continue;
            }
            if let Wire::Bus { turn, zero, .. } = servo.wire {
                // It holds first where it is, then goes where it is told.
                let Some(angle) = self.felt(k).map(|f| turn * (f.angle - zero)) else {
                    if passed(now, group.since, rise + WAKES as f32) {
                        self.wrong |= ABSENT;
                        self.stop(Reach::Group(servo.group));
                    }
                    continue;
                };
                let joint = &mut self.joints[k];
                let to = joint.to.unwrap_or(0.0);
                joint.from = angle - joint.trim;
                joint.start = now;
                joint.over = joint
                    .over
                    .max((to - joint.from).abs() / servo.fastest * 1000.0);
            } else {
                // A servo on pulses does not say where it is: it goes there at once.
                let joint = &mut self.joints[k];
                (joint.from, joint.over) = (joint.to.unwrap_or(0.0), 0.0);
            }
            self.joints[k].on = true;
            self.next_start = now.wrapping_add(self.program.times.stagger as u32);
        }
    }

    fn felt(&self, k: usize) -> Option<crate::bus::Feeling> {
        let (bus, place) = self.places[k];
        self.masters.get(bus)?.members.get(place)?.feels
    }

    fn put_out(&mut self) {
        let now = self.now;
        self.out.switches = self.switches;
        self.out.fresh = 0;
        for (k, e) in self.program.enables.iter().enumerate() {
            self.out.enables[k] = (0..self.groups.len())
                .any(|g| (e.groups.is_empty() || e.groups.contains(&g)) && self.powered(g));
        }
        for (k, servo) in self.program.servos.iter().enumerate() {
            let joint = &self.joints[k];
            if joint.on && !now.wrapping_add(k as u32).is_multiple_of(LOOKS) {
                continue;
            }
            let angle = joint.on.then(|| joint.at(now) + joint.trim);
            match servo.wire {
                Wire::Pulses {
                    low, high, travel, ..
                } => {
                    let pulse = angle.map(|a| {
                        ((low + high) / 2.0 + a / travel * (high - low))
                            .clamp(low.min(high), high.max(low))
                    });
                    if self.out.pulses[k] != pulse {
                        self.out.pulses[k] = pulse;
                        self.out.fresh |= 1 << k;
                    }
                }
                Wire::Bus { turn, zero, .. } => {
                    let (bus, place) = self.places[k];
                    if let Some(m) = self
                        .masters
                        .get_mut(bus)
                        .and_then(|m| m.members.get_mut(place))
                    {
                        m.goal = angle.map(|a| zero + turn * a);
                    }
                }
            }
        }
        let beat = |on: u32, whole: u32| now % whole < on;
        let active = self.groups.iter().any(|g| g.mode == Mode::Active);
        let holding = self.groups.iter().any(|g| g.mode == Mode::Holding);
        for (k, light) in self.program.lights.iter().enumerate() {
            self.out.lights[k] = match light.says {
                Says::Status if active => true,
                Says::Status if self.linked.is_some_and(|t| !passed(now, t, 1000.0)) => {
                    beat(250, 500)
                }
                Says::Status => beat(100, 1000),
                Says::Alarm if self.wrong != 0 => true,
                Says::Alarm => (self.now_wrong != 0 || holding) && beat(100, 300),
            };
        }
    }

    /// What to say on a bus now, given what was heard on it since the last ms.
    pub fn speak(&mut self, bus: usize, heard: &[u8]) -> &[u8] {
        let powered = self.program.servos.iter().any(|s| {
            matches!(s.wire, Wire::Bus { bus: b, .. } if b == bus)
                && self.powered(s.group)
                && passed(self.now, self.groups[s.group].since, self.rise(s.group))
        });
        if powered {
            self.masters[bus].tick(self.now, heard)
        } else {
            &[]
        }
    }

    // ---- what the board says --------------------------------------------------------------

    /// The next payload to send, when there is room for it.
    pub fn next_payload(&mut self) -> Option<Packet> {
        if let Some(number) = self.hello.take() {
            let mut p = Packet::new(Answer::Hello, number);
            p.byte(PROTOCOL);
            p.bytes(&(self.program.lines().count() as u16).to_le_bytes());
            p.byte(self.wrong_text.map_or(0, |w| w.line.max(1)));
            p.bytes(self.wrong_text.map_or("", |w| w.why).as_bytes());
            return Some(p);
        }
        if let Some((number, code)) = self.done.pop_front() {
            let mut p = Packet::new(Answer::Done, number);
            p.byte(code);
            return Some(p);
        }
        if let Some((number, bus)) = self.raw
            && let Some(answer) = self.masters[bus].answer.take()
        {
            self.raw = None;
            let mut p = Packet::new(Answer::Raw, number);
            p.byte(bus as u8);
            p.bytes(&answer);
            return Some(p);
        }
        if let Some(((number, plug, ended), bytes)) = self.heard.take() {
            let mut p = Packet::new(Answer::Heard, number);
            p.byte(plug);
            p.byte(ended as u8);
            p.bytes(&bytes);
            return Some(p);
        }
        if let Some(k) = self.line {
            if let Some(text) = self.program.lines().nth(k) {
                self.line = Some(k + 1);
                let mut p = Packet::new(Answer::Line, k as u8);
                p.bytes(text.as_bytes());
                return Some(p);
            }
            self.line = None;
        }
        if self.wrong_text.is_none() && passed(self.now, self.reported, self.program.times.report) {
            self.reported = self.now;
            return Some(self.state());
        }
        None
    }

    fn state(&self) -> Packet {
        let mut p = Packet::new(Answer::State, self.number);
        p.bytes(&self.now.to_le_bytes());
        p.bytes(&self.wrong.to_le_bytes());
        p.bytes(&self.now_wrong.to_le_bytes());
        p.bytes(&(self.lost.min(0xFFFF) as u16).to_le_bytes());
        for g in &self.groups {
            p.byte(g.mode as u8);
        }
        for k in 0..self.program.switches.len() {
            p.byte(u8::from(self.switches[k]));
        }
        for k in 0..self.program.inputs.len() {
            p.byte(u8::from(self.said[k]));
        }
        for k in 0..self.program.measures.len() {
            p.bytes(&self.measured[k].to_le_bytes());
        }
        if self.program.imu.is_some() {
            p.byte(u8::from(self.attitude.ready));
            self.attitude.gyro.iter().for_each(|&v| p.scaled(v, 1000.0));
            self.attitude
                .down
                .iter()
                .for_each(|&v| p.scaled(v, 10_000.0));
            self.attitude.accel.iter().for_each(|&v| p.scaled(v, 200.0));
        }
        for (k, servo) in self.program.servos.iter().enumerate() {
            let joint = &self.joints[k];
            p.byte(u8::from(joint.on));
            p.scaled(joint.at(self.now), 100.0);
            if let Wire::Bus { turn, zero, .. } = servo.wire {
                let f = self.felt(k);
                p.byte(u8::from(f.is_some()));
                let f = f.unwrap_or_default();
                p.scaled(turn * (f.angle - zero) - joint.trim, 100.0);
                p.scaled(turn * f.speed, 10.0);
                p.scaled(f.amps, 1000.0);
                p.scaled(f.volts, 1000.0);
                p.byte(f.celsius);
            }
        }
        p
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    const TWO_LEGS: &str = "ptahcad 1 two_legs
times | | 200 1000 50 10
pulses HIP left | HIP:PA2:TIM2_CH3:2 | 500 2500 180 20 -90 90 400
pulses KNEE right | KNEE:PA3:TIM15_CH2:0 | 500 2500 180 20 -45 90 400
measure SUPPLY V | SUPPLY:PA7:ADC1_IN7:0 | 2 0
fault LEFT_FAULT left | LEFT_FAULT:PB6:GPIO:0 | 1 20
guard SUPPLY_WRONG all SUPPLY | | 4.5 5.7 20
enable left | LEFT_ON:PB7:GPIO:0 | 10
enable right | RIGHT_ON:PB8:GPIO:0 | 10
switch LAMP | LAMP:PB9:GPIO:0 | 0
light alarm | ALARM:PA5:GPIO:0
input FOOT | FOOT:PB1:GPIO:0 | 1
guard LEFT_POWER left SUPPLY | | 4.8 9 5 30
i2c QWIIC | SDA:PB11:I2C2_SDA:1 SCL:PB10:I2C2_SCL:1 | 400000
end
";
    const HIP: u8 = 0;
    const KNEE: u8 = 1;

    /// A board, its clock, and what it feels.
    struct Board {
        brain: Brain<'static>,
        now: u32,
        feels: Inputs,
        number: u8,
    }

    impl Board {
        fn new() -> Self {
            let mut brain = Brain::new();
            brain.load(TWO_LEGS);
            assert_eq!(brain.wrong_text, None);
            let mut feels = Inputs::default();
            (feels.levels[0], feels.volts[0]) = (true, 2.5);
            Self {
                brain,
                now: 0,
                feels,
                number: 0,
            }
        }

        fn run(&mut self, ms: u32) -> Outputs {
            for _ in 0..ms {
                self.now += 1;
                self.brain.tick(self.now, &self.feels);
            }
            self.brain.out.clone()
        }

        /// Sends a command, and gives the answer when there is one.
        fn say(&mut self, kind: u8, body: &[u8]) -> Option<u8> {
            self.number += 1;
            let payload = [&[kind, self.number], body].concat();
            self.brain.receive(&payload);
            while let Some(p) = self.brain.next_payload() {
                if p.payload()[..2] == [Answer::Done as u8, self.number] {
                    return Some(p.payload()[2]);
                }
            }
            None
        }

        fn goal(&mut self, servo: u8, degrees: i16) -> Option<u8> {
            let [low, high] = (degrees * 100).to_le_bytes();
            self.say(0x02, &[0, 0, servo, low, high])
        }

        /// Tells it where to go as long as needed, as a computer does.
        fn hold(&mut self, servo: u8, degrees: i16, ms: u32) -> Outputs {
            for _ in 0..ms / 20 {
                assert_eq!(self.goal(servo, degrees), None);
                self.run(20);
            }
            self.brain.out.clone()
        }
    }

    #[test]
    fn a_device_is_spoken_to_then_heard() {
        const TALK: u8 = 0x0A;
        let mut b = Board::new();
        assert_eq!(b.say(TALK, &[0, 0x29, 0, 2, 0x8F]), None); // its answer is the answer
        let number = b.number;
        assert_eq!(
            b.say(TALK, &[0, 0x29, 0, 2]),
            Some(Refusal::Speaking as u8),
            "one at a time"
        );
        let asked = b.brain.to_say().unwrap();
        assert_eq!((asked.number, asked.plug, asked.address), (number, 0, 0x29));
        assert_eq!((&asked.say[..], asked.hear), (&[0x8F][..], 2));
        assert_eq!(b.brain.to_say(), None); // said once
        let heard = Vec::from_slice(&[0xEA, 0xCC]).unwrap();
        b.brain.heard(&asked, Ended::Well, heard);
        let p = b.brain.next_payload().unwrap();
        assert_eq!(p.payload(), [0x86, number, 0, 0, 0xEA, 0xCC]);
        assert_eq!(b.say(TALK, &[0, 0x29, 1, 0, 1]), None); // free again
    }

    #[test]
    fn nothing_is_said_to_a_device_that_cannot_be() {
        let mut b = Board::new();
        let unknown = Some(Refusal::Unknown as u8);
        for (body, refused) in [
            (&[1, 0x29, 0, 1][..], Some(Refusal::Nowhere as u8)),
            (&[0, 0x80, 0, 1], unknown), // a number on eight bits
            (&[0, 0x29, 0, 0], unknown), // nothing to say, nothing to hear
        ] {
            assert_eq!(b.say(0x0A, body), refused, "{body:?}");
        }
        assert_eq!(b.brain.to_say(), None);
    }

    #[test]
    fn a_goal_brings_the_power_then_the_pulse() {
        let mut b = Board::new();
        let out = b.run(100);
        assert_eq!((out.enables[0], out.pulses[0]), (false, None));
        b.goal(HIP, 45);
        let out = b.run(1);
        assert_eq!((out.enables[0], out.enables[1]), (true, false));
        assert_eq!(out.pulses[0], None); // its supply still rises
        assert_eq!(b.run(8).pulses[0], None);
        let fresh: u32 = (0..20).map(|_| b.run(1).fresh).sum();
        assert_eq!((b.brain.out.pulses[0], fresh), (Some(2000.0), 1)); // said once
    }

    #[test]
    fn a_servo_keeps_to_its_limits_and_to_its_speed() {
        let mut b = Board::new();
        assert_eq!(b.hold(KNEE, -80, 60).pulses[1], Some(1000.0)); // -45 at the lowest
        b.goal(KNEE, 90);
        let half = b.run(170).pulses[1].unwrap(); // 135 degrees at 400 degrees a second
        assert!((half - 1750.0).abs() < 25.0, "{half}");
        assert_eq!(b.hold(KNEE, 90, 200).pulses[1], Some(2500.0));
    }

    #[test]
    fn servos_start_one_after_the_other() {
        let mut b = Board::new();
        b.goal(HIP, 0);
        b.goal(KNEE, 0);
        let out = b.run(14);
        assert_eq!((out.pulses[0], out.pulses[1]), (Some(1500.0), None));
        assert_eq!(b.run(50).pulses[1], Some(1500.0));
    }

    #[test]
    fn a_silent_computer_stops_then_frees_the_servos() {
        let mut b = Board::new();
        b.hold(HIP, 0, 100);
        b.goal(HIP, 90);
        let half = b.run(190).pulses[0];
        assert_eq!(b.brain.mode(0), Mode::Active);
        let stays = b.run(30).pulses[0].unwrap();
        assert_eq!(b.brain.mode(0), Mode::Holding);
        assert!((stays - half.unwrap()).abs() < 60.0 && stays < 2450.0);
        assert_eq!(b.run(900).pulses[0], Some(stays));
        let out = b.run(100);
        assert_eq!((out.enables[0], out.pulses[0]), (false, None));
        assert_eq!(b.brain.mode(0), Mode::Off);
    }

    #[test]
    fn a_fault_frees_its_group_until_it_is_cleared() {
        let mut b = Board::new();
        b.hold(HIP, 0, 100);
        b.hold(KNEE, 0, 100);
        b.feels.levels[0] = false;
        assert!(b.run(3).enables[0]); // too short to be one
        let out = b.run(1);
        assert_eq!((out.enables[0], out.pulses[0]), (false, None));
        assert!(out.enables[1] && out.pulses[1].is_some());
        b.feels.levels[0] = true;
        assert!(b.run(10).lights[0]);
        assert_eq!(b.goal(HIP, 0), Some(Refusal::Fault as u8));
        assert_eq!(b.say(0x04, &[]), Some(0));
        assert!(b.hold(HIP, 0, 100).pulses[0].is_some());
    }

    #[test]
    fn a_fault_is_not_read_while_the_power_rises() {
        let mut b = Board::new();
        b.feels.levels[0] = false; // the fuse says so without power
        b.goal(HIP, 0);
        b.run(19);
        assert_eq!(b.brain.mode(0), Mode::Active);
        b.run(4);
        assert_eq!(b.brain.mode(0), Mode::Fault);
    }

    #[test]
    fn a_wrong_supply_stops_everything_or_keeps_it_from_starting() {
        let mut b = Board::new();
        b.hold(HIP, 0, 100);
        b.hold(KNEE, 0, 100);
        b.feels.volts[0] = 3.0; // 6 V
        assert!(b.run(19).enables[0]);
        let out = b.run(3);
        assert_eq!(out.enables[..2], [false, false]);
        b.feels.volts[0] = 2.5;
        assert_eq!(b.say(0x04, &[]), Some(0));

        b.feels.volts[0] = 2.0;
        b.run(30);
        assert_eq!(b.goal(HIP, 0), Some(Refusal::Fault as u8));
        assert_eq!(b.brain.mode(0), Mode::Off); // nothing to clear: it was not running
        b.feels.volts[0] = 2.5;
        b.run(1);
        assert_eq!(b.goal(HIP, 0), None);
    }

    #[test]
    fn a_guard_may_wait_for_the_power_of_its_servos() {
        let mut b = Board::new();
        b.hold(KNEE, 0, 100);
        b.feels.volts[0] = 2.35; // 4.7 V: too low for the left side, once it has its power
        b.run(100);
        assert_eq!(b.goal(HIP, 0), None);
        b.run(34);
        assert_eq!(b.brain.mode(0), Mode::Active);
        b.run(4);
        assert_eq!(
            (b.brain.mode(0), b.brain.mode(1)),
            (Mode::Fault, Mode::Active)
        );
        assert_eq!(b.say(0x04, &[]), Some(0));
        assert_eq!(b.goal(HIP, 0), None); // without power it is no longer looked at
    }

    #[test]
    fn it_reports_what_the_sensors_say() {
        let mut b = Board::new();
        for on in [true, false] {
            b.feels.says[0] = on;
            b.run(10);
            let state = b.brain.next_payload().unwrap();
            assert_eq!(state.payload()[0], Answer::State as u8);
            // After its kind, its number, three words, a half, two groups and a switch.
            assert_eq!(state.payload()[19], u8::from(on));
        }
    }

    #[test]
    fn what_the_chip_cannot_do_is_said_with_its_line() {
        let mut b = Board::new();
        assert!(b.brain.ready());
        b.brain.refuse("KNEE", "the chip has no such pin");
        assert!(!b.brain.ready());
        b.brain.receive(&[0x01, 5]);
        let hello = b.brain.next_payload().unwrap();
        assert_eq!(hello.payload()[5], 4);
        assert_eq!(&hello.payload()[6..], b"the chip has no such pin");
        assert_eq!(b.goal(KNEE, 0), Some(Refusal::Nowhere as u8));
        assert_eq!(b.run(100).pulses[1], None);
    }

    #[test]
    fn trims_move_the_zero_and_are_kept_only_when_nothing_moves() {
        let mut b = Board::new();
        let [low, high] = 900_i16.to_le_bytes();
        assert_eq!(b.say(0x06, &[HIP, low, high, 0]), Some(0));
        assert_eq!(b.hold(HIP, 0, 100).pulses[0], Some(1600.0));
        assert_eq!(b.say(0x06, &[HIP, low, high, 1]), Some(Refusal::Busy as u8));
        b.say(0x03, &[]);
        assert_eq!(b.say(0x06, &[HIP, low, high, 1]), None); // once the memory has it
        assert_eq!(b.brain.wish(), Some(Wish::Keep));
        b.brain.kept(true);
        assert_eq!(b.brain.next_payload().unwrap().payload()[2], 0);
        assert_eq!(b.brain.trims()[0], 9.0);
        assert_eq!(b.say(0x06, &[7, 0, 0, 0]), Some(Refusal::Nowhere as u8));
    }

    #[test]
    fn a_switch_waits_as_long_as_it_is_told() {
        let mut b = Board::new();
        assert!(!b.run(1).switches[0]);
        assert_eq!(b.say(0x08, &[0, 1, 0, 0]), Some(0));
        assert!(b.run(1).switches[0]);
        assert_eq!(b.say(0x08, &[0, 0, 2, 0]), Some(0));
        assert!(b.run(1999).switches[0]);
        assert!(!b.run(2).switches[0]);
        assert_eq!(b.say(0x08, &[9, 0, 0, 0]), Some(Refusal::Nowhere as u8));
    }

    #[test]
    fn a_text_that_means_nothing_moves_nothing_and_says_why() {
        let mut brain = Brain::new();
        brain.load("ptahcad 1 x\npulses HIP left | HIP:PA2 | 1\n");
        brain.receive(&[0x01, 5]);
        let hello = brain.next_payload().unwrap();
        assert_eq!(hello.payload()[..2], [Answer::Hello as u8, 5]);
        assert_eq!(hello.payload()[5], 2); // the line
        brain.receive(&[0x02, 6, 0, 0, 0, 0, 0]);
        let refused = [Answer::Done as u8, 6, Refusal::Nowhere as u8];
        assert_eq!(brain.next_payload().unwrap().payload(), refused);
    }
}
