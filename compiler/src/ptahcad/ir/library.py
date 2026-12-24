"""Illustrative component library for EXP-001.

Servo envelopes are approximate (not taken from a datasheet) and must not be
used for manufacturing. Frame convention: the servo's local origin is the
centre of the face it is mounted by; its body extends towards +Z.
"""

from __future__ import annotations

import math

from ptahcad.ir.model import ComponentDef, InterfaceDef, InterfaceKind
from ptahcad.ir.quantity import Quantity, mm
from ptahcad.ir.transform import Transform
from ptahcad.units import LENGTH

_DOWN = Transform.rotate((1.0, 0.0, 0.0), math.pi)


def servo(
    name: str,
    *,
    length: Quantity,
    width: Quantity,
    height: Quantity,
    shaft_offset: Quantity,
    shaft_height: Quantity,
    hub_diameter: Quantity,
    flange_length: Quantity,
    flange_height: Quantity,
    flange_thickness: Quantity,
    hole_spacing: Quantity,
    hole_diameter: Quantity,
) -> ComponentDef:
    """A hobby servo.

    Interfaces: ``mount`` under the body (Z down); ``flange`` under the two
    mounting tabs, ``flange_height`` above the bottom (Z down); ``shaft`` on
    top (Z up, actuated). ``shaft_offset`` is the distance from the shaft axis
    to the nearest end of the body. The tabs carry two holes ``hole_spacing``
    apart, centred on the body.
    """
    values = {
        "length": length,
        "width": width,
        "height": height,
        "shaft_offset": shaft_offset,
        "shaft_height": shaft_height,
        "hub_diameter": hub_diameter,
        "flange_length": flange_length,
        "flange_height": flange_height,
        "flange_thickness": flange_thickness,
        "hole_spacing": hole_spacing,
        "hole_diameter": hole_diameter,
    }
    for what, value in values.items():
        value.expect(LENGTH, f"servo {what}")
    shaft_x = float(length.si) / 2 - float(shaft_offset.si)
    shaft_z = float(height.si) + float(shaft_height.si)
    return ComponentDef(
        name=name,
        category="purchased",
        interfaces=(
            InterfaceDef("mount", InterfaceKind.MOUNT, _DOWN, doc="underside of the body"),
            InterfaceDef(
                "flange",
                InterfaceKind.MOUNT,
                Transform.translate(0.0, 0.0, float(flange_height.si)) @ _DOWN,
                doc="underside of the mounting tabs",
            ),
            InterfaceDef(
                "shaft",
                InterfaceKind.SHAFT,
                Transform.translate(shaft_x, 0.0, shaft_z),
                actuated=True,
                doc="output spline",
            ),
        ),
        properties=values,
    )


def sg90() -> ComponentDef:
    return servo(
        "SG90",
        length=mm("22.5"),
        width=mm("12.2"),
        height=mm("22.7"),
        shaft_offset=mm("5.9"),
        shaft_height=mm(4),
        hub_diameter=mm("4.8"),
        flange_length=mm("32.2"),
        flange_height=mm("15.9"),
        flange_thickness=mm("2.5"),
        hole_spacing=mm("27.8"),
        hole_diameter=mm(2),
    )


def mg996r() -> ComponentDef:
    return servo(
        "MG996R",
        length=mm("40.7"),
        width=mm("19.7"),
        height=mm("42.9"),
        shaft_offset=mm(10),
        shaft_height=mm(4),
        hub_diameter=mm("5.9"),
        flange_length=mm("54.5"),
        flange_height=mm("26.6"),
        flange_thickness=mm("2.5"),
        hole_spacing=mm("49.5"),
        hole_diameter=mm("4.5"),
    )


def shaft_axis_offset(s: ComponentDef) -> Quantity:
    """Distance from the servo's mount origin to its shaft axis, in the mount plane."""
    return s.properties["length"] / 2 - s.properties["shaft_offset"]


def servo_link(
    name: str, *, length: Quantity, carries: ComponentDef, wall: Quantity
) -> ComponentDef:
    """A printed link: ``bore`` underneath at one end, ``seat`` on top for the next servo.

    The seat is placed so that the carried servo's shaft axis lies exactly
    ``length`` from the bore axis: the geometry follows from the servo.
    """
    length.expect(LENGTH, "link length")
    wall.expect(LENGTH, "link wall")
    seat_x = length - shaft_axis_offset(carries)
    return ComponentDef(
        name=name,
        category="generated",
        interfaces=(
            InterfaceDef("bore", InterfaceKind.BORE, _DOWN, doc="receives the driving shaft"),
            InterfaceDef(
                "seat",
                InterfaceKind.MOUNT,
                Transform.translate(float(seat_x.si), 0.0, float(wall.si)),
                doc=f"mounting face for {carries.name}",
            ),
        ),
        properties={"length": length, "wall": wall, "seat_x": seat_x},
    )


def plain_link(name: str, *, length: Quantity, wall: Quantity) -> ComponentDef:
    """A terminal printed link with a ``bore`` and a ``tip`` mount at ``length``."""
    length.expect(LENGTH, "link length")
    wall.expect(LENGTH, "link wall")
    return ComponentDef(
        name=name,
        category="generated",
        interfaces=(
            InterfaceDef("bore", InterfaceKind.BORE, _DOWN, doc="receives the driving shaft"),
            InterfaceDef(
                "tip",
                InterfaceKind.MOUNT,
                Transform.translate(float(length.si), 0.0, float(wall.si)),
                doc="end effector mount",
            ),
        ),
        properties={"length": length, "wall": wall},
    )
