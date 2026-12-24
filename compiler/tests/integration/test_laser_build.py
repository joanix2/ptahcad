"""A box from the library, end to end: closed box, plates nested on sheets, SVG.

The box is drawn by ``stdlib/laser/box.ptah`` (ADR-022) and cut by
``laser_cut`` (ADR-021); nothing about boxes is native to the compiler.
"""

from __future__ import annotations

import json
import re
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

from ptahcad.api import BuildResult, build, check_file, check_source
from ptahcad.cli import main

EXAMPLE = Path(__file__).resolve().parents[2] / "examples" / "coffret.ptah"
pytest.importorskip("python_solvespace")
pytest.importorskip("manifold3d")


def box(call: str, cut: str = "") -> str:
    return f"""
import laser.box
let b = box.{call}
part shell {{ geometry = b.assembled }}
laser_cut sheet {{
    parts = b.plates
    thickness = 3mm
    {cut}
}}
"""


def laser(source: str, tmp_path: Path | None = None) -> BuildResult:
    return build(check_source(source, "test.ptah"), tmp_path, formats=("svg",))


def test_example_builds_box_knob_and_sheets(tmp_path: Path) -> None:
    result = build(check_file(EXAMPLE), tmp_path)
    assert result.ok, result.render()
    names = [p.name for p in result.parts]
    assert names == ["coffret_body", "coffret_lid", "knob", "knob_washer"]
    body, lid = result.parts[0].solid, result.parts[1].solid
    assert body is not None
    assert lid is not None
    assert body["valid"]
    assert lid["valid"]
    assert body["solids"] == lid["solids"] == 1
    # The case up to the cut, the lid (30 mm) above it: two parts, a visible seam.
    assert body["bbox_max_mm"] == pytest.approx([216, 216, 186], abs=1e-6)
    assert lid["bbox_min_mm"] == pytest.approx([0, 0, 186], abs=1e-6)
    assert result.ok  # no interference between case and lid over the opening
    (report,) = result.laser_cuts
    assert [p["id"] for p in report["panels"]] == [
        "bottom", "front", "back", "left", "right",
        "lid_top", "lid_front", "lid_back", "lid_left", "lid_right",
    ]  # fmt: skip
    lid_top = next(p for p in report["panels"] if p["id"] == "lid_top")
    assert lid_top["holes"] == 2  # the window and the knob hole
    names = sorted(Path(e["path"]).name for e in report["exports"])
    sheets = report["sheets"]
    assert names == [f"decoupe-sheet{i}.svg" for i in range(1, sheets + 1)] + ["decoupe.json"]
    assert json.loads((tmp_path / "decoupe.json").read_text())["sheets"] == sheets
    root = ET.fromstring((tmp_path / "decoupe-sheet1.svg").read_text())
    assert root.get("width") == "420mm"
    for path in root.iter("{http://www.w3.org/2000/svg}path"):
        numbers = [float(n) for n in re.findall(r"-?\d+(?:\.\d+)?", path.get("d", ""))]
        assert max(numbers) <= 420


@pytest.mark.parametrize(
    "call",
    [
        "open((80mm, 60mm, 40mm))",
        "closed((80mm, 60mm, 40mm), handle_hole = 6mm)",
        "metal((80mm, 60mm, 40mm), notch = true)",
        "living((120mm, 80mm, 60mm), notch = true)",
    ],
)
def test_every_lid_builds_closed_and_cuts(call: str) -> None:
    result = build(check_source(box(call), "test.ptah"), None, formats=("stl", "svg"))
    assert result.ok, result.render()
    (shell,) = result.parts
    assert shell.solid is not None
    assert shell.solid["valid"]
    (report,) = result.laser_cuts
    assert report["sheets"] >= 1


def test_plates_do_not_overlap_in_the_closed_box() -> None:
    """The panels tile the shell: the closed box weighs what its plates weigh."""
    result = build(check_source(box("closed((80mm, 60mm, 40mm))"), "test.ptah"), None,
                   formats=("stl", "svg"))  # fmt: skip
    assert result.ok, result.render()
    (shell,) = result.parts
    assert shell.solid is not None
    (report,) = result.laser_cuts
    plates = sum(p["area_mm2"] for p in report["panels"]) * 3
    assert shell.solid["volume_mm3"] == pytest.approx(plates, rel=2e-3)


def test_labels_are_engraved(tmp_path: Path) -> None:
    result = laser(box("open((80mm, 60mm, 40mm))", "labels = true"), tmp_path)
    assert result.ok, result.render()
    svg = "".join(p.read_text() for p in tmp_path.glob("sheet*.svg"))
    assert 'fill="#0000FF"' in svg
    assert "bottom" in svg


def test_without_output_directory_nothing_is_written() -> None:
    result = laser(box("open((80mm, 60mm, 40mm))"))
    assert result.ok
    (report,) = result.laser_cuts
    assert report["exports"] == []


def test_part_selection(tmp_path: Path) -> None:
    only_cut = build(check_file(EXAMPLE), tmp_path, part="decoupe")
    assert only_cut.ok
    assert only_cut.parts == ()
    assert len(only_cut.laser_cuts) == 1
    no_svg = build(check_file(EXAMPLE), tmp_path / "x", formats=("stl",), part="knob")
    assert no_svg.laser_cuts == ()
    missing = build(check_file(EXAMPLE), tmp_path, part="nope")
    (d,) = [d for d in missing.diagnostics if d.code == "E_UNKNOWN_PART"]
    assert "decoupe" in d.message


def test_cli(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["build", str(EXAMPLE), "--out", str(tmp_path), "--part", "decoupe"]) == 0
    out = capsys.readouterr().out
    assert "sheet(s) of 420 x 297 mm" in out
    assert "decoupe.json" in out
