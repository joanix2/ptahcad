"""The review of a board by the book: what each datasheet asks, checked (ADR-033).

An electronics engineer rereads a schematic with the datasheets open. The chips of the
library carry what theirs ask, as ``facts`` (``pcb.datasheet``); this module reads the
board against them, with the voltages, currents and powers of the simulation:

* voltage of each pin, all along the simulated run, accidents included;
* steady current of each contact, and power given off by each part;
* capacitor next to each supply pin, resistor that ties a pin, pins left floating;
* function given to each pin of a microcontroller;
* temperature of the junctions, once the copper is known.

Every finding has a level: ``error`` forbids the order, ``warning`` deserves a look,
``note`` says what could not be checked. Its words are in :mod:`ptahcad.electronics.words`.
"""

from __future__ import annotations

import math
from collections import defaultdict
from dataclasses import dataclass

import numpy as np

from ptahcad.circuit.solve import CircuitError, Vector, transient
from ptahcad.electronics.copper import CopperReport
from ptahcad.electronics.findings import Finding, gravest_first
from ptahcad.electronics.job import Job
from ptahcad.pcb.footprints import Pad, apart
from ptahcad.pcb.make import Fact, PlacedChip

MM = 1000.0


@dataclass(slots=True)
class _Board:
    """The board seen by the rules: nets of the pins, voltages, distances."""

    job: Job
    pads: dict[str, tuple[Pad, ...]]
    net_of: dict[tuple[str, str], str]
    chips: dict[str, PlacedChip]
    lows: dict[str, Vector]  # net -> its voltage all along the run, then in the steady case
    highs: dict[str, Vector]  # the same, but for the nets a program moves

    def where(self, ref: str, pin: str) -> list[tuple[float, float]]:
        chip = self.chips[ref]
        numbers = dict(chip.pins)[pin]
        found = [(p.x, p.y) for p in self.pads.get(ref, ()) if p.number in numbers]
        return found or [(chip.x, chip.y)]

    def on_device(self, ref: str, pin: str) -> str | None:
        """The net of a pin of this part, or of another piece of the same device."""
        device = self.chips[ref].device
        pieces = [ref, *(c.ref for c in self.chips.values() if c.device == device)]
        return next((self.net_of[(r, pin)] for r in pieces if (r, pin) in self.net_of), None)


def _run(job: Job) -> tuple[dict[str, Vector], str]:
    """The voltage of each net all along the simulated run, then in the steady case; and
    what stopped this run, if it did not go to its end."""
    steady, circuit = job.demand.volts, job.model.circuit
    out = {net: np.array([volts]) for net, volts in steady.items()}
    if circuit is not None and circuit.stop and circuit.step:
        try:
            run = transient(circuit, circuit.stop, circuit.step)
        except CircuitError as exc:
            return out, exc.message
        ground = circuit.ground or "GND"
        voltages = {**run.voltages, ground: (0.0,) * len(run.times)}
        for net, volts in voltages.items():
            out[net] = np.array([*volts, steady.get(net, volts[-1])])
    return out, ""


def _swings(b: _Board) -> None:
    """The nets that only a program moves have no voltage in the simulation: they go from
    one supply of the chip to the other."""
    swings = {c.ref: f.pins for c in b.job.model.chips for f in c.facts if f.kind == "swing"}
    for ref, pin, _ in b.job.model.uses:
        net = b.net_of.get((ref, pin))
        if net is None or net in b.highs or ref not in swings:
            continue
        low, high = (b.on_device(ref, p) or "" for p in swings[ref])
        if low in b.lows and high in b.highs:
            b.lows[net], b.highs[net] = b.lows[low], b.highs[high]


@dataclass(frozen=True, slots=True)
class Review:
    """What was found, and how much was looked at: no finding means nothing without it."""

    findings: tuple[Finding, ...]  # the gravest first
    checks: int  # rules of the datasheets that were compared with the board


