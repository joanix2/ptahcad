"""The electronics chain (ADR-033), without any outside program: rules of the house, currents
of the pins, review by the datasheets, words, stock of the parts, files read back."""

from __future__ import annotations

import json
import math
from dataclasses import replace
from datetime import date
from typing import Any

import numpy as np
import pytest

from ptahcad.circuit import CircuitError
from ptahcad.electronics import stock
from ptahcad.electronics.fabfiles import count_holes, read_gerber
from ptahcad.electronics.findings import Finding
from ptahcad.electronics.guide import Page, guide
from ptahcad.electronics.job import Job, job_of
from ptahcad.electronics.legend import Name, names, reserved, shortened, unsaid
from ptahcad.electronics.picture import callouts, face
from ptahcad.electronics.pour import needed_widths, pad_currents
from ptahcad.electronics.raster import Grid, clear, distance, joined, outlines, wide
from ptahcad.electronics.review import Review, review
from ptahcad.electronics.rules import (
    RuleError,
    current_for,
    layers_of,
    via_current,
    width_for,
    width_for_drop,
)
from ptahcad.electronics.words import LANGUAGES, Words, number
from ptahcad.pcb.footprints import Pad, room_between
from ptahcad.pcb.make import BoardModel, Fact, make_board
from tests.support import compile_ok

HEAD = """
import pcb.layout as pcb
import pcb.parts as pp
import pcb.circuit as e
import pcb.datasheet as d
import pcb.fab as fab
import pcb.review as review

let outline = pcb.rectangle(20mm, 12mm)
"""
# A 5 V source on a connector, a chip that takes 100 mA, its capacitor.
SUPPLY = """
let j1 = pcb.put(pcb.chip("Connector_X:Two_1x02_P2.54mm_Vertical", [("V", "1"), ("GND", "2")],
    pp.package(5mm, 2.5mm, 5mm), value = "IN", lcsc = "C1", rating = 2A), "J1", (-7mm, 0mm))
let u1 = pcb.put(pcb.chip("Package_SO:SOIC-8_3.9x4.9mm_P1.27mm",
    [("VDD", "1"), ("GND", "2"), ("EN", "3"), ("IO", "4")], pp.package(5mm, 6mm, 1.5mm),
    value = "LOAD", lcsc = "C2", model = e.load("VDD", "GND", AMPS), facts = FACTS),
    "U1", (4mm, 0mm))
let c1 = pcb.put(pp.capacitor_0402("100n", lcsc = "C3", c = 100nF, hold = 16V), "C1",
    (CX, 3.4mm))
"""
BOARD = """
board b {
    outline = outline
    thickness = 1.6mm
    layers = 2
    parts = [j1, u1, c1 EXTRA]
    nets = [pcb.net("VCC", [pcb.pin(j1, "V"), pcb.pin(u1, "VDD"), pcb.pin(c1, "p1") MORE]),
            pcb.net("GND", [pcb.pin(j1, "GND"), pcb.pin(u1, "GND"), pcb.pin(c1, "p2")]) NETS]
    circuit = [e.voltage("J1.V", "J1.GND", VOLTS)]
    fab = fab.jlcpcb(2)
    review = review.careful()
    USES
}
"""
FACTS = 'd.supply("VDD", "GND", 3V, 5.5V)'


def source(facts: str = FACTS, **changes: str) -> str:
    values = {
        "AMPS": "100mA",
        "CX": "4mm",
        "VOLTS": "5V",
        "EXTRA": "",
        "MORE": "",
        "NETS": "",
        "USES": "",
        **changes,
    }
    text = HEAD + values.pop("LETS", "") + SUPPLY + BOARD
    text = text.replace("facts = FACTS", f"facts = {facts}")
    for name, value in values.items():
        text = text.replace(name, value)
    return text


def model(text: str) -> BoardModel:
    result = compile_ok(text)
    assert result.typed is not None
    made = make_board(result.typed, result.typed.boards[0], {})
    assert made.model is not None, [d.message for d in made.diagnostics]
    return made.model


def pads_of(m: BoardModel) -> dict[str, tuple[Pad, ...]]:
    """Every pad at the centre of its part: enough to measure distances between parts."""
    return {
        c.ref: tuple(Pad(p, c.x, c.y, 1.0, 1.0, 0.0, False) for _, pads in c.pins for p in pads)
        for c in m.chips
    }


def reviewed(text: str) -> Review:
    m = model(text)
    return review(job_of(m), pads_of(m))


def found(text: str) -> dict[str, str]:
    return {f.code: f.level for f in reviewed(text).findings}


# ---- physics of the copper --------------------------------------------------------------------


