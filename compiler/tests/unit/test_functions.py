"""Functions, compile-time lists, records and libraries (ADR-022)."""

from __future__ import annotations

from fractions import Fraction

import pytest

from ptahcad.semantic import evaluate as ev
from ptahcad.semantic.types import ListType, ProfileType, RecordType
from tests.support import codes, compile_ok, only_error


def values(source: str) -> dict[str, ev.Value | None]:
    result = compile_ok(source)
    assert result.typed is not None
    look = ev.program_lookup(result.typed.definitions, {})
    return {let.symbol.name: look(let.symbol.qualified) for let in result.typed.lets}


def test_functions_expand_where_called() -> None:
    v = values(
        """
        fn sq(x: Length) = x * x
        fn hyp(a: Length, b: Length = 4mm) -> Length { let s = sq(a) + sq(b)  return sqrt(s) }
        let h = hyp(3mm)
        let named = hyp(b = 12mm, a = 5mm)
        """
    )
    assert v["h"] == Fraction(5, 1000)
    assert v["named"] == Fraction(13, 1000)


def test_untyped_parameters_take_any_value() -> None:
    v = values("fn first(xs) = xs[0]\nlet a = first([2mm, 3mm])\nlet b = first([true])")
    assert v == {"a": Fraction(2, 1000), "b": True}


def test_comprehensions_ranges_and_list_builtins() -> None:
    v = values(
        """
        let evens = [i for i in range(10) if mod(i, 2) == 0]
        let squares = [i * i for i in range(2, 5)]
        let n = len(concat(evens, squares))
        let flat = flatten([[1, 2], [3]])
        let back = reverse([1, 2, 3])
        let total = sum([1mm, 2mm, 3mm])
        let last = squares[-1]
        let rounded = [floor(2.5), ceil(2.5), round(2.5), round(-2.5)]
        """
    )
    assert v["evens"] == (0, 2, 4, 6, 8)
    assert v["squares"] == (4, 9, 16)
    assert v["n"] == 8
    assert v["flat"] == (1, 2, 3)
    assert v["back"] == (3, 2, 1)
    assert v["total"] == Fraction(6, 1000)
    assert v["last"] == 16
    assert v["rounded"] == (2, 3, 3, -3)


def test_lists_of_lists_join_their_lengths() -> None:
    result = compile_ok("let a = [[1, 2], [3]]")
    assert result.typed is not None
    (a,) = result.typed.lets
    assert isinstance(a.type, ListType)
    assert str(a.type) == "List[List[Scalar]; 2]"


def test_conditionals_and_logic_are_resolved_at_compile_time() -> None:
    v = values(
        """
        param n: Scalar = 3
        let parity = if mod(n, 2) == 0 then 0mm else 1mm
        let both = n > 1 and not (n > 5) or false
        """
    )
    assert v == {"parity": Fraction(1, 1000), "both": True}


def test_records_and_type_aliases() -> None:
    result = compile_ok(
        """
        type Pair = (Length, Length)
        fn split(p: Pair) = {low = p[0], high = p[1], both = [p[0], p[1]]}
        let r = split((1mm, 2mm))
        let high = r.high
        """
    )
    assert result.typed is not None
    r = next(let for let in result.typed.lets if let.symbol.name == "r")
    assert isinstance(r.type, RecordType)
    assert [n for n, _ in r.type.fields] == ["low", "high", "both"]
    assert values("fn f() = {a = 1}\nlet x = f().a") == {"x": 1}


def test_profiles_are_values() -> None:
    result = compile_ok(
        """
        let tri = polygon([(0mm, 0mm), (10mm, 0mm), (0mm, 10mm)])
        part plate { geometry = extrude(tri, 2mm) }
        part disc { geometry = place(extrude(circle(3mm), 1mm), (0mm, 0mm, 5mm), Y, Z) }
        part slab { geometry = union([extrude(rect(4mm, 2mm), 1mm)]) }
        """
    )
    assert result.typed is not None
    assert isinstance(result.typed.lets[0].type, ProfileType)


def test_libraries_are_imported_by_name() -> None:
    v = values("import laser.joints as j\nlet n = j.finger_count(100mm, 10mm, 3mm)")
    assert v == {"n": 9}


@pytest.mark.parametrize(
    ("source", "code"),
    [
        ("fn f(x: Length) = g(x)\nfn g(x: Length) = f(x)\nlet a = f(1mm)", "E_RECURSION"),
        ("unknown u: Length\nlet a = if u > 0mm then 1 else 2", "E_NOT_CONSTANT"),
        ("let a = [1, 2][2]", "E_INDEX_RANGE"),
        ("let a = [1, 2][0.5]", "E_NOT_INTEGER"),
        ("let a = range(1mm)", "E_TYPE_MISMATCH"),
        ("let a = range(1, 2, 3)", "E_ARITY"),
        ("let a = sum([])", "E_ARITY"),
        ("import nowhere.lib", "E_UNKNOWN_LIBRARY"),
        ("fn f(x: Length) = x\nlet a = f(1mm, 2mm)", "E_ARITY"),
        ("fn f(x: Length) = x\nlet a = f()", "E_MISSING_ARGUMENT"),
        ("fn f(x: Length) = x\nlet a = f(y = 1mm)", "E_UNKNOWN_ARGUMENT"),
        ("fn f(x: Length) = x\nlet a = f(1s)", "E_TYPE_MISMATCH"),
        ("fn f(x: Length) -> Angle = x\nlet a = f(1mm)", "E_TYPE_MISMATCH"),
        ("param p: Length = 1mm\nfn f() = p\nlet a = f()", "E_UNDEFINED_NAME"),
        ("let r = {a = 1}\nlet b = r.b", "E_UNDEFINED_NAME"),
        ("let r = {a = 1, a = 2}", "E_DUPLICATE_NAME"),
        ("let a = [i for i in [1, 2] if 3]", "E_TYPE_MISMATCH"),
        ("let a = 1 and true", "E_TYPE_MISMATCH"),
        ("fn f(x: Wat) = x\nlet a = f(1)", "E_UNKNOWN_TYPE"),
        ("import laser.joints as j\nlet a = j.nothing(1)", "E_UNDEFINED_NAME"),
    ],
)
def test_errors(source: str, code: str) -> None:
    assert code in codes(source)


def test_expansion_is_bounded() -> None:
    source = "fn f(n: Scalar) = [i for i in range(n)]\nlet a = [len(f(1000)) for i in range(1000)]"
    assert only_error(source).code == "E_LIMIT_EXPANSION"


def test_degenerate_polygon_is_reported_when_built() -> None:
    from ptahcad.api import check_source  # noqa: PLC0415
    from ptahcad.geometry.lower import lower_part  # noqa: PLC0415

    result = check_source(
        "part p { geometry = extrude(polygon([(0mm, 0mm), (1mm, 0mm), (2mm, 0mm)]), 1mm) }",
        "test.ptah",
    )
    assert result.typed is not None
    lowered = lower_part(result.typed, result.typed.parts[0], {}, {})
    assert [d.code for d in lowered.diagnostics] == ["E_GEOM_DEGENERATE"]
