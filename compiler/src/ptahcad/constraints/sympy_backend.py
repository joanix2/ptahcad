"""SymPy solver for problems with a single unknown (polynomial or other univariate forms).

The feasible set is computed exactly as a union of intervals and points; each
objective is then minimised over it from its boundary points and stationary
points. Preferences (soft constraints) are not supported here.
"""

from __future__ import annotations

from fractions import Fraction
from typing import Any

from ptahcad.constraints.linear import Solution, Status
from ptahcad.constraints.program import ConstraintIR, Item, ItemKind
from ptahcad.symbolic import SymbolicUnsupportedError, to_sympy

NAME = "sympy"


def _sp() -> Any:
    import sympy  # noqa: PLC0415 - optional dependency (symbolic extra)

    return sympy


def _set_of(sp: Any, item: Item, cir: ConstraintIR, x: Any) -> Any:
    assert item.rhs is not None
    assert item.relation is not None
    lhs = to_sympy(item.lhs, cir.program)
    rhs = to_sympy(item.rhs, cir.program)
    expr = sp.simplify(lhs - rhs)
    op = item.relation.value
    if op == "==":
        return sp.solveset(sp.Eq(expr, 0), x, sp.S.Reals)
    if op == "!=":
        return sp.S.Reals - sp.solveset(sp.Eq(expr, 0), x, sp.S.Reals)
    relation = {"<": sp.Lt, "<=": sp.Le, ">": sp.Gt, ">=": sp.Ge}[op](expr, 0)
    return sp.solveset(relation, x, sp.S.Reals)


def _value(sp: Any, v: Any) -> Fraction | float:
    if v.is_Rational:
        return Fraction(int(v.p), int(v.q))
    return float(sp.N(v, 30))


class SympyUnivariateSolver:
    name = NAME

    def supports(self, cir: ConstraintIR) -> str | None:
        if len(cir.unknowns) != 1:
            return f"{len(cir.unknowns)} unknowns (only one is supported)"
        if any(i.kind is ItemKind.SOFT for i in cir.items):
            return "preferences (prefer) are not supported"
        try:
            sp = _sp()
        except ImportError:  # pragma: no cover - installed with the symbolic extra
            return "SymPy is not installed (symbolic extra)"
        (name,) = cir.unknowns
        x = sp.Symbol(name, real=True)
        try:
            for item in cir.items:
                if item.kind is ItemKind.OBJECTIVE:
                    to_sympy(item.lhs, cir.program)
                    continue
                s = _set_of(sp, item, cir, x)
                if isinstance(s, sp.ConditionSet):
                    return f"cannot solve {item.describe()} in closed form"
        except SymbolicUnsupportedError as exc:
            return str(exc)
        return None

    def solve(self, cir: ConstraintIR) -> Solution:
        sp = _sp()
        (name,) = cir.unknowns
        x = sp.Symbol(name, real=True)
        hard = [i for i in cir.items if i.kind is ItemKind.HARD]
        sets = {i.id: _set_of(sp, i, cir, x) for i in hard}
        feasible = sp.S.Reals
        for s in sets.values():
            feasible = sp.Intersection(feasible, s)
        if feasible.is_empty:
            return Solution(Status.INFEASIBLE, conflict=tuple(_core(sp, sets)), solver=NAME)

        for item in (i for i in cir.items if i.kind is ItemKind.OBJECTIVE):
            f = to_sympy(item.lhs, cir.program)
            if item.negate:
                f = -f
            outcome = _minimise(sp, f, x, feasible)
            if isinstance(outcome, Status):
                return Solution(outcome, solver=NAME)
            feasible = outcome

        if isinstance(feasible, sp.FiniteSet) and len(feasible) == 1:
            (point,) = tuple(feasible)
            value = _value(sp, point)
            active = tuple(
                i.id
                for i in hard
                if sp.simplify(
                    (to_sympy(i.lhs, cir.program) - to_sympy(i.rhs, cir.program)).subs(x, point)  # type: ignore[arg-type]
                )
                == 0
            )
            return Solution(Status.OPTIMAL, {name: value}, active, solver=NAME)  # type: ignore[dict-item]
        low, high = feasible.inf, feasible.sup
        free = {
            name: (
                None if low.is_infinite else Fraction(str(sp.nsimplify(low))),
                None if high.is_infinite else Fraction(str(sp.nsimplify(high))),
            )
        }
        return Solution(Status.UNDERCONSTRAINED, free=free, solver=NAME)


def _minimise(sp: Any, f: Any, x: Any, feasible: Any) -> Any:
    """Arg-min set of ``f`` over ``feasible``, or a failure status."""
    if not f.has(x):
        return feasible  # constant objective: does not choose
    if isinstance(feasible, sp.FiniteSet):
        candidates = list(feasible)
    else:
        critical = sp.solveset(sp.diff(f, x), x, sp.S.Reals)
        # Note: sp.FiniteSet() is EmptySet, which is not a FiniteSet instance.
        if not (critical.is_empty or isinstance(critical, sp.FiniteSet)):
            return Status.NOT_ATTAINED  # infinitely many stationary points: not handled
        points = [] if critical.is_empty else list(critical)
        candidates = [c for c in points if feasible.contains(c) == sp.true]
        candidates += [b for b in feasible.boundary if b.is_finite]
    best = None
    for c in candidates:
        value = sp.simplify(f.subs(x, c))
        if best is None or sp.simplify(value - best) < 0:
            best = value
    # Behaviour at the ends of the feasible set (open bounds or infinity).
    for end in (feasible.inf, feasible.sup):
        limit = sp.limit(f, x, end) if end.is_infinite else f.subs(x, end)
        if limit.is_infinite and limit.is_extended_negative:
            return Status.UNBOUNDED
        if best is None or sp.simplify(limit - best) < 0:
            return Status.NOT_ATTAINED
    attained = [c for c in candidates if feasible.contains(c) == sp.true]
    winners = [c for c in attained if sp.simplify(f.subs(x, c) - best) == 0]
    if not winners:
        return Status.NOT_ATTAINED
    return sp.FiniteSet(*winners)


def _core(sp: Any, sets: dict[str, Any]) -> list[str]:
    """Deletion-based minimal conflicting subset."""
    kept = sorted(sets)
    for name in list(kept):
        trial = [n for n in kept if n != name]
        feasible = sp.S.Reals
        for n in trial:
            feasible = sp.Intersection(feasible, sets[n])
        if feasible.is_empty:
            kept = trial
    return kept
