//! All that a board must do, tried on the bench: it is asked the same things whatever the
//! board, from its text.

use ptahcad_core::brain::Mode;
use ptahcad_core::message::{PROTOCOL, Refusal};
use ptahcad_core::program::{At, Measure, Program, Pull, Reach, Wire};
use ptahcad_core::talk::{Ended, LONGEST};

use crate::Chip;
use crate::bench::Bench;
use crate::cpu::Stop;
use crate::plug::{CLOCK, DATA, Device};
use crate::usb::Trouble;

/// One thing that was tried.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Tried {
    /// What, by the same word for all the boards.
    pub what: &'static str,
    /// On which of its elements; empty when it is the whole board.
    pub on: String,
    /// It did what it must.
    pub well: bool,
    /// What was seen.
    pub seen: String,
}

type Results = Result<Vec<Tried>, Trouble>;

/// How many parts the trial has. They do not depend on each other.
pub const PARTS: usize = 7;

fn tried(what: &'static str, on: &str, well: bool, seen: impl Into<String>) -> Tried {
    Tried {
        what,
        on: on.into(),
        well,
        seen: seen.into(),
    }
}

/// Runs a part on a chip; a machine that stops is a failure like the others.
pub fn run<C: Chip>(part: usize, program: &[u8], text: &str) -> Vec<Tried> {
    let parts: [fn(&[u8], &str) -> Results; PARTS] = [
        talks::<C>,
        moves::<C>,
        stops::<C>,
        starts::<C>,
        silence::<C>,
        hangs::<C>,
        devices::<C>,
    ];
    parts[part](program, text)
        .unwrap_or_else(|trouble| vec![tried("runs", "", false, format!("{trouble:?}"))])
}

/// An angle of its own for each servo: a wire that goes to the wrong pin is seen.
fn apart(board: &Program<'_>, upwards: bool) -> Vec<(usize, f32)> {
    let n = board.servos.len() as f32;
    let place = |k: usize| (k as f32 + 0.5) / n;
    let servos = board.servos.iter().enumerate();
    servos
        .map(|(k, s)| {
            let part = if upwards { place(k) } else { 1.0 - place(k) };
            (k, s.lowest + part * (s.highest - s.lowest))
        })
        .collect()
}

/// How long the servos take from anywhere to anywhere, ms, and the time that they need to
/// start one after the other.
fn longest(board: &Program<'_>, count: usize) -> u32 {
    let servos = board.servos.iter();
    let moves = servos.map(|s| (s.highest - s.lowest) / s.fastest * 1000.0);
    let rise = board.enables.iter().map(|e| e.rise).fold(0.0, f32::max);
    let all = board.times.stagger * count as f32 + rise;
    (moves.fold(0.0, f32::max) + all) as u32 + 100
}

/// How long a measure takes to follow what it measures, ms: a quarter of the way in a ms, and
/// one place of a switch each ms.
fn follows(board: &Program<'_>, measure: usize) -> u32 {
    let At::Place { on, .. } = board.measures[measure].at else {
        return 25;
    };
    let same = |m: &&Measure<'_>| matches!(m.at, At::Place { on: other, .. } if other == on);
    25 + 2 * board.measures.iter().filter(same).count() as u32
}

/// Everything pulses where it must, and nowhere else.
fn quiet(b: &Bench<'_, impl Chip>, from: f64) -> bool {
    let all = b.machine.chip.outside().pulses.values().flatten();
    let powered = (0..b.board.groups.len()).any(|g| b.powered(g));
    all.filter(|p| p.at >= from).count() == 0 && !powered
}

