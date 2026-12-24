"""Constant evaluation of typed expressions, in canonical SI units.

Used by semantic analysis to check domains, constant requirements and
assertions. Values are exact :class:`~fractions.Fraction` whenever the
computation is rational, and ``float`` otherwise (pi, degrees, trigonometry).
Expressions that depend on unknowns, or that denote geometry, are not
evaluated here: :func:`evaluate` returns ``None`` for them.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Mapping
from fractions import Fraction

from ptahcad.diagnostics import SourceSpan
from ptahcad.semantic.builtins import CONSTANTS
from ptahcad.semantic.typed import (
    SymbolKind,
    TBinary,
    TBool,
    TCall,
    TCompare,
    TExpr,
    TList,
    TLiteral,
    TRecord,
    TRef,
    TText,
    TTuple,
    TUnary,
)

Real = Fraction | float
Value = Real | bool | str | tuple["Value", ...]

# Purely relative tolerance: an absolute tolerance in SI units would depend on the
# dimension (1e-15 m^3 is huge for micro-volumes), so none is applied.
REL_TOL = 1e-12
# Exact powers whose result would exceed this many bits fall back to float.
MAX_EXACT_POWER_BITS = 100_000


class EvalError(Exception):
    def __init__(self, code: str, message: str, span: SourceSpan) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.span = span


def is_exact(value: Value) -> bool:
    if isinstance(value, tuple):
        return all(is_exact(v) for v in value)
    return isinstance(value, Fraction | bool | str)


Memo = dict[int, tuple[TExpr, "Value | None"]]


def evaluate(
    expr: TExpr, lookup: Callable[[str], Value | None], memo: Memo | None = None
) -> Value | None:
    """Evaluate a constant expression. ``lookup`` resolves params/lets by qualified name.

    ``memo`` caches the values of sub-expressions by identity, across calls: give
    the same dictionary while the definitions ``lookup`` sees do not change.
    """
    if expr.unknowns:
        return None
    try:
        return _eval(expr, lookup, memo)
    except OverflowError:
        raise EvalError(
            "E_NUMERIC_OVERFLOW", "constant expression overflows double precision", expr.span
        ) from None


def evaluate_with(expr: TExpr, lookup: Callable[[str], Value | None]) -> Value | None:
    """Like :func:`evaluate`, but unknowns are resolved through ``lookup`` too.

    Used once unknowns have values (a solver solution or values given by the user).
    """
    try:
        return _eval(expr, lookup, None)
    except OverflowError:
        raise EvalError(
            "E_NUMERIC_OVERFLOW", "constant expression overflows double precision", expr.span
        ) from None


def _eval(expr: TExpr, lookup: Callable[[str], Value | None], memo: Memo | None) -> Value | None:
    if memo is None:
        return _eval_node(expr, lookup, None)
    hit = memo.get(id(expr))
    if hit is not None and hit[0] is expr:
        return hit[1]
    value = _eval_node(expr, lookup, memo)
    memo[id(expr)] = (expr, value)  # the key object is kept alive with its value
    return value


def _eval_node(
    expr: TExpr, lookup: Callable[[str], Value | None], memo: Memo | None
) -> Value | None:
    match expr:
        case TLiteral(si_value=v):
            return v
        case TBool(value=v):
            return v
        case TText(value=v):
            return v
        case TRef(symbol=sym):
            if sym.kind is SymbolKind.BUILTIN_CONSTANT:
                return CONSTANTS[sym.name].value
            if sym.kind in (SymbolKind.PARAMETER, SymbolKind.LET, SymbolKind.UNKNOWN):
                return lookup(sym.qualified)
            return None
        case TUnary(op=op, operand=operand):
            inner = _eval(operand, lookup, memo)
            if not isinstance(inner, Fraction | float) or isinstance(inner, bool):
                return None
            return -inner if op == "-" else inner
        case TBinary(op=op, left=left, right=right, span=span):
            a, b = _eval(left, lookup, memo), _eval(right, lookup, memo)
            if isinstance(a, str) and isinstance(b, str):
                return a + b  # the checker lets only '+' through
            if not _real(a) or not _real(b):
                return None
            assert isinstance(a, Fraction | float)
            assert isinstance(b, Fraction | float)
            return _arith(op, a, b, span)
        case TCompare(operands=operands, ops=ops):
            values = [_eval(o, lookup, memo) for o in operands]
            if any(v is None for v in values):
                return None
            return all(
                compare(op, values[i], values[i + 1])  # type: ignore[arg-type]
                for i, op in enumerate(ops)
            )
        case TTuple(items=items) | TList(items=items) | TRecord(items=items):
            values = [_eval(i, lookup, memo) for i in items]
            if any(v is None for v in values):
                return None
            return tuple(v for v in values if v is not None)
        case TCall(function=name, span=span):
            fn = _MATH.get(name)
            if fn is None:
                return None  # geometric constructors are not constant-folded
            args: list[Real] = []
            for _, bound in expr.arguments:
                for item in bound if isinstance(bound, tuple) else (bound,):
                    arg = _eval(item, lookup, memo)
                    if not isinstance(arg, Fraction | float) or isinstance(arg, bool):
                        return None
                    args.append(arg)
            return fn(args, span)


def _real(v: Value | None) -> bool:
    return isinstance(v, Fraction | float) and not isinstance(v, bool)


def _arith(op: str, a: Real, b: Real, span: SourceSpan) -> Real:
    if op == "+":
        return a + b
    if op == "-":
        return a - b
    if op == "*":
        return a * b
    if op == "/":
        if b == 0:
            raise EvalError("E_DIVISION_BY_ZERO", "division by zero", span)
        return a / b
    assert op == "^"
    return power(a, b, span)


def power(a: Real, b: Real, span: SourceSpan) -> Real:
    if a == 0 and b < 0:
        raise EvalError("E_DIVISION_BY_ZERO", "zero raised to a negative power", span)
    if isinstance(a, Fraction) and isinstance(b, Fraction) and b.denominator == 1:
        size = max(a.numerator.bit_length(), a.denominator.bit_length(), 1)
        if abs(b.numerator) * size <= MAX_EXACT_POWER_BITS:
            return Fraction(a) ** int(b)
    if float(b).is_integer() and abs(float(b)) <= 64:
        return float(a) ** int(b)
    if a < 0:
        raise EvalError("E_MATH_DOMAIN", "negative base raised to a non-integer power", span)
    return math.pow(float(a), float(b))


def compare(op: str, a: Value, b: Value) -> bool:
    if isinstance(a, tuple | bool | str) or isinstance(b, tuple | bool | str):
        if op == "==":
            return a == b
        if op == "!=":
            return a != b
        return False  # pragma: no cover - rejected by the type checker
    assert isinstance(a, Fraction | float)
    assert isinstance(b, Fraction | float)
    exact = isinstance(a, Fraction) and isinstance(b, Fraction)
    close = a == b if exact else math.isclose(a, b, rel_tol=REL_TOL)
    match op:
        case "==":
            return close
        case "!=":
            return not close
        case "<":
            return a < b and not close
        case "<=":
            return a <= b or close
        case ">":
            return a > b and not close
        case ">=":
            return a >= b or close
    raise AssertionError(op)  # pragma: no cover


def _sqrt(args: list[Real], span: SourceSpan) -> Real:
    (x,) = args
    if x < 0:
        raise EvalError("E_MATH_DOMAIN", "square root of a negative value", span)
    if isinstance(x, Fraction):
        num, den = math.isqrt(x.numerator), math.isqrt(x.denominator)
        if num * num == x.numerator and den * den == x.denominator:
            return Fraction(num, den)
    return math.sqrt(x)


def _tan(args: list[Real], span: SourceSpan) -> Real:
    (x,) = args
    if math.isclose(math.cos(x), 0.0, abs_tol=1e-15):
        raise EvalError("E_MATH_DOMAIN", "tangent is undefined at this angle", span)
    return math.tan(x)


def _arc(fn: Callable[[float], float], name: str) -> Callable[[list[Real], SourceSpan], Real]:
    def apply(args: list[Real], span: SourceSpan) -> Real:
        (x,) = args
        if not -1.0 - 1e-12 <= x <= 1.0 + 1e-12:
            raise EvalError("E_MATH_DOMAIN", f"{name} is undefined outside [-1, 1]", span)
        return fn(min(1.0, max(-1.0, float(x))))

    return apply


def _min(args: list[Real], span: SourceSpan) -> Real:
    return min(args)


def _max(args: list[Real], span: SourceSpan) -> Real:
    return max(args)


def _abs(args: list[Real], span: SourceSpan) -> Real:
    x = args[0]
    return -x if x < 0 else x


def _mod(args: list[Real], span: SourceSpan) -> Real:
    a, b = args
    if b == 0:
        raise EvalError("E_DIVISION_BY_ZERO", "modulo by zero", span)
    return a % b


def _round(args: list[Real], span: SourceSpan) -> Real:
    x = float(args[0])
    return Fraction(math.floor(abs(x) + 0.5) * (1 if x >= 0 else -1))


_MATH: Mapping[str, Callable[[list[Real], SourceSpan], Real]] = {
    "min": _min,
    "max": _max,
    "abs": _abs,
    "sqrt": _sqrt,
    "sin": lambda a, _: math.sin(a[0]),
    "cos": lambda a, _: math.cos(a[0]),
    "tan": _tan,
    "asin": _arc(math.asin, "arc sine"),
    "acos": _arc(math.acos, "arc cosine"),
    "atan2": lambda a, _: math.atan2(a[0], a[1]),
    "mod": _mod,
    "floor": lambda a, _: Fraction(math.floor(a[0])),
    "ceil": lambda a, _: Fraction(math.ceil(a[0])),
    "round": _round,
}


def program_lookup(
    definitions: Mapping[str, object], assignment: Mapping[str, Value]
) -> Callable[[str], Value | None]:
    """Resolve parameters and lets of a program, and unknowns from ``assignment``.

    ``definitions`` is :attr:`TypedProgram.definitions`; results are cached.
    """
    cache: dict[str, Value | None] = {}

    def lookup(name: str) -> Value | None:
        if name in assignment:
            return assignment[name]
        if name not in cache:
            cache[name] = None  # breaks (already rejected) cycles
            definition = definitions.get(name)
            value = getattr(definition, "value", None)
            cache[name] = evaluate_with(value, lookup) if value is not None else None
        return cache[name]

    return lookup
