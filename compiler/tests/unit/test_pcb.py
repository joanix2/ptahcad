"""Boards (ADR-024): text values, the board block, stdlib pcb, board model, KiCad/JLCPCB writers."""

from __future__ import annotations

import csv
import io
from typing import Any

import pytest

from ptahcad import diagnostics as diag
from ptahcad.api import check_source
from ptahcad.geometry.ir import bounding_box
from ptahcad.geometry.lower import lower_part
from ptahcad.pcb import bom_csv, cpl_csv, kicad_pcb, make_board, netlist
from ptahcad.pcb.kicad import outline_segments
from ptahcad.pcb.make import BoardModel, inside
from ptahcad.semantic.typed import TBoard, TypedProgram
from ptahcad.semantic.types import TEXT, ListType, RecordType, TupleType, join
from tests.support import codes, compile_ok, only_error

HEAD = """
import pcb.layout as pcb
import pcb.parts as pp

let mcu = pcb.chip("Package_DFN_QFN:QFN-32-1EP_5x5mm_P0.5mm_EP3.45x3.45mm",
    [("VDD", "4"), ("VSS", "5, 33"), ("PA0", "7"), ("NC", "8")],
    pp.package(5mm, 5mm, 0.55mm), description = "a microcontroller")
let r10k = pp.resistor_0402(value = "10k", lcsc = "C25744")
"""

PARTS = """
let u1 = pcb.put(mcu, "U1", (0mm, 0mm))
let r1 = pcb.put(r10k, "R1", (5mm, -2mm), rotation = 90deg, value = "4.7k")
let r2 = pcb.put(r10k, "R2", (5mm, 2mm), side = "bottom")
let tp = pcb.put(pp.pad(), "TP", (-5mm, 3mm), side = "bottom")
let outline = [(-10mm, -5mm), (10mm, -5mm), (10mm, 5mm), (-10mm, 5mm), (-10mm, 1mm),
               (-6mm, 1mm), (-6mm, -1mm), (-10mm, -1mm)]
let parts = [u1, r1, r2, tp]

component b_part {
    geometry = pcb.solid(outline, 0.8mm, parts, holes = [(8mm, 3mm, 0.6mm)])
}
"""


def board(body: str, parts: str = PARTS) -> str:
    return HEAD + parts + "board b {\n" + body + "\n}\n"


GOOD = board(
    """
    outline = outline
    thickness = 0.8mm
    layers = 4
    holes = [(8mm, 3mm, 0.6mm)]
    parts = parts
    nets = [pcb.net("VCC", [pcb.pin(u1, "VDD"), pcb.pin(r1, "p1"), pcb.pin(tp, "p")]),
            pcb.net("GND", [pcb.pin(u1, "VSS"), pcb.pin(r1, "p2"), pcb.pin(r2, "p1"),
                            pcb.pin(r2, "p2")])]
    """
)


def typed(source: str) -> TypedProgram:
    result = compile_ok(source)
    assert result.typed is not None
    return result.typed


def model(source: str = GOOD) -> tuple[BoardModel, tuple[diag.Diagnostic, ...]]:
    program = typed(source)
    made = make_board(program, program.boards[0])
    assert made.model is not None, [d.message for d in made.diagnostics]
    return made.model, made.diagnostics


def put(args: str) -> str:
    return board(f"outline = outline\nparts = [pcb.put({args})]")


# ---- text values ----------------------------------------------------------------------


def test_text_literals_compare_in_conditions() -> None:
    program = typed('let a = "top"\nlet b = if a == "top" then 1mm else 2mm\nlet c = "x" != "y"')
    assert program.lets[0].type == TEXT
    assert typed('fn f(s: Text) -> Text = s\nlet x = f("a")').lets[-1].type == TEXT


def test_text_is_not_a_quantity() -> None:
    assert only_error('let a = "x" + 1').code == "E_TYPE_MISMATCH"
    assert only_error('let a = "x" < "y"').code == "E_TYPE_MISMATCH"


