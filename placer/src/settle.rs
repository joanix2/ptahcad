//! What still overlaps once the board is cold goes to the free place that costs the least.

use crate::problem::{Point, Problem};

/// Between two places tried, in steps of the grid.
const STEPS: f64 = 4.0;
/// Free places to look at before choosing one.
const ENOUGH: usize = 12;
/// What a place costs for each mm away.
const AWAY: f64 = 0.01;

/// Moves the parts that may not stay where they are, the biggest first.
pub fn settle(p: &mut Problem) {
    let mut order: Vec<usize> = (0..p.parts.len()).filter(|&i| !p.parts[i].fixed).collect();
    let size = |p: &Problem, i: usize| {
        let (w, h) = p.parts[i].size(0);
        w * h
    };
    order.sort_by(|&a, &b| size(p, b).total_cmp(&size(p, a)));
    for &i in &order {
        let part = &p.parts[i];
        let (at, turns) = (part.snapped(part.at, part.turns, p.rules.grid), part.turns);
        go(p, i, at, turns);
    }
    for i in order {
        if !p.legal(i) {
            find(p, i);
        }
    }
}

/// Puts a part somewhere, with its connections.
fn go(p: &mut Problem, i: usize, at: Point, turns: usize) {
    p.put(i, at, turns);
    let nets = p.nets_of[i].clone();
    p.draw(&nets);
    p.turn_over();
    p.bodies_after(&[i]);
    p.keep();
}

/// The cheapest of the first free places around a part, in rings.
fn find(p: &mut Problem, i: usize) {
    let (start, first) = (p.parts[i].at, p.parts[i].turns);
    let (e, step) = (p.extent, STEPS * p.rules.grid);
    let rings = ((e[2] - e[0]).max(e[3] - e[1]) / step) as usize;
    let mut best: Option<(f64, Point, usize)> = None;
    for turns in 0..4 {
        let mut found = 0;
        for ring in 1..=rings {
            let r = ring as f64 * step;
            let around = ((2.0 * std::f64::consts::PI * r / step) as usize).max(8);
            for k in 0..around {
                let (sin, cos) = (2.0 * std::f64::consts::PI * k as f64 / around as f64).sin_cos();
                let at = (start.0 + r * cos, start.1 + r * sin);
                let at = p.parts[i].snapped(at, turns, p.rules.grid);
                p.put(i, at, turns);
                if !p.legal(i) {
                    continue;
                }
                let nets = p.nets_of[i].clone();
                let longer = p.draw(&nets);
                let before = f64::from(p.crossings());
                p.turn_over();
                let crossings = f64::from(p.crossings()) - before;
                p.turn_over();
                let cost = p.bodies_after(&[i]) + longer + p.rules.crossing * crossings + AWAY * r;
                found += 1;
                if best.is_none_or(|b| cost < b.0) {
                    best = Some((cost, at, turns));
                }
            }
            if found >= ENOUGH {
                break;
            }
        }
    }
    let (at, turns) = best.map_or((start, first), |b| (b.1, b.2));
    go(p, i, at, turns);
}