/// Who it is, what it measures, what it feels.
fn talks<C: Chip>(program: &[u8], text: &str) -> Results {
    let mut b = Bench::<C>::new(program, text)?;
    let mut out = Vec::new();
    b.say(1, &[]);
    b.run(300)?;
    let (protocol, _, line, why) = b.hello.clone().unwrap_or_default();
    out.push(tried("name", "", b.names[1] == b.board.name, &b.names[1]));
    let known = protocol == PROTOCOL && b.lines == text.lines().collect::<Vec<_>>();
    out.push(tried("text", "", known, format!("{} lines", b.lines.len())));
    if line != 0 || !why.is_empty() {
        out.push(tried(
            "understood",
            "",
            false,
            format!("line {line}: {why}"),
        ));
        return Ok(out);
    }
    let still = quiet(&b, 0.0)
        && b.states
            .iter()
            .all(|s| s.modes.iter().all(|m| *m == Mode::Off));
    out.push(tried(
        "quiet",
        "",
        still,
        "no power and no pulse before a goal",
    ));
    b.states.clear();
    b.run(300)?;
    let every = b
        .states
        .windows(2)
        .map(|w| w[1].ms - w[0].ms)
        .max()
        .unwrap_or(0);
    let on_time = every as f32 <= b.board.times.report + 1.0;
    out.push(tried("reports", "", on_time, format!("every {every} ms")));

    for k in 0..b.board.measures.len() {
        let m = b.board.measures[k];
        let before = crate::bench::well(&b.board, k);
        let (mut well, mut seen) = (true, Vec::new());
        for volts in [0.3, 1.0, 2.7] {
            b.wire_measure(k, volts);
            b.run(5 + follows(&b.board, k))?;
            let (found, right) = (b.state().measures[k], volts * m.scale + m.offset);
            well &= (found - right).abs() <= 0.01 * m.scale.abs();
            seen.push(format!("{found:.3} for {right:.3} {}", m.unit));
        }
        b.wire_measure(k, before);
        out.push(tried("measures", m.name, well, seen.join(", ")));
    }
    for k in 0..b.board.inputs.len() {
        let i = b.board.inputs[k];
        let (mut well, mut seen) = (true, Vec::new());
        for volts in [Some(3.3), Some(0.0), None] {
            b.wire(i.pin.pin, volts);
            b.run(15)?;
            let found = b.state().inputs[k];
            well &= volts.map_or(i.pull == Pull::None || found == (i.pull == Pull::Up), |v| {
                found == (v > 1.0)
            });
            let on = volts.map_or("alone".into(), |v| format!("{v} V"));
            seen.push(format!("{} when {on}", if found { "yes" } else { "no" }));
        }
        out.push(tried("hears", i.name, well, seen.join(", ")));
    }
    // A supply of the chip that is not quite 3.3 V changes nothing: it is measured too.
    if C::KNOWS_ITS_SUPPLY && !b.board.measures.is_empty() {
        let m = b.board.measures[0];
        b.machine.chip.outside_mut().supply = 3.1;
        b.wire_measure(0, 1.0);
        b.run(5 + follows(&b.board, 0))?;
        let (found, right) = (b.state().measures[0], m.scale + m.offset);
        let well = (found - right).abs() <= 0.01 * m.scale.abs();
        let seen = format!("{found:.3} for {right:.3} {}, at 3.1 V", m.unit);
        out.push(tried("supply", m.name, well, seen));
        b.machine.chip.outside_mut().supply = 3.3;
    }

    if let Some(imu) = b.board.imu {
        // Each axis of the robot in turn is up, then turned about.
        for (k, name) in ["forward", "left", "up"].into_iter().enumerate() {
            let axis = imu.axes[k];
            let Some((sensor, _)) = &mut b.machine.chip.outside_mut().sensor else {
                break;
            };
            sensor.accel = axis.map(|a| a * 9.80665);
            sensor.gyro = axis.map(|a| a * 1.5);
            b.run(60)?;
            let p = b.state().posture.expect("a motion sensor");
            let right = |v: [f32; 3], size: f32| {
                let mut there = [0.0; 3];
                there[k] = size;
                v.iter()
                    .zip(there)
                    .all(|(a, b)| (a - b).abs() < 0.02 * size)
            };
            let well = p.ready && right(p.accel, 9.80665) && right(p.gyro, 1.5);
            out.push(tried(
                "feels",
                name,
                well,
                format!("{:?} m/s², {:?} rad/s", p.accel, p.gyro),
            ));
        }
        if let Some((sensor, _)) = &mut b.machine.chip.outside_mut().sensor {
            (sensor.accel, sensor.gyro) = (imu.axes[2].map(|a| a * 9.80665), [0.0; 3]);
        }
    }
    let free = b.machine.chip.untouched();
    out.push(tried(
        "memory",
        "",
        free >= 1024,
        format!("{free} bytes never used"),
    ));
    Ok(out)
}

