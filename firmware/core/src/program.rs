//! The board, as its text says it. The compiler writes one line per element of the field
//! `program` of the board:
//!
//! ```text
//! ptahcad 1 carte_servos
//! pulses LEFT_HIP left | LEFT_HIP:PA2:TIM2_CH3:1 | 500 2500 180 20 -90 90 400
//! end
//! ```
//!
//! the kind, its words, then the nets it uses (net, pin, function of the pin and the number
//! that selects it), then its numbers. The last line says that nothing is missing. Nothing of
//! a given board is written in this program.

use heapless::Vec;

use crate::chain::LONGEST;

/// The version of this text.
pub const VERSION: &str = "1";
const SMALL: bool = cfg!(feature = "small");
/// How many servos a board can drive, all sorts together.
pub const SERVOS: usize = if SMALL { 16 } else { 32 };
/// How many servo buses.
pub const BUSES: usize = if SMALL { 1 } else { 6 };
/// How many chains of shift registers.
pub const CHAINS: usize = if SMALL { 1 } else { 2 };
/// How many plugs for devices on two wires.
pub const PLUGS: usize = if SMALL { 1 } else { 2 };
/// How many switches that bring several voltages to one pin.
pub const MUXES: usize = if SMALL { 1 } else { 4 };
/// How many groups of servos stop together.
pub const GROUPS: usize = if SMALL { 4 } else { 8 };
/// How many elements of each other kind.
pub const OTHERS: usize = if SMALL { 8 } else { 16 };
/// How many things can be wrong: faults and guards together.
pub const WRONGS: usize = 31;

/// A pin and what it does.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct Pin<'a> {
    /// The net of the board that it drives or reads.
    pub net: &'a str,
    /// Its name on the chip: `PA2`.
    pub pin: &'a str,
    /// What it does there: `TIM2_CH3`, `GPIO`.
    pub function: &'a str,
    /// The number that gives it this function.
    pub select: u8,
}

/// Where something of the board meets the chip.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum At<'a> {
    /// On a pin of the chip.
    Pin(Pin<'a>),
    /// Behind something that it shares with others: a chain of outputs, a switch of inputs.
    Place {
        /// Which one, in the order of the program.
        on: usize,
        /// Its place there, from 0.
        place: u8,
    },
}

/// How a servo is told where to go.
#[derive(Debug, Clone, Copy, PartialEq)]
pub enum Wire<'a> {
    /// By the length of a pulse, sent again and again.
    Pulses {
        /// Where the pulse comes out.
        at: At<'a>,
        /// The pulse at one end of its travel, µs.
        low: f32,
        /// The pulse at the other end.
        high: f32,
        /// The angle between the two, degrees.
        travel: f32,
        /// From one pulse to the next, ms.
        period: f32,
    },
    /// By packets on a bus shared with others; it answers.
    Bus {
        /// The bus, in the order of the program.
        bus: usize,
        /// Its number there.
        id: u8,
        /// 1, or -1 when it turns the other way.
        turn: f32,
        /// What it reads where the joint is at zero, degrees.
        zero: f32,
    },
}

/// A servo and what it may do.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct Servo<'a> {
    /// The joint that it moves.
    pub name: &'a str,
    /// The servos that stop with it.
    pub group: usize,
    /// How it is told.
    pub wire: Wire<'a>,
    /// The lowest angle allowed, degrees.
    pub lowest: f32,
    /// The highest.
    pub highest: f32,
    /// The fastest it is moved, degrees a second.
    pub fastest: f32,
}

/// Outputs made by shift registers one behind the other (74HC595), told by three wires.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct Chain<'a> {
    /// Its name.
    pub name: &'a str,
    /// One output after the other, the farthest first.
    pub data: Pin<'a>,
    /// Takes one more each time it rises.
    pub clock: Pin<'a>,
    /// Shows them all when it rises.
    pub latch: Pin<'a>,
    /// How many there are.
    pub outputs: usize,
}