def test_width_and_current_are_inverse() -> None:
    for amps in (0.1, 1.0, 7.7):
        for inside in (False, True):
            width = width_for(amps, 0.035, 20.0, inside)
            assert current_for(width, 0.035, 20.0, inside) == pytest.approx(amps)
    # IPC-2221, outside layer of 35 µm, 10 K: 1 A asks for about 0.3 mm.
    assert width_for(1.0, 0.035, 10.0) == pytest.approx(0.30, abs=0.02)
    assert width_for(0.0, 0.035, 10.0) == 0.0


def test_width_for_a_voltage() -> None:
    # 1 A along 100 mm of a track of 1 mm x 35 µm: 49 mohm at 20 °C, 59 mohm when warm.
    width = width_for_drop(1.0, 100.0, 0.035, 0.059)
    assert width == pytest.approx(1.0, abs=0.02)
    assert width_for_drop(1.0, 100.0, 0.035, math.inf) == 0.0


def test_a_via_carries_about_an_ampere() -> None:
    assert 0.8 < via_current(0.3, 0.018, 15.0) < 2.0


def test_layers_by_count() -> None:
    assert layers_of(2).signal == ("F.Cu", "B.Cu")
    four = layers_of(4)
    assert (four.ground, four.power, four.signal) == (("In1.Cu",), ("In2.Cu",), ("F.Cu", "B.Cu"))
    six = layers_of(6)
    assert six.ground == ("In1.Cu", "In4.Cu")
    assert set(six.signal).isdisjoint(six.ground)


# ---- pixels ------------------------------------------------------------------------------------


def test_masks() -> None:
    grid = Grid(0.0, 0.0, 0.1, (100, 100))
    square = grid.empty()
    grid.polygon(square, [(2, 2), (6, 2), (6, 6), (2, 6)])
    assert square.sum() * 0.01 == pytest.approx(16.0, abs=0.9)
    far = clear(square, 0.1, 1.0)
    assert not far[grid.index(6.9, 4)]
    assert far[grid.index(7.3, 4)]
    disc = grid.empty()
    grid.disc(disc, 5.0, 5.0, 2.0)
    assert disc.sum() * 0.01 == pytest.approx(math.pi * 4, rel=0.03)
    assert distance(grid.empty(), 0.1).min() == np.inf


def test_a_thin_neck_is_dropped() -> None:
    grid = Grid(0.0, 0.0, 0.1, (60, 120))
    mask = grid.empty()
    grid.polygon(mask, [(1, 1), (4, 1), (4, 5), (1, 5)])
    grid.polygon(mask, [(4, 2.9), (7, 2.9), (7, 3.1), (4, 3.1)])  # 0.2 mm wide
    grid.polygon(mask, [(7, 1), (10, 1), (10, 5), (7, 5)])
    seeds = grid.empty()
    grid.disc(seeds, 2.0, 3.0, 0.3)
    assert joined(mask, seeds)[grid.index(9, 3)]
    kept = joined(wide(mask, 0.1, 0.6), seeds)
    assert kept[grid.index(3, 3)]
    assert not kept[grid.index(9, 3)]
    assert len(outlines(kept, grid, 0.05)) == 1


# ---- currents -----------------------------------------------------------------------------------


def test_demand_of_a_supply() -> None:
    job = job_of(model(source()))
    assert job.demand.pin("U1", "VDD") == pytest.approx(0.1)
    assert job.demand.pin("J1", "V") == pytest.approx(-0.1)
    assert job.demand.nets["VCC"] == pytest.approx(0.1)
    assert job.demand.volts["VCC"] == pytest.approx(5.0)
    assert job.demand.watts["U1"] == pytest.approx(0.5)
    assert pad_currents(job)[("U1", "1")] == pytest.approx(0.1)
    assert job.ground == "GND"


def test_the_copper_may_lose_a_share_of_the_voltage() -> None:
    job = job_of(model(source(AMPS="1A")))
    assert job.drop("VCC") == pytest.approx(0.05)
    assert job.drop("GND") == pytest.approx(0.05)  # as the weakest supply
    asked = job.demand  # a light at 2 V feeds nothing
    lit = replace(asked, volts={**asked.volts, "LED": 2.0}, nets={**asked.nets, "LED": 3e-3})
    assert replace(job, demand=lit).drop("GND") == pytest.approx(0.05)
    long = needed_widths(job)
    assert long["VCC"] > width_for(1.0 / 0.9, 0.035, 15.0) - 1e-9


def test_a_board_without_its_house_is_refused() -> None:
    m = model(source().replace("fab = fab.jlcpcb(2)\n", ""))
    with pytest.raises(RuleError, match=r"fab\.jlcpcb"):
        job_of(m)


# ---- the review --------------------------------------------------------------------------------


def test_a_good_board_has_nothing_to_say() -> None:
    done = reviewed(source())
    assert done.findings == ()
    assert done.checks == 5  # and it did look: supply, two capacitor rules, two contacts


