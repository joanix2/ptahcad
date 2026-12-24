"""System IR (IR-001): the EXP-001 two-servo arm, declared without any coordinate."""

from __future__ import annotations

import json
import math
import re
from fractions import Fraction
from pathlib import Path

import pytest

import ptahcad.ir.model as model_module
from ptahcad.diagnostics import CODES, Severity, warning
from ptahcad.ir import (
    Assembly,
    ComponentDef,
    DimensionError,
    InterfaceDef,
    InterfaceKind,
    InterfaceRef,
    Quantity,
    SystemModel,
    Transform,
    deg,
    mm,
    q,
)
from ptahcad.ir.library import mg996r, plain_link, servo, servo_link, sg90, shaft_axis_offset
from ptahcad.units import ANGLE, DIMENSIONLESS, LENGTH

LINK = mm(80)
WALL = mm(3)


def arm(servo: ComponentDef | None = None, *, fasten_elbow: bool = True) -> SystemModel:
    """EXP-001: the author names components and mates, never a position."""
    s = servo or sg90()
    a = Assembly("arm")
    base = a.add("base", s)
    link1 = a.add("link1", servo_link("link1", length=LINK, carries=s, wall=WALL))
    elbow = a.add("elbow", s)
    link2 = a.add("link2", plain_link("link2", length=LINK, wall=WALL))
    a.ground(base.mount)
    a.revolute("shoulder", base.shaft, link1.bore, (deg(-90), deg(90)))
    if fasten_elbow:
        a.fix("elbow_mount", link1.seat, elbow.mount)
    a.revolute("elbow", elbow.shaft, link2.bore, (deg(-120), deg(120)))
    return a.build()


def axis(model: SystemModel, ref: str, placements: object = None) -> Transform:
    instance, interface = ref.split(".")
    return model.interface_frame(InterfaceRef(instance, interface), placements)  # type: ignore[arg-type]


def horizontal_distance(a: Transform, b: Transform) -> float:
    return math.hypot(a.translation[0] - b.translation[0], a.translation[1] - b.translation[1])


def codes_of(model: SystemModel) -> list[str]:
    return [d.code for d in model.diagnostics]


# ---- the reference arm ------------------------------------------------------


def test_arm_builds_with_two_dof_and_three_bodies() -> None:
    model = arm()
    assert model.ok, [d.render() for d in model.diagnostics]
    assert model.diagnostics == ()
    assert model.dof == 2
    assert [b.members for b in model.bodies] == [("base",), ("link1", "elbow"), ("link2",)]
    assert model.body_of("base").grounded
    assert not model.body_of("elbow").grounded


def test_base_sits_on_the_ground_plane() -> None:
    model = arm()
    assert model.rest["base"].close_to(Transform.identity())
    mount = axis(model, "base.mount")
    assert mount.translation == (0.0, 0.0, 0.0)
    assert mount.z_axis == pytest.approx((0.0, 0.0, -1.0))


def test_elbow_axis_is_derived_one_link_length_from_the_shoulder() -> None:
    model = arm()
    shoulder, elbow = axis(model, "base.shaft"), axis(model, "elbow.shaft")
    assert horizontal_distance(shoulder, elbow) == pytest.approx(0.080, abs=1e-12)
    # Both joint axes are vertical, i.e. coincide in direction with the servo shafts.
    assert shoulder.z_axis == pytest.approx((0.0, 0.0, 1.0))
    assert elbow.z_axis == pytest.approx((0.0, 0.0, 1.0))
    # The elbow servo stands on the link: shaft height = link wall + servo height + spline.
    s = sg90()
    expected_z = 2 * float((s.properties["height"] + s.properties["shaft_height"]).si) + 0.003
    assert elbow.translation[2] == pytest.approx(expected_z)


def test_link_bore_coincides_with_the_shaft_that_drives_it() -> None:
    model = arm()
    for shaft, bore in (("base.shaft", "link1.bore"), ("elbow.shaft", "link2.bore")):
        a, b = axis(model, shaft), axis(model, bore)
        assert a.translation == pytest.approx(b.translation)
        assert a.z_axis == pytest.approx(tuple(-v for v in b.z_axis))


