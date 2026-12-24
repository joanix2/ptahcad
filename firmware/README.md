# The program of the boards

One program per kind of chip, the same for every board that carries it. It knows no robot:
the compiler writes next to it a short text that says which pin does what (`program` in a
`board`, `ptahcad firmware`), and the program reads this text when it starts.

```text
ptahcad 1 carte_servos
times | | 200 10000 50 10
pulses LEFT_HIP left | LEFT_HIP:PA2:TIM2_CH3:2 | 500 2500 180 20 -90 90 400
fault FAULT all | FAULT:PB6:GPIO:0 | 1 20
end
```

One line per element: the kind, its words, the nets it uses (net, pin, function, number that
selects this function), then its numbers. `core/src/program.rs` lists the kinds. Servos and
voltages may also be behind something that they share: a chain of shift registers, a switch.

| Chip | Where | Text of the board |
|---|---|---|
| `stm32f072` | soldered on a small board | the last 6 KB of its memory |
| `rp2040` | a Raspberry Pi Pico plugged into the board | the last 8 KB of its 2 MB |

| Crate | What it is | Where it runs |
|---|---|---|
| `core` | what the board decides: goals, faults, silence, trims, balance, frames | anywhere, no hardware |
| `board` | the chip: clocks, pulses, measures, sensor, USB, memory | on the board |
| `sim` | a simulated chip that runs the very bytes of `board`, and the trials | on a computer |
| `carried` | the programs, their trials and a board that runs, in one file of WebAssembly | in the compiler |

## What it does

- Goals (angles) come by USB; each servo keeps to its limits and to its speed.
- The first goal brings the power, then the servos start one after the other.
- A computer that says nothing for 0.2 s: everything stays where it is; 10 s later, the
  servos are free and without power.
- A fault pin, or a voltage out of its limits, cuts the power of the group it concerns. The
  group stays free until the computer says that it has seen it.
- Screens, distance sensors and the like, plugged into two wires (I2C): the computer says what
  to tell them and hears what they answer. The board knows none of them, and a device that
  holds the wires stops nothing else: they are taken back after 0.2 s. On a Pico only, so far.
- If the program itself hangs, a watchdog restarts the chip in 0.2 s; the pins that carry the
  power are low from the first instant.
- A new program or a new text arrives by the same USB cable (`Reboot` to the loader). A Pico
  then shows itself as a drive, where a file is dropped.

## What is said on the cable

The board is a serial port on USB (16C0:27DD, made by "PtahCAD", product: the name of the
board). `ptahcad_board.py`, given with each board, speaks this in Python; `ptahcad virtual`
lends a port with a simulated board at its end. In another language, this is all there is.

A frame is a payload and its CRC-16/CCITT-FALSE (low byte first), in COBS, then a zero. A
payload starts with its kind and a number from 1 to 255 chosen by the computer, which comes
back in the answer. All numbers are little-endian. Angles are `i16`, in hundredths of a
degree. Servos, groups, outputs and plugs are counted from 0, in the order of the text of the
board; a group is counted where it is first named.

| The computer says | Kind | Then | Answer |
|---|---|---|---|
| Who are you | 1 | | 129, then one 130 for each line |
| Go there | 2 | `u16` ms to do it, then `u8` servo, `i16` angle, as often as needed | only when refused |
| Leave every servo free | 3 | | 133 |
| Forget what was wrong | 4 | | 133 |
| Start again | 5 | `u8` 1: in the loader, for a new program | none: the port goes away |
| The zero of a servo | 6 | `u8` servo, `i16` angle added to all of its own, `u8` 1: kept without power | 133 |
| A packet for a servo bus | 7 | `u8` bus, bytes | 132 |
| An output | 8 | `u8` output, `u8` on, `u16` seconds to wait | 133 |
| Power, and the servos free | 9 | `u8` group | 133 |
| Tell a device, then hear it | 10 | `u8` plug, `u8` device (7 bits), `u8` 1: the next one goes on with this one, `u8` bytes to hear, then the bytes to say | 134 |

| The board says | Kind | Then |
|---|---|---|
| Who it is | 129 | `u8` protocol (1), `u16` lines, `u8` wrong line or 0, why in letters |
| A line of its text | 130 | letters |
| Its state, every 10 ms | 131 | see below; its number is that of the last thing heard |
| What the bus answered | 132 | `u8` bus, bytes; none when nothing answered |
| Done, or why not | 133 | `u8`: 0 done, 1 unknown, 2 no such thing, 3 something is or was wrong, 4 not while servos hold, 5 not kept, 6 a device still speaks |
| What the device said | 134 | `u8` plug, `u8`: 0 well, 1 nobody has this number, 2 it did not take all, 3 something holds the wires; then its bytes |

The state: `u32` ms since the start, `u32` what was wrong, `u32` what is wrong, `u16` broken
frames; `u8` for each group (0 off, 1 power with its servos free, 2 active, 3 the computer is
silent, 4 stopped); `u8` for each output, then for each sensor; `f32` for each measure; with a
motion sensor, `u8` ready, then `i16` three times each: turning (rad/s × 1000), where down is
(× 10 000), acceleration (m/s² × 200), forward, left, up; for each servo, `u8` on and `i16`
angle and, on a bus, `u8` heard, `i16` angle, `i16` speed (°/s × 10), `i16` mA, `i16` mV,
`u8` °C. What is wrong is a bit each: the faults in the order of the text, then the guards;
bit 31: a servo of a bus does not answer.

Goals must be said again within the silence of the text (`times`, 200 ms), even the same ones.

One device is spoken to at a time, 255 bytes at most each way. What is longer goes in several
commands, all with a 1 but the last: the device hears a single message, and waits between two
of them. It is let go when the next command does not come within 0.2 s.

## Commands

```bash
make firmware   # built/<chip>.bin
make build      # the same, then what the compiler carries: to be done after each change here
make test       # what it decides, then the real bytes on the simulated chip
make check      # the same, and the lint
```

`sim` follows the reference manual of each chip, not the code of the program: timers,
converter, SPI, USB packets, watchdog, flash, and on the Pico its ROM, its cache, its small
machines and its channels. Around it: the shift registers, the switch of voltages, the
motion sensor and the two wires of the board, with devices that want the times of the I2C
standard. What a real chip would not do stops the trial and says why. A
trial (`sim/src/trial.rs`) takes the text of any board: it looks at the pins only, as an
oscilloscope would, and at what comes out of the USB.

## Adding a chip

A folder of `board/src` for its clocks and pins, one of `sim/src` for its map, and its name in
the `Makefile` and in `carried/src/lib.rs`. `core` and the trials do not change. The compiler
then needs what `pcb/program.ptah` says of a chip: where its memory starts, where the text goes.
