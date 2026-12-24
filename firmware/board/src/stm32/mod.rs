//! An STM32, here an STM32F072: its clock, its watchdog, its USB, the memory that stays and
//! the loader that ST has put in it.

mod clock;
mod converter;
mod i2c;
mod loader;
mod pins;
mod pulses;
mod spi;

use core::fmt::Write as _;

use stm32_metapac::spi::vals::Br;
use stm32_metapac::{
    self as pac, CRS, FLASH, IWDG, RCC, SYSCFG, UID, crs, flash, iwdg, rcc, syscfg,
};
use stm32_usbd::{MemoryAccess, UsbBus, UsbPeripheral};
use usb_device::bus::UsbBusAllocator;

pub use clock::Clock;
pub use converter::{Channel, Converter};
pub use i2c::I2c;
pub use loader::restart;
pub use pins::Io;
pub use pulses::Pulses;
pub use spi::Spi;

include!(concat!(env!("OUT_DIR"), "/peripherals.rs"));

/// The clock of the processor and of the timers.
const HZ: u32 = 48_000_000;
/// 6 MHz for the motion sensor, which takes 10.
const SPI_SPEED: Br = Br::DIV8;
/// The text of the board, after the program.
pub const TEXT: usize = 0x0800_E800;
/// The room that it has.
pub const ROOM: usize = 4096;
/// The trims: the last page of the 64 KB that every chip has.
pub const TRIMS: usize = 0x0800_F800;
/// The smallest part of the memory that can be erased.
const PAGE: usize = 2048;
/// Where the loader is.
const LOADER: *const u32 = 0x1FFF_C800 as *const u32;

/// 48 MHz without a crystal: the clock corrects itself on the USB of the computer.
pub fn start() {
    FLASH.acr().write(|w| {
        w.set_latency(flash::vals::Latency::WS1);
        w.set_prftbe(true);
    });
    RCC.cr2().modify(|w| w.set_hsi48on(true));
    while !RCC.cr2().read().hsi48rdy() {}
    RCC.cfgr().modify(|w| w.set_sw(rcc::vals::Sw::HSI48));
    while RCC.cfgr().read().sws() != rcc::vals::Sw::HSI48 {}
    RCC.apb1enr().modify(|w| w.set_crsen(true));
    CRS.cfgr()
        .modify(|w| w.set_syncsrc(crs::vals::Syncsrc::USB));
    CRS.cr().modify(|w| {
        w.set_autotrimen(true);
        w.set_cen(true);
    });
}

/// Starts the watchdog: about 0.2 s without [`alive`], and the chip starts again.
pub fn watch() {
    IWDG.kr().write(|w| w.set_key(iwdg::vals::Key::START));
    IWDG.kr().write(|w| w.set_key(iwdg::vals::Key::ENABLE));
    IWDG.pr().write(|w| w.set_pr(iwdg::vals::Pr::DIVIDE_BY32));
    IWDG.rlr().write(|w| w.set_rl(250)); // of about 40 kHz / 32
    alive();
}

/// All is well.
pub fn alive() {
    IWDG.kr().write(|w| w.set_key(iwdg::vals::Key::RESET));
}

/// The number of this chip: no other has the same.
pub fn number(out: &mut heapless::String<24>) {
    for k in 0..3 {
        let _ = write!(out, "{:08X}", UID.uid(k).read());
    }
}

/// The USB of the chip.
pub struct Cable;

// SAFETY: the addresses of the USB of this chip and of its memory.
unsafe impl UsbPeripheral for Cable {
    const REGISTERS: *const () = stm32_metapac::USB.as_ptr().cast_const();
    const DP_PULL_UP_FEATURE: bool = true;
    const EP_MEMORY: *const () = stm32_metapac::USBRAM.as_ptr().cast_const();
    const EP_MEMORY_SIZE: usize = 1024;
    const EP_MEMORY_ACCESS: MemoryAccess = MemoryAccess::Word16x2;

    fn enable() {
        RCC.apb1enr().modify(|w| w.set_usben(true));
    }

    fn startup_delay() {
        cortex_m::asm::delay(HZ / 1_000_000); // 1 µs
    }
}

/// What the crate `usb-device` drives.
pub type Usb = UsbBus<Cable>;

/// Prepares the USB.
pub fn usb() -> UsbBusAllocator<Usb> {
    UsbBus::new(Cable)
}

/// Erases a page of the memory that stays and writes these bytes there; `false` when it did
/// not take. The program waits meanwhile, 40 ms at most.
pub fn write(page: usize, bytes: &[u8]) -> bool {
    let done = || {
        while FLASH.sr().read().bsy() {}
        let sr = FLASH.sr().read();
        FLASH.sr().write_value(sr); // a 1 clears
        sr.eop() && !sr.pgerr() && !sr.wrprt()
    };
    FLASH.keyr().write_value(0x4567_0123);
    FLASH.keyr().write_value(0xCDEF_89AB);
    FLASH.cr().modify(|w| w.set_per(true));
    FLASH.ar().write(|w| w.set_far(page as u32));
    FLASH.cr().modify(|w| w.set_strt(true));
    let mut well = done();
    FLASH.cr().modify(|w| w.set_per(false));
    FLASH.cr().modify(|w| w.set_pg(true));
    for (k, half) in bytes.chunks_exact(2).take(PAGE / 2).enumerate() {
        let half = u16::from_le_bytes([half[0], half[1]]);
        // SAFETY: inside the page, which holds nothing else.
        unsafe { (page as *mut u16).add(k).write_volatile(half) };
        well &= done();
    }
    FLASH.cr().modify(|w| w.set_pg(false));
    FLASH.cr().modify(|w| w.set_lock(true));
    well
}

/// Leaves for the loader of the chip, which waits for a new program on the USB.
///
/// # Safety
/// Only just after a reset, before anything else.
unsafe fn load() -> ! {
    RCC.apb2enr().modify(|w| w.set_syscfgen(true));
    SYSCFG
        .cfgr1()
        .modify(|w| w.set_mem_mode(syscfg::vals::MemMode::SYSTEM_FLASH)); // its interrupts
    // SAFETY: ST keeps a table of vectors there.
    unsafe { cortex_m::asm::bootload(LOADER) }
}
