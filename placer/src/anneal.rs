//! Simulated annealing: small changes, kept when they help, and sometimes when they do not,
//! less and less as the board cools.
//!
//! Three kinds of changes: parts move, two nets exchange their pins, all the free pins are
//! given again at once. Near the end the parts settle: they stay on the grid, and what still
//! overlaps costs more and more until nothing does.

use crate::matching::matched;
use crate::problem::{Holder, Pin, Point, Problem};
use crate::random::Random;

/// The last part of the tries, when the parts settle.
const SETTLING: f64 = 0.2;
/// How many times more an overlap, or a part outside, costs when they start to settle, and at
/// the very end.
const HARDER: (f64, f64) = (10.0, 1000.0);
/// How many times colder the end is than the moment they start to settle.
const COLDER: f64 = 10.0;
/// Small moves between two times that their reach is set again.
const WINDOW: u32 = 500;
/// The share of small moves worth keeping: fewer, and they go less far (Lam and Delosme).
const KEPT: f64 = 0.44;
/// The length of a connection to a pin that cannot do the work, mm.
const IMPOSSIBLE: f64 = 1e6;
/// How wide a group that moves together is, over the size of the board.
const GROUP: f64 = 0.15;

/// Where a part would go.
type Change = (usize, Point, usize);

/// The state of the search, with what it writes in again and again.
struct Search {
    random: Random,
    movable: Vec<usize>,
    temperature: f64,
    reach: f64,
    settling: bool,
    changes: Vec<Change>,
    moved: Vec<usize>,
    nets: Vec<usize>,
    before: Vec<Change>,
}

/// Improves the board in place.
pub fn anneal(p: &mut Problem) {
    let rules = p.rules;
    let movable: Vec<usize> = (0..p.parts.len()).filter(|&i| !p.parts[i].fixed).collect();
    let free = p.choices.iter().any(|c| !c.pins.is_empty());
    if movable.is_empty() && !free {
        return;
    }
    let span = (p.extent[2] - p.extent[0]).max(p.extent[3] - p.extent[1]);
    let (farthest, nearest) = (
        span * (rules.far_moves + rules.near_moves),
        2.0 * rules.grid,
    );
    let mut s = Search {
        random: Random::new(rules.seed as u64),
        movable,
        temperature: rules.hot,
        reach: farthest,
        settling: false,
        changes: Vec::new(),
        moved: Vec::new(),
        nets: Vec::new(),
        before: Vec::new(),
    };
    let (tries, matches) = (rules.tries as u64, (rules.matches as u64).max(1));
    let (mut small, mut kept) = (0, 0);
    for step in 0..tries {
        let progress = step as f64 / tries as f64;
        let way = progress / (1.0 - SETTLING);
        if way < 1.0 {
            s.temperature = rules.hot.powf(1.0 - way) * rules.cold.powf(way);
            p.hard = 1.0 + (HARDER.0 - 1.0) * way;
        } else {
            if !s.settling {
                s.settling = true;
                s.reach = span * rules.near_moves;
                snap(p, &s.movable);
            }
            let way = (progress - 1.0 + SETTLING) / SETTLING;
            s.temperature = rules.cold * COLDER.powf(-way);
            p.hard = HARDER.0 * (HARDER.1 / HARDER.0).powf(way);
        }
        if free && step % matches == 0 {
            let more = if step == 0 {
                f64::INFINITY
            } else {
                s.allowed()
            };
            s.give_all(p, more);
        }
        if free && (s.movable.is_empty() || s.random.share() < rules.exchanges) {
            s.exchange(p);
            continue;
        }
        let near = s.propose(p, span);
        let well = s.attempt(p);
        if near && !s.settling {
            small += 1;
            kept += u32::from(well);
            if small == WINDOW {
                let share = f64::from(kept) / f64::from(small);
                s.reach = (s.reach * (1.0 - KEPT + share)).clamp(nearest, farthest);
                (small, kept) = (0, 0);
            }
        }
    }
}

/// Every part on the grid.
fn snap(p: &mut Problem, movable: &[usize]) {
    for &i in movable {
        let part = &p.parts[i];
        let (at, turns) = (part.snapped(part.at, part.turns, p.rules.grid), part.turns);
        p.put(i, at, turns);
    }
    p.draw_all();
}

impl Search {
    /// How much worse this try may be: the rule of Metropolis, drawn before the cost is known.
    fn allowed(&mut self) -> f64 {
        -self.temperature * (1.0 - self.random.share()).ln()
    }

