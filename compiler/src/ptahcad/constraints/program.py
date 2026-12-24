"""Constraint IR of a typed program, with provenance (milestone 3, ADR-006).

Each ``require``/``prefer``/``minimize``/``maximize`` and each unknown domain
becomes an item that remembers its stable id, label, kind and source span.
Linear items are lowered to :class:`~ptahcad.constraints.linear.Lin`; the
others stay as typed expressions for solvers that accept them (SymPy for a
single unknown). Nothing is evaluated with ``eval``/``exec``.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum
from fractions import Fraction

from ptahcad.constraints.linear import Lin, Relation, _exact
from ptahcad.diagnostics import SourceSpan
from ptahcad.semantic import evaluate as ev
from ptahcad.semantic.typed import (
    SymbolKind,
    TBinary,
    TBool,
    TCall,
    TCompare,
    TConstraint,
    TExpr,
    TLet,
    TLiteral,
    TParameter,
    TRef,
    TUnary,
    TypedProgram,
)
from ptahcad.semantic.types import QuantityType
from ptahcad.syntax.ast import ConstraintKind
from ptahcad.units import DIMENSIONLESS, Dimension


class ItemKind(StrEnum):
    HARD = "hard"  # require, unknown domain
    SOFT = "soft"  # prefer
    OBJECTIVE = "objective"  # minimize (maximize is stored negated)


class NonLinearError(Exception):
    def __init__(self, reason: str, span: SourceSpan | None) -> None:
        super().__init__(reason)
        self.reason = reason
        self.span = span


@dataclass(frozen=True, slots=True)
class Item:
    id: str  # stable: '<constraint id>' or '<constraint id>#<k>' for chains, '<unknown>:lower'
    kind: ItemKind
    label: str | None
    source_kind: str  # require | prefer | minimize | maximize | domain
    span: SourceSpan | None
    # Hard/soft items: lhs <relation> rhs. Objectives: lhs is the expression to minimise.
    lhs: TExpr
    relation: Relation | None
    rhs: TExpr | None
    weight: Fraction  # soft items only (1 otherwise)
    negate: bool = False  # maximize

    def describe(self) -> str:
        name = f"{self.source_kind} {self.label}" if self.label else self.source_kind
        where = f" (line {self.span.line})" if self.span else ""
        return f"{name}{where}"


@dataclass(frozen=True, slots=True)
class ConstraintIR:
    program: TypedProgram
    unknowns: dict[str, Dimension]
    items: tuple[Item, ...]

    def item(self, ident: str) -> Item:
        for i in self.items:
            if i.id == ident:
                return i
        raise KeyError(ident)


def _dimension(expr: TExpr) -> Dimension:
    t = expr.type
    return t.dimension if isinstance(t, QuantityType) else DIMENSIONLESS


def build_constraint_ir(program: TypedProgram) -> ConstraintIR:
    unknowns = {u.symbol.qualified: _dimension_of_type(u.type) for u in program.unknowns}
    items: list[Item] = []
    for u in program.unknowns:
        if u.domain is None:
            continue
        ref = TRef(u.type, u.span, u.symbol, frozenset({u.symbol.qualified}))
        for side, relation, bound in (
            ("lower", Relation.GE, u.domain.lower),
            ("upper", Relation.LE, u.domain.upper),
        ):
            items.append(
                Item(
                    f"{u.symbol.qualified}:domain:{side}",
                    ItemKind.HARD,
                    f"{u.symbol.qualified} in [..]",
                    "domain",
                    u.domain.span,
                    ref,
                    relation,
                    bound,
                    Fraction(1),
                )
            )
    for c in program.all_constraints():
        items.extend(_items(c, program))
    return ConstraintIR(program, unknowns, tuple(items))


def _dimension_of_type(t: object) -> Dimension:
    return t.dimension if isinstance(t, QuantityType) else DIMENSIONLESS


def _items(c: TConstraint, program: TypedProgram) -> list[Item]:
    if c.kind is ConstraintKind.ASSERT:
        return []  # checked at compile time (milestone 1)
    if c.kind in (ConstraintKind.MINIMIZE, ConstraintKind.MAXIMIZE):
        return [
            Item(
                c.id,
                ItemKind.OBJECTIVE,
                c.label,
                c.kind.value,
                c.span,
                c.expr,
                None,
                None,
                Fraction(1),
                negate=c.kind is ConstraintKind.MAXIMIZE,
            )
        ]
    if not c.expr.unknowns:
        return []  # constant require/prefer: already decided at compile time
    kind = ItemKind.SOFT if c.kind is ConstraintKind.PREFER else ItemKind.HARD
    weight = Fraction(1)
    if c.weight is not None:
        value = ev.evaluate(c.weight, _constant_lookup(program))
        if isinstance(value, Fraction | float) and not isinstance(value, bool):
            weight = _exact(value)
    comparison = _comparison(c.expr, program)
    if comparison is None:
        raise NonLinearError("only comparisons can be solved", c.expr.span)
    out = []
    pairs = list(zip(comparison.operands, comparison.operands[1:], comparison.ops, strict=False))
    for k, (a, b, op) in enumerate(pairs):
        ident = c.id if len(pairs) == 1 else f"{c.id}#{k}"
        out.append(Item(ident, kind, c.label, c.kind.value, c.span, a, Relation(op), b, weight))
    return out


def _comparison(expr: TExpr, program: TypedProgram) -> TCompare | None:
    if isinstance(expr, TCompare):
        return expr
    if isinstance(expr, TRef) and expr.symbol.kind is SymbolKind.LET:
        definition = program.definitions[expr.symbol.qualified]
        assert isinstance(definition, TLet)
        return _comparison(definition.value, program)
    return None


def _constant_lookup(program: TypedProgram) -> Callable[[str], ev.Value | None]:
    cache: dict[str, ev.Value | None] = {}

    def lookup(name: str) -> ev.Value | None:
        if name not in cache:
            definition = program.definitions.get(name)
            cache[name] = (
                ev.evaluate(definition.value, lookup)
                if isinstance(definition, TParameter | TLet)
                else None
            )
        return cache[name]

    return lookup


# ---- linearisation -----------------------------------------------------------


class Linearizer:
    def __init__(self, program: TypedProgram) -> None:
        self.program = program
        self.constants = _constant_lookup(program)

    def constant(self, expr: TExpr) -> Lin:
        value = ev.evaluate(expr, self.constants)
        if not isinstance(value, Fraction | float) or isinstance(value, bool):
            raise NonLinearError("not a numeric constant", expr.span)
        return Lin.const(value, _dimension(expr))

    def lin(self, expr: TExpr) -> Lin:
        if not expr.unknowns:
            return self.constant(expr)
        match expr:
            case TRef(symbol=sym):
                if sym.kind is SymbolKind.UNKNOWN:
                    return Lin.var(sym.qualified, _dimension(expr))
                definition = self.program.definitions[sym.qualified]
                assert isinstance(definition, TParameter | TLet)
                return self.lin(definition.value)
            case TUnary(op=op, operand=operand):
                inner = self.lin(operand)
                return -inner if op == "-" else inner
            case TBinary(op=op, left=left, right=right):
                if op in ("+", "-"):
                    a, b = self.lin(left), self.lin(right)
                    return a + b if op == "+" else a - b
                if op == "*":
                    a, b = self.lin(left), self.lin(right)
                    if a.is_constant:
                        return b.scaled(a.constant, _dimension(expr))
                    if b.is_constant:
                        return a.scaled(b.constant, _dimension(expr))
                    raise NonLinearError("product of two unknown quantities", expr.span)
                if op == "/":
                    a, b = self.lin(left), self.lin(right)
                    if b.is_constant and b.constant != 0:
                        return a.scaled(1 / b.constant, _dimension(expr))
                    raise NonLinearError("division by an unknown quantity", expr.span)
                raise NonLinearError("power of an unknown quantity", expr.span)
            case TCall(function=name):
                raise NonLinearError(f"'{name}' of an unknown quantity", expr.span)
            case TLiteral() | TBool():  # pragma: no cover - constants handled above
                return self.constant(expr)
        raise NonLinearError(f"{type(expr).__name__} is not linear", expr.span)
