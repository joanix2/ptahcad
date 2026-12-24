//! Writes the sum of the sources in the binary: a test of the compiler reads it back, and says
//! when the binary that it carries was built from other ones.

use std::fs;
use std::path::PathBuf;

/// The sum of Fowler, Noll and Vo, of 64 bits.
fn sum(files: &[PathBuf]) -> u64 {
    let mut sum = 0xcbf2_9ce4_8422_2325_u64;
    for file in files {
        for byte in fs::read(file).unwrap_or_default() {
            sum = (sum ^ u64::from(byte)).wrapping_mul(0x0100_0000_01b3);
        }
    }
    sum
}

fn main() {
    let sources = fs::read_dir("src").expect("the sources");
    let mut files: Vec<PathBuf> = sources.filter_map(|f| Some(f.ok()?.path())).collect();
    files.sort();
    files.extend([".cargo/config.toml", "Cargo.toml", "build.rs"].map(PathBuf::from));
    println!("cargo::rustc-env=SOURCES={}", sum(&files));
    println!("cargo::rerun-if-changed=src");
    for file in &files {
        println!("cargo::rerun-if-changed={}", file.display());
    }
}
