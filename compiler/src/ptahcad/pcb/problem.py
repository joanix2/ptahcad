"""A board as the placer sees it (ADR-033, ADR-036).

Its parts are rectangles with their pads, its nets the shortest trees between those pads;
some nets may choose their pin among those of a chip, and each supply pin has its
capacitor. The search for the best placement is written in Rust and reads the same board
as numbers (:mod:`ptahcad.pcb.search`).

Pads come from KiCad's footprints when they are at hand (:mod:`ptahcad.pcb.footprints`);
otherwise a part is a point at the centre of its body. The ground, and the supplies when
the board has a layer for them, are copper planes: they pull parts together only a little,
and never cross anything.
"""

from __future__ import annotations

import math
import re
from collections import Counter
from collections.abc import Mapping
from dataclasses import dataclass, field

import numpy as np
import numpy.typing as npt

from ptahcad.pcb.electric import ground_of
from ptahcad.pcb.footprints import Pad, Spacing, apart, bounds, room_between, taken
from ptahcad.pcb.make import EPS, MM, BoardModel, Fact, PlacedChip, inside
from ptahcad.pcb.ratsnest import PLANE_NET, Link, crossing

Point = tuple[float, float]
Rect = tuple[float, float, float, float]  # x0, y0, x1, y1
Kept = tuple[tuple[str, Rect], ...]  # side, place to leave free
Ends = dict[tuple[str, str], list[int]]  # (ref, pin) -> pads of the part
Array = npt.NDArray[np.float64]

GRID = 0.05  # mm, final positions
TWO_LAYERS = 2  # of copper, under which the supplies have no layer of their own
ROOM = 0.13  # mm of room around a part, times the square root of its connected pads
BOTH = "both"  # the sides of a hole


@dataclass(frozen=True, slots=True)
class Flow:
    """A net that carries a current: the copper it needs, and the pins it goes through."""

    net: str
    width: float  # mm
    pins: tuple[tuple[str, str], ...]  # (part, pin)


@dataclass(frozen=True, slots=True)
class Score:
    wire_mm: float  # length of the trees that join the pads of each net, planes left out
    overlaps: int  # pairs of parts closer than the clearance on one side, one movable
    outside: int  # movable parts not inside the outline (with the clearance)
    crossings: int = 0  # pairs of connections of different nets that cross
    copper_mm2: float = 0.0  # under the currents: length of each strong net, times its width

    def to_json(self) -> dict[str, float | int]:
        return {
            "wire_mm": round(self.wire_mm, 3),
            "overlaps": self.overlaps,
            "outside": self.outside,
            "crossings": self.crossings,
            "copper_mm2": round(self.copper_mm2, 1),
        }


@dataclass(slots=True)
class Part:
    ref: str
    side: str
    fixed: bool
    x: float  # origin of the component, as written in `put`
    y: float
    rotation: float  # degrees
    w: float  # size at the written rotation, body and pads
    h: float
    ox: float  # centre minus origin, at the written rotation
    oy: float
    pads: tuple[Point, ...] = ()  # from the centre, at the written rotation
    turns: int = 0  # quarter turns added to the written rotation
    cx: float = 0.0  # centre
    cy: float = 0.0
    turned: list[tuple[Point, ...]] = field(default_factory=list)  # pads after 0..3 turns
    room: float = 0.0  # mm kept free around it, when the board allows
    kind: int = 0  # its footprint, among those of the board
    drilled: Rect | None = None  # around its pads that go through, from the centre

    def rect(self) -> Rect:
        w, h = (self.h, self.w) if self.turns % 2 else (self.w, self.h)
        return (self.cx - w / 2, self.cy - h / 2, self.cx + w / 2, self.cy + h / 2)

    def through(self) -> Rect | None:
        """What its pads take on the other side of the board."""
        if self.drilled is None:
            return None
        x0, y0, x1, y1 = self.drilled
        (ax, ay), (bx, by) = _turn((x0, y0), self.turns), _turn((x1, y1), self.turns)
        cx, cy = self.cx, self.cy
        return (cx + min(ax, bx), cy + min(ay, by), cx + max(ax, bx), cy + max(ay, by))

    def origin(self) -> tuple[float, float, float]:
        ox, oy = _turn((self.ox, self.oy), self.turns)
        return (self.cx - ox, self.cy - oy, (self.rotation + 90.0 * self.turns) % 360.0)


