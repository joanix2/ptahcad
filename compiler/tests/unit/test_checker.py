from fractions import Fraction

import pytest

from ptahcad.semantic.typed import SymbolKind, TCall, TLiteral, TRef
from ptahcad.semantic.types import BOOL, SOLID, QuantityType
from ptahcad.syntax.ast import ConstraintKind
from ptahcad.units import ANGLE, AREA, DIMENSIONLESS, LENGTH, Dimension
from tests.support import codes, compile_ok, errors, only_error

# ---- name resolution --------------------------------------------------------


def test_declarations_are_order_independent() -> None:
    result = compile_ok("let a = b + 1mm\nparam b: Length = 2mm")
    assert result.typed is not None
    (let,) = result.typed.lets
    assert let.type == QuantityType(LENGTH)


def test_undefined_name_with_suggestion() -> None:
    d = only_error("param width: Length = 1mm\nlet a = widht")
    assert d.code == "E_UNDEFINED_NAME"
    assert d.hint == "did you mean 'width'?"
    assert d.span is not None
    assert (d.span.line, d.span.column) == (2, 9)


def test_part_locals_are_not_visible_outside() -> None:
    d = only_error("part p { let inner = box(1mm, 1mm, 1mm)\n geometry = inner }\nlet a = inner")
    assert d.code == "E_UNDEFINED_NAME"
    assert d.hint == "'inner' is local to part 'p'"


def test_duplicate_names() -> None:
    d = only_error("let a = 1\nlet a = 2")
    assert d.code == "E_DUPLICATE_NAME"
    assert d.related[0].span.line == 1


def test_part_local_may_not_shadow_module_name() -> None:
    d = only_error("let s = box(1mm, 1mm, 1mm)\npart p { let s = 2\n geometry = box(1mm,1mm,1mm) }")
    assert d.code == "E_DUPLICATE_NAME"
    assert "shadows" in d.message


def test_two_parts_may_reuse_local_names() -> None:
    compile_ok(
        "part a { let b = box(1mm,1mm,1mm)\n geometry = b }\n"
        "part c { let b = sphere(1mm)\n geometry = b }"
    )


@pytest.mark.parametrize("name", ["box", "pi", "Z", "Length", "Bool"])
def test_builtins_cannot_be_redefined(name: str) -> None:
    assert codes(f"let {name} = 1") == ["E_RESERVED_NAME"]


def test_cycles_are_reported_once() -> None:
    found = errors("let a = b\nlet b = c\nlet c = a + 1")
    assert [d.code for d in found] == ["E_CYCLE"]
    assert "a -> b -> c -> a" in found[0].message


def test_self_reference() -> None:
    assert codes("param p: Length = p") == ["E_CYCLE"]


# ---- units and types -------------------------------------------------------


@pytest.mark.parametrize(
    ("expression", "dimension"),
    [
        ("2mm * 3mm", AREA),
        ("6mm^2 / 2mm", LENGTH),
        ("(2mm)^2", AREA),
        ("sqrt(4mm^2)", LENGTH),
        ("sqrt(2mm)", LENGTH ** Fraction(1, 2)),
        ("sin(30deg)", DIMENSIONLESS),
        ("atan2(1mm, 2mm)", ANGLE),
        ("acos(0.5)", ANGLE),
        ("asin(1mm / 2mm)", ANGLE),
        ("10mm / 2mm", DIMENSIONLESS),
        ("max(1mm, 2cm, 3in)", LENGTH),
        ("abs(-2deg)", ANGLE),
        ("-(3mm)", LENGTH),
        ("2 ^ 0.5", DIMENSIONLESS),
        ("1kg / 1m^3", Dimension.of(mass=1, length=-3)),
    ],
)
def test_dimension_inference(expression: str, dimension: Dimension) -> None:
    result = compile_ok(f"let a = {expression}")
    assert result.typed is not None
    assert result.typed.lets[0].type == QuantityType(dimension)


