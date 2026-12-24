"""M6: sketches solved by SolveSpace, revolved or extruded, built and exported."""

from __future__ import annotations

import math
from pathlib import Path

import pytest

pytest.importorskip("python_solvespace", reason="the 'sketch' extra is not installed")
pytest.importorskip("build123d", reason="the 'cad' extra is not installed")

import ptahcad.sketch.solve as sketch_solve
from ptahcad.api import BuildResult, build, check_file, check_source
from ptahcad.diagnostics import Severity
from ptahcad.geometry.ir import ArcSeg, Extrude, LineSeg, Profile, Revolve, bounding_box, to_json
from ptahcad.sketch import solve_sketches

pytestmark = pytest.mark.integration

EXAMPLES = Path(__file__).resolve().parents[2] / "examples"

RECT = """
param w: Length = 20mm
param h: Length = 10mm
sketch outline {{
    point a = ({x0}, 0mm)
    point b = (18mm, 1mm)
    point c = (19mm, 9mm)
    point d = (1mm, 11mm)
    edge ab = line(a, b)
    edge bc = line(b, c)
    edge cd = line(c, d)
    {last}
    constrain a.x == {x0}
    constrain a.y == 0mm
    constrain horizontal(ab)
    constrain vertical(bc)
    constrain horizontal(cd)
    {extra}
    constrain length(ab) == w
    constrain distance(b, c) == h
}}
part plate {{ geometry = {geometry} }}
"""


def rect(
    *,
    x0: str = "0mm",
    last: str = "edge da = line(d, a)",
    extra: str = "constrain vertical(da)",
    geometry: str = "extrude(outline, 3mm)",
) -> str:
    return RECT.format(x0=x0, last=last, extra=extra, geometry=geometry)


def built(source: str) -> BuildResult:
    return build(check_source(source, "test.ptah"), None)


def codes(result: BuildResult) -> list[str]:
    return [d.code for d in result.diagnostics]


def volume(result: BuildResult) -> float:
    (part,) = result.parts
    assert part.solid is not None
    return float(part.solid["volume_mm3"])


def test_rectangle_is_solved_and_extruded() -> None:
    result = built(rect())
    assert result.ok, result.render()
    assert volume(result) == pytest.approx(20 * 10 * 3, rel=1e-9)
    typed = check_source(rect()).typed
    assert typed is not None
    (solved,) = solve_sketches(typed)
    assert solved.dof == 0
    assert solved.points["outline.c"] == pytest.approx((0.020, 0.010), abs=1e-12)


CLOCKWISE = """
sketch tri {
    point a = (0mm, 0mm)
    point b = (0mm, 10mm)
    point c = (10mm, 0mm)
    edge ab = line(a, b)
    edge bc = line(b, c)
    edge ca = line(c, a)
    constrain a.x == 0mm
    constrain a.y == 0mm
    constrain b.x == 0mm
    constrain b.y == 10mm
    constrain c.x == 10mm
    constrain c.y == 0mm
}
part p { geometry = extrude(tri, 4mm) }
"""


def test_clockwise_profile_extrudes_along_plus_z() -> None:
    # Regression: a clockwise profile was extruded along -Z, so a tool cut
    # nothing where it was written to cut.
    result = built(CLOCKWISE)
    assert result.ok, result.render()
    (part,) = result.parts
    assert part.solid is not None
    assert volume(result) == pytest.approx(10 * 10 / 2 * 4, rel=1e-9)
    assert part.solid["bbox_min_mm"][2] == pytest.approx(0, abs=1e-9)
    assert part.solid["bbox_max_mm"][2] == pytest.approx(4, abs=1e-9)


def test_knob_example_matches_the_analytic_volume(tmp_path: Path) -> None:
    result = build(check_file(EXAMPLES / "handle.ptah"), tmp_path)
    assert result.ok, result.render()
    # Stem r = 1.9 mm, h = 4 mm; disc r = 12 mm, h = 4 mm; spherical cap of a
    # 14 mm sphere whose centre sits sqrt(14^2 - 12^2) below the rim top.
    cap_h = 14 - math.sqrt(14**2 - 12**2)
    expected = (
        math.pi * 1.9**2 * 4 + math.pi * 12**2 * 4 + math.pi * cap_h**2 * (3 * 14 - cap_h) / 3
    )
    assert volume(result) == pytest.approx(expected, rel=1e-6)
    (part,) = result.parts
    assert part.solid is not None
    assert part.solid["bbox_max_mm"][2] == pytest.approx(8 + cap_h, abs=1e-6)
    assert (tmp_path / "knob.stl").exists()
    assert (tmp_path / "knob.step").exists()


