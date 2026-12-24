//! Devices on two wires (I2C) plugged into the board: a sensor, a screen. The computer says
//! what to tell them and hears what they answer; the board knows none of them.

use heapless::Vec;

/// The most that is said to a device at once, or heard from it.
pub const LONGEST: usize = if cfg!(feature = "small") { 32 } else { 255 };

/// Something to say to a device, then to hear from it.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Exchange {
    /// The number of the command: it comes back with the answer.
    pub number: u8,
    /// The plug, in the order of the program.
    pub plug: usize,
    /// The number of the device.
    pub address: u8,
    /// What to say.
    pub say: Vec<u8, LONGEST>,
    /// Then, how many bytes to hear.
    pub hear: usize,
    /// It is not over: the next one goes on with it, and the device waits.
    pub more: bool,
}

/// How an exchange ended.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
#[repr(u8)]
pub enum Ended {
    /// All was said and heard.
    Well = 0,
    /// Nobody has this number.
    Nobody = 1,
    /// The device did not take all that it was told.
    Refused = 2,
    /// A device, or something else, holds the wires.
    Stuck = 3,
}
