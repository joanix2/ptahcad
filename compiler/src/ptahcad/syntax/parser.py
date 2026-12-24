"""Lark-based lexer and parser producing the untyped AST (ADR-002).

The parser never evaluates anything: it only builds :mod:`ptahcad.syntax.ast`
nodes. Syntax errors are reported as structured diagnostics; the parser stops
at the first syntax error (no recovery in milestone 1).
"""

from __future__ import annotations

import difflib
import re
from dataclasses import dataclass
from fractions import Fraction
from functools import cache
from importlib.resources import files
from typing import Any

from lark import Lark, Token, Transformer, Tree, v_args
from lark.exceptions import (
    UnexpectedCharacters,
    UnexpectedEOF,
    UnexpectedInput,
    UnexpectedToken,
    VisitError,
)
from lark.tree import Meta

from ptahcad import diagnostics as diag
from ptahcad.diagnostics import Diagnostic, SourceSpan
from ptahcad.syntax import ast
from ptahcad.units import UNIT_ATOMS

MAX_SOURCE_BYTES = 1_000_000
MAX_NESTING_DEPTH = 200
MAX_EXPONENT_DIGITS = 4  # |decimal exponent| < 10_000 keeps Fraction arithmetic cheap
MAX_SYNTAX_NODES = 200_000

KEYWORDS = frozenset(
    {
        "module", "let", "param", "unknown", "in", "require", "prefer", "minimize",
        "maximize", "assert", "weight", "part", "geometry", "true", "false",
        "component", "interface", "assembly", "instance", "ground", "joint", "cable",
        "material", "keep_clear",
        "sketch", "point", "edge", "constrain", "generate", "laser_cut", "board",
        "fn", "return", "import", "as", "type", "if", "then", "else", "for", "and", "or", "not",
    }
)  # fmt: skip

# Human-readable names for Lark terminals, used in "expected ..." messages.
_TERMINAL_NAMES = {
    "NAME": "a name",
    "NUMBER": "a number",
    "STRING": "a text in double quotes",
    "QUANTITY": "a quantity such as 40mm",
    "COMP_OP": "a comparison operator",
    "ADD_OP": "'+' or '-'",
    "MUL_OP": "'*' or '/'",
    "LPAR": "'('",
    "RPAR": "')'",
    "LSQB": "'['",
    "RSQB": "']'",
    "LBRACE": "'{'",
    "RBRACE": "'}'",
    "COMMA": "','",
    "COLON": "':'",
    "EQUAL": "'='",
    "CIRCUMFLEX": "'^'",
    "DOT": "'.'",
    "MINUS": "'-'",
    "MORETHAN": "'>'",
    "$END": "end of input",
}


@dataclass(frozen=True, slots=True)
class ParseResult:
    program: ast.Program | None
    diagnostics: tuple[Diagnostic, ...]


@cache
def _lark() -> Lark:
    grammar = files("ptahcad.syntax").joinpath("grammar.lark").read_text(encoding="utf-8")
    return Lark(
        grammar,
        parser="lalr",
        lexer="basic",
        propagate_positions=True,
        maybe_placeholders=True,
    )


class _LineIndex:
    """Converts character offsets to 1-based line/column positions."""

    def __init__(self, source: str) -> None:
        self._starts = [0]
        for i, ch in enumerate(source):
            if ch == "\n":
                self._starts.append(i + 1)

    def position(self, offset: int) -> tuple[int, int]:
        lo, hi = 0, len(self._starts) - 1
        while lo < hi:
            mid = (lo + hi + 1) // 2
            if self._starts[mid] <= offset:
                lo = mid
            else:
                hi = mid - 1
        return lo + 1, offset - self._starts[lo] + 1


class _Spans:
    def __init__(self, source: str, filename: str) -> None:
        self.filename = filename
        self.index = _LineIndex(source)

    def range(self, start: int, end: int) -> SourceSpan:
        line, column = self.index.position(start)
        end_line, end_column = self.index.position(end)
        return SourceSpan(self.filename, start, end, line, column, end_line, end_column)

    def meta(self, meta: Meta) -> SourceSpan:
        return self.range(meta.start_pos, meta.end_pos)

    def token(self, tok: Token) -> SourceSpan:
        start = tok.start_pos or 0
        return self.range(start, start + len(tok.value))


