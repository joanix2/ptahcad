"""The box library (stdlib/laser) against the browser generator's model (ADR-022).

``tests/oracle/box_generator.py`` is the Python port of the browser generator
that PtahCAD used before boxes became a library; it matched the generator on
every lid and grip. Each panel of the library must give the same outline,
holes, window and slits, except the t x t corner squares that the generator
left attached by a single vertex (``unpinch``).
"""

from __future__ import annotations

import math

import pytest

from ptahcad.semantic import evaluate as ev
from ptahcad.semantic.typed import TRecord
from tests.oracle import box_generator as oracle
from tests.support import compile_ok

Poly = list[tuple[float, float]]


def mm(v: object) -> float:
    return float(v) * 1000  # type: ignore[arg-type]


def unpinch(poly: Poly) -> Poly:
    n = len(poly)
    if n <= 4:
        return poly
    pin = [math.dist(poly[i], poly[(i + 4) % n]) < 1e-6 for i in range(n)]
    return [poly[k] for k in range(n) if not any(pin[(k - d) % n] for d in (1, 2, 3, 4))]


def same_loop(a: Poly, b: Poly) -> bool:
    a, b = oracle.clean(a), oracle.clean(b)
    if len(a) != len(b):
        return False
    return any(
        all(math.dist(a[i], b[(i + k) % len(b)]) < 1e-5 for i in range(len(a)))
        for k in range(len(b))
    )


def panels(call: str) -> dict[str, dict[str, object]]:
    result = compile_ok(f"import laser.box as bx\nlet b = bx.{call}\n")
    assert result.typed is not None
    look = ev.program_lookup(result.typed.definitions, {})
    box = result.typed.lets[0].value
    assert isinstance(box, TRecord)
    record = box.items[box.names.index("panels")]
    assert isinstance(record, TRecord)
    out: dict[str, dict[str, object]] = {}
    for name, panel in zip(record.names, record.items, strict=True):
        assert isinstance(panel, TRecord)
        out[name] = {n: ev.evaluate(v, look) for n, v in zip(panel.names, panel.items, strict=True)}
    return out


def _tuple(value: object) -> tuple[object, ...]:
    assert isinstance(value, tuple)
    return value


def points(values: object) -> Poly:
    assert isinstance(values, tuple)
    return [(mm(x), mm(y)) for x, y in values]


def triples(values: object) -> list[tuple[float, ...]]:
    assert isinstance(values, tuple)
    return sorted(tuple(round(mm(x), 6) for x in item) for item in values)


CASES = [
    ("tray", "tray((200mm, 150mm, 80mm), inside = true, lid_height = 30mm{g}{w})", "tray"),
    ("metal", "metal((200mm, 150mm, 80mm), inside = true{g}{w})", "metal"),
    ("closed", "closed((200mm, 150mm, 80mm), inside = true{h}{w})", "closed"),
    ("living", "living((200mm, 150mm, 80mm), inside = true{g})", "living"),
    ("open", "open((200mm, 150mm, 80mm), inside = true)", "none"),
]


@pytest.mark.parametrize(("kind", "call", "lid"), CASES)
@pytest.mark.parametrize("grip", ["none", "notch", "hole"])
@pytest.mark.parametrize("window", [False, True])
def test_panels_match_the_generator(
    kind: str, call: str, lid: str, grip: str, window: bool
) -> None:
    if window and kind in {"living", "open"}:
        pytest.skip("no flat lid for a window")
    g = {"none": "", "notch": ", notch = true", "hole": ", handle_hole = 8mm"}[grip]
    h = ", handle_hole = 8mm" if grip == "hole" else ""
    w = ", window_margin = 25mm" if window else ""
    got = panels(call.format(g=g, h=h, w=w))
    spec = oracle.BoxSpec(
        inner=(200.0, 150.0, 80.0),
        lid=lid,
        lid_height=30.0,
        grip=grip if kind != "closed" or grip == "hole" else "none",
        handle_hole=8.0 if grip == "hole" else None,
        window_margin=25.0 if window else None,
    )
    model = oracle.build_box(spec)
    assert sorted(got) == sorted(p.id for p in model.panels)
    for p in model.panels:
        mine = got[p.id]
        outline = points(mine["outline"])
        assert same_loop(outline, unpinch(oracle.clean(p.poly))), p.id
        assert triples(mine["holes"]) == sorted(
            (round(q.x, 6), round(q.y, 6), round(q.r, 6)) for q in p.holes
        ), p.id
        window_pts = points(mine["window"])
        assert bool(window_pts) == bool(p.cutouts), p.id
        if p.cutouts:
            assert same_loop(window_pts, p.cutouts[0]), p.id
        assert triples(mine["slits"]) == sorted(
            (round(a, 6), round(b, 6), round(c, 6)) for a, b, c, _ in p.slits
        ), p.id


def test_thick_plywood_and_outside_sizes() -> None:
    got = panels("tray((100mm, 80mm, 50mm), t = 4.9mm, lid_height = 20mm, finger = 12mm)")
    model = oracle.build_box(
        oracle.BoxSpec(outer=(100.0, 80.0, 50.0), thickness=4.9, lid_height=20.0, finger=12.0)
    )
    for p in model.panels:
        outline = points(got[p.id]["outline"])
        assert same_loop(outline, unpinch(oracle.clean(p.poly))), p.id


def test_plexi_and_size() -> None:
    result = compile_ok(
        "import laser.box as bx\n"
        "let b = bx.tray((210mm, 210mm, 210mm), inside = true, window_margin = 30mm)\n"
        "let plexi = b.plexi\nlet size = b.size\n"
    )
    assert result.typed is not None
    look = ev.program_lookup(result.typed.definitions, {})
    assert [mm(v) for v in _tuple(look("plexi"))] == [176, 176]
    assert [mm(v) for v in _tuple(look("size"))] == [216, 216, 216]
