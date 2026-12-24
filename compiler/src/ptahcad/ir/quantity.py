"""Dimensioned quantities for the Python front-end of the System IR.

Reuses the unit table and dimension algebra of :mod:`ptahcad.units`, so the
DSL and the Python API cannot disagree on units. Values are stored in SI;
mixing incompatible dimensions raises :class:`DimensionError` immediately.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from fractions import Fraction

from ptahcad.units import ANGLE, DIMENSIONLESS, LENGTH, Dimension, parse_unit

Real = Fraction | float

_LITERAL = re.compile(r"^\s*([+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?)\s*(\S*)\s*$")


class DimensionError(ValueError):
    pass


@dataclass(frozen=True, slots=True)
class Quantity:
    si: Real
    dimension: Dimension

    # ---- construction ------------------------------------------------------

    @staticmethod
    def parse(text: str) -> Quantity:
        """``Quantity.parse("22.5mm")``; a bare number is dimensionless."""
        match = _LITERAL.match(text)
        if match is None:
            raise ValueError(f"not a quantity literal: {text!r}")
        magnitude, unit_text = Fraction(match.group(1)), match.group(2)
        if not unit_text:
            return Quantity(magnitude, DIMENSIONLESS)
        unit = parse_unit(unit_text)
        si: Real = magnitude * unit.scale.rational
        if unit.scale.pi_power:
            si = float(si) * math.pi**unit.scale.pi_power
        return Quantity(si, unit.dimension)

    # ---- arithmetic -------------------------------------------------------

    def _same(self, other: Quantity, op: str) -> None:
        if self.dimension != other.dimension:
            raise DimensionError(
                f"cannot {op} {self.dimension.name()} and {other.dimension.name()}"
            )

    def __add__(self, other: Quantity) -> Quantity:
        self._same(other, "add")
        return Quantity(self.si + other.si, self.dimension)

    def __sub__(self, other: Quantity) -> Quantity:
        self._same(other, "subtract")
        return Quantity(self.si - other.si, self.dimension)

    def __neg__(self) -> Quantity:
        return Quantity(-self.si, self.dimension)

    def __mul__(self, other: Quantity | int | Fraction | float) -> Quantity:
        if isinstance(other, Quantity):
            return Quantity(self.si * other.si, self.dimension * other.dimension)
        return Quantity(self.si * other, self.dimension)

    __rmul__ = __mul__

    def __truediv__(self, other: Quantity | int | Fraction | float) -> Quantity:
        if isinstance(other, Quantity):
            return Quantity(self.si / other.si, self.dimension / other.dimension)
        return Quantity(self.si / other, self.dimension)

    def __lt__(self, other: Quantity) -> bool:
        self._same(other, "compare")
        return self.si < other.si

    def __le__(self, other: Quantity) -> bool:
        self._same(other, "compare")
        return self.si <= other.si

    def expect(self, dimension: Dimension, what: str) -> Quantity:
        if self.dimension != dimension:
            raise DimensionError(f"{what} must be {dimension.name()}, got {self.dimension.name()}")
        return self

    def __float__(self) -> float:
        return float(self.si)

    def __str__(self) -> str:
        if self.dimension == LENGTH:
            return f"{float(self.si) * 1000:g} mm"
        if self.dimension == ANGLE:
            return f"{math.degrees(float(self.si)):g} deg"
        return f"{float(self.si):g} {self.dimension.name()} (SI)"


def q(text: str) -> Quantity:
    """Shorthand: ``q("40mm")``."""
    return Quantity.parse(text)


def mm(value: int | Fraction | float | str) -> Quantity:
    return Quantity(
        Fraction(value) / 1000 if not isinstance(value, float) else value / 1000, LENGTH
    )


def deg(value: int | Fraction | float) -> Quantity:
    return Quantity(math.radians(float(value)), ANGLE)
