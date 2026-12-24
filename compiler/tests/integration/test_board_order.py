"""A small board, from its text to its files, with the real KiCad and router (ADR-033)."""

from __future__ import annotations

import csv
import json
import zipfile
from pathlib import Path

import pytest

pytest.importorskip("scipy", reason="the 'topo' extra is not installed")

from ptahcad.api import check_source, orders
from ptahcad.electronics import stock, tools
from tests.unit.test_electronics import part, source

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        bool(tools.missing_for_order()), reason="KiCad or Freerouting is not installed"
    ),
]

HEADER = "Connector_PinHeader_2.54mm:PinHeader_1x02_P2.54mm_Vertical"
KNOWN = stock.Stock(
    {
        "C1": part("C1", package="P=2.54mm"),
        "C2": part("C2", package="SOP-8"),
        "C3": part("C3", package="0402"),
    }
)


def test_from_the_text_to_the_files(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(stock, "load", lambda: KNOWN)
    text = source(AMPS="20mA").replace("Connector_X:Two_1x02_P2.54mm_Vertical", HEADER)
    steps: list[str] = []
    done = orders(
        check_source(text),
        tmp_path,
        language="fr",
        online=False,
        seconds=30,
        say=lambda _, step: steps.append(step),
    )
    (board,) = done.boards
    assert board["verdict"] == "La carte b est commandable.", board["findings"]
    assert done.ok
    assert steps == ["tracks", "copper", "review", "files"]

    folder = tmp_path / "b"
    with zipfile.ZipFile(folder / "b-gerbers.zip") as z:
        names = set(z.namelist())
    assert {"b-F_Cu.gtl", "b-B_Cu.gbl", "b-F_Mask.gts", "b-Edge_Cuts.gm1", "b-PTH.drl"} <= names
    with (folder / "b-bom.csv").open(encoding="utf-8") as f:
        assert {row["LCSC Part #"] for row in csv.DictReader(f)} == {"C1", "C2", "C3"}
    with (folder / "b-cpl.csv").open(encoding="utf-8") as f:
        assert {row["Designator"] for row in csv.DictReader(f)} == {"J1", "U1", "C1"}
    # The board, the hole of its plug and its parts, with KiCad's solids or as boxes.
    solid = (folder / "images" / "b.glb").read_bytes()
    size = int.from_bytes(solid[12:16], "little")
    nodes = json.loads(solid[20 : 20 + size])["nodes"]
    assert {"b", "J1", "U1", "C1"} == {n["name"] for n in nodes}
    assert (folder / "b-3d.html").stat().st_size > len(solid)
    report = json.loads((folder / "report.json").read_text(encoding="utf-8"))
    assert report["ok"] is True
    # 0.1 W on 20 x 12 mm in air at 40 °C: the board is warm, not hot.
    assert 45 < report["hottest"] < 85