@pytest.mark.parametrize(
    ("facts", "changes", "code", "level"),
    [
        (FACTS, {"VOLTS": "6V"}, "volts_high", "error"),
        (FACTS, {"VOLTS": "2.5V"}, "volts_low", "error"),
        ('[d.volts("VDD", "GND", 0V, 6V)]', {}, "volts_near", "warning"),
        ('[d.amps("VDD", 50mA)]', {}, "amps", "error"),
        ('[d.amps("VDD", 105mA)]', {}, "amps_near", "warning"),
        ("[d.watts(0.4W)]", {}, "watts", "error"),
        ("[d.watts(0.6W)]", {}, "watts_near", "warning"),
        (FACTS, {"AMPS": "2.5A"}, "contact", "error"),
        ('[d.bypass("VDD", "GND", 1uF, 5mm)]', {}, "bypass_missing", "error"),
        (FACTS, {"CX": "-8mm"}, "bypass_far", "warning"),
        ('[d.pull("EN", "GND", 1kohm, 10kohm)]', {}, "pull_missing", "warning-or-error"),
        ("[]", {}, "unknown_part", "warning"),
    ],
)
def test_each_rule(facts: str, changes: dict[str, str], code: str, level: str) -> None:
    if code == "pull_missing":
        changes = {**NEAR_EN, **changes}
        level = "error"
    assert found(source(facts, **changes)).get(code) == level


# A second part on the pin EN.
NEAR_EN = {
    "LETS": 'let r1 = pcb.put(pp.resistor_0402("4.7k", lcsc = "C4", r = 4.7kohm), "R1",\n'
    "    (0mm, -4mm))\n",
    "EXTRA": ", r1",
    "NETS": ', pcb.net("ENABLE", [pcb.pin(u1, "EN"), pcb.pin(r1, "p1")])',
    "MORE": ', pcb.pin(r1, "p2")',
}


def test_a_ceramic_capacitor_may_work_near_its_voltage() -> None:
    """5 V on 6 V: usual for a ceramic one, short-lived for one that has a side."""
    for polar, codes in (("false", {}), ("true", {"volts_near": "warning"})):
        text = source().replace(
            'pp.capacitor_0402("100n", lcsc = "C3", c = 100nF, hold = 16V)',
            'pcb.chip("Capacitor_SMD:C_0402_1005Metric", [("p1", "1"), ("p2", "2")], '
            'pp.package(1mm, 0.5mm, 0.5mm), value = "100n", lcsc = "C3", '
            f'model = [e.capacitor("p1", "p2", 100nF)], facts = d.capacitor(6V, {polar}))',
        )
        assert found(text) == codes


def test_what_must_stay_close_and_is_not() -> None:
    near = 'near = [(pcb.pin(j1, "V"), pcb.pin(u1, "VDD"), {})]'
    assert found(source(USES=near.format("12mm"))) == {}
    (far,) = reviewed(source(USES=near.format("5mm"))).findings
    assert (far.code, far.level, far.parts) == ("near_far", "warning", ("J1",))
    assert far.values["far"] == pytest.approx(11.0)
    # A datasheet asks it for all that is joined to a pin.
    facts = '[d.near("VDD", 5mm)]'
    assert [f.values["other"] for f in reviewed(source(facts)).findings] == ["J1"]


def test_pull_reads_the_resistor() -> None:
    up = '[d.pull("EN", "VDD", 1kohm, 10kohm)]'
    assert found(source(up, **NEAR_EN)) == {}
    assert found(source('[d.pull("EN", "VDD", 10kohm, 100kohm)]', **NEAR_EN)) == {
        "pull_value": "error"
    }


def test_a_pin_that_floats() -> None:
    facts = '[d.level("EN")]'
    assert found(source(facts)) == {"floating": "error"}
    assert found(source(facts, **NEAR_EN)) == {}


def test_each_supply_pad_has_its_capacitor() -> None:
    m = model(source())  # 100 nF asked for within 5 mm of VDD; there is one, at (4, 3.4)
    here = pads_of(m)
    near, away = Pad("1", 4.0, 1.4, 1, 1, 0, False), Pad("1", 4.0, -4.6, 1, 1, 0, False)
    alone = review(job_of(m), {**here, "U1": (near,)})
    assert "bypass_far" not in {f.code for f in alone.findings}
    both = review(job_of(m), {**here, "U1": (near, away)})
    (finding,) = [f for f in both.findings if f.code == "bypass_far"]
    assert finding.values["near"] == pytest.approx(0.0)
    assert finding.values["closest"] == pytest.approx(8.0, abs=0.01)


