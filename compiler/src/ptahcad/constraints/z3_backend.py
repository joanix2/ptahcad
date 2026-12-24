"""Z3 adapter: exact rational optimisation and unsat cores for linear :class:`Problem` s."""

from __future__ import annotations

from fractions import Fraction

import z3

from ptahcad.constraints.linear import Constraint, Lin, Problem, Relation, Solution, Status

NAME = "z3"


def _expr(lin: Lin, vars_: dict[str, z3.ArithRef]) -> z3.ArithRef:
    total: z3.ArithRef = z3.RealVal(str(lin.constant))
    for name, coeff in sorted(lin.terms.items()):
        total = total + z3.RealVal(str(coeff)) * vars_[name]
    return total


def _formula(c: Constraint, vars_: dict[str, z3.ArithRef]) -> z3.BoolRef:
    lhs, rhs = _expr(c.lhs, vars_), _expr(c.rhs, vars_)
    match c.relation:
        case Relation.GE:
            return lhs >= rhs
        case Relation.LE:
            return lhs <= rhs
        case Relation.GT:
            return lhs > rhs
        case Relation.LT:
            return lhs < rhs
        case Relation.NE:
            return lhs != rhs
    return lhs == rhs


def _fraction(value: z3.ExprRef) -> Fraction:
    assert isinstance(value, z3.RatNumRef)
    return Fraction(value.numerator_as_long(), value.denominator_as_long())


def _bound_kind(value: z3.ExprRef) -> str:
    """'finite', 'infinite' (unbounded) or 'epsilon' (infimum not attained)."""
    text = str(value)
    if "oo" in text:
        return "infinite"
    if "epsilon" in text:
        return "epsilon"
    return "finite"


def _optimise(
    formulas: list[z3.BoolRef], objective: z3.ArithRef, timeout_ms: int
) -> tuple[str, Fraction | None]:
    opt = z3.Optimize()
    opt.set(timeout=timeout_ms)
    opt.add(*formulas)
    handle = opt.minimize(objective)
    verdict = opt.check()
    if verdict != z3.sat:
        raise RuntimeError(f"z3 optimisation returned {verdict}")
    kind = _bound_kind(handle.value())
    if kind != "finite":
        return kind, None
    return kind, _fraction(opt.model().eval(objective, model_completion=True))


def solve(problem: Problem, timeout_ms: int = 10_000) -> Solution:
    vars_ = {name: z3.Real(name) for name in sorted(problem.unknowns)}

    # 1. Feasibility, with one tracking literal per constraint for the unsat core.
    checker = z3.Solver()
    checker.set(timeout=timeout_ms, unsat_core=True)
    for c in problem.constraints:
        checker.assert_and_track(_formula(c, vars_), z3.Bool(f"c:{c.name}"))
    verdict = checker.check()
    if verdict == z3.unsat:
        core = sorted(str(lit)[2:] for lit in checker.unsat_core())
        return Solution(
            Status.INFEASIBLE, conflict=tuple(_minimise_core(problem, core, vars_)), solver=NAME
        )
    if verdict != z3.sat:
        raise RuntimeError(f"z3 returned {verdict} for '{problem.name}'")

    # 2. Lexicographic optimisation: each optimum is frozen before the next objective.
    formulas = [_formula(c, vars_) for c in problem.constraints]
    for _, objective in problem.objectives:
        expr = _expr(objective, vars_)
        kind, best = _optimise(formulas, expr, timeout_ms)
        if kind == "infinite":
            return Solution(Status.UNBOUNDED, solver=NAME)
        if kind == "epsilon":
            return Solution(Status.NOT_ATTAINED, solver=NAME)
        assert best is not None
        formulas.append(expr == z3.RealVal(str(best)))

    final = z3.Solver()
    final.set(timeout=timeout_ms)
    final.add(*formulas)
    if final.check() != z3.sat:  # pragma: no cover - the optima were feasible
        raise RuntimeError(f"z3 lost feasibility for '{problem.name}'")
    model = final.model()
    values = {name: _fraction(model.eval(v, model_completion=True)) for name, v in vars_.items()}

    # 3. Is every unknown determined, given the constraints and the optima?
    free: dict[str, tuple[Fraction | None, Fraction | None]] = {}
    for name, v in vars_.items():
        low_kind, low = _optimise(formulas, v, timeout_ms)
        high_kind, high = _optimise(formulas, -v, timeout_ms)
        top = -high if high is not None else None
        if low_kind != "finite" or high_kind != "finite" or low != top:
            free[name] = (low, top)
    active = tuple(c.name for c in problem.constraints if c.residual(values) == 0)
    if free:
        return Solution(Status.UNDERCONSTRAINED, values, active, free=free, solver=NAME)
    return Solution(Status.OPTIMAL, values, active, solver=NAME)


def _minimise_core(problem: Problem, core: list[str], vars_: dict[str, z3.ArithRef]) -> list[str]:
    """Deletion-based shrinking: every remaining constraint is necessary for the conflict."""
    kept = list(core)
    for name in list(kept):
        trial = [n for n in kept if n != name]
        s = z3.Solver()
        for n in trial:
            s.add(_formula(problem.constraint(n), vars_))
        if s.check() == z3.unsat:
            kept = trial
    return kept
