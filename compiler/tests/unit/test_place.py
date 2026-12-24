"""Automatic placement of the components of a board (ADR-026)."""

from __future__ import annotations

import math
from dataclasses import replace
from pathlib import Path

import numpy as np
import pytest

from ptahcad import diagnostics as diag
from ptahcad.api import check_source, orders, placed_source, placements
from ptahcad.electronics import tools
from ptahcad.pcb import make_board
from ptahcad.pcb.footprints import Pad, Spacing
from ptahcad.pcb.kicad_run import footprint_dirs
from ptahcad.pcb.make import BoardModel, inside
from ptahcad.pcb.place import place
from ptahcad.pcb.problem import Array, Flow, Problem, overlap
from ptahcad.pcb.search import KEPT, apply, search
from tests.support import compile_ok

# Two chips joined by a net, far apart and overlapping a third; a fixed part; a
# pad (fixed by default); a hole in the middle of the board.
SOURCE = """
import pcb.layout as pcb
import pcb.parts as pp

let r = pp.resistor_0402(value = "1k")
let chip = pcb.chip("Package_SO:SOIC-8_3.9x4.9mm_P1.27mm", [("A", "1"), ("NC", "2")],
    pp.package(3mm, 3mm, 1mm))
let ra = pcb.put(r, "R1", (-8mm, -4mm))
let rb = pcb.put(r, "R2", (8mm, 4mm), rotation = 90deg)
let uc = pcb.put(chip, "U1", (-8mm, -4mm))
let rk = pcb.put(r, "R3", (0mm, -4mm), fixed = true)
let pd = pcb.put(pp.pad(), "P1", (9mm, -4mm), side = "bottom")

board demo {
    outline = pcb.rectangle(20mm, 10mm)
    holes = [(0mm, 0mm, 1mm)]
    parts = [ra, rb, uc, rk, pd]
    nets = [pcb.net("N1", [pcb.pin(ra, "p1"), pcb.pin(rb, "p1"), pcb.pin(uc, "A")]),
            pcb.net("N2", [pcb.pin(ra, "p2"), pcb.pin(rk, "p1"), pcb.pin(pd, "p")]),
            pcb.net("N3", [pcb.pin(rb, "p2"), pcb.pin(rk, "p2")])]
}
"""


def _model(source: str = SOURCE) -> BoardModel:
    program = compile_ok(source).typed
    assert program is not None
    made = make_board(program, program.boards[0])
    assert made.model is not None
    return made.model


def test_placement_is_legal_shorter_and_keeps_fixed_parts() -> None:
    model = _model()
    result = place(model)
    assert result.before.overlaps >= 1
    assert result.legal
    assert result.after.wire_mm < result.before.wire_mm
    moves = {m.ref: m for m in result.moves}
    for ref in ("R3", "P1"):
        assert moves[ref].fixed
        assert moves[ref].after == moves[ref].before
    hole = (-1.0, -1.0, 1.0, 1.0)
    for m in result.moves:
        rect = m.after_rect
        assert rect is not None
        corners = [(x, y) for x in (rect[0], rect[2]) for y in (rect[1], rect[3])]
        assert all(inside(model.outline, x, y) for x, y in corners)
        assert overlap(rect, hole, 0.0) == 0


def test_placement_is_deterministic() -> None:
    model = _model()
    assert place(model, seed=3) == place(model, seed=3)


def test_a_little_heat_keeps_the_arrangement() -> None:
    model = _model(SOURCE.replace("(-8mm, -4mm))\nlet rk", "(3mm, -3mm))\nlet rk"))
    cold, hot = (place(model, starts=8, tries=300, heat=h) for h in (0.0, 1.0))
    far = [max(math.dist(m.before[:2], m.after[:2]) for m in p.moves) for p in (cold, hot)]
    assert cold.legal
    assert far[0] < far[1]
    assert cold.after.wire_mm < cold.before.wire_mm


