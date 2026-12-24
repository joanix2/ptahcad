"""Place the panels on rectangular sheets (bottom-left packing, best of many orders).

Panels are bounding rectangles, rotated by 90 degrees when that helps; a small
panel may go inside the window cut-out of another one. Deterministic: the
shuffled orders come from a fixed linear congruential generator.
"""

from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import dataclass, field

from ptahcad.laser.panel import Hole, Panel, Polygon, area, offset

SHEET_MARGIN = 4.0  # mm kept free along the sheet border
Rect = tuple[float, float, float, float]


@dataclass(slots=True)
class Orientation:
    w: float
    h: float
    rotated: bool
    free: Rect | None  # free area inside the window, in placed coordinates
    half_turn: bool = False  # turned upside down on top of that


@dataclass(slots=True)
class Item:
    panel: Panel
    poly: Polygon  # outline offset by half the kerf
    holes: list[Hole]
    cuts: list[Polygon]
    bounds: Rect
    orientations: list[Orientation]
    box_area: float
    net_area: float
    slits: list[tuple[float, float, float, float]] = field(default_factory=list)
    marks: list[Polygon] = field(default_factory=list)

    @classmethod
    def of(
        cls, panel: Panel, sheet: tuple[float, float], kerf: float, gap: float
    ) -> tuple[Item, bool]:
        """The panel with the kerf added, and whether it fits the sheet."""
        return _item(panel, sheet, kerf, gap)


@dataclass(slots=True)
class Placed:
    item: Item
    x: float
    y: float
    o: Orientation

    @property
    def w(self) -> float:
        return self.o.w

    @property
    def h(self) -> float:
        return self.o.h

    def free(self) -> Rect | None:
        u = self.o.free
        return None if u is None else (self.x + u[0], self.y + u[1], self.x + u[2], self.y + u[3])

    def to_sheet(self, p: tuple[float, float]) -> tuple[float, float]:
        """Panel coordinates (y up) to sheet coordinates (y down)."""
        x0, y0, x1, y1 = self.item.bounds
        if self.o.half_turn:
            p = (x0 + x1 - p[0], y0 + y1 - p[1])
        if self.o.rotated:
            return (self.x + p[1] - y0, self.y + p[0] - x0)
        return (self.x + p[0] - x0, self.y + y1 - p[1])


@dataclass(slots=True)
class Layout:
    sheets: list[list[Placed]]
    fill: float  # net material area over total sheet area
    too_big: list[str]


def _bounds(poly: Polygon) -> Rect:
    xs, ys = [p[0] for p in poly], [p[1] for p in poly]
    return (min(xs), min(ys), max(xs), max(ys))


def _item(panel: Panel, sheet: tuple[float, float], kerf: float, gap: float) -> tuple[Item, bool]:
    k = kerf / 2
    width, height = sheet
    poly = offset(panel.poly, k)
    holes = [Hole(h.x, h.y, max(0.05, h.r - k)) for h in panel.holes]
    cuts = [offset(c, -k) for c in panel.cutouts]
    x0, y0, x1, y1 = _bounds(poly)
    w, h = x1 - x0, y1 - y0
    fits = w <= width - 2 * SHEET_MARGIN and h <= height - 2 * SHEET_MARGIN
    fits_rot = h <= width - 2 * SHEET_MARGIN and w <= height - 2 * SHEET_MARGIN
    window: Rect | None = None
    if cuts and panel.host:
        a, b, c, d = _bounds(cuts[0])
        inset = panel.window_radius * (1 - math.sqrt(0.5)) + gap
        window = (a + inset, b + inset, c - inset, d - inset)
        if window[2] - window[0] < 5 or window[3] - window[1] < 5:
            window = None

    def orient(rotated: bool) -> Orientation:
        free: Rect | None = None
        if window is not None:
            if rotated:
                pa = (window[1] - y0, window[0] - x0)
                pb = (window[3] - y0, window[2] - x0)
            else:
                pa = (window[0] - x0, y1 - window[1])
                pb = (window[2] - x0, y1 - window[3])
            free = (min(pa[0], pb[0]), min(pa[1], pb[1]), max(pa[0], pb[0]), max(pa[1], pb[1]))
        return Orientation(h if rotated else w, w if rotated else h, rotated, free)

    orientations: list[Orientation] = []
    if fits or not fits_rot:
        orientations.append(orient(False))
    if fits_rot and abs(w - h) > 1e-6:
        orientations.append(orient(True))
    net = abs(area(poly)) - sum(abs(area(c)) for c in cuts)
    item = Item(
        panel,
        poly,
        holes,
        cuts,
        (x0, y0, x1, y1),
        orientations,
        w * h,
        net,
        list(panel.slits),
        list(panel.marks),
    )
    return item, fits or fits_rot