def test_text_does_not_span_lines() -> None:
    assert codes('let a = "x\ny"')[0].startswith("E_SYNTAX")


def test_records_with_lists_of_different_lengths_join() -> None:
    a = RecordType((("n", TEXT), ("xs", ListType(TEXT, 1))))
    b = RecordType((("n", TEXT), ("xs", ListType(TEXT, 2))))
    assert join(a, b) == RecordType((("n", TEXT), ("xs", ListType(TEXT, -1))))
    assert join(a, RecordType((("m", TEXT), ("xs", ListType(TEXT, 1))))) is None
    assert join(a, RecordType((("n", TupleType(())), ("xs", ListType(TEXT, 1))))) is None


# ---- the board block ----------------------------------------------------------------------


def test_board_is_read_from_stdlib_records() -> None:
    (b,) = typed(GOOD).boards
    assert isinstance(b, TBoard)
    assert [p.ref for p in b.parts] == ["U1", "R1", "R2", "TP"]
    r1 = b.parts[1]
    assert (r1.footprint, r1.value, r1.lcsc, r1.side) == (
        "Resistor_SMD:R_0402_1005Metric",
        "4.7k",
        "C25744",
        "top",
    )
    assert b.parts[2].value == "10k"
    assert b.parts[2].side == "bottom"
    assert b.parts[3].value == "pad"
    assert b.parts[3].lcsc is None
    assert b.parts[0].pins == (
        ("VDD", ("4",)),
        ("VSS", ("5", "33")),
        ("PA0", ("7",)),
        ("NC", ("8",)),
    )
    assert b.parts[0].description == "a microcontroller"
    assert [(n.name, n.pins) for n in b.nets][1] == (
        "GND",
        (("U1", "VSS"), ("R1", "p2"), ("R2", "p1"), ("R2", "p2")),
    )


def test_value_defaults_to_the_designator() -> None:
    source = put('pcb.chip("X:Y", [], box(1mm, 1mm, 1mm)), "J1", (0mm, 0mm)')
    assert typed(source).boards[0].parts[0].value == "J1"


def test_text_fields_may_be_lets() -> None:
    source = board(
        "outline = outline\nparts = [pcb.put(mcu, name, (0mm, 0mm))]", PARTS + 'let name = "U7"\n'
    )
    assert typed(source).boards[0].parts[0].ref == "U7"


def test_board_solid_is_the_plate_with_its_chips() -> None:
    program = typed(GOOD)
    lowered = lower_part(program, program.parts[0])
    assert lowered.shape is not None
    box = bounding_box(lowered.shape)
    # plate from z = 0 to 0.8 mm, the MCU on top up to 0.8 + 0.55, R2 under it.
    assert box.low[2] == pytest.approx(-0.00035)
    assert box.high[2] == pytest.approx(0.0008 + 0.00055)
    assert box.low[0] == pytest.approx(-0.01)
    assert box.high[1] == pytest.approx(0.005)


