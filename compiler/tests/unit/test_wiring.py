"""Cables of an assembly: everything that needs electricity is wired, and rightly (ADR-028)."""

from __future__ import annotations

from pathlib import Path

import pytest

from ptahcad.api import CompileResult, check_source, wiring

PROGRAM = """
import pcb.layout as pcb

component servo {
    material = lumped(20g)
    interface case = mount(axis = Z)
    interface shaft = output(axis = Z)
    interface bus = pcb.plug(["GND", "V", "DATA"], chained = true, current = 0.5A)
}
component lamp {
    material = lumped(5g)
    interface case = mount(axis = Z)
    interface supply = pcb.plug(["V", "GND"], current = 1A)
}
part base {
    material = PLA
    geometry = box(40mm, 40mm, 10mm)
    interface floor = mount(axis = Z)
    interface seat = mount(axis = Z)
}
part arm {
    material = PLA
    geometry = box(40mm, 10mm, 10mm)
    interface horn = bore(axis = Z)
    interface seat = mount(axis = Z)
}
fn header(ref: Text, x: Length, pins, rating: Current) = pcb.put(
    pcb.chip("Lib:Header", pins, translate(box(5mm, 5mm, 5mm), (0mm, 0mm, 2.5mm)),
             value = "BUS", rating = rating), ref, (x, 0mm))
let j1 = header("J1", -20mm, [("GND", "1"), ("V", "2"), ("DATA", "3")], 3A)
let u1 = header("U1", 20mm, [("SERIAL", "1")], 0A)
let j2 = header("J2", 0mm, [("V", "1"), ("GND", "2"), ("NC_1", "3")], 3A)
board card {
    outline = pcb.rectangle(60mm, 20mm)
    parts = [j1, j2, u1]
    nets = [pcb.net("GND", [pcb.pin(j1, "GND"), pcb.pin(j2, "GND")]),
            pcb.net("VCC", [pcb.pin(j1, "V"), pcb.pin(j2, "V")]),
            pcb.net("BUS", [pcb.pin(j1, "DATA"), pcb.pin(u1, "SERIAL")])]
}
assembly robot {
    instance base = base
    instance shoulder = servo
    instance upper = arm
    instance elbow = servo
    instance fore = arm
    instance light = lamp
    ground base.floor
    joint a = fixed(base.seat, shoulder.case)
    joint turn = revolute(shoulder.shaft, upper.horn, (-90deg, 90deg))
    joint b = fixed(upper.seat, elbow.case)
    joint bend = revolute(elbow.shaft, fore.horn, (-90deg, 90deg))
    joint c = fixed(fore.seat, light.case)
    cable limb = [card.J1, shoulder.bus, elbow.bus]
    cable lighting = [card.J2, light.supply]
}
"""


def _check(*changes: tuple[str, str]) -> CompileResult:
    source = PROGRAM
    for old, new in changes:
        assert old in source
        source = source.replace(old, new)
    return check_source(source, "wiring.ptah")


def _only(result: CompileResult, code: str) -> str:
    assert [d.code for d in result.diagnostics] == [code], result.render()
    return result.diagnostics[0].message


def test_a_wired_robot_passes_and_its_devices_get_an_address() -> None:
    result = _check()
    assert result.diagnostics == ()
    limb, lighting = wiring(result)["robot"]
    assert (limb.connector, limb.label, limb.current) == ("card.J1", "BUS", 1.0)
    assert [(p.instance, p.number) for p in limb.places] == [("shoulder", 1), ("elbow", 2)]
    assert [(p.instance, p.number) for p in lighting.places] == [("light", None)]


def test_a_forgotten_servo_is_named() -> None:
    message = _only(_check((", elbow.bus]", "]")), "E_PLUG_UNCONNECTED")
    assert message.startswith("1 of the 3 plugs")
    assert message.endswith("elbow.bus")


def test_a_servo_added_to_the_robot_alone_is_named() -> None:
    result = _check(
        ("    instance light = lamp\n", "    instance light = lamp\n    instance x = servo\n")
    )
    assert "x.bus" in _only(result, "E_PLUG_UNCONNECTED")