def _inside(x: float, y: float, w: float, h: float, u: Rect | None) -> bool:
    return (
        u is not None
        and x >= u[0] - 1e-6
        and y >= u[1] - 1e-6
        and x + w <= u[2] + 1e-6
        and y + h <= u[3] + 1e-6
    )


def _pack(
    seq: list[Item], sheet: tuple[float, float], gap: float, x_first: bool
) -> tuple[list[list[Placed]], float]:
    width, height = sheet
    mg = SHEET_MARGIN
    sheets: list[list[Placed]] = []
    for it in seq:
        best: tuple[float, int, Placed] | None = None
        si = 0
        while best is None:
            placed = sheets[si] if si < len(sheets) else []
            xs, ys = {mg}, {mg}
            for r in placed:
                xs.add(r.x + r.w + gap)
                ys.add(r.y + r.h + gap)
                u = r.free()
                if u is not None:
                    xs.add(u[0])
                    ys.add(u[1])
            for o in it.orientations:
                for y in sorted(ys):
                    for x in sorted(xs):
                        if x + o.w > width - mg + 1e-6 or y + o.h > height - mg + 1e-6:
                            continue
                        cand = Placed(it, x, y, o)
                        own = cand.free()
                        if not all(
                            _apart(cand, r, gap)
                            or _inside(x, y, o.w, o.h, r.free())
                            or _inside(r.x, r.y, r.w, r.h, own)
                            for r in placed
                        ):
                            continue
                        score = x * 1e4 + y if x_first else y * 1e4 + x
                        if best is None or score < best[0]:
                            best = (score, si, cand)
            if best is None and si >= len(sheets):
                best = (0.0, si, Placed(it, mg, mg, it.orientations[0]))
            si += 1
        _, index, cand = best
        if index == len(sheets):
            sheets.append([])
        sheets[index].append(cand)
    last = sheets[-1] if sheets else []
    ex = max((r.x + r.w for r in last), default=0.0)
    ey = max((r.y + r.h for r in last), default=0.0)
    return sheets, len(sheets) * 1e12 + min(ex * height, ey * width)


def _apart(a: Placed, b: Placed, gap: float) -> bool:
    return (
        a.x + a.w + gap <= b.x + 1e-6
        or b.x + b.w + gap <= a.x + 1e-6
        or a.y + a.h + gap <= b.y + 1e-6
        or b.y + b.h + gap <= a.y + 1e-6
    )


def shuffles[T](things: list[T], extra: int, item: Callable[[T], Item]) -> list[list[T]]:
    """Orders to try: largest first in five ways, then ``extra`` shuffles of the first one."""
    keys: list[Callable[[Item], float]] = [
        lambda a: a.box_area,
        lambda a: max(a.orientations[0].w, a.orientations[0].h),
        lambda a: a.orientations[0].h,
        lambda a: a.orientations[0].w,
        lambda a: a.orientations[0].w + a.orientations[0].h,
    ]
    orders = [
        [things[i] for i in sorted(range(len(things)), key=lambda i: -f(item(things[i])))]
        for f in keys
    ]
    seed = 12345
    for _ in range(extra):
        order = list(orders[0])
        for _ in range(3):
            seed = (seed * 16807) % 2147483647
            a = int(seed / 2147483647 * len(order))
            seed = (seed * 16807) % 2147483647
            b = int(seed / 2147483647 * len(order))
            order[a], order[b] = order[b], order[a]
        orders.append(order)
    return orders


def nest(panels: list[Panel], sheet: tuple[float, float], kerf: float, gap: float) -> Layout:
    """Pack the panels on as few sheets as possible."""
    items: list[Item] = []
    too_big: list[str] = []
    for panel in panels:
        item, fits = _item(panel, sheet, kerf, gap)
        items.append(item)
        if not fits:
            too_big.append(panel.name)
    best: tuple[float, list[list[Placed]]] | None = None
    for order in shuffles(items, 40, lambda item: item):
        for x_first in (False, True):
            sheets, score = _pack(order, sheet, gap, x_first)
            if best is None or score < best[0]:
                best = (score, sheets)
    assert best is not None
    sheets = best[1]
    used = sum(i.net_area for i in items)
    fill = used / (len(sheets) * sheet[0] * sheet[1]) if sheets else 0.0
    return Layout(sheets, fill, too_big)
