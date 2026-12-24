"""Solver selection and the solve report of a program (milestone 3, ADR-006).

Two solvers implement :class:`ConstraintSolver`:

* ``z3`` for linear problems (any number of unknowns), exact rationals, unsat
  cores, lexicographic objectives;
* ``sympy`` for a single unknown with polynomial (or otherwise univariate)
  constraints.

A problem neither supports is reported with ``E_SOLVER_UNSUPPORTED``; it is
never approximated silently.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from fractions import Fraction
from typing import Any, Protocol

from ptahcad import diagnostics as diag
from ptahcad.constraints import z3_backend
from ptahcad.constraints.linear import Lin, Problem, Relation, Solution, Status
from ptahcad.constraints.program import (
    ConstraintIR,
    Item,
    ItemKind,
    Linearizer,
    NonLinearError,
    build_constraint_ir,
)
from ptahcad.diagnostics import Diagnostic, Related
from ptahcad.semantic.typed import TypedProgram
from ptahcad.units import DIMENSIONLESS

SOLVE_FORMAT_VERSION = 1


class ConstraintSolver(Protocol):
    name: str

    def supports(self, cir: ConstraintIR) -> str | None:
        """``None`` if supported, otherwise the reason it is not."""

    def solve(self, cir: ConstraintIR) -> Solution: ...


@dataclass(frozen=True, slots=True)
class SolveReport:
    status: Status | None  # None: nothing to solve, or unsupported
    solver: str | None
    values: Mapping[str, Fraction | float] = field(default_factory=dict)
    explanation: Mapping[str, tuple[str, ...]] = field(default_factory=dict)
    diagnostics: tuple[Diagnostic, ...] = ()

    @property
    def ok(self) -> bool:
        return not diag.has_errors(self.diagnostics)

    def to_json(self) -> dict[str, Any]:
        return {
            "format_version": SOLVE_FORMAT_VERSION,
            "status": self.status.value if self.status else None,
            "solver": self.solver,
            "values_si": {k: str(v) for k, v in sorted(self.values.items())},
            "explanation": {k: list(v) for k, v in sorted(self.explanation.items())},
            "diagnostics": [d.to_json() for d in self.diagnostics],
        }


# ---- Z3, linear ---------------------------------------------------------------


class Z3LinearSolver:
    name = "z3"

    def __init__(self) -> None:
        self._problem: Problem | None = None

    def problem(self, cir: ConstraintIR) -> Problem:
        lin = Linearizer(cir.program)
        pb = Problem(cir.program.module or "main")
        for name, dim in sorted(cir.unknowns.items()):
            pb.unknown(name, dim)
        penalty: Lin | None = None
        objectives: list[tuple[str, Lin]] = []
        for item in cir.items:
            if item.kind is ItemKind.OBJECTIVE:
                expr = lin.lin(item.lhs)
                objectives.append((item.id, -expr if item.negate else expr))
                continue
            assert item.relation is not None
            assert item.rhs is not None
            lhs, rhs = lin.lin(item.lhs), lin.lin(item.rhs)
            if item.kind is ItemKind.HARD:
                pb.require(item.id, lhs, item.relation, rhs, item.describe())
                continue
            # prefer: a non-negative slack, penalised by weight x slack (SI magnitude).
            slack = pb.unknown(f"slack:{item.id}", lhs.dimension)
            pb.require(f"{item.id}:slack>=0", slack, ">=", Lin.const(0, lhs.dimension), "slack")
            relaxed = {
                Relation.GE: (lhs + slack, rhs),
                Relation.GT: (lhs + slack, rhs),
                Relation.LE: (lhs - slack, rhs),
                Relation.LT: (lhs - slack, rhs),
            }.get(item.relation)
            if relaxed is None:  # == / != as a preference: |lhs - rhs| <= slack
                pb.require(f"{item.id}:upper", lhs - rhs, "<=", slack, item.describe())
                pb.require(f"{item.id}:lower", rhs - lhs, "<=", slack, item.describe())
            else:
                pb.require(item.id, relaxed[0], item.relation, relaxed[1], item.describe())
            # Slacks of different dimensions are summed as SI magnitudes (ADR-006).
            term = slack.scaled(item.weight, DIMENSIONLESS)
            penalty = term if penalty is None else penalty + term
        if penalty is not None:
            pb.minimize("preferences", penalty)
        for name, objective in objectives:
            pb.minimize(name, objective)
        return pb

    def supports(self, cir: ConstraintIR) -> str | None:
        try:
            self._problem = self.problem(cir)
        except NonLinearError as exc:
            return exc.reason
        return None

    def solve(self, cir: ConstraintIR) -> Solution:
        problem = self._problem or self.problem(cir)
        return z3_backend.solve(problem)


# ---- dispatcher -----------------------------------------------------------------


def _solvers() -> list[Any]:
    from ptahcad.constraints.sympy_backend import SympyUnivariateSolver  # noqa: PLC0415

    return [Z3LinearSolver(), SympyUnivariateSolver()]


def solve_program(program: TypedProgram) -> SolveReport:
    if not program.unknowns:
        return SolveReport(None, None)
    try:
        cir = build_constraint_ir(program)
    except NonLinearError as exc:
        return SolveReport(
            None,
            None,
            diagnostics=(diag.error("E_SOLVER_UNSUPPORTED", exc.reason, exc.span),),
        )
    reasons: list[str] = []
    for solver in _solvers():
        reason = solver.supports(cir)
        if reason is not None:
            reasons.append(f"{solver.name}: {reason}")
            continue
        return _report(cir, solver.name, solver.solve(cir), getattr(solver, "_problem", None))
    return SolveReport(
        None,
        None,
        diagnostics=(
            diag.error(
                "E_SOLVER_UNSUPPORTED",
                "no available solver supports these constraints (" + "; ".join(reasons) + ")",
                hint="linear constraints (any number of unknowns) and single-unknown polynomial "
                "constraints are supported",
            ),
        ),
    )


def _item_for(cir: ConstraintIR, constraint_name: str) -> Item | None:
    base = constraint_name.split(":slack", maxsplit=1)[0]
    base = base.removesuffix(":upper").removesuffix(":lower")
    for item in cir.items:
        if item.id in (constraint_name, base):
            return item
    return None


def _report(
    cir: ConstraintIR, solver: str, solution: Solution, problem: Problem | None
) -> SolveReport:
    user = {k: v for k, v in solution.values.items() if k in cir.unknowns}
    if solution.status is Status.INFEASIBLE:
        items = [i for n in solution.conflict if (i := _item_for(cir, n)) is not None]
        names = ", ".join(i.describe() for i in items)
        return SolveReport(
            solution.status,
            solver,
            diagnostics=(
                diag.error(
                    "E_UNSAT_CONSTRAINTS",
                    f"the constraints cannot all hold: {names}",
                    items[0].span if items else None,
                    hint="relax or remove one of the listed constraints",
                    related=tuple(
                        Related(f"conflicts: {i.describe()}", i.span)
                        for i in items[1:]
                        if i.span is not None
                    ),
                    subjects=tuple(i.id for i in items),
                ),
            ),
        )
    if solution.status is Status.UNBOUNDED:
        return SolveReport(
            solution.status,
            solver,
            diagnostics=(
                diag.error(
                    "E_UNBOUNDED_OBJECTIVE",
                    "an objective can be improved without limit",
                    hint="bound the unknowns, e.g. 'unknown x: Length in [a, b]'",
                ),
            ),
        )
    if solution.status is Status.NOT_ATTAINED:
        return SolveReport(
            solution.status,
            solver,
            diagnostics=(
                diag.error(
                    "E_OPTIMUM_NOT_ATTAINED",
                    "the optimum lies on a strict inequality and is never reached",
                    hint="use <= or >= instead of < or >",
                ),
            ),
        )
    explanation = _explain(cir, solution, problem)
    problems: list[Diagnostic] = []
    if solution.status is Status.UNDERCONSTRAINED:
        free = {k: v for k, v in solution.free.items() if k in cir.unknowns}
        detail = ", ".join(f"{k} in [{_si(lo)}, {_si(hi)}]" for k, (lo, hi) in sorted(free.items()))
        problems.append(
            diag.error(
                "E_UNDERCONSTRAINED",
                f"unknowns are not determined by the constraints and objectives: {detail}",
                hint="add an objective (minimize/maximize) or more constraints",
                subjects=tuple(sorted(free)),
            )
        )
        user = {}
    return SolveReport(solution.status, solver, user, explanation, tuple(problems))


def _si(v: Fraction | None) -> str:
    return "-inf/+inf" if v is None else f"{float(v):g}"


def _explain(
    cir: ConstraintIR, solution: Solution, problem: Problem | None
) -> dict[str, tuple[str, ...]]:
    """For each unknown: the objectives, then the active constraints that pin it."""
    out: dict[str, tuple[str, ...]] = {}
    objectives = [i.describe() for i in cir.items if i.kind is ItemKind.OBJECTIVE]
    for unknown in cir.unknowns:
        reasons: list[str] = []
        for name in solution.active:
            constraint = problem.constraint(name) if problem is not None else None
            mentions = constraint is not None and (
                unknown in constraint.lhs.terms or unknown in constraint.rhs.terms
            )
            item = _item_for(cir, name)
            if (
                item is not None
                and (mentions or problem is None)
                and item.describe() not in reasons
            ):
                reasons.append(f"active: {item.describe()}")
        out[unknown] = (*(f"objective: {o}" for o in objectives), *reasons)
    return out