def review(
    job: Job, pads: dict[str, tuple[Pad, ...]], copper: CopperReport | None = None
) -> Review:
    """The board against every fact of its parts."""
    model, d = job.model, job.demand
    volts, stopped = _run(job)
    net_of = {pin: net for net, members in model.nets for pin in members}
    chips = {c.ref: c for c in model.chips}
    board = _Board(job, pads, net_of, chips, dict(volts), dict(volts))
    _swings(board)
    out: list[Finding] = []
    if d.solution is None:
        out.append(Finding("no_simulation", "note"))
    if stopped:
        out.append(Finding("run_stopped", "error", values={"detail": stopped}))
    if d.unplaced:
        nets = ", ".join(net for net, _ in d.unplaced)
        out.append(Finding("unplaced", "note", values={"nets": nets}))
    checks, blind = 0, []
    for chip in model.chips:
        for fact in chip.facts:
            found = _CHECKS[fact.kind](board, chip, fact)
            if found is None:
                blind.append(f"{chip.ref}.{fact.pins[0]}" if fact.pins else chip.ref)
                continue
            checks += fact.kind not in {"can", "mark", "swing", "piece", "raised", "near"}
            out += found
        out += _contacts(board, chip)
        checks += len(chip.pins) if chip.rating > 0 else 0
        if chip.assembled and not chip.facts and chip.rating <= 0:
            out.append(Finding("unknown_part", "warning", (chip.ref,), {"value": chip.value}))
    if blind:
        pins = ", ".join(dict.fromkeys(blind))
        out.append(Finding("unread", "note", values={"count": len(blind), "pins": pins}))
    out += _single(board)
    out += _near(board)
    checks += len(model.uses) + len(model.near)
    if copper is not None:
        out += _copper(board, copper)
    return Review(tuple(gravest_first(out)), checks)


# ---- one function per kind of fact: its findings, or nothing if the board cannot tell -------


def _volts(b: _Board, chip: PlacedChip, fact: Fact) -> list[Finding] | None:
    low, high, share = (*fact.values, 0.0)[:3]
    pin, ref = fact.pins
    net, other = b.net_of.get((chip.ref, pin)), b.net_of.get((chip.ref, ref))
    if net is None or other is None:
        return []  # a pin left open sees no voltage; "level" and "pull" say when it must not
    if net not in b.highs or other not in b.highs:
        return None
    top = float(np.max(b.highs[net] - b.lows[other]))
    # The lowest voltage of the run may be an accident or the start: only the steady case.
    steady = float((b.lows[net] - b.highs[other])[-1])
    values = {"pin": pin, "net": net, "low": low, "high": high, "volts": top}
    if top > high + 1e-6:
        return [Finding("volts_high", "error", (chip.ref,), values)]
    if steady < low - 1e-6:
        return [Finding("volts_low", "error", (chip.ref,), {**values, "volts": steady})]
    if high > 0 and top > (share or b.job.review.volts) * high and low <= 0:
        return [Finding("volts_near", "warning", (chip.ref,), {**values, "share": top / high})]
    return []


def _current(b: _Board, ref: str, pin: str, most: float, what: str) -> list[Finding]:
    amps = abs(b.job.demand.pin(ref, pin))
    values = {"pin": pin, "amps": amps, "most": most}
    if amps > most * (1 + 1e-6):
        return [Finding(what, "error", (ref,), values)]
    if amps > b.job.review.amps * most:
        return [Finding(what + "_near", "warning", (ref,), values)]
    return []


def _amps(b: _Board, chip: PlacedChip, fact: Fact) -> list[Finding] | None:
    if b.job.demand.solution is None:
        return None
    return _current(b, chip.ref, fact.pins[0], fact.values[0], "amps")


def _contacts(b: _Board, chip: PlacedChip) -> list[Finding]:
    if chip.rating <= 0:
        return []
    out = []
    for pin, pads in chip.pins:
        out += _current(b, chip.ref, pin, chip.rating * len(pads), "contact")
    return out


def _watts(b: _Board, chip: PlacedChip, fact: Fact) -> list[Finding] | None:
    if b.job.demand.solution is None:
        return None
    watts, most = b.job.demand.watts.get(chip.ref, 0.0), fact.values[0]
    values = {"watts": watts, "most": most}
    if watts > most:
        return [Finding("watts", "error", (chip.ref,), values)]
    if watts > b.job.review.watts * most:
        return [Finding("watts_near", "warning", (chip.ref,), values)]
    return []


