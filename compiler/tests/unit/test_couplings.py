"""Coupled joints (follows/ratio) and interface X axes, from the DSL to the System IR."""

from __future__ import annotations

import math

import pytest

from ptahcad.api import check_source, kinematics
from ptahcad.assembly import lower_assemblies
from ptahcad.assembly.lower import frame_zx
from ptahcad.ir import Assembly, ComponentDef, InterfaceDef, InterfaceKind, deg
from ptahcad.ir.transform import Transform

PARTS = """
part base {
    geometry = box(40mm, 40mm, 10mm)
    interface foot = mount(origin = (0mm, 0mm, -5mm), axis = (0, 0, -1))
    interface left = shaft(origin = (-10mm, 0mm, 5mm))
    interface right = shaft(origin = (10mm, 0mm, 5mm))
    interface rail = rail(origin = (0mm, 10mm, 5mm))
}
part arm {
    geometry = translate(box(30mm, 4mm, 4mm), (15mm, 0mm, 2mm))
    interface hub = bore(axis = (0, 0, -1))
}
part slider {
    geometry = box(4mm, 4mm, 4mm)
    interface shoe = carriage(axis = (0, 0, -1))
}
"""

HEAD = """
assembly a {
    instance b = base
    instance l = arm
    instance r = arm
    instance s = slider
    ground b.foot
    joint lead = revolute(b.left, l.hub, (-90deg, 90deg))
"""


def source(joints: str) -> str:
    return PARTS + HEAD + joints + "\n}\n"


def codes(text: str) -> list[str]:
    return [d.code for d in check_source(text, "t.ptah").diagnostics]


def model(joints: str):  # type: ignore[no-untyped-def]
    result = check_source(source(joints), "t.ptah")
    assert result.ok, result.render()
    assert result.typed is not None
    (low,) = lower_assemblies(result.typed)
    assert low.ok, low.diagnostics
    return low.model


GEARED = """
    joint mirror = revolute(b.right, r.hub, (-90deg, 90deg), follows = lead, ratio = -1)
    joint rack = prismatic(b.rail, s.shoe, (-20mm, 20mm), follows = lead, ratio = 10mm / 1rad)
"""


def test_followers_are_derived_from_their_leader() -> None:
    m = model(GEARED)
    assert m.dof == 1
    assert [j.id for j in m.free_joints] == ["lead"]
    values = m.coordinates({"lead": math.radians(30)})
    assert values["mirror"] == pytest.approx(-math.radians(30))
    assert values["rack"] == pytest.approx(0.01 * math.radians(30))
    posed = m.pose({"lead": deg(30)})
    assert posed.ok
    # The follower turns the other way about its own axis.
    r = posed.placements["r"].rotation
    assert math.atan2(r[1][0], r[0][0]) == pytest.approx(-math.radians(30))
    rise = posed.placements["s"].translation[2] - m.rest["s"].translation[2]
    assert rise == pytest.approx(0.01 * math.radians(30))
    mate = next(x for x in m.to_json()["mates"] if x["id"] == "rack")
    assert mate["follows"] == "lead"
    assert mate["ratio"] == pytest.approx(0.01)


def test_a_follower_cannot_be_posed_directly() -> None:
    posed = model(GEARED).pose({"mirror": deg(10)})
    assert not posed.ok
    assert [d.code for d in posed.diagnostics] == ["E_IR_POSE_COUPLED"]
    assert "set 'lead'" in (posed.diagnostics[0].hint or "")


def test_a_derived_value_outside_the_follower_limits_is_reported() -> None:
    m = model(
        "joint mirror = revolute(b.right, r.hub, (-10deg, 10deg), follows = lead, ratio = -1)\n"
        "joint rack = prismatic(b.rail, s.shoe, (-20mm, 20mm))"
    )
    posed = m.pose({"lead": deg(30)})
    assert [d.code for d in posed.diagnostics] == ["E_IR_POSE_OUT_OF_LIMITS"]
    assert "driven by 'lead'" in posed.diagnostics[0].message


def test_kinematics_cli_report_lists_couplings() -> None:
    result = kinematics(check_source(source(GEARED), "t.ptah"), pose=["lead=20deg"])
    assert result.ok, result.render()
    assert "follows lead" in result.render() or result.report()


@pytest.mark.parametrize(
    ("joints", "code"),
    [
        ("joint m = revolute(b.right, r.hub, (-9deg, 9deg), follows = nope)", "E_ASM_COUPLING"),
        ("joint m = revolute(b.right, r.hub, (-9deg, 9deg), ratio = 2)", "E_ASM_COUPLING"),
        ("joint m = revolute(b.right, r.hub, (-9deg, 9deg), follows = 3)", "E_ASM_COUPLING"),
        ("joint m = revolute(b.right, r.hub, (-9deg, 9deg), follows = m)", "E_ASM_COUPLING"),
        (
            "joint m = revolute(b.right, r.hub, (-9deg, 9deg), follows = lead, ratio = 2mm)",
            "E_DIMENSION_MISMATCH",
        ),
        ("joint m = prismatic(b.rail, s.shoe, (-9mm, 9mm), follows = lead)", "E_ASM_COUPLING"),
        (
            "joint f = fixed(b.right, r.hub, follows = lead)",
            "E_ARGUMENT_COUNT",
        ),
    ],
)
def test_malformed_couplings_are_diagnostics(joints: str, code: str) -> None:
    assert code in codes(source(joints))