/// A switch that brings one of several voltages to a pin (74HC4051).
#[derive(Debug, Clone, PartialEq)]
pub struct Mux<'a> {
    /// Its name.
    pub name: &'a str,
    /// The pin where it brings them.
    pub pin: Pin<'a>,
    /// The number of the voltage, the lowest bit first.
    pub select: Vec<Pin<'a>, 4>,
}

/// A half-duplex servo bus.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct Bus<'a> {
    /// Its name.
    pub name: &'a str,
    /// What the board says.
    pub tx: Pin<'a>,
    /// What it hears.
    pub rx: Pin<'a>,
    /// High while it speaks.
    pub de: Pin<'a>,
    /// Bits a second.
    pub baud: u32,
}

/// A plug for devices on two wires (I2C): the computer speaks to them through the board.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct Plug<'a> {
    /// Its name.
    pub name: &'a str,
    /// What is said, by one side then by the other.
    pub data: Pin<'a>,
    /// The clock.
    pub clock: Pin<'a>,
    /// Bits a second.
    pub speed: u32,
}

/// A voltage, and what it stands for.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct Measure<'a> {
    /// What is measured.
    pub name: &'a str,
    /// In this unit.
    pub unit: &'a str,
    /// Where it is read.
    pub at: At<'a>,
    /// Units for a volt on the pin.
    pub scale: f32,
    /// What it reads with nothing on the pin.
    pub offset: f32,
}

/// What a pin reads when nothing is plugged in.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Pull {
    /// Anything.
    None,
    /// High.
    Up,
    /// Low.
    Down,
}

/// A sensor that says yes or no.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct Input<'a> {
    /// What it says.
    pub name: &'a str,
    /// The pin.
    pub pin: Pin<'a>,
    /// What is read without it.
    pub pull: Pull,
}

/// Who stops when something is wrong.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Reach {
    /// Nobody: a light and a word.
    Nobody,
    /// One group.
    Group(usize),
    /// Everybody.
    All,
}

/// A pin that says that something is wrong.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct Fault<'a> {
    /// What is wrong.
    pub name: &'a str,
    /// The pin.
    pub pin: Pin<'a>,
    /// Who stops.
    pub reach: Reach,
    /// Its level when all is well.
    pub well: bool,
    /// Only read once its group is on for this long, ms; negative: always read.
    pub blind: f32,
}

/// A measure that must stay between two values.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct Guard<'a> {
    /// What is wrong when it does not.
    pub name: &'a str,
    /// The measure, in the order of the program.
    pub measure: usize,
    /// Who stops.
    pub reach: Reach,
    /// The lowest allowed.
    pub lowest: f32,
    /// The highest allowed.
    pub highest: f32,
    /// Out of it for this long, ms.
    pub after: f32,
    /// Only watched once its group is on for this long, ms; negative: always.
    pub blind: f32,
}

/// An output that gives their power to groups of servos.
#[derive(Debug, Clone, PartialEq)]
pub struct Enable<'a> {
    /// The pin.
    pub pin: Pin<'a>,
    /// On when one of them is; empty: when any group is.
    pub groups: Vec<usize, GROUPS>,
    /// How long the power takes to come, ms.
    pub rise: f32,
}

/// An output that the computer commands.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct Switch<'a> {
    /// What it feeds.
    pub name: &'a str,
    /// The pin.
    pub pin: Pin<'a>,
    /// Its state at the start.
    pub on: bool,
}

/// What a light says.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Says {
    /// What the board does.
    Status,
    /// What is wrong.
    Alarm,
}

/// A light.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct Light<'a> {
    /// What it says.
    pub says: Says,
    /// The pin.
    pub pin: Pin<'a>,
}

/// A motion sensor of the LSM6DS3 family, on four wires.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct Imu<'a> {
    /// Low while it is spoken to.
    pub select: Pin<'a>,
    /// The clock.
    pub clock: Pin<'a>,
    /// What it says.
    pub out: Pin<'a>,
    /// What it hears.
    pub input: Pin<'a>,
    /// The axes of the robot (forward, left, up), each as a direction of the sensor.
    pub axes: [[f32; 3]; 3],
}

