"""Solve a typed sketch with SolveSpace and chain its edges into a closed profile.

The solver works in millimetres in one work plane. Fixed references (the
lines ``x = c`` and ``y = c`` used by coordinate constraints) live in group 1;
the sketch's points and edges live in group 2, the only group solved. A
constraint is translated only if its meaning in SolveSpace is exactly the
DSL's; anything else was already refused by the checker.

SolveSpace is GPL-3.0 (ADR-011, ADR-016): it is an optional extra, imported
only when a sketch is solved.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from fractions import Fraction
from typing import Any

from ptahcad import diagnostics as diag
from ptahcad.diagnostics import Diagnostic, Related
from ptahcad.geometry.ir import ArcSeg, LineSeg, Profile
from ptahcad.semantic import evaluate as ev
from ptahcad.semantic.typed import (
    SymbolKind,
    TCall,
    TCompare,
    TExpr,
    TRef,
    TSketch,
    TSketchConstraint,
    TypedProgram,
)

MM_PER_M = 1000.0
_EPS_M = 1e-9


@dataclass(frozen=True, slots=True)
class SketchResult:
    name: str
    profile: Profile | None
    points: dict[str, tuple[float, float]] = field(default_factory=dict)  # metres
    dof: int = 0
    diagnostics: tuple[Diagnostic, ...] = ()

    @property
    def ok(self) -> bool:
        return self.profile is not None and not diag.has_errors(self.diagnostics)


class _SketchError(Exception):
    def __init__(self, diagnostic: Diagnostic) -> None:
        super().__init__(diagnostic.message)
        self.diagnostic = diagnostic


def _load_solver() -> Any:
    try:
        import python_solvespace  # noqa: PLC0415 - optional GPL extra, imported on demand
    except ImportError:
        return None
    return python_solvespace


class _Builder:
    def __init__(
        self, slvs: Any, sketch: TSketch, lookup: Callable[[str], ev.Value | None]
    ) -> None:
        self.slvs = slvs
        self.sketch = sketch
        self.lookup = lookup
        self.sys = slvs.SolverSystem()
        self.sys.set_group(1)
        origin = self.sys.add_point_3d(0, 0, 0)
        self.normal = self.sys.add_normal_3d(1, 0, 0, 0)
        self.wp = self.sys.add_work_plane(origin, self.normal)
        self.points: dict[str, Any] = {}
        self.edges: dict[str, tuple[str, Any, list[Any]]] = {}
        self.handles: dict[int, TSketchConstraint] = {}
        self.fixed: dict[tuple[str, float], Any] = {}

    # ---- values -----------------------------------------------------------

    def mm(self, expr: TExpr, what: str) -> float:
        try:
            value = ev.evaluate_with(expr, self.lookup)
        except ev.EvalError as exc:
            raise _SketchError(diag.error(exc.code, exc.message, exc.span)) from None
        if not isinstance(value, Fraction | float) or isinstance(value, bool):
            raise _SketchError(  # pragma: no cover - the checker types sketch dimensions
                diag.error("E_SKETCH_NOT_CONSTANT", f"{what} is not a number", expr.span)
            )
        out = float(value) * MM_PER_M
        if not math.isfinite(out):
            raise _SketchError(diag.error("E_NUMERIC_OVERFLOW", f"{what} is not finite", expr.span))
        return out

    # ---- entities ---------------------------------------------------------

    def build(self) -> None:
        self.sys.set_group(2)
        for p in self.sketch.points:
            items = getattr(p.guess, "items", ())
            u, v = (self.mm(i, f"initial position of '{p.symbol.name}'") for i in items)
            self.points[p.symbol.qualified] = self.sys.add_point_2d(u, v, self.wp)
        for e in self.sketch.edges:
            pts = [self.points[q] for q in e.points]
            if e.kind == "line":
                handle = self.sys.add_line_2d(pts[0], pts[1], self.wp)
            else:
                handle = self.sys.add_arc(self.normal, pts[0], pts[1], pts[2], self.wp)
            self.edges[e.symbol.qualified] = (e.kind, handle, pts)
        for c in self.sketch.constraints:
            before = self.sys.cons_len()
            self.constraint(c)
            for h in range(before + 1, self.sys.cons_len() + 1):
                self.handles[h] = c

    def point(self, expr: TExpr) -> Any:
        assert isinstance(expr, TRef)
        assert expr.symbol.kind is SymbolKind.POINT
        return self.points[expr.symbol.qualified]

    def edge(self, expr: TExpr) -> tuple[str, Any, list[Any]]:
        assert isinstance(expr, TRef)
        assert expr.symbol.kind is SymbolKind.EDGE
        return self.edges[expr.symbol.qualified]

    def fixed_line(self, axis: str, value: float) -> Any:
        """The fixed line ``x = value`` (axis "x") or ``y = value`` (axis "y"), in group 1."""
        key = (axis, value)
        if key not in self.fixed:
            self.sys.set_group(1)
            if axis == "x":
                a = self.sys.add_point_2d(value, 0, self.wp)
                b = self.sys.add_point_2d(value, 1, self.wp)
            else:
                a = self.sys.add_point_2d(0, value, self.wp)
                b = self.sys.add_point_2d(1, value, self.wp)
            self.fixed[key] = self.sys.add_line_2d(a, b, self.wp)
            self.sys.set_group(2)
        return self.fixed[key]

    def constraint(self, c: TSketchConstraint) -> None:
        expr = c.expr
        s, wp = self.sys, self.wp
        if isinstance(expr, TCall):
            self.predicate(expr, c)
            return
        assert isinstance(expr, TCompare)
        left, right = expr.operands
        if (
            isinstance(left, TCall)
            and isinstance(right, TCall)
            and right.function
            in {
                "point_x",
                "point_y",
            }
            and left.function == right.function
        ):
            a = self.point(_one(dict(left.arguments)["point"]))
            b = self.point(_one(dict(right.arguments)["point"]))
            helper = s.add_line_2d(a, b, wp)
            (s.vertical if left.function == "point_x" else s.horizontal)(helper, wp)
            return
        measure, value_expr = (
            (left, right) if isinstance(left, TCall) and _is_measure(left) else (right, left)
        )
        assert isinstance(measure, TCall)
        value = self.mm(value_expr, "sketch dimension")
        args = dict(measure.arguments)
        match measure.function:
            case "point_x" | "point_y":
                line = self.fixed_line(measure.function[-1], value)
                s.coincident(self.point(_one(args["point"])), line, wp)
            case "distance":
                self.positive(value, c)
                s.distance(self.point(_one(args["a"])), self.point(_one(args["b"])), value, wp)
            case "length":
                self.positive(value, c)
                ends = self.edge(_one(args["edge"]))[2]
                s.distance(ends[0], ends[1], value, wp)
            case "radius":
                self.positive(value, c)
                s.diameter(self.edge(_one(args["edge"]))[1], 2 * value)
            case _:  # pragma: no cover - the checker only keeps these measures
                raise AssertionError(measure.function)

    def predicate(self, expr: TCall, c: TSketchConstraint) -> None:
        s, wp = self.sys, self.wp
        args = dict(expr.arguments)
        match expr.function:
            case "horizontal":
                s.horizontal(self.edge(_one(args["edge"]))[1], wp)
            case "vertical":
                s.vertical(self.edge(_one(args["edge"]))[1], wp)
            case "parallel":
                s.parallel(self.edge(_one(args["a"]))[1], self.edge(_one(args["b"]))[1], wp)
            case "perpendicular":
                s.perpendicular(self.edge(_one(args["a"]))[1], self.edge(_one(args["b"]))[1], wp)
            case "tangent":
                self.tangent(self.edge(_one(args["a"])), self.edge(_one(args["b"])), c)
            case "equal":
                s.equal(self.edge(_one(args["a"]))[1], self.edge(_one(args["b"]))[1], wp)
            case "on":
                point = self.point(_one(args["point"]))
                kind, handle, pts = self.edge(_one(args["edge"]))
                if kind == "line":
                    s.coincident(point, handle, wp)
                else:
                    # SolveSpace has no point-on-arc in 2D through this binding:
                    # |center-point| == |center-start| expresses the same thing.
                    center, start = pts[0], pts[1]
                    s.equal(s.add_line_2d(center, point, wp), s.add_line_2d(center, start, wp), wp)
            case _:  # pragma: no cover - the checker only keeps these predicates
                raise AssertionError(expr.function)

    def tangent(
        self,
        first: tuple[str, Any, list[Any]],
        second: tuple[str, Any, list[Any]],
        c: TSketchConstraint,
    ) -> None:
        """Tangency at the endpoint the two edges share.

        SolveSpace ties tangency to one end of each curve (its ``other`` flags), so
        the shared endpoint decides which end; the binding's ``tangent`` always
        picks the start of the arc, hence the direct ``add_constraint``.
        """
        if first[0] == "line":
            first, second = second, first
        if first[0] == "line":
            raise _SketchError(
                diag.error(
                    "E_SKETCH_UNSUPPORTED_CONSTRAINT",
                    "tangent needs at least one arc; use parallel for two lines",
                    c.span,
                )
            )
        ends_a, ends_b = _ends(first), _ends(second)
        shared = [(i, j) for i, a in enumerate(ends_a) for j, b in enumerate(ends_b) if a == b]
        if not shared:
            raise _SketchError(
                diag.error(
                    "E_SKETCH_UNSUPPORTED_CONSTRAINT",
                    "tangent edges must share an endpoint",
                    c.span,
                )
            )
        i, j = shared[0]
        kind = self.slvs.Constraint
        none = self.slvs.Entity.NONE
        if second[0] == "line":
            code, other, other2 = kind.ARC_LINE_TANGENT, i, 0
        else:
            code, other, other2 = kind.CURVE_CURVE_TANGENT, i, j
        self.sys.add_constraint(
            int(code), self.wp, 0.0, none, none, first[1], second[1], none, none, other, other2
        )

    def positive(self, value: float, c: TSketchConstraint) -> None:
        if value <= 0:
            raise _SketchError(
                diag.error(
                    "E_GEOM_NON_POSITIVE",
                    f"sketch dimension must be positive, got {value:g} mm",
                    c.span,
                )
            )

    def coords(self, qualified: str) -> tuple[float, float]:
        u, v = self.sys.params(self.points[qualified].params)
        return (u / MM_PER_M, v / MM_PER_M)


def _ends(edge: tuple[str, Any, list[Any]]) -> list[Any]:
    """An edge's two endpoint entities, in order (an arc's centre excluded)."""
    return edge[2][1:] if edge[0] == "arc" else edge[2]


def _one(value: TExpr | tuple[TExpr, ...]) -> TExpr:
    assert not isinstance(value, tuple)
    return value


def _is_measure(expr: TCall) -> bool:
    return expr.function in {"distance", "length", "radius", "point_x", "point_y"}


def solve_sketch(
    program: TypedProgram,
    sketch: TSketch,
    assignment: Mapping[str, ev.Value] | None = None,
) -> SketchResult:
    """Solve one sketch and chain its edges into a closed :class:`Profile`."""
    name = sketch.symbol.name
    slvs = _load_solver()
    if slvs is None:
        return SketchResult(
            name,
            None,
            diagnostics=(
                diag.error(
                    "E_SKETCH_SOLVER_MISSING",
                    f"sketch '{name}' needs the SolveSpace solver",
                    sketch.span,
                    hint="install the 'sketch' extra: uv sync --extra sketch",
                ),
            ),
        )
    lookup = ev.program_lookup(program.definitions, assignment or {})
    builder = _Builder(slvs, sketch, lookup)
    try:
        builder.build()
    except _SketchError as exc:
        return SketchResult(name, None, diagnostics=(exc.diagnostic,))
    flag = builder.sys.solve()
    if flag != slvs.ResultFlag.OKAY:
        culprits = sorted(
            {id(builder.handles[h]): builder.handles[h] for h in builder.sys.failures()
             if h in builder.handles}.values(),
            key=lambda c: (c.span.start, c.span.end),
        )  # fmt: skip
        related = tuple(Related("involved constraint", c.span) for c in culprits)
        if flag == slvs.ResultFlag.INCONSISTENT:
            d = diag.error(
                "E_SKETCH_INCONSISTENT",
                f"the constraints of sketch '{name}' contradict each other",
                sketch.span,
                related=related,
                hint="remove one of the listed constraints",
            )
        else:
            d = diag.error(
                "E_SKETCH_NOT_CONVERGED",
                f"the solver did not converge on sketch '{name}'",
                sketch.span,
                related=related,
                hint="move the initial positions of the points closer to the intended shape",
            )
        return SketchResult(name, None, diagnostics=(d,))
    points = {q: builder.coords(q) for q in builder.points}
    problems: list[Diagnostic] = []
    dof = int(builder.sys.dof())
    if dof > 0:
        problems.append(
            diag.warning(
                "W_SKETCH_UNDERCONSTRAINED",
                f"sketch '{name}' keeps {dof} degree(s) of freedom; the initial positions "
                "decide the shape",
                sketch.span,
            )
        )
    try:
        profile = _profile(sketch, points)
    except _SketchError as exc:
        return SketchResult(name, None, points, dof, (*problems, exc.diagnostic))
    return SketchResult(name, profile, points, dof, tuple(problems))


def _profile(sketch: TSketch, points: Mapping[str, tuple[float, float]]) -> Profile:
    segments: list[LineSeg | ArcSeg] = []
    ends: list[tuple[str, str]] = []
    for e in sketch.edges:
        if e.kind == "line":
            a, b = points[e.points[0]], points[e.points[1]]
            if math.dist(a, b) < _EPS_M:
                raise _SketchError(
                    diag.error("E_SKETCH_DEGENERATE", f"line '{e.symbol.name}' has zero length",
                               e.span)
                )  # fmt: skip
            segments.append(LineSeg(a, b))
            ends.append((e.points[0], e.points[1]))
        else:
            c, a, b = (points[q] for q in e.points)
            if math.dist(c, a) < _EPS_M:
                raise _SketchError(
                    diag.error("E_SKETCH_DEGENERATE", f"arc '{e.symbol.name}' has zero radius",
                               e.span)
                )  # fmt: skip
            segments.append(ArcSeg(c, a, b))
            ends.append((e.points[1], e.points[2]))
    degree: dict[str, int] = {}
    for first, last in ends:
        degree[first] = degree.get(first, 0) + 1
        degree[last] = degree.get(last, 0) + 1
    loose = sorted(q.split(".", 1)[1] for q, n in degree.items() if n != 2)
    if loose or not _connected(ends):
        detail = (
            "points " + ", ".join(loose) + " are not shared by exactly two edges"
            if loose
            else "the edges form more than one loop"
        )
        raise _SketchError(
            diag.error(
                "E_SKETCH_OPEN_PROFILE",
                f"sketch '{sketch.symbol.name}' is not one closed loop: {detail}",
                sketch.span,
            )
        )
    return Profile(sketch.symbol.name, tuple(segments))


def _connected(ends: list[tuple[str, str]]) -> bool:
    if not ends:
        return False
    graph: dict[str, set[str]] = {}
    for a, b in ends:
        graph.setdefault(a, set()).add(b)
        graph.setdefault(b, set()).add(a)
    seen: set[str] = set()
    stack = [ends[0][0]]
    while stack:
        n = stack.pop()
        if n in seen:
            continue
        seen.add(n)
        stack.extend(graph[n] - seen)
    return len(seen) == len(graph)


def solve_sketches(
    program: TypedProgram, assignment: Mapping[str, ev.Value] | None = None
) -> tuple[SketchResult, ...]:
    return tuple(solve_sketch(program, s, assignment) for s in program.sketches)
