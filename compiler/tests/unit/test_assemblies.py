"""Milestone 4: assemblies in the DSL, checked and lowered to the System IR."""

from __future__ import annotations

import math
from fractions import Fraction
from pathlib import Path

import pytest

from ptahcad.api import check_file, check_source, kinematics
from ptahcad.assembly import lower_assemblies
from ptahcad.assembly.lower import align_z
from ptahcad.ir import InterfaceRef, deg
from ptahcad.semantic.typed import TAssembly, TRef
from ptahcad.syntax.parser import parse

EXAMPLES = Path(__file__).resolve().parents[2] / "examples"

PARTS = """
part base {
    geometry = box(40mm, 40mm, 10mm)
    interface foot = mount(origin = (0mm, 0mm, -5mm), axis = (0, 0, -1))
    interface pivot = output(origin = (0mm, 0mm, 5mm))
}
part arm {
    geometry = translate(box(80mm, 10mm, 5mm), (35mm, 0mm, 2.5mm))
    interface hub = bore(axis = (0, 0, -1))
    interface tip = mount(origin = (75mm, 0mm, 5mm))
}
"""


def codes(source: str) -> list[str]:
    return [d.code for d in check_source(source, "t.ptah").diagnostics]


def assembly(body: str, extra: str = "") -> TAssembly:
    result = check_source(PARTS + extra + "assembly a {\n" + body + "\n}", "t.ptah")
    assert result.ok, result.render()
    assert result.typed is not None
    (a,) = result.typed.assemblies
    return a


def lowered(body: str, extra: str = ""):  # type: ignore[no-untyped-def]
    result = check_source(PARTS + extra + "assembly a {\n" + body + "\n}", "t.ptah")
    assert result.ok, result.render()
    assert result.typed is not None
    (low,) = lower_assemblies(result.typed)
    return low


HINGE = (
    "instance b = base\ninstance r = arm\nground b.foot\n"
    "joint j = revolute(b.pivot, r.hub, (-90deg, 90deg))"
)


# ---- syntax and typing --------------------------------------------------------


def test_assembly_syntax_round_trip() -> None:
    parsed = parse(PARTS + "assembly a {\n" + HINGE + "\n}", "t.ptah")
    assert parsed.diagnostics == ()
    assert parsed.program is not None
    kinds = [type(i).__name__ for i in parsed.program.items[-1].items]  # type: ignore[union-attr]
    assert kinds == ["Instance", "Instance", "Ground", "Joint"]


def test_typed_assembly() -> None:
    a = assembly(HINGE)
    assert [(i.name, i.part) for i in a.instances] == [("b", "base"), ("r", "arm")]
    assert a.ground is not None
    assert (a.ground.instance, a.ground.interface) == ("b", "foot")
    (j,) = a.joints
    assert (j.kind, j.parent.instance, j.child.interface) == ("revolute", "b", "hub")
    assert j.limits is not None


def test_interfaces_are_typed_with_defaults() -> None:
    result = check_source(PARTS, "t.ptah")
    assert result.typed is not None
    arm = next(p for p in result.typed.parts if p.symbol.name == "arm")
    hub = arm.interfaces[0]
    assert (hub.name, hub.kind) == ("hub", "bore")
    assert isinstance(hub.origin, TRef)
    assert hub.origin.symbol.name == "ORIGIN"  # default argument


