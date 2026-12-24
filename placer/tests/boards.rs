//! On boards made at random: what the search keeps up to date is what the board is, and what it
//! gives back can be made.

use ptahcad_placer::anneal::anneal;
use ptahcad_placer::place;
use ptahcad_placer::problem::Problem;
use ptahcad_placer::random::Random;

/// Numbers in one list a line of the format.
fn list(out: &mut Vec<f64>, rows: &[Vec<f64>]) {
    out.push(rows.len() as f64);
    out.extend(rows.iter().flatten());
}

/// What to keep between two small parts, and around the chip, which is of another kind.
const GAPS: [[f64; 2]; 2] = [[0.25, 0.9], [0.9, 0.9]];
const CHIP: usize = 2;

fn kind(part: usize) -> u8 {
    u8::from(part == CHIP)
}

/// Fixed, on the back, width, height, its pads.
type Part = (bool, bool, f64, f64, Vec<[f64; 2]>);

/// A board: its parts at `places` (x, y, quarter turns), its choices on the pins of `chosen`.
struct Board {
    parts: Vec<Part>,
    places: Vec<[f64; 3]>,
    nets: Vec<Vec<[usize; 2]>>,
    /// The net, the options as (part, pad, work), the one it has.
    choices: Vec<(usize, Vec<[f64; 3]>, usize)>,
}

impl Board {
    /// Two connectors at the sides, a chip whose pins are free, small parts everywhere.
    fn random(seed: u64) -> Self {
        let mut r = Random::new(seed);
        let row = |n: usize| {
            (0..n)
                .map(|k| [0.0, 2.54 * k as f64 - 8.0])
                .collect::<Vec<_>>()
        };
        let mut parts = vec![
            (true, false, 2.6, 18.0, row(6)),
            (true, true, 2.6, 18.0, row(6)),
            (
                false,
                false,
                6.0,
                8.0,
                (0..12)
                    .map(|k| [((k % 2) as f64 - 0.5) * 5.0, (k / 2) as f64 - 2.5])
                    .collect(),
            ),
        ];
        let mut places = vec![[-18.0, 0.0, 0.0], [18.0, 0.0, 0.0], [0.0, 0.0, 0.0]];
        for _ in 0..14 {
            let (w, h) = (1.0 + 2.0 * r.share(), 0.6 + r.share());
            let pads = vec![[-w / 3.0, 0.0], [w / 3.0, 0.0]];
            parts.push((false, r.share() < 0.3, w, h, pads));
            places.push([
                30.0 * r.share() - 15.0,
                18.0 * r.share() - 9.0,
                r.below(4) as f64,
            ]);
        }
        // Each pin of the connectors goes to one of the chip, through a small part for some.
        let mut nets = Vec::new();
        let mut choices = Vec::new();
        let options: Vec<[f64; 3]> = (0..12)
            .map(|k| [2.0, f64::from(k), if k < 6 { f64::from(k) } else { -1.0 }])
            .collect();
        for k in 0..12 {
            let plug = [k / 6, k % 6];
            if k % 3 == 0 {
                let part = 3 + k / 3;
                nets.push(vec![plug, [part, 0]]);
                nets.push(vec![[part, 1], [2, k]]);
            } else {
                nets.push(vec![[2, k], plug]);
            }
            choices.push((nets.len() - 1, options.clone(), k));
        }
        // And a supply for those that remain.
        nets.push((7..17).map(|i| [i, 0]).collect());
        Self {
            parts,
            places,
            nets,
            choices,
        }
    }

