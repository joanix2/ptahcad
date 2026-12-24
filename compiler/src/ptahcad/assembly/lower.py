"""Lowering of typed assemblies to the System IR.

Interface frames are evaluated with the solved values of the unknowns, every
part becomes a :class:`~ptahcad.ir.model.ComponentDef`, and the System IR
derives rigid bodies, placements and degrees of freedom. Its diagnostics,
which name model entities, are given back the source span of the declaration
that introduced each entity.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from fractions import Fraction

from ptahcad import diagnostics as diag
from ptahcad.diagnostics import Diagnostic, SourceSpan
from ptahcad.ir.model import (
    Assembly,
    ComponentDef,
    InterfaceDef,
    InterfaceKind,
    InterfaceRef,
    SystemModel,
)
from ptahcad.ir.quantity import Quantity
from ptahcad.ir.transform import Transform
from ptahcad.semantic import evaluate as ev
from ptahcad.semantic.typed import TAssembly, TExpr, TInterface, TPart, TypedProgram
from ptahcad.units import ANGLE, LENGTH

_KINDS = {
    "mount": (InterfaceKind.MOUNT, False),
    "shaft": (InterfaceKind.SHAFT, False),
    "output": (InterfaceKind.SHAFT, True),
    "bore": (InterfaceKind.BORE, False),
    "rail": (InterfaceKind.RAIL, False),
    "carriage": (InterfaceKind.CARRIAGE, False),
}


@dataclass(frozen=True, slots=True)
class LoweredAssembly:
    name: str
    model: SystemModel | None
    parts: Mapping[str, TPart]  # instance id -> part
    diagnostics: tuple[Diagnostic, ...]

    @property
    def ok(self) -> bool:
        return self.model is not None and not diag.has_errors(self.diagnostics)


class _UnresolvedError(Exception):
    def __init__(self, diagnostic: Diagnostic) -> None:
        super().__init__(diagnostic.message)
        self.diagnostic = diagnostic


def align_z(axis: tuple[float, float, float]) -> Transform:
    """The rotation taking +Z to ``axis`` along the shortest arc (Rx(pi) for -Z)."""
    x, y, z = axis
    n = math.sqrt(x * x + y * y + z * z)
    x, y, z = x / n, y / n, z / n
    if z > 1 - 1e-12:
        return Transform.identity()
    if z < -1 + 1e-12:
        return Transform.rotate((1.0, 0.0, 0.0), math.pi)
    return Transform.rotate((-y, x, 0.0), math.acos(max(-1.0, min(1.0, z))))


def frame_zx(
    axis: tuple[float, float, float], xaxis: tuple[float, float, float]
) -> Transform | None:
    """The rotation whose Z is ``axis`` and whose X is ``xaxis`` made orthogonal to it."""
    n = math.sqrt(sum(v * v for v in axis))
    z = (axis[0] / n, axis[1] / n, axis[2] / n)
    d = sum(xaxis[k] * z[k] for k in range(3))
    x = tuple(xaxis[k] - d * z[k] for k in range(3))
    nx = math.sqrt(sum(v * v for v in x))
    if nx <= 1e-9 * max(1.0, math.sqrt(sum(v * v for v in xaxis))):
        return None
    x = (x[0] / nx, x[1] / nx, x[2] / nx)
    y = (z[1] * x[2] - z[2] * x[1], z[2] * x[0] - z[0] * x[2], z[0] * x[1] - z[1] * x[0])
    rows = tuple((x[k], y[k], z[k]) for k in range(3))
    return Transform(rows, (0.0, 0.0, 0.0))  # type: ignore[arg-type]


def _vector(
    expr: TExpr, lookup: Callable[[str], ev.Value | None], what: str
) -> tuple[float, float, float]:
    try:
        value = ev.evaluate_with(expr, lookup)
    except ev.EvalError as exc:
        raise _UnresolvedError(diag.error(exc.code, exc.message, exc.span)) from None
    if not (isinstance(value, tuple) and len(value) == 3) or any(
        not isinstance(v, Fraction | float) or isinstance(v, bool) for v in value
    ):
        missing = sorted(expr.unknowns)
        raise _UnresolvedError(
            diag.error(
                "E_GEOM_UNRESOLVED_UNKNOWN",
                f"{what} depends on unknown(s) without a value: {', '.join(missing)}"
                if missing
                else f"{what} is not a constant vector",
                expr.span,
            )
        )
    return (float(value[0]), float(value[1]), float(value[2]))  # type: ignore[arg-type]


def _interface(
    part: TPart, i: TInterface, lookup: Callable[[str], ev.Value | None]
) -> InterfaceDef:
    origin = _vector(i.origin, lookup, f"origin of {part.symbol.name}.{i.name}")
    axis = _vector(i.axis, lookup, f"axis of {part.symbol.name}.{i.name}")
    kind, actuated = _KINDS[i.kind]
    if i.xaxis is None:
        rotation = align_z(axis)
    else:
        xaxis = _vector(i.xaxis, lookup, f"xaxis of {part.symbol.name}.{i.name}")
        found = frame_zx(axis, xaxis)
        if found is None:
            raise _UnresolvedError(
                diag.error(
                    "E_INTERFACE_XAXIS",
                    f"xaxis of {part.symbol.name}.{i.name} is zero or parallel to its axis",
                    i.xaxis.span,
                )
            )
        rotation = found
    frame = Transform.translate(*origin) @ rotation
    return InterfaceDef(i.name, kind, frame, actuated, doc=i.kind)


def lower_assembly(
    program: TypedProgram, assembly: TAssembly, assignment: Mapping[str, ev.Value] | None = None
) -> LoweredAssembly:
    lookup = ev.program_lookup(program.definitions, assignment or {})
    parts = {p.symbol.name: p for p in program.parts}
    defs: dict[str, ComponentDef] = {}
    try:
        for inst in assembly.instances:
            part = parts[inst.part]
            if inst.part not in defs:
                defs[inst.part] = ComponentDef(
                    inst.part,
                    tuple(_interface(part, i, lookup) for i in part.interfaces),
                    category="purchased" if part.category == "component" else "generated",
                )
    except _UnresolvedError as exc:
        return LoweredAssembly(assembly.symbol.name, None, {}, (exc.diagnostic,))

    spans: dict[str, SourceSpan] = {}
    builder = Assembly(assembly.symbol.name)
    handles = {}
    for inst in assembly.instances:
        handles[inst.name] = builder.add(inst.name, defs[inst.part])
        spans[inst.name] = inst.span
    if assembly.ground is not None:
        g = assembly.ground
        builder.ground(InterfaceRef(g.instance, g.interface))
        spans[f"{g.instance}.{g.interface}"] = g.span
    for j in assembly.joints:
        parent = InterfaceRef(j.parent.instance, j.parent.interface)
        child = InterfaceRef(j.child.instance, j.child.interface)
        spans[j.name] = j.span
        spans.setdefault(str(parent), j.parent.span)
        spans.setdefault(str(child), j.child.span)
        if j.kind == "fixed":
            turn = 0.0
            if j.turn is not None:
                angle = ev.evaluate_with(j.turn, lookup)
                assert isinstance(angle, Fraction | float)
                turn = float(angle)
            builder.fix(j.name, parent, child, turn=turn)
            continue
        assert j.limits is not None
        dimension = ANGLE if j.kind == "revolute" else LENGTH
        lo, hi = (ev.evaluate_with(x, lookup) for x in j.limits)
        assert isinstance(lo, Fraction | float)
        assert isinstance(hi, Fraction | float)
        limits = (Quantity(lo, dimension), Quantity(hi, dimension))
        ratio = 1.0
        if j.ratio is not None:
            value = ev.evaluate_with(j.ratio, lookup)
            assert isinstance(value, Fraction | float)
            ratio = float(value)
        (builder.revolute if j.kind == "revolute" else builder.prismatic)(
            j.name, parent, child, limits, follows=j.follows, ratio=ratio
        )
    model = builder.build()
    located = tuple(_locate(d, spans, assembly.span) for d in model.diagnostics)
    instance_parts = {inst.name: parts[inst.part] for inst in assembly.instances}
    return LoweredAssembly(assembly.symbol.name, model, instance_parts, located)


def _locate(d: Diagnostic, spans: Mapping[str, SourceSpan], fallback: SourceSpan) -> Diagnostic:
    if d.span is not None:
        return d
    for subject in d.subjects:
        if subject in spans:
            return replace(d, span=spans[subject])
    return replace(d, span=fallback)


def lower_assemblies(
    program: TypedProgram, assignment: Mapping[str, ev.Value] | None = None
) -> tuple[LoweredAssembly, ...]:
    return tuple(lower_assembly(program, a, assignment) for a in program.assemblies)
