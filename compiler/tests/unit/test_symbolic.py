from pathlib import Path

import pytest
import sympy as sp

from ptahcad.semantic.typed import TCompare
from ptahcad.symbolic import SymbolicUnsupportedError, to_sympy
from tests.support import compile_ok

EXAMPLES = Path(__file__).resolve().parents[2] / "examples"


def _constraint(source: str, index: int = 0) -> tuple[object, object]:
    result = compile_ok(source)
    assert result.typed is not None
    return to_sympy(result.typed.all_constraints()[index].expr, result.typed), result.typed


def test_quantities_are_exact_si() -> None:
    expr, _ = _constraint("unknown w: Length in [1mm, 1m]\nrequire w >= 30mm + 3mm + 2 * 4mm")
    w = sp.Symbol("w", real=True)
    assert expr == sp.Ge(w, sp.Rational(41, 1000))


def test_degrees_are_exact_multiples_of_pi() -> None:
    expr, _ = _constraint("unknown a: Angle in [0deg, 90deg]\nrequire a <= 45deg")
    assert expr == sp.Le(sp.Symbol("a", real=True), sp.pi / 4)


def test_parameters_are_inlined_or_kept_symbolic() -> None:
    source = "param t: Length = 2mm\nunknown w: Length in [1mm, 9mm]\nrequire w >= 2 * t"
    result = compile_ok(source)
    assert result.typed is not None
    expr = result.typed.constraints[0].expr
    w, t = sp.Symbol("w", real=True), sp.Symbol("t", real=True)
    assert to_sympy(expr, result.typed) == sp.Ge(w, sp.Rational(1, 250))
    assert to_sympy(expr, result.typed, inline=False) == sp.Ge(w, 2 * t)


def test_chains_become_conjunctions() -> None:
    expr, _ = _constraint("unknown w: Length in [1mm, 9mm]\nrequire 2mm <= w <= 5mm")
    w = sp.Symbol("w", real=True)
    assert expr == sp.And(sp.Le(sp.Rational(1, 500), w), sp.Le(w, sp.Rational(1, 200)))


def test_functions() -> None:
    expr, _ = _constraint(
        "unknown w: Length in [1mm, 9mm]\nrequire sqrt(w * w) + max(w, 1mm) - abs(-w) > 0mm"
    )
    assert isinstance(expr, sp.core.relational.Relational)


def test_geometry_is_not_symbolic() -> None:
    result = compile_ok("part p { geometry = sphere(1mm) }")
    assert result.typed is not None
    geometry = result.typed.parts[0].geometry
    assert geometry is not None
    with pytest.raises(SymbolicUnsupportedError, match="sphere"):
        to_sympy(geometry, result.typed)


def test_case_2_minimum_width_is_41mm() -> None:
    """Brief §18 case 2, solved here with SymPy directly (solver dispatch is milestone 3)."""
    result = compile_ok(EXAMPLES.joinpath("plate_min_width.ptah").read_text(encoding="utf-8"))
    assert result.typed is not None
    (require, _minimize) = result.typed.constraints
    assert isinstance(require.expr, TCompare)
    relation = to_sympy(require.expr, result.typed)
    w = sp.Symbol("width", real=True)
    solution = sp.solve_univariate_inequality(relation, w, relational=False)
    assert solution.inf == sp.Rational(41, 1000)
    assert require.id == "examples.plate_min_width:require:minimum_margin"