/// The servos go where they are told, one starts after the other, and the trims stay.
fn moves<C: Chip>(program: &[u8], text: &str) -> Results {
    let mut b = Bench::<C>::new(program, text)?;
    let mut out = Vec::new();
    if b.board.servos.is_empty() {
        return Ok(out);
    }
    let whole = longest(&b.board, b.board.servos.len());
    let begun = b.machine.us();
    let goals = apart(&b.board, true);
    b.hold(whole, &goals)?;

    // Power first, then the servos one after the other.
    let edge = |b: &Bench<'_, C>, pin: &str| {
        let mut edges = b.machine.chip.outside().edges.iter();
        edges
            .find(|e| e.pin == pin && e.high)
            .map(|e| b.machine.at(e.at))
    };
    let rises: Vec<_> = b
        .board
        .enables
        .iter()
        .map(|e| (edge(&b, e.pin.pin), e.rise))
        .collect();
    let powered = rises
        .iter()
        .filter_map(|(at, rise)| Some((*at)? + f64::from(*rise) * 1000.0));
    let powered = powered.fold(0.0, f64::max);
    let firsts = (0..goals.len()).filter_map(|k| Some(b.pulses(k, begun).first()?.at));
    let mut firsts: Vec<f64> = firsts.collect();
    firsts.sort_by(f64::total_cmp);
    let after = firsts.first().map_or(0.0, |f| (f - powered) / 1000.0);
    let on = rises.iter().all(|(at, _)| at.is_some());
    out.push(tried(
        "power",
        "",
        on && after >= 0.0,
        format!("{after:.0} ms before the first pulse"),
    ));
    let gaps = firsts.windows(2).map(|w| (w[1] - w[0]) / 1000.0);
    let gap = gaps.fold(f64::MAX, f64::min);
    let period = b.board.servos.iter().filter_map(|s| match s.wire {
        Wire::Pulses { period, .. } => Some(f64::from(period)),
        Wire::Bus { .. } => None,
    });
    let least = f64::from(b.board.times.stagger) - period.fold(0.0, f64::max);
    if firsts.len() > 1 {
        out.push(tried(
            "one by one",
            "",
            gap >= least - 1.0,
            format!("{gap:.0} ms apart"),
        ));
    }

    // With everything moving at once, its own clock does not fall behind.
    let clock = |b: &Bench<'_, C>| f64::from(b.state().ms) - b.machine.us() / 1000.0;
    let before = clock(&b);
    for upwards in [false, true] {
        let goals = apart(&b.board, upwards);
        b.hold(whole, &goals)?;
    }
    let late = before - clock(&b);
    let on_time = late.abs() <= f64::from(b.board.times.report) + 2.0;
    out.push(tried(
        "on time",
        "",
        on_time,
        format!(
            "{late:.0} ms late after {:.1} s",
            f64::from(2 * whole) / 1000.0
        ),
    ));

    let mut wells = vec![true; goals.len()];
    let mut seen = vec![Vec::new(); goals.len()];
    for upwards in [true, false] {
        let goals = apart(&b.board, upwards);
        b.hold(whole, &goals)?;
        for &(k, angle) in &goals {
            let s = b.board.servos[k];
            let Wire::Pulses {
                low,
                high,
                travel,
                period,
                ..
            } = s.wire
            else {
                continue;
            };
            let right = f64::from((low + high) / 2.0 + angle / travel * (high - low));
            let now = b.machine.us();
            let last = b.pulses(k, now - 5000.0 * f64::from(period));
            let [.., before, end] = last[..] else {
                wells[k] = false;
                seen[k].push(format!("no pulse at {angle:.1}°"));
                continue;
            };
            let every = (end.at - before.at) / 1000.0;
            wells[k] &= (end.us - right).abs() <= 2.0 && (every - f64::from(period)).abs() < 0.05;
            seen[k].push(format!(
                "{:.0} us for {angle:.1}°, every {every:.1} ms",
                end.us
            ));
        }
    }
    for (k, seen) in seen.into_iter().enumerate() {
        out.push(tried(
            "moves",
            b.board.servos[k].name,
            wells[k],
            seen.join(", "),
        ));
    }
    let servos = 0..b.board.servos.len();
    let mine: Vec<_> = servos.filter_map(|k| b.output(k)).collect();
    let others: Vec<_> = b
        .machine
        .chip
        .outside()
        .pulses
        .keys()
        .filter(|p| !mine.contains(p))
        .collect();
    out.push(tried(
        "nowhere else",
        "",
        others.is_empty(),
        format!("{others:?}"),
    ));

    // Beyond what a servo may do, it stays at its limit.
    let beyond: Vec<_> = b
        .board
        .servos
        .iter()
        .enumerate()
        .map(|(k, s)| (k, s.highest + 30.0))
        .collect();
    b.hold(whole, &beyond)?;
    let state = b.state();
    let kept = b
        .board
        .servos
        .iter()
        .zip(&state.servos)
        .all(|(s, t)| (t.angle - s.highest).abs() < 0.02);
    out.push(tried("limits", "", kept, "no servo goes beyond its angles"));
    let free = b.machine.chip.untouched();
    out.push(tried(
        "memory",
        "",
        free >= 1024,
        format!("{free} bytes never used"),
    ));
    Ok(out)
}