def test_without_effort_the_board_is_judged_as_it_is() -> None:
    """Nothing moves, not even two parts that touch: how good is the board that I have?"""
    messy = _model(CHOICES.replace(", fixed = true)", ")"))
    placed = place(messy, effort=0)
    assert [m.after for m in placed.moves] == [m.before for m in placed.moves]
    assert [m.after for m in placed.moves] == [(c.x, c.y, c.rotation) for c in messy.chips]
    assert (placed.after, placed.links_after) == (placed.before, placed.links_before)
    assert all(c.before == c.after for c in placed.pins)


def test_a_search_says_when_the_present_board_is_better() -> None:
    found = placements(check_source(SOURCE))
    assert found.report()["boards"][0]["better"]  # two parts did touch
    assert found.source is not None
    settled = _model(found.source)
    worse = place(settled, tries=1, starts=1)
    assert worse.after.wire_mm > worse.before.wire_mm
    assert not worse.better
    assert not place(settled, effort=0).better  # as good as itself


def test_more_effort_is_more_tries(monkeypatch: pytest.MonkeyPatch) -> None:
    tries: list[int] = []

    def nothing(problem: Problem, count: int, seeds: range, _heat: float) -> list[Array]:
        tries.append(count)
        places = [v for p in problem.parts for v in (p.cx, p.cy, p.turns)]
        return [np.array(places + [KEPT] * len(problem.options)) for _ in seeds]

    monkeypatch.setattr("ptahcad.pcb.place.search", nothing)
    still = place(_model(CHOICES.replace(", fixed = true)", ")")))
    assert still.before == still.after
    place(_model(CHOICES.replace(", fixed = true)", ")")), effort=2.5)
    assert tries[1] == 2.5 * tries[0]


def test_placements_write_back_into_the_program() -> None:
    report = placements(check_source(SOURCE)).report()
    assert report["ok"], report["diagnostics"]
    text = report["source"]
    assert text != SOURCE
    assert 'pcb.put(r, "R3", (0mm, -4mm), fixed = true)' in text
    (board,) = report["boards"]
    after = {p["ref"]: p["after"] for p in board["parts"]}
    again = _model(text)
    for chip in again.chips:
        assert abs(chip.x - after[chip.ref]["x_mm"]) < 1e-6
        assert abs(chip.y - after[chip.ref]["y_mm"]) < 1e-6
        assert abs(chip.rotation - after[chip.ref]["rotation_deg"] % 360) < 1e-6


def test_placed_source_edits_positions_and_rotations() -> None:
    source = (
        'let a = pcb.put(r, "A", (1mm, 2mm))\n'
        'let b = pcb.put(r, "B", (1mm, 2mm), rotation = 90deg)\n'
        'let c = pcb.put(r, "C", at = (1mm, 2mm))\n'
    )
    moves = {"A": (0.5, -1.25, 90.0), "B": (0.0, 0.0, 0.0), "C": (2.0, 3.0, 0.0), "Z": (0, 0, 0)}
    text, skipped = placed_source(source, moves)
    assert text.splitlines() == [
        'let a = pcb.put(r, "A", (0.5mm, -1.25mm), rotation = 90deg)',
        'let b = pcb.put(r, "B", (0mm, 0mm), rotation = 0deg)',
        'let c = pcb.put(r, "C", at = (2mm, 3mm))',
    ]
    assert skipped == ["Z"]


def test_placed_source_leaves_bad_programs_alone() -> None:
    assert placed_source("let = (", {"A": (0, 0, 0)}) == ("let = (", ["A"])


def test_parts_built_by_functions_are_reported_not_written() -> None:
    source = SOURCE.replace(
        'let ra = pcb.put(r, "R1", (-8mm, -4mm))',
        'fn at(x: Length) = pcb.put(pp.resistor_0402(), "R1", (x, -4mm))\nlet ra = at(-8mm)',
    )
    report = placements(check_source(source)).report()
    found = [d["code"] for d in report["diagnostics"]]
    assert "W_PCB_PLACEMENT_NOT_WRITTEN" in found
    assert '"R1", (x, -4mm))' in report["source"]


def test_placements_name_an_unknown_board() -> None:
    result = placements(check_source(SOURCE), board="nope")
    assert not result.ok
    assert result.diagnostics[-1].code == "E_UNKNOWN_BOARD"
    assert diag.has_errors(result.diagnostics)


