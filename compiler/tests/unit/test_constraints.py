"""Milestone 3: Constraint IR, Z3 and SymPy solvers, statuses and provenance."""

from __future__ import annotations

from fractions import Fraction
from pathlib import Path

import pytest

from ptahcad.api import check_file, check_source, display, solve
from ptahcad.constraints import Lin, Problem, Relation, Status
from ptahcad.constraints.linear import DimensionMismatchError
from ptahcad.constraints.program import ItemKind, Linearizer, NonLinearError, build_constraint_ir
from ptahcad.constraints.solve import SolveReport, solve_program
from ptahcad.constraints.z3_backend import solve as z3_solve
from ptahcad.units import ANGLE, DIMENSIONLESS, LENGTH, MASS

EXAMPLES = Path(__file__).resolve().parents[2] / "examples"


def run(source: str) -> SolveReport:
    result = check_source(source, "t.ptah")
    assert result.ok, result.render()
    return solve(result)


def mm(x: int | str) -> Fraction:
    return Fraction(x) / 1000


# ---- case 2 of the brief --------------------------------------------------------


def test_case_2_width_is_41_mm_with_its_provenance() -> None:
    report = solve(check_file(EXAMPLES / "plate_min_width.ptah"))
    assert report.ok
    assert report.status is Status.OPTIMAL
    assert report.solver == "z3"
    assert report.values == {"width": Fraction(41, 1000)}
    reasons = report.explanation["width"]
    assert reasons[0] == "objective: minimize (line 17): minimize width"
    assert reasons[1].startswith("active: require minimum_margin (line 16)")
    assert "edge_margin >= margin" in reasons[1]


# ---- Z3, linear -------------------------------------------------------------------


def test_two_unknowns_linear_optimum() -> None:
    report = run(
        "unknown x: Length in [0mm, 100mm]\nunknown y: Length in [0mm, 100mm]\n"
        "require x + y == 50mm\nrequire x >= 2 * y\nminimize x"
    )
    assert report.status is Status.OPTIMAL
    assert report.values == {"x": Fraction(1, 30), "y": Fraction(1, 60)}


def test_conflict_cites_every_constraint_involved() -> None:
    report = run(
        "unknown x: Length in [0mm, 10mm]\nrequire big: x >= 20mm\nrequire other: x >= 1mm\n"
    )
    assert report.status is Status.INFEASIBLE
    (d,) = report.diagnostics
    assert d.code == "E_UNSAT_CONSTRAINTS"
    assert "require big (line 2)" in d.message
    assert "domain" in d.message
    assert "other" not in d.message  # minimal conflict only
    assert d.span is not None
    assert d.span.line == 2
    assert [r.span.line for r in d.related] == [1]
    assert set(d.subjects) == {"main:require:big", "x:domain:upper"}


def test_underconstrained_is_an_error_with_the_range() -> None:
    report = run("unknown x: Length in [0mm, 10mm]\nrequire x >= 2mm")
    assert report.status is Status.UNDERCONSTRAINED
    (d,) = report.diagnostics
    assert d.code == "E_UNDERCONSTRAINED"
    assert "x in [0.002, 0.01]" in d.message
    assert report.values == {}


def test_unbounded_and_not_attained() -> None:
    assert run("unknown x: Length\nminimize x").status is Status.UNBOUNDED
    report = run("unknown x: Length in [0mm, 10mm]\nrequire x > 2mm\nminimize x")
    assert report.status is Status.NOT_ATTAINED
    assert [d.code for d in report.diagnostics] == ["E_OPTIMUM_NOT_ATTAINED"]


def test_maximize_and_lexicographic_objectives() -> None:
    report = run(
        "unknown x: Length in [0mm, 10mm]\nunknown y: Length in [0mm, 10mm]\n"
        "require x + y <= 12mm\nmaximize x\nminimize y"
    )
    assert report.values == {"x": mm(10), "y": mm(0)}


def test_preferences_are_weighted() -> None:
    report = run("unknown x: Length in [0mm, 10mm]\nprefer x >= 4mm weight 2\nprefer x <= 3mm")
    assert report.status is Status.OPTIMAL
    assert report.values == {"x": mm(4)}
    flipped = run("unknown x: Length in [0mm, 10mm]\nprefer x >= 4mm\nprefer x <= 3mm weight 2")
    assert flipped.values == {"x": mm(3)}


