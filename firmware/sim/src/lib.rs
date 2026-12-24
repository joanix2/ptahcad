//! Chips that only exist in the computer (ADR-035). The program of a board runs on them as it
//! runs on the real ones, byte for byte: what is tested is what is sent.
//!
//! [`cpu`] does the instructions; [`stm32`] and [`rp2040`] are the memory and the peripherals
//! of two chips, [`outside`] what is wired to their pins, [`sensor`] the motion sensor,
//! [`plug`] the devices on two wires, [`usb`] the cable and the computer at its end. None of
//! them takes anything from the program: they only meet it through the addresses that the
//! makers publish. [`bench`] puts a whole board together, and [`trial`] tries all that it must
//! do.

pub mod bench;
pub mod cpu;
pub mod outside;
pub mod plug;
pub mod rp2040;
pub mod sensor;
pub mod stm32;
pub mod trial;
pub mod usb;

use cpu::{Cpu, Memory, Stop};
use outside::Outside;
use usb::Socket;

/// What all the chips have.
pub trait Chip: Memory + Sized {
    /// Cycles of the processor in a second, once the program has started its clock.
    const HZ: u64;
    /// It measures its own supply, so that a supply a little wrong changes nothing.
    const KNOWS_ITS_SUPPLY: bool;
    /// Its USB.
    type Usb: Socket;

    /// A new chip, with this program in its memory and the text of a board.
    fn new(program: &[u8], text: &str) -> Self;
    /// Everything but the memories goes back to its first state; the stack and the first
    /// instruction of the processor.
    fn reset(&mut self) -> Result<(u32, u32), Stop>;
    /// Lets the time that has passed act on the peripherals.
    fn catch_up(&mut self) -> Result<(), Stop>;
    /// What is around it.
    fn outside(&self) -> &Outside;
    /// The same, to change it.
    fn outside_mut(&mut self) -> &mut Outside;
    /// Its USB.
    fn usb(&mut self) -> &mut Self::Usb;
    /// The name of one of its pins.
    fn pin(&self, name: &str) -> Option<&'static str>;
    /// The level that the program puts on a pin; `None` when it does not drive it.
    fn driven(&self, pin: &str) -> Option<bool>;
    /// The program hangs at this address, for ever: a jump to itself takes its place there.
    fn hang(&mut self, at: u32);
    /// The bytes of its memory that nothing ever wrote, between what the program keeps there
    /// and its stack.
    fn untouched(&self) -> usize;
}

/// The whole machine.
pub struct Machine<C: Chip> {
    /// The processor.
    pub cpu: Cpu,
    /// The rest of the chip.
    pub chip: C,
    /// How many times it started again.
    pub starts: u32,
}

impl<C: Chip> Machine<C> {
    /// Switches on a chip with this program and this board.
    pub fn new(program: &[u8], text: &str) -> Result<Self, Stop> {
        let mut out = Self {
            cpu: Cpu::default(),
            chip: C::new(program, text),
            starts: 0,
        };
        out.start()?;
        Ok(out)
    }

    fn start(&mut self) -> Result<(), Stop> {
        self.starts += 1;
        let (stack, entry) = self.chip.reset()?;
        self.cpu.start(stack, entry)
    }

    /// A number of cycles, in µs.
    pub fn at(&self, cycles: u64) -> f64 {
        self.chip.outside().us(cycles)
    }

    /// Since the start, µs.
    pub fn us(&self) -> f64 {
        self.at(self.cpu.cycles)
    }

    /// Lets it run for this long, µs.
    pub fn run(&mut self, us: u32) -> Result<(), Stop> {
        let end = self.cpu.cycles + u64::from(us) * C::HZ / 1_000_000;
        while self.cpu.cycles < end {
            let outside = self.chip.outside_mut();
            outside.now = self.cpu.cycles;
            let next = outside.soonest;
            let step = if self.cpu.cycles >= next {
                self.chip.catch_up()
            } else if self.cpu.asleep {
                self.cpu.asleep = !self.chip.awake();
                if self.cpu.asleep {
                    self.cpu.cycles = next.min(end);
                }
                Ok(())
            } else {
                self.cpu.step(&mut self.chip)
            };
            match step {
                Ok(()) => self.cpu.cycles += std::mem::take(&mut self.chip.outside_mut().waited),
                Err(Stop::Reset) => self.start()?,
                Err(stop) => return Err(stop),
            }
        }
        Ok(())
    }
}
