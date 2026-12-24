"""The flat 3D view of laser plates: one extruded slab per panel, in a row."""

from __future__ import annotations

import pytest

pytest.importorskip("manifold3d")

from ptahcad.laser.panel import Hole, Panel
from ptahcad.laser.view3d import plates_view


def _square(w: float, h: float) -> list[tuple[float, float]]:
    return [(0.0, 0.0), (w, 0.0), (w, h), (0.0, h)]


def test_plates_lie_flat_in_a_row() -> None:
    a = Panel("a", "fond", 50, 30, holes=[Hole(25, 15, 3)], poly=_square(50, 30))
    b = Panel("b", "face", 20, 20, cutouts=[_square(5, 5)], poly=_square(20, 20))
    view = plates_view([a, b], thickness=3.0, gap=10.0)
    xs = view["positions"][0::3]
    zs = view["positions"][2::3]
    assert min(xs) == pytest.approx(0)
    assert max(xs) == pytest.approx(80)
    assert min(zs) == pytest.approx(0)
    assert max(zs) == pytest.approx(3)
    assert view["indices"]
    assert len(view["indices"]) % 3 == 0