/// What happens when the computer stops talking.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct Times {
    /// Without goals for this long, ms, the servos stay where they are.
    pub silence: f32,
    /// Then for this long, ms, and they are left free.
    pub release: f32,
    /// Between the start of two servos, ms: they do not all pull at once.
    pub stagger: f32,
    /// Between two reports of what is measured, ms.
    pub report: f32,
}

/// The whole board.
#[derive(Debug, Clone)]
pub struct Program<'a> {
    /// The text itself.
    pub text: &'a str,
    /// The name of the board.
    pub name: &'a str,
    /// The names of the groups.
    pub groups: Vec<&'a str, GROUPS>,
    /// The servos, in the order that the computer uses.
    pub servos: Vec<Servo<'a>, SERVOS>,
    /// The chains of outputs.
    pub chains: Vec<Chain<'a>, CHAINS>,
    /// The buses.
    pub buses: Vec<Bus<'a>, BUSES>,
    /// The plugs for devices on two wires.
    pub plugs: Vec<Plug<'a>, PLUGS>,
    /// The switches of voltages.
    pub muxes: Vec<Mux<'a>, MUXES>,
    /// The measures.
    pub measures: Vec<Measure<'a>, OTHERS>,
    /// The sensors that say yes or no.
    pub inputs: Vec<Input<'a>, OTHERS>,
    /// The pins that say that something is wrong.
    pub faults: Vec<Fault<'a>, OTHERS>,
    /// The measures that are watched.
    pub guards: Vec<Guard<'a>, OTHERS>,
    /// The power of the servos.
    pub enables: Vec<Enable<'a>, GROUPS>,
    /// The other outputs.
    pub switches: Vec<Switch<'a>, OTHERS>,
    /// The lights.
    pub lights: Vec<Light<'a>, OTHERS>,
    /// The motion sensor.
    pub imu: Option<Imu<'a>>,
    /// The delays.
    pub times: Times,
}

/// A line that means nothing, counted from 1, and why.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct Wrong {
    /// The line; 0 when the text itself is not one of ours.
    pub line: u8,
    /// Why.
    pub why: &'static str,
}

/// A line cut into its three lists.
struct Line<'a> {
    words: Vec<&'a str, 12>,
    pins: Vec<Pin<'a>, 6>,
    numbers: Vec<f32, 12>,
}

/// A number such as `-12.5`. The one of the standard library takes 15 KB, a quarter of the
/// memory of a small chip; this one may be wrong by its last bit.
fn decimal(text: &str) -> Option<f32> {
    let digits = text.strip_prefix('-');
    let (mut whole, mut ten, mut point) = (0_u32, 1_u32, false);
    let mut any = false;
    for b in digits.unwrap_or(text).bytes() {
        match b {
            b'0'..=b'9' => {
                any = true;
                if point {
                    if whole >= 100_000_000 {
                        continue; // more digits than a number of 32 bits can hold
                    }
                    ten *= 10;
                }
                whole = whole.checked_mul(10)?.checked_add(u32::from(b - b'0'))?;
            }
            b'.' if !point => point = true,
            _ => return None,
        }
    }
    let size = whole as f32 / ten as f32;
    any.then_some(if digits.is_some() { -size } else { size })
}

impl<'a> Line<'a> {
    fn read(text: &'a str) -> Result<Self, &'static str> {
        let mut parts = text.split('|');
        let mut out = Self {
            words: Vec::new(),
            pins: Vec::new(),
            numbers: Vec::new(),
        };
        for word in parts.next().unwrap_or("").split_ascii_whitespace() {
            out.words.push(word).map_err(|_| "too many words")?;
        }
        for pin in parts.next().unwrap_or("").split_ascii_whitespace() {
            let mut fields = pin.split(':');
            let mut field = || fields.next().ok_or("a pin is net:pin:function:number");
            let (net, pin, function, select) = (field()?, field()?, field()?, field()?);
            let select = select
                .parse()
                .map_err(|_| "a pin is net:pin:function:number")?;
            let pin = Pin {
                net,
                pin,
                function,
                select,
            };
            out.pins.push(pin).map_err(|_| "too many pins")?;
        }
        for number in parts.next().unwrap_or("").split_ascii_whitespace() {
            let number = decimal(number).ok_or("not a number")?;
            out.numbers.push(number).map_err(|_| "too many numbers")?;
        }
        Ok(out)
    }

    /// The word, the pin or the number at a place.
    fn word(&self, k: usize) -> Result<&'a str, &'static str> {
        self.words.get(k).copied().ok_or("a word is missing")
    }

    fn pin(&self, k: usize) -> Result<Pin<'a>, &'static str> {
        self.pins.get(k).copied().ok_or("a pin is missing")
    }

    fn number(&self, k: usize) -> Result<f32, &'static str> {
        self.numbers.get(k).copied().ok_or("a number is missing")
    }

