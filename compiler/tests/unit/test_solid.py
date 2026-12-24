"""A board in three dimensions: what KiCad writes (VRML), read and written again (glTF)."""

from __future__ import annotations

import json
import struct
from pathlib import Path
from typing import Any

import numpy as np
import pytest

pytest.importorskip("wasmtime", reason="the 'pcb' extra is not installed")

from ptahcad.electronics import solid, tools
from ptahcad.electronics.solid import Look, glb, page, read, things_of
from ptahcad.electronics.words import Words
from ptahcad.pcb.make import BoardModel, PlacedChip

BOARD = """#VRML V2.0 utf8
WorldInfo { title "board # 1" }
Transform {
  scale 2 2 2
  children [
Transform {
  rotation 0 0 1 1.570796327
  translation 50 -50 0.4
  children [ Inline { url "shapes/R_0402.wrl" } ]
}
Transform {
  children [ Group { children [
    Shape {
      appearance Appearance { material DEF VARNISH Material {
        diffuseColor 0.08 0.2 0.14 transparency 0.17 shininess 0.3 } }
      geometry IndexedFaceSet { solid TRUE
        coord Coordinate { point [ 45 -45 .4, 55 -45 .4, 55 -55 .4, 45 -55 .4 ] }
        coordIndex [ 0,1,2,3,-1, 0,1,2,-1 ] }
    }
    Shape { appearance Appearance { material USE VARNISH } }
  ] } ]
}
  ]
}
"""
RESISTOR = """#VRML V2.0 utf8
Shape {
  appearance Appearance { material DEF PIN-01 Material {
    diffuseColor 0.8 0.8 0.8 transparency 0.0 shininess 0.7 } }
  geometry IndexedFaceSet {
    coordIndex [0,1,2,-1]
    coord Coordinate { point [0 0 0,1 0 0,0 .5 1e0] }
    creaseAngle 0.5
  }
}
"""


@pytest.fixture
def written(tmp_path: Path) -> Path:
    (tmp_path / "shapes").mkdir()
    (tmp_path / "shapes" / "R_0402.wrl").write_text(RESISTOR)
    (tmp_path / "b.wrl").write_text(BOARD)
    return tmp_path / "b.wrl"


def contents(data: bytes) -> tuple[dict[str, Any], bytes]:
    """The two chunks of a file, once its header has been checked."""
    magic, version, size, count, kind = struct.unpack_from("<4sIIII", data)
    assert (magic, version, size, kind) == (b"glTF", 2, len(data), 0x4E4F534A)
    rest = data[20 + count :]
    count_bin, kind_bin = struct.unpack_from("<II", rest)
    assert kind_bin == 0x004E4942
    assert len(rest) == 8 + count_bin
    return json.loads(data[20 : 20 + count]), rest[8:]


def test_what_kicad_writes(written: Path) -> None:
    board, part = read(written)
    (varnish,) = board.solids  # the second shape has no geometry
    assert varnish.look == Look((0.04, 0.3, 0.17, 0.83), False)
    assert len(varnish.faces) == 3  # a square, then a triangle
    assert varnish.points.min(0).tolist() == [90, -110, 0.8]
    (pins,) = part.solids
    assert (part.name, pins.look) == ("R_0402", Look((0.8, 0.8, 0.8, 1), True))
    # Made twice as large, turned by a quarter, moved: its first axis goes up the page.
    assert (part.place @ [1, 0, 0, 1]).round(4).tolist() == [100, -98, 0.8, 1]


def test_what_a_viewer_reads(written: Path) -> None:
    board, part = read(written)
    text, data = contents(glb([board, part, part]))
    names = [n["name"] for n in text["nodes"]]
    assert names == ["b", "R_0402", "R_0402", "b"]
    assert [n.get("mesh") for n in text["nodes"]] == [0, 1, 1, None]  # written once, seen twice
    assert text["nodes"][-1]["children"] == [0, 1, 2]
    root = np.array(text["nodes"][-1]["matrix"]).reshape(4, 4).T
    assert (root @ [0, 0, 1000, 1]).tolist() == [0, 1, 0, 1]  # 1 m up is 1 along y
    first = text["accessors"][text["meshes"][0]["primitives"][0]["attributes"]["POSITION"]]
    assert first["max"] == pytest.approx([110, -90, 0.8])
    view = text["bufferViews"][first["bufferView"]]
    points = np.frombuffer(data, "<f4", first["count"] * 3, view["byteOffset"]).reshape(-1, 3)
    assert points.min(0).tolist() == first["min"]
    clear, metal = text["materials"]
    assert (clear["alphaMode"], clear["pbrMetallicRoughness"]["metallicFactor"]) == ("BLEND", 0)
    assert ("alphaMode" in metal, metal["pbrMetallicRoughness"]["metallicFactor"]) == (False, 0.9)


def chip(ref: str, side: str = "top", rise: tuple[float, float] = (0, 2)) -> PlacedChip:
    where = (0.0, 0.0, 0.0, side, (), (-1.0, -2.0, 1.0, 2.0))
    return PlacedChip(ref, "LED_SMD:LED_0603", "C1", "7-20 V", None, *where, rise=rise)


MODEL = BoardModel(
    "my_board",
    ((-10, -5), (10, -5), (10, 5), (-10, 5)),
    (),
    (),
    1.6,
    2,
    (chip("R1"), chip("D1"), chip("D2", "bottom", (-2, 0)), chip("D3", rise=(0, 0))),
    (),
    (),
)


def test_the_parts_of_a_board(
    written: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def side(action: str, *paths: Path, **_: object) -> dict[str, Any]:
        assert (action, paths[0]) == ("solid", Path("routed"))
        (tmp_path / "my_board.wrl").write_text(BOARD)
        return {"done": True, "parts": [["D1", "LED_0603"], ["R1", "R_0402"]]}

    monkeypatch.setattr(solid, "kicad_side", side)
    board, resistor, light, under = things_of(MODEL, Path("routed"), tmp_path)
    assert (board.name, resistor.name) == ("my_board", "R1")  # KiCad had no solid for D1
    assert (resistor.place @ [0, 0, 0, 1]).round(4).tolist() == [0, 0, 0, 1]
    assert light.solids[0].points.min(0).tolist() == [-1, -2, 0]
    assert light.solids[0].points.max(0).tolist() == [1, 2, 2]
    assert under.name == "D2"  # as high as D1, below the board; nothing is known of D3
    assert under.solids[0].points[:, 2].min() == pytest.approx(-3.6)
    assert under.solids[0].points[:, 2].max() == pytest.approx(-1.6)


def test_the_page(written: Path) -> None:
    text = page(MODEL, [], glb(read(written)), Words("fr"))
    assert "<h1>My board</h1><p>20 mm × 10 mm, 2 couches, 4 composants</p>" in text
    inside = text.partition('id="board">')[2].partition("</script>")[0]
    told = json.loads(inside)
    assert told["names"]["R1"] == "R1 : 7-20 V"
    assert (told["width"], told["thickness"]) == (20, 1.6)
    for key in ("lang", "title", "size", "board", "solid", "wait", "top", "bottom", "parts"):
        assert f"{{{key}}}" not in text


def test_where_the_solids_are(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(tools, "_SOLID_PLACES", ())
    for name in tools.SOLIDS:
        monkeypatch.delenv(name, raising=False)
    assert tools.solids() == {}
    monkeypatch.setenv("KICAD8_3DMODEL_DIR", str(tmp_path))
    assert set(tools.solids().values()) == {str(tmp_path)}