class _InvalidNumberError(Exception):
    def __init__(self, tok: Token) -> None:
        super().__init__(tok.value)
        self.tok = tok


_EXPONENT = re.compile(r"[eE][+-]?(\d+)")


def _decimal(text: str, tok: Token) -> Fraction:
    match = _EXPONENT.search(text)
    if match is not None and len(match.group(1).lstrip("0")) > MAX_EXPONENT_DIGITS:
        raise _InvalidNumberError(tok)
    return Fraction(text)


def _split_quantity(text: str) -> tuple[str, str]:
    i = 0
    while i < len(text):
        ch = text[i]
        if ch.isdigit() or ch == ".":
            i += 1
        elif ch in "eE" and i + 1 < len(text) and (text[i + 1].isdigit() or text[i + 1] in "+-"):
            j = i + 1
            if text[j] in "+-":
                j += 1
            if j < len(text) and text[j].isdigit():
                i = j
                while i < len(text) and text[i].isdigit():
                    i += 1
            break
        else:
            break
    return text[:i], text[i:]


@v_args(meta=True, inline=True)
class _Builder(Transformer[Token, Any]):
    """Turns the Lark parse tree into AST nodes with source spans."""

    def __init__(self, spans: _Spans) -> None:
        super().__init__()
        self.s = spans

    # -- declarations
    def start(self, meta: Meta, *children: Any) -> ast.Program:
        module = None
        items = list(children)
        if items and isinstance(items[0], _ModuleName):
            module = items.pop(0).name
        span = self.s.meta(meta) if not meta.empty else self.s.range(0, 0)
        return ast.Program(module, tuple(items), span)

    def module_decl(self, meta: Meta, name: str) -> _ModuleName:
        return _ModuleName(name)

    def dotted_name(self, meta: Meta, *parts: Token) -> str:
        return ".".join(str(p) for p in parts)

    def type_annot(self, meta: Meta, ref: ast.TypeRef) -> ast.TypeRef:
        return ref

    def type_name(self, meta: Meta, name: Token) -> ast.TypeRef:
        return ast.TypeRef(str(name), self.s.token(name))

    def type_generic(self, meta: Meta, name: Token, arg: ast.TypeRef) -> ast.TypeRef:
        return ast.TypeRef(str(name), self.s.meta(meta), (arg,))

    def type_tuple(self, meta: Meta, *args: ast.TypeRef) -> ast.TypeRef:
        return ast.TypeRef("", self.s.meta(meta), args)

    def import_decl(self, meta: Meta, path: str, alias: Token | None) -> ast.Import:
        name = str(alias) if alias is not None else path.rsplit(".", 1)[-1]
        return ast.Import(path, name, self.s.meta(meta))

    def fn_decl(
        self, meta: Meta, name: Token, params: Any, result: Any, *rest: Any
    ) -> ast.Function:
        lets = tuple(r for r in rest[:-1] if isinstance(r, ast.Let))
        return ast.Function(
            str(name),
            self.s.token(name),
            params if params is not None else (),
            result,
            lets,
            rest[-1],
            self.s.meta(meta),
        )

    def type_decl(self, meta: Meta, name: Token, value: ast.TypeRef) -> ast.TypeAlias:
        return ast.TypeAlias(str(name), self.s.token(name), value, self.s.meta(meta))

    def fn_params(self, meta: Meta, *params: ast.FnParam) -> tuple[ast.FnParam, ...]:
        return params

    def fn_param(
        self, meta: Meta, name: Token, annotation: ast.TypeRef | None, default: ast.Expr | None
    ) -> ast.FnParam:
        return ast.FnParam(str(name), self.s.token(name), annotation, default, self.s.meta(meta))

    def let_decl(
        self, meta: Meta, name: Token, annotation: ast.TypeRef | None, value: ast.Expr
    ) -> ast.Let:
        return ast.Let(str(name), self.s.token(name), annotation, value, self.s.meta(meta))

    def param_decl(
        self,
        meta: Meta,
        name: Token,
        annotation: ast.TypeRef,
        value: ast.Expr,
        domain: ast.Domain | None,
    ) -> ast.Param:
        return ast.Param(
            str(name), self.s.token(name), annotation, value, domain, self.s.meta(meta)
        )

    def unknown_decl(
        self, meta: Meta, name: Token, annotation: ast.TypeRef, domain: ast.Domain | None
    ) -> ast.Unknown:
        return ast.Unknown(str(name), self.s.token(name), annotation, domain, self.s.meta(meta))

    def domain(self, meta: Meta, lower: ast.Expr, upper: ast.Expr) -> ast.Domain:
        return ast.Domain(lower, upper, self.s.meta(meta))

    def label(self, meta: Meta, name: Token) -> str:
        return str(name)

    def weight(self, meta: Meta, value: ast.Expr) -> ast.Expr:
        return value

    def _make_constraint(
        self,
        kind: ast.ConstraintKind,
        meta: Meta,
        label: str | None,
        expr: ast.Expr,
        weight: ast.Expr | None = None,
    ) -> ast.Constraint:
        return ast.Constraint(kind, label, expr, weight, self.s.meta(meta))

    def require(self, meta: Meta, label: str | None, expr: ast.Expr) -> ast.Constraint:
        return self._make_constraint(ast.ConstraintKind.REQUIRE, meta, label, expr)

    def prefer(
        self, meta: Meta, label: str | None, expr: ast.Expr, weight: ast.Expr | None
    ) -> ast.Constraint:
        return self._make_constraint(ast.ConstraintKind.PREFER, meta, label, expr, weight)

    def minimize(self, meta: Meta, label: str | None, expr: ast.Expr) -> ast.Constraint:
        return self._make_constraint(ast.ConstraintKind.MINIMIZE, meta, label, expr)

    def maximize(self, meta: Meta, label: str | None, expr: ast.Expr) -> ast.Constraint:
        return self._make_constraint(ast.ConstraintKind.MAXIMIZE, meta, label, expr)

    def assert_stmt(self, meta: Meta, label: str | None, expr: ast.Expr) -> ast.Constraint:
        return self._make_constraint(ast.ConstraintKind.ASSERT, meta, label, expr)

    def part_decl(self, meta: Meta, name: Token, *items: ast.PartItem) -> ast.Part:
        return ast.Part(str(name), self.s.token(name), tuple(items), self.s.meta(meta))

    def component_decl(self, meta: Meta, name: Token, *items: ast.PartItem) -> ast.Part:
        return ast.Part(str(name), self.s.token(name), tuple(items), self.s.meta(meta), "component")

    def material_decl(self, meta: Meta, value: ast.Expr) -> ast.Material:
        return ast.Material(value, self.s.meta(meta))

    def keep_clear_decl(self, meta: Meta, value: ast.Expr) -> ast.KeepClear:
        return ast.KeepClear(value, self.s.meta(meta))

    def interface_decl(self, meta: Meta, name: Token, value: ast.Expr) -> ast.Interface:
        return ast.Interface(str(name), self.s.token(name), value, self.s.meta(meta))

    def assembly_decl(self, meta: Meta, name: Token, *items: ast.AssemblyItem) -> ast.Assembly:
        return ast.Assembly(str(name), self.s.token(name), tuple(items), self.s.meta(meta))

    def instance_decl(self, meta: Meta, name: Token, part: Token) -> ast.Instance:
        return ast.Instance(
            str(name), self.s.token(name), str(part), self.s.token(part), self.s.meta(meta)
        )

    def ground_decl(self, meta: Meta, ref: ast.Expr) -> ast.Ground:
        return ast.Ground(ref, self.s.meta(meta))

    def joint_decl(self, meta: Meta, name: Token, value: ast.Expr) -> ast.Joint:
        return ast.Joint(str(name), self.s.token(name), value, self.s.meta(meta))

    def cable_decl(self, meta: Meta, name: Token, value: ast.Expr) -> ast.Cable:
        return ast.Cable(str(name), self.s.token(name), value, self.s.meta(meta))

    def sketch_decl(self, meta: Meta, name: Token, *items: ast.SketchItem) -> ast.Sketch:
        return ast.Sketch(str(name), self.s.token(name), tuple(items), self.s.meta(meta))

    def point_decl(self, meta: Meta, name: Token, value: ast.Expr) -> ast.SketchPoint:
        return ast.SketchPoint(str(name), self.s.token(name), value, self.s.meta(meta))

    def edge_decl(self, meta: Meta, name: Token, value: ast.Expr) -> ast.SketchEdge:
        return ast.SketchEdge(str(name), self.s.token(name), value, self.s.meta(meta))

    def constrain_decl(self, meta: Meta, label: str | None, expr: ast.Expr) -> ast.SketchConstraint:
        return ast.SketchConstraint(label, expr, self.s.meta(meta))

    def laser_cut_decl(self, meta: Meta, name: Token, *fields: ast.LaserField) -> ast.LaserCut:
        return ast.LaserCut(str(name), self.s.token(name), tuple(fields), self.s.meta(meta))

    def generate_decl(
        self, meta: Meta, name: Token, *items: ast.LaserField | ast.Material
    ) -> ast.Generate:
        # 'material' is a keyword, parsed as a part's material; here it is a field.
        fields = tuple(
            ast.LaserField("material", i.span, i.value, i.span)
            if isinstance(i, ast.Material)
            else i
            for i in items
        )
        return ast.Generate(str(name), self.s.token(name), fields, self.s.meta(meta))

    def board_decl(self, meta: Meta, name: Token, *fields: ast.LaserField) -> ast.Board:
        return ast.Board(str(name), self.s.token(name), tuple(fields), self.s.meta(meta))

    def laser_field(self, meta: Meta, name: Token, value: ast.Expr) -> ast.LaserField:
        return ast.LaserField(str(name), self.s.token(name), value, self.s.meta(meta))

    def geometry_decl(self, meta: Meta, value: ast.Expr) -> ast.Geometry:
        return ast.Geometry(value, self.s.meta(meta))

    # -- expressions
    def compare(self, meta: Meta, *children: Any) -> ast.Compare:
        operands = tuple(children[0::2])
        ops = tuple(str(op) for op in children[1::2])
        return ast.Compare(operands, ops, self.s.meta(meta))

    def binary(self, meta: Meta, left: ast.Expr, op: Token, right: ast.Expr) -> ast.Binary:
        return ast.Binary(str(op), left, right, self.s.meta(meta))

    def power(self, meta: Meta, base: ast.Expr, exponent: ast.Expr) -> ast.Binary:
        return ast.Binary("^", base, exponent, self.s.meta(meta))

    def unary(self, meta: Meta, op: Token, operand: ast.Expr) -> ast.Unary:
        return ast.Unary(str(op), operand, self.s.meta(meta))

    def call(self, meta: Meta, callee: ast.Expr, arguments: Any) -> ast.Call:
        args: tuple[ast.Argument, ...] = arguments if arguments is not None else ()
        return ast.Call(callee, args, self.s.meta(meta))

    def index(self, meta: Meta, base: ast.Expr, index: ast.Expr) -> ast.Index:
        return ast.Index(base, index, self.s.meta(meta))

    def conditional(
        self, meta: Meta, condition: ast.Expr, then: ast.Expr, otherwise: ast.Expr
    ) -> ast.Conditional:
        return ast.Conditional(condition, then, otherwise, self.s.meta(meta))

    def logic_or(self, meta: Meta, a: ast.Expr, b: ast.Expr) -> ast.Logic:
        return ast.Logic("or", (a, b), self.s.meta(meta))

    def logic_and(self, meta: Meta, a: ast.Expr, b: ast.Expr) -> ast.Logic:
        return ast.Logic("and", (a, b), self.s.meta(meta))

    def logic_not(self, meta: Meta, a: ast.Expr) -> ast.Logic:
        return ast.Logic("not", (a,), self.s.meta(meta))

    def comprehension(
        self,
        meta: Meta,
        body: ast.Expr,
        name: Token,
        iterable: ast.Expr,
        condition: ast.Expr | None,
    ) -> ast.Comprehension:
        return ast.Comprehension(
            body, str(name), self.s.token(name), iterable, condition, self.s.meta(meta)
        )

    def record(self, meta: Meta, *fields: tuple[Token, ast.Expr]) -> ast.Record:
        return ast.Record(
            tuple(str(n) for n, _ in fields),
            tuple(self.s.token(n) for n, _ in fields),
            tuple(v for _, v in fields),
            self.s.meta(meta),
        )

    def record_field(self, meta: Meta, name: Token, value: ast.Expr) -> tuple[Token, ast.Expr]:
        return (name, value)

    def member(self, meta: Meta, base: ast.Expr, name: Token) -> ast.Member:
        return ast.Member(base, str(name), self.s.token(name), self.s.meta(meta))

    def arguments(self, meta: Meta, *args: Any) -> tuple[ast.Argument, ...]:
        out = []
        for a in args:
            if isinstance(a, ast.Argument):
                out.append(a)
            else:
                out.append(ast.Argument(None, a, a.span))
        return tuple(out)

    def named_argument(self, meta: Meta, name: Token, value: ast.Expr) -> ast.Argument:
        return ast.Argument(str(name), value, self.s.meta(meta))

    def tuple(self, meta: Meta, *items: ast.Expr | None) -> ast.TupleExpr:
        return ast.TupleExpr(tuple(i for i in items if i is not None), self.s.meta(meta))

    def list(self, meta: Meta, *items: ast.Expr | None) -> ast.ListExpr:
        return ast.ListExpr(tuple(i for i in items if i is not None), self.s.meta(meta))

    def quantity(self, meta: Meta, tok: Token) -> ast.Quantity:
        magnitude, unit = _split_quantity(str(tok))
        return ast.Quantity(_decimal(magnitude, tok), unit, str(tok), self.s.token(tok))

    def number(self, meta: Meta, tok: Token) -> ast.Number:
        return ast.Number(_decimal(str(tok), tok), str(tok), self.s.token(tok))

    def text(self, meta: Meta, tok: Token) -> ast.Text:
        return ast.Text(str(tok)[1:-1], self.s.token(tok))

    def true(self, meta: Meta) -> ast.Bool:
        return ast.Bool(True, self.s.meta(meta))

    def false(self, meta: Meta) -> ast.Bool:
        return ast.Bool(False, self.s.meta(meta))

    def name(self, meta: Meta, tok: Token) -> ast.Name:
        return ast.Name(str(tok), self.s.token(tok))


