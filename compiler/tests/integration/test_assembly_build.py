"""Milestone 4: assembled geometry, interference on a pose grid, assembly STEP."""

from __future__ import annotations

from pathlib import Path

import pytest

pytest.importorskip("build123d", reason="the 'cad' extra is not installed")

import build123d as bd

from ptahcad.api import build, check_file, check_source

EXAMPLES = Path(__file__).resolve().parents[2] / "examples"


def test_hinge_builds_without_interference(tmp_path: Path) -> None:
    built = build(check_file(EXAMPLES / "hinge.ptah"), tmp_path)
    assert built.ok, built.render()
    (a,) = built.assemblies
    assert a["export"]["solids"] == 2
    poses = [c["pose"] for c in a["interference"]]
    assert poses == [{"rest": "all joints at 0"}, {"pivot": "-90 deg"}, {"pivot": "90 deg"}]
    assert all(c["interference_mm3"] == 0 for c in a["interference"])
    step = bd.import_step(str(tmp_path / "hinge.step"))
    bb = step.bounding_box()
    # The arm lies on the base: from the foot (z = 0) to the arm's top (z = 15 mm).
    assert pytest.approx((0, 15), abs=1e-6) == (bb.min.Z, bb.max.Z)
    assert pytest.approx(75, abs=1e-6) == bb.max.X


def test_two_servo_arm_builds(tmp_path: Path) -> None:
    built = build(check_file(EXAMPLES / "two_servo_arm.ptah"), tmp_path)
    assert built.ok, built.render()
    (a,) = built.assemblies
    assert a["export"]["solids"] == 4
    assert len(a["interference"]) == 5 * 5  # 5 poses x 5 pairs of different bodies
    assert all(c["interference_mm3"] == 0 for c in a["interference"])


def test_interference_is_reported_at_the_pose_where_it_happens() -> None:
    # The arm's hub sits 5 mm inside the base: they overlap at every pose.
    source = check_file(EXAMPLES / "hinge.ptah").source.replace(
        "interface pivot = output(origin = (0mm, 0mm, base_height / 2))",
        "interface pivot = output(origin = (0mm, 0mm, 0mm))",
    )
    built = build(check_source(source, "overlap.ptah"), None)
    warnings = [d for d in built.diagnostics if d.code == "W_ASM_INTERFERENCE"]
    assert len(warnings) == 3
    assert "overlap by" in warnings[0].message
    assert warnings[0].subjects == ("b", "a")
    (a,) = built.assemblies
    # Overlap of the 80 x 10 x 5 mm arm with the base, inside |x|, |y| <= 20 mm.
    volumes = {tuple(c["pose"].items()): c["interference_mm3"] for c in a["interference"]}
    assert volumes[(("rest", "all joints at 0"),)] == pytest.approx(25 * 10 * 5)


def test_components_without_geometry_are_skipped() -> None:
    source = (
        "component c { interface m = mount(axis = (0, 0, -1))\ninterface s = output() }\n"
        "part p { geometry = box(1mm, 1mm, 1mm)\ninterface b = bore(origin = (0mm, 0mm, -0.5mm),"
        " axis = (0, 0, -1)) }\n"
        "assembly a { instance c1 = c\ninstance p1 = p\nground c1.m\n"
        "joint j = revolute(c1.s, p1.b, (-1deg, 1deg)) }"
    )
    built = build(check_source(source, "t.ptah"), None)
    assert built.ok, built.render()
    assert [p.name for p in built.parts] == ["p"]
    (a,) = built.assemblies
    assert a["interference"] == []