def test_equality_preference() -> None:
    report = run("unknown x: Length in [0mm, 10mm]\nprefer x == 7mm\nminimize x")
    assert report.values == {"x": mm(7)}


def test_chained_comparisons_and_bool_lets() -> None:
    report = run(
        "unknown x: Length in [0mm, 100mm]\nlet fits = 5mm <= x <= 8mm\nrequire fits\nmaximize x"
    )
    assert report.values == {"x": mm(8)}
    result = check_source(
        "unknown x: Length in [0mm, 100mm]\nrequire r: 5mm <= x <= 8mm\nmaximize x", "t.ptah"
    )
    assert result.typed is not None
    ids = [i.id for i in build_constraint_ir(result.typed).items]
    assert "main:require:r#0" in ids
    assert "main:require:r#1" in ids


def test_not_equal_is_supported_by_z3() -> None:
    report = run("unknown x: Length in [0mm, 10mm]\nrequire x != 0mm\nrequire x <= 0mm\nminimize x")
    assert report.status is Status.INFEASIBLE


def test_angles_and_lets_with_unknowns() -> None:
    report = run(
        "param half: Length = 10mm\nunknown a: Angle in [0deg, 90deg]\n"
        "unknown w: Length in [0mm, 1m]\nlet total = 2 * w + half\nrequire total >= 50mm\n"
        "require a >= 30deg\nminimize w\nminimize a"
    )
    assert report.status is Status.OPTIMAL
    assert report.values["w"] == mm(20)
    assert float(report.values["a"]) == pytest.approx(0.5235987755982988)


def test_no_unknowns_gives_an_empty_report() -> None:
    report = run("param p: Length = 1mm")
    assert report.status is None
    assert report.ok
    assert report.to_json()["values_si"] == {}


# ---- SymPy, one unknown --------------------------------------------------------------


@pytest.mark.parametrize(
    ("source", "status", "value"),
    [
        ("require x^2 >= 16mm^2\nminimize x", Status.OPTIMAL, Fraction(1, 250)),
        ("require x^2 >= 16mm^2\nmaximize x", Status.OPTIMAL, Fraction(1, 100)),
        ("require x^2 > 16mm^2\nminimize x", Status.NOT_ATTAINED, None),
        ("require x^2 >= 16mm^2\nrequire x^2 <= 4mm^2", Status.INFEASIBLE, None),
        ("require x^2 >= 4mm^2", Status.UNDERCONSTRAINED, None),
        ("require x^2 == 25mm^2", Status.OPTIMAL, Fraction(1, 200)),
        ("minimize (x - 3mm)^2", Status.OPTIMAL, Fraction(3, 1000)),
    ],
)
def test_single_unknown_polynomial(source: str, status: Status, value: Fraction | None) -> None:
    report = run(f"unknown x: Length in [1mm, 10mm]\n{source}")
    assert report.status is status, report.diagnostics
    assert report.solver == "sympy"
    if value is not None:
        assert report.values == {"x": value}


def test_irrational_solution_is_a_float() -> None:
    report = run("unknown x: Length in [0mm, 10mm]\nrequire x^2 == 2mm^2")
    assert report.status is Status.OPTIMAL
    assert isinstance(report.values["x"], float)
    assert report.values["x"] == pytest.approx(0.001414213562373095)


def test_unbounded_polynomial() -> None:
    report = run("unknown x: Length\nrequire x^2 >= 1mm^2\nminimize x^3 / 1mm")
    assert report.status is Status.UNBOUNDED


def test_unsupported_problems_are_never_approximated() -> None:
    report = run(
        "unknown x: Length in [0mm, 10mm]\nunknown y: Length in [0mm, 10mm]\n"
        "require x * y >= 4mm^2\nminimize x"
    )
    assert report.status is None
    (d,) = report.diagnostics
    assert d.code == "E_SOLVER_UNSUPPORTED"
    assert "z3: product of two unknown quantities" in d.message
    assert "sympy: 2 unknowns" in d.message
    pref = run("unknown x: Length in [1mm, 10mm]\nprefer x^2 >= 4mm^2")
    assert "preferences" in pref.diagnostics[0].message


