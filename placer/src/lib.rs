//! The search for the best placement of a board: where each part goes, how it is turned, and
//! which pin does which work.
//!
//! The compiler writes the problem as numbers ([`problem::Problem::read`]) and reads the
//! places back as numbers ([`problem::Problem::write`]): nothing here knows a chip, a net by
//! its name or a file.

pub mod anneal;
pub mod matching;
pub mod problem;
pub mod random;
pub mod settle;

use problem::Problem;

/// Improves a board: its numbers in, its places out.
pub fn place(numbers: &[f64]) -> Vec<f64> {
    let mut problem = Problem::read(numbers);
    anneal::anneal(&mut problem);
    settle::settle(&mut problem);
    problem.write()
}

/// What a board costs as it is, term by term ([`problem::Problem::terms`]).
pub fn cost(numbers: &[f64]) -> Vec<f64> {
    Problem::read(numbers).terms().to_vec()
}

/// Memory for so many numbers, for the caller to write the problem in.
#[unsafe(no_mangle)]
pub extern "C" fn room(count: usize) -> *mut f64 {
    Box::leak(vec![0.0; count].into_boxed_slice()).as_mut_ptr()
}

/// Runs a job on the numbers at `at`; the answer is its length, then its numbers.
fn answer(at: *const f64, count: usize, job: fn(&[f64]) -> Vec<f64>) -> *const f64 {
    // SAFETY: the caller got this room from `room`, for this count.
    let mut out = job(unsafe { std::slice::from_raw_parts(at, count) });
    out.insert(0, out.len() as f64);
    Box::leak(out.into_boxed_slice()).as_ptr()
}

/// [`place`], for the caller outside.
#[unsafe(no_mangle)]
pub extern "C" fn run_place(at: *const f64, count: usize) -> *const f64 {
    answer(at, count, place)
}

/// [`cost`], for the caller outside.
#[unsafe(no_mangle)]
pub extern "C" fn run_cost(at: *const f64, count: usize) -> *const f64 {
    answer(at, count, cost)
}

/// The sum of the sources that this binary was built from (`build.rs`).
#[unsafe(no_mangle)]
pub extern "C" fn sources() -> u64 {
    env!("SOURCES").parse().unwrap_or(0)
}
