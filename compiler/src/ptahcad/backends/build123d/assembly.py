"""Placing part solids by rigid transforms, and measuring interference."""

from __future__ import annotations

from typing import Any

import build123d as bd
from OCP.gp import gp_Trsf

from ptahcad.backends.build123d.evaluate import MM_PER_M

Mat3 = tuple[tuple[float, float, float], tuple[float, float, float], tuple[float, float, float]]


def place(
    shape: bd.Shape[Any], rotation: Mat3, translation_m: tuple[float, float, float]
) -> bd.Shape[Any]:
    """``shape`` (in mm) moved by a rigid transform whose translation is in metres."""
    t = gp_Trsf()
    r = rotation
    tx, ty, tz = (v * MM_PER_M for v in translation_m)
    t.SetValues(
        r[0][0], r[0][1], r[0][2], tx,
        r[1][0], r[1][1], r[1][2], ty,
        r[2][0], r[2][1], r[2][2], tz,
    )  # fmt: skip
    return shape.moved(bd.Location(t))


def interference_mm3(a: bd.Shape[Any], b: bd.Shape[Any]) -> float:
    """Volume of the intersection of two solids (0 when they only touch)."""
    common: object = a.intersect(b)
    if common is None:
        return 0.0
    if isinstance(common, bd.ShapeList):
        return float(sum(s.volume for s in common))
    assert isinstance(common, bd.Shape)
    return float(common.volume)


def apart(a: bd.BoundBox, b: bd.BoundBox) -> bool:
    """Whether two bounding boxes are disjoint: their solids then cannot overlap."""
    return any(
        getattr(a.max, k) < getattr(b.min, k) or getattr(b.max, k) < getattr(a.min, k)
        for k in "XYZ"
    )


def compound(shapes: list[bd.Shape[Any]]) -> bd.Shape[Any]:
    return bd.Compound(shapes)
