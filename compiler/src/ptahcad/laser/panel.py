"""A flat panel to cut: its outline, cut-outs and holes, in millimetres (ADR-021).

Panels come from slicing flat solids at mid-thickness (``ptahcad.laser.cut``);
the shapes themselves are written in the DSL (``stdlib/laser``, ADR-022).
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

Point = tuple[float, float]
Polygon = list[Point]


@dataclass(frozen=True, slots=True)
class Hole:
    x: float
    y: float
    r: float


@dataclass(slots=True)
class Panel:
    id: str
    name: str
    w: float
    h: float
    holes: list[Hole] = field(default_factory=list)
    cutouts: list[Polygon] = field(default_factory=list)
    poly: Polygon = field(default_factory=list)
    slits: list[tuple[float, float, float, float]] = field(default_factory=list)  # x0 y0 x1 y1
    marks: list[Polygon] = field(default_factory=list)  # engraved areas (even-odd loops)
    window_radius: float = 0.0
    host: bool = True  # small panels may be nested inside its first cut-out (a window)


def area(poly: Polygon) -> float:
    s = 0.0
    for i, a in enumerate(poly):
        b = poly[(i + 1) % len(poly)]
        s += a[0] * b[1] - a[1] * b[0]
    return s / 2


def offset(poly: Polygon, o: float) -> Polygon:
    """Offset a counter-clockwise polygon outwards by ``o`` (mitred corners)."""
    if not o:
        return list(poly)
    n = len(poly)
    out: Polygon = []

    def normal(a: Point, b: Point) -> Point:
        dx, dy = b[0] - a[0], b[1] - a[1]
        length = math.hypot(dx, dy)
        return (dy / length, -dx / length)

    for i in range(n):
        a, b, c = poly[i - 1], poly[i], poly[(i + 1) % n]
        n1, n2 = normal(a, b), normal(b, c)
        k = 1 + n1[0] * n2[0] + n1[1] * n2[1]
        s = o / max(k, 0.1)
        out.append((b[0] + (n1[0] + n2[0]) * s, b[1] + (n1[1] + n2[1]) * s))
    return out
