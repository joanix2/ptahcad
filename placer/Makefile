# The placer of the boards (ADR-036): written in Rust, carried by the compiler as WebAssembly.
WASM := wasm32-unknown-unknown
CARRIED := ../compiler/src/ptahcad/pcb/placer.wasm

.PHONY: build check format

build:            ## Build it and hand it to the compiler; to be done after each change here
	cargo build --release --target $(WASM)
	cp target/$(WASM)/release/ptahcad_placer.wasm $(CARRIED)

check:            ## Format, lint and tests
	cargo fmt --check
	cargo clippy --all-targets -- -D warnings
	cargo test --release

format:           ## Apply the format
	cargo fmt