@dataclass(frozen=True, slots=True)
class _ModuleName:
    name: str


def _tree_limits(tree: Tree[Token]) -> tuple[int, int]:
    """Iteratively measure depth and node count (no recursion on hostile input)."""
    depth = count = 0
    stack: list[tuple[Tree[Token] | Token, int]] = [(tree, 1)]
    while stack:
        node, d = stack.pop()
        count += 1
        depth = max(depth, d)
        if isinstance(node, Tree):
            stack.extend((c, d + 1) for c in node.children if c is not None)
    return depth, count


def parse(source: str, filename: str = "<input>") -> ParseResult:
    """Parse DSL source text into an untyped AST, or return syntax diagnostics."""
    spans = _Spans(source, filename)
    if len(source.encode("utf-8")) > MAX_SOURCE_BYTES:
        return ParseResult(
            None,
            (
                diag.error(
                    "E_LIMIT_SOURCE_SIZE",
                    f"source is larger than {MAX_SOURCE_BYTES} bytes",
                    spans.range(0, 0),
                ),
            ),
        )
    try:
        tree = _lark().parse(source)
    except UnexpectedInput as exc:
        return ParseResult(None, (_syntax_error(exc, source, spans),))

    depth, count = _tree_limits(tree)
    if depth > MAX_NESTING_DEPTH:
        return ParseResult(None, (_nesting_error(spans),))
    if count > MAX_SYNTAX_NODES:
        return ParseResult(
            None,
            (
                diag.error(
                    "E_LIMIT_NODES",
                    f"program has more than {MAX_SYNTAX_NODES} syntax nodes",
                    spans.range(0, 0),
                ),
            ),
        )
    try:
        program = _Builder(spans).transform(tree)
    except VisitError as exc:
        if isinstance(exc.orig_exc, _InvalidNumberError):
            tok = exc.orig_exc.tok
            return ParseResult(
                None,
                (
                    diag.error(
                        "E_SYNTAX_INVALID_NUMBER",
                        "numeric literal exponent is out of range",
                        spans.token(tok),
                        hint=f"decimal exponents are limited to {MAX_EXPONENT_DIGITS} digits",
                    ),
                ),
            )
        raise exc.orig_exc from exc  # pragma: no cover - builder bugs must surface loudly
    except RecursionError:  # pragma: no cover - guarded by MAX_NESTING_DEPTH
        return ParseResult(None, (_nesting_error(spans),))
    assert isinstance(program, ast.Program)
    return ParseResult(program, ())