@pytest.mark.parametrize(
    ("body", "code"),
    [
        ("thickness = 1mm", "E_PCB_MISSING_FIELD"),
        ("outline = outline\ncolour = 1", "E_PCB_UNKNOWN_FIELD"),
        ("outline = outline\nlayers = 2\nlayers = 4", "E_PCB_DUPLICATE"),
        ("outline = [(0mm, 0mm), (1mm, 0mm)]", "E_PCB_BAD_VALUE"),
        ("outline = 3mm", "E_TYPE_MISMATCH"),
        ("outline = outline\nthickness = 2", "E_TYPE_MISMATCH"),
        ("outline = outline\nparts = u1", "E_TYPE_MISMATCH"),
        ("outline = outline\nparts = [1mm]", "E_PCB_BAD_VALUE"),
        ('outline = outline\nparts = [{ref = "X"}]', "E_PCB_MISSING_FIELD"),
        ("outline = outline\nparts = [u1, u1]", "E_PCB_DUPLICATE"),
        (
            'outline = outline\nparts = [pcb.put(mcu, "U2", (0mm, 0mm), side = "left")]',
            "E_PCB_BAD_VALUE",
        ),
        (
            'outline = outline\nparts = [u1]\nnets = [pcb.net("A", [pcb.pin(r1, "p1"), '
            'pcb.pin(u1, "VDD")])]',
            "E_PCB_UNKNOWN_REF",
        ),
        (
            'outline = outline\nparts = [u1]\nnets = [pcb.net("A", [pcb.pin(u1, "VEE"), '
            'pcb.pin(u1, "VDD")])]',
            "E_PCB_UNKNOWN_PIN",
        ),
        (
            'outline = outline\nparts = [u1]\nnets = [pcb.net("A", [pcb.pin(u1, "VSS"), '
            'pcb.pin(u1, "VDD")]), pcb.net("B", [pcb.pin(u1, "VDD"), pcb.pin(u1, "PA0")])]',
            "E_PCB_PIN_IN_TWO_NETS",
        ),
        (
            'outline = outline\nparts = [u1]\nnets = [pcb.net("A", [pcb.pin(u1, "VSS"), '
            'pcb.pin(u1, "VDD")]), pcb.net("A", [pcb.pin(u1, "PA0"), pcb.pin(u1, "NC")])]',
            "E_PCB_DUPLICATE",
        ),
        ("outline = outline\nnets = [1mm]", "E_PCB_BAD_VALUE"),
        ("outline = outline\nnets = [{name = 1mm, pins = []}]", "E_PCB_BAD_VALUE"),
        ('outline = outline\nparts = [u1]\nnets = [{name = "A", pins = [1mm]}]', "E_PCB_BAD_VALUE"),
        ("outline = outline\ncutouts = [3mm]", "E_TYPE_MISMATCH"),
        ("outline = outline\nheads = 3", "E_TYPE_MISMATCH"),
        ('outline = outline\nparts = [u1]\nnear = [(("U1", "VDD"), 3mm)]', "E_TYPE_MISMATCH"),
        (
            'outline = outline\nparts = [u1]\nnear = [(("U1", "VDD"), ("U1", "P99"), 3mm)]',
            "E_PCB_UNKNOWN_PIN",
        ),
    ],
)
def test_board_errors(body: str, code: str) -> None:
    assert code in codes(board(body))


@pytest.mark.parametrize(
    ("pins", "code"),
    [
        ('[("A", "1"), ("A", "2")]', "E_PCB_DUPLICATE"),
        ('[("A", "1", "2")]', "E_TYPE_MISMATCH"),  # typed by pcb.chip
        ("[(1mm, 2mm)]", "E_TYPE_MISMATCH"),
    ],
)
def test_pin_lists_are_checked(pins: str, code: str) -> None:
    assert code in codes(put(f'pcb.chip("X:Y", {pins}, box(1mm, 1mm, 1mm)), "J1", (0mm, 0mm)'))


def test_positions_must_not_depend_on_unknowns() -> None:
    source = board(
        'outline = outline\nparts = [pcb.put(mcu, "U9", (x, 0mm))]',
        PARTS + "unknown x: Length in [0mm, 1mm]\nminimize x\n",
    )
    assert "E_PCB_NOT_CONSTANT" in codes(source)


def test_a_board_has_no_value_in_an_expression() -> None:
    assert "E_TYPE_MISMATCH" in codes(board("outline = outline") + "let z = b\n")


def test_single_pin_net_is_a_warning() -> None:
    result = check_source(
        board('outline = outline\nparts = [u1]\nnets = [pcb.net("A", [pcb.pin(u1, "VDD")])]')
    )
    assert result.ok
    assert [d.code for d in result.diagnostics] == ["W_PCB_SINGLE_PIN_NET"]


def test_board_is_a_reserved_word() -> None:
    assert "E_SYNTAX_UNEXPECTED_TOKEN" in codes("let board = 1")


