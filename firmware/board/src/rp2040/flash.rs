//! The memory beside the chip, which holds the program itself. While it is written, or asked
//! for its number, it cannot be read: what does it runs from the other memory, and calls
//! nothing but the ROM of the chip.

use rp2040_hal::pac::{IO_QSPI, XIP_SSI};
use rp2040_hal::rom_data;

use super::{PATIENCE, patience};

/// The smallest part that can be erased, and the smallest that can be written.
const SECTOR: usize = 4096;
const PAGE: usize = 256;
/// Where the processor sees this memory.
const SEEN: usize = 0x1000_0000;
/// An erasure may last this long, µs (datasheet of the W25Q16JV: 400 ms at worst).
const LONGEST: u32 = 1_000_000;

/// What is asked of the memory.
enum Ask<'a> {
    /// To erase a sector and write a page at its start.
    Write(u32, &'a [u8; PAGE]),
    /// To say its number.
    Number(&'a mut [u8; 8]),
}

/// The functions of the ROM: they are found before, with the program still there.
struct Rom {
    connect: unsafe extern "C" fn(),
    leave: unsafe extern "C" fn(),
    erase: unsafe extern "C" fn(u32, usize, u32, u8),
    program: unsafe extern "C" fn(u32, *const u8, usize),
    flush: unsafe extern "C" fn(),
}

/// Asks. `start` is a copy of the first code of the chip, which makes the memory readable
/// again at its full speed.
///
/// # Safety
/// `start` is that code, and nothing else runs.
#[inline(never)]
#[unsafe(link_section = ".data.flash")]
unsafe fn ask(what: Ask<'_>, rom: &Rom, start: unsafe extern "C" fn()) {
    // SAFETY: what the datasheet asks for, in its order (2.8.3.1.3).
    unsafe {
        (rom.connect)();
        (rom.leave)();
        match what {
            Ask::Write(at, page) => {
                (rom.erase)(at, SECTOR, 1 << 16, 0xD8);
                (rom.program)(at, page.as_ptr(), PAGE);
            }
            Ask::Number(out) => {
                let (ssi, select) = (&*XIP_SSI::ptr(), (*IO_QSPI::ptr()).gpio_qspiss());
                select.gpio_ctrl().modify(|_, w| w.outover().low());
                // The order, four bytes to wait, and the eight of the number.
                let mut k = 0_usize;
                while k < 13 {
                    ssi.dr0().write(|w| w.bits(if k == 0 { 0x4B } else { 0 }));
                    while ssi.sr().read().rfne().bit_is_clear() {}
                    let heard = ssi.dr0().read().bits() as u8;
                    if k >= 5 {
                        out.as_mut_ptr().add(k - 5).write_volatile(heard);
                    }
                    k += 1;
                }
                select.gpio_ctrl().modify(|_, w| w.outover().high());
            }
        }
        (rom.flush)();
        start();
    }
}

fn now(what: Ask<'_>) {
    let rom = Rom {
        connect: rom_data::connect_internal_flash::ptr(),
        leave: rom_data::flash_exit_xip::ptr(),
        erase: rom_data::flash_range_erase::ptr(),
        program: rom_data::flash_range_program::ptr(),
        flush: rom_data::flash_flush_cache::ptr(),
    };
    let mut start = [0_u32; 64];
    for (k, word) in start.iter_mut().enumerate() {
        // SAFETY: the first code of the chip, at the start of its memory.
        *word = unsafe { (SEEN as *const u32).add(k).read_volatile() };
    }
    // SAFETY: that code can be called from anywhere, and comes back. The 1 is for Thumb code.
    unsafe {
        let at = start.as_ptr() as usize | 1;
        ask(
            what,
            &rom,
            core::mem::transmute::<usize, unsafe extern "C" fn()>(at),
        );
    }
}

/// Erases a sector and writes these bytes at its start, fewer than a page.
pub fn write(at: usize, bytes: &[u8]) -> bool {
    let mut page = [0xFF; PAGE];
    let Some(room) = page.get_mut(..bytes.len()) else {
        return false;
    };
    room.copy_from_slice(bytes);
    patience(LONGEST);
    now(Ask::Write((at - SEEN) as u32, &page));
    patience(PATIENCE);
    true
}

/// The number of this memory.
pub fn number() -> [u8; 8] {
    let mut out = [0; 8];
    now(Ask::Number(&mut out));
    out
}
