"""Copper areas and rows of vias for the nets that carry a current (ADR-033).

The router joins every pad with tracks of an ordinary width. This stage then gives the
free copper of the board to the nets that need it: each free pixel goes to the nearest
net, the distance being divided by the width the net asks for, so that a net of 10 A
takes more room than one of 1 A. The areas keep the layers inside the board for the
supplies, and outside give what is left to the ground. On a plane that the ground shares
with tracks, a supply takes only the width it needs.

Where an area changes layer, or where a surface-mounted pad carries more than a via can,
more vias are drilled next to it. What comes out is only a proposal: KiCad fills the areas
with exact gaps, and :mod:`ptahcad.electronics.copper` measures what they really carry.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass, field
from itertools import pairwise
from typing import Any

import numpy as np
from scipy import ndimage
from skimage.graph import MCP_Geometric

from ptahcad.electronics.job import Job
from ptahcad.electronics.raster import (
    Grid,
    Mask,
    clear,
    distance,
    grid_for,
    joined,
    outlines,
    wide,
)
from ptahcad.electronics.rules import Fab, Layers, via_current, width_for, width_for_drop
from ptahcad.pcb.kicad import ORIGIN
from ptahcad.pcb.problem import Flow

PITCH = 0.1  # mm
REACH = 4.0  # an area goes this many times the needed width away from its tracks
NEAR = 3.5  # mm, how far from a pad its vias may be
SPACING = 0.9  # mm between two added vias
BORDER = 0.1  # mm of copper left around the vias of a pad that cools a chip
TWO_PINS = 2  # a part with no more has no pad under its body
EPS = 1e-6
GROUND_STEP = 6.0  # mm between the vias that tie the ground areas together
SUPPLY_STEP = 2.5  # mm, the same for the areas of a supply
TOLERANCE = 0.06  # mm, outlines of the areas
SMALL = 0.05  # A, under which a pin does not count in the length of its net
RELIEF = 0.5  # A, above which a pad is joined to its area without a thermal relief
THIN = 0.15  # mm, under which an area is dropped where it thins
WAY = 0.4  # mm, of the ways opened through an area for a pad of the ground
THROUGH = 5.0  # what a way costs through an area, against 1 on the plane


@dataclass(slots=True)
class Pour:
    areas: list[dict[str, Any]] = field(default_factory=list)
    vias: list[dict[str, Any]] = field(default_factory=list)
    pads: list[dict[str, Any]] = field(default_factory=list)


def needed_widths(job: Job) -> dict[str, float]:
    """The width (mm) of an outside track that each net asks for: not to heat, and not to
    lose more volts than the review accepts over the length of the net."""
    share, copper, rise = job.review.amps, job.fab.outer, job.review.rise
    long = _lengths(job)
    return {
        n: max(
            width_for(a / share, copper, rise),
            width_for_drop(a, long.get(n, 0.0), copper, job.drop(n)),
        )
        for n, a in job.demand.nets.items()
    }


def flows(job: Job) -> tuple[Flow, ...]:
    """What the placer must keep short: the nets whose current asks for more than a track of
    signal. The ground is left out: it has a whole layer."""
    out = []
    for net, members in job.model.nets:
        amps = job.demand.nets.get(net, 0.0)
        width = width_for(amps / job.review.amps, job.fab.outer, job.review.rise)
        if net != job.ground and width > job.fab.track:
            pins = tuple(p for p in members if abs(job.demand.pin(*p)) > SMALL)
            out.append(Flow(net, width, pins))
    return tuple(out)


def _lengths(job: Job) -> dict[str, float]:
    """Half the box around the parts of each net that take or give a current, mm."""
    places = {c.ref: (c.x, c.y) for c in job.model.chips}
    out: dict[str, float] = {}
    for net, members in job.model.nets:
        strong = [ref for ref, pin in members if abs(job.demand.pin(ref, pin)) > SMALL]
        if strong:
            xs, ys = zip(*(places[ref] for ref in strong), strict=True)
            out[net] = max(xs) - min(xs) + max(ys) - min(ys)
    return out


def pad_currents(job: Job) -> dict[tuple[str, str], float]:
    """(part, pad) -> A: the current of a pin, shared among its pads."""
    return {
        (c.ref, pad): job.demand.pin(c.ref, pin) / len(pads)
        for c in job.model.chips
        for pin, pads in c.pins
        for pad in pads
    }


def cooling(job: Job, pads: list[dict[str, Any]]) -> list[tuple[str, tuple[float, float]]]:
    """Where to drill the ground pad that a chip has under its body, with the layer of this
    pad: the vias take the heat of the chip, and its current, straight to the plane."""
    pins = {c.ref: len(c.pins) for c in job.model.chips}
    found = []
    for p in pads:
        if p["net"] != job.ground or p["hole"][0] > 0 or pins.get(p["ref"], 0) <= TWO_PINS:
            continue
        points = np.asarray(p["shape"][0]["outline"])
        low, high = points.min(axis=0), points.max(axis=0)
        room = high - low - job.fab.via - 2 * BORDER
        if room.min() < 0:
            continue
        counts = [int(r / SPACING + EPS) for r in room]  # steps between them, along x and y
        for a in range(counts[0] + 1):
            for b in range(counts[1] + 1):
                shares = [k / n - 0.5 if n else 0.0 for k, n in ((a, counts[0]), (b, counts[1]))]
                x, y = (low + high) / 2 + room * shares
                found.append((p["layers"][0], (round(float(x), 3), round(float(y), 3))))
    return found


def area(net: str, layer: str, found: list[list[list[float]]], rank: int, fab: Fab) -> Any:
    """A copper area as KiCad's side draws it; the highest rank gets the disputed copper."""
    return {
        "net": net,
        "layer": layer,
        "outlines": found,
        "rank": rank,
        "gap": round(fab.gap + 0.02, 3),
        "thinnest": round(max(fab.track, THIN), 3),
        "relief_gap": 0.2,
        "spoke": 0.3,
    }


