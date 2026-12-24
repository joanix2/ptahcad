# The program of the boards. `make firmware` writes one file per chip in `built/`, `make
# build` hands them to the compiler with their trial; `make check` tests what the program
# decides, then the program itself on the simulated chip.
RUST = $(shell rustc --print sysroot)/lib
OBJCOPY = LD_LIBRARY_PATH=$(RUST) $(shell rustc --print target-libdir)/../bin/rust-objcopy
CHIPS = stm32f072 rp2040
CHIP = --release --target thumbv6m-none-eabi
WASM = wasm32-unknown-unknown
CARRIED = ../compiler/src/ptahcad/electronics/programs.wasm

.PHONY: check build firmware test lint
.NOTPARALLEL:

check: firmware lint test

build: firmware ## the programs and their trial, for the compiler; to be done after each change here
	cargo build -p ptahcad-carried --profile carried --target $(WASM)
	cp target/$(WASM)/carried/ptahcad_carried.wasm $(CARRIED)

firmware: $(CHIPS:%=built/%.bin) ## the program for each chip

.PHONY: $(CHIPS:%=built/%.bin)
$(CHIPS:%=built/%.bin): built/%.bin:
	mkdir -p built
	cargo build -p ptahcad-board $(CHIP) --features $*
	$(OBJCOPY) -O binary target/thumbv6m-none-eabi/release/ptahcad-board $@

test:
	cargo test -p ptahcad-core
	cargo test -p ptahcad-core --features small
	cargo test --release -p ptahcad-sim

lint:
	cargo fmt --all --check
	cargo clippy -p ptahcad-core -p ptahcad-sim -p ptahcad-carried --all-targets
	for chip in $(CHIPS); do cargo clippy -p ptahcad-board $(CHIP) --features $$chip || exit 1; done
