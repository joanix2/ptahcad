//! The real programs of two boards, on their simulated chips, with a computer at the end of
//! the cable: from the text of the board to the pulses of its servos.

use ptahcad_sim::Chip;
use ptahcad_sim::bench::Bench;
use ptahcad_sim::rp2040::Rp2040;
use ptahcad_sim::stm32::Stm32;
use ptahcad_sim::trial;

/// The program of a chip, as it is built.
fn program(chip: &str) -> Vec<u8> {
    let built = std::env::var("PTAHCAD_BUILT");
    let built = built.unwrap_or(concat!(env!("CARGO_MANIFEST_DIR"), "/../built").into());
    let program = std::fs::read(format!("{built}/{chip}.bin"));
    program.expect("the program is built: `make firmware`")
}

/// Runs a part of the trial; `whats`: what it must not forget to try.
fn part<C: Chip>(k: usize, chip: &str, board: &str, whats: &[&str]) {
    let tried = trial::run::<C>(k, &program(chip), board);
    for t in &tried {
        let mark = if t.well { ' ' } else { '!' };
        println!("{mark} {} {}: {}", t.what, t.on, t.seen);
    }
    assert!(tried.iter().all(|t| t.well));
    for what in whats {
        let done = tried.iter().any(|t| t.what == *what);
        assert!(done, "{what} was not tried");
    }
}

/// A board that does almost nothing: its program looks at the cable at another pace.
const IDLE: &str = "ptahcad 1 idle
pulses HIP all | HIP:PA2:TIM2_CH3:2 | 500 2500 180 20 -90 90 400
end
";

/// Plugs the cable in many times: whatever the program is doing when a packet comes, it
/// answers.
#[test]
fn it_answers_each_time_the_cable_is_plugged_in() {
    fn again_and_again<C: Chip>(chip: &str, board: &str) {
        let mut bench = Bench::<C>::new(&program(chip), board).expect("a board");
        let names = bench.names.clone();
        for k in 0..60 {
            bench.machine.run(k).expect("it runs");
            assert_eq!(bench.plug(), Ok(()), "time {k}");
            assert_eq!(bench.names, names);
        }
    }
    again_and_again::<Stm32>("stm32f072", IDLE);
    again_and_again::<Stm32>("stm32f072", include_str!("stm32_board.txt"));
    again_and_again::<Rp2040>("rp2040", include_str!("demo_board.txt"));
}

macro_rules! board {
    ($name:ident: $chip:ty, $built:literal, $feels:expr, $devices:expr) => {
        mod $name {
            use super::*;

            fn on_it(k: usize, whats: &[&str]) {
                let board = include_str!(concat!(stringify!($name), ".txt"));
                part::<$chip>(k, $built, board, whats);
            }

            #[test]
            fn it_talks_and_feels() {
                let whats = ["name", "text", "quiet", "reports", "memory"];
                on_it(0, &[&whats[..], &$feels].concat());
            }

            #[test]
            fn it_moves_the_servos() {
                let whats = ["power", "one by one", "moves", "nowhere else", "limits"];
                on_it(1, &whats);
            }

            #[test]
            fn it_stops_when_something_is_wrong() {
                on_it(2, &["stops", "starts again"]);
            }

            #[test]
            fn it_starts_again() {
                on_it(3, &["noise", "trims", "loader"]);
            }

            #[test]
            fn it_lets_go_when_nobody_talks() {
                on_it(4, &["stays", "let go"]);
            }

            #[test]
            fn the_watchdog_cuts_the_power() {
                on_it(5, &["hangs"]);
            }

            #[test]
            fn it_speaks_to_devices() {
                on_it(6, &$devices);
            }
        }
    };
}

board!(
    stm32_board: Stm32,
    "stm32f072",
    ["measures", "supply", "feels"],
    []
);
board!(
    demo_board: Rp2040,
    "rp2040",
    ["measures", "hears", "feels"],
    ["speaks", "nobody", "frees"]
);