# ---- board model ----------------------------------------------------------------------


def test_board_model() -> None:
    m, found = model()
    assert (m.width, m.height, m.thickness, m.layers) == (20.0, 10.0, 0.8, 4)
    assert [c.ref for c in m.chips] == ["U1", "R1", "R2", "TP"]
    r1 = m.chip("R1")
    assert (r1.x, r1.y, r1.rotation, r1.side) == (5.0, -2.0, 90.0, "top")
    assert r1.extent == pytest.approx((4.75, -2.5, 5.25, -1.5))
    assert m.chip("R2").extent == pytest.approx((4.5, 1.75, 5.5, 2.25))
    assert not m.chip("TP").assembled
    assert m.holes[0] == pytest.approx((8.0, 3.0, 0.6))
    assert len(m.outline) == 8
    assert m.unconnected == ("U1.PA0",)  # NC is meant to stay free
    assert {d.code for d in found} == {"W_PCB_NO_LCSC", "W_PCB_UNCONNECTED"}
    lcsc = next(d for d in found if d.code == "W_PCB_NO_LCSC")
    assert "QFN-32" in lcsc.message
    assert "U1" in lcsc.message


def test_outside_outline_and_overlap() -> None:
    parts = (
        '[pcb.put(mcu, "U1", (8mm, 0mm)), pcb.put(r10k, "R1", (8mm, 0mm)), '
        'pcb.put(r10k, "R2", (8mm, 0mm), side = "bottom")]'
    )
    program = typed(board(f"outline = pcb.rectangle(18mm, 6mm)\nparts = {parts}"))
    made = make_board(program, program.boards[0])
    found = [d.code for d in made.diagnostics]
    assert found.count("E_PCB_OUTSIDE_OUTLINE") == 1
    assert found.count("W_PCB_OVERLAP") == 1  # R2 is on the other side
    assert not made.ok
    assert made.summary()["chips"] == 3


def test_parts_in_a_notch_are_outside() -> None:
    program = typed(put('r10k, "R9", (-8mm, 0mm)'))
    found = [d.code for d in make_board(program, program.boards[0]).diagnostics]
    assert "E_PCB_OUTSIDE_OUTLINE" in found


def test_bad_layer_count() -> None:
    program = typed(board("outline = outline\nlayers = 3"))
    made = make_board(program, program.boards[0])
    assert made.model is None
    assert [d.code for d in made.diagnostics] == ["E_PCB_BAD_VALUE"]
    assert made.summary() == {"name": "b"}


def test_cut_outs_and_holes_must_be_inside() -> None:
    m, found = model(
        board("outline = pcb.rectangle(10mm, 10mm)\ncutouts = [pcb.rectangle(2mm, 2mm)]")
    )
    assert len(m.cutouts) == 1
    assert not diag.has_errors(found)
    program = typed(
        board(
            "outline = pcb.rectangle(10mm, 10mm)\ncutouts = [pcb.rectangle(12mm, 2mm)]\n"
            "holes = [(4.8mm, 0mm, 0.5mm)]"
        )
    )
    made = make_board(program, program.boards[0])
    assert [d.code for d in made.diagnostics] == ["E_PCB_BAD_VALUE", "E_PCB_BAD_VALUE"]


def test_rotated_bottom_chip_extent() -> None:
    m, _ = model(put('r10k, "R", (1mm, 1mm), rotation = 90deg, side = "bottom"'))
    assert m.chip("R").extent == pytest.approx((0.75, 0.5, 1.25, 1.5))


def test_point_in_polygon() -> None:
    square = ((0.0, 0.0), (2.0, 0.0), (2.0, 2.0), (0.0, 2.0))
    assert inside(square, 1, 1)
    assert inside(square, 0, 1)
    assert inside(square, 2, 2)
    assert not inside(square, 3, 1)
    assert not inside(square, -0.1, 1)


# ---- writers ---------------------------------------------------------------------------