/// What goes wrong: a fault, or a measure, in the order of the program.
#[derive(Clone, Copy)]
enum Cause {
    Fault(usize),
    Measure(usize),
}

/// Everything that is wrong stops what it must, and only what it must.
fn stops<C: Chip>(program: &[u8], text: &str) -> Results {
    let mut b = Bench::<C>::new(program, text)?;
    let mut out = Vec::new();
    let all = apart(&b.board, true);
    if all.is_empty() {
        return Ok(out);
    }
    // All the servos the first time, then one of each group: they start in less time.
    let first = |k: usize| b.board.servos.iter().position(|s| s.group == k);
    let few: Vec<_> = (0..b.board.groups.len()).filter_map(first).collect();
    let few: Vec<_> = few.into_iter().map(|k| all[k]).collect();
    let mut cases = Vec::new();
    for (k, f) in b.board.faults.iter().enumerate() {
        let bad = if f.well { 0.0 } else { 3.3 };
        cases.push((f.name, k, Cause::Fault(k), 3.3 - bad, bad, f.reach, 3.0));
    }
    for (k, g) in b.board.guards.iter().enumerate() {
        let m = b.board.measures[g.measure];
        let well = crate::bench::well(&b.board, g.measure);
        for limit in [g.lowest, g.highest] {
            // A tenth of the span beyond the limit, when a pin can show it.
            let out_of = limit + 0.05 * m.scale.abs() * if limit == g.lowest { -1.0 } else { 1.0 };
            let volts = (out_of - m.offset) / m.scale;
            if (0.0..=3.25).contains(&volts) {
                let after = g.after + follows(&b.board, g.measure) as f32;
                let cause = Cause::Measure(g.measure);
                let bit = b.board.faults.len() + k;
                cases.push((g.name, bit, cause, well, volts, g.reach, after));
            }
        }
    }
    let put = |b: &mut Bench<'_, C>, cause: Cause, volts: f32| match cause {
        Cause::Fault(k) => b.wire(b.board.faults[k].pin.pin, Some(volts)),
        Cause::Measure(k) => b.wire_measure(k, volts),
    };
    for (n, (name, bit, cause, well, bad, reach, after)) in cases.into_iter().enumerate() {
        let goals = if n == 0 { &all } else { &few };
        let start = longest(&b.board, goals.len());
        b.say(4, &[]);
        b.hold(start, goals)?;
        let running = (0..b.board.groups.len()).all(|g| b.live(g));
        put(&mut b, cause, bad);
        let (from, mut cut) = (b.machine.us(), None);
        while cut.is_none() && b.machine.us() - from < f64::from(after) * 1000.0 + 20_000.0 {
            b.run(1)?;
            let off = |g: usize| match reach {
                Reach::Nobody => b.live(g),
                Reach::All => !b.powered(g),
                Reach::Group(hit) => g != hit || !b.powered(g) || !alone(&b.board, g),
            };
            if reach != Reach::Nobody && (0..b.board.groups.len()).all(off) {
                cut = Some((b.machine.us() - from) / 1000.0);
            }
        }
        b.run(50)?; // the pulses that had begun
        let then = b.machine.us();
        let refused = b.goals(20, goals);
        b.run(60)?;
        let state = b.state();
        let stopped = goals.iter().all(|&(k, _)| {
            let hit = reach == Reach::All || reach == Reach::Group(b.board.servos[k].group);
            b.pulses(k, then).is_empty() == hit
        });
        // It says which one: a bit each, the pins first, then the measures.
        let said = if reach == Reach::Nobody {
            state.now_wrong == 1 << bit && state.wrong == 0
        } else {
            let no = b.done.contains(&(refused, Some(Refusal::Fault)));
            state.wrong == 1 << bit && no && cut.is_some()
        };
        let seen = match cut {
            None => "says it, and stops nothing".into(),
            Some(_) if b.board.enables.is_empty() => {
                "no more pulses; nothing cuts the power".into()
            }
            Some(ms) => format!("power cut in {ms:.0} ms"),
        };
        out.push(tried("stops", name, running && said && stopped, seen));
        put(&mut b, cause, well);
        b.run(20 + after as u32)?;
        // Mended, it stays stopped until it is told that somebody saw it.
        if reach != Reach::Nobody {
            b.goals(20, goals);
            b.run(20)?;
            let held = b.state().modes.contains(&Mode::Fault);
            b.say(4, &[]);
            b.hold(start, goals)?;
            let again = (0..b.board.groups.len()).all(|g| b.live(g));
            out.push(tried("starts again", name, held && again, "once told to"));
        }
    }
    Ok(out)
}