    /// Where it is: on its pin, or behind what the word at `name` says, at the place that the
    /// number at `place` says.
    fn at(
        &self,
        name: usize,
        place: usize,
        known: impl Fn(&str) -> Option<usize>,
    ) -> Result<At<'a>, &'static str> {
        let Some(&name) = self.words.get(name) else {
            return Ok(At::Pin(self.pin(0)?));
        };
        Ok(At::Place {
            on: known(name).ok_or("nothing has this name before it")?,
            place: self.number(place)? as u8,
        })
    }

    fn positive(&self, k: usize) -> Result<f32, &'static str> {
        self.number(k)?
            .max(0.0)
            .gt(&0.0)
            .then_some(self.number(k)?)
            .ok_or("a number must be above zero")
    }
}

const FULL: &str = "too many of them for this program";

impl Default for Program<'_> {
    fn default() -> Self {
        Self::new()
    }
}

impl<'a> Program<'a> {
    /// A board with nothing.
    pub const fn new() -> Self {
        Self {
            text: "",
            name: "board",
            groups: Vec::new(),
            servos: Vec::new(),
            chains: Vec::new(),
            buses: Vec::new(),
            plugs: Vec::new(),
            muxes: Vec::new(),
            measures: Vec::new(),
            inputs: Vec::new(),
            faults: Vec::new(),
            guards: Vec::new(),
            enables: Vec::new(),
            switches: Vec::new(),
            lights: Vec::new(),
            imu: None,
            times: Times {
                silence: 200.0,
                release: 10_000.0,
                stagger: 50.0,
                report: 10.0,
            },
        }
    }

    fn read(&mut self, text: &'a str) -> Result<(), Wrong> {
        self.text = text;
        let mut lines = text.lines();
        let mut head = lines.next().unwrap_or("").split_ascii_whitespace();
        if head.next() != Some("ptahcad") {
            return Err(Wrong {
                line: 0,
                why: "no board is written in the memory",
            });
        }
        if head.next() != Some(VERSION) {
            return Err(Wrong {
                line: 1,
                why: "the board was written for another program",
            });
        }
        self.name = head.next().unwrap_or("board");
        let mut line = 1_u8;
        for text in lines {
            line = line.saturating_add(1);
            if text.trim_ascii() == "end" {
                return Ok(());
            }
            let read = Line::read(text).and_then(|l| self.take(&l));
            read.map_err(|why| Wrong { line, why })?;
        }
        let why = "the text stops before its end";
        Err(Wrong { line, why })
    }

    /// Forgets everything but the text.
    pub(crate) fn clear(&mut self) {
        self.groups.clear();
        self.servos.clear();
        self.chains.clear();
        self.buses.clear();
        self.plugs.clear();
        self.muxes.clear();
        self.measures.clear();
        self.inputs.clear();
        self.faults.clear();
        self.guards.clear();
        self.enables.clear();
        self.switches.clear();
        self.lights.clear();
        self.imu = None;
    }

    /// Reads the text of a board, in place: a small chip has no room for a second one.
    /// Nothing of it is kept when a line means nothing.
    pub fn load(&mut self, text: &'a str) -> Result<(), Wrong> {
        self.clear();
        self.read(text).inspect_err(|_| self.clear())
    }