def test_netlist() -> None:
    m, _ = model()
    text = netlist(m, "t.ptah")
    assert text.startswith('(export (version "E")')
    assert '(comp (ref "R1")\n      (value "4.7k")' in text
    assert '(fields (field (name "LCSC") "C25744"))' in text
    assert '(description "a microcontroller")' in text
    # a pin on two pads gives two nodes
    assert '(node (ref "U1") (pin "5") (pinfunction "VSS"))' in text
    assert '(node (ref "U1") (pin "33") (pinfunction "VSS"))' in text
    assert text.count("(net (code") == 2
    assert netlist(m, "t.ptah") == text  # deterministic


def test_kicad_pcb() -> None:
    m, _ = model()
    text = kicad_pcb(m)
    assert text.startswith("(kicad_pcb (version 20221018)")
    assert '(1 "In1.Cu" signal)' in text
    assert '(2 "In2.Cu" signal)' in text
    assert '(footprint "Resistor_SMD:R_0402_1005Metric" (layer "F.Cu")' in text
    assert "(at 105 102 90)" in text  # Y is reversed around (100, 100)
    assert '(layer "B.Cu")' in text
    assert "(justify mirror)" in text
    assert '(property "LCSC" "C25744")' in text
    assert '(net 1 "VCC")' in text
    assert "(gr_circle (center 108 97) (end 108.6 97)" in text
    assert text.count("(gr_line") == len(outline_segments(m)) == 8
    one = BoardModel("x", ((0, 0), (1, 0), (1, 1)), (), (), 1.6, 1, (), (), ())
    assert '"B.Cu"' not in kicad_pcb(one)


def test_outline_with_a_notch_is_one_closed_loop() -> None:
    m, _ = model()
    ends: dict[tuple[float, float], int] = {}
    for x0, y0, x1, y1 in outline_segments(m):
        for p in ((round(x0, 6), round(y0, 6)), (round(x1, 6), round(y1, 6))):
            ends[p] = ends.get(p, 0) + 1
    assert set(ends.values()) == {2}


def test_inner_cut_out_gives_an_inner_loop() -> None:
    m, _ = model(board("outline = pcb.rectangle(10mm, 10mm)\ncutouts = [pcb.rectangle(2mm, 2mm)]"))
    assert len(outline_segments(m)) == 8


def rows(text: str) -> list[dict[str, Any]]:
    return list(csv.DictReader(io.StringIO(text)))


def test_bom_and_cpl() -> None:
    m, _ = model()
    bom = rows(bom_csv(m))
    assert [r["Designator"] for r in bom] == ["R2", "R1", "U1"]
    assert bom[0] == {
        "Comment": "10k",
        "Designator": "R2",
        "Footprint": "R_0402_1005Metric",
        "LCSC Part #": "C25744",
    }
    middle = rows(cpl_csv(m, centred={"U1"}))[2]
    x0, y0, x1, y1 = next(c.extent for c in m.chips if c.ref == "U1") or (0, 0, 0, 0)
    assert float(middle["Mid X"].removesuffix("mm")) == pytest.approx((x0 + x1) / 2, abs=1e-4)
    assert float(middle["Mid Y"].removesuffix("mm")) == pytest.approx((y0 + y1) / 2, abs=1e-4)
    cpl = rows(cpl_csv(m))
    assert [r["Designator"] for r in cpl] == ["R1", "R2", "U1"]  # TP is not assembled
    assert cpl[0] == {
        "Designator": "R1",
        "Mid X": "5.0000mm",
        "Mid Y": "-2.0000mm",
        "Layer": "Top",
        "Rotation": "90",
    }
    assert cpl[1]["Layer"] == "Bottom"


def test_bom_groups_same_parts() -> None:
    m, _ = model(
        board(
            'outline = outline\nparts = [pcb.put(r10k, "R10", (0mm, 0mm)), '
            'pcb.put(r10k, "R2", (3mm, 0mm))]'
        )
    )
    assert rows(bom_csv(m))[0]["Designator"] == "R2,R10"
