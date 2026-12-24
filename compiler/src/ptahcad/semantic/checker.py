"""Semantic analysis: name resolution, type and unit checking (ADR-003, ADR-009).

Declarations are order-independent: a name may be used before the line that
defines it, as long as the definitions are not cyclic. The checker never
stops at the first error; erroneous sub-expressions get :data:`ERROR` type,
which suppresses cascades of follow-up diagnostics.
"""

from __future__ import annotations

import difflib
import math
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from fractions import Fraction
from functools import cache
from importlib.resources import files
from importlib.resources.abc import Traversable

from ptahcad import diagnostics as diag
from ptahcad.diagnostics import Diagnostic, Related, SourceSpan
from ptahcad.semantic import boards, wiring
from ptahcad.semantic import evaluate as ev
from ptahcad.semantic.builtins import (
    BUILTINS,
    CONSTANTS,
    INTERFACE_KINDS,
    JOINT_KINDS,
    LIST_BUILTINS,
    RESERVED_NAMES,
    SKETCH_BUILTINS,
    Builtin,
    ParamSpec,
    SignatureError,
)
from ptahcad.semantic.typed import (
    Symbol,
    SymbolKind,
    TAssembly,
    TBinary,
    TBoard,
    TBool,
    TCable,
    TCall,
    TCompare,
    TConstraint,
    TDomain,
    TExpr,
    TGenerate,
    TInstance,
    TInterface,
    TInterfaceRef,
    TJoint,
    TLaserCut,
    TLet,
    TList,
    TLiteral,
    TParameter,
    TPart,
    TPlug,
    TRecord,
    TRef,
    TSketch,
    TSketchConstraint,
    TSketchEdge,
    TSketchPoint,
    TText,
    TTuple,
    TUnary,
    TUnknown,
    TypedProgram,
)
from ptahcad.semantic.types import (
    ANY_LENGTH,
    BOOL,
    ERROR,
    MATERIAL,
    NAMED_TYPES,
    POINT,
    SOLID,
    TEXT,
    BoolType,
    EdgeType,
    FunctionType,
    InterfaceType,
    ListType,
    PartType,
    QuantityType,
    RecordType,
    SketchType,
    SolidType,
    TupleType,
    Type,
    conforms,
    is_error,
    join,
)
from ptahcad.syntax import ast
from ptahcad.syntax.parser import ParseResult, parse
from ptahcad.units import (
    ANGLE,
    CURRENT,
    DIMENSION_TYPES,
    DIMENSIONLESS,
    FORCE,
    LENGTH,
    PRESSURE,
    UNIT_ATOMS,
    UnknownUnitError,
    parse_unit,
)

_Named = (
    ast.Let
    | ast.Param
    | ast.Unknown
    | ast.Part
    | ast.Assembly
    | ast.Sketch
    | ast.SketchPoint
    | ast.SketchEdge
    | ast.Generate
    | ast.LaserCut
    | ast.Board
    | ast.Function
)
_L = QuantityType(LENGTH)
_COUNT = QuantityType(DIMENSIONLESS)
_VEC3 = TupleType((_COUNT,) * 3)
# Fields of a laser_cut block (ADR-021); ``parts`` and ``engrave`` are checked on their own.
LASER_CUT_FIELDS: dict[str, tuple[Type | None, bool]] = {
    "parts": (None, True),
    "engrave": (None, False),
    "thickness": (_L, True),
    "kerf": (_L, False),
    "sheet": (TupleType((_L, _L)), False),
    "gap": (_L, False),
    "labels": (BOOL, False),
    "tight": (BOOL, False),
}

# Fields of a board block, in the order of the hint (ADR-024).
BOARD_FIELDS = (
    "outline",
    "thickness",
    "layers",
    "holes",
    "heads",
    "cutouts",
    "parts",
    "nets",
    "circuit",
    "simulate",
    "worst",
    "lasting",
    "fab",
    "review",
    "delivery",
    "uses",
    "choices",
    "near",
    "apart",
    "program",
)

_SOLID_T = SolidType()
_FORCE3 = TupleType((QuantityType(FORCE),) * 3)
_LOAD_T = TupleType((_SOLID_T, _FORCE3))


def _one_or_list(item: Type) -> Callable[[Type], bool]:
    def accepts(t: Type) -> bool:
        return t == item or (isinstance(t, ListType) and (t.element is None or t.element == item))

    return accepts


def _exactly(item: Type) -> Callable[[Type], bool]:
    return lambda t: t == item


def _cases(t: Type) -> bool:
    """A list of load cases; each case is one load or a list of loads (ADR-023)."""
    if not isinstance(t, ListType):
        return False
    element = t.element
    return element is None or element == _LOAD_T or _one_or_list(_LOAD_T)(element)


# Fields of a generate block: accepted types, how to say them, required (ADR-020).
GENERATE_FIELDS: dict[str, tuple[Callable[[Type], bool], str, bool]] = {
    "domain": (_exactly(_SOLID_T), "a Solid", True),
    "keep": (_one_or_list(_SOLID_T), "a Solid or a list of Solids", False),
    "avoid": (_one_or_list(_SOLID_T), "a Solid or a list of Solids", False),
    # Bodies screwed to the part: they stiffen it and are not part of the result.
    "attached": (_one_or_list(_SOLID_T), "a Solid or a list of Solids", False),
    "fixed": (_one_or_list(_SOLID_T), "a Solid or a list of Solids", True),
    "loads": (
        _one_or_list(_LOAD_T),
        "(region, (Fx, Fy, Fz)) or a list of them, with forces in newtons",
        False,  # 'loads' or 'cases' (checked in _generate)
    ),
    # Load cases that act one at a time (ADR-023): [case, case, ...], each a load or a list.
    "cases": (_cases, "a list of load cases, each a load or a list of loads", False),
    # Mirror planes through the middle of the domain, by their normal: X, Y or Z.
    "symmetry": (_one_or_list(_VEC3), "X, Y, Z or a list of them", False),
    "volume": (_exactly(_COUNT), "a fraction such as 0.3", True),
    "voxel": (_exactly(_L), "a Length", False),
    "min_member": (_exactly(_L), "a Length", False),
    "nozzle": (_exactly(_L), "a Length (printer nozzle, 0.4mm by default)", False),
    "modulus": (_exactly(QuantityType(PRESSURE)), "a Pressure such as 3.5GPa", False),
    "poisson": (_exactly(_COUNT), "a number such as 0.35", False),
    "material": (_exactly(MATERIAL), "a Material", False),
    "iterations": (_exactly(_COUNT), "a whole number", False),
}
# Sketch measures: only allowed as one side of an '==' constraint.
_MEASURES = frozenset({"distance", "length", "radius", "point_x", "point_y"})

MAX_DEFINITION_DEPTH = 64  # longest chain of definitions referring to each other
MAX_CALL_DEPTH = 64  # deepest chain of function calls being expanded
MAX_EXPANSIONS = 200_000  # function calls and comprehension steps per program
MAX_LIST_LENGTH = 100_000


@dataclass(slots=True)
class _Home:
    """Where a function body resolves names: its module's functions and imports."""

    name: str  # "" for the program itself, else the library path
    functions: dict[str, ast.Function] = field(default_factory=dict)
    imports: dict[str, str] = field(default_factory=dict)  # alias -> library path
    types: dict[str, ast.TypeAlias] = field(default_factory=dict)


@dataclass(slots=True)
class _Frame:
    """Local names of a function body or a comprehension, bound to typed values."""

    names: dict[str, TExpr]
    home: _Home | None  # None outside functions: module and part names stay visible


_INCREASING = frozenset({"<", "<="})
_DECREASING = frozenset({">", ">="})


@dataclass(frozen=True, slots=True)
class CheckResult:
    program: TypedProgram | None
    diagnostics: tuple[Diagnostic, ...]


@dataclass(slots=True)
class _Entry:
    symbol: Symbol
    node: _Named
    scope: str | None


@dataclass(slots=True)
class _State:
    diagnostics: list[Diagnostic] = field(default_factory=list)
    module_scope: dict[str, _Entry] = field(default_factory=dict)
    part_scopes: dict[str, dict[str, _Entry]] = field(default_factory=dict)
    definitions: dict[str, TParameter | TUnknown | TLet] = field(default_factory=dict)
    values: dict[str, ev.Value | None] = field(default_factory=dict)
    in_progress: list[str] = field(default_factory=list)
    reported_cycles: set[frozenset[str]] = field(default_factory=set)
    domain_bounds: dict[tuple[int, int], tuple[ev.Real | None, ev.Real | None]] = field(
        default_factory=dict
    )
    labels: dict[tuple[str | None, str], SourceSpan] = field(default_factory=dict)
    depth_reported: bool = False
    sketch_names: set[str] = field(default_factory=set)
    homes: dict[str, _Home] = field(default_factory=dict)
    calls: list[str] = field(default_factory=list)
    expansions: int = 0
    budget_reported: bool = False
    memo: ev.Memo = field(default_factory=dict)


def check(program: ast.Program) -> CheckResult:
    """Type-check a parsed program and build its typed AST."""
    return _Checker(program).run()