@dataclass(frozen=True, slots=True)
class Option:
    part: int
    pad: int
    pin: str
    function: str


@dataclass(frozen=True, slots=True)
class Pair:
    """A pad to keep near another one: a capacitor, and the supply pin it serves."""

    part: int
    pad: int
    other: int
    end: int  # the pad of the other part
    most: float  # mm, the farthest that is accepted


def _turn(p: Point, turns: int) -> Point:
    x, y = p
    for _ in range(turns % 4):
        x, y = -y, x
    return x, y


def is_fixed(c: PlacedChip) -> bool:
    """Wire pads and test points sit where the mechanics put them; `fixed = true` too."""
    return c.fixed or not c.assembled


def overlap(a: Rect, b: Rect, gap: float) -> float:
    """The area that two rectangles share, once they are this much larger."""
    dx = min(a[2], b[2]) - max(a[0], b[0]) + gap
    dy = min(a[3], b[3]) - max(a[1], b[1]) + gap
    return dx * dy if dx > EPS and dy > EPS else 0.0


def _tree(points: list[Point]) -> list[tuple[Point, Point]]:
    """The minimum spanning tree of a few points (Prim), as pairs of points."""
    n = len(points)
    x0, y0 = points[0]
    far = [(x - x0) ** 2 + (y - y0) ** 2 for x, y in points]
    near = [0] * n
    left = list(range(1, n))
    out: list[tuple[Point, Point]] = []
    while left:
        k = min(left, key=far.__getitem__)
        left.remove(k)
        x0, y0 = points[k]
        out.append((points[near[k]], points[k]))
        for j in left:
            d = (points[j][0] - x0) ** 2 + (points[j][1] - y0) ** 2
            if d < far[j]:
                far[j], near[j] = d, k
    return out