# A microcontroller between two connectors: its pins are in the order that crosses the most.
CHOICES = """
import pcb.layout as pcb
import pcb.parts as pp
import pcb.datasheet as d

let chip = pcb.chip("Package_SO:SOIC-8_3.9x4.9mm_P1.27mm",
    [("P1", "1"), ("P2", "2"), ("P3", "3"), ("P4", "4"),
     ("NC5", "5"), ("NC6", "6"), ("NC7", "7"), ("NC8", "8")],
    pp.package(3.9mm, 4.9mm, 1mm),
    facts = concat([d.can(p, "GPIO") for p in ["P1", "P2", "P3", "P4"]],
        [d.can("P1", "TIM1_CH1"), d.can("P2", "TIM1_CH1"),
         d.can("P3", "TIM1_CH2"), d.can("P4", "TIM2_CH1")]))
let plug = pcb.chip("Connector_PinHeader_2.54mm:PinHeader_1x04_P2.54mm_Vertical",
    [("A", "1"), ("B", "2"), ("C", "3")], pp.package(2.5mm, 10mm, 3mm))
let u1 = pcb.put(chip, "U1", (0mm, 0mm), fixed = true)
let j1 = pcb.put(plug, "J1", (-8mm, 4mm), fixed = true)
let brain = [("LEFT", "P4", "TIM2_CH1"), ("RIGHT", "P3", "TIM1_CH2"), ("LIGHT", "P1", "GPIO")]
fn contact(net: Text) -> Text = if net == "LEFT" then "A" else (if net == "RIGHT" then "B" else "C")

board demo {
    outline = pcb.rectangle(24mm, 14mm)
    parts = [u1, j1]
    nets = [pcb.net(b[0], [pcb.pin(u1, b[1]), pcb.pin(j1, contact(b[0]))]) for b in brain]
    uses = [("U1", b[1], b[2]) for b in brain]
    choices = [(["LEFT", "RIGHT"], "TIM[12]_CH[1-4]"), (["LIGHT"], "GPIO")]
}
"""


def test_nets_take_the_pins_that_cross_the_least() -> None:
    """Each net keeps a pin that can do its work, no timer channel serves twice, and the
    program is written again with the pins found."""
    if not footprint_dirs():  # without pads, every pin sits at its body's centre
        pytest.skip("KiCad's footprint libraries are not installed")
    report = placements(check_source(CHOICES)).report()
    assert report["ok"], report["diagnostics"]
    (board,) = report["boards"]
    assert board["before"]["crossings"] == 3
    assert board["after"]["crossings"] == 0
    pins = {p["net"]: (p["after"], p["function"]) for p in board["pins"]}
    assert len({p for p, _ in pins.values()}) == 3
    for net, (pin, function) in pins.items():
        assert f'("{net}", "{pin}", "{function}")' in report["source"]
    assert pins["LIGHT"][1] == "GPIO"
    assert {pins["LEFT"][1], pins["RIGHT"][1]} <= {"TIM1_CH1", "TIM1_CH2", "TIM2_CH1"}
    assert pins["LEFT"][1] != pins["RIGHT"][1]
    again = check_source(report["source"])
    assert again.ok
    assert placements(again).report()["boards"][0]["before"]["crossings"] == 0


