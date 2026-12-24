"""Interactive 2D sketches, solved by SolveSpace through the compiler.

The sketcher edits a small JSON model (points, edges, constraint texts). This
module writes it back as a ``sketch`` block of the DSL, puts that block in the
program, and asks the compiler to solve it. The solver therefore never sees
anything the DSL could not express, and the text stays the source of truth.
"""

from __future__ import annotations

import re
from typing import Any

from ptahcad import api
from ptahcad import diagnostics as diag
from ptahcad.constraints.solve import solve_program
from ptahcad.sketch.solve import solve_sketch
from ptahcad.syntax import ast
from ptahcad.syntax.parser import parse
from pydantic import BaseModel, Field

from studio_api.services.blocks import replace_span
from studio_api.services.program import FILENAME, diagnostics_json

_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


class SketchPoint(BaseModel):
    name: str
    x: float  # mm, the initial position given to the solver
    y: float


class SketchEdge(BaseModel):
    name: str
    kind: str = Field(pattern="^(line|arc)$")
    points: list[str]  # line: (start, end); arc: (centre, start, end)


class SketchConstraint(BaseModel):
    text: str  # a DSL predicate, e.g. "horizontal(ab)" or "length(ab) == 20mm"
    label: str | None = None


class SketchModel(BaseModel):
    name: str
    lets: list[str] = []  # verbatim "let" lines kept from the source
    points: list[SketchPoint] = []
    edges: list[SketchEdge] = []
    constraints: list[SketchConstraint] = []


def _fmt(v: float) -> str:
    text = f"{v:.4f}".rstrip("0").rstrip(".")
    return "0" if text in {"-0", ""} else text


def render(model: SketchModel) -> str:
    """The ``sketch`` block for a model. Names are checked; texts are kept as written."""
    for n in [model.name, *(p.name for p in model.points), *(e.name for e in model.edges)]:
        if not _NAME.match(n):
            raise ValueError(f"'{n}' is not a valid name")
    lines = [f"sketch {model.name} {{"]
    lines += [f"    {let.strip()}" for let in model.lets]
    lines += [f"    point {p.name} = ({_fmt(p.x)}mm, {_fmt(p.y)}mm)" for p in model.points]
    for e in model.edges:
        expected = 2 if e.kind == "line" else 3
        if len(e.points) != expected:
            raise ValueError(f"edge '{e.name}': {e.kind} takes {expected} points")
        lines.append(f"    edge {e.name} = {e.kind}({', '.join(e.points)})")
    for c in model.constraints:
        label = f"{c.label}: " if c.label else ""
        lines.append(f"    constrain {label}{c.text.strip()}")
    lines.append("}")
    return "\n".join(lines)


def _find(program: ast.Program | None, name: str) -> ast.Sketch | None:
    if program is None:
        return None
    return next((i for i in program.items if isinstance(i, ast.Sketch) and i.name == name), None)


def _literal_mm(e: Any) -> float | None:
    if isinstance(e, ast.Quantity):
        factor = {"mm": 1.0, "cm": 10.0, "m": 1000.0}.get(e.unit)
        return float(e.magnitude) * factor if factor else None
    if isinstance(e, ast.Unary) and e.op == "-":
        inner = _literal_mm(e.operand)
        return -inner if inner is not None else None
    return None


def extract(source: str, name: str) -> dict[str, Any]:
    """The sketch named ``name`` as a model, with solved positions when it solves."""
    parsed = parse(source, FILENAME)
    node = _find(parsed.program, name)
    if node is None:
        raise KeyError(f"no sketch '{name}'")
    model = SketchModel(name=name)
    for item in node.items:
        text = source[item.span.start : item.span.end]
        match item:
            case ast.Let():
                model.lets.append(text)
            case ast.SketchPoint():
                items = item.value.items if isinstance(item.value, ast.TupleExpr) else ()
                xy = [_literal_mm(i) for i in items] if len(items) == 2 else [None, None]
                model.points.append(SketchPoint(name=item.name, x=xy[0] or 0.0, y=xy[1] or 0.0))
            case ast.SketchEdge():
                v = item.value
                if isinstance(v, ast.Call) and isinstance(v.callee, ast.Name):
                    pts = [a.value.name for a in v.arguments if isinstance(a.value, ast.Name)]
                    model.edges.append(SketchEdge(name=item.name, kind=v.callee.name, points=pts))
            case ast.SketchConstraint():
                model.constraints.append(
                    SketchConstraint(
                        text=source[item.expr.span.start : item.expr.span.end], label=item.label
                    )
                )
    solved = _solve(source, name)
    for p in model.points:
        if p.name in solved.get("points", {}):
            p.x, p.y = solved["points"][p.name]
    return {"model": model.model_dump(), **solved}


def _solve(source: str, name: str) -> dict[str, Any]:
    result = api.check_source(source, FILENAME)
    if not result.ok or result.typed is None:
        return {
            "ok": False,
            "points": {},
            "dof": None,
            "closed": False,
            "diagnostics": diagnostics_json(result.diagnostics),
        }
    program = result.typed
    sketch = next((s for s in program.sketches if s.symbol.name == name), None)
    if sketch is None:  # pragma: no cover - the parser found it, the checker keeps it
        return {"ok": False, "points": {}, "dof": None, "closed": False, "diagnostics": []}
    values: dict[str, Any] = {}
    if program.unknowns:
        report = solve_program(program)
        if report.ok:
            values = dict(report.values)
    solved = solve_sketch(program, sketch, values)
    points = {
        q.split(".", 1)[-1]: [round(x * 1000, 6), round(y * 1000, 6)]
        for q, (x, y) in solved.points.items()
    }
    return {
        "ok": not diag.has_errors(solved.diagnostics),
        "points": points,
        "dof": solved.dof if solved.points else None,
        "closed": solved.profile is not None,
        "diagnostics": diagnostics_json(solved.diagnostics),
    }


def apply(source: str, model: SketchModel) -> dict[str, Any]:
    """Write the model into the program (replacing a sketch of the same name or
    appending it) and solve it. Solved positions become the next initial guesses."""
    block = render(model)
    parsed = parse(source, FILENAME)
    node = _find(parsed.program, model.name)
    if node is not None:
        new_source = replace_span(source, node.span.start, node.span.end, block)
    else:
        sep = "" if source.endswith("\n") or not source else "\n"
        new_source = f"{source}{sep}\n{block}\n"
    solved = _solve(new_source, model.name)
    if solved["points"]:
        for p in model.points:
            if p.name in solved["points"]:
                p.x, p.y = solved["points"][p.name]
        settled = render(model)
        node = _find(parse(new_source, FILENAME).program, model.name)
        if node is not None:
            new_source = replace_span(new_source, node.span.start, node.span.end, settled)
    return {"source": new_source, "model": model.model_dump(), **solved}
