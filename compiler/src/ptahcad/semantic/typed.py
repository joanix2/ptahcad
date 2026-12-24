"""Typed AST: the output of semantic analysis (ADR-003).

Every expression node carries its static :class:`Type`, its source span and
the set of unknowns it depends on. Names are resolved to :class:`Symbol`
objects and quantity literals to SI-scaled units. Nothing here is evaluated
geometry: geometric calls stay symbolic until the Geometry IR (milestone 2).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum
from fractions import Fraction
from typing import Any

from ptahcad.diagnostics import SourceSpan
from ptahcad.semantic.types import Type
from ptahcad.syntax.ast import ConstraintKind
from ptahcad.units import Unit


class SymbolKind(StrEnum):
    PARAMETER = "parameter"
    UNKNOWN = "unknown"
    LET = "let"
    PART = "part"
    ASSEMBLY = "assembly"
    SKETCH = "sketch"
    GENERATE = "generate"
    LASER_CUT = "laser_cut"
    BOARD = "board"
    POINT = "point"
    EDGE = "edge"
    FUNCTION = "function"
    BUILTIN_FUNCTION = "builtin_function"
    BUILTIN_CONSTANT = "builtin_constant"


@dataclass(frozen=True, slots=True)
class Symbol:
    """A resolved name. ``qualified`` is unique program-wide (``plate.body``)."""

    name: str
    qualified: str
    kind: SymbolKind
    span: SourceSpan | None


@dataclass(frozen=True, slots=True)
class TLiteral:
    """Numeric literal. ``si_value`` is the value in canonical SI units."""

    type: Type
    span: SourceSpan
    magnitude: Fraction
    unit: Unit | None
    si_value: Fraction | float
    unknowns: frozenset[str] = frozenset()


@dataclass(frozen=True, slots=True)
class TBool:
    type: Type
    span: SourceSpan
    value: bool
    unknowns: frozenset[str] = frozenset()


@dataclass(frozen=True, slots=True)
class TRef:
    type: Type
    span: SourceSpan
    symbol: Symbol
    unknowns: frozenset[str] = frozenset()


@dataclass(frozen=True, slots=True)
class TUnary:
    type: Type
    span: SourceSpan
    op: str
    operand: TExpr
    unknowns: frozenset[str] = frozenset()


@dataclass(frozen=True, slots=True)
class TBinary:
    type: Type
    span: SourceSpan
    op: str
    left: TExpr
    right: TExpr
    unknowns: frozenset[str] = frozenset()


@dataclass(frozen=True, slots=True)
class TCompare:
    type: Type
    span: SourceSpan
    operands: tuple[TExpr, ...]
    ops: tuple[str, ...]
    unknowns: frozenset[str] = frozenset()


@dataclass(frozen=True, slots=True)
class TCall:
    """Call of a built-in. ``arguments`` maps every parameter to its bound value."""

    type: Type
    span: SourceSpan
    function: str
    arguments: tuple[tuple[str, TExpr | tuple[TExpr, ...]], ...]
    unknowns: frozenset[str] = frozenset()

    def argument(self, name: str) -> TExpr | tuple[TExpr, ...]:
        for key, value in self.arguments:
            if key == name:
                return value
        raise KeyError(name)


@dataclass(frozen=True, slots=True)
class TTuple:
    type: Type
    span: SourceSpan
    items: tuple[TExpr, ...]
    unknowns: frozenset[str] = frozenset()


@dataclass(frozen=True, slots=True)
class TList:
    type: Type
    span: SourceSpan
    items: tuple[TExpr, ...]
    unknowns: frozenset[str] = frozenset()


@dataclass(frozen=True, slots=True)
class TRecord:
    """Named values; ``rec.name`` is resolved by the checker to the value itself."""

    type: Type
    span: SourceSpan
    names: tuple[str, ...]
    items: tuple[TExpr, ...]
    unknowns: frozenset[str] = frozenset()


@dataclass(frozen=True, slots=True)
class TText:
    """A text literal: a footprint, part, pin or net name (ADR-024)."""

    type: Type
    span: SourceSpan
    value: str
    unknowns: frozenset[str] = frozenset()


TExpr = (
    TLiteral | TBool | TRef | TUnary | TBinary | TCompare | TCall | TTuple | TList | TRecord | TText
)


@dataclass(frozen=True, slots=True)
class TDomain:
    lower: TExpr
    upper: TExpr
    span: SourceSpan


@dataclass(frozen=True, slots=True)
class TParameter:
    symbol: Symbol
    type: Type
    value: TExpr
    domain: TDomain | None
    span: SourceSpan


@dataclass(frozen=True, slots=True)
class TUnknown:
    symbol: Symbol
    type: Type
    domain: TDomain | None
    span: SourceSpan


@dataclass(frozen=True, slots=True)
class TLet:
    symbol: Symbol
    type: Type
    value: TExpr
    span: SourceSpan


@dataclass(frozen=True, slots=True)
class TConstraint:
    """A constraint, objective or assertion with a stable identifier for provenance."""

    id: str
    kind: ConstraintKind
    label: str | None
    expr: TExpr
    weight: TExpr | None
    scope: str | None  # part name, or None at module level
    span: SourceSpan


@dataclass(frozen=True, slots=True)
class TInterface:
    """A typed interface of a part; ``origin``/``axis`` may depend on unknowns."""

    name: str
    kind: str  # mount | shaft | output | bore | rail | carriage
    origin: TExpr
    axis: TExpr
    span: SourceSpan
    xaxis: TExpr | None = None  # the frame's X direction; None: shortest arc from +Z


@dataclass(frozen=True, slots=True)
class TPlug:
    """An electrical interface of a part: what a cable plugs into (ADR-028)."""

    name: str
    contacts: tuple[str, ...]  # in the order of the pins
    chained: bool  # passes the wires on: several of them share one cable
    current: float  # A, drawn all the time
    span: SourceSpan


@dataclass(frozen=True, slots=True)
class TPart:
    symbol: Symbol
    lets: tuple[TLet, ...]
    constraints: tuple[TConstraint, ...]
    geometry: TExpr | None
    span: SourceSpan
    interfaces: tuple[TInterface, ...] = ()
    category: str = "part"  # part | component
    material: TExpr | None = None  # a Material-typed call or constant (milestone 5)
    plugs: tuple[TPlug, ...] = ()
    keep_clear: TExpr | None = None  # a Solid, in the part's frame (ADR-030)


@dataclass(frozen=True, slots=True)
class TInstance:
    name: str
    part: str  # name of the part or component
    span: SourceSpan


@dataclass(frozen=True, slots=True)
class TInterfaceRef:
    instance: str
    interface: str
    span: SourceSpan


@dataclass(frozen=True, slots=True)
class TJoint:
    name: str
    kind: str  # fixed | revolute | prismatic
    parent: TInterfaceRef
    child: TInterfaceRef
    limits: tuple[TExpr, TExpr] | None
    span: SourceSpan
    follows: str | None = None  # leader joint: this coordinate is ratio * leader
    ratio: TExpr | None = None  # None means 1 (same kind of joint)
    turn: TExpr | None = None  # fixed joints: rotation of the child about the mate axis


@dataclass(frozen=True, slots=True)
class TCableEnd:
    base: str  # an instance of the assembly, or a board
    plug: str  # the plug of the instance, or the designator of a connector
    span: SourceSpan


@dataclass(frozen=True, slots=True)
class TCable:
    name: str
    ends: tuple[TCableEnd, ...]  # in the order of the wire
    span: SourceSpan


@dataclass(frozen=True, slots=True)
class TAssembly:
    symbol: Symbol
    instances: tuple[TInstance, ...]
    ground: TInterfaceRef | None
    joints: tuple[TJoint, ...]
    span: SourceSpan
    cables: tuple[TCable, ...] = ()


@dataclass(frozen=True, slots=True)
class TSketchPoint:
    symbol: Symbol
    guess: TExpr  # (Length, Length): initial position given to the solver
    span: SourceSpan


@dataclass(frozen=True, slots=True)
class TSketchEdge:
    symbol: Symbol
    kind: str  # line | arc
    points: tuple[str, ...]  # qualified point names: (start, end) or (center, start, end)
    span: SourceSpan


@dataclass(frozen=True, slots=True)
class TSketchConstraint:
    label: str | None
    expr: TExpr  # a Bool: a geometric predicate or an equality of measures
    span: SourceSpan


@dataclass(frozen=True, slots=True)
class TSketch:
    symbol: Symbol
    lets: tuple[TLet, ...]
    points: tuple[TSketchPoint, ...]
    edges: tuple[TSketchEdge, ...]
    constraints: tuple[TSketchConstraint, ...]
    span: SourceSpan


@dataclass(frozen=True, slots=True)
class TGenerate:
    """A typed ``generate`` block: each field once, typed and free of unknowns."""

    symbol: Symbol
    fields: tuple[tuple[str, TExpr], ...]
    span: SourceSpan

    def field(self, name: str) -> TExpr | None:
        return dict(self.fields).get(name)


@dataclass(frozen=True, slots=True)
class TLaserCut:
    """A typed ``laser_cut`` block: ``parts`` lists the flat parts to cut."""

    symbol: Symbol
    fields: tuple[tuple[str, TExpr], ...]
    span: SourceSpan
    parts: tuple[str, ...] = ()
    # Flat solids named by the fields of a record, such as ``parts = lid.plates``.
    pieces: tuple[tuple[str, TExpr], ...] = ()
    # What to engrave on a plate: its name, and a solid that crosses it.
    engravings: tuple[tuple[str, TExpr], ...] = ()

    def field(self, name: str) -> TExpr | None:
        return dict(self.fields).get(name)


@dataclass(frozen=True, slots=True)
class TElement:
    """An element of a circuit model, read from a ``pcb.circuit`` record (ADR-025)."""

    kind: str  # R, C, L, V, I, D, LDO, CHG, SW, LIM
    nodes: tuple[str, ...]  # pin names in a part's model, net names in a board's circuit
    values: tuple[TExpr, ...]  # Scalar, in SI units
    span: SourceSpan


@dataclass(frozen=True, slots=True)
class TBoardPart:
    """A part placed on a board, read from a ``pcb.place`` record (ADR-024)."""

    ref: str  # designator, such as U1
    footprint: str  # KiCad library:footprint
    value: str
    lcsc: str | None
    mpn: str | None
    description: str | None
    pins: tuple[tuple[str, tuple[str, ...]], ...]  # pin name, pad numbers
    x: TExpr  # Length, board frame
    y: TExpr
    rotation: TExpr  # Angle, counter-clockwise seen from the top
    side: str  # top | bottom
    body: TExpr | None  # Solid, already placed in the board frame
    span: SourceSpan
    model: tuple[TElement, ...] = ()  # its electrical model (ADR-025)
    fixed: TExpr | None = None  # a Bool: kept where it is by automatic placement (ADR-026)
    rating: TExpr | None = None  # Current of one contact of a connector (ADR-028)
    facts: tuple[TElement, ...] = ()  # what its datasheet asks (ADR-033): nodes are pins

    @property
    def device(self) -> str | None:
        """The device it is a piece of, when the program says so: a socket of a module."""
        return next((f.nodes[0] for f in self.facts if f.kind == "piece"), None)


@dataclass(frozen=True, slots=True)
class TBoardNet:
    name: str
    pins: tuple[tuple[str, str], ...]  # (designator, pin name)
    span: SourceSpan


@dataclass(frozen=True, slots=True)
class TLine:
    """One thing that a board tells the program of its chip (ADR-035)."""

    kind: str
    words: tuple[str, ...]
    nets: tuple[str, ...]  # their pins, on the chip
    values: tuple[TExpr, ...]
    at: TPlace | None  # where it is met, when it is not a net of the chip in ``nets``
    hears: TExpr  # a Bool: it only listens to its nets, which others may use too
    span: SourceSpan


@dataclass(frozen=True, slots=True)
class TPlace:
    """Where a net is met: on a pin of the chip, or on one of the pins of a part between."""

    net: str
    part: str  # part or device; empty, the chip itself
    order: tuple[str, ...]  # its pins, from the first place on


@dataclass(frozen=True, slots=True)
class TRunning:
    """The program of a board: its chip, and what the board tells it (ADR-035)."""

    chip: tuple[tuple[str, TExpr], ...]  # name, value
    lines: tuple[TLine, ...]
    span: SourceSpan


@dataclass(frozen=True, slots=True)
class TBoard:
    """A typed ``board`` block: outline, holes, parts and nets (ADR-024)."""

    symbol: Symbol
    outline: TExpr  # List[(Length, Length)]
    thickness: TExpr | None
    layers: TExpr | None
    holes: TExpr | None  # List[(Length, Length, Length)]: x, y, radius
    cutouts: tuple[TExpr, ...]  # each List[(Length, Length)]
    parts: tuple[TBoardPart, ...]
    nets: tuple[TBoardNet, ...]
    span: SourceSpan
    circuit: tuple[TElement, ...] = ()  # elements on nets: battery, motor, stimuli (ADR-025)
    simulate: tuple[TExpr, TExpr] | None = None  # stop and step (Time) of a transient run
    worst: tuple[TElement, ...] = ()  # the hardest steady case, as circuit elements (ADR-033)
    fab: tuple[tuple[str, TExpr], ...] = ()  # rules of the board house: name, value
    review: tuple[tuple[str, TExpr], ...] = ()  # margins and limits of the review
    uses: tuple[tuple[str, str, str], ...] = ()  # part, pin, function given to the pin
    choices: tuple[tuple[tuple[str, ...], str], ...] = ()  # nets, what their pin must do
    delivery: tuple[tuple[str, TExpr], ...] = ()  # where it is sent: post, duties, taxes
    lasting: tuple[TElement, ...] = ()  # the load it bears for hours, as circuit elements
    apart: tuple[str, ...] = ()  # what to buy besides the board, in words
    near: tuple[tuple[tuple[str, str], tuple[str, str], TExpr], ...] = ()  # pins, farthest Length
    heads: TExpr | None = None  # Length: radius that a screw takes on the board, at each hole
    program: TRunning | None = None  # what the board tells the program of its chip (ADR-035)


@dataclass(frozen=True, slots=True)
class TypedProgram:
    module: str | None
    parameters: tuple[TParameter, ...]
    unknowns: tuple[TUnknown, ...]
    lets: tuple[TLet, ...]
    constraints: tuple[TConstraint, ...]
    parts: tuple[TPart, ...]
    assemblies: tuple[TAssembly, ...] = ()
    sketches: tuple[TSketch, ...] = ()
    generates: tuple[TGenerate, ...] = ()
    laser_cuts: tuple[TLaserCut, ...] = ()
    boards: tuple[TBoard, ...] = ()
    # Definitions by qualified name, for lookups from TRef symbols.
    definitions: dict[str, TParameter | TUnknown | TLet] = field(default_factory=dict)

    def all_constraints(self) -> tuple[TConstraint, ...]:
        out = list(self.constraints)
        for part in self.parts:
            out.extend(part.constraints)
        return tuple(out)


TYPED_FORMAT_VERSION = 1


def to_json(node: object) -> Any:
    """Deterministic JSON view of typed nodes (spans omitted, types as strings)."""
    if isinstance(node, tuple):
        return [to_json(n) for n in node]
    if isinstance(node, frozenset):
        return sorted(node)
    if isinstance(node, Fraction):
        return str(node)
    if isinstance(node, float):
        return repr(node)
    if isinstance(node, Symbol):
        return {"symbol": node.qualified, "kind": node.kind.value}
    if isinstance(node, Unit):
        return node.symbol
    if node is None or isinstance(node, str | bool | int):
        return node
    if isinstance(node, dict):
        return {k: to_json(v) for k, v in sorted(node.items())}
    if type(node).__module__ == "ptahcad.semantic.types":
        return str(node)
    slots: tuple[str, ...] = getattr(type(node), "__slots__", ())
    data: dict[str, Any] = {"node": type(node).__name__}
    for slot in slots:
        if slot in {"span", "definitions"}:
            continue
        data[slot] = to_json(getattr(node, slot))
    return data