# A module on two sockets: one device, whose pins are on both. Every net starts on the wrong side.
MODULE = """
import pcb.layout as pcb
import pcb.parts as pp
import pcb.datasheet as d
import pcb.circuit as e

fn socket(pins: List[Text]) = pcb.chip("Connector_X:Socket_1x03_P2.54mm_Vertical",
    concat([(pins[i], pins[i]) for i in range(2)], [("GND", "3")]), pp.package(2.5mm, 7mm, 8mm),
    facts = concat([d.piece("MODULE")], [d.can(p, "GPIO") for p in pins],
                   [d.can(p, "SPI0_RX") for p in pins]))
let plug = pcb.chip("Connector_X:Plug_1x02_P2.54mm_Vertical", [("A", "1"), ("GND", "2")],
    pp.package(2.5mm, 5mm, 3mm))
let left = pcb.put(socket(["P1", "P2"]), "J1", (-5mm, 0mm), fixed = true)
let right = pcb.put(socket(["P3", "P4"]), "J2", (5mm, 0mm), fixed = true)
let west = pcb.put(plug, "J3", (-10mm, 0mm), fixed = true)
let east = pcb.put(plug, "J4", (10mm, 0mm), fixed = true)
let brain = [("WEST", "P3", "SPI0_RX"), ("EAST", "P1", "GPIO")]

board demo {
    outline = pcb.rectangle(26mm, 12mm)
    parts = [left, right, west, east]
    nets = [pcb.net("WEST", [("MODULE", brain[0][1]), pcb.pin(west, "A")]),
            pcb.net("EAST", [("MODULE", brain[1][1]), pcb.pin(east, "A")]),
            pcb.net("GND", [("MODULE", "GND"), pcb.pin(west, "GND"), pcb.pin(east, "GND")])]
    circuit = [e.voltage("MODULE.P1", "GND", 3V), e.resistor("EAST", "J4.GND", 1kohm)]
    uses = [("MODULE", b[1], b[2]) for b in brain]
    choices = [(["WEST"], "SPI0_RX"), (["EAST"], "GPIO")]
}
"""


def test_a_device_may_have_its_pins_on_several_parts() -> None:
    """Nets, uses and circuits name the device; the placer moves a net from one part to the
    other, and the program is written again with the pin alone."""
    result = check_source(MODULE)
    assert result.ok, result.diagnostics
    model = _model(MODULE)
    nets = dict(model.nets)
    assert nets["WEST"] == (("J2", "P3"), ("J3", "A"))
    assert nets["GND"][:2] == (("J1", "GND"), ("J2", "GND"))  # on every piece that has it
    assert model.uses == (("J2", "P3", "SPI0_RX"), ("J1", "P1", "GPIO"))
    assert model.circuit is not None
    assert model.circuit.elements[0].nodes == ("EAST", "GND")
    assert model.circuit.elements[0].pins == ("J1.P1", None)
    assert {c.ref: c.device for c in model.chips}["J2"] == "MODULE"
    report = placements(result).report()
    (board,) = report["boards"]
    pins = {p["net"]: p for p in board["pins"]}
    assert pins["WEST"]["ref"] == "J1"
    assert pins["EAST"]["ref"] == "J2"
    assert board["after"]["wire_mm"] < board["before"]["wire_mm"]
    assert f'("WEST", "{pins["WEST"]["after"]}", "SPI0_RX")' in report["source"]
    again = _model(report["source"])
    assert dict(again.nets)["WEST"][0] == ("J1", pins["WEST"]["after"])


def test_a_net_ends_on_the_pin_it_was_given() -> None:
    problem = Problem(_model(MODULE), 0.25, {})
    west = problem.names.index("WEST")
    left, right = problem.index["J1"], problem.index["J2"]
    assert right in [i for i, _ in problem.terminals[west]]
    here = next(o for o in problem.options[west] if o.part == left)
    problem.give(west, here)
    assert problem.given[west] == here
    assert (left, here.pad) in problem.terminals[west]
    assert right not in [i for i, _ in problem.terminals[west]]
    assert "J1" in next(k.ends for k in problem.links() if k.net == "WEST")


def test_a_device_does_not_have_the_name_of_a_part() -> None:
    found = check_source(MODULE.replace('d.piece("MODULE")', 'd.piece("J4")')).diagnostics
    assert "E_PCB_DUPLICATE" in [d.code for d in found]
    lost = check_source(MODULE.replace('("MODULE", "GND")', '("MODULE", "P9")')).diagnostics
    assert "E_PCB_UNKNOWN_PIN" in [d.code for d in lost]


def test_a_pin_that_cannot_do_the_work_is_replaced() -> None:
    wrong = CHOICES.replace('("LEFT", "P4", "TIM2_CH1")', '("LEFT", "P2", "GPIO")')
    (board,) = placements(check_source(wrong)).report()["boards"]
    (left,) = [p for p in board["pins"] if p["net"] == "LEFT"]
    assert left["function"].startswith("TIM")


