"""GEOM-002/003: the build123d backend, validity checks and exports."""

from __future__ import annotations

import math
from fractions import Fraction
from pathlib import Path

import pytest

pytest.importorskip("build123d", reason="the 'cad' extra is not installed")

from ptahcad.api import BuildResult, build, check_file, check_source
from ptahcad.backends.build123d import export_3mf, export_step, export_stl, realise, validate
from ptahcad.backends.build123d.export import _read_stl
from ptahcad.geometry import font
from ptahcad.geometry.ir import (
    Box,
    Cylinder,
    Difference,
    Intersection,
    Rotate,
    Shape,
    Sphere,
    Translate,
    Union,
)

EXAMPLES = Path(__file__).resolve().parents[2] / "examples"
PLATE_VOLUME_MM3 = 40 * 20 * 3 - 2 * math.pi * 1.5**2 * 3


def plate_solid() -> BuildResult:
    result = check_file(EXAMPLES / "plate.ptah")
    built = build(result, None)
    assert built.ok, built.render()
    return built


def test_plate_volume_and_bounding_box() -> None:
    (part,) = plate_solid().parts
    solid = part.solid
    assert solid is not None
    assert solid["valid"]
    assert solid["closed"]
    assert solid["solids"] == 1
    assert solid["volume_mm3"] == pytest.approx(PLATE_VOLUME_MM3, rel=1e-6)
    assert solid["bbox_min_mm"] == pytest.approx([-20, -10, -1.5], abs=1e-6)
    assert solid["bbox_max_mm"] == pytest.approx([20, 10, 1.5], abs=1e-6)
    assert solid["cylindrical_faces"] == 2


def test_primitives_and_csg_volumes() -> None:
    mm = Fraction(1, 1000)
    cases: list[tuple[Shape, float]] = [
        (Sphere(10 * mm), 4 / 3 * math.pi * 1000),
        (Cylinder(2 * mm, 5 * mm), math.pi * 4 * 5),
        (
            Union(
                (
                    Box(10 * mm, 10 * mm, 10 * mm),
                    Translate(Box(10 * mm, 10 * mm, 10 * mm), (5 * mm, 0, 0)),
                )
            ),
            1500,
        ),
        (Difference(Box(10 * mm, 10 * mm, 10 * mm), (Box(5 * mm, 20 * mm, 20 * mm),)), 500),
        (Rotate(Box(10 * mm, 20 * mm, 30 * mm), math.pi / 2, (0, 0, 1)), 6000),
    ]
    for shape, volume in cases:
        realised = realise(shape)
        assert realised.ok
        assert realised.part is not None
        report = validate(realised.part)
        assert report.volume_mm3 == pytest.approx(volume, rel=1e-6), shape
    rotated = validate(realise(cases[-1][0]).part)  # type: ignore[arg-type]
    assert rotated.size_mm == pytest.approx((20, 10, 30), abs=1e-6)


def test_disjoint_union_is_reported_as_a_warning() -> None:
    mm = Fraction(1, 1000)
    shape = Union((Box(mm, mm, mm), Translate(Box(mm, mm, mm), (10 * mm, 0, 0))))
    realised = realise(shape)
    assert realised.part is not None
    report = validate(realised.part)
    assert [d.code for d in report.diagnostics] == ["W_GEOM_DISCONNECTED"]


def test_empty_result_is_an_error() -> None:
    mm = Fraction(1, 1000)
    result = check_source(
        "part p { geometry = difference(box(1mm, 1mm, 1mm), box(5mm, 5mm, 5mm)) }", "t.ptah"
    )
    built = build(result, None)
    assert "E_GEOM_EMPTY" in [d.code for d in built.diagnostics]
    assert mm  # keep the unit alias used above


def test_step_reimport_keeps_one_analytic_solid(tmp_path: Path) -> None:
    realised = realise(_plate_shape())
    assert realised.part is not None
    report = export_step(realised.part, tmp_path / "plate.step")
    assert report.ok, report.to_json()
    assert report.reimported is not None
    assert report.reimported.solids == 1
    assert report.reimported.cylindrical_faces == 2  # not a triangulated shell
    assert report.reimported.volume_mm3 == pytest.approx(PLATE_VOLUME_MM3, rel=1e-6)