def test_pose_rotates_the_distal_chain_about_the_shoulder() -> None:
    model = arm()
    result = model.pose({"shoulder": deg(90)})
    assert result.ok
    shoulder = axis(model, "base.shaft", result.placements)
    elbow = axis(model, "elbow.shaft", result.placements)
    assert elbow.translation[0] == pytest.approx(shoulder.translation[0])
    assert elbow.translation[1] - shoulder.translation[1] == pytest.approx(0.080)
    assert result.placements["base"].close_to(model.rest["base"])


def test_pose_of_both_joints_composes() -> None:
    model = arm()
    result = model.pose({"shoulder": deg(90), "elbow": deg(-90)})
    assert result.ok
    tip = axis(model, "link2.tip", result.placements)
    elbow = axis(model, "elbow.shaft", result.placements)
    # Shoulder +90° then elbow -90°: link 2 points along +X again.
    assert tip.translation[0] - elbow.translation[0] == pytest.approx(0.080)
    assert tip.translation[1] == pytest.approx(elbow.translation[1])


def test_zero_pose_equals_rest() -> None:
    model = arm()
    result = model.pose({})
    assert result.ok
    assert all(result.placements[k].close_to(v) for k, v in model.rest.items())


# ---- the servo swap ------------------------------------------------------------


def test_servo_swap_recomputes_every_position_without_edits() -> None:
    small, big = arm(sg90()), arm(mg996r())
    assert big.ok
    assert big.dof == 2
    # The link length is still respected after the swap ...
    assert horizontal_distance(axis(big, "base.shaft"), axis(big, "elbow.shaft")) == pytest.approx(
        0.080
    )
    # ... while the positions themselves changed.
    assert not axis(big, "elbow.shaft").close_to(axis(small, "elbow.shaft"))
    seat_small = small.instance("link1").definition.properties["seat_x"]
    seat_big = big.instance("link1").definition.properties["seat_x"]
    assert seat_small.si != seat_big.si
    assert seat_big == LINK - shaft_axis_offset(mg996r())


def test_mixed_servos_still_place_the_elbow_at_the_link_length() -> None:
    s_small, s_big = sg90(), mg996r()
    a = Assembly("mixed")
    base = a.add("base", s_big)
    link1 = a.add("link1", servo_link("link1", length=LINK, carries=s_small, wall=WALL))
    elbow = a.add("elbow", s_small)
    a.ground(base.mount)
    a.revolute("shoulder", base.shaft, link1.bore, (deg(-90), deg(90)))
    a.fix("elbow_mount", link1.seat, elbow.mount)
    model = a.build()
    assert model.ok
    assert horizontal_distance(
        axis(model, "base.shaft"), axis(model, "elbow.shaft")
    ) == pytest.approx(0.080)


# ---- the error text-to-cad did not catch ----------------------------------------


def test_unfastened_elbow_servo_is_reported() -> None:
    model = arm(fasten_elbow=False)
    assert not model.ok
    found = [d for d in model.diagnostics if d.code == "E_IR_NOT_ATTACHED"]
    assert [d.subjects for d in found] == [("elbow",), ("link2",)]
    assert all(d.severity is Severity.ERROR for d in found)
    assert found[0].hint is not None
    assert "fix(" in found[0].hint
    assert model.dof == 1  # only what is attached to the ground is counted


def test_pose_of_an_invalid_model_returns_no_placement() -> None:
    result = arm(fasten_elbow=False).pose({"shoulder": deg(10)})
    assert result.placements == {}


# ---- validation ---------------------------------------------------------------


def two_servos() -> tuple[Assembly, object, object]:
    a = Assembly("t")
    s = sg90()
    return a, a.add("a", s), a.add("b", s)


def test_kind_mismatch_is_reported() -> None:
    a, x, y = two_servos()
    a.ground(x.mount)  # type: ignore[attr-defined]
    a.revolute("j", x.mount, y.mount, (deg(-1), deg(1)))  # type: ignore[attr-defined]
    model = a.build()
    (d,) = [d for d in model.diagnostics if d.code == "E_IR_INTERFACE_KIND"]
    assert "bore + shaft" in d.message
    assert d.subjects == ("j",)