def test_pins_that_the_program_computes_are_reported() -> None:
    hidden = CHOICES.replace('("LEFT", "P4", "TIM2_CH1")', '("LEFT", "P" + "4", "TIM2_CH1")')
    report = placements(check_source(hidden)).report()
    assert "W_PCB_PLACEMENT_NOT_WRITTEN" in [d["code"] for d in report["diagnostics"]]


def test_choices_that_mean_nothing_are_refused() -> None:
    for old, new, words in (
        ('(["LIGHT"], "GPIO")', '(["DARK"], "GPIO")', "names no net of the board: DARK"),
        ('(["LIGHT"], "GPIO")', '(["LIGHT"], "GPIO(")', "GPIO("),
        (
            '(["LEFT", "RIGHT"], "TIM[12]_CH[1-4]"), (["LIGHT"], "GPIO")',
            '"LIGHT"',
            "a choice is (nets, function)",
        ),
    ):
        found = check_source(CHOICES.replace(old, new)).diagnostics
        assert any(words in d.message for d in found), (new, [d.message for d in found])


def test_each_supply_pin_gets_its_own_capacitor() -> None:
    """The pads side by side of a power switch share one; the smallest that is enough goes to
    each pin, and no pin is served twice before all are served once."""
    source = """
import pcb.layout as pcb
import pcb.parts as pp
import pcb.circuit as e
import pcb.datasheet as d

let fuse = pcb.chip("Package_SO:SOIC-8_3.9x4.9mm_P1.27mm",
    [("IN", "1,2,3"), ("GND", "4"), ("NC5", "5"), ("NC6", "6"), ("NC7", "7"), ("NC8", "8")],
    pp.package(3.9mm, 4.9mm, 1mm), facts = [d.bypass("IN", "GND", 1uF, 5mm)])
let u1 = pcb.put(fuse, "U1", (-20mm, 0mm), fixed = true)
let u2 = pcb.put(fuse, "U2", (20mm, 0mm), fixed = true)
let small = pcb.put(pp.capacitor_0402(c = 100nF), "C1", (0mm, 6mm))
let good = pcb.put(pp.capacitor_0805(c = 1uF), "C2", (-1mm, 0mm))
let big = pcb.put(pp.capacitor_0805(c = 10uF), "C3", (0mm, -6mm))
let r1k = pp.resistor_0402(r = 1kohm)
let extra = [pcb.put(r1k, "R" + n, (0mm, 9mm)) for n in ["1", "2", "3", "4"]]
let all = concat([small, good, big], extra)
fn joined(name: Text, chips, pin: Text, others, end: Text) =
    pcb.net(name, concat([pcb.pin(u, pin) for u in chips], [pcb.pin(p, end) for p in others]))
board demo {
    outline = pcb.rectangle(60mm, 24mm)
    parts = concat([u1, u2], all)
    nets = [joined("VIN", [u1, u2], "IN", all, "p1"), joined("GND", [u1, u2], "GND", all, "p2")]
    circuit = [e.voltage("VIN", "GND", 5V)]
    simulate = e.transient(stop = 1ms, step = 100us)
}
"""
    (board,) = placements(check_source(source)).report()["boards"]
    x = {p["ref"]: p["after"]["x_mm"] for p in board["parts"]}
    assert sorted((round(x["C2"] / 20), round(x["C3"] / 20))) == [-1, 1]