def pour(job: Job, routed: dict[str, Any], wider: Mapping[str, float] | None = None) -> Pour:
    """``routed``: the copper before the areas, with ``tracks`` and ``vias`` of the router.
    ``wider``: the nets that need more copper than expected, and how many times more."""
    return _Pourer(job, routed, wider or {}).run()


def _way(start: Mask, end: Mask, passable: Mask, areas: Mask) -> Mask | None:
    """The cheapest line of pixels from one piece of copper to another, if there is one."""
    cost = np.where(passable, np.where(areas, THROUGH, 1.0), np.inf)
    search = MCP_Geometric(cost)
    far, _ = search.find_costs(np.argwhere(start & passable))
    far = np.where(end, far, np.inf)
    last = np.unravel_index(int(np.argmin(far)), far.shape)
    if not np.isfinite(far[last]):
        return None
    way = np.zeros_like(start)
    way[tuple(np.transpose(search.traceback(last)))] = True
    return way


class _Copper:
    """The copper of each net on each layer, as pixels."""

    def __init__(self, copper: dict[str, Any], grid: Grid, layers: Layers, nets: list[str]) -> None:
        self.grid = grid
        self.nets = nets
        self.own = {(n, k): grid.empty() for n in nets for k in layers.copper}
        self.other = {k: grid.empty() for k in layers.copper}  # nets that get no area
        self.pads = grid.empty()  # every surface pad: no via there
        self.holes = grid.empty()
        for p in copper["pads"]:
            for layer in p["layers"]:
                grid.shapes(self._mask(p["net"], layer), p["shape"])
            if p["hole"][0] > 0:
                grid.disc(self.holes, p["x"], p["y"], max(p["hole"]) / 2)
            grid.shapes(self.pads, p["shape"])
        for t in copper["tracks"]:
            for a, b in pairwise((t["a"], t["b"])):
                grid.track(self._mask(t["net"], t["layer"]), a, b, t["width"])
        for v in copper["vias"]:
            self.add_via(v)

    def _mask(self, net: str, layer: str) -> Mask:
        return self.own.get((net, layer), self.other[layer])

    def add_via(self, v: dict[str, Any]) -> None:
        for layer in self.other:
            self.grid.disc(self._mask(v["net"], layer), v["x"], v["y"], v["diameter"] / 2)
        self.grid.disc(self.holes, v["x"], v["y"], v["drill"] / 2)