def test_fixed_mate_on_a_shaft_is_reported() -> None:
    a, x, y = two_servos()
    a.ground(x.mount)  # type: ignore[attr-defined]
    a.fix("f", x.shaft, y.mount)  # type: ignore[attr-defined]
    assert "E_IR_INTERFACE_KIND" in codes_of(a.build())


def test_revolute_needs_one_shaft_and_one_bore() -> None:
    a, x, y = two_servos()
    a.ground(x.mount)  # type: ignore[attr-defined]
    a.revolute("j", x.shaft, y.shaft, (deg(-1), deg(1)))  # type: ignore[attr-defined]
    assert "E_IR_INTERFACE_KIND" in codes_of(a.build())


@pytest.mark.parametrize(
    ("limits", "fragment"),
    [
        ((mm(-1), mm(1)), "must be Angle"),
        ((deg(10), deg(-10)), "empty limits"),
        ((deg(10), deg(20)), "rest position 0"),
    ],
)
def test_joint_limits_are_checked(limits: tuple[Quantity, Quantity], fragment: str) -> None:
    s = sg90()
    a = Assembly("t")
    base = a.add("base", s)
    link = a.add("l", plain_link("l", length=LINK, wall=WALL))
    a.ground(base.mount)
    a.revolute("j", base.shaft, link.bore, limits)
    (d,) = a.build().diagnostics
    assert d.code == "E_IR_JOINT_LIMITS"
    assert fragment in d.message


def test_interface_reuse_is_reported() -> None:
    s = sg90()
    a = Assembly("t")
    base = a.add("base", s)
    l1 = a.add("l1", plain_link("l", length=LINK, wall=WALL))
    l2 = a.add("l2", plain_link("l", length=LINK, wall=WALL))
    a.ground(base.mount)
    a.revolute("j1", base.shaft, l1.bore, (deg(-1), deg(1)))
    a.revolute("j2", base.shaft, l2.bore, (deg(-1), deg(1)))
    found = [d for d in a.build().diagnostics if d.code == "E_IR_INTERFACE_REUSED"]
    assert len(found) == 1
    assert found[0].subjects == ("base.shaft", "j1", "j2")


def test_unknown_instance_and_interface_suggest_names() -> None:
    a, x, _ = two_servos()
    a.ground(x.mount)  # type: ignore[attr-defined]
    a.fix("f", InterfaceRef("bb", "mount"), InterfaceRef("a", "shaf"))
    diags = {d.code: d for d in a.build().diagnostics}
    assert diags["E_IR_UNKNOWN_INSTANCE"].hint == "did you mean 'b'?"
    assert diags["E_IR_UNKNOWN_INTERFACE"].hint == "did you mean 'shaft'?"
    assert "available: flange, mount, shaft" in diags["E_IR_UNKNOWN_INTERFACE"].message


def test_self_mate_and_duplicate_ids() -> None:
    a, x, _ = two_servos()
    a.add("a", sg90())
    a.ground(x.mount)  # type: ignore[attr-defined]
    a.fix("f", x.mount, x.mount)  # type: ignore[attr-defined]
    a.fix("f", x.mount, x.mount)  # type: ignore[attr-defined]
    found = codes_of(a.build())
    assert found.count("E_IR_DUPLICATE_ID") == 2
    assert "E_IR_SELF_MATE" in found


def test_instance_and_mate_namespaces_are_separate() -> None:
    assert arm().ok  # instance 'elbow' and joint 'elbow' coexist, as in URDF


def test_ground_problems() -> None:
    a, x, y = two_servos()
    assert "E_IR_NO_GROUND" in codes_of(a.build())
    a.ground(x.mount)  # type: ignore[attr-defined]
    a.ground(y.mount)  # type: ignore[attr-defined]
    assert "E_IR_MULTIPLE_GROUND" in codes_of(a.build())
    b, z, _ = two_servos()
    b.ground(z.shaft)  # type: ignore[attr-defined]
    assert "E_IR_INTERFACE_KIND" in codes_of(b.build())