/// Whether a group has its power for itself.
fn alone(board: &Program<'_>, group: usize) -> bool {
    let feeds = board.enables.iter();
    let mut feeds = feeds.filter(|e| e.groups.is_empty() || e.groups.contains(&group));
    feeds.any(|e| e.groups.len() == 1)
}

/// What it keeps when it starts again, broken frames, and the way to a new program.
fn starts<C: Chip>(program: &[u8], text: &str) -> Results {
    let mut b = Bench::<C>::new(program, text)?;
    let mut out = Vec::new();
    b.noise(&[1, 2, 3, 0, 0x55, 0]);
    b.run(30)?;
    let lost = b.state().lost;
    out.push(tried(
        "noise",
        "",
        lost == 2,
        format!("{lost} broken frames out of 2"),
    ));
    if let Some(k) =
        (0..b.board.servos.len()).find(|&k| matches!(b.board.servos[k].wire, Wire::Pulses { .. }))
    {
        let s = b.board.servos[k];
        let Wire::Pulses {
            low, high, travel, ..
        } = s.wire
        else {
            return Ok(out);
        };
        let kept = b.say(6, &[k as u8, 0xF4, 0x01, 1]); // 5 degrees, to be kept
        b.run(100)?; // and the time that the memory takes
        let taken = b.done.contains(&(kept, None));
        b.say(5, &[0]);
        b.run(20)?;
        let again = b.machine.starts == 2;
        b.plug()?;
        let middle = (s.lowest + s.highest) / 2.0;
        b.hold(200, &[(k, middle)])?;
        let right = f64::from((low + high) / 2.0 + (middle + 5.0) / travel * (high - low));
        let us = b
            .pulses(k, b.machine.us() - 50_000.0)
            .last()
            .map_or(0.0, |p| p.us);
        let well = taken && again && (us - right).abs() <= 2.0;
        out.push(tried(
            "trims",
            s.name,
            well,
            format!("{us:.0} us for {right:.0} after a new start"),
        ));
    }
    b.say(5, &[1]);
    let loader = b.run(50) == Err(Trouble::Stopped(Stop::Loader));
    out.push(tried("loader", "", loader, "it waits for a new program"));
    Ok(out)
}