def test_a_part_does_not_sit_on_the_pins_of_the_other_side() -> None:
    """The pads of a connector go through the board: what is below stays clear of them."""
    source = """
import pcb.layout as pcb
import pcb.parts as pp
import pcb.chips as chips

let j1 = pcb.put(chips.servo_pins(), "J1", (0mm, 2.54mm), fixed = true)
let below = pcb.put(pp.capacitor_0805(), "C1", (0.5mm, 0mm), side = "bottom")
board demo {
    outline = pcb.rectangle(20mm, 16mm)
    parts = [j1, below]
    nets = [pcb.net("V", [pcb.pin(j1, "V"), pcb.pin(below, "p1")]),
            pcb.net("GND", [pcb.pin(j1, "GND"), pcb.pin(below, "p2")])]
}
"""
    model = _model(source)
    hole = Pad("2", 0.0, 0.0, 1.7, 1.7, 0.0, True)
    pads = {"J1": tuple(replace(hole, number=str(k), y=2.54 * (2 - k)) for k in (1, 2, 3))}
    result = place(model, pads=pads)
    assert result.before.overlaps == 1
    assert result.legal
    (below,) = [m.after_rect for m in result.moves if m.ref == "C1"]
    assert below is not None
    assert overlap(below, (-0.85, -3.39, 0.85, 3.39), 0.2) == 0


def test_room_is_left_for_what_is_printed() -> None:
    model = _model(CHOICES.replace("(0mm, 0mm), fixed = true)", "(-3mm, 4mm))"))
    sign = (-6.5, 2.0, -5.0, 6.0)  # in front of the connector, where the chip would go
    result = place(model, kept=(("top", sign), ("bottom", (-12.0, -7.0, 12.0, 7.0))))
    assert result.legal
    (chip,) = [m.after_rect for m in result.moves if m.ref == "U1"]
    assert chip is not None
    assert overlap(chip, sign, 0.0) == 0


# A supply that joins seven parts, and a chip that asks for its capacitor within 3 mm.
SUPPLIES = """
import pcb.layout as pcb
import pcb.parts as pp
import pcb.circuit as e
import pcb.datasheet as d

let chip = pcb.chip("Package_SO:SOIC-8_3.9x4.9mm_P1.27mm", [("VDD", "1"), ("GND", "2")],
    pp.package(3.9mm, 4.9mm, 1mm), facts = [d.bypass("VDD", "GND", 100nF, 3mm)])
let u1 = pcb.put(chip, "U1", (-20mm, 0mm), fixed = true)
let j1 = pcb.put(chip, "J1", (20mm, 0mm), fixed = true)
let caps = [pcb.put(pp.capacitor_0402(c = 100nF), "C" + q[0], (q[1], 6mm))
            for q in [("1", 0mm), ("2", 4mm), ("3", 8mm), ("4", 12mm), ("5", 16mm)]]
let all = concat([u1, j1], caps)
let supplies = [("VCC", "VDD", "p1"), ("GND", "GND", "p2")]
fn on(parts, pin: Text) = [pcb.pin(p, pin) for p in parts]
board demo {
    outline = pcb.rectangle(60mm, 24mm)
    layers = 2
    parts = all
    nets = [pcb.net(s[0], concat(on([u1, j1], s[1]), on(caps, s[2]))) for s in supplies]
    circuit = [e.voltage("VCC", "GND", 5V)]
}
"""


def test_each_two_kinds_of_parts_keep_the_room_that_the_machines_ask() -> None:
    model = _model()

    def close(spacing: Spacing) -> bool:
        """Whether a resistor is nearer than 0.9 mm to the chip."""
        done = place(model, spacing=spacing)
        assert done.legal
        rects = {m.ref: m.after_rect for m in done.moves}
        chip = rects["U1"]
        assert chip is not None
        return any(
            overlap(chip, rect, 0.9 - 1e-6) > 0
            for ref, rect in rects.items()
            if ref in {"R1", "R2"} and rect is not None
        )

    assert close(())  # short wires bring them together
    assert close((("_0402_", "_0402_", 0.9),))
    assert not close((("_0402_", "^SOIC-", 0.9),))


def test_a_supply_is_drawn_when_it_has_no_layer() -> None:
    two = place(_model(SUPPLIES), tries=1)
    assert {link.net for link in two.links_before} == {"VCC"}  # the ground has the back
    four = place(_model(SUPPLIES.replace("layers = 2", "layers = 4")), tries=1)
    assert four.links_before == ()


def test_a_capacitor_stays_within_the_reach_of_its_chip() -> None:
    result = place(_model(SUPPLIES), tries=20_000, starts=1)
    at = {m.ref: m.after for m in result.moves}
    near = [math.dist(at[r][:2], at["U1"][:2]) for r in at if r.startswith("C")]
    assert result.legal
    assert min(near) < 3 + 3.5  # from the middle of the body, half as wide as it is long


