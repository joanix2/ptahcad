"""Volume, centre of mass and inertia of a solid, from OpenCascade (GProp)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import build123d as bd
from OCP.BRepGProp import BRepGProp
from OCP.GProp import GProp_GProps

Mat3 = tuple[tuple[float, float, float], tuple[float, float, float], tuple[float, float, float]]


@dataclass(frozen=True, slots=True)
class VolumeProperties:
    """Properties of a solid of unit density, in SI: m^3, m, m^5 (inertia about the COM)."""

    volume: float
    centre: tuple[float, float, float]
    inertia: Mat3


def volume_properties(shape: bd.Shape[Any]) -> VolumeProperties:
    props = GProp_GProps()
    BRepGProp.VolumeProperties_s(shape.wrapped, props)
    c = props.CentreOfMass()
    m = props.MatrixOfInertia()  # about the centre of mass, for density 1 (mm^5)
    inertia = tuple(tuple(m.Value(i, j) * 1e-15 for j in (1, 2, 3)) for i in (1, 2, 3))
    return VolumeProperties(
        props.Mass() * 1e-9,
        (c.X() * 1e-3, c.Y() * 1e-3, c.Z() * 1e-3),
        inertia,  # type: ignore[arg-type]
    )