class _Checker:
    def __init__(self, program: ast.Program) -> None:
        self.program = program
        self.st = _State()
        self.frame: _Frame | None = None

    # ---- driver -----------------------------------------------------------

    def run(self) -> CheckResult:
        self._collect()
        params: list[TParameter] = []
        unknowns: list[TUnknown] = []
        lets: list[TLet] = []
        constraints: list[TConstraint] = []
        parts: list[TPart] = []
        sketches: list[TSketch] = []
        generates: list[TGenerate] = []
        laser_cuts: list[TLaserCut] = []
        counters: dict[tuple[str | None, str], int] = {}

        for item in self.program.items:
            match item:
                case ast.Param() | ast.Unknown() | ast.Let():
                    entry = self.st.module_scope.get(item.name)
                    if entry is None or entry.node is not item:
                        continue  # duplicate; already reported
                    definition = self._definition(entry)
                    if isinstance(definition, TParameter):
                        params.append(definition)
                    elif isinstance(definition, TUnknown):
                        unknowns.append(definition)
                    else:
                        lets.append(definition)
                case ast.Constraint():
                    constraints.append(self._constraint(item, None, counters))
                case ast.Sketch():
                    found = self.st.module_scope.get(item.name)
                    if found is not None and found.node is item:
                        sketches.append(self._sketch(item))
                case ast.Generate():
                    found = self.st.module_scope.get(item.name)
                    if found is not None and found.node is item:
                        generates.append(self._generate(item, found))
                case ast.LaserCut():
                    found = self.st.module_scope.get(item.name)
                    if found is not None and found.node is item:
                        laser_cuts.append(self._laser_cut(item, found))
                case ast.Part():
                    if self.st.module_scope.get(item.name, None) is None:
                        continue
                    if self.st.module_scope[item.name].node is not item:
                        continue
                    parts.append(self._part(item, counters))

        assemblies: list[TAssembly] = []
        by_name = {p.symbol.name: p for p in parts}
        self._assembly_nodes = {
            item.name: item
            for item in self.program.items
            if isinstance(item, ast.Assembly)
            and (entry := self.st.module_scope.get(item.name)) is not None
            and entry.node is item
        }
        self._assembly_done: dict[str, TAssembly] = {}
        self._assembly_stack: list[str] = []
        for node in self._assembly_nodes.values():
            assemblies.append(self._assembly_once(node, by_name))

        self._unused_unknowns(unknowns, constraints, parts)
        typed = TypedProgram(
            module=self.program.module,
            parameters=tuple(params),
            unknowns=tuple(unknowns),
            lets=tuple(lets),
            constraints=tuple(constraints),
            parts=tuple(parts),
            assemblies=tuple(assemblies),
            sketches=tuple(sketches),
            generates=tuple(generates),
            laser_cuts=tuple(laser_cuts),
            boards=self._wired(assemblies, by_name),
            definitions=dict(self.st.definitions),
        )
        return CheckResult(typed, tuple(sorted(self.st.diagnostics, key=diag.sort_key)))

    def _report(self, d: Diagnostic) -> None:
        self.st.diagnostics.append(d)

    # ---- declarations -----------------------------------------------------

    def _collect(self) -> None:
        for item in self.program.items:
            if isinstance(
                item,
                ast.Let
                | ast.Param
                | ast.Unknown
                | ast.Part
                | ast.Assembly
                | ast.Sketch
                | ast.Generate
                | ast.LaserCut
                | ast.Board
                | ast.Function,
            ):
                kind = {
                    ast.Let: SymbolKind.LET,
                    ast.Param: SymbolKind.PARAMETER,
                    ast.Unknown: SymbolKind.UNKNOWN,
                    ast.Part: SymbolKind.PART,
                    ast.Assembly: SymbolKind.ASSEMBLY,
                    ast.Sketch: SymbolKind.SKETCH,
                    ast.Generate: SymbolKind.GENERATE,
                    ast.LaserCut: SymbolKind.LASER_CUT,
                    ast.Board: SymbolKind.BOARD,
                    ast.Function: SymbolKind.FUNCTION,
                }[type(item)]
                self._declare(self.st.module_scope, item, kind, None, item.name)
        home = _Home("")
        self.st.homes[""] = home
        for item in self.program.items:
            entry = self.st.module_scope.get(getattr(item, "name", ""))
            if isinstance(item, ast.Function) and entry is not None and entry.node is item:
                home.functions[item.name] = item
            elif isinstance(item, ast.Import):
                self._import(home, item)
            elif isinstance(item, ast.TypeAlias):
                self._type_alias(home, item)
        for item in self.program.items:
            if isinstance(item, ast.Sketch) and item.name not in self.st.part_scopes:
                self._collect_sketch(item)
        for item in self.program.items:
            if not isinstance(item, ast.Part):
                continue
            scope: dict[str, _Entry] = {}
            if item.name in self.st.part_scopes:
                continue  # duplicate part, reported above
            self.st.part_scopes[item.name] = scope
            for sub in item.items:
                if isinstance(sub, ast.Let):
                    outer = self.st.module_scope.get(sub.name)
                    if outer is not None:
                        self._report(
                            diag.error(
                                "E_DUPLICATE_NAME",
                                f"'{sub.name}' in part '{item.name}' shadows a "
                                "module-level definition",
                                sub.name_span,
                                related=(Related("defined here", _name_span(outer.node)),),
                                hint="rename one of them; shadowing is not allowed",
                            )
                        )
                        continue
                    self._declare(scope, sub, SymbolKind.LET, item.name, f"{item.name}.{sub.name}")

    def _collect_sketch(self, item: ast.Sketch) -> None:
        if self.st.module_scope.get(item.name) is None:
            return  # reserved or duplicate name, already reported
        scope: dict[str, _Entry] = {}
        self.st.part_scopes[item.name] = scope
        self.st.sketch_names.add(item.name)
        for sub in item.items:
            if isinstance(sub, ast.SketchConstraint):
                continue
            kind = {
                ast.Let: SymbolKind.LET,
                ast.SketchPoint: SymbolKind.POINT,
                ast.SketchEdge: SymbolKind.EDGE,
            }[type(sub)]
            if sub.name in SKETCH_BUILTINS:
                self._report(
                    diag.error(
                        "E_RESERVED_NAME",
                        f"'{sub.name}' is a sketch built-in and cannot name a sketch element",
                        sub.name_span,
                    )
                )
                continue
            outer = self.st.module_scope.get(sub.name)
            if outer is not None:
                self._report(
                    diag.error(
                        "E_DUPLICATE_NAME",
                        f"'{sub.name}' in sketch '{item.name}' shadows a module-level definition",
                        sub.name_span,
                        related=(Related("defined here", _name_span(outer.node)),),
                        hint="rename one of them; shadowing is not allowed",
                    )
                )
                continue
            self._declare(scope, sub, kind, item.name, f"{item.name}.{sub.name}")

    def _declare(
        self,
        scope: dict[str, _Entry],
        node: _Named,
        kind: SymbolKind,
        owner: str | None,
        qualified: str,
    ) -> None:
        span = _name_span(node)
        if node.name in RESERVED_NAMES or node.name in NAMED_TYPES:
            self._report(
                diag.error(
                    "E_RESERVED_NAME",
                    f"'{node.name}' is a built-in name and cannot be redefined",
                    span,
                )
            )
            return
        previous = scope.get(node.name)
        if previous is not None:
            self._report(
                diag.error(
                    "E_DUPLICATE_NAME",
                    f"'{node.name}' is already defined",
                    span,
                    related=(Related("first definition", _name_span(previous.node)),),
                )
            )
            return
        scope[node.name] = _Entry(Symbol(node.name, qualified, kind, span), node, owner)

    def _definition(self, entry: _Entry) -> TParameter | TUnknown | TLet:
        qualified = entry.symbol.qualified
        done = self.st.definitions.get(qualified)
        if done is not None:
            return done
        self.st.in_progress.append(qualified)
        try:
            node = entry.node
            if isinstance(node, ast.Param):
                result: TParameter | TUnknown | TLet = self._param(entry, node)
            elif isinstance(node, ast.Unknown):
                result = self._unknown(entry, node)
            else:
                assert isinstance(node, ast.Let)
                result = self._let(entry, node)
        finally:
            self.st.in_progress.pop()
        self.st.definitions[qualified] = result
        return result

    def _annotation(self, ref: ast.TypeRef, *, dimensions_only: bool) -> Type:
        if not dimensions_only and ref.args:
            args = tuple(self._annotation(a, dimensions_only=False) for a in ref.args)
            if any(is_error(a) for a in args):
                return ERROR
            if ref.name == "":
                return TupleType(args)
            if ref.name == "List" and len(args) == 1:
                return ListType(args[0], ANY_LENGTH)
            self._report(
                diag.error(
                    "E_UNKNOWN_TYPE",
                    f"unknown type '{ref.name}[...]'",
                    ref.span,
                    hint="generic types: List[T]; tuples: (T1, T2, ...)",
                )
            )
            return ERROR
        table: dict[str, Type] = (
            {n: QuantityType(d) for n, d in DIMENSION_TYPES.items()}
            if dimensions_only
            else NAMED_TYPES
        )
        alias = None if dimensions_only else self._current_home().types.get(ref.name)
        if alias is not None and not ref.args:
            return self._annotation(alias.value, dimensions_only=False)
        found = table.get(ref.name)
        if found is not None:
            return found
        self._report(
            diag.error(
                "E_UNKNOWN_TYPE",
                f"unknown type '{ref.name}'",
                ref.span,
                hint=_suggest(ref.name, table, "known types are " + ", ".join(sorted(table))),
            )
        )
        return ERROR

    def _param(self, entry: _Entry, node: ast.Param) -> TParameter:
        declared = self._annotation(node.annotation, dimensions_only=True)
        value = self._expr(node.value, entry.scope)
        self._expect(value, declared, f"parameter '{node.name}'")
        if value.unknowns:
            self._report(
                diag.error(
                    "E_PARAMETER_NOT_CONSTANT",
                    f"parameter '{node.name}' depends on unknown(s) "
                    + ", ".join(sorted(value.unknowns)),
                    node.value.span,
                    hint="parameters must be fixed before solving; use 'let' for derived values",
                )
            )
        constant = self._store_value(entry.symbol.qualified, value)
        domain = self._domain(node.domain, declared, entry.scope)
        if domain is not None and _real(constant):
            low, high = self._domain_bounds(domain)
            assert isinstance(constant, Fraction | float)
            if (low is not None and not ev.compare(">=", constant, low)) or (
                high is not None and not ev.compare("<=", constant, high)
            ):
                self._report(
                    diag.error(
                        "E_PARAMETER_OUT_OF_DOMAIN",
                        f"parameter '{node.name}' = {_show(constant, declared)} lies outside "
                        f"its domain [{_show(low, declared)}, {_show(high, declared)}]",
                        node.value.span,
                        related=(Related("domain declared here", domain.span),),
                    )
                )
        return TParameter(entry.symbol, declared, value, domain, node.span)

    def _unknown(self, entry: _Entry, node: ast.Unknown) -> TUnknown:
        declared = self._annotation(node.annotation, dimensions_only=True)
        domain = self._domain(node.domain, declared, entry.scope)
        if node.domain is None:
            self._report(
                diag.warning(
                    "W_UNBOUNDED_UNKNOWN",
                    f"unknown '{node.name}' has no domain",
                    node.name_span,
                    hint="add 'in [low, high]' so solvers can bound the search",
                )
            )
        return TUnknown(entry.symbol, declared, domain, node.span)

    def _let(self, entry: _Entry, node: ast.Let) -> TLet:
        value = self._expr(node.value, entry.scope)
        declared = value.type
        if node.annotation is not None:
            declared = self._annotation(node.annotation, dimensions_only=False)
            self._expect(value, declared, f"'{node.name}'")
        self._store_value(entry.symbol.qualified, value)
        return TLet(entry.symbol, declared, value, node.span)

    def _store_value(self, qualified: str, value: TExpr) -> ev.Value | None:
        result = self._fold(value)
        self.st.values[qualified] = result
        return result

    def _fold(self, value: TExpr) -> ev.Value | None:
        if is_error(value.type):
            return None
        try:
            return ev.evaluate(value, self.st.values.get, self.st.memo)
        except ev.EvalError as exc:
            self._report(diag.error(exc.code, exc.message, exc.span))
            return None

    def _domain(self, node: ast.Domain | None, declared: Type, scope: str | None) -> TDomain | None:
        if node is None:
            return None
        lower = self._expr(node.lower, scope)
        upper = self._expr(node.upper, scope)
        self._expect(lower, declared, "domain lower bound")
        self._expect(upper, declared, "domain upper bound")
        for bound in (lower, upper):
            if bound.unknowns:
                self._report(
                    diag.error(
                        "E_DOMAIN_NOT_CONSTANT",
                        "domain bounds cannot depend on unknowns",
                        bound.span,
                    )
                )
        domain = TDomain(lower, upper, node.span)
        low, high = self._domain_bounds(domain)
        if low is not None and high is not None and not ev.compare("<=", low, high):
            self._report(
                diag.error(
                    "E_EMPTY_DOMAIN",
                    f"domain is empty: lower bound {_show(low, declared)} exceeds upper bound "
                    f"{_show(high, declared)}",
                    node.span,
                )
            )
        return domain

    def _domain_bounds(self, domain: TDomain) -> tuple[ev.Real | None, ev.Real | None]:
        key = (domain.span.start, domain.span.end)
        cached = self.st.domain_bounds.get(key)
        if cached is not None:
            return cached
        out: list[ev.Real | None] = []
        for bound in (domain.lower, domain.upper):
            v = self._fold(bound) if not bound.unknowns else None
            out.append(v if _real(v) else None)  # type: ignore[arg-type]
        result = (out[0], out[1])
        self.st.domain_bounds[key] = result
        return result

    # ---- constraints and parts ------------------------------------------

    def _constraint(
        self,
        node: ast.Constraint,
        scope: str | None,
        counters: dict[tuple[str | None, str], int],
    ) -> TConstraint:
        expr = self._expr(node.expr, scope)
        kind = node.kind
        key = (scope, kind.value)
        index = counters.get(key, 0)
        counters[key] = index + 1
        module = self.program.module or "main"
        prefix = module if scope is None else f"{module}.{scope}"
        ident = f"{prefix}:{kind.value}:{node.label if node.label else index}"
        if node.label is not None:
            previous = self.st.labels.get((scope, node.label))
            if previous is not None:
                self._report(
                    diag.error(
                        "E_DUPLICATE_LABEL",
                        f"label '{node.label}' is already used in this scope",
                        node.span,
                        related=(Related("first use", previous),),
                    )
                )
            else:
                self.st.labels[(scope, node.label)] = node.span

        weight = None
        if kind in (ast.ConstraintKind.MINIMIZE, ast.ConstraintKind.MAXIMIZE):
            if not is_error(expr.type) and not isinstance(expr.type, QuantityType):
                self._type_error(expr, "an objective must be a quantity", expr.type)
            elif not is_error(expr.type) and not expr.unknowns:
                self._report(
                    diag.warning(
                        "W_CONSTANT_OBJECTIVE",
                        f"objective of '{kind.value}' does not depend on any unknown",
                        node.expr.span,
                    )
                )
        else:
            self._expect(expr, BOOL, f"'{kind.value}'")
            if isinstance(expr.type, BoolType):
                self._check_constant_condition(node, expr)
        if node.weight is not None:
            weight = self._expr(node.weight, scope)
            self._check_weight(weight)
        return TConstraint(ident, kind, node.label, expr, weight, scope, node.span)

    def _check_constant_condition(self, node: ast.Constraint, expr: TExpr) -> None:
        kind = node.kind
        if expr.unknowns:
            if kind is ast.ConstraintKind.ASSERT:
                self._report(
                    diag.warning(
                        "W_ASSERT_NOT_CONSTANT",
                        "assertion depends on unknowns; it will be checked after solving",
                        node.expr.span,
                    )
                )
            return
        value = self._fold(expr)
        if value is None:
            return
        if kind is ast.ConstraintKind.ASSERT:
            if value is False:
                what = f"assertion '{node.label}' is false" if node.label else "assertion is false"
                self._report(diag.error("E_ASSERTION_FAILED", what, node.expr.span))
        elif kind is ast.ConstraintKind.REQUIRE and value is False:
            self._report(
                diag.error(
                    "E_CONSTANT_REQUIREMENT_FALSE",
                    "requirement is false for the given parameters and cannot be satisfied",
                    node.expr.span,
                )
            )
        elif kind is ast.ConstraintKind.PREFER:
            self._report(
                diag.warning(
                    "W_CONSTANT_PREFERENCE",
                    f"preference is always {'satisfied' if value else 'violated'}: it does "
                    "not depend on any unknown",
                    node.expr.span,
                )
            )
        else:
            self._report(
                diag.warning(
                    "W_CONSTANT_REQUIREMENT",
                    f"'{kind.value}' does not depend on any unknown",
                    node.expr.span,
                    hint="use 'assert' to check a property of fixed parameters",
                )
            )

    def _check_weight(self, weight: TExpr) -> None:
        if is_error(weight.type):
            return
        value = self._fold(weight)
        ok = (
            isinstance(weight.type, QuantityType)
            and weight.type.dimension == DIMENSIONLESS
            and not weight.unknowns
            and _real(value)
            and value > 0  # type: ignore[operator]
        )
        if not ok:
            self._report(
                diag.error(
                    "E_INVALID_WEIGHT",
                    "a preference weight must be a positive dimensionless constant",
                    weight.span,
                )
            )

    def _part(self, node: ast.Part, counters: dict[tuple[str | None, str], int]) -> TPart:
        entry = self.st.module_scope[node.name]
        scope = self.st.part_scopes[node.name]
        lets: list[TLet] = []
        constraints: list[TConstraint] = []
        geometry: TExpr | None = None
        first_geometry: ast.Geometry | None = None
        interfaces: dict[str, TInterface] = {}
        plugs: list[TPlug] = []
        interface_spans: dict[str, SourceSpan] = {}
        material: TExpr | None = None
        material_span: SourceSpan | None = None
        keep_clear: TExpr | None = None
        for item in node.items:
            match item:
                case ast.KeepClear():
                    keep_clear = self._keep_clear(item, node.name, keep_clear)
                case ast.Material():
                    if material_span is not None:
                        self._report(
                            diag.error(
                                "E_DUPLICATE_MATERIAL",
                                f"part '{node.name}' declares its material more than once",
                                item.span,
                                related=(Related("first material", material_span),),
                            )
                        )
                        continue
                    material_span = item.span
                    material = self._material(item, node.name)
                case ast.Interface():
                    if item.name in interface_spans:
                        self._report(
                            diag.error(
                                "E_DUPLICATE_INTERFACE",
                                f"part '{node.name}' already has an interface '{item.name}'",
                                item.name_span,
                                related=(Related("first definition", interface_spans[item.name]),),
                            )
                        )
                        continue
                    interface_spans[item.name] = item.name_span
                    found = self._interface(item, node.name)
                    if isinstance(found, TPlug):
                        plugs.append(found)
                    elif found is not None:
                        interfaces[item.name] = found
                case ast.Let():
                    sub = scope.get(item.name)
                    if sub is None or sub.node is not item:
                        continue
                    definition = self._definition(sub)
                    assert isinstance(definition, TLet)
                    lets.append(definition)
                case ast.Constraint():
                    constraints.append(self._constraint(item, node.name, counters))
                case ast.Geometry():
                    if first_geometry is not None:
                        self._report(
                            diag.error(
                                "E_DUPLICATE_GEOMETRY",
                                f"part '{node.name}' declares geometry more than once",
                                item.span,
                                related=(Related("first geometry", first_geometry.span),),
                            )
                        )
                        continue
                    first_geometry = item
                    geometry = self._expr(item.value, node.name)
                    self._expect(geometry, SOLID, f"geometry of part '{node.name}'")
        if first_geometry is None and node.category == "part":
            self._report(
                diag.error(
                    "E_MISSING_GEOMETRY",
                    f"part '{node.name}' has no 'geometry = ...' declaration",
                    node.name_span,
                    hint="a purchased item without modelled geometry is a 'component'",
                )
            )
        return TPart(
            entry.symbol,
            tuple(lets),
            tuple(constraints),
            geometry,
            node.span,
            tuple(interfaces.values()),
            node.category,
            material,
            tuple(plugs),
            keep_clear,
        )

    def _material(self, item: ast.Material, part: str) -> TExpr:
        material = self._expr(item.value, part)
        self._expect(material, MATERIAL, f"material of part '{part}'")
        if material.unknowns:
            self._report(
                diag.error(
                    "E_MATERIAL_NOT_CONSTANT",
                    f"the material of '{part}' must not depend on unknowns",
                    item.value.span,
                )
            )
        return material

    def _keep_clear(self, item: ast.KeepClear, part: str, first: TExpr | None) -> TExpr | None:
        if first is not None:
            self._report(
                diag.error(
                    "E_DUPLICATE_KEEP_CLEAR",
                    f"part '{part}' declares keep_clear more than once",
                    item.span,
                    hint="join the zones with union(...)",
                )
            )
            return first
        zone = self._expr(item.value, part)
        self._expect(zone, SOLID, f"keep_clear of part '{part}'")
        return zone

    def _sketch(self, node: ast.Sketch) -> TSketch:
        entry = self.st.module_scope[node.name]
        scope = self.st.part_scopes.get(node.name, {})
        name = node.name
        lets: list[TLet] = []
        points: list[TSketchPoint] = []
        edges: list[TSketchEdge] = []
        constraints: list[TSketchConstraint] = []
        for item in node.items:
            if isinstance(item, ast.SketchConstraint):
                constraints.extend(self._sketch_constraint(item, name))
                continue
            sub = scope.get(item.name)
            if sub is None or sub.node is not item:
                continue  # duplicate or reserved, already reported
            match item:
                case ast.Let():
                    definition = self._definition(sub)
                    assert isinstance(definition, TLet)
                    if _sketch_refs(definition.value):
                        self._report(
                            diag.error(
                                "E_SKETCH_MEASURE_CONTEXT",
                                "a 'let' in a sketch cannot refer to points, edges or measures",
                                item.value.span,
                                hint="write the relation as a 'constrain'",
                            )
                        )
                    lets.append(definition)
                case ast.SketchPoint():
                    guess = self._expr(item.value, name)
                    expected = TupleType((QuantityType(LENGTH), QuantityType(LENGTH)))
                    self._expect(guess, expected, f"initial position of point '{item.name}'")
                    self._sketch_constant(guess, f"initial position of point '{item.name}'")
                    points.append(TSketchPoint(sub.symbol, guess, item.span))
                case ast.SketchEdge():
                    value = self._expr(item.value, name)
                    if is_error(value.type):
                        continue
                    if not isinstance(value, TCall) or value.function not in {"line", "arc"}:
                        self._report(
                            diag.error(
                                "E_SKETCH_BAD_EDGE",
                                f"edge '{item.name}' must be line(a, b) or arc(center, start, end)",
                                item.value.span,
                            )
                        )
                        continue
                    refs = [v for _, v in value.arguments]
                    if not all(
                        isinstance(r, TRef) and r.symbol.kind is SymbolKind.POINT for r in refs
                    ):
                        self._report(
                            diag.error(
                                "E_SKETCH_BAD_EDGE",
                                f"the points of edge '{item.name}' must be named sketch points",
                                item.value.span,
                            )
                        )
                        continue
                    qualified = tuple(r.symbol.qualified for r in refs if isinstance(r, TRef))
                    if len(set(qualified)) != len(qualified):
                        self._report(
                            diag.error(
                                "E_SKETCH_BAD_EDGE",
                                f"edge '{item.name}' uses the same point twice",
                                item.value.span,
                            )
                        )
                        continue
                    edges.append(TSketchEdge(sub.symbol, value.function, qualified, item.span))
        if not edges:
            self._report(
                diag.error(
                    "E_SKETCH_EMPTY",
                    f"sketch '{name}' has no edges",
                    node.name_span,
                    hint="add edges such as 'edge base = line(a, b)'",
                )
            )
        return TSketch(
            entry.symbol, tuple(lets), tuple(points), tuple(edges), tuple(constraints), node.span
        )

    def _generate(self, node: ast.Generate, entry: _Entry) -> TGenerate:
        fields: dict[str, TExpr] = {}
        first: dict[str, ast.LaserField] = {}
        for f in node.fields:
            spec = GENERATE_FIELDS.get(f.name)
            if spec is None:
                self._report(
                    diag.error(
                        "E_GENERATE_UNKNOWN_FIELD",
                        f"generate has no field '{f.name}'",
                        f.name_span,
                        hint="fields: " + ", ".join(sorted(GENERATE_FIELDS)),
                    )
                )
                continue
            if f.name in first:
                self._report(
                    diag.error(
                        "E_GENERATE_DUPLICATE_FIELD",
                        f"field '{f.name}' is given twice",
                        f.name_span,
                        related=(Related("first given here", first[f.name].name_span),),
                    )
                )
                continue
            first[f.name] = f
            value = self._expr(f.value, None)
            accepts, wanted, _ = spec
            if not is_error(value.type) and not accepts(value.type):
                self._type_error(
                    value,
                    f"field '{f.name}' of generate '{node.name}' must be {wanted}",
                    value.type,
                )
            if value.unknowns:
                self._report(
                    diag.error(
                        "E_GENERATE_NOT_CONSTANT",
                        f"field '{f.name}' must not depend on unknowns: "
                        + ", ".join(sorted(value.unknowns)),
                        value.span,
                        hint="give it a value with 'param' or 'let'",
                    )
                )
            fields[f.name] = value
        for name, (_, _, required) in GENERATE_FIELDS.items():
            if required and name not in first:
                self._report(
                    diag.error(
                        "E_GENERATE_MISSING_FIELD",
                        f"generate '{node.name}' needs a field '{name}'",
                        node.name_span,
                    )
                )
        if "loads" not in first and "cases" not in first:
            self._report(
                diag.error(
                    "E_GENERATE_MISSING_FIELD",
                    f"generate '{node.name}' needs a field 'loads' (or 'cases')",
                    node.name_span,
                )
            )
        if "loads" in first and "cases" in first:
            self._report(
                diag.error(
                    "E_GENERATE_DUPLICATE_FIELD",
                    "give the loads once: 'loads' for one load case, 'cases' for several",
                    first["cases"].name_span,
                    related=(Related("loads given here", first["loads"].name_span),),
                )
            )
        ordered = tuple((f.name, fields[f.name]) for f in node.fields if f.name in fields)
        return TGenerate(entry.symbol, ordered, node.span)

    def _laser_cut(self, node: ast.LaserCut, entry: _Entry) -> TLaserCut:
        fields: dict[str, TExpr] = {}
        first: dict[str, ast.LaserField] = {}
        parts: list[str] = []
        pieces: dict[str, TExpr] = {}
        engravings: dict[str, TExpr] = {}
        for f in node.fields:
            spec = LASER_CUT_FIELDS.get(f.name)
            if spec is None:
                self._report(
                    diag.error(
                        "E_LASER_UNKNOWN_FIELD",
                        f"laser_cut has no field '{f.name}'",
                        f.name_span,
                        hint="fields: " + ", ".join(sorted(LASER_CUT_FIELDS)),
                    )
                )
                continue
            if f.name in first:
                self._report(
                    diag.error(
                        "E_LASER_DUPLICATE_FIELD",
                        f"field '{f.name}' is given twice",
                        f.name_span,
                        related=(Related("first given here", first[f.name].name_span),),
                    )
                )
                continue
            first[f.name] = f
            if f.name == "parts":
                raw = f.value.items if isinstance(f.value, ast.ListExpr) else (f.value,)
                typed_items = tuple(self._expr(item, None) for item in raw)
                parts = self._cut_parts(typed_items, node.name, pieces)
                continue
            value = self._expr(f.value, None)
            if f.name == "engrave":
                engravings = self._engravings(value, node.name)
                continue
            assert spec[0] is not None
            self._expect(value, spec[0], f"field '{f.name}' of laser_cut '{node.name}'")
            if value.unknowns:
                self._report(
                    diag.error(
                        "E_LASER_NOT_CONSTANT",
                        f"field '{f.name}' must not depend on unknowns: "
                        + ", ".join(sorted(value.unknowns)),
                        value.span,
                        hint="give it a value with 'param' or 'let'",
                    )
                )
            fields[f.name] = value
        for name, (_, required) in LASER_CUT_FIELDS.items():
            if required and name not in first:
                self._report(
                    diag.error(
                        "E_LASER_MISSING_FIELD",
                        f"laser_cut '{node.name}' needs a field '{name}'",
                        node.name_span,
                    )
                )
        for name, value in engravings.items():
            if parts and name not in parts:
                self._report(
                    diag.error(
                        "E_UNDEFINED_NAME",
                        f"laser_cut '{node.name}' engraves '{name}' but does not cut it",
                        value.span,
                        hint=_suggest(name, dict.fromkeys(parts), None),
                    )
                )
        ordered = tuple((f.name, fields[f.name]) for f in node.fields if f.name in fields)
        return TLaserCut(
            entry.symbol,
            ordered,
            node.span,
            tuple(parts),
            tuple(pieces.items()),
            tuple(engravings.items()),
        )

    def _wired(self, assemblies: list[TAssembly], parts: Mapping[str, TPart]) -> tuple[TBoard, ...]:
        """The boards, once the cables of the assemblies are checked against them."""
        found = self._boards()
        named = {i.name for i in self.program.items if isinstance(i, ast.Board)}
        for assembly in assemblies:
            wiring.check(assembly, parts, found, named, report=self._report, fold=self._fold)
        return found

    def _boards(self) -> tuple[TBoard, ...]:
        boards: list[TBoard] = []
        for item in self.program.items:
            entry = self.st.module_scope.get(getattr(item, "name", ""))
            if isinstance(item, ast.Board) and entry is not None and entry.node is item:
                board = self._board(item, entry)
                if board is not None:
                    boards.append(board)
        return tuple(boards)

    def _board(self, node: ast.Board, entry: _Entry) -> TBoard | None:
        """Type the fields of a ``board`` block and read its parts and nets (ADR-024)."""
        fields: dict[str, TExpr] = {}
        for f in node.fields:
            if f.name not in BOARD_FIELDS:
                self._report(
                    diag.error(
                        "E_PCB_UNKNOWN_FIELD",
                        f"board has no field '{f.name}'",
                        f.name_span,
                        hint="fields: " + ", ".join(BOARD_FIELDS),
                    )
                )
            elif f.name in fields:
                self._report(
                    diag.error("E_PCB_DUPLICATE", f"field '{f.name}' is given twice", f.name_span)
                )
            else:
                fields[f.name] = self._expr(f.value, None)
        reader = boards.Reader(self._report, self._fields, self._items, self.st.definitions)
        return reader.board(entry.symbol, node, fields)

    def _cut_parts(
        self, items: tuple[TExpr, ...], block: str, pieces: dict[str, TExpr]
    ) -> list[str]:
        """The part names of ``parts = [a, b, b]`` (a part listed twice is cut twice).

        A record of solids, such as ``box.plates``, adds one piece per field.
        """
        names: list[str] = []
        for item in items:
            record = self._fields(item) if isinstance(item.type, RecordType) else None
            if isinstance(item, TRef) and item.symbol.kind is SymbolKind.PART:
                names.append(item.symbol.name)
            elif record is not None:
                for field_name, value in zip(record.names, record.items, strict=True):
                    if value.type != SOLID:
                        self._type_error(
                            value, f"field '{field_name}' of 'parts' must be a Solid", value.type
                        )
                        continue
                    if field_name in pieces and pieces[field_name] is not value:
                        self._report(
                            diag.error(
                                "E_DUPLICATE_NAME",
                                f"two pieces of laser_cut '{block}' are named '{field_name}'",
                                item.span,
                            )
                        )
                        continue
                    pieces[field_name] = value
                    names.append(field_name)
            elif not is_error(item.type):
                self._type_error(item, f"'parts' of laser_cut '{block}' must list parts", item.type)
        return names

    def _engravings(self, value: TExpr, block: str) -> dict[str, TExpr]:
        """``engrave = {lid = star}``: the solid whose section is engraved on each plate."""
        record = self._fields(value) if isinstance(value.type, RecordType) else None
        if record is None:
            if not is_error(value.type):
                self._type_error(
                    value, f"'engrave' of laser_cut '{block}' must be a record", value.type
                )
            return {}
        out: dict[str, TExpr] = {}
        for name, item in zip(record.names, record.items, strict=True):
            if item.type == SOLID:
                out[name] = item
            elif not is_error(item.type):
                self._type_error(item, f"field '{name}' of 'engrave' must be a Solid", item.type)
        return out

    def _sketch_constant(self, value: TExpr, what: str) -> None:
        if value.unknowns:
            self._report(
                diag.error(
                    "E_SKETCH_NOT_CONSTANT",
                    f"{what} must not depend on unknowns: " + ", ".join(sorted(value.unknowns)),
                    value.span,
                    hint="sketch dimensions use parameters; solve unknowns outside the sketch",
                )
            )
        if _sketch_refs(value):
            self._report(
                diag.error(
                    "E_SKETCH_MEASURE_CONTEXT",
                    f"{what} cannot refer to points, edges or measures",
                    value.span,
                )
            )

    def _sketch_constraint(
        self, item: ast.SketchConstraint, sketch: str
    ) -> list[TSketchConstraint]:
        expr = self._expr(item.expr, sketch)
        if is_error(expr.type):
            return []
        self._expect(expr, BOOL, "a sketch constraint")
        if not isinstance(expr.type, BoolType):
            return []
        if isinstance(expr, TCall) and expr.function in SKETCH_BUILTINS:
            return [TSketchConstraint(item.label, expr, item.span)]
        if isinstance(expr, TCompare) and expr.ops == ("==",) and len(expr.operands) == 2:
            left, right = expr.operands
            is_measure = [isinstance(o, TCall) and o.function in _MEASURES for o in (left, right)]
            if is_measure[0] and is_measure[1]:
                assert isinstance(left, TCall)
                assert isinstance(right, TCall)
                coords = {left.function, right.function}
                if coords in ({"point_x"}, {"point_y"}):
                    return [TSketchConstraint(item.label, expr, item.span)]
            elif is_measure[0] or is_measure[1]:
                constant = right if is_measure[0] else left
                self._sketch_constant(constant, "a sketch dimension")
                return [TSketchConstraint(item.label, expr, item.span)]
        self._report(
            diag.error(
                "E_SKETCH_UNSUPPORTED_CONSTRAINT",
                "unsupported sketch constraint",
                item.expr.span,
                hint="use a predicate such as horizontal(e), or 'measure == value' with "
                "distance(a, b), length(e), radius(e), p.x or p.y; 'p.x == q.x' is allowed",
            )
        )
        return []

    def _plug(self, item: ast.Interface, record: TRecord) -> TPlug | None:
        """An electrical interface: the record made by ``pcb.plug`` (ADR-028)."""
        found = dict(zip(record.names, record.items, strict=True))
        reader = boards.Reader(self._report, self._fields, self._items, self.st.definitions)
        names = f"the contacts of '{item.name}'"
        contacts = reader.texts(found["contacts"], names) if "contacts" in found else None
        chained = self._fold(found["chained"]) if "chained" in found else None
        current = self._fold(found["current"]) if "current" in found else None
        if (
            contacts is None
            or len(set(contacts)) != len(contacts)
            or not isinstance(chained, bool)
            or not isinstance(current, Fraction | float)
            or found["current"].type != QuantityType(CURRENT)
        ):
            self._report(
                diag.error(
                    "E_PLUG_BAD_VALUE",
                    f"interface '{item.name}' is not a plug: it needs the names of its contacts, "
                    "each given once, whether it is chained, and its current",
                    item.value.span,
                    hint='pcb.plug(["GND", "V", "DATA"], chained = true, current = 100mA)',
                )
            )
            return None
        return TPlug(item.name, contacts, chained, float(current), item.span)

    def _interface(self, item: ast.Interface, part: str) -> TInterface | TPlug | None:
        value = self._expr(item.value, part)
        if is_error(value.type):
            return None
        if isinstance(value.type, RecordType) and (record := self._fields(value)) is not None:
            return self._plug(item, record)
        if not isinstance(value.type, InterfaceType) or not isinstance(value, TCall):
            self._report(
                diag.error(
                    "E_NOT_AN_INTERFACE",
                    f"interface '{item.name}' must be built with one of "
                    + ", ".join(f"{k}(...)" for k in INTERFACE_KINDS)
                    + f" or pcb.plug(...), got {value.type}",
                    item.value.span,
                )
            )
            return None
        origin, axis = value.argument("origin"), value.argument("axis")
        assert not isinstance(origin, tuple)
        assert not isinstance(axis, tuple)
        folded = self._fold(axis)
        if isinstance(folded, tuple) and all(v == 0 for v in folded):
            self._report(
                diag.error("E_ZERO_AXIS", f"interface '{item.name}' has a zero axis", axis.span)
            )
            return None
        xaxis: TExpr | None = None
        try:
            found = value.argument("xaxis")
        except KeyError:
            found = None
        if found is not None:
            assert not isinstance(found, tuple)
            xaxis = found
            fx = self._fold(xaxis)
            if isinstance(fx, tuple) and isinstance(folded, tuple) and len(fx) == 3:
                ax = [float(v) for v in folded]  # type: ignore[arg-type]
                xx = [float(v) for v in fx]  # type: ignore[arg-type]
                n_a = math.sqrt(sum(v * v for v in ax))
                n_x = math.sqrt(sum(v * v for v in xx))
                cross = (
                    ax[1] * xx[2] - ax[2] * xx[1],
                    ax[2] * xx[0] - ax[0] * xx[2],
                    ax[0] * xx[1] - ax[1] * xx[0],
                )
                if n_x == 0 or math.sqrt(sum(v * v for v in cross)) <= 1e-9 * n_a * n_x:
                    self._report(
                        diag.error(
                            "E_INTERFACE_XAXIS",
                            f"interface '{item.name}': xaxis must be non-zero and not "
                            "parallel to axis",
                            xaxis.span,
                        )
                    )
                    return None
        return TInterface(item.name, value.type.kind, origin, axis, item.span, xaxis)

    # ---- assemblies (milestone 4) -------------------------------------------

    def _assembly_once(self, node: ast.Assembly, parts: Mapping[str, TPart]) -> TAssembly:
        """Each assembly is checked once, even when others use it as a sub-assembly."""
        done = self._assembly_done.get(node.name)
        if done is None:
            self._assembly_stack.append(node.name)
            done = self._assembly(node, parts)
            self._assembly_stack.pop()
            self._assembly_done[node.name] = done
        return done

    def _subassembly(  # noqa: PLR0917 - the five tables of the assembly being built
        self,
        item: ast.Instance,
        node: ast.Assembly,
        instances: dict[str, TInstance],
        joints: dict[str, TJoint],
        joint_spans: dict[str, SourceSpan],
        cables: dict[str, TCable],
        parts: Mapping[str, TPart],
    ) -> None:
        """Copy a whole assembly into this one, every name prefixed with ``item.name.``.

        The sub-assembly's own ground is dropped: a joint of this assembly places it.
        """
        if item.part in self._assembly_stack:
            cycle = " -> ".join([*self._assembly_stack, item.part])
            self._report(
                diag.error(
                    "E_ASM_CYCLE",
                    f"assembly '{node.name}' contains itself through its instances ({cycle})",
                    item.part_span,
                )
            )
            return
        sub = self._assembly_once(self._assembly_nodes[item.part], parts)
        prefix = item.name + "."

        def ref(r: TInterfaceRef) -> TInterfaceRef:
            return TInterfaceRef(prefix + r.instance, r.interface, r.span)

        for i in sub.instances:
            name = prefix + i.name
            if name in instances:
                self._report(
                    diag.error(
                        "E_DUPLICATE_NAME",
                        f"instance '{name}' is already defined in assembly '{node.name}'",
                        item.name_span,
                        related=(Related("first definition", instances[name].span),),
                    )
                )
                continue
            instances[name] = TInstance(name, i.part, item.name_span)
        for j in sub.joints:
            name = prefix + j.name
            joints[name] = replace(
                j,
                name=name,
                parent=ref(j.parent),
                child=ref(j.child),
                follows=None if j.follows is None else prefix + j.follows,
            )
            joint_spans[name] = item.name_span
        inside = {i.name for i in sub.instances}
        for c in sub.cables:
            ends = tuple(
                replace(e, base=prefix + e.base) if e.base in inside else e for e in c.ends
            )
            cables[prefix + c.name] = replace(c, name=prefix + c.name, ends=ends)

    def _assembly(self, node: ast.Assembly, parts: Mapping[str, TPart]) -> TAssembly:
        entry = self.st.module_scope[node.name]
        instances: dict[str, TInstance] = {}
        joints: dict[str, TJoint] = {}
        joint_spans: dict[str, SourceSpan] = {}
        grounds: list[TInterfaceRef] = []
        cables: dict[str, TCable] = {}
        for item in node.items:
            if not isinstance(item, ast.Instance):
                continue
            if item.name in instances:
                self._report(
                    diag.error(
                        "E_DUPLICATE_NAME",
                        f"instance '{item.name}' is already defined in assembly '{node.name}'",
                        item.name_span,
                        related=(Related("first definition", instances[item.name].span),),
                    )
                )
                continue
            if item.part not in parts and item.part in self._assembly_nodes:
                self._subassembly(item, node, instances, joints, joint_spans, cables, parts)
                continue
            if item.part not in parts:
                self._report(
                    diag.error(
                        "E_UNKNOWN_PART_REF",
                        f"no part or component named '{item.part}'",
                        item.part_span,
                        hint=_suggest(item.part, parts, None),
                    )
                )
                continue
            instances[item.name] = TInstance(item.name, item.part, item.name_span)
        for item in node.items:
            match item:
                case ast.Ground(ref=ref):
                    found = self._interface_ref(ref, instances, parts, "ground")
                    if found is not None:
                        if grounds:
                            self._report(
                                diag.error(
                                    "E_ASM_MULTIPLE_GROUND",
                                    f"assembly '{node.name}' is grounded more than once",
                                    item.span,
                                    related=(Related("first ground", grounds[0].span),),
                                    hint="ground one interface and attach the rest with joints",
                                )
                            )
                            continue
                        grounds.append(found)
                case ast.Joint():
                    if item.name in joint_spans:
                        self._report(
                            diag.error(
                                "E_DUPLICATE_NAME",
                                f"joint '{item.name}' is already defined in assembly '{node.name}'",
                                item.name_span,
                                related=(Related("first definition", joint_spans[item.name]),),
                            )
                        )
                        continue
                    joint_spans[item.name] = item.name_span
                    joint = self._joint(item, instances, parts)
                    if joint is not None:
                        joints[item.name] = joint
                case ast.Cable():
                    if item.name in cables:
                        self._report(
                            diag.error(
                                "E_DUPLICATE_NAME",
                                f"cable '{item.name}' is already defined in assembly '{node.name}'",
                                item.name_span,
                                related=(Related("first definition", cables[item.name].span),),
                            )
                        )
                        continue
                    cable = wiring.read_cable(item, self._report)
                    if cable is not None:
                        cables[item.name] = cable
        self._couplings(joints, joint_spans)
        if not any(isinstance(i, ast.Ground) for i in node.items):  # else already reported
            self._report(
                diag.error(
                    "E_ASM_NO_GROUND",
                    f"assembly '{node.name}' has no ground",
                    node.name_span,
                    hint="add 'ground <instance>.<mount interface>'",
                )
            )
        return TAssembly(
            entry.symbol,
            tuple(instances.values()),
            grounds[0] if grounds else None,
            tuple(joints.values()),
            node.span,
            tuple(cables.values()),
        )

    def _interface_ref(
        self,
        e: ast.Expr,
        instances: Mapping[str, TInstance],
        parts: Mapping[str, TPart],
        role: str,
    ) -> TInterfaceRef | None:
        path = _dotted(e.base) if isinstance(e, ast.Member) else None
        if path is None:
            self._report(
                diag.error(
                    "E_ASM_EXPECTED_INTERFACE",
                    f"{role} expects '<instance>.<interface>'",
                    e.span,
                )
            )
            return None
        assert isinstance(e, ast.Member)
        instance = instances.get(path)
        if instance is None:
            self._report(
                diag.error(
                    "E_ASM_UNKNOWN_INSTANCE",
                    f"no instance named '{path}' in this assembly",
                    e.base.span,
                    hint=_suggest(path, instances, None),
                )
            )
            return None
        names = {i.name: i for i in parts[instance.part].interfaces}
        if e.name not in names:
            self._report(
                diag.error(
                    "E_ASM_UNKNOWN_INTERFACE",
                    f"'{instance.part}' has no interface '{e.name}' "
                    f"(available: {', '.join(sorted(names)) or 'none'})",
                    e.name_span,
                    hint=_suggest(e.name, names, None),
                )
            )
            return None
        return TInterfaceRef(instance.name, e.name, e.span)

    def _joint(
        self, item: ast.Joint, instances: Mapping[str, TInstance], parts: Mapping[str, TPart]
    ) -> TJoint | None:
        call = item.value
        kinds = ", ".join(f"{k}(...)" for k in JOINT_KINDS)
        if (
            not isinstance(call, ast.Call)
            or not isinstance(call.callee, ast.Name)
            or call.callee.name not in JOINT_KINDS
        ):
            self._report(
                diag.error(
                    "E_ASM_JOINT_KIND",
                    f"joint '{item.name}' must be one of {kinds}",
                    item.value.span,
                )
            )
            return None
        kind = call.callee.name
        expected = ("parent", "child") if kind == "fixed" else ("parent", "child", "limits")
        optional: tuple[str, ...] = ("turn",) if kind == "fixed" else ("follows", "ratio")
        bound: dict[str, ast.Expr] = {}
        for position, arg in enumerate(call.arguments):
            name = (
                arg.name
                if arg.name is not None
                else (expected[position] if position < len(expected) else None)
            )
            if name is None or name not in expected + optional or name in bound:
                self._report(
                    diag.error(
                        "E_ARGUMENT_COUNT",
                        f"{kind}(...) takes ({', '.join(expected + optional)})",
                        arg.span,
                    )
                )
                return None
            bound[name] = arg.value
        missing = [n for n in expected if n not in bound]
        if missing:
            self._report(
                diag.error(
                    "E_ARGUMENT_COUNT",
                    f"{kind}(...) is missing {', '.join(missing)}",
                    call.span,
                    hint=f"{kind}({', '.join(expected)})",
                )
            )
            return None
        parent = self._interface_ref(bound["parent"], instances, parts, f"joint '{item.name}'")
        child = self._interface_ref(bound["child"], instances, parts, f"joint '{item.name}'")
        limits: tuple[TExpr, TExpr] | None = None
        if "limits" in bound:
            limits = self._limits(bound["limits"], kind, item.name)
            if limits is None:
                return None
        follows: str | None = None
        ratio: TExpr | None = None
        if "follows" in bound:
            leader = bound["follows"]
            if not isinstance(leader, ast.Name):
                self._report(
                    diag.error(
                        "E_ASM_COUPLING",
                        f"follows of joint '{item.name}' must name another joint",
                        leader.span,
                    )
                )
                return None
            follows = leader.name
        if "ratio" in bound:
            if follows is None:
                self._report(
                    diag.error(
                        "E_ASM_COUPLING",
                        f"joint '{item.name}' has a ratio but follows no joint",
                        bound["ratio"].span,
                        hint="add follows = <joint>",
                    )
                )
                return None
            ratio = self._expr(bound["ratio"], None)
            if is_error(ratio.type):
                return None
        turn: TExpr | None = None
        if "turn" in bound:
            turn = self._expr(bound["turn"], None)
            if is_error(turn.type):
                return None
            if turn.type != QuantityType(ANGLE) or turn.unknowns:
                self._report(
                    diag.error(
                        "E_ASM_JOINT_TURN",
                        f"turn of joint '{item.name}' must be an Angle that depends on no unknown, "
                        f"got {turn.type}",
                        bound["turn"].span,
                    )
                )
                return None
        if parent is None or child is None:
            return None
        return TJoint(item.name, kind, parent, child, limits, item.span, follows, ratio, turn)

    def _couplings(self, joints: Mapping[str, TJoint], spans: Mapping[str, SourceSpan]) -> None:
        """Leaders exist and move, ratios have the dimension follower / leader."""
        for j in joints.values():
            if j.follows is None:
                continue
            leader = joints.get(j.follows)
            if leader is None:
                self._report(
                    diag.error(
                        "E_ASM_COUPLING",
                        f"joint '{j.name}' follows '{j.follows}', which is not a joint of this "
                        "assembly",
                        j.span,
                        hint=_suggest(j.follows, joints, None),
                    )
                )
                continue
            if leader.kind == "fixed" or leader.name == j.name:
                self._report(
                    diag.error(
                        "E_ASM_COUPLING",
                        f"joint '{j.name}' cannot follow '{leader.name}'"
                        + (" (a fixed joint)" if leader.kind == "fixed" else ""),
                        j.span,
                        related=(Related("leader", spans[leader.name]),),
                    )
                )
                continue
            dim = {"revolute": ANGLE, "prismatic": LENGTH}
            wanted = QuantityType(dim[j.kind] / dim[leader.kind])
            if j.ratio is None:
                if wanted.dimension != DIMENSIONLESS:
                    self._report(
                        diag.error(
                            "E_ASM_COUPLING",
                            f"joint '{j.name}' ({j.kind}) follows a {leader.kind} joint: give "
                            f"its ratio, a {wanted}",
                            j.span,
                        )
                    )
                continue
            if j.ratio.type != wanted:
                self._report(
                    diag.error(
                        "E_DIMENSION_MISMATCH",
                        f"ratio of joint '{j.name}' must be {wanted} ({j.kind} / {leader.kind}), "
                        f"got {j.ratio.type}",
                        j.ratio.span,
                    )
                )
            elif j.ratio.unknowns:
                self._report(
                    diag.error(
                        "E_ASM_COUPLING",
                        f"ratio of joint '{j.name}' must not depend on unknowns",
                        j.ratio.span,
                    )
                )

    def _limits(self, e: ast.Expr, kind: str, joint: str) -> tuple[TExpr, TExpr] | None:
        dimension = ANGLE if kind == "revolute" else LENGTH
        value = self._expr(e, None)
        if is_error(value.type):
            return None
        wanted = QuantityType(dimension)
        if not (
            isinstance(value, TTuple)
            and len(value.items) == 2
            and all(i.type == wanted for i in value.items)
        ):
            self._report(
                diag.error(
                    "E_ASM_JOINT_LIMITS",
                    f"limits of {kind} joint '{joint}' must be ({wanted}, {wanted}), "
                    f"got {value.type}",
                    e.span,
                )
            )
            return None
        if value.unknowns:
            self._report(
                diag.error(
                    "E_ASM_JOINT_LIMITS",
                    f"limits of joint '{joint}' must not depend on unknowns",
                    e.span,
                )
            )
            return None
        return (value.items[0], value.items[1])

    def _unused_unknowns(
        self, unknowns: list[TUnknown], constraints: list[TConstraint], parts: list[TPart]
    ) -> None:
        reached: set[str] = set()
        for c in constraints:
            reached |= c.expr.unknowns
        for part in parts:
            for c in part.constraints:
                reached |= c.expr.unknowns
            if part.geometry is not None:
                reached |= part.geometry.unknowns
            for interface in part.interfaces:
                reached |= interface.origin.unknowns | interface.axis.unknowns
                if interface.xaxis is not None:
                    reached |= interface.xaxis.unknowns
        for u in unknowns:
            if u.symbol.qualified not in reached:
                self._report(
                    diag.warning(
                        "W_UNUSED_UNKNOWN",
                        f"unknown '{u.symbol.name}' does not reach any constraint, objective "
                        "or geometry",
                        u.symbol.span,
                    )
                )

    # ---- expressions ------------------------------------------------------

    def _expr(self, e: ast.Expr, scope: str | None) -> TExpr:
        match e:
            case ast.Number(value=v, span=span):
                return TLiteral(QuantityType(DIMENSIONLESS), span, v, None, v)
            case ast.Quantity():
                return self._quantity(e)
            case ast.Bool(value=v, span=span):
                return TBool(BOOL, span, v)
            case ast.Name():
                return self._name(e, scope)
            case ast.Unary():
                return self._unary(e, scope)
            case ast.Binary():
                return self._binary(e, scope)
            case ast.Compare():
                return self._compare(e, scope)
            case ast.Call():
                return self._call(e, scope)
            case ast.TupleExpr(items=items, span=span):
                titems = tuple(self._expr(i, scope) for i in items)
                return TTuple(
                    TupleType(tuple(i.type for i in titems)), span, titems, _union(titems)
                )
            case ast.ListExpr(items=items, span=span):
                return self._list(span, tuple(self._expr(i, scope) for i in items))
            case ast.Index():
                return self._index(e, scope)
            case ast.Conditional():
                return self._conditional(e, scope)
            case ast.Logic():
                return self._logic(e, scope)
            case ast.Comprehension():
                return self._comprehension(e, scope)
            case ast.Record():
                return self._record(e, scope)
            case ast.Text(value=text, span=span):
                return TText(TEXT, span, text)
            case ast.Member() if (found_fn := self._member(e, scope)) is not None:
                return found_fn
            case ast.Member() if (field_value := self._record_field(e, scope)) is not None:
                return field_value
            case ast.Member(base=ast.Name() as base, name=("x" | "y") as axis, span=span) if (
                scope in self.st.sketch_names
                and (found := self._lookup(base.name, scope)) is not None
                and found.symbol.kind is SymbolKind.POINT
            ):
                ref = TRef(POINT, base.span, found.symbol)
                return TCall(QuantityType(LENGTH), span, f"point_{axis}", (("point", ref),))
            case ast.Member(span=span):
                self._report(
                    diag.error(
                        "E_MEMBER_OUTSIDE_ASSEMBLY",
                        "'instance.interface' is only allowed in an assembly's ground "
                        "and joint declarations",
                        span,
                    )
                )
                return TCall(ERROR, span, "<member>", (), frozenset())
        raise AssertionError(e)  # pragma: no cover

    def _quantity(self, e: ast.Quantity) -> TExpr:
        try:
            unit = parse_unit(e.unit)
        except UnknownUnitError:
            hint = None
            if "/" in e.unit:
                hint = "if you meant a division, put spaces around '/': " + e.text.replace(
                    "/", " / ", 1
                )
            else:
                hint = _suggest(
                    e.unit,
                    UNIT_ATOMS,
                    f"to multiply, write '{e.magnitude} * {e.unit}'; known units are "
                    + ", ".join(sorted(UNIT_ATOMS)),
                )
            self._report(
                diag.error("E_UNKNOWN_UNIT", f"unknown unit '{e.unit}'", e.span, hint=hint)
            )
            return TLiteral(ERROR, e.span, e.magnitude, None, e.magnitude)
        scale = unit.scale
        si: Fraction | float = e.magnitude * scale.rational
        if scale.pi_power:
            try:
                si = float(si) * math.pi**scale.pi_power
            except OverflowError:
                self._report(
                    diag.error(
                        "E_NUMERIC_OVERFLOW",
                        f"'{e.text}' exceeds the floating-point range",
                        e.span,
                    )
                )
                return TLiteral(ERROR, e.span, e.magnitude, None, e.magnitude)
        return TLiteral(QuantityType(unit.dimension), e.span, e.magnitude, unit, si)

    # ---- functions and libraries (ADR-022) ----------------------------------

    def _import(self, home: _Home, item: ast.Import) -> None:
        if item.alias in home.imports or item.alias in home.functions:
            self._report(
                diag.error("E_DUPLICATE_NAME", f"'{item.alias}' is already defined", item.span)
            )
            return
        if self._library(item.path, item.span) is not None:
            home.imports[item.alias] = item.path

    def _type_alias(self, home: _Home, item: ast.TypeAlias) -> None:
        if item.name in home.types or item.name in NAMED_TYPES or item.name == "List":
            self._report(
                diag.error(
                    "E_DUPLICATE_NAME", f"type '{item.name}' is already defined", item.name_span
                )
            )
            return
        home.types[item.name] = item

    def _library(self, path: str, span: SourceSpan) -> _Home | None:
        found = self.st.homes.get(path)
        if found is not None:
            return found
        source = _stdlib_source(path)
        if source is None:
            self._report(
                diag.error(
                    "E_UNKNOWN_LIBRARY",
                    f"no library '{path}' in the standard library",
                    span,
                    hint="available: " + ", ".join(_stdlib_names()),
                )
            )
            return None
        home = _Home(path)
        self.st.homes[path] = home  # before its own imports: cycles end here
        parsed = _parse_library(path, source)
        self.st.diagnostics.extend(parsed.diagnostics)
        if parsed.program is None:
            return home
        for item in parsed.program.items:
            if isinstance(item, ast.Function):
                if item.name in home.functions or item.name in RESERVED_NAMES:
                    self._report(
                        diag.error(
                            "E_DUPLICATE_NAME", f"'{item.name}' is already defined", item.name_span
                        )
                    )
                    continue
                home.functions[item.name] = item
            elif isinstance(item, ast.Import):
                self._import(home, item)
            elif isinstance(item, ast.TypeAlias):
                self._type_alias(home, item)
            else:
                self._report(
                    diag.error(
                        "E_LIBRARY_ITEM",
                        "a library holds only 'fn', 'type' and 'import' declarations",
                        item.span,
                    )
                )
        return home

    def _function_ref(self, home: _Home, name: str, span: SourceSpan) -> TRef:
        qualified = f"{home.name}.{name}" if home.name else name
        sym = Symbol(name, qualified, SymbolKind.FUNCTION, home.functions[name].name_span)
        return TRef(FunctionType(qualified), span, sym)

    def _resolve_function(self, qualified: str) -> tuple[ast.Function, _Home]:
        path, _, name = qualified.rpartition(".")
        home = self.st.homes[path]
        return home.functions[name], home

    def _current_home(self) -> _Home:
        if self.frame is not None and self.frame.home is not None:
            return self.frame.home
        return self.st.homes[""]

    def _member(self, e: ast.Member, scope: str | None) -> TExpr | None:
        """``lib.fn``: a function of an imported library, or None."""
        if not isinstance(e.base, ast.Name):
            return None
        if self.frame is not None and e.base.name in self.frame.names:
            return None
        home = self._current_home()
        path = home.imports.get(e.base.name)
        if path is None:
            return None
        library = self.st.homes[path]
        if e.name not in library.functions:
            self._report(
                diag.error(
                    "E_UNDEFINED_NAME",
                    f"library '{path}' has no function '{e.name}'",
                    e.name_span,
                    hint=_suggest(e.name, library.functions, None),
                )
            )
            return TCall(ERROR, e.span, "<member>", (), frozenset())
        return self._function_ref(library, e.name, e.span)

    def _record(self, e: ast.Record, scope: str | None) -> TExpr:
        values = tuple(self._expr(v, scope) for v in e.values)
        seen: set[str] = set()
        for name, span in zip(e.names, e.name_spans, strict=True):
            if name in seen:
                self._report(diag.error("E_DUPLICATE_NAME", f"field '{name}' is given twice", span))
                return TRecord(ERROR, e.span, e.names, values, _union(values))
            seen.add(name)
        fields = tuple((n, v.type) for n, v in zip(e.names, values, strict=True))
        return TRecord(RecordType(fields), e.span, e.names, values, _union(values))

    def _fields(self, value: TExpr) -> TRecord | None:
        match value:
            case TRecord():
                return value
            case TRef(symbol=sym) if sym.kind is SymbolKind.LET:
                definition = self.st.definitions.get(sym.qualified)
                if isinstance(definition, TLet):
                    return self._fields(definition.value)
        return None

    def _record_field(self, e: ast.Member, scope: str | None) -> TExpr | None:
        """``rec.name``: a field of a record value, or None when the base is no record."""
        if isinstance(e.base, ast.Name):
            local = self.frame is not None and e.base.name in self.frame.names
            entry = None if local else self._lookup(e.base.name, scope)
            if not local and (entry is None or entry.symbol.kind is not SymbolKind.LET):
                return None
        base = self._expr(e.base, scope)
        if is_error(base.type):
            return TCall(ERROR, e.span, "<member>", (), base.unknowns)
        record = self._fields(base) if isinstance(base.type, RecordType) else None
        if record is None:
            return None
        if e.name not in record.names:
            self._report(
                diag.error(
                    "E_UNDEFINED_NAME",
                    f"no field '{e.name}' in {base.type}",
                    e.name_span,
                    hint=_suggest(e.name, dict.fromkeys(record.names), None),
                )
            )
            return TCall(ERROR, e.span, "<member>", (), base.unknowns)
        return record.items[record.names.index(e.name)]

    def _budget(self, span: SourceSpan) -> bool:
        self.st.expansions += 1
        if self.st.expansions <= MAX_EXPANSIONS:
            return True
        if not self.st.budget_reported:
            self.st.budget_reported = True
            self._report(
                diag.error(
                    "E_LIMIT_EXPANSION",
                    f"the program expands more than {MAX_EXPANSIONS} function calls and "
                    "comprehension steps",
                    span,
                )
            )
        return False

    def _call_user(  # noqa: PLR0915 - bind, type, expand: one recipe
        self, e: ast.Call, callee: TRef, args: list[tuple[ast.Argument, TExpr]]
    ) -> TExpr:
        assert isinstance(callee.type, FunctionType)
        qualified = callee.type.name
        fn, home = self._resolve_function(qualified)
        unknowns = _union(tuple(t for _, t in args))
        fail = TCall(ERROR, e.span, fn.name, (), unknowns)
        if qualified in self.st.calls:
            chain = " -> ".join([*self.st.calls[self.st.calls.index(qualified) :], qualified])
            self._report(
                diag.error(
                    "E_RECURSION",
                    f"recursive function call: {chain}",
                    e.span,
                    hint="functions are expanded at compile time: iterate with a "
                    "comprehension [... for i in range(n)] instead",
                )
            )
            return fail
        if len(self.st.calls) >= MAX_CALL_DEPTH:  # pragma: no cover - needs > 64 functions
            self._report(diag.error("E_LIMIT_NESTING", "function calls nest too deep", e.span))
            return fail
        if not self._budget(e.span):
            return fail
        # Bind arguments to parameters.
        params = {p.name: p for p in fn.params}
        bound: dict[str, TExpr] = {}
        seen_named = False
        for position, (arg, typed) in enumerate(args):
            if arg.name is None:
                if seen_named:
                    self._report(
                        diag.error(
                            "E_POSITIONAL_AFTER_NAMED",
                            "positional argument after a named one",
                            arg.span,
                        )
                    )
                    return fail
                if position >= len(fn.params):
                    self._report(
                        diag.error(
                            "E_ARITY",
                            f"'{fn.name}' takes at most {len(fn.params)} argument(s), "
                            f"got {len(args)}",
                            arg.span,
                        )
                    )
                    return fail
                name = fn.params[position].name
            else:
                seen_named = True
                name = arg.name
                if name not in params:
                    self._report(
                        diag.error(
                            "E_UNKNOWN_ARGUMENT",
                            f"'{fn.name}' has no parameter '{name}'",
                            arg.span,
                            hint=_suggest(name, params, None),
                        )
                    )
                    return fail
            if name in bound:
                self._report(
                    diag.error("E_DUPLICATE_ARGUMENT", f"'{name}' is given twice", arg.span)
                )
                return fail
            bound[name] = typed
        saved = self.frame
        self.st.calls.append(qualified)
        try:
            self.frame = _Frame({}, home)
            for p in fn.params:
                declared = (
                    None
                    if p.annotation is None
                    else self._annotation(p.annotation, dimensions_only=False)
                )
                value = bound.get(p.name)
                if value is None:
                    if p.default is None:
                        self._report(
                            diag.error(
                                "E_MISSING_ARGUMENT",
                                f"'{fn.name}' needs a value for '{p.name}'",
                                e.span,
                                related=(Related("parameter declared here", p.span),),
                            )
                        )
                        return fail
                    value = self._expr(p.default, None)  # sees the parameters before it
                if is_error(value.type) or (declared is not None and is_error(declared)):
                    return fail
                if declared is not None and not conforms(value.type, declared):
                    self._type_error(
                        value, f"argument '{p.name}' of '{fn.name}' must be {declared}", value.type
                    )
                    return fail
                self.frame.names[p.name] = value
            for let in fn.lets:
                if let.name in self.frame.names:
                    self._report(
                        diag.error(
                            "E_DUPLICATE_NAME",
                            f"'{let.name}' is already defined in '{fn.name}'",
                            let.name_span,
                        )
                    )
                    return fail
                value = self._expr(let.value, None)
                if let.annotation is not None:
                    declared = self._annotation(let.annotation, dimensions_only=False)
                    if not is_error(value.type) and not conforms(value.type, declared):
                        self._type_error(value, f"'{let.name}' must be {declared}", value.type)
                        return fail
                self.frame.names[let.name] = value
            result = self._expr(fn.body, None)
            if fn.result is not None and not is_error(result.type):
                declared = self._annotation(fn.result, dimensions_only=False)
                if not is_error(declared) and not conforms(result.type, declared):
                    self._type_error(result, f"'{fn.name}' must return {declared}", result.type)
                    return fail
            return result
        finally:
            self.frame = saved
            self.st.calls.pop()

    # ---- compile-time lists, conditions and indices (ADR-022) ---------------

    def _constant(self, value: TExpr, what: str) -> ev.Value | None:
        """The value of an expression that must be known at compile time."""
        if is_error(value.type):
            return None
        if value.unknowns:
            self._report(
                diag.error(
                    "E_NOT_CONSTANT",
                    f"{what} must be known at compile time, but depends on unknown(s) "
                    + ", ".join(sorted(value.unknowns)),
                    value.span,
                )
            )
            return None
        folded = self._fold(value)
        if folded is None:
            self._report(
                diag.error("E_NOT_CONSTANT", f"{what} must be known at compile time", value.span)
            )
        return folded

    def _integer(self, value: TExpr, what: str) -> int | None:
        if is_error(value.type):
            return None
        if value.type != QuantityType(DIMENSIONLESS):
            self._type_error(value, f"{what} must be a Scalar integer", value.type)
            return None
        folded = self._constant(value, what)
        if folded is None:
            return None
        if not _real(folded) or not float(folded).is_integer():  # type: ignore[arg-type]
            self._report(diag.error("E_NOT_INTEGER", f"{what} must be an integer", value.span))
            return None
        return int(folded)  # type: ignore[arg-type]

    def _items(self, value: TExpr) -> tuple[TExpr, ...] | None:
        """The elements of a list or tuple value, following references to lets."""
        match value:
            case TList(items=items) | TTuple(items=items):
                return items
            case TRef(symbol=sym) if sym.kind is SymbolKind.LET:
                definition = self.st.definitions.get(sym.qualified)
                if isinstance(definition, TLet):
                    return self._items(definition.value)
            case TRef(symbol=sym) if sym.kind is SymbolKind.BUILTIN_CONSTANT:
                folded = CONSTANTS[sym.name].value
                if isinstance(folded, tuple):
                    return tuple(
                        TLiteral(item_type, value.span, Fraction(v), None, Fraction(v))
                        for v, item_type in zip(
                            folded, getattr(value.type, "items", ()), strict=True
                        )
                    )
        return None

    def _list_argument(self, value: TExpr, function: str) -> tuple[TExpr, ...] | None:
        if is_error(value.type):
            return None
        items = self._items(value) if isinstance(value.type, ListType) else None
        if items is None:
            self._type_error(value, f"'{function}' expects a list", value.type)
        return items

    def _literal(self, n: int, span: SourceSpan) -> TLiteral:
        return TLiteral(QuantityType(DIMENSIONLESS), span, Fraction(n), None, Fraction(n))

    def _list_builtin(
        self, e: ast.Call, name: str, args: list[tuple[ast.Argument, TExpr]]
    ) -> TExpr:
        fail = TCall(ERROR, e.span, name, (), _union(tuple(t for _, t in args)))
        if any(a.name is not None for a, _ in args):
            self._report(
                diag.error(
                    "E_UNKNOWN_ARGUMENT", f"'{name}' takes positional arguments only", e.span
                )
            )
            return fail
        values = [t for _, t in args]
        arity = {"range": (1, 2), "len": (1, 1), "flatten": (1, 1), "reverse": (1, 1),
                 "sum": (1, 1), "concat": (1, MAX_LIST_LENGTH)}[name]  # fmt: skip
        if not arity[0] <= len(values) <= arity[1]:
            self._report(
                diag.error(
                    "E_ARITY", f"{name}: wrong number of arguments; {LIST_BUILTINS[name]}", e.span
                )
            )
            return fail
        if name == "range":
            bounds = [self._integer(v, "a range bound") for v in values]
            if any(b is None for b in bounds):
                return fail
            start, stop = (0, bounds[0]) if len(bounds) == 1 else (bounds[0], bounds[1])
            assert start is not None
            assert stop is not None
            if stop - start > MAX_LIST_LENGTH:
                self._report(
                    diag.error(
                        "E_LIMIT_LIST", f"range has more than {MAX_LIST_LENGTH} elements", e.span
                    )
                )
                return fail
            return self._list(e.span, tuple(self._literal(i, e.span) for i in range(start, stop)))
        lists = [self._list_argument(v, name) for v in values]
        if any(items is None for items in lists):
            return fail
        first = lists[0]
        assert first is not None
        match name:
            case "len":
                return self._literal(len(first), e.span)
            case "reverse":
                return self._list(e.span, tuple(reversed(first)))
            case "concat":
                return self._list(e.span, tuple(i for items in lists if items for i in items))
            case "flatten":
                inner = [self._list_argument(v, name) for v in first]
                if any(items is None for items in inner):
                    return fail
                return self._list(e.span, tuple(i for items in inner if items for i in items))
            case _:  # sum
                if not first:
                    self._report(diag.error("E_ARITY", "sum of an empty list", e.span))
                    return fail
                total: TExpr = first[0]
                for item in first[1:]:
                    if item.type != total.type or not isinstance(item.type, QuantityType):
                        self._type_error(item, "sum needs quantities of one dimension", item.type)
                        return fail
                    total = TBinary(
                        total.type, e.span, "+", total, item, total.unknowns | item.unknowns
                    )
                if not isinstance(total.type, QuantityType):
                    self._type_error(total, "sum needs quantities", total.type)
                    return fail
                return total

    def _index(self, e: ast.Index, scope: str | None) -> TExpr:
        base = self._expr(e.base, scope)
        index = self._expr(e.index, scope)
        fail = TCall(ERROR, e.span, "<index>", (), base.unknowns)
        if is_error(base.type):
            return fail
        n = self._integer(index, "an index")
        if n is None:
            return fail
        items = self._items(base)
        if items is None:
            self._type_error(base, "only lists and tuples can be indexed", base.type)
            return fail
        if not -len(items) <= n < len(items):
            self._report(
                diag.error(
                    "E_INDEX_RANGE",
                    f"index {n} is out of range for {len(items)} element(s)",
                    e.index.span,
                )
            )
            return fail
        return items[n]

    def _conditional(self, e: ast.Conditional, scope: str | None) -> TExpr:
        condition = self._expr(e.condition, scope)
        if is_error(condition.type):
            return TCall(ERROR, e.span, "<if>", (), frozenset())
        if condition.type != BOOL:
            self._type_error(condition, "the condition of 'if' must be a Bool", condition.type)
            return TCall(ERROR, e.span, "<if>", (), frozenset())
        value = self._constant(condition, "the condition of 'if'")
        if not isinstance(value, bool):
            return TCall(ERROR, e.span, "<if>", (), frozenset())
        return self._expr(e.then if value else e.otherwise, scope)

    def _logic(self, e: ast.Logic, scope: str | None) -> TExpr:
        operands = [self._expr(o, scope) for o in e.operands]
        values: list[bool] = []
        for o in operands:
            if is_error(o.type):
                return TBool(ERROR, e.span, False)
            if o.type != BOOL:
                self._type_error(o, f"the operands of '{e.op}' must be Bool", o.type)
                return TBool(ERROR, e.span, False)
            value = self._constant(o, f"an operand of '{e.op}'")
            if not isinstance(value, bool):
                return TBool(ERROR, e.span, False)
            values.append(value)
        match e.op:
            case "not":
                result = not values[0]
            case "and":
                result = all(values)
            case _:
                result = any(values)
        return TBool(BOOL, e.span, result)

    def _comprehension(self, e: ast.Comprehension, scope: str | None) -> TExpr:
        iterable = self._expr(e.iterable, scope)
        fail = TList(ERROR, e.span, (), iterable.unknowns)
        items = self._list_argument(iterable, "for ... in")
        if items is None:
            return fail
        saved = self.frame
        out: list[TExpr] = []
        try:
            for item in items:
                if not self._budget(e.span):
                    return fail
                names = dict(saved.names) if saved is not None else {}
                names[e.name] = item
                self.frame = _Frame(names, saved.home if saved is not None else None)
                if e.condition is not None:
                    keep = self._expr(e.condition, scope)
                    if is_error(keep.type):
                        return fail
                    if keep.type != BOOL:
                        self._type_error(
                            keep, "the filter of a comprehension must be a Bool", keep.type
                        )
                        return fail
                    value = self._constant(keep, "the filter of a comprehension")
                    if not isinstance(value, bool):
                        return fail
                    if not value:
                        continue
                out.append(self._expr(e.body, scope))
        finally:
            self.frame = saved
        return self._list(e.span, tuple(out))

    def _lookup(self, name: str, scope: str | None) -> _Entry | None:
        if scope is not None:
            local = self.st.part_scopes.get(scope, {}).get(name)
            if local is not None:
                return local
        return self.st.module_scope.get(name)

    def _name(self, e: ast.Name, scope: str | None) -> TExpr:
        if self.frame is not None:
            local = self.frame.names.get(e.name)
            if local is not None:
                return local
            home = self.frame.home
            if home is not None:  # inside a function: no module or part names
                if e.name in home.functions:
                    return self._function_ref(home, e.name, e.span)
                if e.name in CONSTANTS:
                    c = CONSTANTS[e.name]
                    return TRef(
                        c.type, e.span, Symbol(c.name, c.name, SymbolKind.BUILTIN_CONSTANT, None)
                    )
                if e.name in BUILTINS or e.name in LIST_BUILTINS:
                    sym = Symbol(e.name, e.name, SymbolKind.BUILTIN_FUNCTION, None)
                    return TRef(FunctionType(e.name), e.span, sym)
                self._report(
                    diag.error(
                        "E_UNDEFINED_NAME",
                        f"'{e.name}' is not defined in this function",
                        e.span,
                        hint="a function sees only its parameters, its lets, the functions "
                        "of its module and the built-ins: pass other values as arguments",
                    )
                )
                return TRef(ERROR, e.span, Symbol(e.name, e.name, SymbolKind.LET, None))
        if scope in self.st.sketch_names and e.name in SKETCH_BUILTINS:
            sym = Symbol(e.name, e.name, SymbolKind.BUILTIN_FUNCTION, None)
            return TRef(FunctionType(e.name), e.span, sym)
        entry = self._lookup(e.name, scope)
        if entry is None:
            if e.name in CONSTANTS:
                c = CONSTANTS[e.name]
                sym = Symbol(c.name, c.name, SymbolKind.BUILTIN_CONSTANT, None)
                return TRef(c.type, e.span, sym)
            if e.name in BUILTINS or e.name in LIST_BUILTINS:
                sym = Symbol(e.name, e.name, SymbolKind.BUILTIN_FUNCTION, None)
                return TRef(FunctionType(e.name), e.span, sym)
            self._undefined(e, scope)
            return TRef(ERROR, e.span, Symbol(e.name, e.name, SymbolKind.LET, None))
        sym = entry.symbol
        if sym.kind is SymbolKind.FUNCTION:
            return self._function_ref(self.st.homes[""], sym.name, e.span)
        if sym.kind is SymbolKind.PART:
            return TRef(PartType(sym.name), e.span, sym)
        if sym.kind is SymbolKind.SKETCH:
            return TRef(SketchType(sym.name), e.span, sym)
        if sym.kind in {SymbolKind.GENERATE, SymbolKind.LASER_CUT, SymbolKind.BOARD}:
            self._report(
                diag.error(
                    "E_TYPE_MISMATCH",
                    f"'{sym.name}' is a {sym.kind.value} and has no value in an expression",
                    e.span,
                )
            )
            return TRef(ERROR, e.span, sym)
        if sym.kind is SymbolKind.POINT:
            return TRef(POINT, e.span, sym)
        if sym.kind is SymbolKind.EDGE:
            assert isinstance(entry.node, ast.SketchEdge)
            return TRef(_edge_type(entry.node), e.span, sym)
        if sym.qualified in self.st.in_progress:
            self._cycle(sym, e.span)
            return TRef(ERROR, e.span, sym)
        if (
            sym.qualified not in self.st.definitions
            and len(self.st.in_progress) >= MAX_DEFINITION_DEPTH
        ):
            if not self.st.depth_reported:
                self.st.depth_reported = True
                self._report(
                    diag.error(
                        "E_LIMIT_NESTING",
                        f"definitions refer to each other more than {MAX_DEFINITION_DEPTH} "
                        "levels deep",
                        e.span,
                        hint="flatten the chain of 'let' definitions",
                    )
                )
            return TRef(ERROR, e.span, sym)
        definition = self._definition(entry)
        if isinstance(definition, TUnknown):
            return TRef(definition.type, e.span, sym, frozenset({sym.qualified}))
        if isinstance(definition, TParameter):
            return TRef(definition.type, e.span, sym)
        return TRef(definition.type, e.span, sym, definition.value.unknowns)

    def _undefined(self, e: ast.Name, scope: str | None) -> None:
        visible: dict[str, object] = {**self.st.module_scope, **BUILTINS, **CONSTANTS}
        if scope is not None:
            visible.update(self.st.part_scopes.get(scope, {}))
        hint = None
        for part, names in sorted(self.st.part_scopes.items()):
            if e.name in names:
                hint = f"'{e.name}' is local to part '{part}'"
                break
        if hint is None:
            hint = _suggest(e.name, visible, None)
        self._report(
            diag.error("E_UNDEFINED_NAME", f"'{e.name}' is not defined", e.span, hint=hint)
        )

    def _cycle(self, sym: Symbol, span: SourceSpan) -> None:
        stack = self.st.in_progress
        chain = [*stack[stack.index(sym.qualified) :], sym.qualified]
        key = frozenset(chain)
        if key in self.st.reported_cycles:
            return
        self.st.reported_cycles.add(key)
        self._report(
            diag.error(
                "E_CYCLE",
                "cyclic definition: " + " -> ".join(chain),
                span,
                hint="break the cycle; to find values satisfying a relation, declare an "
                "'unknown' and use 'require'",
            )
        )

    def _unary(self, e: ast.Unary, scope: str | None) -> TExpr:
        operand = self._expr(e.operand, scope)
        if is_error(operand.type):
            return TUnary(ERROR, e.span, e.op, operand, operand.unknowns)
        if not isinstance(operand.type, QuantityType):
            self._type_error(operand, f"unary '{e.op}' needs a quantity", operand.type)
            return TUnary(ERROR, e.span, e.op, operand, operand.unknowns)
        return TUnary(operand.type, e.span, e.op, operand, operand.unknowns)

    def _binary(self, e: ast.Binary, scope: str | None) -> TExpr:
        left = self._expr(e.left, scope)
        right = self._expr(e.right, scope)
        unknowns = left.unknowns | right.unknowns

        def node(t: Type) -> TBinary:
            return TBinary(t, e.span, e.op, left, right, unknowns)

        if is_error(left.type) or is_error(right.type):
            return node(ERROR)
        if e.op == "+" and left.type == TEXT == right.type:
            if isinstance(left, TText) and isinstance(right, TText):
                return TText(TEXT, e.span, left.value + right.value)
            return node(TEXT)
        for side in (left, right):
            if not isinstance(side.type, QuantityType):
                self._type_error(side, f"operator '{e.op}' needs quantities", side.type)
                return node(ERROR)
        lt, rt = left.type, right.type
        assert isinstance(lt, QuantityType)
        assert isinstance(rt, QuantityType)
        if e.op in "+-":
            if lt.dimension != rt.dimension:
                self._report(
                    diag.error(
                        "E_DIMENSION_MISMATCH",
                        f"cannot add {lt} and {rt}"
                        if e.op == "+"
                        else f"cannot subtract {rt} from {lt}",
                        e.span,
                    )
                )
                return node(ERROR)
            return node(lt)
        if e.op == "*":
            return node(QuantityType(lt.dimension * rt.dimension))
        if e.op == "/":
            return node(QuantityType(lt.dimension / rt.dimension))
        return self._power(e, left, right, node)

    def _power(
        self,
        e: ast.Binary,
        left: TExpr,
        right: TExpr,
        node: Callable[[Type], TBinary],
    ) -> TExpr:
        lt, rt = left.type, right.type
        assert isinstance(lt, QuantityType)
        assert isinstance(rt, QuantityType)
        if not rt.dimension.is_dimensionless:
            self._report(
                diag.error(
                    "E_INVALID_EXPONENT", f"exponent must be dimensionless, got {rt}", right.span
                )
            )
            return node(ERROR)
        if lt.dimension.is_dimensionless:
            return node(lt)
        if not _is_literal_arithmetic(right):
            self._report(
                diag.error(
                    "E_INVALID_EXPONENT",
                    f"raising {lt} to a power needs an exponent written with number literals",
                    right.span,
                    hint="the result dimension must not depend on names, whose values may change",
                )
            )
            return node(ERROR)
        before = len(self.st.diagnostics)
        exponent = self._fold(right)
        if len(self.st.diagnostics) > before:
            return node(ERROR)  # the exponent itself is invalid; already reported
        if not isinstance(exponent, Fraction):
            self._report(
                diag.error(
                    "E_INVALID_EXPONENT",
                    f"raising {lt} to a power needs an exact rational constant exponent",
                    right.span,
                    hint="the dimension of the result must be known statically",
                )
            )
            return node(ERROR)
        return node(QuantityType(lt.dimension**exponent))

    def _compare(self, e: ast.Compare, scope: str | None) -> TExpr:
        operands = tuple(self._expr(o, scope) for o in e.operands)
        unknowns = _union(operands)
        result = TCompare(BOOL, e.span, operands, e.ops, unknowns)
        ops = set(e.ops)
        if len(e.ops) > 1 and not (ops <= _INCREASING or ops <= _DECREASING or ops == {"=="}):
            self._report(
                diag.error(
                    "E_COMPARISON_CHAIN",
                    "a comparison chain must be monotone (all '<'/'<=', all '>'/'>=', "
                    "or all '=='); write separate constraints instead",
                    e.span,
                )
            )
            return TCompare(ERROR, e.span, operands, e.ops, unknowns)
        if any(is_error(o.type) for o in operands):
            return TCompare(ERROR, e.span, operands, e.ops, unknowns)
        ordered = bool(ops - {"==", "!="})
        first = operands[0].type
        for op, other in zip(e.ops, operands[1:], strict=True):
            if isinstance(first, QuantityType) and isinstance(other.type, QuantityType):
                if first.dimension != other.type.dimension:
                    self._report(
                        diag.error(
                            "E_DIMENSION_MISMATCH",
                            f"cannot compare {first} with {other.type}",
                            e.span,
                        )
                    )
                    return TCompare(ERROR, e.span, operands, e.ops, unknowns)
            elif ordered or isinstance(first, SolidType) or first != other.type:
                if ordered and not isinstance(first, QuantityType):
                    self._type_error(operands[0], f"operator '{op}' needs quantities", first)
                else:
                    self._type_error(
                        other, f"operator '{op}' cannot compare {first} with", other.type
                    )
                return TCompare(ERROR, e.span, operands, e.ops, unknowns)
        return result

    def _list(self, span: SourceSpan, items: tuple[TExpr, ...]) -> TExpr:
        unknowns = _union(items)
        if not items:
            return TList(ListType(None, 0), span, items, unknowns)
        if any(is_error(i.type) for i in items):
            return TList(ERROR, span, items, unknowns)
        first: Type = items[0].type
        for item in items[1:]:
            common = join(first, item.type)
            if common is None:
                self._type_error(item, f"list elements must all have type {first}", item.type)
                return TList(ERROR, span, items, unknowns)
            first = common
        return TList(ListType(first, len(items)), span, items, unknowns)

    def _call(self, e: ast.Call, scope: str | None) -> TExpr:
        callee = self._expr(e.callee, scope)
        args = [(a, self._expr(a.value, scope)) for a in e.arguments]
        unknowns = _union(tuple(t for _, t in args)) | callee.unknowns
        name = callee.symbol.name if isinstance(callee, TRef) else "<expression>"

        def fail() -> TCall:
            return TCall(ERROR, e.span, name, (), unknowns)

        if is_error(callee.type):
            return fail()
        if not isinstance(callee.type, FunctionType):
            self._report(
                diag.error("E_NOT_CALLABLE", f"'{name}' is a {callee.type}, not a function", e.span)
            )
            return fail()
        if isinstance(callee, TRef) and callee.symbol.kind is SymbolKind.FUNCTION:
            return self._call_user(e, callee, args)
        if callee.type.name in LIST_BUILTINS:
            return self._list_builtin(e, callee.type.name, args)
        builtin = BUILTINS.get(callee.type.name) or SKETCH_BUILTINS[callee.type.name]
        bound = self._bind(builtin, e, args)
        if bound is None:
            return fail()
        if any(
            is_error(v.type)
            for value in bound.values()
            for v in (value if isinstance(value, tuple) else (value,))
        ):
            return fail()
        for spec in (p for p in builtin.params if p.name in bound):  # optional ones left out
            value = bound[spec.name]
            for v in value if isinstance(value, tuple) else (value,):
                if not spec.accepts(v.type):
                    self._argument_error(builtin.name, spec, v)
                    return fail()
        types = {
            k: tuple(i.type for i in v) if isinstance(v, tuple) else v.type
            for k, v in bound.items()
        }
        try:
            result = builtin.result(types)
        except SignatureError as exc:
            self._report(diag.error(exc.code, f"{builtin.name}: {exc.message}", e.span))
            return fail()
        ordered = tuple(
            (spec.name, bound[spec.name]) for spec in builtin.params if spec.name in bound
        )
        return TCall(result, e.span, builtin.name, ordered, unknowns)

    def _bind(
        self,
        builtin: Builtin,
        e: ast.Call,
        args: list[tuple[ast.Argument, TExpr]],
    ) -> dict[str, TExpr | tuple[TExpr, ...]] | None:
        params = builtin.params
        bound: dict[str, TExpr | tuple[TExpr, ...]] = {}
        variadic: list[TExpr] = []
        position = 0
        seen_named = False
        ok = True
        for arg, typed in args:
            if arg.name is None:
                if seen_named:
                    self._report(
                        diag.error(
                            "E_POSITIONAL_AFTER_NAMED",
                            "positional argument after a named argument",
                            arg.span,
                        )
                    )
                    ok = False
                    continue
                if position >= len(params):
                    self._report(
                        diag.error(
                            "E_ARGUMENT_COUNT",
                            f"{builtin.name}() takes at most {len(params)} argument(s)",
                            arg.span,
                            hint=_signature(builtin),
                        )
                    )
                    return None
                spec = params[position]
                if spec.variadic:
                    variadic.append(typed)
                else:
                    bound[spec.name] = typed
                    position += 1
                continue
            seen_named = True
            spec_by_name = {p.name: p for p in params}
            named_spec = spec_by_name.get(arg.name)
            if named_spec is not None and named_spec.variadic:
                self._report(
                    diag.error(
                        "E_UNKNOWN_ARGUMENT",
                        f"'{arg.name}' collects the positional arguments of {builtin.name}() "
                        "and cannot be passed by name",
                        arg.span,
                        hint=_signature(builtin),
                    )
                )
                ok = False
                continue
            if named_spec is None:
                self._report(
                    diag.error(
                        "E_UNKNOWN_ARGUMENT",
                        f"{builtin.name}() has no parameter named '{arg.name}'",
                        arg.span,
                        hint=_suggest(arg.name, spec_by_name, _signature(builtin)),
                    )
                )
                ok = False
                continue
            if named_spec.name in bound:
                self._report(
                    diag.error(
                        "E_DUPLICATE_ARGUMENT",
                        f"argument '{arg.name}' given more than once",
                        arg.span,
                    )
                )
                ok = False
                continue
            bound[named_spec.name] = typed
        if not ok:
            return None
        for spec in params:
            if spec.variadic:
                if (
                    len(variadic) == 1
                    and isinstance(variadic[0].type, ListType)
                    and (spread := self._items(variadic[0])) is not None
                ):
                    variadic = list(spread)  # union(solids) == union(solids[0], solids[1], ...)
                if len(variadic) < spec.min_count:
                    self._report(
                        diag.error(
                            "E_ARGUMENT_COUNT",
                            f"{builtin.name}() needs at least {spec.min_count} "
                            f"'{spec.name}' argument(s), got {len(variadic)}",
                            e.span,
                            hint=_signature(builtin),
                        )
                    )
                    return None
                bound[spec.name] = tuple(variadic)
            elif spec.name not in bound and not spec.optional:
                if spec.default is not None:
                    c = CONSTANTS[spec.default]
                    sym = Symbol(c.name, c.name, SymbolKind.BUILTIN_CONSTANT, None)
                    bound[spec.name] = TRef(c.type, e.span, sym)
                else:
                    self._report(
                        diag.error(
                            "E_MISSING_ARGUMENT",
                            f"{builtin.name}() is missing argument '{spec.name}'",
                            e.span,
                            hint=_signature(builtin),
                        )
                    )
                    return None
        return bound

    def _argument_error(self, function: str, spec: ParamSpec, value: TExpr) -> None:
        got = value.type
        if (
            spec.dimension is not None
            and isinstance(got, QuantityType)
            and got.dimension != spec.dimension
        ):
            self._report(
                diag.error(
                    "E_DIMENSION_MISMATCH",
                    f"{function}() argument '{spec.name}' must be {spec.expected}, got {got}",
                    value.span,
                )
            )
            return
        self._type_error(value, f"{function}() argument '{spec.name}' must be {spec.expected}", got)

    # ---- helpers ------------------------------------------------------------

    def _expect(self, value: TExpr, expected: Type, what: str) -> None:
        got = value.type
        if is_error(got) or is_error(expected) or got == expected:
            return
        if isinstance(got, QuantityType) and isinstance(expected, QuantityType):
            self._report(
                diag.error(
                    "E_DIMENSION_MISMATCH",
                    f"{what} must be {expected}, got {got}",
                    value.span,
                )
            )
            return
        self._type_error(value, f"{what} must be {expected}", got)

    def _type_error(self, value: TExpr, message: str, got: Type) -> None:
        self._report(diag.error("E_TYPE_MISMATCH", f"{message}, got {got}", value.span))


