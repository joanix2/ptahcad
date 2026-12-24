"""laser_cut: flat parts of the DSL become kerf-compensated cut sheets (ADR-021)."""

from __future__ import annotations

import json
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

from ptahcad.api import BuildResult, build, check_file, check_source
from tests.support import codes, compile_ok, only_error

pytest.importorskip("manifold3d")
EXAMPLE = Path(__file__).resolve().parents[2] / "examples" / "croisillon.ptah"

PLATES = """
param th: Length = 4mm
part a {{
    material = PLA
    geometry = difference(box(100mm, 60mm, th), cylinder(radius = 5mm, height = 10mm))
}}
part b {{
    material = PLA
    geometry = rotate(box(40mm, 30mm, th), 90deg, X)
}}
part cube {{
    material = PLA
    geometry = box(20mm, 20mm, 20mm)
}}
part two {{
    material = PLA
    geometry = union(box(10mm, 10mm, th), translate(box(10mm, 10mm, th), (30mm, 0mm, 0mm)))
}}
laser_cut sheet {{
    {fields}
}}
"""


def plates(fields: str) -> str:
    return PLATES.format(fields=fields)


def cut(fields: str, out: Path | None = None) -> BuildResult:
    return build(check_source(plates(fields), "t.ptah"), out, formats=("svg",), part="sheet")


def test_laser_cut_is_typed() -> None:
    result = compile_ok(plates("parts = [a, b, b]\n thickness = th\n kerf = 0.2mm"))
    assert result.typed is not None
    (block,) = result.typed.laser_cuts
    assert block.parts == ("a", "b", "b")
    assert [name for name, _ in block.fields] == ["thickness", "kerf"]


def test_checker_errors() -> None:
    assert only_error(plates("thickness = th")).code == "E_LASER_MISSING_FIELD"
    assert "E_LASER_UNKNOWN_FIELD" in codes(plates("parts = [a]\n thickness = th\n colour = 1mm"))
    assert "E_LASER_DUPLICATE_FIELD" in codes(plates("parts = [a]\n thickness = th\n parts = [b]"))
    assert "E_TYPE_MISMATCH" in codes(plates("parts = [a, th]\n thickness = th"))
    assert "E_TYPE_MISMATCH" in codes(plates("parts = [a]\n thickness = th") + "let x = sheet")


def test_plates_are_cut_and_copies_counted(tmp_path: Path) -> None:
    result = cut("parts = [a, b, b]\n thickness = th\n sheet = (300mm, 200mm)", tmp_path)
    assert result.ok, result.render()
    (report,) = result.laser_cuts
    assert report["kind"] == "laser_cut"
    a, b = report["panels"]
    assert (a["w_mm"], a["h_mm"], a["holes"], a["count"]) == (100, 60, 1, 1)
    assert (b["w_mm"], b["h_mm"], b["count"]) == (40, 30, 2)  # the plate in the XZ plane
    assert a["area_mm2"] == pytest.approx(6000 - 78.5, abs=0.5)
    saved = json.loads((tmp_path / "sheet.json").read_text())
    assert saved["sheets"] == 1
    root = ET.fromstring((tmp_path / "sheet.svg").read_text())
    paths = [e.get("d", "") for e in root if e.tag.endswith("path")]
    assert sum(d.count("M") for d in paths) == 4  # three outlines and the hole


def test_kerf_grows_the_outline() -> None:
    narrow = cut("parts = [b]\n thickness = th\n kerf = 0mm")
    wide = cut("parts = [b]\n thickness = th\n kerf = 1mm")
    items_n = narrow.laser_cuts[0]
    items_w = wide.laser_cuts[0]
    assert items_n["fill"] < items_w["fill"]  # same sheet, bigger cut outline


def test_parts_that_are_not_plates_are_refused() -> None:
    result = cut("parts = [cube]\n thickness = th")
    assert "E_LASER_BAD_VALUE" in [d.code for d in result.diagnostics]
    assert "sheet thickness" in result.render()
    split = cut("parts = [two]\n thickness = th")
    assert "separate pieces" in split.render()