def _bypass(b: _Board, chip: PlacedChip, fact: Fact) -> list[Finding] | None:
    """Enough capacitance between the two nets, near enough to the pin."""
    pin, ref = fact.pins
    least, within = fact.values[0], fact.values[1] * MM
    nets = {b.net_of.get((chip.ref, pin)), b.net_of.get((chip.ref, ref))}
    if None in nets or len(nets) < 2:
        return []
    found: list[tuple[float, list[tuple[float, float]]]] = []  # farads, pads on the net
    for other in b.chips.values():
        farads = _farads(b, other.ref)
        ends = [(other.ref, p) for p, _ in other.pins]
        if farads <= 0 or {b.net_of.get(e) for e in ends} != nets:
            continue
        end = next(e for e in ends if b.net_of.get(e) == b.net_of.get((chip.ref, pin)))
        found.append((farads, b.where(*end)))
    values = {"pin": pin, "ref": ref, "least": least, "within": within}
    if sum(c for c, _ in found) < least * 0.99:
        return [Finding("bypass_missing", "error", (chip.ref,), values)]
    spots = b.where(chip.ref, pin)
    for k in apart(spots):  # each supply pad of a microcontroller has its own
        reach = [(min(math.dist(spots[k], p) for p in pads), c) for c, pads in found]
        near = sum(c for far, c in reach if far <= within)
        if near < least * 0.99:
            enough = [far for far, c in reach if c >= least * 0.99]
            closest = min(enough or [max(far for far, _ in reach)])
            more = {"closest": closest, "near": near}
            return [Finding("bypass_far", "warning", (chip.ref,), {**values, **more})]
    return []


def _farads(b: _Board, ref: str) -> float:
    circuit = b.job.model.circuit or b.job.model.worst
    if circuit is None:
        return 0.0
    return sum(e.values[0] for e in circuit.elements if e.kind == "C" and e.owner == ref)


def _level(b: _Board, chip: PlacedChip, fact: Fact) -> list[Finding] | None:
    """Something other than a capacitor is on the net of the pin."""
    net = b.net_of.get((chip.ref, fact.pins[0]))
    members = dict(b.job.model.nets).get(net, ()) if net else ()
    others = {r for r, _ in members if r != chip.ref and _farads(b, r) <= 0}
    same = [p for r, p in members if r == chip.ref and p != fact.pins[0]]
    if others or same:
        return []
    return [Finding("floating", "error", (chip.ref,), {"pin": fact.pins[0]})]


def _pull(b: _Board, chip: PlacedChip, fact: Fact) -> list[Finding] | None:
    pin, ref = fact.pins
    low, high = fact.values
    net = b.net_of.get((chip.ref, pin))
    other = b.net_of.get((chip.ref, ref), ref)
    values = {"pin": pin, "ref": other, "low": low, "high": high}
    circuit = b.job.model.circuit or b.job.model.worst
    if net is None or circuit is None:
        return None
    found = [
        e.values[0]
        for e in circuit.elements
        if e.kind == "R" and e.owner != "board" and set(e.nodes) == {net, other}
    ]
    if not found:
        return [Finding("pull_missing", "error", (chip.ref,), values)]
    ohms = 1 / sum(1 / r for r in found)
    if not low * 0.99 <= ohms <= high * 1.01:
        return [Finding("pull_value", "error", (chip.ref,), {**values, "ohms": ohms})]
    return []


def _listens(b: _Board, chip: PlacedChip, fact: Fact) -> list[Finding] | None:
    """The pin is alone on its net, or a resistor holds it up."""
    pin, to = fact.pins
    net = b.net_of.get((chip.ref, pin))
    members = dict(b.job.model.nets).get(net, ()) if net else ()
    if all((ref, p) == (chip.ref, pin) for ref, p in members):
        return []
    circuit = b.job.model.circuit or b.job.model.worst
    if circuit is None:
        return None
    pulled = {net, b.net_of.get((chip.ref, to), to)}
    if any(e.kind == "R" and set(e.nodes) == pulled for e in circuit.elements):
        return []
    return [Finding("listens", "warning", (chip.ref,), {"pin": pin})]


