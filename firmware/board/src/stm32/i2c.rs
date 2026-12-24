//! Two wires for devices: this program does not speak on them on an STM32 yet, and says so.

use ptahcad_core::program::Pin;
use ptahcad_core::talk::Ended;

/// The wires of a plug: there are none.
pub enum I2c {}

impl I2c {
    /// Why there is none.
    pub fn new(_: &Pin<'_>, _: &Pin<'_>, _: u32) -> Result<Self, &'static str> {
        Err("this chip does not speak to devices on two wires yet")
    }

    pub fn free(&self) {
        match *self {}
    }

    pub fn idle(&self) -> bool {
        match *self {}
    }

    pub fn call(&self, _: u8) {
        match *self {}
    }

    pub fn say(&self, _: u8, _: bool) -> bool {
        match *self {}
    }

    pub fn ask(&self, _: bool) -> bool {
        match *self {}
    }

    pub fn hear(&self) -> Option<u8> {
        match *self {}
    }

    pub fn said(&self) -> bool {
        match *self {}
    }

    pub fn ended(&self) -> Option<Ended> {
        match *self {}
    }
}
