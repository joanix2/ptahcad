"""The mech.gears and mech.profiles libraries, and extrude(..., scale)."""

from __future__ import annotations

import math

import pytest

from ptahcad.geometry import to_json
from ptahcad.geometry.ir import Extrude, bounding_box
from ptahcad.geometry.lower import lower_program
from tests.support import compile_ok, only_error


def _shapes(source: str):  # type: ignore[no-untyped-def]
    result = compile_ok(source)
    assert result.typed is not None
    return [p.shape for p in lower_program(result.typed)]


def _find(node: object, key: str) -> list[object]:
    if isinstance(node, dict):
        here = [node[key]] if key in node else []
        return here + [x for v in node.values() for x in _find(v, key)]
    if isinstance(node, list):
        return [x for v in node for x in _find(v, key)]
    return []


def test_spur_gear_outline_reaches_tip_and_root_circles() -> None:
    (shape,) = _shapes("import mech.gears\npart g { geometry = gears.spur_gear(1mm, 24, 6mm) }")
    box = bounding_box(shape)
    assert box.high[0] == pytest.approx(0.013, abs=1e-5)
    assert box.high[2] - box.low[2] == pytest.approx(0.006)
    node = to_json(shape)
    assert node["node"] == "translate"
    points = node["shape"]["profile"]["segments"]
    assert len(points) == 24 * (2 * 10 + 3)  # 10 flank samples per side, 3 root points


def test_bevel_gear_teeth_are_scaled_extrusions_toward_the_apex() -> None:
    (shape,) = _shapes(
        "import mech.gears\npart b { geometry = gears.bevel_gear(1mm, 13, 54, 6mm, 3mm) }"
    )
    node = to_json(shape)
    assert node["node"] == "union"
    assert len(node["shapes"]) == 1 + 13
    scales = [float(str(x)) for x in _find(node["shapes"][1], "scale")]
    cone = 6.5 / math.sin(math.atan2(13, 54))
    assert scales == [pytest.approx((cone - 6) / cone)]


def test_disc_hull_spans_both_discs() -> None:
    (shape,) = _shapes(
        "import mech.profiles\n"
        "part s { geometry = profiles.disc_hull((0mm, 6mm), (0mm, 66mm), 5.5mm, 4.5mm, 6mm) }"
    )
    box = bounding_box(shape)
    assert box.low[1] == pytest.approx(0.0005, abs=1e-5)
    assert box.high[1] == pytest.approx(0.0705, abs=1e-5)


def test_extrude_scale_lowers_and_bounds() -> None:
    (shape,) = _shapes("part f { geometry = extrude(rect(10mm, 10mm), 10mm, scale = 0.5) }")
    assert isinstance(shape, Extrude)
    assert to_json(shape)["scale"] == "1/2"
    box = bounding_box(shape)
    assert box.high == pytest.approx((0.005, 0.005, 0.01))
    assert not box.exact
    (plain,) = _shapes("part f { geometry = extrude(rect(10mm, 10mm), 10mm) }")
    assert "scale" not in to_json(plain)


def test_extrude_scale_must_be_positive() -> None:
    result = compile_ok("part f { geometry = extrude(rect(1mm, 1mm), 1mm, scale = 0) }")
    assert result.typed is not None
    (lowered,) = lower_program(result.typed)
    assert [d.code for d in lowered.diagnostics] == ["E_GEOM_NON_POSITIVE"]
    assert (
        "Scalar"
        in only_error("part f { geometry = extrude(rect(1mm, 1mm), 1mm, scale = 2mm) }").message
    )