    /// The lines of the text.
    pub fn lines(&self) -> impl Iterator<Item = &'a str> {
        self.text.lines()
    }

    fn group(&mut self, name: &'a str) -> Result<usize, &'static str> {
        if let Some(k) = self.groups.iter().position(|g| *g == name) {
            return Ok(k);
        }
        self.groups.push(name).map_err(|_| FULL)?;
        Ok(self.groups.len() - 1)
    }

    fn reach(&mut self, name: &'a str) -> Result<Reach, &'static str> {
        Ok(match name {
            "nobody" => Reach::Nobody,
            "all" => Reach::All,
            _ => Reach::Group(self.group(name)?),
        })
    }

    /// Whether one more thing can be wrong.
    fn can_be_wrong(&self) -> Result<(), &'static str> {
        let known = self.faults.len() + self.guards.len();
        (known < WRONGS).then_some(()).ok_or(FULL)
    }

    fn take(&mut self, l: &Line<'a>) -> Result<(), &'static str> {
        let Some(&kind) = l.words.first() else {
            return Ok(());
        };
        match kind {
            "chain" => {
                let outputs = l.positive(0)? as usize;
                if outputs > LONGEST {
                    return Err("a chain has 32 outputs at most");
                }
                let chain = Chain {
                    name: l.word(1)?,
                    data: l.pin(0)?,
                    clock: l.pin(1)?,
                    latch: l.pin(2)?,
                    outputs,
                };
                self.chains.push(chain).map_err(|_| FULL)
            }
            "pulses" => {
                let (chains, period) = (&self.chains, l.positive(3)?);
                let known = |name: &str| chains.iter().position(|c| c.name == name);
                let at = l.at(3, 7, known)?;
                if let At::Place { on, place } = at {
                    if usize::from(place) >= chains[on].outputs {
                        return Err("the chain has no such output");
                    }
                    let same = |s: &Servo<'_>| match s.wire {
                        Wire::Pulses {
                            at:
                                At::Place {
                                    on: other,
                                    place: p,
                                },
                            period: every,
                            ..
                        } if other == on => p != place && every == period,
                        _ => true,
                    };
                    if !self.servos.iter().all(same) {
                        return Err("one servo for each output of a chain, all as often");
                    }
                }
                let wire = Wire::Pulses {
                    at,
                    low: l.positive(0)?,
                    high: l.positive(1)?,
                    travel: l.positive(2)?,
                    period,
                };
                self.servo(l, wire, 4)
            }
            "servo" => {
                let bus = l.word(3)?;
                let bus = self
                    .buses
                    .iter()
                    .position(|b| b.name == bus)
                    .ok_or("no such bus before it")?;
                let turn = if l.number(1)? < 0.0 { -1.0 } else { 1.0 };
                let wire = Wire::Bus {
                    bus,
                    id: l.number(0)? as u8,
                    turn,
                    zero: l.number(2)?,
                };
                self.servo(l, wire, 3)
            }
            "bus" => {
                let bus = Bus {
                    name: l.word(1)?,
                    tx: l.pin(0)?,
                    rx: l.pin(1)?,
                    de: l.pin(2)?,
                    baud: l.positive(0)? as u32,
                };
                self.buses.push(bus).map_err(|_| FULL)
            }
            "i2c" => {
                let plug = Plug {
                    name: l.word(1)?,
                    data: l.pin(0)?,
                    clock: l.pin(1)?,
                    speed: l.positive(0)? as u32,
                };
                self.plugs.push(plug).map_err(|_| FULL)
            }
            "mux" => {
                let mux = Mux {
                    name: l.word(1)?,
                    pin: l.pin(0)?,
                    select: l.pins.iter().skip(1).copied().collect(),
                };
                self.muxes.push(mux).map_err(|_| FULL)
            }
            "measure" => {
                let known = |name: &str| self.muxes.iter().position(|m| m.name == name);
                let at = l.at(3, 2, known)?;
                if let At::Place { on, place } = at
                    && u32::from(place) >> self.muxes[on].select.len() != 0
                {
                    return Err("the switch has no such place");
                }
                let measure = Measure {
                    name: l.word(1)?,
                    unit: l.word(2)?,
                    at,
                    scale: l.number(0)?,
                    offset: l.number(1)?,
                };
                self.measures.push(measure).map_err(|_| FULL)
            }
            "input" => {
                let pull = l.number(0)?;
                let input = Input {
                    name: l.word(1)?,
                    pin: l.pin(0)?,
                    pull: if pull > 0.0 {
                        Pull::Up
                    } else if pull < 0.0 {
                        Pull::Down
                    } else {
                        Pull::None
                    },
                };
                self.inputs.push(input).map_err(|_| FULL)
            }
            "fault" => {
                let fault = Fault {
                    name: l.word(1)?,
                    pin: l.pin(0)?,
                    reach: self.reach(l.word(2)?)?,
                    well: l.number(0)? > 0.5,
                    blind: l.number(1)?,
                };
                self.can_be_wrong()?;
                self.faults.push(fault).map_err(|_| FULL)
            }
            "guard" => {
                let name = l.word(3)?;
                let measure = self.measures.iter().position(|m| m.name == name);
                let guard = Guard {
                    name: l.word(1)?,
                    measure: measure.ok_or("no such measure before it")?,
                    reach: self.reach(l.word(2)?)?,
                    lowest: l.number(0)?,
                    highest: l.number(1)?,
                    after: l.number(2)?,
                    blind: l.numbers.get(3).copied().unwrap_or(-1.0),
                };
                self.can_be_wrong()?;
                self.guards.push(guard).map_err(|_| FULL)
            }
            "enable" => {
                let mut groups = Vec::new();
                for &name in l.words.iter().skip(1) {
                    groups.push(self.group(name)?).map_err(|_| FULL)?;
                }
                let enable = Enable {
                    pin: l.pin(0)?,
                    groups,
                    rise: l.number(0)?,
                };
                self.enables.push(enable).map_err(|_| FULL)
            }
            "switch" => {
                let switch = Switch {
                    name: l.word(1)?,
                    pin: l.pin(0)?,
                    on: l.number(0)? > 0.5,
                };
                self.switches.push(switch).map_err(|_| FULL)
            }
            "light" => {
                let says = match l.word(1)? {
                    "status" => Says::Status,
                    "alarm" => Says::Alarm,
                    _ => return Err("a light says status or alarm"),
                };
                self.lights
                    .push(Light {
                        says,
                        pin: l.pin(0)?,
                    })
                    .map_err(|_| FULL)
            }
            "imu" => {
                let mut axes = [[0.0; 3]; 3];
                for k in 0..9 {
                    axes[k / 3][k % 3] = l.number(k)?;
                }
                let (select, clock, out, input) = (l.pin(0)?, l.pin(1)?, l.pin(2)?, l.pin(3)?);
                self.imu = Some(Imu {
                    select,
                    clock,
                    out,
                    input,
                    axes,
                });
                Ok(())
            }
            "times" => {
                self.times = Times {
                    silence: l.positive(0)?,
                    release: l.number(1)?.max(0.0),
                    stagger: l.number(2)?.max(0.0),
                    report: l.positive(3)?,
                };
                Ok(())
            }
            _ => Err("this program does not know this kind"),
        }
    }

    fn servo(&mut self, l: &Line<'a>, wire: Wire<'a>, k: usize) -> Result<(), &'static str> {
        let group = self.group(l.word(2)?)?;
        let (lowest, highest) = (l.number(k)?, l.number(k + 1)?);
        if lowest >= highest {
            return Err("the lowest angle must be under the highest");
        }
        let servo = Servo {
            name: l.word(1)?,
            group,
            wire,
            lowest,
            highest,
            fastest: l.positive(k + 2)?,
        };
        self.servos.push(servo).map_err(|_| FULL)
    }
}

