//! What the compiler carries (ADR-035), as one file of WebAssembly: the very bytes that go
//! into each chip, and the simulated chips where they are tried first. It asks for nothing
//! else, on any computer.
//!
//! A text comes in by its place and its length, in the room that [`room`] gives. An answer is
//! its length, on four bytes, then its bytes. [`give_back`] takes back the one and the other.

mod live;

use std::cell::RefCell;
use std::fmt::Write as _;

use live::{Live, Running};
use ptahcad_core::program::Program;
use ptahcad_sim::Chip;
use ptahcad_sim::rp2040::Rp2040;
use ptahcad_sim::stm32::Stm32;
use ptahcad_sim::trial::{self, PARTS, Tried};

/// A chip that this file carries.
struct Carried {
    name: &'static str,
    program: &'static [u8],
    trial: fn(usize, &[u8], &str) -> Vec<Tried>,
    switch_on: fn(&[u8], &'static str) -> Result<Running, String>,
}

impl Carried {
    const fn new<C: Chip + 'static>(name: &'static str, program: &'static [u8]) -> Self {
        Self {
            name,
            program,
            trial: trial::run::<C>,
            switch_on: live::switch_on::<C>,
        }
    }
}

const CHIPS: [Carried; 2] = [
    Carried::new::<Rp2040>("rp2040", include_bytes!("../../built/rp2040.bin")),
    Carried::new::<Stm32>("stm32f072", include_bytes!("../../built/stm32f072.bin")),
];

thread_local! {
    /// The board that runs, when there is one.
    static RUNNING: RefCell<Option<Running>> = const { RefCell::new(None) };
}

/// Room for so many bytes, for the caller to write in.
#[unsafe(no_mangle)]
pub extern "C" fn room(count: usize) -> *mut u8 {
    Box::leak(vec![0; count].into_boxed_slice()).as_mut_ptr()
}

/// Takes back a room, or an answer: `count` is then its length and the four bytes before it.
///
/// # Safety
/// It came from here, is as long as said, and is no longer looked at.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn give_back(at: *mut u8, count: usize) {
    // SAFETY: a boxed slice of this length, as `room` and `answer` make them.
    drop(unsafe { Box::from_raw(std::ptr::slice_from_raw_parts_mut(at, count)) });
}

fn bytes<'a>(at: *const u8, count: usize) -> &'a [u8] {
    // SAFETY: the caller got this room from `room`, for this count, and keeps it.
    unsafe { std::slice::from_raw_parts(at, count) }
}

fn text<'a>(at: *const u8, count: usize) -> &'a str {
    std::str::from_utf8(bytes(at, count)).unwrap_or("")
}

fn answer(bytes: &[u8]) -> *const u8 {
    let count = u32::try_from(bytes.len()).expect("an answer of less than 4 GB");
    let out = [&count.to_le_bytes(), bytes].concat();
    Box::leak(out.into_boxed_slice()).as_ptr()
}

fn chip(name: &str) -> Option<&'static Carried> {
    static ALL: [Carried; 2] = CHIPS;
    ALL.iter().find(|c| c.name == name)
}

/// The program of a chip; nothing for a chip without one.
#[unsafe(no_mangle)]
pub extern "C" fn program(name: *const u8, count: usize) -> *const u8 {
    answer(chip(text(name, count)).map_or(&[], |c| c.program))
}

/// Reads the text of a board: nothing when all of it is understood, else the line, counted
/// from 1, a tab, and why.
#[unsafe(no_mangle)]
pub extern "C" fn read(board: *const u8, count: usize) -> *const u8 {
    let wrong = Program::new().load(text(board, count)).err();
    answer(
        wrong
            .map_or(String::new(), |w| format!("{}\t{}", w.line, w.why))
            .as_bytes(),
    )
}

/// How many parts the trial has; they can run at the same time.
#[unsafe(no_mangle)]
pub extern "C" fn parts() -> usize {
    PARTS
}

