"""The bridge to the placer in Rust (ADR-036): what it reads is what the compiler sees."""

from __future__ import annotations

from pathlib import Path

import pytest
from wasmtime import Instance, Store

from ptahcad.pcb import make_board
from ptahcad.pcb.footprints import Pad
from ptahcad.pcb.make import BoardModel
from ptahcad.pcb.problem import Flow, Problem
from ptahcad.pcb.search import COPPER_WEIGHT, CROSSING_WEIGHT, _module, apply, search, terms
from tests.support import compile_ok

SOURCES = Path(__file__).parents[3] / "placer"

# A chip and two connectors, one of them on the back; the chip may take its pins in any order.
SOURCE = """
import pcb.layout as pcb
import pcb.parts as pp
import pcb.datasheet as d

fn numbered(names: List[Text]) = [(n, n) for n in names]
let plug = pcb.chip("Connector_X:Plug_1x04_P2.54mm_Vertical", numbered(["1", "2", "3", "4"]),
    pp.package(2.5mm, 10mm, 3mm))
let chip = pcb.chip("Package_SO:SOIC-8_3.9x4.9mm_P1.27mm",
    numbered(["1", "2", "3", "4", "5", "6", "7", "8"]), pp.package(3.9mm, 4.9mm, 1mm),
    facts = concat([d.can(n, "GPIO") for n in ["1", "2", "3", "4", "5", "6"]],
        [d.bypass("7", "8", 100nF, 4mm)]))
let u1 = pcb.put(chip, "U1", (1mm, 2mm), rotation = 30deg)
let j1 = pcb.put(plug, "J1", (-9mm, 0mm), fixed = true)
let j2 = pcb.put(plug, "J2", (9mm, 0mm), side = "bottom", fixed = true)
let c1 = pcb.put(pp.capacitor_0805(), "C1", (0mm, -4mm))
let brain = [("A", "1", "GPIO"), ("B", "2", "GPIO"), ("C", "3", "GPIO"), ("D", "4", "GPIO")]
let ends = [(j1, "1"), (j2, "4"), (j1, "3"), (j2, "2")]

board demo {
    outline = pcb.rectangle(26mm, 14mm)
    holes = [(5mm, 5mm, 1mm)]
    parts = [u1, j1, j2, c1]
    nets = concat(
        [pcb.net(brain[i][0], [pcb.pin(u1, brain[i][1]), pcb.pin(ends[i][0], ends[i][1])])
         for i in range(4)],
        [pcb.net("V", [pcb.pin(u1, "7"), pcb.pin(c1, "p1"), pcb.pin(j1, "2")]),
         pcb.net("GND", [pcb.pin(u1, "8"), pcb.pin(c1, "p2"), pcb.pin(j1, "4"), pcb.pin(j2, "1")])])
    uses = [("U1", b[1], b[2]) for b in brain]
    choices = [([b[0] for b in brain], "GPIO")]
}
"""


def _model() -> BoardModel:
    program = compile_ok(SOURCE).typed
    assert program is not None
    made = make_board(program, program.boards[0])
    assert made.model is not None
    return made.model


def _problem(model: BoardModel) -> Problem:
    rows = {"U1": 1.27, "J1": 2.54, "J2": 2.54}
    pads = {
        c.ref: tuple(
            Pad(n, c.x + (k // 4) * 4, c.y + (k % 4) * rows[c.ref], 1, 1, 0, c.ref != "U1")
            for k, (n, _) in enumerate(c.pins)
        )
        for c in model.chips
        if c.ref in rows
    }
    way = Flow("V", 2.0, (("J1", "2"), ("U1", "7")))
    return Problem(model, 0.25, pads, kept=(("top", (-3.0, 3.0, 0.0, 6.0)),), flows=(way,))


def test_the_binary_is_built_from_the_sources() -> None:
    """After a change in placer/, `make build` there hands the new binary to the compiler."""
    if not SOURCES.is_dir():  # pragma: no cover - the compiler alone, without its placer
        pytest.skip("the sources of the placer are not here")
    files = sorted((SOURCES / "src").iterdir())
    files += [SOURCES / f for f in (".cargo/config.toml", "Cargo.toml", "build.rs")]
    total = 0xCBF29CE484222325
    for byte in b"".join(f.read_bytes() for f in files):
        total = (total ^ byte) * 0x100000001B3 % 2**64
    engine, module = _module()
    store = Store(engine)
    built: int = Instance(store, module, []).exports(store)["sources"](store)  # type: ignore[operator]
    assert built % 2**64 == total


def test_both_sides_count_the_same() -> None:
    """At the start and once placed: the connections, what they cross, the copper."""
    model = _model()
    first = _problem(model)
    found = []
    for answer in search(first, 200_000, [1, 2, 3]):
        best = _problem(model)
        apply(best, answer)
        found.append(best)
    for problem in (first, *found):
        score, (wire, crossings, copper, _) = problem.score(), terms(problem)
        assert score.wire_mm == pytest.approx(wire)
        assert score.crossings == crossings
        assert score.copper_mm2 == pytest.approx(copper)
    for best in found:
        assert best.score().crossings < first.score().crossings
        assert best.score().overlaps == best.score().outside == 0
    # Three runs that start from three draws end on the same board, or on one worth the same.
    costs = [w + CROSSING_WEIGHT * x + COPPER_WEIGHT * c + b for w, x, c, b in map(terms, found)]
    assert max(costs) - min(costs) < 1.0