    fn numbers(&self, tries: f64) -> Vec<f64> {
        let mut out = vec![0.25, 40.0, 80.0, 4.0, 3.0, 30.0, 3.0, 6.0, 0.1, 0.05];
        out.extend([
            0.1, 500.0, 0.2, 0.05, 0.15, 0.1, 50.0, 0.4, 0.3, 0.01, tries, 1.0,
        ]);
        list(&mut out, &GAPS.map(|row| [&[2.0][..], &row].concat()));
        list(
            &mut out,
            &[
                vec![-22.0, -12.0],
                vec![22.0, -12.0],
                vec![22.0, 12.0],
                vec![-22.0, 12.0],
            ],
        );
        let through = |i: usize| i < 2;
        let parts: Vec<Vec<f64>> = (0..self.parts.len())
            .map(|i| {
                let ((fixed, back, w, h, pads), [x, y, turns]) = (&self.parts[i], self.places[i]);
                let mut one = vec![
                    f64::from(*fixed),
                    f64::from(*back),
                    f64::from(kind(i)),
                    x,
                    y,
                    turns,
                    *w,
                    *h,
                    0.1,
                    -0.2,
                    0.3,
                ];
                one.push(f64::from(through(i)));
                if through(i) {
                    one.extend([-0.8, -8.8, 0.8, 5.5]);
                }
                let pads: Vec<Vec<f64>> = pads.iter().map(|p| p.to_vec()).collect();
                list(&mut one, &pads);
                one
            })
            .collect();
        list(&mut out, &parts);
        list(
            &mut out,
            &[
                vec![2.0, 0.25, -4.0, 8.0, -2.0, 10.0],
                vec![0.0, 0.0, 5.0, -9.0, 8.0, -6.0],
            ],
        );
        let ends = |net: &[[usize; 2]]| -> Vec<Vec<f64>> {
            net.iter().map(|e| vec![e[0] as f64, e[1] as f64]).collect()
        };
        let nets: Vec<Vec<f64>> = self
            .nets
            .iter()
            .map(|net| {
                let mut one = Vec::new();
                list(&mut one, &ends(net));
                one
            })
            .collect();
        list(&mut out, &nets);
        list(&mut out, &[vec![3.0, 2.0, 5.0, 9.0]]); // one plane
        let mut taken = vec![vec![0.0]; 6];
        for (_, options, k) in &self.choices {
            if options[*k][2] >= 0.0 {
                taken[options[*k][2] as usize][0] += 1.0;
            }
        }
        list(&mut out, &taken);
        let choices: Vec<Vec<f64>> = self
            .choices
            .iter()
            .map(|(net, options, k)| {
                let mut one = vec![*net as f64];
                one.extend(options[*k]);
                list(
                    &mut one,
                    &options.iter().map(|o| o.to_vec()).collect::<Vec<_>>(),
                );
                one
            })
            .collect();
        list(&mut out, &choices);
        list(&mut out, &[]);
        list(
            &mut out,
            &[
                vec![2.0, 3.0, 8.0, 0.0, 4.0],
                vec![2.0, 9.0, 10.0, 1.0, 1e9],
            ],
        );
        let mut way = vec![1.5];
        list(&mut way, &ends(&[[0, 1], [11, 0], [12, 1]]));
        list(&mut out, &[way]);
        out
    }

    /// The board that an answer describes.
    fn moved(&self, answer: &[f64]) -> Self {
        let (places, pins) = answer.split_at(3 * self.parts.len());
        let places: Vec<[f64; 3]> = places.chunks(3).map(|p| [p[0], p[1], p[2]]).collect();
        let (mut nets, mut choices) = (self.nets.clone(), self.choices.clone());
        for ((net, options, k), &pin) in choices.iter_mut().zip(pins) {
            let (old, new) = (options[*k], options[pin as usize]);
            let ends = &mut nets[*net];
            let at = ends
                .iter()
                .position(|e| *e == [old[0] as usize, old[1] as usize]);
            ends[at.expect("the pin it had")] = [new[0] as usize, new[1] as usize];
            *k = pin as usize;
        }
        Self {
            parts: self.parts.clone(),
            places,
            nets,
            choices,
        }
    }
}

#[test]
fn what_is_kept_up_to_date_is_the_board() {
    for seed in 1..=12 {
        let board = Board::random(seed);
        let mut p = Problem::read(&board.numbers(30_000.0));
        anneal(&mut p);
        p.hard = 1.0;
        let kept = p.terms();
        let fresh = Problem::read(&board.moved(&p.write()).numbers(0.0)).terms();
        for (a, b) in kept.iter().zip(&fresh) {
            assert!(
                (a - b).abs() < 1e-6 * b.abs().max(1.0),
                "{seed}: {kept:?} {fresh:?}"
            );
        }
    }
}

#[test]
fn what_comes_back_can_be_made() {
    for seed in 1..=6 {
        let board = Board::random(seed);
        let before = Problem::read(&board.numbers(0.0)).terms();
        let answer = place(&board.numbers(60_000.0));
        let after = board.moved(&answer);
        let mut p = Problem::read(&after.numbers(0.0));
        assert_eq!(after.places[..2], board.places[..2], "the connectors stay");
        assert!(
            (2..board.parts.len()).all(|i| p.legal(i)),
            "{seed}: a part has no place"
        );
        let around = |i: usize| {
            let ([x, y, turns], (_, back, w, h, _)) = (after.places[i], &after.parts[i]);
            let (w, h) = if turns % 2.0 > 0.0 { (h, w) } else { (w, h) };
            (*back, x, y, w / 2.0, h / 2.0)
        };
        let (side, x, y, w, h) = around(CHIP);
        for i in (0..after.parts.len()).filter(|&i| i != CHIP) {
            let (back, a, b, wide, high) = around(i);
            let apart = ((x - a).abs() - w - wide).max((y - b).abs() - h - high);
            assert!(back != side || apart > 0.9 - 1e-6, "{seed}: {i} at {apart}");
        }
        let mut pins: Vec<usize> = after.choices.iter().map(|c| c.2).collect();
        pins.sort_unstable();
        assert_eq!(pins, (0..12).collect::<Vec<_>>(), "each pin serves once");
        let now = p.terms();
        assert!(now[0] < 0.85 * before[0], "{seed}: {before:?} {now:?}");
        assert!(now[1] <= 2.0, "{seed}: {before:?} {now:?}");
        assert_eq!(
            answer,
            place(&board.numbers(60_000.0)),
            "the same numbers, the same board"
        );
    }
}
