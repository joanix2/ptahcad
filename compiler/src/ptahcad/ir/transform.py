"""Rigid transforms (rotation matrix + translation), in SI metres and radians.

Pure Python floats on purpose: placement is evaluated numerically, and the
symbolic layer is not needed for rigid-body composition.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

Vec3 = tuple[float, float, float]
Mat3 = tuple[Vec3, Vec3, Vec3]

_I3: Mat3 = ((1.0, 0.0, 0.0), (0.0, 1.0, 0.0), (0.0, 0.0, 1.0))


def _matmul(a: Mat3, b: Mat3) -> Mat3:
    rows = []
    for i in range(3):
        rows.append(
            (
                a[i][0] * b[0][0] + a[i][1] * b[1][0] + a[i][2] * b[2][0],
                a[i][0] * b[0][1] + a[i][1] * b[1][1] + a[i][2] * b[2][1],
                a[i][0] * b[0][2] + a[i][1] * b[1][2] + a[i][2] * b[2][2],
            )
        )
    return (rows[0], rows[1], rows[2])


def _matvec(a: Mat3, v: Vec3) -> Vec3:
    return (
        a[0][0] * v[0] + a[0][1] * v[1] + a[0][2] * v[2],
        a[1][0] * v[0] + a[1][1] * v[1] + a[1][2] * v[2],
        a[2][0] * v[0] + a[2][1] * v[1] + a[2][2] * v[2],
    )


def _transpose(a: Mat3) -> Mat3:
    return (
        (a[0][0], a[1][0], a[2][0]),
        (a[0][1], a[1][1], a[2][1]),
        (a[0][2], a[1][2], a[2][2]),
    )


def _clean(x: float) -> float:
    """Snap round-off (|x| < 1e-15) to zero so axis-aligned results stay readable."""
    return 0.0 if abs(x) < 1e-15 else x


@dataclass(frozen=True, slots=True)
class Transform:
    rotation: Mat3 = _I3
    translation: Vec3 = (0.0, 0.0, 0.0)

    @staticmethod
    def identity() -> Transform:
        return Transform()

    @staticmethod
    def translate(x: float, y: float, z: float) -> Transform:
        return Transform(_I3, (x, y, z))

    @staticmethod
    def rotate(axis: Vec3, angle: float) -> Transform:
        """Right-handed rotation about a unit ``axis`` through the origin (Rodrigues)."""
        x, y, z = axis
        n = math.sqrt(x * x + y * y + z * z)
        if n == 0:
            raise ValueError("rotation axis must be non-zero")
        x, y, z = x / n, y / n, z / n
        c, s = math.cos(angle), math.sin(angle)
        t = 1 - c
        m: Mat3 = (
            (_clean(t * x * x + c), _clean(t * x * y - s * z), _clean(t * x * z + s * y)),
            (_clean(t * x * y + s * z), _clean(t * y * y + c), _clean(t * y * z - s * x)),
            (_clean(t * x * z - s * y), _clean(t * y * z + s * x), _clean(t * z * z + c)),
        )
        return Transform(m, (0.0, 0.0, 0.0))

    def __matmul__(self, other: Transform) -> Transform:
        """Composition: ``(a @ b).apply(p) == a.apply(b.apply(p))``."""
        rotation = _matmul(self.rotation, other.rotation)
        moved = _matvec(self.rotation, other.translation)
        translation = (
            _clean(moved[0] + self.translation[0]),
            _clean(moved[1] + self.translation[1]),
            _clean(moved[2] + self.translation[2]),
        )
        return Transform(rotation, translation)

    def inverse(self) -> Transform:
        rt = _transpose(self.rotation)
        t = _matvec(rt, self.translation)
        return Transform(rt, (-t[0], -t[1], -t[2]))

    def apply(self, point: Vec3) -> Vec3:
        r = _matvec(self.rotation, point)
        return (r[0] + self.translation[0], r[1] + self.translation[1], r[2] + self.translation[2])

    def apply_direction(self, direction: Vec3) -> Vec3:
        return _matvec(self.rotation, direction)

    @property
    def z_axis(self) -> Vec3:
        return (self.rotation[0][2], self.rotation[1][2], self.rotation[2][2])

    def close_to(self, other: Transform, tol: float = 1e-9) -> bool:
        return all(
            abs(a - b) <= tol
            for ra, rb in zip(self.rotation, other.rotation, strict=True)
            for a, b in zip(ra, rb, strict=True)
        ) and all(
            abs(a - b) <= tol for a, b in zip(self.translation, other.translation, strict=True)
        )

    def to_json(self) -> dict[str, list[float] | list[list[float]]]:
        return {
            "rotation": [[round(v, 12) for v in row] for row in self.rotation],
            "translation": [round(v, 12) for v in self.translation],
        }


FLIP = Transform.rotate((1.0, 0.0, 0.0), math.pi)
"""Turns a frame over (Z and Y reversed): applied when two outward frames mate face to face."""