def test_joint_inside_one_rigid_body_is_reported() -> None:
    s = sg90()
    a = Assembly("t")
    base = a.add("base", s)
    link = a.add("l", servo_link("l", length=LINK, carries=s, wall=WALL))
    other = a.add("o", s)
    a.ground(base.mount)
    a.revolute("j", base.shaft, link.bore, (deg(-1), deg(1)))
    a.fix("f", link.seat, other.mount)
    a.fix("g", base.mount, other.mount)  # welds the distal side to the base
    model = a.build()
    # 'g' reuses base.mount (also the ground, which is legal) and welds the joint shut.
    assert "E_IR_SAME_BODY_JOINT" in codes_of(model)


def test_bore_driven_twice_is_reported() -> None:
    s = sg90()
    a = Assembly("t")
    base = a.add("base", s)
    link = a.add("l", servo_link("l", length=LINK, carries=s, wall=WALL))
    other = a.add("o", s)
    a.ground(base.mount)
    a.revolute("j", base.shaft, link.bore, (deg(-1), deg(1)))
    a.fix("f", link.seat, other.mount)
    a.revolute("k", other.shaft, InterfaceRef("l", "bore"), (deg(-1), deg(1)))
    found = codes_of(a.build())
    assert "E_IR_INTERFACE_REUSED" in found


def test_mismatched_loop_closure_and_loop_warning() -> None:
    plate = ComponentDef(
        "plate",
        (
            InterfaceDef("a", InterfaceKind.MOUNT, Transform.identity()),
            InterfaceDef("b", InterfaceKind.MOUNT, Transform.translate(0.01, 0, 0)),
        ),
    )
    a = Assembly("loop")
    p = a.add("p", plate)
    r = a.add("r", plate)
    a.ground(p.a)
    a.fix("f1", p.b, r.a)
    a.fix("f2", r.b, p.a)  # would need r to be in two places at once
    model = a.build()
    found = codes_of(model)
    assert "E_IR_LOOP_MISMATCH" in found
    assert "W_IR_LOOP_NOT_ANALYSED" in found
    assert model.dof is None


def test_prismatic_joint_translates_along_the_rail() -> None:
    rail = ComponentDef(
        "rail",
        (
            InterfaceDef("foot", InterfaceKind.MOUNT, Transform.rotate((1, 0, 0), math.pi)),
            InterfaceDef("guide", InterfaceKind.RAIL, Transform.translate(0, 0, 0.01)),
        ),
    )
    carriage = ComponentDef(
        "carriage",
        (InterfaceDef("slot", InterfaceKind.CARRIAGE, Transform.rotate((1, 0, 0), math.pi)),),
    )
    a = Assembly("slide")
    r = a.add("r", rail)
    c = a.add("c", carriage)
    a.ground(r.foot)
    a.prismatic("x", r.guide, c.slot, (mm(0), mm(50)))
    model = a.build()
    assert model.ok
    assert model.dof == 1
    moved = model.pose({"x": mm(20)})
    assert moved.ok
    assert moved.placements["c"].translation == pytest.approx((0.0, 0.0, 0.03))
    wrong = model.pose({"x": deg(5)})
    assert [d.code for d in wrong.diagnostics] == ["E_IR_POSE_DIMENSION"]


def test_pose_errors() -> None:
    model = arm()
    assert [d.code for d in model.pose({"sholder": deg(0)}).diagnostics] == [
        "E_IR_POSE_UNKNOWN_JOINT"
    ]
    assert model.pose({"sholder": deg(0)}).diagnostics[0].hint == "did you mean 'shoulder'?"
    assert [d.code for d in model.pose({"shoulder": mm(1)}).diagnostics] == ["E_IR_POSE_DIMENSION"]
    out = model.pose({"elbow": deg(150)})
    assert [d.code for d in out.diagnostics] == ["E_IR_POSE_OUT_OF_LIMITS"]
    assert not out.ok


# ---- graph and serialisation -------------------------------------------------