class _Pourer:
    def __init__(self, job: Job, routed: dict[str, Any], wider: Mapping[str, float]) -> None:
        self.job = job
        self.fab, self.layers, self.ground = job.fab, job.layers, job.ground
        self.routed = routed
        self.widths = {n: w * wider.get(n, 1.0) for n, w in needed_widths(job).items()}
        self.amps = pad_currents(job)
        self.grid = grid_for(routed["edge"], PITCH)
        self.strong = [
            n
            for n in sorted(self.widths, key=lambda n: -self.widths[n])
            if n != self.ground and self.widths[n] > self.fab.track
        ]
        self.nets = [*self.strong, *([self.ground] if self.ground else [])]
        self.copper = _Copper(routed, self.grid, self.layers, self.nets)
        board = self.grid.empty()
        for s in routed["edge"]:
            self.grid.polygon(board, s["outline"])
            for hole in s["holes"]:
                self.grid.polygon(board, hole, False)
        self.inside = clear(~board, PITCH, self.fab.rim)
        self.heads = self.grid.empty()  # under a screw: the ground alone
        if job.model.heads > 0:
            for x, y, _ in job.model.holes:
                self.grid.disc(self.heads, ORIGIN[0] + x, ORIGIN[1] - y, job.model.heads)
        self.grown: dict[tuple[str, str], Mask] = {}
        self.out = Pour()

    def run(self) -> Pour:
        self._grow()
        self._add_vias()
        rank = len(self.grown) + 1
        for net in self.strong:  # the strongest first: KiCad gives it the disputed copper
            for layer in self.layers.copper:
                if (net, layer) in self.grown:
                    for outline in outlines(self.grown[(net, layer)], self.grid, TOLERANCE):
                        self.out.areas.append(area(net, layer, [outline], rank, self.fab))
                    rank -= 1
        if self.ground is not None:
            whole = outlines(self.inside, self.grid, 0.02)
            for layer in self.layers.signal:
                if layer not in self.layers.shared:  # it was there before the tracks
                    self.out.areas.append(area(self.ground, layer, whole, 0, self.fab))
        for p in self.routed["pads"]:
            current = abs(self.amps.get((p["ref"], p["number"]), 0.0))
            if current >= RELIEF:
                self.out.pads.append(self._joint(p, current))
        return self.out

    def _joint(self, p: dict[str, Any], current: float) -> dict[str, Any]:
        """How a pad with a current meets its area: a hole keeps four spokes, wide enough for
        the current, so that it can still be soldered by hand; a surface pad is full."""
        review = self.job.review
        points = np.asarray(p["shape"][0]["outline"])
        size = float(min(points.max(axis=0) - points.min(axis=0)))
        spoke = max(0.5, width_for(current / review.amps, self.fab.outer, review.rise) / 4)
        full = p["hole"][0] <= 0 or spoke > 0.7 * size
        return {"ref": p["ref"], "number": p["number"], "spoke": None if full else round(spoke, 3)}

    def _grow(self) -> None:
        """The free pixels of each layer, given to the nets that carry a current."""
        own, other = self.copper.own, self.copper.other
        for layer in self.layers.copper:
            if layer in self.layers.ground:
                continue
            blocked = other[layer]
            if self.ground is not None:
                blocked = blocked | own[(self.ground, layer)]
            free = self.inside & (distance(blocked, PITCH) > self.fab.gap + PITCH / 2)
            if layer in (self.layers.copper[0], self.layers.copper[-1]):
                free &= ~self.heads
            best = np.full(free.shape, np.inf)
            owner = np.full(free.shape, -1)
            for k, net in enumerate(self.strong):
                seeds = own[(net, layer)]
                if not seeds.any():
                    continue
                far = distance(seeds, PITCH)
                weight = max(self.widths[net], self.fab.track)
                share = far / weight
                if layer in self.layers.shared:  # just what it needs, the ground has the rest
                    share[far > weight / 2] = np.inf
                elif layer not in self.layers.power:
                    share[far > max(REACH * weight, 1.0)] = np.inf
                closer = share < best
                best[closer] = share[closer]
                owner[closer] = k
            for k, net in enumerate(self.strong):
                seeds = own[(net, layer)]
                if seeds.any():
                    # KiCad takes a gap from the weaker of two areas, and drops a thin neck.
                    mine = wide((owner == k) & free, PITCH, 2 * self.fab.gap + self.fab.track)
                    self.grown[(net, layer)] = joined(mine | seeds, seeds)
            if self.ground is not None and layer in self.layers.shared:
                self._open(self.ground, layer)

    def _open(self, ground: str, layer: str) -> None:
        """No area may cut a pad or a via of the ground from its plane: where one does, a way
        is opened through the area, around its tracks."""
        copper, half, away = self.copper, WAY / 2, self.fab.gap + PITCH
        real = copper.other[layer].copy()
        areas = self.grid.empty()
        for net in self.strong:
            real |= copper.own[(net, layer)]
            areas |= self.grown.get((net, layer), areas)
        own = copper.own[(ground, layer)]
        passable = own | (self.inside & (distance(real, PITCH) > away + half))
        free = self.inside & (distance(real | areas, PITCH) > away)
        plane = own | wide(free, PITCH, THIN)
        for _ in range(int(ndimage.label(own)[1])):
            pieces, count = ndimage.label(plane)
            sizes = np.bincount(pieces.ravel(), minlength=count + 1)
            sizes[0] = 0
            main = pieces == int(np.argmax(sizes))
            alone = np.unique(pieces[own & ~main & passable])
            ways = [w for k in alone if (w := _way(pieces == k, main, passable, areas)) is not None]
            if not ways:
                return
            for way in ways:
                near = distance(way, PITCH)
                plane |= near <= half
                areas &= near > half + away
                for net in self.strong:
                    if (net, layer) in self.grown:
                        seeds = copper.own[(net, layer)]
                        self.grown[(net, layer)] &= (near > half + away) | seeds

    def _add_vias(self) -> None:
        """Vias in the pads that cool the chips, next to the pads that carry a current, then
        all along the areas."""
        fab, copper = self.fab, self.copper
        radius = fab.via / 2
        one = via_current(fab.drill, fab.wall, self.job.review.rise) * self.job.review.amps
        pads = clear(copper.pads, PITCH, radius)
        rim = clear(~self.inside, PITCH, radius)
        if self.ground is not None:
            self._cool(self.ground, self._room(self.ground, rim))
        for net in self.nets:
            free = self._room(net, pads & rim)
            for p in self.routed["pads"]:
                current = abs(self.amps.get((p["ref"], p["number"]), 0.0))
                if p["net"] != net or p["hole"][0] > 0 or current < 0.7 * one:
                    continue
                # What goes through this pad may all have to change layer.
                wanted = math.ceil(current / one * 1.3) + 1
                self._drill(free, net, (p["x"], p["y"]), wanted)
            self._stitch(free, net, GROUND_STEP if net == self.ground else SUPPLY_STEP)

    def _cool(self, ground: str, free: Mask) -> None:
        for _, (x, y) in cooling(self.job, self.routed["pads"]):
            i, j = self.grid.index(x, y)
            if free[i, j]:
                self._via(free, ground, i, j, 0.0)

    def _room(self, net: str, room: Mask) -> Mask:
        """Where a via of this net fits and joins at least two layers of its copper."""
        fab, copper = self.fab, self.copper
        radius = fab.via / 2
        room = room & clear(copper.holes, PITCH, fab.hole_gap + fab.drill / 2)
        reach = max(radius + fab.gap, fab.drill / 2 + fab.hole_copper)
        covered = np.zeros(self.inside.shape, dtype=int)
        for layer in self.layers.copper:
            foes = copper.other[layer].copy()
            for other in copper.nets:
                if other != net:
                    foes |= copper.own[(other, layer)]
            room &= clear(foes, PITCH, reach)
            own = copper.own[(net, layer)]
            if net == self.ground:
                mine = own if layer in self.layers.power else self.inside
            else:
                mine = self.grown.get((net, layer), own)
            covered += distance(~mine, PITCH) > radius
        return room & (covered >= 2)

    def _drill(self, free: Mask, net: str, around: tuple[float, float], wanted: int) -> None:
        """Up to ``wanted`` vias on the free pixels nearest to a point."""
        i0, j0 = self.grid.index(*around)
        r = int(NEAR / self.grid.pitch)
        top, left = max(i0 - r, 0), max(j0 - r, 0)
        rows, columns = np.nonzero(free[top : i0 + r + 1, left : j0 + r + 1])
        rows, columns = rows + top, columns + left
        order = np.argsort((rows - i0) ** 2 + (columns - j0) ** 2)
        for k in order:
            i, j = int(rows[k]), int(columns[k])
            if wanted <= 0:
                return
            if free[i, j]:
                self._via(free, net, i, j)
                wanted -= 1

    def _stitch(self, free: Mask, net: str, step: float) -> None:
        """A via in each square of side ``step`` where there is room."""
        n = max(1, int(step / self.grid.pitch))
        for i in range(0, free.shape[0], n):
            for j in range(0, free.shape[1], n):
                rows, columns = np.nonzero(free[i : i + n, j : j + n])
                if len(rows) == 0:
                    continue
                k = int(np.argmin((rows - n / 2) ** 2 + (columns - n / 2) ** 2))
                self._via(free, net, i + int(rows[k]), j + int(columns[k]))

    def _via(self, free: Mask, net: str, i: int, j: int, spacing: float = SPACING) -> None:
        x, y = self.grid.at(i, j)
        size = {"diameter": self.fab.via, "drill": self.fab.drill}
        via = {"net": net, "x": round(x, 3), "y": round(y, 3), **size}
        self.out.vias.append(via)
        self.copper.add_via(via)
        r = int(spacing / self.grid.pitch)
        rows, columns = np.ogrid[-r : r + 1, -r : r + 1]
        near = rows**2 + columns**2 <= r * r
        top, left = max(i - r, 0), max(j - r, 0)
        window = free[top : i + r + 1, left : j + r + 1]
        a, b = top - (i - r), left - (j - r)
        window &= ~near[a : a + window.shape[0], b : b + window.shape[1]]