    /// A part, moved.
    fn shift(&mut self, p: &Problem, i: usize, by: Point, quarters: usize) {
        let (part, e) = (&p.parts[i], &p.extent);
        let turns = (part.turns + quarters) % 4;
        let at = (
            (part.at.0 + by.0).clamp(e[0], e[2]),
            (part.at.1 + by.1).clamp(e[1], e[3]),
        );
        let at = if self.settling {
            part.snapped(at, turns, p.rules.grid)
        } else {
            at
        };
        self.changes.push((i, at, turns));
    }

    /// Writes the next try in `changes`; `true` for a small move.
    fn propose(&mut self, p: &Problem, span: f64) -> bool {
        self.changes.clear();
        let (r, kind) = (&p.rules, self.random.share());
        let i = self.movable[self.random.below(self.movable.len())];
        let (part, here) = (&p.parts[i], p.parts[i].at);
        let (swaps, groups) = (r.swaps, r.swaps + r.groups);
        let (turns, jumps) = (groups + r.turns, groups + r.turns + r.jumps);
        if kind < swaps {
            // Two parts of one side change places.
            let j = self.movable[self.random.below(self.movable.len())];
            let other = &p.parts[j];
            if j != i && part.on_side_of(other) {
                let by = (other.at.0 - here.0, other.at.1 - here.1);
                self.shift(p, i, by, 0);
                self.shift(p, j, (-by.0, -by.1), 0);
                return false;
            }
        } else if kind < groups {
            // A part leaves with those around it.
            let wide = self.random.share() * GROUP * span;
            let by = (
                self.random.around(self.reach),
                self.random.around(self.reach),
            );
            for k in 0..self.movable.len() {
                let j = self.movable[k];
                let q = &p.parts[j];
                let (x, y) = (q.at.0 - here.0, q.at.1 - here.1);
                if q.on_side_of(part) && x * x + y * y <= wide * wide {
                    self.shift(p, j, by, 0);
                }
            }
            return false;
        } else if kind < turns {
            let quarters = 1 + self.random.below(3);
            self.shift(p, i, (0.0, 0.0), quarters);
            return false;
        } else if kind < jumps && !p.nets_of[i].is_empty() {
            // Next to one it is joined to.
            let net = &p.nets[p.nets_of[i][self.random.below(p.nets_of[i].len())]];
            let (j, k) = net[self.random.below(net.len())];
            let (x, y) = p.pad(j, k);
            let (w, h) = part.size(0);
            let size = w.max(h);
            let by = (
                x - here.0 + self.random.around(size),
                y - here.1 + self.random.around(size),
            );
            self.shift(p, i, by, 0);
            return false;
        }
        let by = (
            self.random.around(self.reach),
            self.random.around(self.reach),
        );
        self.shift(p, i, by, 0);
        true
    }

    /// Makes the changes, and takes them back if they cost too much; `true` when they stay.
    fn attempt(&mut self, p: &mut Problem) -> bool {
        self.moved.clear();
        self.moved.extend(self.changes.iter().map(|c| c.0));
        let most = p.bodies(&self.moved) + self.allowed();
        self.before.clear();
        for &(i, at, turns) in &self.changes {
            self.before.push((i, p.parts[i].at, p.parts[i].turns));
            p.put(i, at, turns);
        }
        // The quick costs first; the crossings that go can still save a try.
        let cost = p.bodies_after(&self.moved);
        p.nets_on(&self.moved, &mut self.nets);
        if self.lines(p, cost - most) {
            p.keep();
            return true;
        }
        for &(i, at, turns) in &self.before {
            p.put(i, at, turns);
        }
        false
    }

    /// Draws `nets` again; `true` when the new drawing stays, `more` being what the rest of the
    /// change costs already.
    fn lines(&self, p: &mut Problem, more: f64) -> bool {
        let more = more + p.draw(&self.nets);
        let before = p.crossings();
        // Not even without any crossing: no need to count them.
        if more - p.rules.crossing * f64::from(before) > 0.0 {
            return false;
        }
        p.turn_over();
        let after = p.crossings();
        if more + p.rules.crossing * (f64::from(after) - f64::from(before)) <= 0.0 {
            return true;
        }
        p.turn_over();
        false
    }