/// Runs a part of the trial of a board on a chip: a line for each thing that was tried, with
/// what, on which element, `yes` or `no`, and what was seen, between tabs.
#[unsafe(no_mangle)]
pub extern "C" fn attempt(
    part: usize,
    name: *const u8,
    name_count: usize,
    board: *const u8,
    count: usize,
) -> *const u8 {
    let mut out = String::new();
    if let Some(chip) = chip(text(name, name_count)) {
        for t in (chip.trial)(part, chip.program, text(board, count)) {
            let well = if t.well { "yes" } else { "no" };
            let seen = t.seen.replace(['\t', '\n'], " ");
            let _ = writeln!(out, "{}\t{}\t{well}\t{seen}", t.what, t.on);
        }
    }
    answer(out.as_bytes())
}

/// Switches on a board, and plugs in its cable: nothing when it runs, else why not. The text
/// of the board must stay where it is.
#[unsafe(no_mangle)]
pub extern "C" fn switch_on(
    name: *const u8,
    name_count: usize,
    board: *const u8,
    count: usize,
) -> *const u8 {
    let made = chip(text(name, name_count))
        .ok_or_else(|| "no such chip".into())
        .and_then(|c| (c.switch_on)(c.program, text(board, count)));
    let why = match made {
        Ok(board) => {
            RUNNING.set(Some(board));
            String::new()
        }
        Err(why) => why,
    };
    answer(why.as_bytes())
}

/// Asks something of the board that runs.
fn ask<T>(what: impl FnOnce(&mut (dyn Live + 'static)) -> Result<T, String>) -> Result<T, String> {
    RUNNING.with_borrow_mut(|board| match board {
        Some(board) => what(&mut **board),
        None => Err("no board runs".into()),
    })
}

/// Plugs the cable of the board in again: nothing, or why it does not work.
#[unsafe(no_mangle)]
pub extern "C" fn plug() -> *const u8 {
    answer(ask(Live::plug).err().unwrap_or_default().as_bytes())
}

/// Gives these bytes to the board, runs it for this long, ms, and gives back a 1 and what it
/// said, or a 0 and why the cable is dead ([`Live::exchange`]).
#[unsafe(no_mangle)]
pub extern "C" fn exchange(ms: u32, at: *const u8, count: usize) -> *const u8 {
    let said = ask(|b| b.exchange(ms, bytes(at, count)));
    let (well, said) = said.map_or_else(|why| (0, why.into_bytes()), |said| (1, said));
    answer(&[&[well], &said[..]].concat())
}

/// What the pins of the board do ([`Live::look`]).
#[unsafe(no_mangle)]
pub extern "C" fn look() -> *const u8 {
    answer(ask(|b| Ok(b.look())).unwrap_or_default().as_bytes())
}

/// Changes what comes to a pin ([`Live::touch`]): 1, or 0 when nothing has this name.
#[unsafe(no_mangle)]
pub extern "C" fn touch(name: *const u8, count: usize, value: f32) -> u32 {
    let done = ask(|b| Ok(b.touch(text(name, count), value)));
    u32::from(done.unwrap_or(false))
}

/// Changes what its motion sensor feels ([`Live::feel`]): 1, or 0 when it has none.
#[unsafe(no_mangle)]
pub extern "C" fn feel(tx: f32, ty: f32, tz: f32, ax: f32, ay: f32, az: f32) -> u32 {
    let done = ask(|b| Ok(b.feel([tx, ty, tz], [ax, ay, az])));
    u32::from(done.unwrap_or(false))
}

/// Plugs in a device on two wires ([`Live::attach`]): 1, or 0 when no plug has this name.
#[unsafe(no_mangle)]
pub extern "C" fn attach(
    plug: *const u8,
    plug_count: usize,
    address: u32,
    place: usize,
    holds: *const u8,
    count: usize,
) -> u32 {
    let (plug, holds) = (text(plug, plug_count), bytes(holds, count));
    let done = ask(|b| Ok(b.attach(plug, address as u8, place, holds)));
    u32::from(done.unwrap_or(false))
}

/// What a device was told the last time ([`Live::told`]); nothing when it is not there.
#[unsafe(no_mangle)]
pub extern "C" fn told(plug: *const u8, count: usize, address: u32) -> *const u8 {
    let plug = text(plug, count);
    let told = ask(|b| Ok(b.told(plug, address as u8).unwrap_or_default().to_vec()));
    answer(&told.unwrap_or_default())
}

/// The sum of the sources that this file was built from (`build.rs`).
#[unsafe(no_mangle)]
pub extern "C" fn sources() -> u64 {
    env!("SOURCES").parse().unwrap_or(0)
}
