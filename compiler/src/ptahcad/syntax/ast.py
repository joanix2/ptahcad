"""Untyped abstract syntax tree (ADR-003).

Nodes are immutable and carry their source span. The tree mirrors the surface
syntax: it records what was written, not what it means. Names are unresolved
strings and quantities keep their literal unit text; the semantic stage
produces the typed tree in :mod:`ptahcad.semantic.typed`.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from fractions import Fraction
from typing import Any

from ptahcad.diagnostics import SourceSpan

# ---- Expressions ----------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Number:
    value: Fraction
    text: str
    span: SourceSpan


@dataclass(frozen=True, slots=True)
class Quantity:
    """A literal such as ``40mm``: magnitude in the written unit, unit unresolved."""

    magnitude: Fraction
    unit: str
    text: str
    span: SourceSpan


@dataclass(frozen=True, slots=True)
class Bool:
    value: bool
    span: SourceSpan


@dataclass(frozen=True, slots=True)
class Name:
    name: str
    span: SourceSpan


@dataclass(frozen=True, slots=True)
class Unary:
    op: str  # "-" or "+"
    operand: Expr
    span: SourceSpan


@dataclass(frozen=True, slots=True)
class Binary:
    op: str  # "+", "-", "*", "/", "^"
    left: Expr
    right: Expr
    span: SourceSpan


@dataclass(frozen=True, slots=True)
class Compare:
    """A comparison chain ``a <= b < c``: ``len(ops) == len(operands) - 1``."""

    operands: tuple[Expr, ...]
    ops: tuple[str, ...]
    span: SourceSpan


@dataclass(frozen=True, slots=True)
class Argument:
    name: str | None
    value: Expr
    span: SourceSpan


@dataclass(frozen=True, slots=True)
class Call:
    callee: Expr
    arguments: tuple[Argument, ...]
    span: SourceSpan


@dataclass(frozen=True, slots=True)
class TupleExpr:
    items: tuple[Expr, ...]
    span: SourceSpan


@dataclass(frozen=True, slots=True)
class ListExpr:
    items: tuple[Expr, ...]
    span: SourceSpan


@dataclass(frozen=True, slots=True)
class Member:
    """``instance.interface`` (only meaningful inside an assembly)."""

    base: Expr
    name: str
    name_span: SourceSpan
    span: SourceSpan


@dataclass(frozen=True, slots=True)
class Index:
    """``xs[i]``: an element of a list or tuple; ``i`` is a compile-time constant."""

    base: Expr
    index: Expr
    span: SourceSpan


@dataclass(frozen=True, slots=True)
class Conditional:
    """``if c then a else b``: ``c`` is a compile-time constant (ADR-022)."""

    condition: Expr
    then: Expr
    otherwise: Expr
    span: SourceSpan


@dataclass(frozen=True, slots=True)
class Logic:
    """``a and b``, ``a or b`` (two operands) and ``not a`` (one operand)."""

    op: str  # "and" | "or" | "not"
    operands: tuple[Expr, ...]
    span: SourceSpan


@dataclass(frozen=True, slots=True)
class Comprehension:
    """``[body for name in iterable]``, unrolled at compile time (ADR-022)."""

    body: Expr
    name: str
    name_span: SourceSpan
    iterable: Expr
    condition: Expr | None
    span: SourceSpan


@dataclass(frozen=True, slots=True)
class Text:
    """``"Package_DFN_QFN:QFN-32"``: a string, for names of footprints, pins and nets."""

    value: str
    span: SourceSpan


@dataclass(frozen=True, slots=True)
class Record:
    """``{front = a, back = b}``: named values, read with ``.front`` (ADR-022)."""

    names: tuple[str, ...]
    name_spans: tuple[SourceSpan, ...]
    values: tuple[Expr, ...]
    span: SourceSpan


Expr = (
    Number
    | Quantity
    | Bool
    | Name
    | Unary
    | Binary
    | Compare
    | Call
    | TupleExpr
    | ListExpr
    | Member
    | Index
    | Conditional
    | Logic
    | Comprehension
    | Record
    | Text
)

# ---- Declarations ----------------------------------------------------------


@dataclass(frozen=True, slots=True)
class TypeRef:
    """``Length``, ``List[Point]`` or ``(Length, Length)`` (``name`` is ``""`` for a tuple)."""

    name: str
    span: SourceSpan
    args: tuple[TypeRef, ...] = ()


@dataclass(frozen=True, slots=True)
class Domain:
    lower: Expr
    upper: Expr
    span: SourceSpan


@dataclass(frozen=True, slots=True)
class Let:
    name: str
    name_span: SourceSpan
    annotation: TypeRef | None
    value: Expr
    span: SourceSpan


@dataclass(frozen=True, slots=True)
class Param:
    name: str
    name_span: SourceSpan
    annotation: TypeRef
    value: Expr
    domain: Domain | None
    span: SourceSpan


@dataclass(frozen=True, slots=True)
class Unknown:
    name: str
    name_span: SourceSpan
    annotation: TypeRef
    domain: Domain | None
    span: SourceSpan


class ConstraintKind(StrEnum):
    REQUIRE = "require"
    PREFER = "prefer"
    MINIMIZE = "minimize"
    MAXIMIZE = "maximize"
    ASSERT = "assert"


@dataclass(frozen=True, slots=True)
class Constraint:
    kind: ConstraintKind
    label: str | None
    expr: Expr
    weight: Expr | None
    span: SourceSpan


@dataclass(frozen=True, slots=True)
class Geometry:
    value: Expr
    span: SourceSpan


@dataclass(frozen=True, slots=True)
class Interface:
    """``interface pivot = shaft(origin = (...), axis = Z)`` inside a part."""

    name: str
    name_span: SourceSpan
    value: Expr
    span: SourceSpan


@dataclass(frozen=True, slots=True)
class Material:
    """``material = PLA`` or ``material = lumped(9g)`` (milestone 5)."""

    value: Expr
    span: SourceSpan


@dataclass(frozen=True, slots=True)
class KeepClear:
    """``keep_clear = box(...)``: space no other body of an assembly may enter (ADR-030)."""

    value: Expr
    span: SourceSpan


PartItem = Let | Constraint | Geometry | Interface | Material | KeepClear


@dataclass(frozen=True, slots=True)
class Part:
    name: str
    name_span: SourceSpan
    items: tuple[PartItem, ...]
    span: SourceSpan
    category: str = "part"  # "part" (designed, printable) or "component" (purchased)


@dataclass(frozen=True, slots=True)
class Instance:
    name: str
    name_span: SourceSpan
    part: str
    part_span: SourceSpan
    span: SourceSpan


@dataclass(frozen=True, slots=True)
class Ground:
    ref: Expr
    span: SourceSpan


@dataclass(frozen=True, slots=True)
class Joint:
    """``joint shoulder = revolute(base.pivot, arm.hub, (-90deg, 90deg))``."""

    name: str
    name_span: SourceSpan
    value: Expr
    span: SourceSpan


@dataclass(frozen=True, slots=True)
class Cable:
    """``cable left_leg = [board.J2, hip.bus, knee.bus]``: plugs, in order (ADR-028)."""

    name: str
    name_span: SourceSpan
    value: Expr
    span: SourceSpan


AssemblyItem = Instance | Ground | Joint | Cable


@dataclass(frozen=True, slots=True)
class Assembly:
    name: str
    name_span: SourceSpan
    items: tuple[AssemblyItem, ...]
    span: SourceSpan


@dataclass(frozen=True, slots=True)
class SketchPoint:
    """``point a = (0mm, 10mm)``: a sketch point and its initial position."""

    name: str
    name_span: SourceSpan
    value: Expr
    span: SourceSpan


@dataclass(frozen=True, slots=True)
class SketchEdge:
    """``edge base = line(a, b)`` or ``edge dome = arc(center, start, end)``."""

    name: str
    name_span: SourceSpan
    value: Expr
    span: SourceSpan


@dataclass(frozen=True, slots=True)
class SketchConstraint:
    """``constrain [label:] expr``: a geometric constraint of a sketch."""

    label: str | None
    expr: Expr
    span: SourceSpan


SketchItem = Let | SketchPoint | SketchEdge | SketchConstraint


@dataclass(frozen=True, slots=True)
class Sketch:
    """A constrained planar profile (milestone 6, ADR-016)."""

    name: str
    name_span: SourceSpan
    items: tuple[SketchItem, ...]
    span: SourceSpan


@dataclass(frozen=True, slots=True)
class LaserField:
    """``thickness = 3mm`` inside a ``laser_cut`` or a ``generate`` block."""

    name: str
    name_span: SourceSpan
    value: Expr
    span: SourceSpan


@dataclass(frozen=True, slots=True)
class Generate:
    """A generative-design problem: domain, regions, supports and loads (ADR-020)."""

    name: str
    name_span: SourceSpan
    fields: tuple[LaserField, ...]
    span: SourceSpan


@dataclass(frozen=True, slots=True)
class LaserCut:
    """Flat parts of one thickness, nested on sheets and cut by laser (ADR-021)."""

    name: str
    name_span: SourceSpan
    fields: tuple[LaserField, ...]
    span: SourceSpan


@dataclass(frozen=True, slots=True)
class Board:
    """An electronic board: outline, placed parts and nets (ADR-024)."""

    name: str
    name_span: SourceSpan
    fields: tuple[LaserField, ...]
    span: SourceSpan


@dataclass(frozen=True, slots=True)
class FnParam:
    name: str
    name_span: SourceSpan
    annotation: TypeRef | None  # None: any value, typed where the function is called
    default: Expr | None
    span: SourceSpan


@dataclass(frozen=True, slots=True)
class Function:
    """``fn name(params) -> T = expr``, or a body ``{ let ... return expr }`` (ADR-022)."""

    name: str
    name_span: SourceSpan
    params: tuple[FnParam, ...]
    result: TypeRef | None
    lets: tuple[Let, ...]
    body: Expr
    span: SourceSpan


@dataclass(frozen=True, slots=True)
class TypeAlias:
    """``type Run = (Length, Length, Length)``: a name for a type (ADR-022)."""

    name: str
    name_span: SourceSpan
    value: TypeRef
    span: SourceSpan


@dataclass(frozen=True, slots=True)
class Import:
    """``import laser.box [as name]``: a library of the standard library (ADR-022)."""

    path: str
    alias: str
    span: SourceSpan


Item = (
    Let
    | Param
    | Unknown
    | Constraint
    | Part
    | Assembly
    | Sketch
    | Generate
    | LaserCut
    | Board
    | Function
    | Import
    | TypeAlias
)


@dataclass(frozen=True, slots=True)
class Program:
    module: str | None
    items: tuple[Item, ...]
    span: SourceSpan


# ---- Serialization ---------------------------------------------------------

AST_FORMAT_VERSION = 1


def to_json(node: object, *, spans: bool = True) -> Any:
    """Deterministic JSON-compatible view of any AST node, for tests and tools."""
    if isinstance(node, tuple):
        return [to_json(n, spans=spans) for n in node]
    if isinstance(node, Fraction):
        return str(node)
    if isinstance(node, SourceSpan):
        return node.to_json()
    if node is None or isinstance(node, str | bool | int):
        return node
    slots: tuple[str, ...] = getattr(type(node), "__slots__", ())
    data: dict[str, Any] = {"node": type(node).__name__}
    for slot in slots:
        if not spans and slot.endswith("span"):
            continue
        data[slot] = to_json(getattr(node, slot), spans=spans)
    return data
