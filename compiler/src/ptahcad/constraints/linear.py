"""Linear expressions and constraints over named unknowns, exact in SI.

Every constraint carries a stable name and a provenance string (which
catalogue values and requirements produced it), so that a solution can say
*why* a dimension has its value and an infeasible problem can say *which*
requirements conflict.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from fractions import Fraction

from ptahcad.units import DIMENSIONLESS, Dimension


class DimensionMismatchError(ValueError):
    pass


def _exact(value: Fraction | int | float) -> Fraction:
    if isinstance(value, float):
        # Floats come from user input such as mm(0.3); keep their decimal reading.
        return Fraction(repr(value))
    return Fraction(value)


@dataclass(frozen=True, slots=True)
class Lin:
    """``sum(coeff * unknown) + constant``; all terms share one dimension."""

    terms: Mapping[str, Fraction]
    constant: Fraction
    dimension: Dimension

    @staticmethod
    def var(name: str, dimension: Dimension) -> Lin:
        return Lin({name: Fraction(1)}, Fraction(0), dimension)

    @staticmethod
    def const(value: Fraction | int | float, dimension: Dimension = DIMENSIONLESS) -> Lin:
        return Lin({}, _exact(value), dimension)

    def _coerce(self, other: Lin) -> Lin:
        if other.dimension != self.dimension:
            raise DimensionMismatchError(
                f"cannot combine {self.dimension.name()} and {other.dimension.name()}"
            )
        return other

    def __add__(self, other: Lin) -> Lin:
        other = self._coerce(other)
        terms = dict(self.terms)
        for k, v in other.terms.items():
            terms[k] = terms.get(k, Fraction(0)) + v
        return Lin(
            {k: v for k, v in terms.items() if v}, self.constant + other.constant, self.dimension
        )

    def __neg__(self) -> Lin:
        return Lin({k: -v for k, v in self.terms.items()}, -self.constant, self.dimension)

    def __sub__(self, other: Lin) -> Lin:
        return self + (-other)

    def __mul__(self, factor: Fraction | int) -> Lin:
        return self.scaled(Fraction(factor), self.dimension)

    def scaled(self, factor: Fraction, dimension: Dimension) -> Lin:
        """Multiply by a constant of another dimension (``dimension`` is the result's)."""
        if not factor:
            return Lin({}, Fraction(0), dimension)
        return Lin(
            {k: v * factor for k, v in self.terms.items()}, self.constant * factor, dimension
        )

    @property
    def is_constant(self) -> bool:
        return not self.terms

    __rmul__ = __mul__

    def __truediv__(self, divisor: Fraction | int) -> Lin:
        return self * (1 / Fraction(divisor))

    def evaluate(self, values: Mapping[str, Fraction]) -> Fraction:
        return self.constant + sum((c * values[k] for k, c in self.terms.items()), Fraction(0))

    def render(self) -> str:
        parts = [f"{c}*{k}" if c != 1 else k for k, c in sorted(self.terms.items())]
        if self.constant or not parts:
            parts.append(str(self.constant))
        return " + ".join(parts)


class Relation(StrEnum):
    GE = ">="
    LE = "<="
    EQ = "=="
    GT = ">"
    LT = "<"
    NE = "!="


@dataclass(frozen=True, slots=True)
class Constraint:
    name: str
    lhs: Lin
    relation: Relation
    rhs: Lin
    provenance: str  # human-readable origin, e.g. "SG90.length + 2 x clearance"

    def residual(self, values: Mapping[str, Fraction]) -> Fraction:
        """``lhs - rhs`` (>= 0 for GE when satisfied, <= 0 for LE, 0 for EQ)."""
        return self.lhs.evaluate(values) - self.rhs.evaluate(values)

    def satisfied(self, values: Mapping[str, Fraction]) -> bool:
        r = self.residual(values)
        return {
            Relation.GE: r >= 0,
            Relation.LE: r <= 0,
            Relation.EQ: r == 0,
            Relation.GT: r > 0,
            Relation.LT: r < 0,
            Relation.NE: r != 0,
        }[self.relation]


class Status(StrEnum):
    OPTIMAL = "optimal"  # feasible, and every unknown is determined
    INFEASIBLE = "infeasible"
    UNBOUNDED = "unbounded"  # an objective decreases without limit
    NOT_ATTAINED = "not_attained"  # the infimum lies on a strict inequality
    UNDERCONSTRAINED = "underconstrained"  # feasible, but some unknowns keep a range


@dataclass(frozen=True, slots=True)
class Solution:
    status: Status
    values: Mapping[str, Fraction] = field(default_factory=dict)
    # Constraints that hold with equality at the solution: they *determine* the values.
    active: tuple[str, ...] = ()
    # For an infeasible problem: a set of constraints that cannot hold together.
    conflict: tuple[str, ...] = ()
    # For an under-constrained problem: unknown -> (lowest, highest) feasible value.
    free: Mapping[str, tuple[Fraction | None, Fraction | None]] = field(default_factory=dict)
    solver: str = ""


class Problem:
    """Unknowns, named constraints and a lexicographic list of objectives to minimise."""

    def __init__(self, name: str) -> None:
        self.name = name
        self.unknowns: dict[str, Dimension] = {}
        self.docs: dict[str, str] = {}
        self.constraints: list[Constraint] = []
        self.objectives: list[tuple[str, Lin]] = []

    def unknown(self, name: str, dimension: Dimension, doc: str = "") -> Lin:
        if name in self.unknowns:
            raise ValueError(f"unknown '{name}' declared twice")
        self.unknowns[name] = dimension
        self.docs[name] = doc
        return Lin.var(name, dimension)

    def require(
        self, name: str, lhs: Lin, relation: Relation | str, rhs: Lin, provenance: str
    ) -> None:
        if any(c.name == name for c in self.constraints):
            raise ValueError(f"constraint '{name}' declared twice")
        if lhs.dimension != rhs.dimension:
            raise DimensionMismatchError(
                f"constraint '{name}' compares {lhs.dimension.name()} with {rhs.dimension.name()}"
            )
        for side in (lhs, rhs):
            for k in side.terms:
                if k not in self.unknowns:
                    raise ValueError(f"constraint '{name}' uses undeclared unknown '{k}'")
        self.constraints.append(Constraint(name, lhs, Relation(relation), rhs, provenance))

    def minimize(self, name: str, objective: Lin) -> None:
        self.objectives.append((name, objective))

    def constraint(self, name: str) -> Constraint:
        for c in self.constraints:
            if c.name == name:
                return c
        raise KeyError(name)
