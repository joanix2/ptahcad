"""Geometry IR: primitives, CSG and rigid transformations.

Conventions follow the DSL built-ins: every primitive is centred on the
origin, cylinders run along Z. Values are in SI (metres, radians), exact
:class:`~fractions.Fraction` when the source was rational. Each node keeps
the source span it was lowered from, so a backend failure can be reported at
the right place. No CAD kernel is imported here (ADR-004).
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from fractions import Fraction
from typing import Any

from ptahcad.diagnostics import SourceSpan

Real = Fraction | float
Vec3 = tuple[Real, Real, Real]

GEOMETRY_FORMAT_VERSION = 1


@dataclass(frozen=True, slots=True)
class Box:
    width: Real  # X
    depth: Real  # Y
    height: Real  # Z
    span: SourceSpan | None = field(default=None, compare=False)


@dataclass(frozen=True, slots=True)
class Cylinder:
    radius: Real
    height: Real
    span: SourceSpan | None = field(default=None, compare=False)


@dataclass(frozen=True, slots=True)
class Cone:
    """Truncated cone along +Z, centred on the origin: ``radius1`` at the bottom."""

    radius1: Real
    radius2: Real
    height: Real
    span: SourceSpan | None = field(default=None, compare=False)


@dataclass(frozen=True, slots=True)
class Sphere:
    radius: Real
    span: SourceSpan | None = field(default=None, compare=False)


@dataclass(frozen=True, slots=True)
class MeshFile:
    """A closed triangle mesh read from a file, in millimetres (ADR-030).

    ``path`` is the resolved file, ``name`` the text of the program and
    ``sha256`` the content: the same name with other content is another solid.
    ``low``/``high`` are its bounds in metres.
    """

    name: str
    path: str = field(compare=False)
    sha256: str
    low: Vec3
    high: Vec3
    volume: float
    span: SourceSpan | None = field(default=None, compare=False)


@dataclass(frozen=True, slots=True)
class Union:
    shapes: tuple[Shape, ...]
    span: SourceSpan | None = field(default=None, compare=False)


@dataclass(frozen=True, slots=True)
class Intersection:
    shapes: tuple[Shape, ...]
    span: SourceSpan | None = field(default=None, compare=False)


@dataclass(frozen=True, slots=True)
class Difference:
    base: Shape
    tools: tuple[Shape, ...]
    span: SourceSpan | None = field(default=None, compare=False)


@dataclass(frozen=True, slots=True)
class Translate:
    shape: Shape
    offset: Vec3
    span: SourceSpan | None = field(default=None, compare=False)


@dataclass(frozen=True, slots=True)
class Rotate:
    shape: Shape
    angle: Real  # radians, right-handed
    axis: Vec3  # dimensionless, non-zero
    span: SourceSpan | None = field(default=None, compare=False)


Vec2 = tuple[Real, Real]


@dataclass(frozen=True, slots=True)
class LineSeg:
    start: Vec2
    end: Vec2


@dataclass(frozen=True, slots=True)
class ArcSeg:
    """Circular arc around ``center``, counter-clockwise from ``start`` to ``end``."""

    center: Vec2
    start: Vec2
    end: Vec2


@dataclass(frozen=True, slots=True)
class Profile:
    """A closed planar loop solved from a sketch (milestone 6), in SI metres.

    Segments are chained: each one starts where the previous one ends.
    """

    name: str
    segments: tuple[LineSeg | ArcSeg, ...]

    def extent(self) -> tuple[float, float, float, float]:
        """``(xmin, ymin, xmax, ymax)``, arcs included."""
        xs: list[float] = []
        ys: list[float] = []
        for seg in self.segments:
            for p in _segment_points(seg):
                xs.append(p[0])
                ys.append(p[1])
        return (min(xs), min(ys), max(xs), max(ys))


def _segment_points(seg: LineSeg | ArcSeg) -> list[tuple[float, float]]:
    if isinstance(seg, LineSeg):
        return [(float(seg.start[0]), float(seg.start[1])), (float(seg.end[0]), float(seg.end[1]))]
    cx, cy = float(seg.center[0]), float(seg.center[1])
    sx, sy = float(seg.start[0]) - cx, float(seg.start[1]) - cy
    ex, ey = float(seg.end[0]) - cx, float(seg.end[1]) - cy
    r = math.hypot(sx, sy)
    a0 = math.atan2(sy, sx)
    sweep = (math.atan2(ey, ex) - a0) % (2 * math.pi) or 2 * math.pi
    pts = [(cx + sx, cy + sy), (cx + ex, cy + ey)]
    for k in range(-4, 9):  # axis extremes crossed by the sweep
        a = k * math.pi / 2
        if 0 < (a - a0) % (2 * math.pi) < sweep:
            pts.append((cx + r * math.cos(a), cy + r * math.sin(a)))
    return pts


@dataclass(frozen=True, slots=True)
class Revolve:
    """Full or partial revolution of a profile drawn in the XZ plane about Z."""

    profile: Profile
    angle: Real  # radians
    span: SourceSpan | None = field(default=None, compare=False)


@dataclass(frozen=True, slots=True)
class Extrude:
    """A profile drawn in the XY plane, extruded along +Z.

    With ``scale`` != 1 the top is the profile scaled about the origin of its
    plane (a frustum: every edge runs straight toward a common point).
    """

    profile: Profile
    height: Real
    span: SourceSpan | None = field(default=None, compare=False)
    scale: Real = 1


Shape = (
    Box | Cylinder | Cone | Sphere | Union | Intersection | Difference | Translate | Rotate
    | Revolve | Extrude | MeshFile
)  # fmt: skip


def primitive_volume(shape: Shape) -> Real | None:
    """Analytic volume of a primitive (exact for boxes), ``None`` for CSG nodes."""
    match shape:
        case Box(width=w, depth=d, height=h):
            return w * d * h
        case Cylinder(radius=r, height=h):
            return math.pi * float(r) ** 2 * float(h)
        case Cone(radius1=r1, radius2=r2, height=h):
            a, b = float(r1), float(r2)
            return math.pi * float(h) * (a * a + a * b + b * b) / 3
        case Sphere(radius=r):
            return 4 / 3 * math.pi * float(r) ** 3
        case MeshFile(volume=v):
            return v
        case Translate(shape=inner) | Rotate(shape=inner):
            return primitive_volume(inner)
    return None


def _num(v: Real) -> Any:
    return str(v) if isinstance(v, Fraction) else repr(v)


def to_json(shape: Shape) -> dict[str, Any]:
    """Deterministic JSON, values in SI as exact strings (``"1/25"``) or float reprs."""
    match shape:
        case Box(width=w, depth=d, height=h):
            return {"node": "box", "width": _num(w), "depth": _num(d), "height": _num(h)}
        case Cylinder(radius=r, height=h):
            return {"node": "cylinder", "radius": _num(r), "height": _num(h)}
        case Cone(radius1=r1, radius2=r2, height=h):
            return {
                "node": "cone",
                "radius1": _num(r1),
                "radius2": _num(r2),
                "height": _num(h),
            }
        case Sphere(radius=r):
            return {"node": "sphere", "radius": _num(r)}
        case MeshFile(name=n, sha256=h):
            return {"node": "mesh", "file": n, "sha256": h}
        case Union(shapes=s):
            return {"node": "union", "shapes": [to_json(x) for x in s]}
        case Intersection(shapes=s):
            return {"node": "intersection", "shapes": [to_json(x) for x in s]}
        case Difference(base=b, tools=t):
            return {"node": "difference", "base": to_json(b), "tools": [to_json(x) for x in t]}
        case Translate(shape=s, offset=o):
            return {"node": "translate", "offset": [_num(v) for v in o], "shape": to_json(s)}
        case Revolve(profile=pr, angle=a):
            return {"node": "revolve", "angle": _num(a), "profile": _profile_json(pr)}
        case Extrude(profile=pr, height=h, scale=k):
            node = {"node": "extrude", "height": _num(h), "profile": _profile_json(pr)}
            if k != 1:
                node["scale"] = _num(k)
            return node
        case Rotate(shape=s, angle=a, axis=ax):
            return {
                "node": "rotate",
                "angle": _num(a),
                "axis": [_num(v) for v in ax],
                "shape": to_json(s),
            }


def _profile_json(profile: Profile) -> dict[str, Any]:
    def pt(p: Vec2) -> list[Any]:
        return [_num(p[0]), _num(p[1])]

    segments: list[dict[str, Any]] = []
    for seg in profile.segments:
        if isinstance(seg, LineSeg):
            segments.append({"line": [pt(seg.start), pt(seg.end)]})
        else:
            segments.append({"arc": [pt(seg.center), pt(seg.start), pt(seg.end)]})
    return {"sketch": profile.name, "segments": segments}


@dataclass(frozen=True, slots=True)
class BoundingBox:
    low: tuple[float, float, float]
    high: tuple[float, float, float]
    exact: bool  # False when CSG or rotation made it a conservative enclosure

    @property
    def size(self) -> tuple[float, float, float]:
        return (
            self.high[0] - self.low[0],
            self.high[1] - self.low[1],
            self.high[2] - self.low[2],
        )


def bounding_box(shape: Shape) -> BoundingBox:
    """Axis-aligned bounding box computed from the IR alone (no backend)."""
    match shape:
        case Box(width=w, depth=d, height=h):
            half = (float(w) / 2, float(d) / 2, float(h) / 2)
            return BoundingBox((-half[0], -half[1], -half[2]), half, True)
        case Cylinder(radius=r, height=h):
            rr, hh = float(r), float(h) / 2
            return BoundingBox((-rr, -rr, -hh), (rr, rr, hh), True)
        case Cone(radius1=r1, radius2=r2, height=h):
            rr, hh = max(float(r1), float(r2)), float(h) / 2
            return BoundingBox((-rr, -rr, -hh), (rr, rr, hh), True)
        case Sphere(radius=r):
            rr = float(r)
            return BoundingBox((-rr, -rr, -rr), (rr, rr, rr), True)
        case MeshFile(low=lo, high=hi):
            return BoundingBox(
                (float(lo[0]), float(lo[1]), float(lo[2])),
                (float(hi[0]), float(hi[1]), float(hi[2])),
                True,
            )
        case Translate(shape=s, offset=o):
            b = bounding_box(s)
            off = (float(o[0]), float(o[1]), float(o[2]))
            return BoundingBox(
                (b.low[0] + off[0], b.low[1] + off[1], b.low[2] + off[2]),
                (b.high[0] + off[0], b.high[1] + off[1], b.high[2] + off[2]),
                b.exact,
            )
        case Rotate(shape=s, angle=a, axis=ax):
            b = bounding_box(s)
            corners = [
                _rotate((x, y, z), float(a), ax)
                for x in (b.low[0], b.high[0])
                for y in (b.low[1], b.high[1])
                for z in (b.low[2], b.high[2])
            ]
            low = (
                min(c[0] for c in corners),
                min(c[1] for c in corners),
                min(c[2] for c in corners),
            )
            high = (
                max(c[0] for c in corners),
                max(c[1] for c in corners),
                max(c[2] for c in corners),
            )
            # Exact only for quarter turns of a box: a conservative enclosure otherwise.
            quarter = abs(float(a) / (math.pi / 2) - round(float(a) / (math.pi / 2))) < 1e-12
            return BoundingBox(low, high, b.exact and quarter and isinstance(s, Box))
        case Union(shapes=s):
            boxes = [bounding_box(x) for x in s]
            return BoundingBox(
                tuple(min(b.low[i] for b in boxes) for i in range(3)),  # type: ignore[arg-type]
                tuple(max(b.high[i] for b in boxes) for i in range(3)),  # type: ignore[arg-type]
                False,
            )
        case Intersection(shapes=s):
            boxes = [bounding_box(x) for x in s]
            return BoundingBox(
                tuple(max(b.low[i] for b in boxes) for i in range(3)),  # type: ignore[arg-type]
                tuple(min(b.high[i] for b in boxes) for i in range(3)),  # type: ignore[arg-type]
                False,
            )
        case Difference(base=b):
            inner = bounding_box(b)
            return BoundingBox(inner.low, inner.high, False)
        case Revolve(profile=pr):
            x0, y0, x1, y1 = pr.extent()
            r = max(abs(x0), abs(x1))
            return BoundingBox((-r, -r, y0), (r, r, y1), False)
        case Extrude(profile=pr, height=h, scale=k):
            x0, y0, x1, y1 = pr.extent()
            kk = float(k)
            if kk != 1:
                x0, x1 = min(x0, kk * x0), max(x1, kk * x1)
                y0, y1 = min(y0, kk * y0), max(y1, kk * y1)
            return BoundingBox((x0, y0, 0.0), (x1, y1, float(h)), kk == 1)


def _rotate(p: tuple[float, float, float], angle: float, axis: Vec3) -> tuple[float, float, float]:
    x, y, z = (float(v) for v in axis)
    n = math.sqrt(x * x + y * y + z * z)
    x, y, z = x / n, y / n, z / n
    c, s = math.cos(angle), math.sin(angle)
    dot = x * p[0] + y * p[1] + z * p[2]
    cross = (y * p[2] - z * p[1], z * p[0] - x * p[2], x * p[1] - y * p[0])
    return (
        p[0] * c + cross[0] * s + x * dot * (1 - c),
        p[1] * c + cross[1] * s + y * dot * (1 - c),
        p[2] * c + cross[2] * s + z * dot * (1 - c),
    )
