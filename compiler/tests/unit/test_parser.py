from fractions import Fraction

import pytest

from ptahcad.syntax import ast
from ptahcad.syntax.parser import MAX_NESTING_DEPTH, MAX_SOURCE_BYTES, parse


def expr(source: str) -> ast.Expr:
    result = parse(f"let x = {source}")
    assert result.program is not None, [d.render() for d in result.diagnostics]
    item = result.program.items[0]
    assert isinstance(item, ast.Let)
    return item.value


def shape(e: ast.Expr) -> str:
    """Fully parenthesised rendering, to assert precedence and associativity."""
    match e:
        case ast.Number(text=t) | ast.Quantity(text=t):
            return t
        case ast.Name(name=n):
            return n
        case ast.Bool(value=v):
            return str(v).lower()
        case ast.Unary(op=op, operand=o):
            return f"({op}{shape(o)})"
        case ast.Binary(op=op, left=left, right=right):
            return f"({shape(left)} {op} {shape(right)})"
        case ast.Compare(operands=operands, ops=ops):
            out = shape(operands[0])
            for op, o in zip(ops, operands[1:], strict=True):
                out += f" {op} {shape(o)}"
            return f"[{out}]"
        case ast.Call(callee=c, arguments=args):
            inner = ", ".join((f"{a.name}=" if a.name else "") + shape(a.value) for a in args)
            return f"{shape(c)}({inner})"
        case ast.TupleExpr(items=items):
            return "(" + ", ".join(shape(i) for i in items) + ",)"
        case ast.ListExpr(items=items):
            return "[" + ", ".join(shape(i) for i in items) + "]"
    raise AssertionError(e)


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ("1 + 2 * 3", "(1 + (2 * 3))"),
        ("1 - 2 - 3", "((1 - 2) - 3)"),
        ("8 / 4 / 2", "((8 / 4) / 2)"),
        ("2 ^ 3 ^ 2", "(2 ^ (3 ^ 2))"),
        ("-x ^ 2", "(-(x ^ 2))"),
        ("2 ^ -1", "(2 ^ (-1))"),
        ("-a * b", "((-a) * b)"),
        ("(1 + 2) * 3", "((1 + 2) * 3)"),
        ("a + b <= c * d", "[(a + b) <= (c * d)]"),
        ("0mm < w <= 10mm", "[0mm < w <= 10mm]"),
        ("f(1, r = 2mm)", "f(1, r=2mm)"),
        ("f()(1)", "f()(1)"),
        ("(1mm, 2mm, 3mm)", "(1mm, 2mm, 3mm,)"),
        ("(1,)", "(1,)"),
        ("[a, b,]", "[a, b]"),
        ("[]", "[]"),
        ("true", "true"),
    ],
)
def test_precedence_and_shapes(source: str, expected: str) -> None:
    assert shape(expr(source)) == expected


@pytest.mark.parametrize(
    ("text", "magnitude", "unit"),
    [
        ("40mm", Fraction(40), "mm"),
        ("2.5e-3m", Fraction(1, 400), "m"),
        (".5deg", Fraction(1, 2), "deg"),
        ("2.7g/cm^3", Fraction(27, 10), "g/cm^3"),
        ("3mm^2", Fraction(3), "mm^2"),
        ("1e3mm", Fraction(1000), "mm"),
    ],
)
def test_quantity_literals(text: str, magnitude: Fraction, unit: str) -> None:
    e = expr(text)
    assert isinstance(e, ast.Quantity)
    assert (e.magnitude, e.unit) == (magnitude, unit)


def test_numbers_are_exact() -> None:
    e = expr("0.1")
    assert isinstance(e, ast.Number)
    assert e.value == Fraction(1, 10)