def test_functions_of_a_microcontroller() -> None:
    facts = '[d.can("EN", "TIM1_CH1"), d.can("IO", "UART_TX"), d.can("IO", "TIM1_CH1")]'
    good = {**NEAR_EN, "USES": 'uses = [("U1", "EN", "TIM1_CH1")]'}
    assert found(source(facts, **good)) == {}
    bad = {**NEAR_EN, "USES": 'uses = [("U1", "EN", "UART_TX")]'}
    assert found(source(facts, **bad)) == {"use_impossible": "error"}
    open_pin = {**NEAR_EN, "USES": 'uses = [("U1", "IO", "UART_TX")]'}
    assert found(source(facts, **open_pin)) == {"use_unconnected": "error"}
    unknown = {**NEAR_EN, "USES": 'uses = [("U1", "EN", "GPIO")]'}
    assert found(source('[d.level("EN")]', **unknown)) == {"use_unknown": "note"}


def test_the_pieces_of_a_device_share_its_functions() -> None:
    """A function serves once in a device, whatever the piece that has the pin."""
    piece = (
        'let u2 = pcb.put(pcb.chip("Package_X:Two_SMD-4", [("P2", "1"), ("P3", "2")],\n'
        '    pp.package(2mm, 2mm, 1mm), value = "SMALL", lcsc = "C5",\n'
        '    facts = [d.piece("ALL"), d.can("P2", "UART_TX"), d.can("P2", "GPIO")]), "U2",\n'
        "    (0mm, -4mm))\n"
    )
    changes = {
        "LETS": piece,
        "EXTRA": ", u2",
        "NETS": ', pcb.net("LINE", [("ALL", "EN"), ("ALL", "P3")]), '
        'pcb.net("OTHER", [("ALL", "IO"), ("ALL", "P2")])',
        "USES": 'uses = [("ALL", "EN", "UART_TX"), ("ALL", "P2", "UART_TX")]',
    }
    facts = '[d.piece("ALL"), d.can("EN", "UART_TX"), d.can("EN", "GPIO")]'
    assert found(source(facts, **changes)) == {"use_twice": "error"}
    changes["USES"] = 'uses = [("ALL", "EN", "GPIO"), ("ALL", "P2", "GPIO")]'
    assert found(source(facts, **changes)) == {}


def test_a_pin_that_the_first_program_listens_to() -> None:
    """Alone or pulled up, it is free; on a net that something may hold low, it is said."""
    facts = '[d.listens("EN", "VDD")]'
    assert found(source(facts)) == {}
    assert found(source(facts, **NEAR_EN)) == {}
    down = source(facts, **{**NEAR_EN, "MORE": ""})
    down = down.replace('pcb.pin(c1, "p2")])', 'pcb.pin(c1, "p2"), pcb.pin(r1, "p2")])')
    assert found(down) == {"listens": "warning"}


def test_a_net_moved_by_a_program_goes_up_to_the_supply() -> None:
    lets = (
        'let u2 = pcb.put(pcb.chip("Package_X:Two_SMD-4", [("IN", "1"), ("GND", "2")],\n'
        '    pp.package(2mm, 2mm, 1mm), value = "SMALL", lcsc = "C5",\n'
        '    facts = [d.volts("IN", "GND", 0V, 3.6V)]), "U2", (0mm, -4mm))\n'
    )
    changes = {
        "LETS": lets,
        "EXTRA": ", u2",
        "NETS": ', pcb.net("ORDER", [pcb.pin(u1, "EN"), pcb.pin(u2, "IN")])',
        "MORE": "",
        "USES": 'uses = [("U1", "EN", "GPIO")]',
    }
    text = source('[d.can("EN", "GPIO")]', **changes)
    text = text.replace('pcb.pin(c1, "p2")])', 'pcb.pin(c1, "p2"), pcb.pin(u2, "GND")])')
    assert found(text) == {"unread": "note"}  # nothing says how high the pin goes
    text = text.replace('[d.can("EN", "GPIO")]', '[d.can("EN", "GPIO"), d.swing("GND", "VDD")]')
    assert found(text) == {"volts_high": "error"}


def test_a_board_without_circuit_says_what_it_did_not_check() -> None:
    text = source().replace('    circuit = [e.voltage("J1.V", "J1.GND", 5V)]\n', "")
    text = text.replace('model = e.load("VDD", "GND", 100mA), ', "")
    text = text.replace(", c = 100nF", "")
    levels = found(text)
    assert levels["no_simulation"] == "note"
    assert levels["unread"] == "note"


def test_a_run_that_stops_is_not_passed_over(monkeypatch: pytest.MonkeyPatch) -> None:
    text = source().replace(
        "    fab = fab.jlcpcb(2)", "    simulate = e.transient(1ms, 100us)\n    fab = fab.jlcpcb(2)"
    )
    assert found(text) == {}

    def stops(*_: object) -> None:
        raise CircuitError("E_CIRCUIT_NO_CONVERGENCE", "stopped at t = 1 s")

    monkeypatch.setattr("ptahcad.electronics.review.transient", stops)
    (finding,) = reviewed(text).findings
    assert (finding.code, finding.level) == ("run_stopped", "error")
    assert "stopped at t = 1 s" in finding.say(Words("en"))


# ---- words -------------------------------------------------------------------------------------


