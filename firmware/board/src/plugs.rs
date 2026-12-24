//! The devices on two wires that are plugged in. What the computer tells them goes out a few
//! bytes at a time, and what they answer comes back. A device may hold the wires for as long
//! as it likes: the loop never waits for it.

use heapless::Vec;
use ptahcad_core::brain::Brain;
use ptahcad_core::program::{PLUGS, Program};
use ptahcad_core::talk::{Ended, Exchange, LONGEST};

use crate::Refused;
use crate::chip::I2c;

/// Without a byte for this long, ms, the wires are taken back.
const PATIENCE: u32 = 200;

/// An exchange at work.
struct Work {
    to: Exchange,
    asked: usize, // the bytes said, then those asked for
    heard: Vec<u8, LONGEST>,
}

impl Work {
    /// Says and asks for what there is room for, takes what has come; whether anything moved.
    fn go_on(&mut self, wires: &I2c) -> bool {
        let before = (self.asked, self.heard.len());
        while let Some(byte) = wires.hear() {
            let _ = self.heard.push(byte);
        }
        let all = self.to.say.len() + self.to.hear;
        while self.asked < all {
            let last = self.asked + 1 == all && !self.to.more;
            let gone = match self.to.say.get(self.asked) {
                Some(&byte) => wires.say(byte, last),
                None => wires.ask(last),
            };
            if !gone {
                break;
            }
            self.asked += 1;
        }
        before != (self.asked, self.heard.len())
    }

    /// Whether all is said and heard, and the device waits for the rest.
    fn paused(&self, wires: &I2c) -> bool {
        let (said, hear) = (self.asked >= self.to.say.len(), self.to.hear);
        let all = if hear == 0 {
            wires.said()
        } else {
            self.heard.len() == hear
        };
        self.to.more && said && all
    }
}

/// The plugs, and what is being said there.
pub struct Plugs {
    wires: Vec<I2c, PLUGS>,
    work: Option<Work>,
    waits: Option<(usize, u8)>, // the device that waits for the rest
    moved: u32,                 // when something last happened, ms
}

impl Plugs {
    /// Prepares the wires.
    pub fn new(program: &Program<'static>) -> Result<Self, Refused> {
        let mut wires = Vec::new();
        for plug in &program.plugs {
            let two = I2c::new(&plug.data, &plug.clock, plug.speed);
            let _ = wires.push(two.map_err(|why| (plug.data.net, why))?);
        }
        Ok(Self {
            wires,
            work: None,
            waits: None,
            moved: 0,
        })
    }

    /// Whether something is being said: the loop does not sleep.
    pub fn busy(&self) -> bool {
        self.work.is_some()
    }

    /// Calls a device, unless it is the one that waits; `false` when the wires are held.
    fn call(&mut self, plug: usize, address: u8) -> bool {
        if self.waits.take_if(|at| *at == (plug, address)).is_some() {
            return true;
        }
        self.leave();
        let wires = &self.wires[plug];
        if !wires.idle() {
            wires.free();
        }
        let free = wires.idle();
        if free {
            wires.call(address);
        }
        free
    }

    /// Tells the device that waits that there is no rest.
    fn leave(&mut self) {
        if let Some((plug, _)) = self.waits.take() {
            self.wires[plug].free();
        }
    }

    /// To be called as often as possible.
    pub fn poll(&mut self, brain: &mut Brain<'_>, now: u32) {
        let late = now.wrapping_sub(self.moved) > PATIENCE;
        let Some(work) = &mut self.work else {
            if let Some(to) = brain.to_say() {
                self.moved = now;
                if self.call(to.plug, to.address) {
                    self.work = Some(Work {
                        to,
                        asked: 0,
                        heard: Vec::new(),
                    });
                } else {
                    brain.heard(&to, Ended::Stuck, Vec::new());
                }
            } else if late {
                self.leave();
            }
            return;
        };
        let wires = &self.wires[work.to.plug];
        let mut ended = wires.ended();
        if work.go_on(wires) {
            self.moved = now;
        } else if ended.is_none() && work.paused(wires) {
            self.waits = Some((work.to.plug, work.to.address));
            ended = Some(Ended::Well);
        } else if ended.is_none() && late {
            ended = Some(Ended::Stuck);
        }
        if ended == Some(Ended::Stuck) {
            wires.free();
        }
        if let Some(ended) = ended
            && let Some(work) = self.work.take()
        {
            brain.heard(&work.to, ended, work.heard);
        }
    }
}