def test_arcs_and_tangency() -> None:
    source = """
    sketch stadium {
        point o = (0mm, 0mm)
        point p = (9mm, 0mm)
        point c = (10mm, 4mm)
        point q = (11mm, 10mm)
        point s = (0mm, 11mm)
        edge bottom = line(o, p)
        edge bend = arc(c, p, q)
        edge top = line(q, s)
        edge back = line(s, o)
        constrain o.x == 0mm
        constrain o.y == 0mm
        constrain horizontal(bottom)
        constrain tangent(bottom, bend)
        constrain tangent(bend, top)
        constrain horizontal(top)
        constrain vertical(back)
        constrain length(bottom) == 10mm
        constrain radius(bend) == 5mm
    }
    part slab { geometry = extrude(stadium, 1mm) }
    """
    result = built(source)
    assert result.ok, result.render()
    assert volume(result) == pytest.approx(10 * 10 + math.pi * 25 / 2, rel=1e-6)


def test_quarter_disc_with_perpendicular_edges() -> None:
    source = """
    sketch quarter {
        point c = (0mm, 0mm)
        point a = (9mm, 1mm)
        point b = (1mm, 11mm)
        edge ca = line(c, a)
        edge k = arc(c, a, b)
        edge bc = line(b, c)
        constrain c.x == 0mm
        constrain c.y == 0mm
        constrain horizontal(ca)
        constrain perpendicular(ca, bc)
        constrain length(ca) == 10mm
    }
    part q { geometry = revolve(quarter, 90deg) }
    """
    result = built(source)
    assert result.ok, result.render()
    # A quarter disc revolved by a quarter turn about its straight vertical edge:
    # one eighth of a sphere of radius 10 mm.
    assert volume(result) == pytest.approx(4 / 3 * math.pi * 1000 / 8, rel=1e-6)


def test_point_on_line_and_equal_lengths() -> None:
    source = """
    sketch plate {
        point a = (0mm, 0mm) point m = (9mm, 1mm) point b = (19mm, -1mm)
        point c = (21mm, 9mm) point d = (1mm, 11mm)
        edge am = line(a, m) edge mb = line(m, b) edge bc = line(b, c)
        edge cd = line(c, d) edge da = line(d, a)
        constrain a.x == 0mm constrain a.y == 0mm
        constrain horizontal(am)
        constrain on(b, am)
        constrain length(am) == 10mm
        constrain equal(am, mb)
        constrain vertical(bc) constrain vertical(da) constrain horizontal(cd)
        constrain length(bc) == 10mm
    }
    part p { geometry = extrude(plate, 1mm) }
    """
    result = built(source)
    assert result.ok, result.render()
    assert volume(result) == pytest.approx(200, rel=1e-9)


def test_point_on_arc_vesica() -> None:
    # Two circles of radius 10 mm, each centre on the other circle.
    source = """
    sketch lens {
        point c1 = (0mm, 0mm) point c2 = (9mm, 0mm)
        point a = (5mm, 8mm) point b = (5mm, -8mm)
        edge right = arc(c1, b, a)
        edge left = arc(c2, a, b)
        constrain c1.x == 0mm constrain c1.y == 0mm constrain c2.y == 0mm
        constrain radius(right) == 10mm
        constrain on(c2, right)
        constrain on(c1, left)
    }
    part p { geometry = extrude(lens, 1mm) }
    """
    result = built(source)
    assert result.ok, result.render()
    assert volume(result) == pytest.approx((2 * math.pi / 3 - math.sqrt(3) / 2) * 100, rel=1e-6)


def test_point_coordinates_equal() -> None:
    source = rect(extra="constrain d.x == a.x")
    result = built(source)
    assert result.ok, result.render()
    assert volume(result) == pytest.approx(600, rel=1e-9)


def test_parallel_lines() -> None:
    source = rect(extra="constrain parallel(da, bc)\nconstrain a.x == d.x")
    result = built(source)
    assert "E_SKETCH_INCONSISTENT" in codes(result) or result.ok


def test_underconstrained_sketch_warns_and_builds() -> None:
    result = built(rect(extra=""))
    assert result.ok, result.render()
    warnings = [d for d in result.diagnostics if d.severity is Severity.WARNING]
    assert [d.code for d in warnings] == ["W_SKETCH_UNDERCONSTRAINED"]


def test_inconsistent_sketch_names_the_culprits() -> None:
    result = built(rect(extra="constrain vertical(da)\nconstrain length(cd) == 25mm"))
    found = [d for d in result.diagnostics if d.code.startswith("E_SKETCH_IN")]
    assert [d.code for d in found] == ["E_SKETCH_INCONSISTENT"]
    assert found[0].related
    assert "E_SKETCH_NOT_SOLVED" in codes(result)


