"""Property-based tests (Hypothesis)."""

from fractions import Fraction

from hypothesis import given, settings
from hypothesis import strategies as st

from ptahcad.api import check_source
from ptahcad.semantic.evaluate import evaluate
from ptahcad.syntax.parser import parse
from ptahcad.units import UNIT_ATOMS, Dimension, parse_unit

# The time that an example takes says how busy the machine is, not whether the compiler is right.
settings.register_profile("any_machine", deadline=None)
settings.load_profile("any_machine")

# ---- arithmetic: the parser + evaluator agree with exact Python arithmetic --

_ints = st.integers(min_value=-50, max_value=50).map(str)


def _expr(children: st.SearchStrategy[str]) -> st.SearchStrategy[str]:
    return st.tuples(children, st.sampled_from(["+", "-", "*"]), children).map(
        lambda t: f"({t[0]} {t[1]} {t[2]})"
    ) | children.map(lambda c: f"-{c}")


expressions = st.recursive(_ints, _expr, max_leaves=12)


@given(expressions)
def test_constant_folding_matches_python(source: str) -> None:
    result = check_source(f"let x = {source}")
    assert result.ok, result.render()
    assert result.typed is not None
    value = evaluate(result.typed.lets[0].value, lambda _: None)
    expected = eval(source.replace("-", "- "), {"__builtins__": {}})
    assert value == Fraction(expected)


@given(expressions)
def test_whitespace_and_parentheses_do_not_change_meaning(source: str) -> None:
    a = check_source(f"let x = {source}")
    b = check_source(f"let x = ( {source} )\n")
    assert a.typed is not None
    assert b.typed is not None
    lookup = lambda _: None  # noqa: E731
    assert evaluate(a.typed.lets[0].value, lookup) == evaluate(b.typed.lets[0].value, lookup)


# ---- robustness: arbitrary input never crashes the compiler ---------------

_alphabet = st.sampled_from(
    [
        *"abcxyz019_ .,;:()[]{}+-*/^<>=!\n\t#@\"'µ",
        *["let ", "param ", "unknown ", "require ", "part ", "geometry", " mm", "deg", "in ["],
    ]
)


@settings(max_examples=300)
@given(st.lists(_alphabet, max_size=40).map("".join))
def test_arbitrary_text_yields_diagnostics_not_exceptions(source: str) -> None:
    result = check_source(source)
    if not result.ok:
        assert all(d.code.startswith(("E_", "W_")) for d in result.diagnostics)
        assert all(d.span is None or 0 <= d.span.start <= len(source) for d in result.diagnostics)


@given(st.text(max_size=60))
def test_unicode_text_never_crashes(source: str) -> None:
    check_source(source)


# ---- units --------------------------------------------------------------------

_atoms = st.sampled_from(sorted(UNIT_ATOMS))


@given(_atoms, _atoms, st.integers(min_value=-3, max_value=3).filter(lambda n: n != 0))
def test_compound_units_compose(num: str, den: str, power: int) -> None:
    unit = parse_unit(f"{num}^{power}/{den}")
    expected = UNIT_ATOMS[num].dimension ** Fraction(power) / UNIT_ATOMS[den].dimension
    assert unit.dimension == expected


_dims = st.builds(
    Dimension.of,
    *(st.integers(min_value=-3, max_value=3) for _ in range(4)),
)


@given(_dims, _dims, _dims)
def test_dimension_group_laws(a: Dimension, b: Dimension, c: Dimension) -> None:
    assert (a * b) * c == a * (b * c)
    assert a * b == b * a
    assert (a / a).is_dimensionless
    assert a ** Fraction(2) == a * a


@given(_atoms, st.integers(min_value=1, max_value=10_000))
def test_quantity_literal_round_trip(unit: str, magnitude: int) -> None:
    result = parse(f"let x = {magnitude}{unit}")
    assert result.program is not None