def test_stl_is_watertight_and_matches(tmp_path: Path) -> None:
    realised = realise(_plate_shape())
    assert realised.part is not None
    report = export_stl(realised.part, tmp_path / "plate.stl")
    assert report.ok, report.to_json()
    assert report.detail["non_manifold_edges"] == 0
    assert report.detail["triangles"] > 12
    assert report.reimported is not None
    assert report.reimported.size_mm == pytest.approx((40, 20, 3), abs=2e-3)


def test_stl_is_byte_deterministic(tmp_path: Path) -> None:
    result = check_file(EXAMPLES / "plate.ptah")
    build(result, tmp_path / "a", formats=("stl",))
    build(result, tmp_path / "b", formats=("stl",))
    assert (tmp_path / "a" / "plate.stl").read_bytes() == (
        tmp_path / "b" / "plate.stl"
    ).read_bytes()


def test_step_is_deterministic_apart_from_the_header(tmp_path: Path) -> None:
    result = check_file(EXAMPLES / "plate.ptah")
    build(result, tmp_path / "a", formats=("step",))
    build(result, tmp_path / "b", formats=("step",))

    def body(p: Path) -> list[str]:
        return [
            line
            for line in p.read_text().splitlines()
            if not line.startswith("FILE_NAME")  # carries a timestamp
        ]

    assert body(tmp_path / "a" / "plate.step") == body(tmp_path / "b" / "plate.step")


def test_unknown_part_is_reported() -> None:
    built = build(check_file(EXAMPLES / "plate.ptah"), None, part="nope")
    assert [d.code for d in built.diagnostics] == ["E_UNKNOWN_PART"]


def _plate_shape() -> Shape:
    mm = Fraction(1, 1000)
    hole = Cylinder(Fraction(3, 2) * mm, 3 * mm)
    return Difference(
        Box(40 * mm, 20 * mm, 3 * mm),
        (Translate(hole, (-15 * mm, 0, 0)), Translate(hole, (15 * mm, 0, 0))),
    )


def test_intersection_volume() -> None:
    mm = Fraction(1, 1000)
    shape = Intersection(
        (Box(10 * mm, 10 * mm, 10 * mm), Translate(Box(10 * mm, 10 * mm, 10 * mm), (5 * mm, 0, 0)))
    )
    realised = realise(shape)
    assert realised.part is not None
    assert validate(realised.part).volume_mm3 == pytest.approx(500, rel=1e-6)


def test_ascii_stl_is_read_by_the_watertight_check(tmp_path: Path) -> None:
    path = tmp_path / "t.stl"
    tri = [((0, 0, 0), (1, 0, 0), (0, 1, 0)), ((0, 0, 0), (0, 1, 0), (0, 0, 1))]
    lines = ["solid t"]
    for t in tri:
        lines += ["facet normal 0 0 0", "outer loop"]
        lines += [f"vertex {x} {y} {z}" for x, y, z in t]
        lines += ["endloop", "endfacet"]
    path.write_text("\n".join([*lines, "endsolid t"]))
    count, edges = _read_stl(path)
    assert count == 2
    assert sum(1 for n in edges.values() if n != 2) == 4  # an open surface


def test_3mf_export_reimports_one_and_several_solids(tmp_path: Path) -> None:
    import build123d as bd  # noqa: PLC0415

    one = export_3mf(bd.Box(10, 20, 30) - bd.Cylinder(3, 40), tmp_path / "one.3mf")
    assert one.ok, one.diagnostics
    assert one.format == "3mf"
    two = bd.Compound([bd.Box(5, 5, 5), bd.Pos(20, 0, 0) * bd.Box(5, 5, 5)])
    report = export_3mf(two, tmp_path / "two.3mf")
    assert report.ok, report.diagnostics
    assert report.reimported is not None
    assert report.reimported.bbox_max_mm[0] == pytest.approx(22.5, abs=0.01)


def test_text_is_the_ink_of_its_letters_extruded() -> None:
    result = check_source('part p { geometry = text("Noël 80", 10mm, 2mm) }', "t.ptah")
    built = build(result, None)
    solid = built.parts[0].solid
    assert solid is not None
    assert solid["valid"]
    assert solid["closed"]
    ink = 0.0  # shoelace over strokes and holes, for capitals 10 mm high
    for stroke, holes in font.layout("Noël 80"):
        for outline in (stroke, *holes):
            following = (*outline[1:], outline[0])
            ink += (
                sum(
                    float(a[0] * b[1] - b[0] * a[1])
                    for a, b in zip(outline, following, strict=True)
                )
                / 2
                * 10**2
            )
    assert solid["volume_mm3"] == pytest.approx(2 * ink, rel=1e-6)