def test_every_language_says_everything() -> None:
    books = {language: Words(language).book for language in LANGUAGES}

    def keys(book: dict[str, object], path: str = "") -> set[str]:
        out: set[str] = set()
        for k, v in book.items():
            out |= keys(v, f"{path}{k}.") if isinstance(v, dict) else {path + k}
        return out

    first, *others = (keys(b) for b in books.values())
    assert all(o == first for o in others)
    with pytest.raises(ValueError, match="no words"):
        Words("xx")


@pytest.mark.parametrize(
    ("value", "unit", "text"),
    [
        (0.0086, "V", "8.6 mV"),
        (12, "V", "12 V"),
        (1e-7, "F", "100 nF"),
        (4700, "ohm", "4.7 kΩ"),
        (0, "A", "0 A"),
        (0.92, "%", "92 %"),
        (75.4, "C", "75 °C"),
        (2.50, "mm", "2.5 mm"),
        (float("nan"), "V", "?"),
        (999.99, "V", "1 kV"),
    ],
)
def test_numbers_are_readable(value: float, unit: str, text: str) -> None:
    assert number(value, unit) == text


def test_french_has_a_comma() -> None:
    finding = Finding("volts_high", "error", ("U1",), {"pin": "VDD", "volts": 5.5, "high": 3.6})
    assert "5,5 V" in finding.say(Words("fr"))
    assert "5.5 V" in finding.say(Words("en"))
    assert finding.to_json(Words("en"))["code"] == "volts_high"


def test_guide() -> None:
    values = {
        "board": "b",
        "verdict": "Yes.",
        "checks": "- ok",
        "width": 20.0,
        "height": 12.0,
        "layers": 2,
        "thickness": 1.6,
        "via": "0.3mm/(0.5mm)",
        "finish": "ENIG",
        "service": "Economic",
        "side": "Top Side",
        "parts": "3.00 $",
        "boards": 5,
        "fewest": 2,
        "gerbers": "b.zip",
        "bom": "b-bom.csv",
        "cpl": "b-cpl.csv",
        "kicad": "b.kicad_pcb",
        "top": "b-top.svg",
    }
    bill = ("| | 5 |", "| Post | 9 € |")
    page = Page("JLCPCB", values, ("a short",), (), ("J1",), bill, ("a module",))
    for language in LANGUAGES:
        text = guide(page, Words(language))
        assert "a short" in text
        assert "- a module" in text
        assert "J1" in text
        assert "jlcpcb.com" in text
        assert "| Post | 9 € |" in text
        assert "{" not in text
    assert "jlcpcb.com" not in guide(Page("Somewhere", values, (), (), ()), Words("en"))


# ---- stock -------------------------------------------------------------------------------------

ANSWER = json.dumps(
    {
        "components": [
            {
                "lcsc": 25744,
                "mfr": "0402WGF1002TCE",
                "package": "0402",
                "stock": 38297918,
                "price": 0.0033,
                "is_basic": True,
                "is_preferred": False,
                "stock_checked_at": "2026-12-22T23:31:50.000Z",
            }
        ]
    }
)
TODAY = date(2026, 12, 23)


def part(number: str, **changes: object) -> stock.Part:
    row: dict[str, object] = {
        "number": number,
        "model": "m",
        "package": "SOIC-8",
        "stock": 10_000,
        "price": 0.1,
        "basic": True,
        "read": "2026-12-20",
        **changes,
    }
    return stock.Part(**row)  # type: ignore[arg-type]


def test_answer_of_the_index() -> None:
    read = stock.answer("C25744", ANSWER)
    assert read is not None
    assert (read.stock, read.package, read.basic, read.read) == (
        38297918,
        "0402",
        True,
        "2026-12-22",
    )
    assert stock.answer("C1", ANSWER) is None


def test_stock_of_a_board() -> None:
    m = model(source())
    known = stock.Stock({"C1": part("C1", package="P=2.54mm"), "C2": part("C2", stock=3)})
    levels = {f.code: f.level for f in stock.findings(m, known, "JLCPCB", boards=5, today=TODAY)}
    assert levels == {"stock_low": "error", "stock_unread": "error"}
    known.parts["C2"] = part("C2", stock=0)
    known.parts["C3"] = part("C3", package="0603", read="2026-10-01")
    levels = {f.code: f.level for f in stock.findings(m, known, "JLCPCB", today=TODAY)}
    assert levels == {"stock_none": "error", "stock_package": "error", "stock_old": "note"}
    assert stock.cost(m, known, 5) == pytest.approx(1.5)
    assert stock.is_old(None)
    assert stock.is_old(known.get("C3"), TODAY)
    assert not stock.is_old(known.get("C2"), TODAY)


