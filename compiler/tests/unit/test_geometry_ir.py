"""GEOM-001: lowering of typed part geometry to the Geometry IR (no CAD kernel)."""

from __future__ import annotations

import math
from fractions import Fraction
from pathlib import Path

import pytest

from ptahcad.api import check_file, check_source
from ptahcad.geometry.ir import (
    Box,
    Cylinder,
    Difference,
    Intersection,
    Rotate,
    Sphere,
    Translate,
    Union,
    bounding_box,
    primitive_volume,
    to_json,
)
from ptahcad.geometry.lower import LoweredPart, lower_part, lower_program

EXAMPLES = Path(__file__).resolve().parents[2] / "examples"


def lower(source: str, assignment: dict[str, Fraction] | None = None) -> LoweredPart:
    result = check_source(source, "t.ptah")
    assert result.ok, result.render()
    assert result.typed is not None
    (part,) = lower_program(result.typed, assignment)
    return part


def test_plate_lowers_to_box_minus_two_translated_cylinders() -> None:
    result = check_file(EXAMPLES / "plate.ptah")
    assert result.typed is not None
    (part,) = lower_program(result.typed)
    assert part.ok
    assert part.shape == Difference(
        Box(Fraction(1, 25), Fraction(1, 50), Fraction(3, 1000)),
        (
            Translate(Cylinder(Fraction(3, 2000), Fraction(3, 1000)), (Fraction(-3, 200), 0, 0)),
            Translate(Cylinder(Fraction(3, 2000), Fraction(3, 1000)), (Fraction(3, 200), 0, 0)),
        ),
    )
    # Spans are carried for diagnostics but do not take part in equality ...
    assert isinstance(part.shape, Difference)
    assert part.shape.span is not None
    assert part.shape.span.line == 17


def test_values_are_exact_si() -> None:
    part = lower("part p { geometry = box(40mm, 20mm, 3mm) }")
    assert isinstance(part.shape, Box)
    assert part.shape.width == Fraction(1, 25)
    assert isinstance(part.shape.width, Fraction)


def test_json_is_versioned_and_exact() -> None:
    part = lower("part p { geometry = translate(sphere(1mm), (1mm, 0mm, 0mm)) }")
    assert part.shape is not None
    assert to_json(part.shape) == {
        "node": "translate",
        "offset": ["1/1000", "0", "0"],
        "shape": {"node": "sphere", "radius": "1/1000"},
    }


def test_analytic_volume_and_bounding_box() -> None:
    assert primitive_volume(Box(Fraction(1, 25), Fraction(1, 50), Fraction(3, 1000))) == Fraction(
        3, 1250000
    )
    assert primitive_volume(Cylinder(Fraction(1), Fraction(2))) == pytest.approx(2 * math.pi)
    assert primitive_volume(Sphere(Fraction(1))) == pytest.approx(4 / 3 * math.pi)
    assert primitive_volume(Translate(Sphere(Fraction(1)), (0, 0, 0))) == pytest.approx(
        4 / 3 * math.pi
    )
    assert primitive_volume(Union((Sphere(Fraction(1)), Sphere(Fraction(1))))) is None
    box = bounding_box(Translate(Box(2, 4, 6), (1, 0, 0)))
    assert box.low == (0.0, -2.0, -3.0)
    assert box.high == (2.0, 2.0, 3.0)
    assert box.exact
    assert box.size == (2.0, 4.0, 6.0)
    assert bounding_box(Cylinder(1, 2)).size == (2.0, 2.0, 2.0)
    assert bounding_box(Sphere(1)).exact


def test_bounding_box_of_rotations_and_csg() -> None:
    quarter = bounding_box(Rotate(Box(2, 4, 6), math.pi / 2, (0, 0, 1)))
    assert quarter.size == pytest.approx((4.0, 2.0, 6.0))
    assert quarter.exact
    eighth = bounding_box(Rotate(Box(2, 2, 2), math.pi / 4, (0, 0, 1)))
    assert eighth.size[0] == pytest.approx(2 * math.sqrt(2))
    assert not eighth.exact
    union = bounding_box(Union((Box(2, 2, 2), Translate(Box(2, 2, 2), (4, 0, 0)))))
    assert union.size == (6.0, 2.0, 2.0)
    assert not union.exact
    inter = bounding_box(Intersection((Box(2, 2, 2), Translate(Box(2, 2, 2), (1, 0, 0)))))
    assert inter.size == (1.0, 2.0, 2.0)
    assert bounding_box(Difference(Box(2, 2, 2), (Sphere(1),))).size == (2.0, 2.0, 2.0)


def test_lets_holding_solids_are_shared() -> None:
    part = lower(
        "let hole = cylinder(1mm, 3mm)\n"
        "part p { geometry = difference(box(10mm, 10mm, 3mm), hole,"
        " translate(hole, (3mm, 0mm, 0mm))) }"
    )
    assert isinstance(part.shape, Difference)
    first, second = part.shape.tools
    assert isinstance(second, Translate)
    assert first is second.shape