def test_open_profile() -> None:
    result = built(rect(last="", extra=""))
    assert "E_SKETCH_OPEN_PROFILE" in codes(result)
    assert "E_SKETCH_NOT_SOLVED" in codes(result)


def test_two_loops_are_not_one_profile() -> None:
    source = rect().replace(
        "edge da = line(d, a)",
        "edge da = line(d, a)\n point e = (30mm, 0mm) point f = (31mm, 0mm) point g = (30mm, 1mm)"
        "\n edge ef = line(e, f) edge fg = line(f, g) edge ge = line(g, e)",
    )
    result = built(source)
    assert "E_SKETCH_OPEN_PROFILE" in codes(result)


def test_degenerate_line() -> None:
    source = rect(extra="constrain vertical(da)\nconstrain d.y == a.y")
    result = built(source)
    assert {"E_SKETCH_DEGENERATE", "E_SKETCH_INCONSISTENT"} & set(codes(result))


def test_zero_radius_arc() -> None:
    source = """
    sketch s {
        point c = (0mm, 0mm) point a = (0mm, 0mm) point b = (1mm, 1mm)
        edge k = arc(c, a, b) edge l = line(b, a)
        constrain c.x == 0mm constrain c.y == 0mm
        constrain a.x == 0mm constrain a.y == 0mm
    }
    part p { geometry = extrude(s, 1mm) }
    """
    # SolveSpace may reject the collapsed arc before the profile check sees it.
    assert {"E_SKETCH_DEGENERATE", "E_SKETCH_INCONSISTENT"} & set(codes(built(source)))


def test_negative_dimension() -> None:
    source = rect().replace("length(ab) == w", "length(ab) == -w")
    assert "E_GEOM_NON_POSITIVE" in codes(built(source))


def test_revolved_profile_must_not_cross_the_axis() -> None:
    result = built(rect(x0="-5mm", geometry="revolve(outline, 360deg)"))
    assert "E_SKETCH_CROSSES_AXIS" in codes(result)


@pytest.mark.parametrize("angle", ["0deg", "400deg"])
def test_revolution_angle_range(angle: str) -> None:
    result = built(rect(geometry=f"revolve(outline, {angle})"))
    assert "E_GEOM_NON_POSITIVE" in codes(result)


def test_partial_revolution() -> None:
    result = built(rect(x0="5mm", geometry="revolve(outline, 180deg)"))
    assert result.ok, result.render()
    expected = math.pi * (25**2 - 5**2) * 10 / 2
    assert volume(result) == pytest.approx(expected, rel=1e-6)


def test_solver_missing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sketch_solve, "_load_solver", lambda: None)
    result = built(rect())
    assert "E_SKETCH_SOLVER_MISSING" in codes(result)


def test_ir_json_and_bounding_boxes() -> None:
    profile = Profile(
        "p",
        (
            LineSeg((0.0, 0.0), (0.01, 0.0)),
            ArcSeg((0.0, 0.0), (0.01, 0.0), (0.0, 0.01)),
            LineSeg((0.0, 0.01), (0.0, 0.0)),
        ),
    )
    assert profile.extent() == pytest.approx((0.0, 0.0, 0.01, 0.01))
    revolved = Revolve(profile, math.pi)
    assert to_json(revolved)["profile"]["segments"][1] == {
        "arc": [["0.0", "0.0"], ["0.01", "0.0"], ["0.0", "0.01"]]
    }
    box = bounding_box(revolved)
    assert box.high == pytest.approx((0.01, 0.01, 0.01))
    extruded = bounding_box(Extrude(profile, 0.002))
    assert extruded.exact
    assert extruded.size == pytest.approx((0.01, 0.01, 0.002))
    assert to_json(Extrude(profile, 0.002))["node"] == "extrude"


def test_tangent_between_two_lines_is_refused() -> None:
    result = built(rect(extra="constrain tangent(ab, cd)"))
    assert "E_SKETCH_UNSUPPORTED_CONSTRAINT" in codes(result)


def test_tangent_needs_a_shared_endpoint() -> None:
    source = """
    sketch s {
        point o = (0mm, 0mm) point p = (10mm, 0mm) point c = (10mm, 5mm)
        point q = (10mm, 10mm) point r = (0mm, 10mm)
        edge bottom = line(o, p) edge bend = arc(c, p, q)
        edge top = line(q, r) edge back = line(r, o)
        constrain tangent(bend, back)
    }
    part slab { geometry = extrude(s, 1mm) }
    """
    assert "E_SKETCH_UNSUPPORTED_CONSTRAINT" in codes(built(source))