def _union(items: tuple[TExpr, ...]) -> frozenset[str]:
    out: frozenset[str] = frozenset()
    for i in items:
        out |= i.unknowns
    return out


def _is_literal_arithmetic(expr: TExpr) -> bool:
    match expr:
        case TLiteral(unit=None):
            return True
        case TUnary(operand=operand):
            return _is_literal_arithmetic(operand)
        case TBinary(left=left, right=right):
            return _is_literal_arithmetic(left) and _is_literal_arithmetic(right)
    return False


def _real(v: object) -> bool:
    return isinstance(v, Fraction | float) and not isinstance(v, bool)


def _name_span(node: _Named) -> SourceSpan:
    return node.name_span


def _edge_type(node: ast.SketchEdge) -> Type:
    value = node.value
    if (
        isinstance(value, ast.Call)
        and isinstance(value.callee, ast.Name)
        and value.callee.name in {"line", "arc"}
    ):
        return EdgeType(value.callee.name)
    return ERROR


def _sketch_refs(expr: TExpr) -> bool:
    """True if ``expr`` mentions a sketch point, edge or measure."""
    match expr:
        case TRef(symbol=sym):
            return sym.kind in (SymbolKind.POINT, SymbolKind.EDGE)
        case TCall(function=name, arguments=args):
            if name in _MEASURES:
                return True
            return any(
                _sketch_refs(v)
                for _, value in args
                for v in (value if isinstance(value, tuple) else (value,))
            )
        case TUnary(operand=o):
            return _sketch_refs(o)
        case TBinary(left=a, right=b):
            return _sketch_refs(a) or _sketch_refs(b)
        case TCompare(operands=ops) | TTuple(items=ops) | TList(items=ops):
            return any(_sketch_refs(o) for o in ops)
    return False


