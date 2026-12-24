//! What stays without power, after the program: the text of the board, that the compiler
//! writes with it, and the trims, that the computer asks to keep.

use core::slice;

use ptahcad_core::frame::crc16;
use ptahcad_core::program::SERVOS;

use crate::chip::{self, ROOM, TEXT, TRIMS};

const BYTES: usize = 4 * SERVOS;

/// The text of the board; empty when there is none.
pub fn text() -> &'static str {
    // SAFETY: memory that only a new program changes.
    let bytes = unsafe { slice::from_raw_parts(TEXT as *const u8, ROOM) };
    let end = bytes.iter().position(|&b| b == 0 || b == 0xFF);
    core::str::from_utf8(&bytes[..end.unwrap_or(ROOM)]).unwrap_or("")
}

/// The trims kept, if there are any: their check comes after them.
pub fn trims() -> Option<[f32; SERVOS]> {
    // SAFETY: memory that only `keep` changes, and nothing runs meanwhile. It changes behind
    // the back of the compiler: each byte is really read.
    let kept = |k: usize| unsafe { (TRIMS as *const u8).add(k).read_volatile() };
    let bytes: [u8; BYTES + 2] = core::array::from_fn(kept);
    let (trims, check) = bytes.split_at(BYTES);
    if crc16(trims).to_le_bytes() != *check {
        return None;
    }
    let mut out = [0.0; SERVOS];
    for (trim, b) in out.iter_mut().zip(trims.chunks_exact(4)) {
        *trim = f32::from_le_bytes([b[0], b[1], b[2], b[3]]);
    }
    Some(out)
}

/// Keeps the trims; `false` when the memory did not take them.
pub fn keep(values: &[f32; SERVOS]) -> bool {
    let mut bytes = [0; BYTES + 2];
    for (b, value) in bytes.chunks_exact_mut(4).zip(values) {
        b.copy_from_slice(&value.to_le_bytes());
    }
    let check = crc16(&bytes[..BYTES]);
    bytes[BYTES..].copy_from_slice(&check.to_le_bytes());
    trims().as_ref() == Some(values)
        || (chip::write(TRIMS, &bytes) && trims().as_ref() == Some(values))
}
