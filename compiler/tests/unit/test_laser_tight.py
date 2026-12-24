"""``tight = true`` in a laser_cut: panels nested by their true shape (ADR-021)."""

from __future__ import annotations

import importlib
import math
from itertools import combinations, pairwise
from typing import Any

import pytest

from ptahcad.laser.nest import SHEET_MARGIN, Layout, nest
from ptahcad.laser.panel import Panel, Polygon
from ptahcad.laser.svg import sheet_svg

pytest.importorskip("manifold3d", reason="the 'topo' extra is not installed")
from ptahcad.laser.tight import nest_tight

m3d: Any = importlib.import_module("manifold3d")

SHEET = (200.0, 120.0)
KERF, GAP = 0.1, 2.0


def panel(name: str, outline: Polygon, *cutouts: Polygon) -> Panel:
    x, y = [p[0] for p in outline], [p[1] for p in outline]
    made = Panel(name, name, max(x) - min(x), max(y) - min(y), host=False)
    made.poly, made.cutouts = outline, list(cutouts)
    return made


def rect(w: float, h: float, x: float = 0.0, y: float = 0.0) -> Polygon:
    return [(x, y), (x + w, y), (x + w, y + h), (x, y + h)]


def disc(r: float) -> Polygon:
    return [(r * math.cos(a * math.pi / 60), r * math.sin(a * math.pi / 60)) for a in range(120)]


def corner(size: float, arm: float) -> Polygon:
    return [(0, 0), (size, 0), (size, arm), (arm, arm), (arm, size), (0, size)]


def cut_shapes(layout: Layout) -> list[list[Any]]:
    """What is left of the sheet inside each cut, as solids 1 mm high."""

    def solid(placed: Any, loop: Polygon) -> Any:
        points = [placed.to_sheet(p) for p in loop]
        turning = sum(a[0] * b[1] - b[0] * a[1] for a, b in pairwise(points))
        section = m3d.CrossSection([points if turning > 0 else points[::-1]])
        return m3d.Manifold.extrude(section, 1.0)

    out = []
    for sheet in layout.sheets:
        shapes = []
        for placed in sheet:
            shape = solid(placed, placed.item.poly)
            for hole in placed.item.cuts:
                shape -= solid(placed, hole)
            shapes.append(shape)
        out.append(shapes)
    return out


def check(layout: Layout, count: int) -> None:
    """Every panel once, on the sheet, and never closer to another one than the gap."""
    assert layout.too_big == []
    assert sum(len(s) for s in layout.sheets) == count
    for shapes in cut_shapes(layout):
        for shape in shapes:
            x0, y0, _, x1, y1, _ = shape.bounding_box()
            assert min(x0, y0) >= SHEET_MARGIN - 1e-3
            assert x1 <= SHEET[0] - SHEET_MARGIN + 1e-3
            assert y1 <= SHEET[1] - SHEET_MARGIN + 1e-3
        for a, b in combinations(shapes, 2):
            assert a.min_gap(b, 10.0) >= GAP - 1e-3


def test_a_disc_goes_in_the_window_of_a_frame() -> None:
    panels = [
        panel("frame", rect(110, 110), rect(90, 90, 10, 10)),
        panel("disc", disc(41)),
        panel("plate", rect(75, 110)),
    ]
    assert len(nest(panels, SHEET, KERF, GAP).sheets) == 2
    layout = nest_tight(panels, SHEET, KERF, GAP)
    assert len(layout.sheets) == 1
    check(layout, 3)
    assert layout.fill == pytest.approx(
        (110**2 - 90**2 + math.pi * 41**2 + 75 * 110) / (200 * 120), rel=0.01
    )


def test_corners_nest_into_each_other_in_all_four_turns() -> None:
    panels = [panel(f"corner{i}", corner(60, 14)) for i in range(5)]
    panels += [panel(f"small{i}", corner(37, 9)) for i in range(3)]
    layout = nest_tight(panels, SHEET, KERF, GAP)
    assert len(layout.sheets) == 1
    check(layout, 8)
    turns = {(p.o.rotated, p.o.half_turn) for p in layout.sheets[0]}
    assert len(turns) > 1
    assert len(nest(panels, SHEET, KERF, GAP).sheets) > 1


def test_a_half_turn_draws_the_same_panel() -> None:
    """No mirror image: an outline that turns left still does once placed and turned."""
    shape = [(0.0, 0.0), (90.0, 0.0), (90.0, 20.0), (30.0, 20.0), (30.0, 90.0), (0.0, 90.0)]
    layout = nest_tight([panel(str(i), shape) for i in range(3)], SHEET, KERF, GAP)
    for placed in layout.sheets[0]:
        points = [placed.to_sheet(p) for p in shape]
        # The sheet has its y axis downwards, which turns every loop the other way.
        swept = [
            a[0] * b[1] - b[0] * a[1] for a, b in zip(points, [*points[1:], points[0]], strict=True)
        ]
        assert sum(swept) / 2 == pytest.approx(-(90 * 20 + 30 * 70))
        assert math.dist(points[0], points[1]) == pytest.approx(90)


def test_what_does_not_fit_is_named_and_the_layout_is_repeatable() -> None:
    panels = [panel("long", rect(250, 10)), panel("a", disc(20)), panel("b", corner(50, 10))]
    first = nest_tight(panels, SHEET, KERF, GAP)
    assert first.too_big == ["long"]
    again = nest_tight(panels, SHEET, KERF, GAP)
    drawn = [sheet_svg(s, SHEET, labels=False) for s in first.sheets]
    assert drawn == [sheet_svg(s, SHEET, labels=False) for s in again.sheets]
