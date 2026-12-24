//! Writes the sum of the sources in the binary: a test of the compiler reads it back, and says
//! when the binary that it carries was built from other ones.

use std::fs;
use std::path::{Path, PathBuf};

/// The files under a folder, but for what was built there.
fn files(folder: &Path, out: &mut Vec<PathBuf>) {
    for entry in fs::read_dir(folder).expect("the sources").flatten() {
        let path = entry.path();
        if path.is_dir() {
            files(&path, out);
        } else {
            out.push(path);
        }
    }
}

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
    let mut all = Vec::new();
    for part in ["board", "carried", "core", "sim"] {
        files(&Path::new("..").join(part), &mut all);
        println!("cargo::rerun-if-changed=../{part}");
    }
    all.push("../Cargo.toml".into());
    all.sort();
    println!("cargo::rustc-env=SOURCES={}", sum(&all));
    println!("cargo::rerun-if-changed=../built");
}