class Problem:
    """The parts of a board, its nets, and what each net may choose."""

    def __init__(
        self,
        model: BoardModel,
        clearance: float,
        pads: Mapping[str, tuple[Pad, ...]],
        farads: Mapping[str, float] | None = None,
        *,
        kept: Kept = (),
        flows: tuple[Flow, ...] = (),
        spacing: Spacing = (),
    ) -> None:
        self.model = model
        self.farads = farads or {}
        self.clearance = clearance
        self.parts: list[Part] = []
        ends: Ends = {}
        for c in model.chips:
            self._add(c, pads.get(c.ref, ()), ends)
        self.index = {p.ref: i for i, p in enumerate(self.parts)}
        first: dict[str, int] = {}
        placed = [c for c in model.chips if c.ref in self.index]
        kinds = list(dict.fromkeys(c.footprint for c in placed))
        for part, c in zip(self.parts, placed, strict=True):
            part.kind = kinds.index(c.footprint)
        # What to keep between two kinds of parts: the clearance, or more for the machines.
        self.gaps = [[max(clearance, room_between(a, b, spacing)) for b in kinds] for a in kinds]
        # A part is a device by itself, or one of its pieces: they share their functions.
        self.device = [first.setdefault(c.device, i) for i, c in enumerate(placed)]
        self._join(ends)
        self.options: dict[int, list[Option]] = {}  # net -> the pins it may take
        self.given: dict[int, Option] = {}  # net -> the one it has
        self.first: dict[int, Option] = {}
        self.holder: dict[tuple[int, int], int] = {}  # pad -> its net; -1: not to be taken
        self.taken: Counter[tuple[int, str]] = Counter()  # functions in use, by device
        self._choose(ends)
        self.pairs = self._bypass(ends) + self._near(ends)
        self._carry(flows, ends)
        self.obstacles = self._obstacles(kept)

    # ---- the board, read -----------------------------------------------------------------

    def _add(self, c: PlacedChip, pads: tuple[Pad, ...], ends: Ends) -> None:
        if c.extent is None:
            return
        x0, y0, x1, y1 = taken(c, pads)
        cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
        spots = [(p.x - cx, p.y - cy) for p in pads]
        numbers = [p.number for p in pads]
        for pin, wanted in c.pins:
            found = [k for k, number in enumerate(numbers) if number in wanted]
            if not found:  # no footprint: the pin is at the centre of the body
                spots.append((0.0, 0.0))
                found = [len(spots) - 1]
            ends[(c.ref, pin)] = found
        size = (x1 - x0, y1 - y0)
        part = Part(c.ref, c.side, is_fixed(c), c.x, c.y, c.rotation, *size, cx - c.x, cy - c.y)
        part.pads, part.cx, part.cy = tuple(spots), cx, cy
        part.turned = [tuple(_turn(p, t) for p in spots) for t in range(4)]
        if holes := tuple(p for p in pads if p.through):
            hx0, hy0, hx1, hy1 = bounds(holes)
            part.drilled = (hx0 - cx, hy0 - cy, hx1 - cx, hy1 - cy)
        joined = sum(1 for pin, _ in c.pins if not pin.upper().startswith("NC"))
        part.room = ROOM * math.sqrt(joined) if c.assembled else 0.0
        self.parts.append(part)

    def _join(self, ends: Ends) -> None:
        """The nets: planes, or trees between their pads."""
        model = self.model
        self.names: list[str] = []
        self.terminals: list[list[tuple[int, int]]] = []  # net -> (part, pad)
        self.planes: list[list[int]] = []  # supplies and grounds: their parts
        self._solid: set[str] = set()  # their names
        ground = ground_of(tuple(name for name, _ in model.nets))
        for name, pins in model.nets:
            refs = list(dict.fromkeys(self.index[r] for r, _ in pins if r in self.index))
            if len(refs) < 2:
                continue
            if len(refs) > PLANE_NET and (model.layers > TWO_LAYERS or name == ground):
                self._solid.add(name)
                self.planes.append(refs)
                continue
            self.names.append(name)
            self.terminals.append(
                [(self.index[r], k) for r, pin in pins if r in self.index for k in ends[(r, pin)]]
            )

    def _carry(self, flows: tuple[Flow, ...], ends: Ends) -> None:
        """The currents: the pins that each goes through, when they are on several parts."""
        self.flows: list[tuple[float, list[tuple[int, int]]]] = []  # width, (part, pad)
        for flow in flows:
            ways = [(self.index[r], ends[(r, p)][0]) for r, p in flow.pins if (r, p) in ends]
            if len({i for i, _ in ways}) > 1:
                self.flows.append((flow.width, ways))

    def _obstacles(self, kept: Kept) -> list[tuple[str, float, Rect]]:
        """What no part may sit on: side, distance to keep, place."""
        gap, heads = self.clearance, self.model.heads
        out = []
        for x, y, hole in self.model.holes:
            r, away = (heads, 0.0) if heads > hole + gap else (hole, gap)
            out.append((BOTH, away, (x - r, y - r, x + r, y + r)))
        for poly in self.model.cutouts:
            xs, ys = [p[0] for p in poly], [p[1] for p in poly]
            out.append((BOTH, gap, (min(xs), min(ys), max(xs), max(ys))))
        return out + [(side, 0.0, rect) for side, rect in kept]

    # ---- the pins to choose --------------------------------------------------------------

    def _choose(self, ends: Ends) -> None:
        """The pins that each net of ``choices`` may take on its microcontroller."""
        wanted = {n: pattern for nets, pattern in self.model.choices for n in nets}
        if not wanted:
            return
        for _, pins in self.model.nets:
            for ref, pin in pins:
                for k in ends.get((ref, pin), ()):
                    self.holder[(self.index[ref], k)] = -1
        for ref, _, function in self.model.uses:
            if ref in self.index:
                self.taken[(self.device[self.index[ref]], function)] += 1
        for n, name in enumerate(self.names):
            if name in wanted:
                self._offer(n, re.compile(wanted[name]), ends)
        for n, options in self.options.items():
            if any(o.pin == self.given[n].pin for o in options):
                continue
            for o in options:  # the pin of the program cannot do it: the first one that can
                if (o.part, o.pad) not in self.holder and self._free(n, o):
                    self.give(n, o)
                    break

    def _offer(self, n: int, wanted: re.Pattern[str], ends: Ends) -> None:
        for i, k in self.terminals[n]:
            chip = self.model.chip(self.parts[i].ref)
            pieces = [
                (j, self.model.chip(self.parts[j].ref))
                for j, device in enumerate(self.device)
                if device == self.device[i]
            ]
            can = [
                Option(j, ends[(c.ref, f.pins[0])][0], f.pins[0], f.pins[1])
                for j, c in pieces
                for f in c.facts
                if f.kind == "can" and (c.ref, f.pins[0]) in ends
            ]
            here = {o.pad: o.pin for o in can if o.part == i}
            if k not in here:
                continue
            able = [o for o in can if wanted.fullmatch(o.function)]
            # A pin that the first program of the chip listens to is better left alone.
            asked = {(j, f.pins[0]) for j, c in pieces for f in c.facts if f.kind == "listens"}
            self.options[n] = [o for o in able if (o.part, o.pin) not in asked] or able
            used = next((f for r, p, f in self.model.uses if (r, p) == (chip.ref, here[k])), "")
            self.given[n] = self.first[n] = Option(i, k, here[k], used)
            self.holder[(i, k)] = n
            return

    def work(self, o: Option) -> tuple[int, str] | None:
        """The function of its device that this pin does, when it serves once: a name of its
        own, such as TIM1_CH2. Any number of pins are GPIO."""
        return (self.device[o.part], o.function) if "_" in o.function else None

    def _free(self, n: int, o: Option) -> bool:
        """Whether net n may take this pin, once its own is given back."""
        work = self.work(o)
        return work is None or self.taken[work] <= int(self.work(self.given[n]) == work)

    def give(self, n: int, o: Option) -> None:
        """Net n leaves its pin for this one."""
        old = self.given[n]
        if self.holder.get((old.part, old.pad)) == n:
            del self.holder[(old.part, old.pad)]
        self.taken[(self.device[old.part], old.function)] -= 1
        self.taken[(self.device[o.part], o.function)] += 1
        self.holder[(o.part, o.pad)] = n
        self.given[n] = o
        spots = self.terminals[n]
        spots[spots.index((old.part, old.pad))] = (o.part, o.pad)

    # ---- the capacitors of the supply pins -----------------------------------------------

    def _bypass(self, ends: Ends) -> list[Pair]:
        """Which capacitor goes next to which supply pin.

        First the pins whose datasheet asks for one (``bypass``), then each capacitor left
        goes to a chip on the same two nets, those without any being served first."""
        net_of = {pin: name for name, pins in self.model.nets for pin in pins}
        free: dict[str, frozenset[str]] = {
            c.ref: frozenset(net_of.get((c.ref, pin), "") for pin, _ in c.pins)
            for c in self.model.chips
            if len(c.pins) == 2 and ":C_" in c.footprint and c.ref in self.index
        }
        placed = [c for c in self.model.chips if c.ref in self.index]
        out: list[Pair] = []
        served: dict[str, int] = {}

        def join(chip: PlacedChip, pin: str, pad: int, capacitor: str, most: float) -> None:
            net = net_of[(chip.ref, pin)]
            other = self.model.chip(capacitor)
            live = next(p for p, _ in other.pins if net_of.get((capacitor, p)) == net)
            i, j = self.index[chip.ref], self.index[capacitor]
            out.append(Pair(i, pad, j, ends[(capacitor, live)][0], most))
            served[chip.ref] = served.get(chip.ref, 0) + 1
            del free[capacitor]

        # One for each pin before the second one of any; the greatest first, then the smallest
        # capacitor that is enough, so that it does not take the one another pin waits for.
        wants: list[tuple[int, float, int, PlacedChip, Fact, int, frozenset[str]]] = []
        for c in placed:
            for fact in c.facts:
                if fact.kind != "bypass":
                    continue
                pin, ref = fact.pins
                nets = frozenset(net_of.get((c.ref, p), "") for p in (pin, ref))
                spots = ends[(c.ref, pin)]
                for turn, k in enumerate(apart([self.at(self.index[c.ref], k) for k in spots])):
                    wants.append((turn, -fact.values[0], len(wants), c, fact, spots[k], nets))
        for _, least, _, c, fact, k, nets in sorted(wants, key=lambda w: w[:3]):
            near = [
                r
                for r, joined in free.items()
                if joined == nets and self.farads.get(r, math.inf) >= -least * 0.99
            ]
            if near:
                x, y = self.at(self.index[c.ref], k)
                best = min(
                    near,
                    key=lambda r: (
                        self.farads.get(r, math.inf),
                        self._reach(self.index[r], x, y),
                    ),
                )
                join(c, fact.pins[0], k, best, fact.values[1] * MM - 2 * GRID)
        for capacitor, nets in list(free.items()):
            if len(nets) != 2 or not nets & self._solid:
                continue
            choices = []
            for c in (c for c in placed if len(c.pins) > 2):
                on = [p for p, _ in c.pins if net_of.get((c.ref, p)) in nets]
                if {net_of[(c.ref, p)] for p in on} != nets:
                    continue
                pin = min(on, key=lambda p: len(ends[(c.ref, p)]))  # the supply, not the ground
                pad = ends[(c.ref, pin)][0]
                x, y = self.at(self.index[c.ref], pad)
                far = self._reach(self.index[capacitor], x, y)
                choices.append((served.get(c.ref, 0), far, c.ref, pin, pad))
            if choices:
                _, _, chip_ref, pin, pad = min(choices)
                join(self.model.chip(chip_ref), pin, pad, capacitor, math.inf)
        return out

    def _near(self, ends: Ends) -> list[Pair]:
        """What the datasheets and the board want close together."""
        return [
            Pair(self.index[a[0]], ends[a][0], self.index[b[0]], ends[b][0], most - 2 * GRID)
            for a, b, most in ((n.a, n.b, n.most) for n in self.model.near)
            if a in ends and b in ends
        ]

    def _reach(self, i: int, x: float, y: float) -> float:
        return math.hypot(self.parts[i].cx - x, self.parts[i].cy - y)

    # ---- as it is now --------------------------------------------------------------------

    def at(self, i: int, k: int) -> Point:
        p = self.parts[i]
        dx, dy = p.turned[p.turns][k]
        return p.cx + dx, p.cy + dy

    def lines(self) -> tuple[Array, npt.NDArray[np.int64]]:
        """The connections of all the nets, and the net of each."""
        found = [
            (n, *a, *b)
            for n, terminals in enumerate(self.terminals)
            for a, b in _tree([self.at(i, k) for i, k in terminals])
        ]
        rows = np.array(found, dtype=np.float64).reshape(-1, 5)
        return rows[:, 1:], rows[:, 0].astype(np.int64)

    def links(self) -> list[Link]:
        out = []
        lines, owners = self.lines()
        for n, terminals in enumerate(self.terminals):
            where = {self.at(i, k): self.parts[i].ref for i, k in terminals}
            for x0, y0, x1, y1 in lines[owners == n].tolist():
                a, b = (x0, y0), (x1, y1)
                ends = (where.get(a, ""), where.get(b, ""))
                if ends[0] != ends[1]:
                    out.append(Link(self.names[n], a, b, ends))
        return out

    def outside(self, rect: Rect) -> bool:
        """Whether a part there is too near to the edge of the board, or beyond it."""
        c = self.clearance - EPS
        x0, y0, x1, y1 = rect[0] - c, rect[1] - c, rect[2] + c, rect[3] + c
        corners = ((x0, y0), (x1, y0), (x1, y1), (x0, y1), ((x0 + x1) / 2, y0), ((x0 + x1) / 2, y1))
        return not all(inside(self.model.outline, x, y) for x, y in corners)

    def meet(self, p: Part, q: Part) -> bool:
        """Whether two parts are nearer than the clearance. On the two sides of the board, only
        the pads that go through count: a part cannot sit on the pins of a connector of the
        other side."""
        gap = self.clearance - EPS
        if p.side == q.side:
            return overlap(p.rect(), q.rect(), self.gaps[p.kind][q.kind] - EPS) > 0
        mine, theirs = p.through(), q.through()
        return (mine is not None and overlap(mine, q.rect(), gap) > 0) or (
            theirs is not None and overlap(p.rect(), theirs, gap) > 0
        )

    def score(self) -> Score:
        # Two fixed parts that meet are the choice of the designer, not of the placer.
        overlaps = sum(
            1
            for i, p in enumerate(self.parts)
            for q in self.parts[i + 1 :]
            if not (p.fixed and q.fixed) and self.meet(p, q)
        )
        outside = sum(1 for p in self.parts if not p.fixed and self.outside(p.rect()))
        lines, owners = self.lines()
        lengths = np.hypot(lines[:, 0] - lines[:, 2], lines[:, 1] - lines[:, 3])
        crossed = int(np.triu(crossing(lines, lines), 1)[owners[:, None] != owners].sum())
        copper = sum(
            width * math.dist(a, b)
            for width, ways in self.flows
            for a, b in _tree([self.at(*way) for way in ways])
        )
        return Score(float(lengths.sum()), overlaps, outside, crossed, copper)


def count_crossings(model: BoardModel, pads: Mapping[str, tuple[Pad, ...]]) -> int:
    """How many pairs of connections cross in the placement the program gives."""
    return Problem(model, 0.0, pads).score().crossings