def test_a_forgotten_cable_names_the_free_connector() -> None:
    result = _check(("    cable limb = [card.J1, shoulder.bus, elbow.bus]\n", ""))
    assert "shoulder.bus, elbow.bus" in _only(result, "E_PLUG_UNCONNECTED")
    assert "card.J1 (BUS)" in (result.diagnostics[0].hint or "")


def test_a_connector_left_over_is_a_warning() -> None:
    j3 = 'let j3 = header("J3", 10mm, [("GND", "1"), ("V", "2"), ("DATA", "3")], 3A)\nboard card'
    result = _check(("board card", j3), ("[j1, j2, u1]", "[j1, j2, j3, u1]"))
    assert "card.J3" in _only(result, "W_CONNECTOR_FREE")
    assert result.ok


@pytest.mark.parametrize(
    ("old", "new", "code", "words"),
    [
        ("light.supply]", "light.supply, elbow.bus]", "E_CABLE_TWICE", "elbow.bus"),
        ("card.J1", "card.J9", "E_CABLE_UNKNOWN_END", "no part 'J9'"),
        ("card.J1", "crad.J1", "E_CABLE_UNKNOWN_END", "'crad'"),
        ("light.supply]", "light.bus]", "E_CABLE_UNKNOWN_END", "no plug 'bus'"),
        ("[card.J2, light.supply]", "[light.supply]", "E_CABLE_BAD_VALUE", "two plugs"),
        ("[card.J2, light.supply]", "card.J2", "E_CABLE_BAD_VALUE", "two plugs"),
        ('plug(["GND", "V",', 'plug(["V", "GND",', "E_CABLE_CONTACTS", "would cross"),
        ('"DATA"], chained', '"PWM"], chained', "E_CABLE_CONTACTS", "PWM"),
        ('[pcb.pin(j1, "DATA"), pcb', "[pcb", "E_CABLE_NO_NET", "DATA of card.J1"),
        ("chained = true", "chained = false", "E_CABLE_CHAIN", "shoulder.bus, elbow.bus"),
        ("current = 0.5A", "current = 1.6A", "E_CABLE_CURRENT", "3.2 A"),
        ('["V", "GND"], current', '["V", "V"], current', "E_PLUG_BAD_VALUE", "supply"),
        ("cable lighting", "cable limb", "E_DUPLICATE_NAME", "limb"),
    ],
)
def test_wrong_cables_are_refused(old: str, new: str, code: str, words: str) -> None:
    result = _check((old, new))
    found = {d.code: d.message for d in result.diagnostics}
    assert words in found.get(code, ""), result.render()
    assert not result.ok


def test_a_motor_without_a_plug_does_not_go_unseen() -> None:
    plug = '    interface bus = pcb.plug(["GND", "V", "DATA"], chained = true, current = 0.5A)\n'
    limb = "    cable limb = [card.J1, shoulder.bus, elbow.bus]\n"
    message = _only(_check((plug, ""), (limb, "")), "E_PLUG_MISSING")
    assert message.startswith("2 of the 2 motors")
    # No cable at all next to a board: the robot is not checked, and says so.
    lamp = '    interface supply = pcb.plug(["V", "GND"], current = 1A)\n'
    lighting = "    cable lighting = [card.J2, light.supply]\n"
    result = _check((plug, ""), (limb, ""), (lamp, ""), (lighting, ""))
    assert "shoulder (turn), elbow (bend)" in _only(result, "W_WIRING_MISSING")


def test_the_biped_wires_all_its_motors() -> None:
    path = Path(__file__).parents[2] / "examples" / "mini_bipede.ptah"
    source = path.read_text(encoding="utf-8")
    result = check_source(source, str(path))
    assert result.diagnostics == ()
    cables = wiring(result)["robot"]
    counts = {c.label: len(c.places) for c in cables if "motor" in c.places[0].instance}
    assert counts == {"LEFT LEG": 5, "RIGHT LEG": 5, "LEFT ARM": 2, "RIGHT ARM": 2, "NECK": 1}
    assert result.typed is not None
    turning = [j for a in result.typed.assemblies for j in a.joints if j.kind == "revolute"]
    assert sum(counts.values()) == len(turning) == 15
    short = check_source(source.replace(", motor_elbow_r.bus]", "]"), str(path))
    assert [d.code for d in short.diagnostics] == ["E_PLUG_UNCONNECTED"]