@pytest.mark.parametrize(
    ("footprint", "package", "fits"),
    [
        ("Package_QFP:LQFP-64_10x10mm_P0.5mm", "LQFP-64(10x10)", True),
        ("Package_QFP:LQFP-64_10x10mm_P0.5mm", "LQFP-48(7x7)", False),
        ("Package_SO:HTSSOP-20-1EP_4.4x6.5mm", "HTSSOP-20", True),
        ("Package_TO_SOT_SMD:TSOT-23-6", "TSOT-23-6", True),
        ("Package_TO_SOT_SMD:TDSON-8-1", "VSON-8(5x6)", True),
        ("Package_TO_SOT_SMD:SOT-23-6", "SOT-23-6L", True),
        ("Package_TO_SOT_SMD:SOT-23", "SOT-23-6L", False),
        ("Capacitor_SMD:C_0402_1005Metric", "0603", False),
        ("Button_Switch_SMD:SW_Push_1P1T_XKB_TS-1187A", "SMD-4P,5.1x5.1mm", None),
        ("Connector_JST:JST_PH", "P=2mm", None),
        ("Inductor_SMD:L_Sunlord_MWSA0603S", "SMD,7x6.6mm", None),  # no size of 06 x 03 there
    ],
)
def test_package_against_footprint(footprint: str, package: str, fits: bool | None) -> None:
    chip = next(c for c in model(source()).chips if c.ref == "U1")
    assert stock.fits(part("C2", package=package), replace(chip, footprint=footprint)) is fits


def test_a_footprint_with_the_name_of_the_part() -> None:
    chip = next(c for c in model(source()).chips if c.ref == "U1")
    drawn = replace(chip, footprint="Inductor_SMD:L_Sunlord_MWSA0603S")
    assert stock.fits(part("C2", model="MWSA0603S-3R3MT", package="SMD,7x6.6mm"), drawn)


def test_shipped_stock_is_readable() -> None:
    known = stock.load()
    assert "C25744" in known
    assert json.loads(known.to_json())["C25744"]["number"] == "C25744"


# ---- names on the board, files of the house ----------------------------------------------------


def test_names_find_a_place() -> None:
    m = model(source())
    labels, lost = names(m, pads_of(m), title="b", rim=0.3)
    assert not lost
    assert {n.text for n in labels} == {"IN", "b"}  # what a person plugs, and the board


# Two connectors side by side near the upper edge, with their signs; the first one is held.
ROW = """
fn plug(name: Text) = pcb.chip("Connector_X:Two_1x02_P2.54mm_Vertical",
    [("V", "1"), ("GND", "2")], pp.package(2.5mm, 5mm, 5mm), value = name,
    facts = [d.mark("V", "+"), d.mark("GND", "-")])
let j1 = pcb.put(plug("LEFT"), "J1", (-3mm, 3mm), fixed = true)
let j2 = pcb.put(plug("RIGHT"), "J2", (0mm, 3mm))
board b {
    outline = outline
    thickness = 1.6mm
    layers = 2
    parts = [j1, j2]
    nets = [pcb.net("VCC", [pcb.pin(j1, "V"), pcb.pin(j2, "V")]),
            pcb.net("GND", [pcb.pin(j1, "GND"), pcb.pin(j2, "GND")])]
}
"""


def row() -> tuple[BoardModel, dict[str, tuple[Pad, ...]]]:
    m = model(HEAD + ROW)
    pads: dict[str, tuple[Pad, ...]] = {
        c.ref: (
            Pad("1", c.x, c.y + 1.27, 1.7, 1.7, 0.0, True),
            Pad("2", c.x, c.y - 1.27, 1.7, 1.7, 0.0, True),
        )
        for c in m.chips
    }
    return m, pads


def test_a_sign_is_read_for_its_own_pad() -> None:
    m, pads = row()
    labels, lost = names(m, pads)
    assert not lost
    signs = [n for n in labels if n.text in "+-"]
    # The two parts are a row: each sign is said once, and that is enough to plug both.
    assert sorted(n.text for n in signs) == ["+", "-"]
    for n in signs:
        near = min((math.hypot(n.x - p.x, n.y - p.y), p.number) for p in pads["J1"] + pads["J2"])
        assert near[1] == {"+": "1", "-": "2"}[n.text], n
        assert not (-4.25 < n.x < -1.75 and 0.5 < n.y < 5.5)  # not under the plug


def test_a_name_is_never_nearer_to_the_neighbour() -> None:
    m, pads = row()
    labels, _ = names(m, pads)
    x = {c.value: c.x for c in m.chips}
    for n in labels:
        if n.text in x:
            other = next(v for k, v in x.items() if k != n.text)
            assert abs(n.x - x[n.text]) < abs(n.x - other)


def test_a_name_without_room_is_said() -> None:
    m, pads = row()
    x0, y0, x1, y1 = m.extent
    crowded = replace(m, holes=tuple((x, y, 2.0) for x in (x0 + 5, 0.0, x1 - 5) for y in (-4, 0)))
    everywhere = {**pads, "J1": (*pads["J1"], Pad("3", 0.0, 0.0, x1 - x0, y1 - y0, 0.0, True))}
    assert set(names(crowded, everywhere)[1]) == {"J1", "J2"}