/// The computer stops talking: the servos stay, then they are left free.
fn silence<C: Chip>(program: &[u8], text: &str) -> Results {
    let mut b = Bench::<C>::new(program, text)?;
    let goals = apart(&b.board, true);
    if goals.is_empty() {
        return Ok(Vec::new());
    }
    b.hold(longest(&b.board, goals.len()), &goals)?;
    b.states.clear();
    let from = b.machine.us();
    b.open(false)?; // the program of the computer has stopped
    let times = b.board.times;
    b.run((times.silence + 100.0) as u32)?;
    let holds = (0..goals.len()).all(|k| {
        matches!(b.board.servos[k].wire, Wire::Bus { .. })
            || b.pulses(k, b.machine.us() - 50_000.0).len() >= 2
    });
    b.run((times.release - 200.0).max(0.0) as u32)?;
    let still = (0..b.board.groups.len()).all(|g| b.live(g));
    b.run(200)?;
    let free = quiet(&b, b.machine.us() - 50_000.0);
    let last = b
        .machine
        .chip
        .outside()
        .edges
        .iter()
        .rev()
        .find(|e| !e.high && b.board.enables.iter().any(|p| p.pin.pin == e.pin));
    let after = last.map_or(0.0, |e| (b.machine.at(e.at) - from) / 1000.0);
    Ok(vec![
        tried(
            "stays",
            "",
            holds && still,
            format!("for {:.1} s", times.release / 1000.0),
        ),
        tried("let go", "", free, format!("after {:.1} s", after / 1000.0)),
    ])
}

/// The program hangs: the watchdog cuts the power.
fn hangs<C: Chip>(program: &[u8], text: &str) -> Results {
    let mut b = Bench::<C>::new(program, text)?;
    let goals = apart(&b.board, true);
    b.hold(longest(&b.board, goals.len()), &goals)?;
    let from = b.machine.us();
    let here = b.machine.cpu.r[15];
    b.machine.chip.hang(here);
    while b.machine.chip.outside().bites == 0 && b.machine.us() - from < 1e6 {
        b.machine.run(1000)?;
    }
    let after = (b.machine.us() - from) / 1000.0;
    b.machine.run(100_000)?;
    let bit = b.machine.chip.outside().bites > 0 && after < 300.0;
    let well = bit && quiet(&b, b.machine.us() - 50_000.0);
    Ok(vec![tried(
        "hangs",
        "",
        well,
        format!("no power after {after:.0} ms"),
    )])
}

/// The longest between two reports since they were last forgotten, ms.
fn widest(b: &Bench<'_, impl Chip>) -> u32 {
    let gaps = b.states.windows(2).map(|w| w[1].ms - w[0].ms);
    gaps.max().unwrap_or(u32::MAX)
}

/// A number for a device, and one that no device has.
const HERE: u8 = 0x29;
const NOWHERE: u8 = 0x2A;

/// The devices on two wires. Nothing else waits for them.
fn devices<C: Chip>(program: &[u8], text: &str) -> Results {
    let mut b = Bench::<C>::new(program, text)?;
    let mut out = Vec::new();
    b.run(100)?;
    for plug in 0..b.board.plugs.len() {
        let memory = std::array::from_fn(|k| (k * 7 + 3) as u8);
        let mut device = Device::new(HERE);
        device.hold(0, &memory);
        let here = &mut b.machine.chip.outside_mut().plugs[plug];
        here.devices.push(device);
        out.extend(speaks(&mut b, plug, &memory)?);
        out.push(frees(&mut b, plug)?);
        b.machine.chip.outside_mut().plugs[plug].devices.clear();
    }
    Ok(out)
}