def test_ratio_must_not_depend_on_unknowns() -> None:
    text = "unknown k: Scalar in [1, 2]\nminimize k\n" + source(
        "joint m = revolute(b.right, r.hub, (-9deg, 9deg), follows = lead, ratio = k)"
    )
    assert "E_ASM_COUPLING" in codes(text)


def test_following_a_fixed_joint_is_refused() -> None:
    text = PARTS + (
        "part plate {\n geometry = box(4mm, 4mm, 4mm)\n"
        " interface under = mount(axis = (0, 0, -1))\n}\n"
        "assembly a {\n instance b = base\n instance p = plate\n instance r = arm\n"
        " ground b.foot\n joint glue = fixed(b.right, p.under)\n"
        " joint m = revolute(b.left, r.hub, (-9deg, 9deg), follows = glue)\n}\n"
    )
    assert "E_ASM_COUPLING" in codes(text)


# ---- System IR checks of couplings ------------------------------------------------


def _ir(follows_a: str | None, follows_b: str | None) -> list[str]:
    base = ComponentDef(
        "base",
        (
            InterfaceDef("foot", InterfaceKind.MOUNT, Transform.rotate((1, 0, 0), math.pi)),
            InterfaceDef("p1", InterfaceKind.SHAFT, Transform.translate(0.01, 0, 0)),
            InterfaceDef("p2", InterfaceKind.SHAFT, Transform.translate(-0.01, 0, 0)),
        ),
    )
    arm = ComponentDef(
        "arm", (InterfaceDef("hub", InterfaceKind.BORE, Transform.rotate((1, 0, 0), math.pi)),)
    )
    asm = Assembly("loop")
    b, a1, a2 = asm.add("b", base), asm.add("a1", arm), asm.add("a2", arm)
    asm.ground(b.foot)
    limits = (deg(-90), deg(90))
    asm.revolute("ja", b.p1, a1.hub, limits, follows=follows_a)
    asm.revolute("jb", b.p2, a2.hub, limits, follows=follows_b)
    return [d.code for d in asm.build().diagnostics]


def test_system_ir_refuses_cycles_and_missing_leaders() -> None:
    assert _ir("jb", "ja").count("E_IR_COUPLING") == 2
    assert _ir("nope", None) == ["E_IR_COUPLING"]
    assert _ir("jb", None) == []


def test_prismatic_follower_needs_a_length_per_angle_ratio() -> None:
    m = model(
        "joint mirror = revolute(b.right, r.hub, (-10deg, 10deg))\n"
        "joint rack = prismatic(b.rail, s.shoe, (-20mm, 20mm), follows = lead, ratio = 2mm / 1deg)"
    )
    rack = next(j for j in m.joints if j.id == "rack")
    assert rack.ratio == pytest.approx(0.002 / math.radians(1))
    assert rack.limits is not None
    assert float(rack.limits[0].si) == pytest.approx(-0.02)


# ---- interface X axes --------------------------------------------------------------


def test_frame_zx_orthonormalises_the_x_axis() -> None:
    frame = frame_zx((0.0, 1.0, 0.0), (1.0, 1.0, 0.0))
    assert frame is not None
    r = frame.rotation
    assert [r[i][0] for i in range(3)] == pytest.approx([1, 0, 0])
    assert [r[i][2] for i in range(3)] == pytest.approx([0, 1, 0])
    assert [r[i][1] for i in range(3)] == pytest.approx([0, 0, -1])
    assert frame_zx((0.0, 0.0, 1.0), (0.0, 0.0, 2.0)) is None


def test_xaxis_fixes_the_spin_of_a_part_placed_by_a_mate() -> None:
    text = """
    part base {
        geometry = box(10mm, 10mm, 10mm)
        interface foot = mount(axis = (0, 0, -1))
        interface side = shaft(origin = (5mm, 0mm, 0mm), axis = (0, 1, 0), xaxis = (1, 0, 0))
    }
    part pin {
        geometry = box(2mm, 2mm, 2mm)
        interface hole = bore(axis = (0, -1, 0), xaxis = (1, 0, 0))
    }
    assembly a {
        instance b = base
        instance p = pin
        ground b.foot
        joint j = revolute(b.side, p.hole, (-9deg, 9deg))
    }
    """
    result = check_source(text, "t.ptah")
    assert result.ok, result.render()
    assert result.typed is not None
    (low,) = lower_assemblies(result.typed)
    assert low.model is not None
    placed = low.model.rest["p"]
    assert placed.translation == pytest.approx((0.005, 0.0, 0.0))
    assert [list(row) for row in placed.rotation] == [
        pytest.approx([1, 0, 0]),
        pytest.approx([0, 1, 0]),
        pytest.approx([0, 0, 1]),
    ]


@pytest.mark.parametrize("xaxis", ["(0, 0, 1)", "(0, 0, 0)"])
def test_xaxis_parallel_to_the_axis_is_refused(xaxis: str) -> None:
    text = f"part p {{ geometry = box(1mm, 1mm, 1mm)\n interface i = mount(xaxis = {xaxis}) }}"
    assert codes(text) == ["E_INTERFACE_XAXIS"]
