"""Exact symbolic view of typed expressions, using SymPy (optional extra).

Every quantity is converted to canonical SI with exact rationals, and degrees
become exact multiples of ``sympy.pi``. Unknowns become real SymPy symbols
named by their qualified name. This is the bridge the constraint solver
adapters (milestone 3) will consume; it does not solve anything itself.
"""

from __future__ import annotations

from typing import Any

from ptahcad.semantic.typed import (
    SymbolKind,
    TBinary,
    TBool,
    TCall,
    TCompare,
    TExpr,
    TLet,
    TLiteral,
    TParameter,
    TRef,
    TTuple,
    TUnary,
    TypedProgram,
)


class SymbolicUnsupportedError(ValueError):
    """The expression has no symbolic counterpart (e.g. geometry)."""


def _sympy() -> Any:
    try:
        import sympy  # noqa: PLC0415 - optional extra, imported on first use
    except ImportError as exc:  # pragma: no cover - exercised only without the extra
        raise SymbolicUnsupportedError(
            "SymPy is not installed; install the 'symbolic' extra"
        ) from exc
    return sympy


def to_sympy(expr: TExpr, program: TypedProgram, *, inline: bool = True) -> Any:
    """Convert ``expr`` to SymPy. With ``inline``, params and lets are substituted."""
    sp = _sympy()
    return _convert(expr, program, inline, sp)


def _convert(expr: TExpr, program: TypedProgram, inline: bool, sp: Any) -> Any:
    match expr:
        case TLiteral(magnitude=m, unit=unit):
            if unit is None:
                return sp.Rational(m.numerator, m.denominator)
            r = m * unit.scale.rational
            return sp.Rational(r.numerator, r.denominator) * sp.pi**unit.scale.pi_power
        case TBool(value=v):
            return sp.true if v else sp.false
        case TRef(symbol=sym):
            if sym.kind is SymbolKind.UNKNOWN:
                return sp.Symbol(sym.qualified, real=True)
            if sym.kind is SymbolKind.BUILTIN_CONSTANT:
                if sym.name == "pi":
                    return sp.pi
                raise SymbolicUnsupportedError(f"vector constant '{sym.name}'")
            if sym.kind in (SymbolKind.PARAMETER, SymbolKind.LET):
                if not inline:
                    return sp.Symbol(sym.qualified, real=True)
                definition = program.definitions[sym.qualified]
                assert isinstance(definition, TParameter | TLet)
                return _convert(definition.value, program, inline, sp)
            raise SymbolicUnsupportedError(f"'{sym.name}' is a {sym.kind.value}")
        case TUnary(op=op, operand=operand):
            value = _convert(operand, program, inline, sp)
            return -value if op == "-" else value
        case TBinary(op=op, left=left, right=right):
            a = _convert(left, program, inline, sp)
            b = _convert(right, program, inline, sp)
            return {
                "+": lambda: a + b,
                "-": lambda: a - b,
                "*": lambda: a * b,
                "/": lambda: a / b,
                "^": lambda: a**b,
            }[op]()
        case TCompare(operands=operands, ops=ops):
            values = [_convert(o, program, inline, sp) for o in operands]
            relations = [_relation(sp, op, values[i], values[i + 1]) for i, op in enumerate(ops)]
            return relations[0] if len(relations) == 1 else sp.And(*relations)
        case TCall(function=name):
            fn = _FUNCTIONS.get(name)
            if fn is None:
                raise SymbolicUnsupportedError(f"'{name}' is not a numeric function")
            args = []
            for _, value in expr.arguments:
                for item in value if isinstance(value, tuple) else (value,):
                    args.append(_convert(item, program, inline, sp))
            return getattr(sp, fn)(*args)
        case TTuple(items=items):
            return sp.Tuple(*(_convert(i, program, inline, sp) for i in items))
    raise SymbolicUnsupportedError(type(expr).__name__)


_FUNCTIONS = {
    "min": "Min",
    "max": "Max",
    "abs": "Abs",
    "sqrt": "sqrt",
    "sin": "sin",
    "cos": "cos",
    "tan": "tan",
    "asin": "asin",
    "acos": "acos",
    "atan2": "atan2",
}


def _relation(sp: Any, op: str, a: Any, b: Any) -> Any:
    return {
        "<": sp.Lt,
        "<=": sp.Le,
        ">": sp.Gt,
        ">=": sp.Ge,
        "==": sp.Eq,
        "!=": sp.Ne,
    }[op](a, b, evaluate=False)
