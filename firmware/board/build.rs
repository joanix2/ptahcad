//! Writes the map of the memory of the chip for the linker and, for an STM32, what the chip
//! has, from the description of the crate `stm32-metapac`: the addresses of its peripherals
//! and how each of them gets its clock.

use std::path::Path;

/// What the linker is told.
#[cfg(feature = "stm32f072")]
fn memory(to: &Path) -> String {
    stm32::memory(to)
}

/// An RP2040 with the 2 MB of a Pico beside it: first what starts this memory, then the
/// program; the two last sectors hold the board and its trims.
#[cfg(feature = "rp2040")]
fn memory(_: &Path) -> String {
    "\
MEMORY {
  BOOT2 : ORIGIN = 0x10000000, LENGTH = 0x100
  FLASH : ORIGIN = 0x10000100, LENGTH = 2048K - 8K - 0x100
  RAM : ORIGIN = 0x20000000, LENGTH = 256K
}
SECTIONS {
  .boot2 ORIGIN(BOOT2) : { KEEP(*(.boot2)); } > BOOT2
} INSERT BEFORE .text;
"
    .into()
}

#[cfg(feature = "stm32f072")]
mod stm32 {
    use std::fmt::Write as _;
    use std::path::Path;

    use stm32_metapac::metadata::{METADATA, MemoryRegionKind, Peripheral};

    /// The peripherals that a board names.
    const NAMED: [&str; 4] = ["timer", "spi", "adc", "gpio"];
    /// The first bytes of the memory, for the program; the rest holds the board (`store.rs`).
    const PROGRAM: u32 = 58 * 1024;

    fn kind(p: &Peripheral) -> &'static str {
        p.registers.as_ref().map_or("", |r| r.kind)
    }

    /// Whether a timer has a brake, which holds its outputs until it is released.
    fn brakes(p: &Peripheral) -> bool {
        let block = p.registers.as_ref().map_or("", |r| r.block);
        block.starts_with("TIM_ADV") || block.ends_with("_CMP")
    }

    pub fn memory(to: &Path) -> String {
        let named = || {
            METADATA
                .peripherals
                .iter()
                .filter(|p| NAMED.contains(&kind(p)))
        };
        let mut out =
            String::from("/// Gives a peripheral its clock.\npub fn feed(name: &str) {\n");
        out += "    match name {\n";
        for p in named() {
            if let Some(enable) = p.rcc.as_ref().and_then(|r| r.enable.as_ref()) {
                let (register, field) =
                    (enable.register.to_lowercase(), enable.field.to_lowercase());
                let name = p.name;
                writeln!(
                    out,
                    "        \"{name}\" => pac::RCC.{register}().modify(|w| w.set_{field}(true)),"
                )
                .unwrap();
            }
        }
        out += "        _ => {}\n    }\n}\n\n/// The address of a peripheral.\n";
        out += "pub fn address(name: &str) -> Option<usize> {\n    Some(match name {\n";
        for p in named() {
            writeln!(out, "        \"{}\" => {:#x},", p.name, p.address).unwrap();
        }
        out += "        _ => return None,\n    })\n}\n\n/// Whether a timer has a brake.\n";
        out += "pub fn brakes(name: &str) -> bool {\n    matches!(name, ";
        let with: Vec<_> = named()
            .filter(|p| brakes(p))
            .map(|p| format!("\"{}\"", p.name))
            .collect();
        writeln!(out, "{})\n}}", with.join(" | ")).unwrap();
        std::fs::write(to.join("peripherals.rs"), out).unwrap();

        let ram = METADATA.memory[0]
            .iter()
            .find(|r| matches!(r.kind, MemoryRegionKind::Ram))
            .expect("a chip has a memory");
        format!(
            "MEMORY {{\n  FLASH : ORIGIN = 0x08000000, LENGTH = {PROGRAM}\n  RAM : ORIGIN = {:#x}, LENGTH = {}\n}}\n",
            ram.address, ram.size
        )
    }
}

fn main() {
    let to = std::env::var("OUT_DIR").unwrap();
    std::fs::write(Path::new(&to).join("memory.x"), memory(Path::new(&to))).unwrap();
    println!("cargo:rustc-link-search={to}");
    println!("cargo:rustc-link-arg-bins=--nmagic");
    println!("cargo:rustc-link-arg-bins=-Tlink.x");
    println!("cargo:rerun-if-changed=build.rs");
}