/// One device answers, however long what is said; another one is not there.
fn speaks<C: Chip>(b: &mut Bench<'_, C>, plug: usize, memory: &[u8; 256]) -> Results {
    let (name, here) = (b.board.plugs[plug].name, (plug, HERE));
    let holds = |b: &Bench<'_, C>| b.machine.chip.outside().plugs[plug].devices[0].clone();
    b.states.clear();
    let mut well = b.talk(here, &[16, 1, 2, 3], 0, false)? == Some((Ended::Well, vec![]));
    let some = b.talk(here, &[15], 5, false)?;
    well &= some == Some((Ended::Well, vec![memory[15], 1, 2, 3, memory[19]]));
    let from = b.machine.us();
    let all = b.talk(here, &[20], LONGEST as u8, true)?;
    let lasts = (b.machine.us() - from) / 1000.0;
    let rest = b.talk(here, &[], 9, false)?;
    let now = holds(b).memory; // it goes round after the last place
    let right = |from: usize, count| (from..from + count).map(|k| now[k % 256]).collect();
    well &= all == Some((Ended::Well, right(20, LONGEST)));
    well &= rest == Some((Ended::Well, right(20 + LONGEST, 9)));
    // More than what is said at once, and the device hears it as one.
    let long: Vec<u8> = (0..LONGEST + 45).map(|k| (k / 3) as u8).collect();
    let (first, rest) = long.split_at(LONGEST);
    well &= b.talk(here, first, 0, true)? == Some((Ended::Well, vec![]));
    well &= b.talk(here, rest, 0, false)? == Some((Ended::Well, vec![]));
    well &= holds(b).told == long && widest(b) as f32 <= b.board.times.report + 1.0;
    let (told, report) = (long.len(), widest(b));
    let seen = format!(
        "{LONGEST} bytes heard in {lasts:.0} ms, {told} told at once, a report every {report} ms"
    );
    let nobody = b.talk((plug, NOWHERE), &[0], 1, false)?;
    let again = b.talk(here, &[17], 1, false)? == Some((Ended::Well, vec![holds(b).memory[17]]));
    let absent = nobody == Some((Ended::Nobody, vec![])) && again;
    Ok(vec![
        tried("speaks", name, well, seen),
        tried("nobody", name, absent, "said, and the other one answers"),
    ])
}

/// What holds the wires stops nothing else, and they are taken back as soon as they can be.
fn frees<C: Chip>(b: &mut Bench<'_, C>, plug: usize) -> Result<Tried, Trouble> {
    let (name, here) = (b.board.plugs[plug].name, (plug, HERE));
    let whole = [plug as u8, HERE, 0, LONGEST as u8, 0]; // hear all that it holds
    let (mut well, mut seen) = (true, Vec::new());
    b.states.clear();
    // Something broken holds a wire in the middle of a byte, then no longer does.
    for (wire, what) in [(DATA, "data"), (CLOCK, "clock")] {
        let stick = |b: &mut Bench<'_, C>, held: bool| {
            let outside = b.machine.chip.outside_mut();
            outside.plugs[plug].stick(wire, held, outside.now);
        };
        let long = b.say(10, &whole);
        b.run(5)?;
        stick(b, true);
        let from = b.machine.us();
        let cut = b.answer(long)?.map(|(ended, _)| ended);
        let after = (b.machine.us() - from) / 1000.0;
        let still = b.talk(here, &[0], 1, false)?.map(|(ended, _)| ended);
        stick(b, false);
        let free = b.talk(here, &[0], 1, false)?.map(|(ended, _)| ended);
        well &= [cut, still, free] == [Ended::Stuck, Ended::Stuck, Ended::Well].map(Some);
        seen.push(format!("the {what} held: said in {after:.0} ms"));
    }
    well &= widest(b) as f32 <= b.board.times.report + 1.0;
    seen.push(format!("a report every {} ms", widest(b)));

    // The computer never says the rest: the device waits, then hears that it is over.
    well &= b.talk(here, &[0, 5], 0, true)? == Some((Ended::Well, vec![]));
    let free = |b: &Bench<'_, C>| {
        let p = &b.machine.chip.outside().plugs[plug];
        p.high(DATA) && p.high(CLOCK) && p.devices[0].told == [0, 5]
    };
    let waits = !free(b);
    b.run(300)?;
    well &= waits && free(b);

    // The board starts again in the middle of a byte of zeros: the device holds the data.
    b.machine.chip.outside_mut().plugs[plug].devices[0].hold(0, &[0; 256]);
    b.say(10, &whole);
    b.run(5)?;
    b.say(5, &[0]);
    b.run(20)?;
    b.plug()?;
    let held = !b.machine.chip.outside().plugs[plug].high(DATA);
    well &= b.talk(here, &[0], 2, false)? == Some((Ended::Well, vec![0, 0]));
    let how = if held { "with" } else { "without" };
    seen.push(format!("it starts again {how} the data held: it answers"));
    Ok(tried("frees", name, well, seen.join(", ")))
}
