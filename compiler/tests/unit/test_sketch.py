"""M6: sketch syntax and type checking (no solver involved)."""

from __future__ import annotations

from ptahcad.api import check_source
from ptahcad.semantic.typed import SymbolKind, TSketch, to_json
from tests.support import codes, compile_ok, only_error

RECT = """
param w: Length = 20mm
sketch outline {
    let half = w / 2
    point a = (0mm, 0mm)
    point b = (20mm, 0mm)
    point c = (20mm, 10mm)
    point d = (0mm, 10mm)
    edge ab = line(a, b)
    edge bc = line(b, c)
    edge cd = line(c, d)
    edge da = line(d, a)
    constrain fix_x: a.x == 0mm
    constrain a.y == 0mm
    constrain horizontal(ab)
    constrain vertical(bc)
    constrain horizontal(cd)
    constrain vertical(da)
    constrain length(ab) == w
    constrain distance(a, d) == half
}
part plate { geometry = extrude(outline, 3mm) }
"""


def sketch_of(source: str) -> TSketch:
    typed = compile_ok(source).typed
    assert typed is not None
    (sketch,) = typed.sketches
    return sketch


def test_sketch_is_typed() -> None:
    sketch = sketch_of(RECT)
    assert sketch.symbol.kind is SymbolKind.SKETCH
    assert [p.symbol.qualified for p in sketch.points] == [
        "outline.a",
        "outline.b",
        "outline.c",
        "outline.d",
    ]
    assert next((e.kind, e.points) for e in sketch.edges) == ("line", ("outline.a", "outline.b"))
    assert len(sketch.constraints) == 8
    assert sketch.constraints[0].label == "fix_x"
    assert [let.symbol.qualified for let in sketch.lets] == ["outline.half"]


def test_arc_and_predicates_are_typed() -> None:
    source = """
    sketch s {
        point c = (0mm, 0mm)
        point a = (5mm, 0mm)
        point b = (0mm, 5mm)
        edge k = arc(c, a, b)
        edge l1 = line(b, c)
        edge l2 = line(c, a)
        constrain radius(k) == 5mm
        constrain tangent(k, l1)
        constrain equal(l1, l2)
        constrain perpendicular(l1, l2)
        constrain parallel(l1, l1)
        constrain on(a, k)
        constrain a.y == c.y
        constrain 5mm == a.x
    }
    """
    sketch = sketch_of(source)
    assert [e.kind for e in sketch.edges] == ["arc", "line", "line"]
    assert len(sketch.constraints) == 8


def test_sketch_builtins_are_contextual() -> None:
    # 'length' and 'distance' stay free names outside sketches.
    compile_ok("param length: Length = 3mm\nlet distance = length * 2")
    assert "E_UNDEFINED_NAME" in codes("let x = distance")


def test_sketch_element_named_like_builtin() -> None:
    assert "E_RESERVED_NAME" in codes("sketch s { point line = (0mm, 0mm) }")


def test_sketch_element_shadowing_module_name() -> None:
    found = codes("param a: Length = 1mm\nsketch s { point a = (0mm, 0mm) }")
    assert "E_DUPLICATE_NAME" in found


def test_empty_sketch() -> None:
    assert only_error("sketch s { point a = (0mm, 0mm) }").code == "E_SKETCH_EMPTY"


def test_bad_edges() -> None:
    base = "sketch s {{ point a = (0mm, 0mm) point b = (1mm, 0mm) {} }}"
    assert "E_SKETCH_BAD_EDGE" in codes(base.format("edge e = line(a, a)"))
    assert "E_SKETCH_BAD_EDGE" in codes(base.format("edge e = horizontal(line(a, b))"))
    assert "E_TYPE_MISMATCH" in codes(base.format("edge e = line(a, 1mm)"))


def test_edge_of_non_point_refs() -> None:
    source = "sketch s { point a = (0mm, 0mm) point b = (1mm, 0mm) edge e = line(a, b) edge f = e }"
    assert "E_SKETCH_BAD_EDGE" in codes(source)


def test_point_guess_must_be_constant_lengths() -> None:
    assert "E_TYPE_MISMATCH" in codes("sketch s { point a = (0, 0) edge e = line(a, a) }")
    source = """
    unknown u: Length in [1mm, 2mm]
    minimize u
    sketch s { point a = (u, 0mm) point b = (1mm, 0mm) edge e = line(a, b) }
    """
    assert "E_SKETCH_NOT_CONSTANT" in codes(source)


def test_dimension_must_not_depend_on_unknowns() -> None:
    source = """
    unknown u: Length in [1mm, 2mm]
    minimize u
    sketch s {
        point a = (0mm, 0mm) point b = (1mm, 0mm) edge e = line(a, b)
        constrain length(e) == u
    }
    """
    assert "E_SKETCH_NOT_CONSTANT" in codes(source)


def test_measures_outside_constraints() -> None:
    source = """
    sketch s {
        point a = (0mm, 0mm) point b = (1mm, 0mm) edge e = line(a, b)
        let l = length(e)
    }
    """
    assert "E_SKETCH_MEASURE_CONTEXT" in codes(source)
    source = """
    sketch s {
        point a = (0mm, 0mm) point b = (1mm, 0mm) edge e = line(a, b)
        constrain length(e) == distance(a, b)
    }
    """
    assert "E_SKETCH_UNSUPPORTED_CONSTRAINT" in codes(source)


def test_unsupported_constraints() -> None:
    base = """
    sketch s {{
        point a = (0mm, 0mm) point b = (1mm, 0mm) edge e = line(a, b)
        constrain {}
    }}
    """
    for bad in ("length(e) <= 2mm", "a.x == b.y", "1mm == 1mm", "true"):
        assert "E_SKETCH_UNSUPPORTED_CONSTRAINT" in codes(base.format(bad)), bad
    assert "E_TYPE_MISMATCH" in codes(base.format("length(e)"))
    assert "E_UNDEFINED_NAME" in codes(base.format("horizontal(zz)"))


def test_member_outside_sketch_still_rejected() -> None:
    assert "E_MEMBER_OUTSIDE_ASSEMBLY" in codes("let x = a.x")


def test_revolve_and_extrude_types() -> None:
    assert "E_TYPE_MISMATCH" in codes("part p { geometry = revolve(box(1mm, 1mm, 1mm), 90deg) }")
    found = codes(RECT.replace("extrude(outline, 3mm)", "extrude(outline, 3deg)"))
    assert "E_DIMENSION_MISMATCH" in found


def test_sketch_appears_in_typed_json() -> None:
    typed = check_source(RECT).typed
    assert typed is not None
    data = to_json(typed)
    assert data["sketches"][0]["symbol"] == {"symbol": "outline", "kind": "sketch"}
