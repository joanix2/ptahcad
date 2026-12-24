"""The connections still to draw on a board, and how often they cross (ADR-033).

Each net asks for the shortest tree that joins its pads. Two connections of different
nets that cross cannot both stay on one side of the board: one of them has to dive to
another layer through a via. The number of crossings therefore says how hard a placement
is to route; it is counted between pads, not between the centres of the bodies.

The ground is left out, and so are the supplies that join many parts when the board has a
layer for them: they are copper planes.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import numpy.typing as npt

Array = npt.NDArray[np.float64]
PLANE_NET = 6  # a net that joins more parts than this is a plane


@dataclass(frozen=True, slots=True)
class Link:
    net: str
    a: tuple[float, float]
    b: tuple[float, float]
    ends: tuple[str, str]  # the parts at its ends


def crossing(a: Array, b: Array) -> npt.NDArray[np.bool_]:
    """Which segments of ``b`` (columns) each segment of ``a`` (rows) crosses; a segment is
    x0, y0, x1, y1. Segments that only touch, at a common pad for instance, do not cross."""
    ax, ay = a[:, 0:1], a[:, 1:2]
    ux, uy = a[:, 2:3] - ax, a[:, 3:4] - ay
    bx, by, cx, cy = b[:, 0], b[:, 1], b[:, 2], b[:, 3]
    s0 = ux * (by - ay) - uy * (bx - ax)
    s1 = ux * (cy - ay) - uy * (cx - ax)
    vx, vy = cx - bx, cy - by
    t0 = vx * (ay - by) - vy * (ax - bx)
    t1 = vx * (ay + uy - by) - vy * (ax + ux - bx)
    eps = 1e-9
    return np.asarray((s0 * s1 < -eps) & (t0 * t1 < -eps))