def _suggest(name: str, candidates: Mapping[str, object], fallback: str | None) -> str | None:
    close = difflib.get_close_matches(name, sorted(candidates), n=1, cutoff=0.6)
    if close:
        return f"did you mean '{close[0]}'?"
    return fallback


def _signature(builtin: Builtin) -> str:
    parts = []
    for p in builtin.params:
        text = f"{p.name}: {p.expected}"
        if p.variadic:
            text = f"*{text}"
        if p.default is not None:
            text += f" = {p.default}"
        elif p.optional:
            text += " (optional)"
        parts.append(text)
    return f"signature: {builtin.name}(" + ", ".join(parts) + ")"


def _show(value: ev.Real | None, declared: Type) -> str:
    """Render an SI value back in a conventional display unit."""
    if value is None:
        return "?"
    if isinstance(declared, QuantityType):
        dim = declared.dimension
        if dim == LENGTH:
            return f"{_num(value * 1000)} mm"
        if dim == ANGLE:
            return f"{_num(float(value) * 180 / math.pi)} deg"
        if not dim.is_dimensionless:
            return f"{_num(value)} {dim.name()} (SI)"
    return _num(value)


def _num(value: ev.Real) -> str:
    if isinstance(value, Fraction):
        if value.denominator == 1:
            return str(value.numerator)
        return f"{float(value):g}"
    return f"{value:.6g}"