def test_drives_relations_come_only_from_actuated_shafts() -> None:
    model = arm()
    drives = sorted((r.source, r.target) for r in model.relations if r.kind == "drives")
    assert drives == [("instance:base", "joint:shoulder"), ("instance:elbow", "joint:elbow")]
    belongs = {r.source: r.target for r in model.relations if r.kind == "belongs_to"}
    assert belongs["instance:elbow"] == belongs["instance:link1"]


def test_json_is_deterministic_and_complete() -> None:
    first = json.dumps(arm().to_json(), sort_keys=True)
    assert first == json.dumps(arm().to_json(), sort_keys=True)
    data = json.loads(first)
    assert data["format_version"] == 1
    assert data["dof"] == 2
    assert {d["name"] for d in data["definitions"]} == {"SG90", "link1", "link2"}
    assert data["mates"][0]["limits"] == ["-90 deg", "90 deg"]


def test_ir_codes_are_catalogued() -> None:
    used = set(re.findall(r'"([EW]_IR_[A-Z_]+)"', Path(model_module.__file__).read_text()))
    assert used <= set(CODES), used - set(CODES)


def test_diagnostic_subjects_are_serialised_only_when_present() -> None:
    (d,) = [d for d in arm(fasten_elbow=False).diagnostics if d.subjects == ("elbow",)]
    assert d.to_json()["subjects"] == ["elbow"]
    plain = Assembly("t").build().diagnostics[0]
    assert plain.subjects == ("t",)
    assert "subjects" not in warning("W_X", "m").to_json()


# ---- quantities and transforms -----------------------------------------------


def test_quantity_parsing_and_algebra() -> None:
    assert q("40mm") == mm(40)
    assert q("40mm").si == Fraction(1, 25)
    assert q("2").dimension == DIMENSIONLESS
    assert (q("2mm") * q("3mm")).dimension == LENGTH * LENGTH
    assert (q("6mm") / 2).si == Fraction(3, 1000)
    assert (q("6mm") / q("2mm")).dimension == DIMENSIONLESS
    assert q("1mm") < q("2mm")
    assert q("2mm") <= q("2mm")
    assert -mm(1) == mm(-1)
    assert q("180deg").si == pytest.approx(math.pi)
    assert q("180deg").dimension == ANGLE
    assert str(mm(40)) == "40 mm"
    assert str(deg(90)) == "90 deg"
    assert "(SI)" in str(q("2N"))
    assert float(mm(1)) == 0.001
    with pytest.raises(DimensionError, match="cannot add"):
        _ = mm(1) + deg(1)
    with pytest.raises(DimensionError, match="cannot subtract"):
        _ = mm(1) - deg(1)
    with pytest.raises(DimensionError, match="cannot compare"):
        _ = mm(1) < deg(1)
    with pytest.raises(DimensionError, match="must be Length"):
        deg(1).expect(LENGTH, "x")
    with pytest.raises(ValueError, match="not a quantity"):
        q("mm40")


def test_servo_rejects_non_length_dimensions() -> None:
    with pytest.raises(DimensionError, match="servo height"):
        servo(
            "x",
            length=mm(1),
            width=mm(1),
            height=deg(1),
            shaft_offset=mm(1),
            shaft_height=mm(1),
            hub_diameter=mm(1),
            flange_length=mm(1),
            flange_height=mm(1),
            flange_thickness=mm(1),
            hole_spacing=mm(1),
            hole_diameter=mm(1),
        )


def test_transform_algebra() -> None:
    r = Transform.rotate((0, 0, 1), math.pi / 2)
    t = Transform.translate(1, 2, 3)
    composed = t @ r
    assert composed.apply((1, 0, 0)) == pytest.approx((1, 3, 3))
    assert (composed @ composed.inverse()).close_to(Transform.identity())
    assert r.apply_direction((1, 0, 0)) == pytest.approx((0, 1, 0))
    assert Transform.identity().to_json()["translation"] == [0.0, 0.0, 0.0]
    with pytest.raises(ValueError, match="non-zero"):
        Transform.rotate((0, 0, 0), 1.0)