@pytest.mark.parametrize(
    ("body", "code"),
    [
        ("instance b = bse\nground b.foot", "E_UNKNOWN_PART_REF"),
        ("instance b = base\ninstance b = arm\nground b.foot", "E_DUPLICATE_NAME"),
        ("instance b = base", "E_ASM_NO_GROUND"),
        ("instance b = base\nground b.foot\nground b.pivot", "E_ASM_MULTIPLE_GROUND"),
        ("instance b = base\nground b", "E_ASM_EXPECTED_INTERFACE"),
        ("instance b = base\nground c.foot", "E_ASM_UNKNOWN_INSTANCE"),
        ("instance b = base\nground b.fot", "E_ASM_UNKNOWN_INTERFACE"),
        ("instance b = base\nground b.foot\njoint j = hinge(b.foot)", "E_ASM_JOINT_KIND"),
        ("instance b = base\nground b.foot\njoint j = 3", "E_ASM_JOINT_KIND"),
        ("instance b = base\nground b.foot\njoint j = fixed(b.foot)", "E_ARGUMENT_COUNT"),
        (
            "instance b = base\ninstance r = arm\nground b.foot\n"
            "joint j = fixed(b.pivot, r.hub, (1deg, 2deg))",
            "E_ARGUMENT_COUNT",
        ),
        (
            "instance b = base\ninstance r = arm\nground b.foot\n"
            "joint j = revolute(b.pivot, r.hub, (1mm, 2mm))",
            "E_ASM_JOINT_LIMITS",
        ),
        (
            "instance b = base\ninstance r = arm\nground b.foot\n"
            "joint j = revolute(b.pivot, r.hub, 1deg)",
            "E_ASM_JOINT_LIMITS",
        ),
        (
            "instance b = base\ninstance r = arm\nground b.foot\n"
            "joint j = fixed(b.pivot, r.hub)\njoint j = fixed(b.foot, r.tip)",
            "E_DUPLICATE_NAME",
        ),
    ],
)
def test_assembly_errors_have_codes(body: str, code: str) -> None:
    found = codes(PARTS + "assembly a {\n" + body + "\n}")
    assert code in found, found


def test_assembly_error_messages_suggest_names() -> None:
    result = check_source(PARTS + "assembly a {\ninstance b = base\nground b.fot\n}", "t.ptah")
    (d,) = result.diagnostics
    assert d.hint == "did you mean 'foot'?"
    assert "available: foot, pivot" in d.message
    assert d.span is not None
    assert d.span.line == PARTS.count("\n") + 3


def test_named_joint_arguments() -> None:
    a = assembly(
        "instance b = base\ninstance r = arm\nground b.foot\n"
        "joint j = revolute(child = r.hub, parent = b.pivot, limits = (-1deg, 1deg))"
    )
    assert a.joints[0].parent.interface == "pivot"


def test_limits_must_not_depend_on_unknowns() -> None:
    found = codes(
        "unknown q: Angle in [0deg, 10deg]\nrequire q >= 1deg\nminimize q\n"
        + PARTS
        + "assembly a {\ninstance b = base\ninstance r = arm\nground b.foot\n"
        "joint j = revolute(b.pivot, r.hub, (-q, q))\n}"
    )
    assert "E_ASM_JOINT_LIMITS" in found


def test_interface_errors() -> None:
    assert "E_DUPLICATE_INTERFACE" in codes(
        "part p { geometry = sphere(1mm)\ninterface a = mount()\ninterface a = mount() }"
    )
    assert "E_NOT_AN_INTERFACE" in codes("part p { geometry = sphere(1mm)\ninterface a = 3mm }")
    assert "E_ZERO_AXIS" in codes(
        "part p { geometry = sphere(1mm)\ninterface a = mount(axis = (0, 0, 0)) }"
    )
    assert "E_MEMBER_OUTSIDE_ASSEMBLY" in codes("let x = a.b")


def test_components_may_omit_geometry_but_parts_may_not() -> None:
    assert codes("component c { interface m = mount() }") == []
    assert codes("part c { interface m = mount() }") == ["E_MISSING_GEOMETRY"]


def test_new_keywords_are_reserved() -> None:
    for word in ("component", "interface", "assembly", "instance", "ground", "joint"):
        assert "E_SYNTAX" in codes(f"let {word} = 1mm")[0]


def test_joint_constructors_are_reserved_names() -> None:
    assert codes("let revolute = 1mm") == ["E_RESERVED_NAME"]


# ---- lowering to the System IR -------------------------------------------------


def test_hinge_kinematics() -> None:
    low = lowered(HINGE)
    assert low.ok
    model = low.model
    assert model.dof == 1
    tip = model.interface_frame(InterfaceRef("r", "tip"))
    assert tip.translation == pytest.approx((0.075, 0.0, 0.015))
    posed = model.pose({"j": deg(90)})
    assert model.interface_frame(InterfaceRef("r", "tip"), posed.placements).translation == (
        pytest.approx((0.0, 0.075, 0.015))
    )
    drives = [r for r in model.relations if r.kind == "drives"]
    assert [(r.source, r.target) for r in drives] == [("instance:b", "joint:j")]