def _nesting_error(spans: _Spans) -> Diagnostic:
    return diag.error(
        "E_LIMIT_NESTING",
        f"an expression is nested more than {MAX_NESTING_DEPTH} levels deep "
        "(long operator chains count as nesting)",
        spans.range(0, 0),
        hint="split the expression with intermediate 'let' bindings",
    )


def _describe_token(tok: Token) -> str:
    if tok.type == "$END":
        return "end of input"
    text = tok.value if len(tok.value) <= 40 else tok.value[:37] + "..."
    return f"'{text}'"


def _expected_text(expected: set[str]) -> str:
    names = sorted({_TERMINAL_NAMES.get(t, _keyword_name(t)) for t in expected})
    if not names:
        return ""
    if len(names) > 12:
        names = [*names[:12], "..."]
    return "; expected " + ", ".join(names)


def _keyword_name(terminal: str) -> str:
    lowered = terminal.lower()
    return f"'{lowered}'" if lowered in KEYWORDS else terminal


def _syntax_error(exc: UnexpectedInput, source: str, spans: _Spans) -> Diagnostic:
    if isinstance(exc, UnexpectedCharacters):
        pos = exc.pos_in_stream or 0
        char = source[pos] if pos < len(source) else ""
        hint = None
        if char == ";":
            hint = "PtahCAD has no statement separators; remove the ';'"
        elif source.startswith("/*", pos):
            hint = "unterminated block comment: add '*/'"
        return diag.error(
            "E_SYNTAX_UNEXPECTED_CHAR",
            f"unexpected character {char!r}",
            spans.range(pos, pos + 1),
            hint=hint,
        )
    if isinstance(exc, UnexpectedEOF):
        end = len(source)
        return diag.error(
            "E_SYNTAX_UNEXPECTED_EOF",
            "unexpected end of input" + _expected_text(set(exc.expected)),
            spans.range(end, end),
        )
    assert isinstance(exc, UnexpectedToken)
    tok = exc.token
    if tok.type == "$END":
        end = len(source)
        return diag.error(
            "E_SYNTAX_UNEXPECTED_EOF",
            "unexpected end of input" + _expected_text(set(exc.expected)),
            spans.range(end, end),
        )
    hint = _token_hint(exc, source)
    start = tok.start_pos or 0
    if hint is None and tok.value == "*" and source[start - 1 : start] == "/":
        hint = "unterminated block comment: add '*/'"
    return diag.error(
        "E_SYNTAX_UNEXPECTED_TOKEN",
        f"unexpected {_describe_token(tok)}" + _expected_text(set(exc.expected)),
        spans.token(tok),
        hint=hint,
    )


def _token_hint(exc: UnexpectedToken, source: str) -> str | None:
    tok = exc.token
    start = tok.start_pos or 0
    before = source[:start].rstrip()
    number = re.search(r"(\d+(\.\d*)?|\.\d+)([eE][+-]?\d+)?$", before)
    if tok.type == "NAME" and tok.value in UNIT_ATOMS and number and before != source[:start]:
        return f"write the unit directly after the number: {number.group(0)}{tok.value}"
    if tok.value in KEYWORDS and tok.type != "NAME" and "NAME" in exc.expected:
        return f"'{tok.value}' is a reserved keyword and cannot be used as a name"
    if tok.type == "EQUAL" and "COMP_OP" in exc.expected:
        return "use '==' to compare; '=' only binds names and named arguments"
    if tok.type == "NAME":
        close = difflib.get_close_matches(tok.value, sorted(KEYWORDS), n=1, cutoff=0.75)
        if close:
            return f"did you mean the keyword '{close[0]}'?"
    return None
