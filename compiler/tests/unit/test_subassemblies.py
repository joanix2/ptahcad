"""Sub-assemblies (`instance leg = module`) and the turn of a fixed joint."""

from __future__ import annotations

import pytest

from ptahcad.api import check_source
from ptahcad.assembly import lower_assemblies
from ptahcad.ir import InterfaceRef, deg

PARTS = """
part base {
    geometry = box(40mm, 40mm, 10mm)
    interface foot = mount(origin = (0mm, 0mm, -5mm), axis = (0, 0, -1))
    interface pivot = output(origin = (0mm, 0mm, 5mm))
    interface side = mount(origin = (20mm, 0mm, 0mm), axis = (1, 0, 0))
}
part arm {
    geometry = translate(box(80mm, 10mm, 5mm), (35mm, 0mm, 2.5mm))
    interface hub = bore(axis = (0, 0, -1))
    interface tip = mount(origin = (75mm, 0mm, 5mm))
}
assembly brick {
    instance b = base
    instance r = arm
    ground b.foot
    joint j = revolute(b.pivot, r.hub, (-90deg, 90deg))
}
"""


def lowered(body: str):  # type: ignore[no-untyped-def]
    result = check_source(PARTS + "assembly top {\n" + body + "\n}", "t.ptah")
    assert result.ok, result.render()
    assert result.typed is not None
    low = {a.name: a for a in lower_assemblies(result.typed)}["top"]
    assert low.ok, low.diagnostics
    return low


def codes(source: str) -> list[str]:
    return [d.code for d in check_source(source, "t.ptah").diagnostics]


def test_sub_assembly_instances_are_prefixed_and_keep_their_joints() -> None:
    low = lowered(
        "instance hub = base\ninstance m = brick\nground hub.foot\n"
        "joint seat = fixed(hub.side, m.b.foot)"
    )
    model = low.model
    assert {"hub", "m.b", "m.r"} <= set(model.rest)
    assert model.dof == 1  # the module's hinge, renamed
    posed = model.pose({"m.j": deg(90)})
    rest = model.interface_frame(InterfaceRef("m.r", "tip")).translation
    turned = model.interface_frame(InterfaceRef("m.r", "tip"), posed.placements).translation
    assert rest != pytest.approx(turned)


def test_two_copies_of_a_sub_assembly_do_not_clash() -> None:
    low = lowered(
        "instance hub = base\ninstance m1 = brick\ninstance m2 = brick\nground hub.foot\n"
        "joint s1 = fixed(hub.side, m1.b.foot)\njoint s2 = fixed(m1.r.tip, m2.b.foot)"
    )
    assert low.model.dof == 2


def test_turn_rotates_the_child_about_the_mate_axis() -> None:
    plain = lowered(
        "instance b = base\ninstance r = arm\nground b.foot\njoint w = fixed(b.side, r.tip)"
    )
    turned = lowered(
        "instance b = base\ninstance r = arm\nground b.foot\n"
        "joint w = fixed(b.side, r.tip, turn = 90deg)"
    )
    a = plain.model.interface_frame(InterfaceRef("r", "hub")).translation
    t = turned.model.interface_frame(InterfaceRef("r", "hub")).translation
    o = turned.model.interface_frame(InterfaceRef("r", "tip")).translation
    # The mate axis is X through the tip: x is kept, (y, z) turns a quarter about it.
    assert a[0] == pytest.approx(t[0])
    assert (t[1] - o[1], t[2] - o[2]) == pytest.approx((-(a[2] - o[2]), a[1] - o[1]))


def test_sub_assembly_cycle_and_bad_turn_are_errors() -> None:
    cycle = (
        "part p { geometry = box(1mm, 1mm, 1mm) interface f = mount() }\n"
        "assembly x { instance y = y }\nassembly y { instance x = x }"
    )
    assert "E_ASM_CYCLE" in codes(cycle)
    bad = PARTS + (
        "param t: Length = 1mm\nassembly top {\ninstance b = base\ninstance r = arm\n"
        "ground b.foot\n"
        "joint w = fixed(b.pivot, r.hub, turn = t)\n}"
    )
    assert "E_ASM_JOINT_TURN" in codes(bad)