def test_a_name_too_long_leaves_its_place_to_the_designator() -> None:
    m, pads = row()
    long = "THE LEFT ONE OF THE TWO"
    m = replace(m, chips=tuple(replace(c, value=long) if c.ref == "J1" else c for c in m.chips))
    labels, lost = names(m, pads)
    assert not lost
    assert "J1" in {n.text for n in labels}
    assert [c.ref for c in shortened(m.chips, labels)] == ["J1"]
    assert f">{long} (J1)</text>" in face(copper_of(m, pads), m.chips, labels, "top")


def test_room_is_kept_for_what_is_printed_next_to_a_part_that_does_not_move() -> None:
    m, pads = row()
    kept = reserved(m, pads)
    assert len(kept) == 3  # the + and the - of J1, and its designator; J2 may still move
    for side, box in kept:
        assert side == "top"
        assert min(abs(box[0] + 3), abs(box[2] + 3)) < 3


# A socket as long as the board, under a module that could be plugged the wrong way round.
SOCKET = """
let j1 = pcb.put(pcb.chip("Connector_X:Socket_1x05_P2.54mm_Vertical",
    [("A", "1"), ("B", "2"), ("C", "3"), ("D", "4"), ("E", "5")], pp.package(2.5mm, 13mm, 8mm),
    value = "MODULE", facts = [d.mark("A", "USB")]), "J1", (0mm, 0mm), fixed = true)
let c1 = pcb.put(pcb.chip("Capacitor_X:C", [("p1", "1")], pp.package(4mm, 1mm, 1mm)), "C1",
    (0mm, 7.6mm))
board b {
    outline = pcb.rectangle(20mm, 17mm)
    thickness = 1.6mm
    layers = 2
    parts = [j1, c1]
    nets = [pcb.net("N", [pcb.pin(j1, "A"), pcb.pin(c1, "p1")])]
}
"""


def socket() -> tuple[BoardModel, dict[str, tuple[Pad, ...]]]:
    m = model(HEAD + SOCKET)
    pins = tuple(Pad(str(k + 1), 0.0, 5.08 - 2.54 * k, 1.7, 1.7, 0.0, True) for k in range(5))
    return m, {"J1": pins, "C1": (Pad("1", 0.0, 7.6, 1.0, 1.0, 0.0, False),)}


def test_a_word_tells_which_end_of_a_module_goes_where() -> None:
    m, pads = socket()
    labels, lost = names(m, pads)
    assert not lost
    word = next(n for n in labels if n.text == "USB")
    near = min(pads["J1"], key=lambda p: math.hypot(word.x - p.x, word.y - p.y))
    assert near.number == "1"  # C1 is in front of this end, and it is not said at the other one
    assert not unsaid(m, pads, labels)
    # The large names around the board say it at this end too; J1 reaches the two edges.
    large = {n.text: n for n, _ in callouts(list(m.chips), "top", m.extent, labels)}
    assert large["USB"].y == m.extent[3] + 1.0
    assert abs(large["USB"].x) < 3


def test_a_plug_that_nothing_tells_how_to_turn_is_said() -> None:
    m, pads = row()
    labels, _ = names(m, pads)
    assert not unsaid(m, pads, labels)  # J2 is in the row of J1
    assert unsaid(m, pads, [n for n in labels if n.text not in "+-"]) == ["J1", "J2"]
    apart = replace(m, chips=(m.chips[0], replace(m.chips[1], x=8.0)))
    far = {**pads, "J2": tuple(replace(p, x=8.0) for p in pads["J2"])}
    only = [Name("+", -5.0, 4.27, 0.0, "top")]
    assert unsaid(apart, far, only) == ["J2"]
    # A sign in the very middle of a plug tells nothing: it is there both ways.
    middle = {k: (*v, Pad("3", v[0].x, v[1].y - 2.54, 1.7, 1.7, 0.0, True)) for k, v in far.items()}
    assert unsaid(apart, middle, [Name("-", -5.0, 1.73, 0.0, "top")]) == ["J1", "J2"]


def test_a_plug_that_goes_in_both_ways_needs_a_sign() -> None:
    m, pads = row()
    bare = tuple(replace(c, facts=()) for c in m.chips)
    assert not unsaid(replace(m, chips=bare), pads, [])  # their shape guides the plug
    pins = "Connector_PinHeader_2.54mm:PinHeader_1x02_P2.54mm_Vertical"
    both = replace(m, chips=(bare[0], replace(bare[1], footprint=pins)))
    assert unsaid(both, pads, []) == ["J2"]
    # The two sockets of a module: one sign tells for both.
    piece = Fact("piece", ("MODULE",), ())
    first = replace(m.chips[0], facts=(*m.chips[0].facts, piece))
    pair = replace(m, chips=(first, replace(both.chips[1], facts=(piece,))))
    assert unsaid(pair, pads, []) == ["J1", "J2"]
    assert not unsaid(pair, pads, [Name("+", -5.0, 4.27, 0.0, "top")])