def test_full_program_structure() -> None:
    source = """
    module robots.plate   // comment
    /* block
       comment */
    param t: Length = 3mm in [1mm, 5mm]
    unknown w: Length in [20mm, 100mm]
    let area: Area = w * t
    require margin: w >= 41mm
    prefer w <= 50mm weight 2
    minimize w
    maximize w
    assert t > 0mm
    part plate {
        let b = box(w, 20mm, t)
        require b2: w >= 1mm
        geometry = b
    }
    """
    result = parse(source)
    assert result.diagnostics == ()
    program = result.program
    assert program is not None
    assert program.module == "robots.plate"
    kinds = [type(i).__name__ for i in program.items]
    assert kinds == ["Param", "Unknown", "Let", *["Constraint"] * 5, "Part"]
    param = program.items[0]
    assert isinstance(param, ast.Param)
    assert param.domain is not None
    constraint = program.items[3]
    assert isinstance(constraint, ast.Constraint)
    assert constraint.label == "margin"
    prefer = program.items[4]
    assert isinstance(prefer, ast.Constraint)
    assert prefer.kind is ast.ConstraintKind.PREFER
    assert isinstance(prefer.weight, ast.Number)
    part = program.items[-1]
    assert isinstance(part, ast.Part)
    assert [type(i).__name__ for i in part.items] == ["Let", "Constraint", "Geometry"]


def test_empty_program() -> None:
    result = parse("")
    assert result.program is not None
    assert result.program.items == ()


def test_spans_are_one_based_and_precise() -> None:
    result = parse("let a = 1\nlet bb = 40mm")
    assert result.program is not None
    let = result.program.items[1]
    assert isinstance(let, ast.Let)
    assert (let.name_span.line, let.name_span.column) == (2, 5)
    assert (let.value.span.line, let.value.span.column, let.value.span.end_column) == (2, 10, 14)


@pytest.mark.parametrize(
    ("source", "code", "line", "column"),
    [
        ("let a = 1;", "E_SYNTAX_UNEXPECTED_CHAR", 1, 10),
        ("let a = @", "E_SYNTAX_UNEXPECTED_CHAR", 1, 9),
        ("let a =", "E_SYNTAX_UNEXPECTED_EOF", 1, 8),
        ("let a = (1 + 2", "E_SYNTAX_UNEXPECTED_EOF", 1, 15),
        ("let = 3", "E_SYNTAX_UNEXPECTED_TOKEN", 1, 5),
        ("let a = 1\n  requir a > 0", "E_SYNTAX_UNEXPECTED_TOKEN", 2, 3),
        ("part p { param x: Length = 1mm }", "E_SYNTAX_UNEXPECTED_TOKEN", 1, 10),
        ("let a = 1 +* 2", "E_SYNTAX_UNEXPECTED_TOKEN", 1, 12),
    ],
)
def test_syntax_errors_are_located(source: str, code: str, line: int, column: int) -> None:
    result = parse(source)
    assert result.program is None
    (d,) = result.diagnostics
    assert d.code == code
    assert d.span is not None
    assert (d.span.line, d.span.column) == (line, column)


@pytest.mark.parametrize(
    ("source", "hint_fragment"),
    [
        ("let a = 40 mm", "40mm"),
        ("let a = 1;", "no statement separators"),
        ("require x = 3", "'=='"),
        ("requir x > 1", "'require'"),
    ],
)
def test_syntax_hints(source: str, hint_fragment: str) -> None:
    (d,) = parse(source).diagnostics
    assert d.hint is not None
    assert hint_fragment in d.hint


def test_expected_tokens_are_humanised() -> None:
    (d,) = parse("let a =").diagnostics
    assert "a quantity such as 40mm" in d.message


def test_source_size_limit() -> None:
    (d,) = parse("let a = 1\n" * (MAX_SOURCE_BYTES // 10 + 1)).diagnostics
    assert d.code == "E_LIMIT_SOURCE_SIZE"


def test_nesting_limit() -> None:
    depth = MAX_NESTING_DEPTH
    (d,) = parse("let a = " + "abs(" * depth + "1" + ")" * depth).diagnostics
    assert d.code == "E_LIMIT_NESTING"


def test_redundant_parentheses_do_not_count_as_nesting() -> None:
    depth = 10 * MAX_NESTING_DEPTH
    assert parse("let a = " + "(" * depth + "1" + ")" * depth).diagnostics == ()


def test_long_flat_sums_are_limited_not_crashing() -> None:
    result = parse("let a = " + " + ".join(["1"] * 5000))
    assert [d.code for d in result.diagnostics] == ["E_LIMIT_NESTING"]


def test_ast_json_is_deterministic() -> None:
    a = parse("let a = box(1mm, 2mm, 3mm)").program
    b = parse("let a = box(1mm, 2mm, 3mm)").program
    assert ast.to_json(a) == ast.to_json(b)
    data = ast.to_json(a, spans=False)
    assert data["items"][0]["value"]["callee"] == {"node": "Name", "name": "box"}