@pytest.mark.parametrize(
    "expression",
    [
        "1mm + 1deg",
        "1mm - 1",
        "1mm < 1kg",
        "min(1mm, 1deg)",
        "atan2(1mm, 1deg)",
        "box(1mm, 1mm, 1deg)",
        "sin(1mm)",
        "acos(1mm)",
        "asin(1deg)",
    ],
)
def test_dimension_mismatches(expression: str) -> None:
    assert codes(f"let a = {expression}") == ["E_DIMENSION_MISMATCH"]


def test_dimension_mismatch_message() -> None:
    d = only_error("param w: Length = 1mm\nparam t: Angle = 2deg\nlet a = w + t")
    assert d.message == "cannot add Length and Angle"


def test_annotation_mismatch() -> None:
    d = only_error("param w: Length = 3deg")
    assert d.code == "E_DIMENSION_MISMATCH"
    assert d.message == "parameter 'w' must be Length, got Angle"


def test_let_annotation_checked() -> None:
    assert codes("let a: Solid = 1mm") == ["E_TYPE_MISMATCH"]
    compile_ok("let a: Area = 2mm * 2mm")


@pytest.mark.parametrize(
    ("source", "code"),
    [
        ("param w: Lenght = 1mm", "E_UNKNOWN_TYPE"),
        ("param w: Solid = 1mm", "E_UNKNOWN_TYPE"),
        ("let a = 3furlong", "E_UNKNOWN_UNIT"),
        ("let a = 2mm ^ 1mm", "E_INVALID_EXPONENT"),
        ("unknown n: Scalar in [1, 2]\nrequire 2mm ^ n > 1mm", "E_INVALID_EXPONENT"),
        ("let a = 1 < 2 > 1", "E_COMPARISON_CHAIN"),
        ("let a = -true", "E_TYPE_MISMATCH"),
        ("let a = true + 1", "E_TYPE_MISMATCH"),
        ("let a = true < false", "E_TYPE_MISMATCH"),
        ("let a = box(1mm,1mm,1mm) == box(1mm,1mm,1mm)", "E_TYPE_MISMATCH"),
        ("let a = [1mm, 1deg]", "E_TYPE_MISMATCH"),
        ("let a = 1\nlet b = a(2)", "E_NOT_CALLABLE"),
        ("let a = sphere()", "E_MISSING_ARGUMENT"),
        ("let a = sphere(1mm, 2mm)", "E_ARGUMENT_COUNT"),
        ("let a = union()", "E_ARGUMENT_COUNT"),
        ("let a = sphere(r = 1mm)", "E_UNKNOWN_ARGUMENT"),
        ("let a = cylinder(radius = 1mm, radius = 2mm, height = 1mm)", "E_DUPLICATE_ARGUMENT"),
        ("let a = cylinder(radius = 1mm, 2mm)", "E_POSITIONAL_AFTER_NAMED"),
        ("let a = translate(sphere(1mm), (1mm, 2mm))", "E_TYPE_MISMATCH"),
        ("let a = rotate(sphere(1mm), 90deg, (1mm, 0mm, 0mm))", "E_TYPE_MISMATCH"),
        ("let a = difference(1mm, sphere(1mm))", "E_TYPE_MISMATCH"),
    ],
)
def test_type_errors(source: str, code: str) -> None:
    assert codes(source) == [code]


def test_unknown_unit_hints() -> None:
    assert only_error("let a = 3mmm").hint == "did you mean 'mm'?"
    assert "2 * x" in (only_error("let a = 2x").hint or "")
    assert "3mm / w" in (only_error("param w: Scalar = 2\nlet a = 3mm/w").hint or "")


def test_error_types_do_not_cascade() -> None:
    assert codes("let a = 1mm + 1deg\nlet b = a * 2\nrequire b > 3mm") == ["E_DIMENSION_MISMATCH"]


def test_named_and_default_arguments_are_bound_in_signature_order() -> None:
    result = compile_ok(
        "let c = rotate(angle = 90deg, shape = cylinder(height = 2mm, radius = 1mm))"
    )
    assert result.typed is not None
    call = result.typed.lets[0].value
    assert isinstance(call, TCall)
    assert [name for name, _ in call.arguments] == ["shape", "angle", "axis"]
    axis = call.argument("axis")
    assert isinstance(axis, TRef)
    assert axis.symbol.name == "Z"
    cylinder = call.argument("shape")
    assert isinstance(cylinder, TCall)
    assert [name for name, _ in cylinder.arguments] == ["radius", "height"]