def test_the_way_of_a_current_is_made_short() -> None:
    """A capacitor that carries a current leaves the others to stand between two chips."""
    model = _model(SUPPLIES)
    way = Flow("VCC", 5.0, (("C3", "p1"), ("U1", "VDD")))
    result = place(model, tries=20_000, starts=1, flows=(way,))
    at = {m.ref: m.after for m in result.moves}
    far = {r: math.dist(at[r][:2], at["U1"][:2]) for r in at if r.startswith("C")}
    assert min(far, key=lambda r: far[r]) == "C3"
    assert result.after.copper_mm2 < result.before.copper_mm2
    assert result.after.to_json()["copper_mm2"] == round(result.after.copper_mm2, 1)


def test_another_seed_makes_other_runs() -> None:
    model = _model()
    first, second = (place(model, seed=s, tries=500, starts=2) for s in (1, 2))
    alone = [place(model, seed=s, tries=500, starts=1) for s in (1, 2, 3, 4)]
    assert first.moves in [a.moves for a in alone[:2]]
    assert second.moves in [a.moves for a in alone[2:]]


def test_the_first_program_keeps_its_pins() -> None:
    """A net leaves the pin that the chip listens to at its start, when it has another one."""
    listens = CHOICES.replace(
        'd.can("P4", "TIM2_CH1")]', 'd.can("P4", "TIM2_CH1"), d.listens("P4", "P1")]'
    )
    (board,) = placements(check_source(listens)).report()["boards"]
    assert "P4" not in [p["after"] for p in board["pins"]]
    only = listens.replace(
        '(["LEFT", "RIGHT"], "TIM[12]_CH[1-4]")',
        '(["LEFT"], "TIM2_CH1"), (["RIGHT"], "TIM1_CH2")',
    )
    (board,) = placements(check_source(only)).report()["boards"]
    assert ("LEFT", "P4") in [(p["net"], p["after"]) for p in board["pins"]]


def test_what_must_stay_close_is_brought_together() -> None:
    """R2 may go anywhere along its connections: only `near` keeps it by R3, which is fixed."""
    near = 'near = [(pcb.pin(rk, "p1"), pcb.pin(rb, "p1"), 3mm)]\n    parts = [ra'
    free, tied = _model(SOURCE), _model(SOURCE.replace("parts = [ra", near))
    assert [(n.a, n.b, n.most) for n in tied.near] == [(("R3", "p1"), ("R2", "p1"), 3.0)]

    def apart(model: BoardModel) -> float:
        problem = Problem(model, 0.25, {})
        apply(problem, search(problem, 50_000, [1])[0])
        a, b = (problem.parts[problem.index[ref]] for ref in ("R2", "R3"))
        return math.dist((a.cx, a.cy), (b.cx, b.cy))

    assert apart(tied) <= 3.0
    assert Problem(free, 0.25, {}).pairs == []
    assert len(Problem(tied, 0.25, {}).pairs) == 1


def test_no_part_goes_under_the_head_of_a_screw() -> None:
    hole = "holes = [(0mm, 0mm, 1mm)]"
    wide = _model(SOURCE.replace(hole, f"{hole}\n    heads = 2.5mm"))
    assert Problem(_model(SOURCE), 0.25, {}).obstacles == [("both", 0.25, (-1.0, -1.0, 1.0, 1.0))]
    assert Problem(wide, 0.25, {}).obstacles == [("both", 0.0, (-2.5, -2.5, 2.5, 2.5))]


def test_missing_libraries_are_named(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(tools, "find_spec", lambda name: None if name == "wasmtime" else name)
    checked = check_source(MODULE)
    for done in (placements(checked), orders(checked, tmp_path)):
        (said,) = [d for d in done.diagnostics if d.code == "E_ELECTRONICS_TOOL"]
        assert "wasmtime" in said.message
        assert said.hint is not None
        assert "--extra pcb" in said.hint
