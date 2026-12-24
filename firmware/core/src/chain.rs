//! Servos behind a chain of shift registers (74HC595): three wires for all of them. The whole
//! chain is told again each time that one output changes, by a machine of the chip that goes
//! on by itself once it has its list: what to put out, then how long to leave it there.

use heapless::Vec;

/// How many outputs a chain has at most: they are told in one word.
pub const LONGEST: usize = 32;
/// Room for the changes of a turn: the start, the end of each pulse, and the rest.
pub const CHANGES: usize = LONGEST + 2;

/// What the outputs are, and how long they stay so.
#[derive(Debug, Clone, Copy, Default, PartialEq, Eq)]
pub struct Change {
    /// One bit for each output, from the nearest to the chip.
    pub outputs: u32,
    /// In steps of the machine.
    pub steps: u32,
}

/// The machine that tells a chain.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct Teller {
    /// Its steps in a µs.
    pub per_us: f32,
    /// The steps that it takes to tell the whole chain: no change is shorter.
    pub least: u32,
    /// From one turn to the next, in steps.
    pub turn: u32,
}

impl Teller {
    /// Whether it has the time for these pulses in each turn, all at once.
    pub fn follows(&self, longest: f32, outputs: usize) -> bool {
        let end = (longest * self.per_us) as u32;
        self.least > 0 && end.saturating_add(self.least * (outputs as u32 + 2)) <= self.turn
    }

    /// The changes of a turn, for these pulses in µs: always as many, whatever the pulses, so
    /// that the machine reads lists of the same length. All the pulses start together. Two
    /// ends closer than the machine can tell come at once, or one after the other: a pulse is
    /// wrong by half of `least` at most.
    pub fn changes(&self, pulses: &[Option<f32>]) -> Vec<Change, CHANGES> {
        let mut ends: Vec<(u32, u32), LONGEST> = Vec::new();
        for (place, us) in pulses.iter().enumerate().take(LONGEST) {
            let Some(us) = us else { continue };
            let end = ((us * self.per_us + 0.5) as u32).max(self.least);
            let at = ends.iter().position(|e| e.0 > end).unwrap_or(ends.len());
            let _ = ends.insert(at, (end, 1 << place));
        }
        let mut out: Vec<Change, CHANGES> = Vec::new();
        let mut outputs = ends.iter().fold(0, |all, e| all | e.1);
        let mut say = |outputs, steps| {
            let _ = out.push(Change { outputs, steps });
        };
        let mut since = 0;
        for (end, output) in ends {
            if 2 * (end - since.min(end)) >= self.least {
                let now = end.max(since + self.least);
                say(outputs, now - since);
                since = now;
            }
            outputs &= !output;
        }
        // Nothing is left to change: the rest of the turn, in as many parts as needed.
        let more = pulses.len().min(LONGEST) + 1 - out.len();
        for _ in 0..more {
            let _ = out.push(Change {
                outputs,
                steps: self.least,
            });
            since += self.least;
        }
        let _ = out.push(Change {
            outputs,
            steps: self.turn - since.min(self.turn),
        });
        out
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    /// The machine of an RP2040 that tells 24 outputs every 20 ms.
    const TELLER: Teller = Teller {
        per_us: 15.625,
        least: 55,
        turn: 312_500,
    };

    /// The pulse of each output, in µs, as the list says it.
    fn heard(changes: &[Change], outputs: usize) -> std::vec::Vec<Option<f32>> {
        (0..outputs)
            .map(|k| {
                let on = |c: &&Change| c.outputs >> k & 1 != 0;
                assert!(
                    changes.iter().skip_while(on).all(|c| !on(&c)),
                    "one pulse in a turn"
                );
                let steps: u32 = changes.iter().take_while(on).map(|c| c.steps).sum();
                (steps > 0).then_some(steps as f32 / TELLER.per_us)
            })
            .collect()
    }

    fn check(pulses: &[Option<f32>]) {
        let changes = TELLER.changes(pulses);
        assert_eq!(changes.len(), pulses.len() + 2);
        assert_eq!(changes.iter().map(|c| c.steps).sum::<u32>(), TELLER.turn);
        assert!(changes.iter().all(|c| c.steps >= TELLER.least));
        for (k, (said, asked)) in heard(&changes, pulses.len())
            .into_iter()
            .zip(pulses)
            .enumerate()
        {
            match (said, asked) {
                (None, None) => {}
                (Some(said), Some(asked)) => assert!(
                    (said - asked).abs() <= 1.8,
                    "output {k}: {said} for {asked}"
                ),
                other => panic!("output {k}: {other:?}"),
            }
        }
    }

    #[test]
    fn each_output_has_its_pulse() {
        check(&[None; 24]);
        check(&[Some(1500.0); 24]);
        let mut one = [None; 24];
        one[23] = Some(2500.0);
        check(&one);
        check(&core::array::from_fn::<_, 24, _>(|k| {
            Some(500.0 + 87.0 * k as f32)
        }));
    }

    #[test]
    fn close_ends_are_wrong_by_less_than_two_us() {
        // All the spacings, from none to more than the machine needs between two changes.
        for step in 0..60 {
            let step = step as f32 * 0.1;
            check(&core::array::from_fn::<_, 24, _>(|k| {
                Some(1500.0 + step * k as f32)
            }));
            check(&core::array::from_fn::<_, 24, _>(|k| {
                (k % 3 != 0).then_some(1500.0 - step * (k * 7 % 24) as f32)
            }));
        }
        let mut seed = 1_u32;
        for _ in 0..2000 {
            check(&core::array::from_fn::<_, 24, _>(|_| {
                seed = seed.wrapping_mul(1_664_525).wrapping_add(1_013_904_223);
                Some(1480.0 + (seed >> 16) as f32 / 65536.0 * 40.0)
            }));
        }
    }

    #[test]
    fn it_says_when_it_has_no_time() {
        assert!(TELLER.follows(2500.0, 24));
        let fast = Teller {
            turn: 15_625 * 3,
            ..TELLER
        };
        assert!(fast.follows(2500.0, 24));
        assert!(!fast.follows(2950.0, 24));
    }
}