def test_errors_in_the_program_are_passed_through() -> None:
    result = check_source("unknown x: Length in [0mm, 1mm]\nrequire x >= 1deg", "t.ptah")
    report = solve(result)
    assert not report.ok
    assert report.status is None


# ---- building blocks --------------------------------------------------------------------


def test_lin_algebra_and_dimensions() -> None:
    x = Lin.var("x", LENGTH)
    two = Lin.const(2)
    assert (x + x).terms == {"x": 2}
    assert (x - x).terms == {}
    assert (x * 3).evaluate({"x": Fraction(1)}) == 3
    assert (x / 2).terms == {"x": Fraction(1, 2)}
    assert (x * 0).is_constant
    assert x.render() == "x"
    assert (2 * x + Lin.const(1, LENGTH)).render() == "2*x + 1"
    assert Lin.const(0.1).constant == Fraction(1, 10)
    with pytest.raises(DimensionMismatchError):
        _ = x + two
    p = Problem("t")
    v = p.unknown("v", MASS)
    with pytest.raises(ValueError, match="twice"):
        p.unknown("v", MASS)
    with pytest.raises(DimensionMismatchError):
        p.require("bad", v, ">=", x, "")
    with pytest.raises(ValueError, match="undeclared"):
        p.require("bad", x, ">=", Lin.const(0, LENGTH), "")
    p.require("ok", v, Relation.GE, Lin.const(1, MASS), "")
    with pytest.raises(ValueError, match="twice"):
        p.require("ok", v, ">=", Lin.const(1, MASS), "")
    with pytest.raises(KeyError):
        p.constraint("missing")
    assert p.constraint("ok").satisfied({"v": Fraction(2)})


def test_z3_backend_directly() -> None:
    p = Problem("t")
    x = p.unknown("x", DIMENSIONLESS)
    p.require("lo", x, ">=", Lin.const(1), "")
    p.require("hi", x, "<", Lin.const(3), "")
    p.minimize("x", x)
    sol = z3_solve(p)
    assert sol.status is Status.OPTIMAL
    assert sol.values == {"x": Fraction(1)}
    assert sol.active == ("lo",)
    assert all(c.satisfied(sol.values) for c in p.constraints)


def test_linearizer_rejects_non_linear_terms() -> None:
    result = check_source(
        "unknown x: Length in [1mm, 2mm]\nlet a = x / x\nlet b = 1mm^3 / (x * x)\nlet c = abs(x)\n"
        "require x >= 1mm",
        "t.ptah",
    )
    assert result.typed is not None
    lin = Linearizer(result.typed)
    for let in result.typed.lets:
        with pytest.raises(NonLinearError):
            lin.lin(let.value)


def test_constraint_ir_items() -> None:
    result = check_source(
        "unknown x: Length in [0mm, 1m]\nprefer p: x >= 1mm weight 3\nassert 1 < 2\n"
        "require 1mm < 2mm\nmaximize x",
        "t.ptah",
    )
    assert result.typed is not None
    cir = build_constraint_ir(result.typed)
    kinds = [(i.id, i.kind) for i in cir.items]
    assert kinds == [
        ("x:domain:lower", ItemKind.HARD),
        ("x:domain:upper", ItemKind.HARD),
        ("main:prefer:p", ItemKind.SOFT),
        ("main:maximize:0", ItemKind.OBJECTIVE),
    ]
    assert cir.item("main:prefer:p").weight == 3
    assert cir.item("main:maximize:0").negate
    with pytest.raises(KeyError):
        cir.item("nope")


def test_display_units() -> None:
    assert display(Fraction(41, 1000), LENGTH) == "41 mm"
    assert display(0.5235987755982988, ANGLE) == "30 deg"
    assert display(Fraction(2), MASS) == "2 (SI, M)"
    assert display(Fraction(3), DIMENSIONLESS) == "3"


def test_solve_program_directly_matches_the_api() -> None:
    result = check_file(EXAMPLES / "plate_min_width.ptah")
    assert result.typed is not None
    assert solve_program(result.typed).values == solve(result).values