def test_variadic_arguments() -> None:
    result = compile_ok("let u = union(sphere(1mm), sphere(2mm), sphere(3mm))")
    assert result.typed is not None
    call = result.typed.lets[0].value
    assert isinstance(call, TCall)
    shapes = call.argument("shapes")
    assert isinstance(shapes, tuple)
    assert len(shapes) == 3
    assert call.type == SOLID


def test_quantity_literals_are_converted_to_si() -> None:
    result = compile_ok("let a = 40mm\nlet b = 180deg\nlet c = 2.7g/cm^3")
    assert result.typed is not None
    a, b, c = (let.value for let in result.typed.lets)
    assert isinstance(a, TLiteral)
    assert a.si_value == Fraction(1, 25)
    assert isinstance(b, TLiteral)
    assert b.si_value == pytest.approx(3.141592653589793)
    assert isinstance(c, TLiteral)
    assert c.si_value == 2700


# ---- declarations, constraints and parts ---------------------------------


def test_parameter_must_be_constant() -> None:
    d = only_error("unknown w: Length in [1mm, 2mm]\nparam p: Length = w * 2")
    assert d.code == "E_PARAMETER_NOT_CONSTANT"
    assert "w" in d.message


def test_parameter_domain() -> None:
    d = only_error("param w: Length = 5mm in [10mm, 20mm]")
    assert d.code == "E_PARAMETER_OUT_OF_DOMAIN"
    assert d.message == "parameter 'w' = 5 mm lies outside its domain [10 mm, 20 mm]"
    compile_ok("param w: Length = 10mm in [1cm, 20mm]")


def test_unknown_domains() -> None:
    assert codes("unknown w: Length in [3mm, 2mm]\nminimize w") == ["E_EMPTY_DOMAIN"]
    assert codes("unknown w: Length in [1mm, 2deg]\nminimize w") == ["E_DIMENSION_MISMATCH"]
    assert codes("unknown a: Length in [1mm, 2mm]\nunknown b: Length in [a, 3mm]\nminimize b") == [
        "W_UNUSED_UNKNOWN",
        "E_DOMAIN_NOT_CONSTANT",
    ]
    assert codes("unknown w: Length\nminimize w") == ["W_UNBOUNDED_UNKNOWN"]
    assert codes("unknown w: Length in [1mm, 2mm]") == ["W_UNUSED_UNKNOWN"]


def test_constraints_need_booleans_and_objectives_quantities() -> None:
    assert codes("unknown w: Length in [1mm, 2mm]\nrequire w") == ["E_TYPE_MISMATCH"]
    assert codes("unknown w: Length in [1mm, 2mm]\nminimize w > 1mm") == ["E_TYPE_MISMATCH"]
    assert codes("minimize 3mm") == ["W_CONSTANT_OBJECTIVE"]


def test_constant_requirements_and_assertions() -> None:
    assert codes("param w: Length = 3mm\nrequire w >= 4mm") == ["E_CONSTANT_REQUIREMENT_FALSE"]
    assert codes("param w: Length = 5mm\nrequire w >= 4mm") == ["W_CONSTANT_REQUIREMENT"]
    assert codes("param w: Length = 3mm\nassert w >= 4mm") == ["E_ASSERTION_FAILED"]
    assert codes("param w: Length = 5mm\nassert w >= 4mm") == []
    assert codes("unknown w: Length in [1mm, 9mm]\nassert w >= 4mm") == ["W_ASSERT_NOT_CONSTANT"]
    assert codes("assert 90deg == 0.5 * pi * 1rad") == []


def test_preference_weights() -> None:
    src = "unknown w: Length in [1mm, 9mm]\nprefer w <= 4mm weight {}"
    assert codes(src.format("2")) == []
    assert codes(src.format("0")) == ["E_INVALID_WEIGHT"]
    assert codes(src.format("1mm")) == ["E_INVALID_WEIGHT"]
    assert codes(src.format("w / 1mm")) == ["E_INVALID_WEIGHT"]


