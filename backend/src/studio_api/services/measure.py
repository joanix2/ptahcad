"""Exact dimensions of a scanned part: its flat faces and its round holes (ADR-032).

One point of a scan is only as good as the scanner's noise, and the repaired
envelope only as good as its voxel. But a flat face is seen by thousands of
points: the plane fitted through them is known ten times better than any of
them, and so is the axis of a hole. This module works on the raw triangles:

1. ``planes``: large flat faces, found by drawing seeds and keeping the plane
   that gathers the most area, then fitted by least squares on the inside of
   the face only (its edges are rounded by every scanner);
2. ``square_up``: the rotation that makes the main face horizontal and the
   largest face perpendicular to it face X;
3. ``cylinders``: among what is not flat, the surfaces that turn round the axes,
   hollow (holes) or full (bosses, shafts);
4. ``dimensions``: the distances between opposite faces.

Deterministic: the same file gives the same dimensions.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any

import manifold3d as m3d
import numpy as np
from scipy.sparse import coo_matrix, csr_matrix
from scipy.sparse.csgraph import connected_components
from scipy.spatial import cKDTree

FLAT = math.cos(math.radians(12))  # smoothed normals of one face stay within this angle
SLOPE = math.cos(math.radians(40))  # past the edge of a face, the surface tilts more than this
SQUARE = math.cos(math.radians(1.5))  # a face counts as square to an axis
SEEDS = 80
SAMPLE = 6000
MAX_PLANES = 40
# Neighbouring points of a scan share their error: one independent point per mm2.
CORRELATED_MM2 = 1.0


@dataclass
class Plane:
    normal: np.ndarray  # outwards
    point: np.ndarray  # middle of the face
    area: float
    rms: float
    faces: np.ndarray  # indices of the triangles used for the fit

    @property
    def offset(self) -> float:  # normal . x = offset
        return float(self.normal @ self.point)

    @property
    def error(self) -> float:
        """Standard error of its position."""
        return self.rms / math.sqrt(max(1.0, self.area / CORRELATED_MM2))


@dataclass
class Cylinder:
    axis: int  # 0, 1, 2: X, Y, Z
    center: tuple[float, float]  # along the two other axes, in the order X, Y, Z
    radius: float
    low: float  # extent along the axis
    high: float
    hole: bool
    rms: float
    turn: float  # degrees of the circle actually seen
    area: float

    @property
    def error(self) -> float:
        return self.rms / math.sqrt(max(1.0, self.area / CORRELATED_MM2 / 2))


@dataclass
class Surface:
    """A triangle mesh and what the detection needs of it."""

    v: np.ndarray
    f: np.ndarray
    center: np.ndarray = field(init=False)
    normal: np.ndarray = field(init=False)
    area: np.ndarray = field(init=False)
    near: csr_matrix = field(init=False)  # triangles sharing an edge

    def __post_init__(self) -> None:
        tri = self.v[self.f]
        cross = np.cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0])
        double = np.linalg.norm(cross, axis=1)
        self.center = tri.mean(axis=1)
        # Some programs write the triangles facing inwards: outwards is away from the middle.
        middle = np.average(self.center, axis=0, weights=double)
        if ((self.center - middle) * cross).sum() < 0:
            self.f, cross = self.f[:, ::-1], -cross
        self.area = double / 2
        n = len(self.f)
        edges = np.sort(np.concatenate([self.f[:, [0, 1]], self.f[:, [1, 2]], self.f[:, [2, 0]]]))
        owner = np.tile(np.arange(n), 3)
        key = edges[:, 0].astype(np.int64) * len(self.v) + edges[:, 1]
        order = np.argsort(key, kind="stable")
        same = np.nonzero(key[order][1:] == key[order][:-1])[0]
        a, b = owner[order][same], owner[order][same + 1]
        ones = np.ones(len(a))
        self.near = coo_matrix((ones, (a, b)), shape=(n, n)).tocsr()
        self.near = (self.near + self.near.T).tocsr()
        # Noise tilts single triangles: average the normals over about half a millimetre.
        size = math.sqrt(max(float(np.median(self.area)), 1e-12))
        smooth = cross.copy()
        for _ in range(int(np.clip(round(0.5 / size), 2, 8))):
            smooth = smooth + self.near @ smooth
        self.normal = smooth / np.maximum(np.linalg.norm(smooth, axis=1), 1e-12)[:, None]

    def turned(self, rotation: np.ndarray) -> Surface:
        return Surface(self.v @ rotation.T, self.f)


def _fit_plane(s: Surface, faces: np.ndarray, outward: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    w = s.area[faces]
    p = s.center[faces]
    mean = (w[:, None] * p).sum(axis=0) / w.sum()
    q = (p - mean) * np.sqrt(w)[:, None]
    _, vectors = np.linalg.eigh(q.T @ q)
    n = vectors[:, 0]
    if n @ outward < 0:
        n = -n
    return n, mean


def _erode(s: Surface, inside: np.ndarray, rings: int) -> np.ndarray:
    """Drop the triangles within ``rings`` of the outline of the region."""
    kept = inside.copy()
    for _ in range(rings):
        outside = (s.near @ (~kept).astype(float)) > 0
        kept &= ~outside
    return kept


def _goes_on(s: Surface, inside: np.ndarray, normal: np.ndarray, rings: int) -> bool:
    """Whether the surface carries on past the region with almost the same slope.

    A face ends on an edge. A strip of a cylinder looks flat too, but its neighbours
    are only a little more tilted.
    """
    grown = inside.copy()
    for _ in range(rings):
        ring = (s.near @ grown.astype(float) > 0) & ~grown
        grown |= ring
    total = float(s.area[ring].sum())
    return total > 0 and float(s.area[ring & (s.normal @ normal > SLOPE)].sum()) > 0.3 * total


def planes(s: Surface, tolerance: float, min_area: float) -> list[Plane]:
    """The flat faces, largest first. ``tolerance``: farthest a point may lie from its plane."""
    rng = np.random.default_rng(0)
    free = np.ones(len(s.f), dtype=bool)
    found: list[Plane] = []
    size = math.sqrt(max(float(np.median(s.area)), 1e-12))
    rings = int(np.clip(round(0.6 / size), 1, 8))
    for _ in range(2 * MAX_PLANES):
        left = np.nonzero(free)[0]
        if s.area[left].sum() < min_area:
            break
        weight = s.area[left] / s.area[left].sum()
        sample = rng.choice(left, size=SAMPLE, p=weight)
        seeds = sample[:SEEDS]
        slopes = s.normal[seeds]
        height = (s.center[seeds] * slopes).sum(axis=1)
        on = np.abs(s.center[sample] @ slopes.T - height) < tolerance
        gathered = (on & (s.normal[sample] @ slopes.T > FLAT)).sum(axis=0)
        seed = seeds[int(np.argmax(gathered))]
        n, middle = s.normal[seed], s.center[seed]
        member = np.zeros(len(s.f), dtype=bool)
        for _ in range(4):
            member = free & (np.abs((s.center - middle) @ n) < tolerance) & (s.normal @ n > FLAT)
            if not member.any():
                break
            n, middle = _fit_plane(s, np.nonzero(member)[0], n)
        area = float(s.area[member].sum())
        if area < min_area:
            # The best seed was not a face: everything left is curved or small.
            break
        free &= ~member
        if _goes_on(s, member, n, rings + 1):
            continue
        core = _erode(s, member, rings)
        if s.area[core].sum() < min_area / 4:
            continue
        faces = np.nonzero(core)[0]
        for _ in range(3):  # trimmed: a chip or a label does not pull the face
            n, middle = _fit_plane(s, faces, n)
            gap = (s.center[faces] - middle) @ n
            spread = float(np.sqrt(np.average(gap**2, weights=s.area[faces])))
            kept = np.abs(gap - np.median(gap)) < max(3 * spread, 1e-4)
            if kept.all():
                break
            faces = faces[kept]
        gap = (s.center[faces] - middle) @ n
        rms = float(np.sqrt(np.average(gap**2, weights=s.area[faces])))
        found.append(Plane(n, middle, area, rms, faces))
    found.sort(key=lambda p: -p.area)
    return found


def square_up(found: list[Plane]) -> np.ndarray | None:
    """Rotation (small) that puts the main faces along the axes, or None without faces.

    The part keeps its general orientation: each face goes to the axis it is closest to.
    """
    if not found:
        return None
    first = found[0].normal
    second = next((p.normal for p in found[1:] if abs(p.normal @ first) < 0.05), None)
    i = int(np.argmax(np.abs(first)))
    a = first * np.sign(first[i])
    if second is None:
        # One direction only: turn the least.
        other = np.eye(3)[(i + 1) % 3]
        second = other - (other @ a) * a
    j = int(np.argmax(np.where(np.arange(3) == i, 0, np.abs(second))))
    b = second * np.sign(second[j])
    b = b - (b @ a) * a
    b /= np.linalg.norm(b)
    k = 3 - i - j
    rows = np.zeros((3, 3))
    rows[i], rows[j] = a, b
    c = np.cross(a, b)
    rows[k] = c if (i, j, k) in ((0, 1, 2), (1, 2, 0), (2, 0, 1)) else -c
    return rows


def _fit_circle(p: np.ndarray, w: np.ndarray) -> tuple[np.ndarray, float]:
    """Least squares on the distances to the circle, from the algebraic solution."""
    m = np.average(p, axis=0, weights=w)
    q = p - m
    root = np.sqrt(w)
    a = np.column_stack([2 * q, np.ones(len(q))]) * root[:, None]
    x, *_ = np.linalg.lstsq(a, (q**2).sum(axis=1) * root, rcond=None)
    c, r = x[:2], math.sqrt(max(float(x[2] + x[0] ** 2 + x[1] ** 2), 1e-12))
    for _ in range(8):
        gap = q - c
        dist = np.maximum(np.linalg.norm(gap, axis=1), 1e-9)
        jac = np.column_stack([-gap / dist[:, None], -np.ones(len(q))]) * root[:, None]
        step, *_ = np.linalg.lstsq(jac, -(dist - r) * root, rcond=None)
        c, r = c + step[:2], r + float(step[2])
    return c + m, r


def cylinders(s: Surface, flat: list[Plane], tolerance: float) -> list[Cylinder]:
    """Round walls parallel to X, Y or Z, once the part is squared up."""
    used = np.zeros(len(s.f), dtype=bool)
    for p in flat:
        used |= (np.abs(s.center @ p.normal - p.offset) < tolerance) & (s.normal @ p.normal > FLAT)
    out: list[Cylinder] = []
    for axis in range(3):
        u, v = [k for k in range(3) if k != axis]
        wall = ~used & (np.abs(s.normal[:, axis]) < 0.25)
        idx = np.nonzero(wall)[0]
        if not len(idx):
            continue
        count, label = connected_components(s.near[idx][:, idx], directed=False)
        area = np.bincount(label, weights=s.area[idx], minlength=count)
        for one in np.nonzero(area > 2.0)[0]:
            faces = idx[label == one]
            p, w = s.center[faces][:, [u, v]], s.area[faces]
            n = s.normal[faces][:, [u, v]]
            c, r = _fit_circle(p, w)
            for _ in range(3):
                gap = np.linalg.norm(p - c, axis=1) - r
                keep = np.abs(gap - np.median(gap)) < max(
                    3 * float(np.sqrt(np.average(gap**2, weights=w))), 1e-4
                )
                if keep.all() or keep.sum() < 12:
                    break
                p, w, n = p[keep], w[keep], n[keep]
                faces = faces[keep]
                c, r = _fit_circle(p, w)
            gap = np.linalg.norm(p - c, axis=1) - r
            rms = float(np.sqrt(np.average(gap**2, weights=w)))
            radial = (p - c) / np.maximum(np.linalg.norm(p - c, axis=1), 1e-9)[:, None]
            facing = np.average((radial * n).sum(axis=1), weights=w)
            angle = np.degrees(np.arctan2(radial[:, 1], radial[:, 0]))
            turn = 10.0 * len(np.unique(np.floor(angle / 10)))
            if rms > max(tolerance, 0.05 * r) or abs(facing) < 0.85 or turn < 200 or r > 200:
                continue
            along = s.center[faces][:, axis]
            out.append(
                Cylinder(
                    axis=axis,
                    center=(float(c[0]), float(c[1])),
                    radius=float(r),
                    low=float(along.min()),
                    high=float(along.max()),
                    hole=bool(facing < 0),
                    rms=rms,
                    turn=min(turn, 360.0),
                    area=float(w.sum()),
                )
            )
    out.sort(key=lambda c: (c.axis, not c.hole, round(c.center[0], 1), round(c.center[1], 1)))
    return out


def dimensions(found: list[Plane]) -> list[dict[str, Any]]:
    """For each axis, the faces square to it, and the distance between the outermost two."""
    out: list[dict[str, Any]] = []
    for axis, name in enumerate("xyz"):
        square = [p for p in found if abs(p.normal[axis]) > SQUARE]
        if not square:
            continue
        # At the middle of each face: opposite faces are never quite parallel.
        square.sort(key=lambda p: float(p.point[axis]))
        at = [float(p.point[axis]) for p in square]
        entry: dict[str, Any] = {
            "axis": name,
            "levels": [
                {
                    "at": x,
                    "faces": "+" if p.normal[axis] > 0 else "-",
                    "area_mm2": p.area,
                    "error_mm": p.error,
                    "rms_mm": p.rms,
                }
                for x, p in zip(at, square, strict=True)
            ],
        }
        if square[0].normal[axis] < 0 < square[-1].normal[axis]:
            entry["size_mm"] = at[-1] - at[0]
            entry["error_mm"] = math.hypot(square[0].error, square[-1].error)
        out.append(entry)
    return out


@dataclass
class Measured:
    rotation: np.ndarray  # from the frame of the triangles given to the squared-up one
    surface: Surface  # squared up
    planes: list[Plane]
    cylinders: list[Cylinder]

    @property
    def dimensions(self) -> list[dict[str, Any]]:
        return dimensions(self.planes)

    def size(self, axis: str) -> float | None:
        """Distance between the outermost faces square to an axis, if both were seen."""
        for d in self.dimensions:
            if d["axis"] == axis:
                return d.get("size_mm")
        return None

    def top(self) -> float | None:
        """Height of the highest horizontal face."""
        up = [float(p.point[2]) for p in self.planes if p.normal[2] > SQUARE]
        return max(up) if up else None

    def scaled(self, k: float) -> Measured:
        s = self.surface
        s.v, s.center, s.area = s.v * k, s.center * k, s.area * k * k
        for p in self.planes:
            p.point, p.rms, p.area = p.point * k, p.rms * k, p.area * k * k
        for c in self.cylinders:
            c.center = (c.center[0] * k, c.center[1] * k)
            c.radius, c.low, c.high, c.rms = c.radius * k, c.low * k, c.high * k, c.rms * k
            c.area *= k * k
        return self

    def moved(self, by: np.ndarray) -> Measured:
        s = self.surface
        s.v, s.center = s.v + by, s.center + by
        for p in self.planes:
            p.point = p.point + by
        for c in self.cylinders:
            u, w = [k for k in range(3) if k != c.axis]
            c.center = (c.center[0] + float(by[u]), c.center[1] + float(by[w]))
            c.low, c.high = c.low + float(by[c.axis]), c.high + float(by[c.axis])
        return self


def measure(v: np.ndarray, f: np.ndarray, tolerance: float = 0.15) -> Measured:
    """Find the faces and holes of a mesh in millimetres, roughly along its axes already."""
    s = Surface(v, f)
    longest = float(np.max(v.max(axis=0) - v.min(axis=0)))
    min_area = max(4.0, (0.05 * longest) ** 2)
    found = planes(s, tolerance, min_area)
    rotation = square_up(found)
    if rotation is None:
        return Measured(np.eye(3), s, [], cylinders(s, [], tolerance))
    s = Surface(v @ rotation.T, f)
    for p in found:
        p.normal, p.point = rotation @ p.normal, rotation @ p.point
    return Measured(rotation, s, found, cylinders(s, found, tolerance))


def report(m: Measured) -> dict[str, Any]:
    """The dimensions for the studio, rounded to the micrometre. ``error_mm`` is the standard
    error of the fit alone: the scale of the scan comes on top, in proportion to the length."""

    def r(x: Any) -> Any:
        return round(float(x), 3)

    sizes = []
    for d in m.dimensions:
        entry = {"axis": d["axis"], "levels": [{**x, "at": r(x["at"])} for x in d["levels"]]}
        for x in entry["levels"]:
            x["area_mm2"] = round(x["area_mm2"], 1)
            x["error_mm"], x["rms_mm"] = r(x["error_mm"]), r(x["rms_mm"])
        if "size_mm" in d:
            entry["size_mm"], entry["error_mm"] = r(d["size_mm"]), r(d["error_mm"])
        sizes.append(entry)
    rounds = [
        {
            "kind": "hole" if c.hole else "boss",
            "axis": "xyz"[c.axis],
            "center": [r(c.center[0]), r(c.center[1])],
            "d": r(2 * c.radius),
            "from": r(c.low),
            "to": r(c.high),
            "error_mm": r(c.error),
            "turn_deg": c.turn,
        }
        for c in m.cylinders
    ]
    return {"dimensions": sizes, "rounds": rounds}


def snap(m: Measured, vertices: np.ndarray, reach: float) -> np.ndarray:
    """Move the vertices of the repaired envelope back onto the scan.

    A vertex within ``reach`` of fitted faces or round walls goes exactly on them (on
    their edge when there are several); the others go to the nearest point of the scan.
    """
    out = vertices.copy()
    s = m.surface
    tree = cKDTree(s.center)
    dist, near = tree.query(vertices)
    close = dist < 2 * reach
    # Point of the scan nearest along its local normal: no step from triangle to triangle.
    n = s.normal[near]
    out[close] -= (((vertices - s.center[near]) * n).sum(axis=1)[:, None] * n)[close]
    flat: list[tuple[np.ndarray, Plane]] = []
    for p in m.planes:
        candidate = np.nonzero(np.abs(vertices @ p.normal - p.offset) < reach)[0]
        if not len(candidate):
            continue
        d, _ = cKDTree(s.center[p.faces]).query(vertices[candidate])
        flat.append((candidate[d < 2.5 * reach], p))
    for _ in range(12):  # alternate projections: converges to the edge between two faces
        for index, p in flat:
            out[index] -= (out[index] @ p.normal - p.offset)[:, None] * p.normal
    for c in m.cylinders:
        u, v = [k for k in range(3) if k != c.axis]
        gap = out[:, [u, v]] - np.array(c.center)
        r = np.linalg.norm(gap, axis=1)
        inside = (vertices[:, c.axis] > c.low - reach) & (vertices[:, c.axis] < c.high + reach)
        index = np.nonzero((np.abs(r - c.radius) < reach) & inside & (r > 1e-6))[0]
        moved = np.array(c.center) + gap[index] * (c.radius / r[index])[:, None]
        out[index[:, None], [u, v]] = moved
    return out


def cut_holes(m: Measured, solid: m3d.Manifold, floor: float, reach: float) -> m3d.Manifold:
    """Open the measured holes again: the repair closes those that reach the unseen side."""
    for c in m.cylinders:
        if not c.hole:
            continue
        through = c.axis == 2 and c.low - floor < reach
        low = floor - 1 if through else c.low
        if c.high - low <= 0:
            continue
        # Its corners outside, its sides inside: the same area as the true circle.
        n = 48
        r = c.radius * math.sqrt(2 * math.pi / n / math.sin(2 * math.pi / n))
        drill = m3d.Manifold.cylinder(c.high + reach / 4 - low, r, r, n).translate((0, 0, low))
        a, b = c.center
        if c.axis == 0:  # Z -> X, X -> Y, Y -> Z
            drill = drill.transform(np.array([[0, 0, 1, 0], [1, 0, 0, a], [0, 1, 0, b]], float))
        elif c.axis == 1:  # Z -> Y, Y -> X, X -> Z
            drill = drill.transform(np.array([[0, 1, 0, a], [0, 0, 1, 0], [1, 0, 0, b]], float))
        else:
            drill = drill.translate((a, b, 0))
        solid = solid - drill
    return solid