MARK = "translate(cylinder(radius = 2mm, height = 10mm), (30mm, 20mm, 0mm))"


def engraved(svg: str) -> list[list[list[tuple[float, float]]]]:
    """The loops of every blue (engraved) path of a sheet."""
    out = []
    for path in ET.fromstring(svg):
        if path.get("fill") == "#0000FF":
            loops = path.get("d", "").strip("MZ").split("ZM")
            out.append([[_point(p) for p in loop.split("L")] for loop in loops])
    return out


def _point(text: str) -> tuple[float, float]:
    x, y = text.split()
    return float(x), float(y)


def test_engraving_is_the_section_of_a_solid(tmp_path: Path) -> None:
    fields = "parts = [a]\n thickness = th\n kerf = 1mm\n sheet = (300mm, 200mm)"
    result = cut(f"{fields}\n engrave = {{a = {MARK}}}", tmp_path)
    assert result.ok, result.render()
    ((mark,),) = engraved((tmp_path / "sheet.svg").read_text())
    xs, ys = [p[0] for p in mark], [p[1] for p in mark]
    # The plate (100 x 60 mm, centred) starts at the margin (4 mm); the kerf grows its
    # outline by 0.5 mm, not the engraving. On the sheet, y goes down.
    assert (min(xs), max(xs)) == pytest.approx((4.5 + 78, 4.5 + 82), abs=0.02)
    assert (min(ys), max(ys)) == pytest.approx((4.5 + 8, 4.5 + 12), abs=0.02)


def test_engraving_follows_every_copy_and_stays_on_the_plate(tmp_path: Path) -> None:
    # b lies in the XZ plane; the block crosses its right edge (x = 20 mm).
    block = "translate(box(10mm, 10mm, 10mm), (20mm, 0mm, 0mm))"
    result = cut(f"parts = [b, b]\n thickness = th\n engrave = {{b = {block}}}", tmp_path)
    assert result.ok, result.render()
    marks = engraved((tmp_path / "sheet.svg").read_text())
    assert len(marks) == 2
    for (mark,) in marks:
        sides = sorted(max(p[i] for p in mark) - min(p[i] for p in mark) for i in (0, 1))
        assert sides == pytest.approx([5, 10], abs=0.02)  # clipped by the edge


def test_engraving_errors() -> None:
    base = "parts = [a]\n thickness = th\n engrave = "
    assert "E_UNDEFINED_NAME" in codes(plates(f"{base}{{b = {MARK}}}"))
    assert "E_TYPE_MISMATCH" in codes(plates(f"{base}{MARK}"))
    assert "E_TYPE_MISMATCH" in codes(plates(f"{base}{{a = th}}"))
    beside = cut(f"{base}{{a = translate(box(1mm, 1mm, 1mm), (0mm, 0mm, 20mm))}}")
    assert "does not cross the plate" in beside.render()


def test_two_plates_that_slot_into_each_other(tmp_path: Path) -> None:
    result = build(check_file(EXAMPLE), tmp_path)
    assert result.ok, result.render()
    assert [p.name for p in result.parts] == ["plaque_a", "plaque_b"]
    (report,) = result.laser_cuts
    a, b = report["panels"]
    assert (a["w_mm"], a["h_mm"], a["holes"]) == (120, 80, 2)
    assert b["area_mm2"] == pytest.approx(a["area_mm2"])
    assert (tmp_path / "croisillon.svg").exists()
    # Assembled: each plate passes through the slot of the other, with its clearance.
    (assembly,) = result.assemblies
    assert assembly["name"] == "croix"
    assert assembly["interference"] == []
    assert (tmp_path / "plaque_a.stl").exists()


def test_the_checks_catch_a_thin_web() -> None:
    wide = "param hole_d: Length = 30mm"
    source = EXAMPLE.read_text().replace("param hole_d: Length = 20mm", wide)
    assert codes(source) == ["E_ASSERTION_FAILED"]
    assert "web_above_hole" in check_source(source).render()
