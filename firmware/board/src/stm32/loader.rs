//! Starting again: in this program, or in the loader of the chip, to receive a new one.

use core::mem::MaybeUninit;

use cortex_m::peripheral::SCB;

use super::load;

/// Kept through a reset: where to start.
#[unsafe(link_section = ".uninit.START")]
static mut START: MaybeUninit<u32> = MaybeUninit::uninit();
const LOADER: u32 = 0x1F0A_DE12;

/// Everything stops; servos have no power until the next goals.
pub fn restart(loader: bool) -> ! {
    // SAFETY: nothing else runs, and nothing else writes there.
    unsafe { (&raw mut START).write_volatile(MaybeUninit::new(if loader { LOADER } else { 0 })) };
    SCB::sys_reset()
}

// Before the program, the memory still holds what the last one left. Any word will do: what a
// cold start leaves there is almost never the right one, and the loader only waits for a
// computer.
core::arch::global_asm!(
    ".globl __pre_init",
    ".thumb_func",
    "__pre_init:",
    "ldr r0, ={start}",
    "ldr r1, [r0]",
    "ldr r2, ={word}",
    "cmp r1, r2",
    "bne 1f",
    "movs r1, #0",
    "str r1, [r0]",
    "bl {load}",
    "1: bx lr",
    start = sym START,
    word = const LOADER,
    load = sym leave,
);

/// Leaves for the loader.
extern "C" fn leave() -> ! {
    // SAFETY: the chip has just started, and nothing runs yet.
    unsafe { load() }
}