def test_system_ir_errors_get_dsl_spans() -> None:
    low = lowered(
        "instance b = base\ninstance r = arm\nground b.foot\n"
        "joint j = revolute(b.foot, r.tip, (-1deg, 1deg))"
    )
    (d,) = [d for d in low.diagnostics if d.code == "E_IR_INTERFACE_KIND"]
    assert d.span is not None
    assert d.span.line == PARTS.count("\n") + 5
    orphan = lowered("instance b = base\ninstance r = arm\nground b.foot")
    (o,) = orphan.diagnostics
    assert o.code == "E_IR_NOT_ATTACHED"
    assert o.span is not None
    assert o.span.line == PARTS.count("\n") + 3


def test_interfaces_may_depend_on_solved_unknowns() -> None:
    extra = (
        "unknown h: Length in [1mm, 50mm]\nrequire h >= 12mm\nminimize h\n"
        "part post {\ngeometry = box(5mm, 5mm, h)\n"
        "interface foot = mount(origin = (0mm, 0mm, -h / 2), axis = (0, 0, -1))\n"
        "interface top = mount(origin = (0mm, 0mm, h / 2)) }\n"
    )
    result = check_source(
        PARTS + extra + "assembly a {\ninstance p = post\ninstance b = base\nground p.foot\n"
        "joint w = fixed(p.top, b.foot)\n}",
        "t.ptah",
    )
    assert result.typed is not None
    (unsolved,) = lower_assemblies(result.typed)
    assert [d.code for d in unsolved.diagnostics] == ["E_GEOM_UNRESOLVED_UNKNOWN"]
    (solved,) = lower_assemblies(result.typed, {"h": Fraction(12, 1000)})
    assert solved.ok
    assert solved.model is not None
    assert solved.model.rest["b"].translation == pytest.approx((0, 0, 0.017))
    report = kinematics(result)
    assert report.ok
    assert report.assemblies[0]["interfaces"]["b.pivot"]["origin_mm"] == pytest.approx([0, 0, 22])


def test_align_z() -> None:
    assert align_z((0, 0, 1)).close_to(align_z((0, 0, 2)))
    assert align_z((0, 0, -1)).z_axis == pytest.approx((0, 0, -1))
    assert align_z((1, 0, 0)).z_axis == pytest.approx((1, 0, 0))
    tilted = align_z((1, 1, 1)).z_axis
    assert tilted == pytest.approx(tuple(1 / math.sqrt(3) for _ in range(3)))


# ---- the reference examples ----------------------------------------------------------


def test_case_3_hinge_example() -> None:
    result = check_file(EXAMPLES / "hinge.ptah")
    assert result.ok, result.render()
    report = kinematics(result, pose=["pivot=90deg"])
    assert report.ok
    (a,) = report.assemblies
    assert a["graph"]["dof"] == 1
    assert a["interfaces"]["a.tip"]["origin_mm"] == pytest.approx([0, 75, 15])


def test_exp001_arm_in_the_dsl_matches_the_python_system_ir() -> None:
    result = check_file(EXAMPLES / "two_servo_arm.ptah")
    assert result.ok, result.render()
    report = kinematics(result)
    (a,) = report.assemblies
    assert a["graph"]["dof"] == 2
    frames = a["interfaces"]
    # Same numbers as tests/unit/test_system_ir.py and EXP-001 approach C.
    assert frames["base.shaft"]["origin_mm"] == pytest.approx([5.35, 0, 26.7])
    assert frames["elbow.shaft"]["origin_mm"] == pytest.approx([85.35, 0, 56.4])


def test_kinematics_errors() -> None:
    result = check_file(EXAMPLES / "hinge.ptah")
    assert [d.code for d in kinematics(result, assembly="nope").diagnostics] == [
        "E_UNKNOWN_ASSEMBLY"
    ]
    bad = kinematics(result, pose=["pivot=100deg"])
    assert [d.code for d in bad.diagnostics] == ["E_IR_POSE_OUT_OF_LIMITS"]
    assert bad.diagnostics[0].span is not None
    assert [d.code for d in kinematics(result, pose=["pivot"]).diagnostics] == ["E_SET_INVALID"]