@cache
def _parse_library(path: str, source: str) -> ParseResult:
    """Libraries are immutable files of the package: each is parsed once per process."""
    return parse(source, f"stdlib/{path.replace('.', '/')}.ptah")


def _stdlib_source(path: str) -> str | None:
    """Source of a standard library module (``laser.box`` -> ``stdlib/laser/box.ptah``)."""
    parts = path.split(".")
    if not all(p.isidentifier() for p in parts):
        return None
    node = files("ptahcad.stdlib")
    for p in parts[:-1]:
        node = node.joinpath(p)
    node = node.joinpath(parts[-1] + ".ptah")
    if not node.is_file():
        return None
    return node.read_text(encoding="utf-8")


def _stdlib_names() -> list[str]:
    names: list[str] = []

    def walk(node: Traversable, prefix: str) -> None:
        for child in sorted(node.iterdir(), key=lambda c: c.name):
            if child.is_dir() and not child.name.startswith("_"):
                walk(child, f"{prefix}{child.name}.")
            elif child.name.endswith(".ptah"):
                names.append(prefix + child.name.removesuffix(".ptah"))

    walk(files("ptahcad.stdlib"), "")
    return names


def _dotted(e: ast.Expr) -> str | None:
    """``a.b.c`` as the string "a.b.c": an instance inside sub-assemblies."""
    if isinstance(e, ast.Name):
        return e.name
    if isinstance(e, ast.Member):
        base = _dotted(e.base)
        return None if base is None else f"{base}.{e.name}"
    return None
