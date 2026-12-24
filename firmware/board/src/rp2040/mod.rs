//! An RP2040 with its memory beside it, as on a Raspberry Pi Pico: its clocks, its watchdog,
//! its USB, the memory that stays and the loader of its ROM.

mod chain;
mod clock;
mod converter;
mod flash;
mod i2c;
mod pins;
mod pulses;
mod spi;

use core::cell::Cell;
use core::fmt::Write as _;

use critical_section::Mutex;
use rp2040_hal::clocks::{UsbClock, init_clocks_and_plls};
use rp2040_hal::pac;
use rp2040_hal::watchdog::Watchdog;
use usb_device::bus::UsbBusAllocator;

pub use clock::Clock;
pub use converter::{Channel, Converter};
pub use flash::write;
pub use i2c::I2c;
pub use pins::Io;
pub use pulses::Pulses;
pub use spi::Spi;

/// The first thing that the chip runs: it starts the memory of a Pico, the program follows.
#[used]
#[unsafe(link_section = ".boot2")]
static BOOT2: [u8; 256] = rp2040_boot2::BOOT_LOADER_W25Q080;

/// The crystal, and the clock of the processor.
const CRYSTAL: u32 = 12_000_000;
const HZ: u32 = 125_000_000;
/// The text of the board: the last sector but one of the 2 MB of a Pico.
pub const TEXT: usize = 0x101F_E000;
/// The room that it has.
pub const ROOM: usize = 4096;
/// The trims: the last sector.
pub const TRIMS: usize = 0x101F_F000;
/// Without a word of the program for this long, µs, the chip starts again.
const PATIENCE: u32 = 200_000;

/// The clock of the USB, from the start of the chip to that of its USB.
static USB_CLOCK: Mutex<Cell<Option<UsbClock>>> = Mutex::new(Cell::new(None));

/// The blocks of the chip. One loop uses them, and none of them twice at once.
fn blocks() -> pac::Peripherals {
    // SAFETY: nothing interrupts the program, and the other processor sleeps.
    unsafe { pac::Peripherals::steal() }
}

/// 125 MHz from the crystal, and the blocks that the program may use awake. Nothing
/// interrupts the program: what happens only wakes it up.
pub fn start() {
    cortex_m::interrupt::disable();
    let mut p = blocks();
    let mut dog = Watchdog::new(p.WATCHDOG);
    let Ok(clocks) = init_clocks_and_plls(
        CRYSTAL,
        p.XOSC,
        p.CLOCKS,
        p.PLL_SYS,
        p.PLL_USB,
        &mut p.RESETS,
        &mut dog,
    ) else {
        panic!("settings that the chip accepts")
    };
    critical_section::with(|cs| USB_CLOCK.borrow(cs).set(Some(clocks.usb_clock)));
    p.RESETS.reset().modify(|_, w| {
        w.io_bank0().clear_bit();
        w.pads_bank0().clear_bit();
        w.timer().clear_bit();
        w.pio0().clear_bit();
        w.dma().clear_bit();
        w.pwm().clear_bit();
        w.adc().clear_bit();
        w.spi0().clear_bit();
        w.spi1().clear_bit()
    });
    let wanted = !p.RESETS.reset().read().bits() & 0x01FF_FFFF;
    while !p.RESETS.reset_done().read().bits() & wanted != 0 {}
}

/// What the watchdog starts again: everything but the clocks that it runs on.
fn all_but_the_clocks() {
    // SAFETY: every bit of this register is a block of the chip.
    blocks()
        .PSM
        .wdsel()
        .write(|w| unsafe { w.bits(0x0001_FFFC) });
}

/// Starts the watchdog: 0.2 s without [`alive`], and the chip starts again.
pub fn watch() {
    all_but_the_clocks();
    alive();
    blocks().WATCHDOG.ctrl().write(|w| w.enable().set_bit());
}

/// Leaves this long, µs, before the watchdog bites.
fn patience(us: u32) {
    // SAFETY: a count of 24 bits. It goes down twice in a µs (RP2040-E1).
    blocks()
        .WATCHDOG
        .load()
        .write(|w| unsafe { w.bits(2 * us) });
}

/// All is well.
pub fn alive() {
    patience(PATIENCE);
}

/// Everything stops; servos have no power until the next goals. `loader`: the chip shows
/// itself to the computer as a drive, and takes the program that is copied there.
pub fn restart(loader: bool) -> ! {
    if loader {
        rp2040_hal::rom_data::reset_to_usb_boot(0, 0);
    }
    all_but_the_clocks();
    blocks().WATCHDOG.ctrl().write(|w| w.trigger().set_bit());
    loop {
        cortex_m::asm::nop();
    }
}

/// The number of the memory of this chip: no other has the same.
pub fn number(out: &mut heapless::String<24>) {
    for b in flash::number() {
        let _ = write!(out, "{b:02X}");
    }
}

/// What the crate `usb-device` drives.
pub type Usb = rp2040_hal::usb::UsbBus;

/// Prepares the USB. It works from the cable: when it is there, so is the computer.
pub fn usb() -> UsbBusAllocator<Usb> {
    let clock = critical_section::with(|cs| USB_CLOCK.borrow(cs).take());
    let mut p = blocks();
    UsbBusAllocator::new(Usb::new(
        p.USBCTRL_REGS,
        p.USBCTRL_DPRAM,
        clock.expect("the clocks run"),
        true,
        &mut p.RESETS,
    ))
}
