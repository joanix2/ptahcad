"""Panels of a finger-jointed box, in millimetres.

Five kinds of lid, as in the browser generator:

* ``tray``: the box is cut horizontally into a bottom part and a lid part; both
  are open trays of five panels joined by fingers, and the hinges are screwed
  flat on the back, across the cut;
* ``living``: the back panel bends over the top through a field of slits
  (living hinge) and becomes the lid;
* ``metal``: a flat lid on two to four metal hinges screwed to the back;
* ``closed``: a closed cube, six panels;
* ``none``: an open box, five panels.

Coordinates of a panel: x along its width, y along its
height, origin at a corner; edges run counter-clockwise from the bottom edge.
Ported from the browser generator ``box-generator/index.html``.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

Point = tuple[float, float]
Polygon = list[Point]


@dataclass(frozen=True, slots=True)
class Run:
    """A stretch ``[a, b]`` of an edge, pushed inwards by ``depth``.

    With ``arc = (c, r)`` the stretch is a round notch: a half circle of radius
    ``r`` centred at ``c`` on the edge, cut into the panel.
    """

    a: float
    b: float
    depth: float
    arc: tuple[float, float] | None = None


@dataclass(frozen=True, slots=True)
class Hole:
    x: float
    y: float
    r: float


LIDS = ("tray", "living", "metal", "closed", "none")
GRIPS = ("hole", "notch", "none")


@dataclass(frozen=True, slots=True)
class BoxSpec:
    """Every dimension in millimetres.

    Give ``inner`` (inside of the box) or ``outer`` (outside); ``lid_height`` is
    the outside height of the lid part of a ``tray`` lid.
    """

    inner: tuple[float, float, float] | None = None
    thickness: float = 3.0
    lid_height: float | None = None
    finger: float = 10.0
    kerf: float = 0.1
    hinges: int = 2
    hinge_hole: float = 2.2
    hinge_spacing: float = 10.0
    hinge_offset: float = 4.0  # from the cut line to the hole centres
    hinge_height: float = 14.5  # both leaves, opened flat
    hinge_diameter: float = 3.0  # knuckle
    window_margin: float | None = None
    window_radius: float = 8.0
    plexi_overlap: float = 10.0
    handle_hole: float | None = None
    handle_holes: int = 1
    handle_spacing: float = 32.0
    sheet: tuple[float, float] = (420.0, 297.0)
    gap: float = 3.0
    labels: bool = False
    outer: tuple[float, float, float] | None = None
    lid: str = "tray"
    grip: str | None = None  # None: a hole when handle_hole is given, else nothing
    notch_width: float = 30.0
    bend_radius: float = 12.0  # living hinge
    slit_pitch: float = 1.6
    slit_length: float = 20.0
    slit_bridge: float = 3.0

    @property
    def grip_kind(self) -> str:
        if self.grip is not None:
            return self.grip
        return "hole" if self.handle_hole is not None else "none"


@dataclass(slots=True)
class Panel:
    id: str
    name: str
    w: float
    h: float
    edges: list[list[Run]]
    lid: bool
    holes: list[Hole] = field(default_factory=list)
    cutouts: list[Polygon] = field(default_factory=list)
    window_radius: float = 0.0
    poly: Polygon = field(default_factory=list)
    fillets: list[tuple[float, float, float]] = field(default_factory=list)  # corner x, y, r
    slits: list[tuple[float, float, float, float]] = field(default_factory=list)  # x0 y0 x1 y1
    host: bool = True  # small panels may be nested inside its first cut-out (a window)


@dataclass(slots=True)
class BoxModel:
    outer: tuple[float, float, float]
    bottom_height: float
    lid_height: float
    panels: list[Panel]
    hinge_x: list[float]
    warnings: list[str] = field(default_factory=list)
    plexi: tuple[float, float] | None = None  # size of the plate under the window
    lid: str = "tray"


def fingers(a: float, b: float, fw: float, even_in: bool, t: float) -> list[Run]:
    """An odd number of fingers over ``[a, b]``, at least three when they fit."""
    length = b - a
    if length <= 1e-6:
        return []
    n = max(1, round(length / fw))
    if n % 2 == 0:
        n = n + 1 if length / fw > n else n - 1
    n = max(n, 1)
    if n < 3 and length >= 3 * max(2.0, 0.8 * t):
        n = 3
    w = length / n
    return [
        Run(a + i * w, a + (i + 1) * w, t if (i % 2 == 0) == even_in else 0.0) for i in range(n)
    ]


def _plain(a: float, b: float, d: float = 0.0) -> list[Run]:
    return [Run(a, b, d)] if b > a + 1e-9 else []


def outline(p: Panel) -> Polygon:
    """The closed outline of a panel from its four edges."""
    lengths = [p.w, p.h, p.w, p.h]
    corners = [(0.0, 0.0), (p.w, 0.0), (p.w, p.h), (0.0, p.h)]
    dirs = [(1, 0), (0, 1), (-1, 0), (0, -1)]
    normals = [(0, 1), (-1, 0), (0, -1), (1, 0)]

    def rev(r: Run, length: float) -> Run:
        arc = None if r.arc is None else (length - r.arc[0], r.arc[1])
        return Run(length - r.b, length - r.a, r.depth, arc)

    runs = [
        edge if k < 2 else [rev(r, lengths[k]) for r in edge][::-1]
        for k, edge in enumerate(p.edges)
    ]
    pts: Polygon = []
    for k in range(4):
        prev, nxt = runs[(k + 3) % 4], runs[(k + 1) % 4]
        start = prev[-1].depth if prev else 0.0
        end = nxt[0].depth if nxt else 0.0
        cx, cy = corners[k]
        (dx, dy), (nx, ny) = dirs[k], normals[k]
        for r in runs[k]:
            a, b = max(r.a, start), min(r.b, lengths[k] - end)
            if b < a - 1e-9:
                continue
            if r.arc is not None:
                c, rad = r.arc
                for j in range(25):
                    pos = a + (b - a) * j / 24
                    dep = math.sqrt(max(0.0, rad * rad - (pos - c) ** 2))
                    pts.append((cx + dx * pos + nx * dep, cy + dy * pos + ny * dep))
                continue
            for pos in (a, b):
                pts.append((cx + dx * pos + nx * r.depth, cy + dy * pos + ny * r.depth))
    out = clean(pts)
    for fx, fy, fr in p.fillets:
        out = fillet(out, fx, fy, fr)
    return clean(out)


def fillet(poly: Polygon, x: float, y: float, r: float) -> Polygon:
    """Round the corner of ``poly`` at ``(x, y)`` with radius ``r``."""
    i = next((k for k, q in enumerate(poly) if abs(q[0] - x) < 1e-6 and abs(q[1] - y) < 1e-6), -1)
    if i < 0 or r <= 0.05:
        return poly
    a, b, c = poly[i - 1], poly[i], poly[(i + 1) % len(poly)]

    def unit(vx: float, vy: float) -> Point:
        length = math.hypot(vx, vy)
        return (vx / length, vy / length)

    di = unit(b[0] - a[0], b[1] - a[1])
    do = unit(c[0] - b[0], c[1] - b[1])
    p1 = (b[0] - di[0] * r, b[1] - di[1] * r)
    p2 = (b[0] + do[0] * r, b[1] + do[1] * r)
    centre = (p1[0] + do[0] * r, p1[1] + do[1] * r)
    a1 = math.atan2(p1[1] - centre[1], p1[0] - centre[0])
    da = math.atan2(p2[1] - centre[1], p2[0] - centre[0]) - a1
    while da > math.pi:
        da -= 2 * math.pi
    while da <= -math.pi:
        da += 2 * math.pi
    arc = [
        (centre[0] + r * math.cos(a1 + da * j / 16), centre[1] + r * math.sin(a1 + da * j / 16))
        for j in range(17)
    ]
    return [*poly[:i], *arc, *poly[i + 1 :]]


def notch_edge(length: float, r: float) -> list[Run]:
    """A plain edge with a round finger notch of radius ``r`` in its middle."""
    c = length / 2
    return [Run(0, c - r, 0.0), Run(c - r, c + r, 0.0, (c, r)), Run(c + r, length, 0.0)]


def flex_slits(
    width: float, v0: float, length: float, *, pitch: float, cut: float, bridge: float
) -> list[tuple[float, float, float, float]]:
    """Staggered slits of a living hinge across ``width``, from ``v0`` over ``length``."""
    slits: list[tuple[float, float, float, float]] = []
    rows = max(2, round(length / pitch))
    step, per = length / rows, cut + bridge
    for i in range(rows + 1):
        v = v0 + i * step
        x = bridge / 2 - (i % 2) * per / 2
        while x < width:
            a, b = max(0.0, x), min(width, x + cut)
            if b - a > 1:
                slits.append((a, v, b, v))
            x += per
    return slits


def clean(points: Polygon) -> Polygon:
    """Drop repeated points and points in the middle of a straight run."""
    out: Polygon = []
    for q in points:
        if not out or math.dist(q, out[-1]) > 1e-6:
            out.append(q)
    if len(out) > 1 and math.dist(out[0], out[-1]) < 1e-6:
        out.pop()
    changed = True
    while changed:
        changed = False
        for i in range(len(out)):
            if len(out) <= 3:
                break
            a, b, c = out[i - 1], out[i], out[(i + 1) % len(out)]
            cross = (b[0] - a[0]) * (c[1] - b[1]) - (b[1] - a[1]) * (c[0] - b[0])
            dot = (b[0] - a[0]) * (c[0] - b[0]) + (b[1] - a[1]) * (c[1] - b[1])
            if abs(cross) < 1e-9 and dot >= 0:
                del out[i]
                changed = True
                break
    return out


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


def rounded_rect(x0: float, y0: float, x1: float, y1: float, r: float) -> Polygon:
    r = max(0.0, min(r, (x1 - x0) / 2, (y1 - y0) / 2))
    if r < 0.05:
        return [(x0, y0), (x1, y0), (x1, y1), (x0, y1)]
    pts: Polygon = []
    for cx, cy, a0 in (
        (x1 - r, y0 + r, -90),
        (x1 - r, y1 - r, 0),
        (x0 + r, y1 - r, 90),
        (x0 + r, y0 + r, 180),
    ):
        for j in range(9):
            a = math.radians(a0 + 90 * j / 8)
            pts.append((cx + r * math.cos(a), cy + r * math.sin(a)))
    return clean(pts)


def area(poly: Polygon) -> float:
    s = 0.0
    for i, a in enumerate(poly):
        b = poly[(i + 1) % len(poly)]
        s += a[0] * b[1] - a[1] * b[0]
    return s / 2


def outer_size(spec: BoxSpec) -> tuple[float, float, float]:
    """Outside size of the box: ``outer`` as given, or ``inner`` plus the walls."""
    if spec.outer is not None:
        return spec.outer
    assert spec.inner is not None
    t = spec.thickness
    walls = 1 if spec.lid == "none" else 2
    return (spec.inner[0] + 2 * t, spec.inner[1] + 2 * t, spec.inner[2] + walls * t)


# The browser generator started the vertical fingers of the front and back "in",
# which left each t x t corner square attached by a single vertex: it fell off
# when cut, and every box had eight cube-shaped holes at its corners. Starting
# them "out" gives the corner to the front and back panels (laser.box does the
# same); False reproduces the browser generator.
SOLID_CORNERS = True


class _Edges:
    """Finger patterns of one box: bottom, wall and side edges."""

    def __init__(self, t: float, fw: float) -> None:
        self.t, self.fw = t, fw

    def fr(self, a: float, b: float, even: bool) -> list[Run]:
        return fingers(a, b, self.fw, even, self.t)

    def bt(self, length: float) -> list[Run]:
        t = self.t
        return [*_plain(0, t, t), *self.fr(t, length - t, False), *_plain(length - t, length, t)]

    def wh(self, length: float) -> list[Run]:
        t = self.t
        return [*_plain(0, t, 0), *self.fr(t, length - t, True), *_plain(length - t, length, 0)]

    def sh(self, length: float) -> list[Run]:
        t = self.t
        return [*_plain(0, t, t), *self.fr(t, length - t, True), *_plain(length - t, length, t)]

    def fv(self, top: float, joined: float | None = None) -> list[Run]:
        ze = top if joined is None else joined
        return [*_plain(0, self.t, 0), *self.fr(self.t, ze, not SOLID_CORNERS), *_plain(ze, top, 0)]

    def sv(self, top: float, joined: float | None = None) -> list[Run]:
        t = self.t
        ze = top if joined is None else joined
        return [*_plain(0, t, t), *self.fr(t, ze, SOLID_CORNERS), *_plain(ze, top, t)]


def _hinge_x(spec: BoxSpec, lx: float) -> list[float]:
    n = max(0, min(4, spec.hinges))
    margin = max(spec.thickness + spec.hinge_spacing / 2 + 6, lx * 0.18)
    if n == 0:
        return []
    if n == 1:
        return [lx / 2]
    return [margin + (lx - 2 * margin) * i / (n - 1) for i in range(n)]


def _hinge_holes(spec: BoxSpec, xs: list[float], y: float) -> list[Hole]:
    return [
        Hole(x + s * spec.hinge_spacing / 2, y, spec.hinge_hole / 2) for x in xs for s in (-1, 1)
    ]


def build_box(spec: BoxSpec) -> BoxModel:
    """The panels of the box and its lid, with hinge, handle and window holes."""
    model = _build_tray(spec) if spec.lid == "tray" else _build_other(spec)
    for p in model.panels:
        p.poly = outline(p)
    top = next((p for p in model.panels if p.id in {"lid_top", "lid", "top"}), None)
    _grip(model, top, spec)
    _window(model, top, spec)
    return model


def _build_tray(spec: BoxSpec) -> BoxModel:
    t, fw = spec.thickness, spec.finger
    lx, wy, hz = outer_size(spec)
    lid_height = spec.lid_height if spec.lid_height is not None else 30.0
    hl = max(t + 1, min(lid_height, hz - t - 1))
    hb = hz - hl
    warn: list[str] = []
    e = _Edges(t, fw)
    hinge_x = _hinge_x(spec, lx)
    n = len(hinge_x)
    margin = max(t + spec.hinge_spacing / 2 + 6, lx * 0.18)
    if lx - 2 * t < fw or wy - 2 * t < fw:
        warn.append("an inside dimension is smaller than one finger: reduce 'finger'")
    if hl < t + 3 * max(2.0, 0.8 * t):
        warn.append("the lid is too low for the finger size")
    if n and spec.hinge_offset + spec.hinge_hole / 2 + 0.5 > spec.hinge_height / 2:
        warn.append("the hinge holes fall outside the leaves: reduce 'hinge_offset'")
    if n and spec.hinge_offset + spec.hinge_hole / 2 + 0.5 > min(hl, hb) - t:
        warn.append("the hinge holes reach the top or the bottom panel: raise the lid")
    if n > 1 and lx - 2 * margin < spec.hinge_spacing:
        warn.append("the box is too short for this number of hinges")

    panels: list[Panel] = []
    notch = spec.grip_kind == "notch"

    def part(height: float, lid: bool) -> None:
        pre = "lid_" if lid else ""

        def label(bottom_name: str, lid_name: str) -> str:
            return lid_name if lid else bottom_name

        panels.append(
            Panel(
                pre + "bottom" if not lid else "lid_top",
                label("Fond", "Dessus"),
                lx,
                wy,
                [e.bt(lx), e.bt(wy), e.bt(lx), e.bt(wy)],
                lid,
            )
        )
        top_edge = _plain(0, lx)
        if lid and notch:
            r = min(spec.notch_width / 2, height - t - 2, lx / 4)
            if r < spec.notch_width / 2 - 0.01:
                warn.append(f"the notch is narrowed to {2 * r:.1f} mm to fit in the lid")
            if r > 1.5:
                top_edge = notch_edge(lx, r)
        panels.append(
            Panel(
                pre + "front",
                label("Façade", "Couvercle avant"),
                lx,
                height,
                [e.wh(lx), e.fv(height), top_edge, e.fv(height)],
                lid,
            )
        )
        panels.append(
            Panel(
                pre + "back",
                label("Dos", "Couvercle arrière"),
                lx,
                height,
                [e.wh(lx), e.fv(height), _plain(0, lx), e.fv(height)],
                lid,
                _hinge_holes(spec, hinge_x, height - spec.hinge_offset),
            )
        )
        for side, name in (
            ("left", ("Côté gauche", "Couvercle gauche")),
            ("right", ("Côté droit", "Couvercle droit")),
        ):
            panels.append(
                Panel(
                    pre + side,
                    label(*name),
                    wy,
                    height,
                    [e.sh(wy), e.sv(height), _plain(0, wy), e.sv(height)],
                    lid,
                )
            )

    part(hb, lid=False)
    part(hl, lid=True)
    return BoxModel((lx, wy, hz), hb, hl, panels, hinge_x, warn, lid="tray")


def _build_other(spec: BoxSpec) -> BoxModel:
    """Open, closed, living-hinge and metal-hinge boxes (no cut across the walls)."""
    t, fw, mode = spec.thickness, spec.finger, spec.lid
    closed, has_lid = mode == "closed", mode in {"living", "metal"}
    lx, wy, hz = outer_size(spec)
    hw = hz - t if has_lid else hz  # height of the walls
    z_top = hz - t if closed else hw  # where the fingers of the walls stop
    warn: list[str] = []
    e = _Edges(t, fw)
    notch = spec.grip_kind == "notch"
    if lx - 2 * t < fw or wy - 2 * t < fw or hw - t < fw:
        warn.append("an inside dimension is smaller than one finger: reduce 'finger'")
    if fw < t:
        warn.append("fingers narrower than the plywood are fragile")

    panels: list[Panel] = [
        Panel("bottom", "Fond", lx, wy, [e.bt(lx), e.bt(wy), e.bt(lx), e.bt(wy)], False)
    ]
    hf = hz if closed else hw
    panels.append(
        Panel(
            "front",
            "Façade",
            lx,
            hf,
            [e.wh(lx), e.fv(hf, z_top), e.wh(lx) if closed else _plain(0, lx), e.fv(hf, z_top)],
            False,
        )
    )
    side_back = e.sv(hf, z_top)
    fillets: list[tuple[float, float, float]] = []
    zc = flex = lid_len = 0.0
    if mode == "living":
        r = spec.bend_radius
        zc = hw + t / 2 - r
        flex = math.pi * r / 2
        lid_len = wy - t / 2 - r
        if r < t:
            warn.append("bend radius below the plywood thickness: the hinge may break")
        if zc < t + fw:
            warn.append("bend radius too large for this box height")
        if lid_len < 10:
            warn.append("bend radius too large for this box depth")
        zc = max(zc, t + 1)
        side_back = e.sv(hw, zc)
        fillets = [(wy - t, hw, max(0.0, r - t / 2))]
    side_top = e.sh(wy) if closed else _plain(0, wy)
    for side, name in (("left", "Côté gauche"), ("right", "Côté droit")):
        panels.append(
            Panel(
                side,
                name,
                wy,
                hf,
                [e.sh(wy), side_back, side_top, e.sv(hf, z_top)],
                False,
                fillets=list(fillets),
            )
        )
    hinge_x: list[float] = []
    if mode == "living":
        total = zc + flex + max(lid_len, 1.0)
        top_edge = (
            notch_edge(lx, min(spec.notch_width / 2, lx / 4, lid_len / 2))
            if notch
            else _plain(0, lx)
        )
        panels.append(
            Panel(
                "back",
                "Dos et couvercle",
                lx,
                total,
                [e.wh(lx), e.fv(total, zc), top_edge, e.fv(total, zc)],
                False,
                slits=flex_slits(
                    lx,
                    zc,
                    flex,
                    pitch=spec.slit_pitch,
                    cut=spec.slit_length,
                    bridge=spec.slit_bridge,
                ),
            )
        )
    else:
        back = Panel(
            "back",
            "Dos",
            lx,
            hf,
            [e.wh(lx), e.fv(hf, z_top), e.wh(lx) if closed else _plain(0, lx), e.fv(hf, z_top)],
            False,
        )
        panels.append(back)
        if mode == "metal":
            hinge_x = _hinge_x(spec, lx) or [lx / 2]
            margin = max(t + spec.hinge_spacing / 2 + 6, lx * 0.18)
            back.holes = _hinge_holes(spec, hinge_x, hw - spec.hinge_offset)
            front = (
                notch_edge(lx, min(spec.notch_width / 2, lx / 4, wy / 3))
                if notch
                else _plain(0, lx)
            )
            panels.append(
                Panel(
                    "lid",
                    "Couvercle",
                    lx,
                    wy,
                    [front, _plain(0, wy), _plain(0, lx), _plain(0, wy)],
                    True,
                    _hinge_holes(spec, hinge_x, wy - spec.hinge_offset),
                )
            )
            if spec.hinge_offset < spec.hinge_hole / 2 + 1:
                warn.append("the hinge holes are too close to the edge")
            if len(hinge_x) > 1 and lx - 2 * margin < spec.hinge_spacing:
                warn.append("the box is too short for this number of hinges")
    if closed:
        panels.append(
            Panel("top", "Couvercle", lx, wy, [e.bt(lx), e.bt(wy), e.bt(lx), e.bt(wy)], True)
        )
    return BoxModel((lx, wy, hz), hw, hz - hw, panels, hinge_x, warn, lid=mode)


def _grip(model: BoxModel, top: Panel | None, spec: BoxSpec) -> None:
    """Hole(s) for a printed knob on the lid, in front of the window if any."""
    if spec.grip_kind != "hole" or spec.handle_hole is None:
        return
    r, t = spec.handle_hole / 2, spec.thickness
    count = max(1, min(2, spec.handle_holes))
    window = spec.window_margin
    if model.lid == "living":
        target = next(p for p in model.panels if p.id == "back")
        y = target.h - max(12.0, 3 * r)
    elif top is None:
        model.warnings.append("an open box has no lid for the handle hole")
        return
    else:
        target = top
        y = max(window / 2, t + r + 2) if window is not None else top.h / 2
        if window is not None and y + r > window - 1.5:
            model.warnings.append("the handle hole is too close to the window: raise the margin")
    xs = (
        [target.w / 2]
        if count == 1
        else [target.w / 2 - spec.handle_spacing / 2, target.w / 2 + spec.handle_spacing / 2]
    )
    target.holes.extend(Hole(x, y, r) for x in xs)


def _window(model: BoxModel, top: Panel | None, spec: BoxSpec) -> None:
    """A rounded window in the lid top and the size of the acrylic plate under it."""
    m = spec.window_margin
    if m is None:
        return
    if top is None:
        model.warnings.append("this box has no flat lid for a window")
        return
    x0, y0, x1, y1 = m, m, top.w - m, top.h - m
    if x1 - x0 < 10 or y1 - y0 < 10:
        model.warnings.append("the window margin is too large for this lid")
        return
    if model.lid == "metal" and y1 > top.h - spec.hinge_offset - spec.hinge_hole:
        model.warnings.append("the window reaches the hinge holes: raise the margin")
    top.cutouts = [rounded_rect(x0, y0, x1, y1, spec.window_radius)]
    top.window_radius = min(spec.window_radius, (x1 - x0) / 2, (y1 - y0) / 2)
    t = spec.thickness
    inside = (top.w, top.h) if model.lid == "metal" else (top.w - 2 * t, top.h - 2 * t)
    model.plexi = (
        min(x1 - x0 + 2 * spec.plexi_overlap, inside[0]),
        min(y1 - y0 + 2 * spec.plexi_overlap, inside[1]),
    )