def test_rotate_defaults_to_z_and_accepts_an_axis() -> None:
    part = lower(
        "part p { geometry = union(rotate(box(1mm,1mm,1mm), 90deg),"
        " rotate(box(1mm,1mm,1mm), 45deg, X)) }"
    )
    assert isinstance(part.shape, Union)
    a, b = part.shape.shapes
    assert isinstance(a, Rotate)
    assert isinstance(b, Rotate)
    assert tuple(float(v) for v in a.axis) == (0.0, 0.0, 1.0)
    assert a.angle == pytest.approx(math.pi / 2)
    assert tuple(float(v) for v in b.axis) == (1.0, 0.0, 0.0)


def test_intersection_and_parameters_through_lets() -> None:
    part = lower(
        "param r: Length = 2mm\nlet d = 2 * r\n"
        "part p { geometry = intersection(sphere(r), box(d, d, d)) }"
    )
    assert part.shape == Intersection(
        (Sphere(Fraction(1, 500)), Box(Fraction(1, 250), Fraction(1, 250), Fraction(1, 250)))
    )


@pytest.mark.parametrize(
    ("geometry", "code"),
    [
        ("box(0mm, 1mm, 1mm)", "E_GEOM_NON_POSITIVE"),
        ("cylinder(1mm, -2mm)", "E_GEOM_NON_POSITIVE"),
        ("sphere(0mm)", "E_GEOM_NON_POSITIVE"),
        ("rotate(box(1mm,1mm,1mm), 10deg, (0, 0, 0))", "E_GEOM_ZERO_AXIS"),
    ],
)
def test_invalid_geometry_is_a_diagnostic(geometry: str, code: str) -> None:
    part = lower(f"part p {{ geometry = {geometry} }}")
    assert not part.ok
    assert [d.code for d in part.diagnostics] == [code]
    assert part.diagnostics[0].span is not None


def test_unknowns_need_values() -> None:
    result = check_file(EXAMPLES / "plate_min_width.ptah")
    assert result.typed is not None
    (part,) = lower_program(result.typed)
    (d,) = part.diagnostics
    assert d.code == "E_GEOM_UNRESOLVED_UNKNOWN"
    assert "width" in d.message
    (solved,) = lower_program(result.typed, {"width": Fraction(41, 1000)})
    assert solved.ok
    assert bounding_box(solved.shape).size == pytest.approx((0.041, 0.02, 0.003))  # type: ignore[arg-type]


def test_part_without_geometry() -> None:
    result = check_source("part p { let a = 1mm }", "t.ptah")
    assert result.typed is not None
    lowered = lower_part(result.typed, result.typed.parts[0])
    assert [d.code for d in lowered.diagnostics] == ["E_GEOM_NO_GEOMETRY"]


@pytest.mark.parametrize(
    ("length", "odd", "kept"),
    [
        ("30mm", "false", [0, 2, 4, 6]),  # 7 segments of 30/7 mm, both ends kept
        ("30mm", "true", [1, 3, 5]),
        ("8mm", "true", [1]),  # never fewer than 3 segments
    ],
)
def test_fingers_are_boxes_along_x(length: str, odd: str, kept: list[int]) -> None:
    # fingers() moved from a builtin to the laser.joints library (ADR-022).
    part = lower(
        "import laser.joints\n"
        f"part p {{ geometry = joints.finger_cuts({length}, 5mm, 2mm, 3mm, odd = {odd}) }}"
    )
    assert part.ok, part.diagnostics
    shape = part.shape
    boxes = shape.shapes if isinstance(shape, Union) else (shape,)
    assert len(boxes) == len(kept)
    n = max(3, 2 * math.floor(float(length[:-2]) / 10) + 1)
    size = Fraction(length[:-2]) / 1000 / n
    for k, moved in zip(kept, boxes, strict=True):
        assert isinstance(moved, Translate)
        assert moved.shape == Box(size, Fraction(2, 1000), Fraction(3, 1000))
        assert moved.offset == ((k + Fraction(1, 2)) * size, Fraction(1, 1000), Fraction(3, 2000))


def test_a_gap_widens_each_finger_cut_without_moving_it() -> None:
    def cuts(gap: str) -> list[Translate]:
        part = lower(
            "import laser.joints\n"
            f"part p {{ geometry = joints.finger_cuts(30mm, 5mm, 2mm, 3mm, odd = true{gap}) }}"
        )
        assert part.ok, part.diagnostics
        assert isinstance(part.shape, Union)
        return [cut for cut in part.shape.shapes if isinstance(cut, Translate)]

    tight, loose = cuts(""), cuts(", gap = 0.1mm")
    assert len(tight) == len(loose) == 3
    for a, b in zip(tight, loose, strict=True):
        assert a.offset == b.offset
        assert isinstance(a.shape, Box)
        assert b.shape == Box(a.shape.width + Fraction(2, 10000), a.shape.depth, a.shape.height)