def _nothing(b: _Board, chip: PlacedChip, fact: Fact) -> list[Finding] | None:
    # "heat" waits for the copper, "near" is seen with the board; the others ask for nothing.
    return []


_CHECKS = {
    "volts": _volts,
    "amps": _amps,
    "watts": _watts,
    "bypass": _bypass,
    "near": _nothing,
    "level": _level,
    "pull": _pull,
    "listens": _listens,
    "heat": _nothing,
    "can": _nothing,
    "mark": _nothing,
    "swing": _nothing,
    "piece": _nothing,
    "raised": _nothing,
}


# ---- the whole board ------------------------------------------------------------------------


def _single(b: _Board) -> list[Finding]:
    """Functions a pin cannot take, or that two pins of the same device take."""
    out = []
    device = {c.ref: c.device for c in b.job.model.chips}
    can: dict[tuple[str, str], set[str]] = defaultdict(set)
    for chip in b.job.model.chips:
        for fact in chip.facts:
            if fact.kind == "can":
                can[(chip.ref, fact.pins[0])].add(fact.pins[1])
    taken: dict[tuple[str, str], str] = {}
    for ref, pin, function in b.job.model.uses:
        known = can.get((ref, pin))
        values = {"pin": pin, "function": function}
        if (ref, pin) not in b.net_of:
            out.append(Finding("use_unconnected", "error", (ref,), values))
        elif known is None:
            out.append(Finding("use_unknown", "note", (ref,), values))
        elif function not in known:
            choice = ", ".join(sorted(known)) or "-"
            out.append(Finding("use_impossible", "error", (ref,), {**values, "choice": choice}))
        if "_" in function and (device[ref], function) in taken:
            other = taken[(device[ref], function)]
            out.append(Finding("use_twice", "error", (ref,), {**values, "other": other}))
        taken[(device[ref], function)] = pin
    return out


def _near(b: _Board) -> list[Finding]:
    """What should be close together, and is not."""
    out = []
    for n in b.job.model.near:
        far = min(math.dist(p, q) for p in b.where(*n.a) for q in b.where(*n.b))
        if far > n.most:
            values = {"pin": n.a[1], "other": n.b[0], "far": far, "most": n.most}
            out.append(Finding("near_far", "warning", (n.a[0],), values))
    return out


def _copper(b: _Board, copper: CopperReport) -> list[Finding]:
    """What the drawn copper loses and heats, and the junctions on top of it."""
    out = []
    for loss in copper.nets:
        if loss.volts > (most := b.job.drop(loss.net)):
            values = {"net": loss.net, "volts": loss.volts, "amps": loss.amps, "most": most}
            out.append(Finding("drop", "warning", (), values))
    if copper.islands:
        cut = ", ".join(copper.islands)
        out.append(Finding("island", "error", (), {"pins": cut, "count": len(copper.islands)}))
    values = {"heat": copper.hottest}
    if copper.hottest > b.job.review.hot:
        out.append(Finding("board_hot", "error", (), values))
    elif copper.hottest > b.job.review.warm:
        out.append(Finding("board_warm", "warning", (), values))
    for chip in b.job.model.chips:
        for fact in chip.facts:
            if fact.kind != "heat":
                continue
            theta, most = fact.values
            under = copper.parts.get(chip.ref, b.job.review.ambient)
            watts = b.job.lasting.watts.get(chip.ref, 0.0)
            heat = under + theta * max(watts, 0.0)
            numbers = {"heat": heat, "most": most, "watts": watts}
            if heat > most:
                out.append(Finding("junction_hot", "error", (chip.ref,), numbers))
            elif heat - b.job.review.ambient > 0.8 * (most - b.job.review.ambient):
                out.append(Finding("junction_warm", "warning", (chip.ref,), numbers))
    return out
