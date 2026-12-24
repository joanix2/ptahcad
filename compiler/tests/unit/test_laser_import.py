"""The browser generator's parametres.json becomes a .ptah program."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from ptahcad.cli import main
from ptahcad.laser.importer import box_program
from tests.support import compile_ok

SAVED = {  # parametres.json of the 216 mm box, as the generator wrote it
    "fmt": "420x297", "win": True, "wm": 30, "wr": 8, "wo": 10, "L": 210, "W": 210,
    "H": 210, "meas": "int", "t": 3, "kerf": 0.1, "fw": 10, "mode": "tray",
    "grip": "hole", "nw": 30, "ghd": 4, "ghn": 1, "ghs": 32, "lh": 30, "R": 12,
    "pitch": 1.6, "cut": 20, "bridge": 3, "hn": 2, "hd": 2.2, "hs": 10, "he": 4,
    "sw": 420, "sh": 297, "gap": 3, "labels": False, "open": 35, "explode": 0,
    "notch": False,
}  # fmt: skip


def test_saved_box_matches_the_example() -> None:
    text = box_program(SAVED, "coffret")
    for line in (
        "import laser.box",
        "let coffret = box.tray(",
        "(210mm, 210mm, 210mm)",
        "inside = true",
        "lid_height = 30mm",
        "window_margin = 30mm",
        "handle_hole = hole_diameter",
        "parts = coffret.plates",
        "part knob {",
    ):
        assert line in text
    result = compile_ok(text)
    assert result.typed is not None
    assert [p.symbol.name for p in result.typed.parts] == [
        "coffret_body",
        "coffret_lid",
        "knob",
        "knob_washer",
    ]
    assert [a.symbol.name for a in result.typed.assemblies] == ["coffret_assembled"]
    assert [c.symbol.name for c in result.typed.laser_cuts] == ["coffret_cut"]


@pytest.mark.parametrize("mode", ["tray", "living", "metal", "closed", "open"])
@pytest.mark.parametrize("grip", ["hole", "notch", "none"])
def test_every_style_compiles(mode: str, grip: str) -> None:
    params = {**SAVED, "mode": mode, "grip": grip, "meas": "ext", "ghn": 2}
    text = box_program(params, "2 boîte")
    assert "module boite_2_bo_te" in text  # name cleaned to an identifier
    assert "inside = false" in text
    assert ("lid_height" in text) == (mode == "tray")
    assert f"= box.{mode}(" in text
    compile_ok(text)


def test_cli_writes_the_program(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    source = tmp_path / "parametres.json"
    source.write_text(json.dumps(SAVED))
    assert main(["import-box", str(source)]) == 0
    assert "let coffret = box.tray(" in capsys.readouterr().out
    out = tmp_path / "b.ptah"
    assert main(["import-box", str(source), "--name", "b", "--out", str(out)]) == 0
    assert "let b = box.tray(" in out.read_text()
    bad = tmp_path / "bad.json"
    bad.write_text("[1, 2]")
    assert main(["import-box", str(bad)]) == 2
    assert main(["import-box", str(tmp_path / "missing.json")]) == 2