#[cfg(test)]
pub(crate) mod tests {
    use super::*;

    /// Two servos on pulses, a bus with two others, and all that a board can have.
    pub(crate) const BOARD: &str = "\
ptahcad 1 demo
times | | 200 1000 50 10
pulses HIP left | HIP:PA2:TIM2_CH3:1 | 500 2500 180 20 -90 90 400
pulses NECK right | NECK:PA15:TIM8_CH1:2 | 1000 2000 90 20 -30 45 300
bus LEGS | LEGS_TX:PA9:USART1_TX:7 LEGS_RX:PA10:USART1_RX:7 LEGS_DE:PA12:USART1_DE:7 | 1000000
servo KNEE legs LEGS | | 3 -1 5 0 120 200
servo ANKLE legs LEGS | | 4 1 0 -45 45 200
measure LEFT_AMPS A | LEFT_AMPS:PA0:ADC1_IN1:0 | 2 0
measure BATTERY V | BATTERY:PA1:ADC1_IN2:0 | 5 0
fault LEFT_SHORT left | LEFT_FAULT:PF1:GPIO:0 | 1 20
fault STOP all | STOP:PB3:GPIO:0 | 1 20
guard BATTERY_LOW nobody BATTERY | | 6.6 99 100
guard BATTERY_EMPTY all BATTERY | | 6 99 100
enable left right | SERVOS_ON:PB7:GPIO:0 | 10
enable legs | LEGS_ON:PB6:GPIO:0 | 10
switch COMPUTER | COMPUTER_ON:PB5:GPIO:0 | 1
light status | STATUS:PA3:GPIO:0
light alarm | ALARM:PA7:GPIO:0
imu | CS:PB12:GPIO:0 CLK:PB13:SPI2_SCK:5 OUT:PB14:SPI2_MISO:5 IN:PB15:SPI2_MOSI:5 | 1 0 0 0 1 0 0 0 1
end
";