def copper_of(m: BoardModel, pads: dict[str, tuple[Pad, ...]]) -> dict[str, Any]:
    """What KiCad's side says of a board with one track, in its own frame."""
    x0, y0, x1, y1 = m.extent
    corners = [(100 + x, 100 - y) for x, y in ((x0, y0), (x1, y0), (x1, y1), (x0, y1))]
    return {
        "edge": [{"outline": corners, "holes": []}],
        "tracks": [{"layer": "F.Cu", "a": (100, 100), "b": (105, 100), "width": 0.3}],
        "pads": [
            {
                "ref": ref,
                "number": p.number,
                "x": 100 + p.x,
                "y": 100 - p.y,
                "layers": ["F.Cu", "B.Cu"],
                "hole": (1.0, 1.0),
                "shape": [{"outline": [(100 + x, 100 - y) for x, y in p.corners()], "holes": []}],
            }
            for ref, own in pads.items()
            for p in own
        ],
    }


def test_the_face_of_a_board_says_where_to_plug() -> None:
    m, pads = row()
    copper = copper_of(m, pads)
    labels = [Name("+", -5.0, 4.0, 0.0, "top"), Name("B", 0.0, 0.0, 0.0, "bottom")]
    top = face(copper, m.chips, labels, "top")
    assert ">LEFT</text>" in top
    assert ">RIGHT</text>" in top  # out of the board, in front of its connector
    assert ">+</text>" in top
    assert ">B</text>" not in top
    height = float(top.split('viewBox="')[1].split('"')[0].split()[3])
    assert height > m.height + 5  # room for the names above the board
    bottom = face(copper, m.chips, labels, "bottom")
    assert ">B</text>" in bottom
    assert "scale(-1 1)" in bottom  # seen from below
    assert ">LEFT</text>" not in bottom


def test_gerber_is_read_back() -> None:
    text = (
        "%FSLAX46Y46*%\n%MOMM*%\nD10*\nX1000000Y-2000000D02*\nX3000000Y-2000000D01*\n"
        "X3500000Y-2500000D03*\nM02*\n"
    )
    read = read_gerber(text)
    assert (read.flashes, read.lines) == (1, 1)
    assert read.box == pytest.approx((1.0, -2.5, 3.5, -2.0))
    assert read_gerber("%FSLAX46Y46*%\nM02*\n").box is None


def test_holes_are_counted() -> None:
    text = "M48\nMETRIC\nT1C0.300\n%\nG90\nT1\nX1.0Y-2.0\nX2.0Y-2.0\nT0\nM30\n"
    assert count_holes(text) == 2


@pytest.mark.parametrize(
    ("one", "other", "room"),
    [
        ("Resistor_SMD:R_0402_1005Metric", "Capacitor_SMD:C_0402_1005Metric", 0.15),
        ("Capacitor_SMD:C_1206_3216Metric", "Resistor_SMD:R_0402_1005Metric", 0.25),
        ("Resistor_SMD:R_0603_1608Metric", "Package_SO:SOIC-8_3.9x4.9mm_P1.27mm", 0.4),
        ("Package_TO_SOT_SMD:SOT-23", "Resistor_SMD:R_0402_1005Metric", 0.2),
        ("Package_TO_SOT_SMD:TSOT-23-6", "Package_TO_SOT_SMD:SOT-23", 0.4),
        ("Package_QFP:LQFP-48_7x7mm_P0.5mm", "Package_SO:TSSOP-16_4.4x5mm_P0.65mm", 1.25),
        ("Package_LGA:LGA-14_3x2.5mm_P0.5mm", "Capacitor_SMD:C_0402_1005Metric", 1.0),
        ("Connector_USB:USB_C_Receptacle", "Capacitor_SMD:C_0402_1005Metric", 0.15),
        ("Connector_PinHeader_2.54mm:PinHeader_1x03", "Capacitor_SMD:C_0402_1005Metric", 0.15),
        ("Connector_PinHeader_2.54mm:PinHeader_1x03", "Connector_X:PinHeader_1x03", 0.0),
    ],
)
def test_the_room_that_the_house_asks(one: str, other: str, room: float) -> None:
    spacing = job_of(model(source())).fab.spacing
    assert room_between(one, other, spacing) == pytest.approx(room)
    assert room_between(other, one, spacing) == pytest.approx(room)


def test_job_is_complete() -> None:
    job = job_of(model(source()))
    assert isinstance(job, Job)
    assert job.fab.house == "JLCPCB"
    assert job.fab.track == pytest.approx(0.15)
    assert job.review.ambient == pytest.approx(40.0)