    /// Gives pins to choices, and takes them back if it costs more than `more`.
    fn give(&mut self, p: &mut Problem, pins: &[(usize, Pin)], more: f64) {
        self.nets.clear();
        self.nets
            .extend(pins.iter().map(|&(c, _)| p.choices[c].net));
        let held: Vec<Pin> = pins.iter().map(|&(c, _)| p.choices[c].given).collect();
        for &(c, pin) in pins {
            p.give(c, pin);
        }
        if !self.lines(p, -more) {
            for (&(c, _), &pin) in pins.iter().zip(&held) {
                p.give(c, pin);
            }
        }
    }

    /// One net takes another pin that can do its work, or changes with the net that has it.
    fn exchange(&mut self, p: &mut Problem) {
        let c = self.random.below(p.choices.len());
        if p.choices[c].pins.is_empty() {
            return;
        }
        let pin = p.choices[c].pins[self.random.below(p.choices[c].pins.len())];
        let old = p.choices[c].given;
        let more = self.allowed();
        match p.who(pin) {
            Holder::Choice(other) if other != c => {
                let given = p.choices[other].given;
                let backs: Vec<Pin> = p.choices[other]
                    .pins
                    .iter()
                    .copied()
                    .filter(|b| (b.part, b.pad) == (old.part, old.pad))
                    .filter(|&b| p.may(other, b, Some(old)))
                    .collect();
                if backs.is_empty() || !p.may(c, pin, Some(given)) {
                    return;
                }
                let back = backs[self.random.below(backs.len())];
                if back.work < 0 || back.work != pin.work {
                    self.give(p, &[(c, pin), (other, back)], more);
                }
            }
            Holder::Other => {}
            _ if p.may(c, pin, None) => self.give(p, &[(c, pin)], more),
            _ => {}
        }
    }

    /// Gives all the free pins again at once, for the shortest connections together: of two
    /// rows of points joined two by two, the shortest way never crosses itself.
    fn give_all(&mut self, p: &mut Problem, more: f64) {
        let rows: Vec<usize> = (0..p.choices.len())
            .filter(|&c| !p.choices[c].pins.is_empty())
            .collect();
        let mut pads: Vec<Pin> = Vec::new();
        for &c in &rows {
            for &pin in &p.choices[c].pins {
                let known = pads.iter().any(|q| (q.part, q.pad) == (pin.part, pin.pad));
                if !known && p.who(pin) != Holder::Other {
                    pads.push(pin);
                }
            }
        }
        if pads.len() < rows.len() {
            return;
        }
        let mut cost = vec![vec![IMPOSSIBLE; pads.len()]; rows.len()];
        let mut how: Vec<Vec<Option<Pin>>> = vec![vec![None; pads.len()]; rows.len()];
        for (row, &c) in rows.iter().enumerate() {
            let (net, given) = (p.choices[c].net, p.choices[c].given);
            let ends: Vec<Point> = p.nets[net]
                .iter()
                .filter(|&&e| e != (given.part, given.pad))
                .map(|&(i, k)| p.pad(i, k))
                .collect();
            for &pin in &p.choices[c].pins {
                let spot = |q: &Pin| (q.part, q.pad) == (pin.part, pin.pad);
                if let Some(j) = pads.iter().position(spot) {
                    let (x, y) = p.pad(pin.part, pin.pad);
                    cost[row][j] = ends
                        .iter()
                        .map(|e| ((x - e.0).powi(2) + (y - e.1).powi(2)).sqrt())
                        .fold(IMPOSSIBLE / 2.0, f64::min);
                    how[row][j] = Some(pin);
                }
            }
        }
        // A work with a name serves once: the farther of two nets looks elsewhere.
        for _ in 0..=rows.len() {
            let chosen = matched(&cost);
            let pins: Option<Vec<Pin>> = chosen
                .iter()
                .enumerate()
                .map(|(row, &j)| how[row][j].filter(|_| cost[row][j] < IMPOSSIBLE))
                .collect();
            let Some(pins) = pins else { return };
            let mut twice = None;
            for (a, one) in pins.iter().enumerate() {
                for (b, two) in pins[..a].iter().enumerate() {
                    if one.work >= 0 && one.work == two.work {
                        let far = |r: usize| cost[r][chosen[r]];
                        twice = Some(if far(a) > far(b) { a } else { b });
                    }
                }
            }
            if let Some(row) = twice {
                cost[row][chosen[row]] = IMPOSSIBLE;
                continue;
            }
            let given: Vec<(usize, Pin)> = rows.iter().copied().zip(pins).collect();
            self.give(p, &given, more);
            return;
        }
    }
}