    /// What another chip does with fewer pins: servos behind a chain, voltages behind a switch.
    pub(crate) const SHARED: &str = "\
ptahcad 1 shared
chain OUT | DATA:GP9:PIO0:6 CLOCK:GP21:PIO0:6 LATCH:GP10:PIO0:6 | 24
pulses HIP left OUT | | 500 2500 180 20 -90 90 400 19
pulses KNEE left OUT | | 500 2500 180 20 -90 90 400 0
mux LEVELS | LEVEL:GP27:ADC_IN1:0 A:GP8:GPIO:0 B:GP7:GPIO:0 C:GP6:GPIO:0
measure AMPS A | AMPS:GP28:ADC_IN2:0 | 10 0
measure LEFT V LEVELS | | 2 0 3
input FOOT | SENSOR_1:GP11:GPIO:0 | 1
input HAND | SENSOR_2:GP13:GPIO:0 | -1
guard LEFT_LOW left LEFT | | 4 6 20 50
enable left | ON:GP20:GPIO:0 | 10
end
";

    #[test]
    fn a_whole_board_is_read() {
        let mut p = Program::new();
        p.load(BOARD).unwrap();
        assert_eq!(p.name, "demo");
        assert_eq!(p.groups, ["left", "right", "legs"]);
        assert_eq!(p.servos.len(), 4);
        assert_eq!(p.servos[1].group, 1);
        assert_eq!(p.servos[1].fastest, 300.0);
        assert_eq!(
            p.servos[2].wire,
            Wire::Bus {
                bus: 0,
                id: 3,
                turn: -1.0,
                zero: 5.0
            }
        );
        assert_eq!(p.buses[0].de.pin, "PA12");
        assert_eq!(p.guards[0].measure, 1);
        assert_eq!(p.guards[0].reach, Reach::Nobody);
        assert_eq!(p.faults[1].reach, Reach::All);
        assert_eq!(p.enables[0].groups, [0, 1]);
        assert_eq!(p.lights[1].says, Says::Alarm);
        assert_eq!(p.imu.unwrap().clock.function, "SPI2_SCK");
        assert_eq!(p.times.release, 1000.0);
        assert_eq!(p.guards[0].blind, -1.0);
        assert_eq!(p.lines().count(), 20);
    }