def test_constant_evaluation_errors() -> None:
    assert codes("let a = 1mm / 0") == ["E_DIVISION_BY_ZERO"]
    assert codes("let a = sqrt(-4)") == ["E_MATH_DOMAIN"]
    assert codes("let a = (-8) ^ 0.5") == ["E_MATH_DOMAIN"]
    assert codes("let a = acos(1.5)") == ["E_MATH_DOMAIN"]
    assert codes("let a = asin(-2)") == ["E_MATH_DOMAIN"]
    assert codes("let a = acos(-1)\nassert half_turn: a == 180deg") == []


def test_requirement_kinds_are_not_conflated() -> None:
    result = compile_ok(
        "unknown w: Length in [1mm, 9mm]\nrequire w >= 2mm\nprefer w <= 4mm\n"
        "minimize w\nmaximize w\nassert w > 0mm"
    )
    assert result.typed is not None
    kinds = [c.kind for c in result.typed.constraints]
    assert kinds == list(ConstraintKind)


def test_constraint_identifiers_and_provenance() -> None:
    result = compile_ok(
        "module m\nunknown w: Length in [1mm, 9mm]\nrequire w >= 2mm\nrequire named: w >= 3mm\n"
        "require w <= 8mm\npart p { require w >= 1mm\n geometry = box(w, w, w) }"
    )
    assert result.typed is not None
    ids = [c.id for c in result.typed.all_constraints()]
    assert ids == ["m:require:0", "m:require:named", "m:require:2", "m.p:require:0"]
    assert result.typed.constraints[1].span.line == 4


def test_duplicate_labels_and_part_named_main() -> None:
    assert codes("unknown w: Length in [1mm, 9mm]\nrequire a: w > 1mm\nrequire a: w < 8mm") == [
        "E_DUPLICATE_LABEL"
    ]
    result = compile_ok(
        "unknown w: Length in [1mm, 9mm]\nrequire w > 1mm\n"
        "part main { require w > 2mm\n geometry = box(w, w, w) }"
    )
    assert result.typed is not None
    ids = [c.id for c in result.typed.all_constraints()]
    assert len(set(ids)) == len(ids) == 2


def test_unknown_dependencies_are_tracked() -> None:
    result = compile_ok(
        "unknown w: Length in [1mm, 9mm]\nparam t: Length = 1mm\nlet a = w + t\nlet b = t * 2\n"
        "require a > b"
    )
    assert result.typed is not None
    a, b = result.typed.lets
    assert a.value.unknowns == {"w"}
    assert b.value.unknowns == frozenset()
    assert result.typed.constraints[0].expr.unknowns == {"w"}


def test_parts() -> None:
    assert codes("part p { let a = 1 }") == ["E_MISSING_GEOMETRY"]
    assert codes("part p { geometry = sphere(1mm)\n geometry = sphere(2mm) }") == [
        "E_DUPLICATE_GEOMETRY"
    ]
    assert codes("part p { geometry = 3mm }") == ["E_TYPE_MISMATCH"]
    assert codes("part p { geometry = sphere(1mm) }\npart p { geometry = sphere(1mm) }") == [
        "E_DUPLICATE_NAME"
    ]


def test_part_reference_is_a_part_type() -> None:
    result = compile_ok("part p { geometry = sphere(1mm) }\nlet q = p")
    assert result.typed is not None
    ref = result.typed.lets[0].value
    assert isinstance(ref, TRef)
    assert ref.symbol.kind is SymbolKind.PART
    assert codes("part p { geometry = sphere(1mm) }\nlet q = p + 1") == ["E_TYPE_MISMATCH"]


def test_bool_lets() -> None:
    result = compile_ok("param w: Length = 1mm\nlet ok = w > 0mm\nassert ok")
    assert result.typed is not None
    assert result.typed.lets[0].type == BOOL


def test_diagnostics_are_sorted_by_position() -> None:
    found = errors("let b = 1mm + 1deg\nlet a = widht")
    assert [d.code for d in found] == ["E_DIMENSION_MISMATCH", "E_UNDEFINED_NAME"]