    #[test]
    fn servos_and_voltages_share_pins() {
        let mut p = Program::new();
        p.load(SHARED).unwrap();
        let place = |on, place| At::Place { on, place };
        assert_eq!((p.chains[0].outputs, p.chains[0].latch.pin), (24, "GP10"));
        assert!(matches!(p.servos[0].wire, Wire::Pulses { at, .. } if at == place(0, 19)));
        assert_eq!(p.muxes[0].select.len(), 3);
        assert!(matches!(p.measures[0].at, At::Pin(pin) if pin.pin == "GP28"));
        assert_eq!(p.measures[1].at, place(0, 3));
        assert_eq!((p.inputs[0].pull, p.inputs[1].pull), (Pull::Up, Pull::Down));
        assert_eq!(p.guards[0].blind, 50.0);
        for (from, to, why) in [
            ("400 19", "400 24", "the chain has no such output"),
            (
                "400 19",
                "400 0",
                "one servo for each output of a chain, all as often",
            ),
            (
                "180 20 -90 90 400 19",
                "180 10 -90 90 400 19",
                "one servo for each output of a chain, all as often",
            ),
            ("| 24", "| 33", "a chain has 32 outputs at most"),
            ("left OUT", "left IN", "nothing has this name before it"),
            ("2 0 3", "2 0 8", "the switch has no such place"),
            ("2 0 3", "2 0", "a number is missing"),
            ("\nend", "", "the text stops before its end"),
        ] {
            let text = SHARED.replacen(from, to, 1);
            assert_eq!(Program::new().load(&text).unwrap_err().why, why, "{text}");
        }
    }

    #[test]
    fn what_is_wrong_has_a_line_and_a_reason() {
        for (text, line, why) in [
            ("\u{ff}\u{ff}", 0, "no board is written in the memory"),
            (
                "ptahcad 9 x",
                1,
                "the board was written for another program",
            ),
            (
                "ptahcad 1 x\n\nfly HIGH",
                3,
                "this program does not know this kind",
            ),
            (
                "ptahcad 1 x\nlight party | A:PA1:GPIO:0",
                2,
                "a light says status or alarm",
            ),
            (
                "ptahcad 1 x\nlight status | A:PA1",
                2,
                "a pin is net:pin:function:number",
            ),
            ("ptahcad 1 x\nlight status", 2, "a pin is missing"),
            (
                "ptahcad 1 x\nservo KNEE legs LEGS | | 3 1 0 0 9 9",
                2,
                "no such bus before it",
            ),
            (
                "ptahcad 1 x\nguard LOW all V | | 1 2 3",
                2,
                "no such measure before it",
            ),
            (
                "ptahcad 1 x\nmeasure V V | A:PA1:ADC1_IN2:0 | 1 nan",
                2,
                "not a number",
            ),
            (
                "ptahcad 1 x\npulses A g | A:PA1:TIM2_CH2:1 | 500 2500 180 20 9 9 400",
                2,
                "the lowest angle must be under the highest",
            ),
            (
                "ptahcad 1 x\npulses A g | A:PA1:TIM2_CH2:1 | 0 2500 180 20 0 9 400",
                2,
                "a number must be above zero",
            ),
        ] {
            assert_eq!(
                Program::new().load(text).err(),
                Some(Wrong { line, why }),
                "{text}"
            );
        }
    }

    #[test]
    fn numbers_are_read_as_the_standard_library_does() {
        for k in -40_000..40_000 {
            let text = std::format!("{}", k as f32 / 97.0);
            let (ours, theirs) = (decimal(&text).unwrap(), text.parse::<f32>().unwrap());
            assert!(
                (ours - theirs).abs() <= theirs.abs() * 2.0 * f32::EPSILON,
                "{text}"
            );
        }
        for (text, value) in [
            ("0", 0.0),
            ("-0.5", -0.5),
            ("1000000", 1e6),
            ("3.", 3.0),
            (".25", 0.25),
        ] {
            assert_eq!(decimal(text), Some(value), "{text}");
        }
        for text in [
            "",
            "-",
            ".",
            "nan",
            "inf",
            "1e3",
            "1.2.3",
            "--1",
            "99999999999",
        ] {
            assert_eq!(decimal(text), None, "{text}");
        }
    }

    #[test]
    fn more_than_it_can_hold_is_refused() {
        let mut text = std::string::String::from("ptahcad 1 x\n");
        for k in 0..=OTHERS {
            text.push_str(&std::format!("switch S{k} | S:PA1:GPIO:0 | 0\n"));
        }
        text.push_str("end\n");
        assert_eq!(
            Program::new().load(&text).err(),
            Some(Wrong {
                line: OTHERS as u8 + 2,
                why: FULL
            })
        );
    }
}
