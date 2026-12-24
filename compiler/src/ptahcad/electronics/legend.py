"""The printed names: what a person needs to read to plug in a cable (ADR-033).

Each connector, button, light and wire pad whose ``value`` names what it is for gets this
name printed next to it; the board carries its own name too. A name goes where it covers no
pad, no part, no hole and no other name, and nearer to its part than to any other: a name
that could be read for the neighbour is worse than none. One that finds no room leaves its
place to the designator (``J4``), which the plan and the report give back to the name. The
signs of the pins (``mark``: +, -, or the word of an end) come first, each in front of its own
pad; in a row of connectors, those of the ends find room, and are enough. A part that nothing
printed tells how to turn is reported (``unsaid``).
"""

from __future__ import annotations

import math
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass
from typing import Any

from ptahcad.pcb.footprints import Pad, bounds, taken
from ptahcad.pcb.kicad import ORIGIN
from ptahcad.pcb.make import BoardModel, PlacedChip

SIZES = (1.0, 0.8)  # mm, height of the letters; under 0.8 the house does not print them well
ADVANCE = 0.95  # width of a letter against its height, KiCad's stroke font
STEP = 0.5  # mm between two tries
FARTHEST = 6.0  # mm between a part and its name
CLOSE = 1.0  # mm between a part and the sign of one of its pads
ROW = 5.0  # mm: a sign is not said again for a pad this near
AIR = 0.2  # mm around a name
NAMED = ("Connector", "TerminalBlock", "Button", "TestPoint:TestPoint_THT", "Fuse", "LED", "Switch")
BOTH_WAYS = ("Connector_PinHeader", "Connector_PinSocket", "TerminalBlock")  # nothing guides a plug

Box = tuple[float, float, float, float]


@dataclass(frozen=True, slots=True)
class Name:
    text: str
    x: float  # mm, board frame, centre
    y: float
    angle: float  # degrees
    side: str
    size: float = SIZES[0]

    @property
    def box(self) -> Box:
        return _box(self.x, self.y, *_span(self.text, self.size, self.angle))

    def to_order(self) -> dict[str, Any]:
        """As KiCad's side draws it, in KiCad's frame."""
        return {
            "text": self.text,
            "x": round(ORIGIN[0] + self.x, 3),
            "y": round(ORIGIN[1] - self.y, 3),
            "angle": self.angle,
            "size": self.size,
            "layer": "B.SilkS" if self.side == "bottom" else "F.SilkS",
        }


def _box(x: float, y: float, w: float, h: float) -> Box:
    return (x - w / 2, y - h / 2, x + w / 2, y + h / 2)


def _meets(a: Box, b: Box, air: float = AIR) -> bool:
    return (
        a[0] < b[2] + air and b[0] < a[2] + air and a[1] < b[3] + air and b[1] < a[3] + air
    )  # fmt: skip


def _span(text: str, size: float, angle: float) -> tuple[float, float]:
    w, h = len(text) * size * ADVANCE, size * 1.3
    return (h, w) if angle == 90 else (w, h)


def named(chip: PlacedChip) -> bool:
    """A part that a person looks for: its value says what it is for."""
    return chip.footprint.startswith(NAMED) and chip.value != chip.ref


def _places(
    box: Box, text: str, size: float, farthest: float = FARTHEST, slide: int = 6
) -> Iterator[tuple[float, float, float, Box]]:
    """Places around a box, the nearest first: above, below, then on the sides."""
    x, y = (box[0] + box[2]) / 2, (box[1] + box[3]) / 2
    tries = []
    for angle in (0, 90) if len(text) > 1 else (0,):
        w, h = _span(text, size, angle)
        for k in range(int(farthest / STEP)):
            far = AIR + k * STEP
            for along in range(-slide, slide + 1):
                shift = along * STEP
                cost = far + 0.3 * abs(shift) + (0.4 if angle else 0.0)
                tries += [
                    (cost, x + shift, box[3] + far + h / 2, angle, w, h),
                    (cost + 0.05, x + shift, box[1] - far - h / 2, angle, w, h),
                    (cost + 0.1, box[2] + far + w / 2, y + shift, angle, w, h),
                    (cost + 0.15, box[0] - far - w / 2, y + shift, angle, w, h),
                ]
    for _, a, b, angle, w, h in sorted(tries):
        yield a, b, float(angle), _box(a, b, w, h)


def _far(x: float, y: float, box: Box) -> float:
    return math.hypot(max(box[0] - x, 0.0, x - box[2]), max(box[1] - y, 0.0, y - box[3]))


def gap_between(a: Box, b: Box) -> float:
    dx, dy = max(a[0] - b[2], b[0] - a[2], 0.0), max(a[1] - b[3], b[1] - a[3], 0.0)
    return math.hypot(dx, dy)


def _beside(
    pad: Box, others: list[Box], body: Box, sign: str
) -> Iterator[tuple[float, float, float, Box]]:
    """Places for the sign of a pad: out of the body, in front of the pad, the nearest first;
    never where another pad of the part is nearer."""
    across = (pad[0], body[1], pad[2], body[3])
    along = (body[0], pad[1], body[2], pad[3])
    spots = [
        (_far(x, y, pad), (x, y, angle, box))
        for around in (across, along)
        for x, y, angle, box in _places(around, sign, SIZES[0], CLOSE, 0)
        if not _meets(box, body, 0.0) and all(_far(x, y, pad) < _far(x, y, o) for o in others)
    ]
    return iter([spot for _, spot in sorted(spots, key=lambda s: s[0])])


class _Print:
    """What is printed so far, and what it must not cover."""

    def __init__(
        self, model: BoardModel, pads: Mapping[str, tuple[Pad, ...]], chips: list[PlacedChip]
    ) -> None:
        self.pads = pads
        self.extent = model.extent
        self.out: list[Name] = []
        self.taken: dict[str, list[Box]] = {"top": [], "bottom": []}
        for c in chips:
            for pad in pads.get(c.ref, ()):
                for side in ("top", "bottom") if pad.through else (c.side,):
                    self.taken[side].append(bounds((pad,)))
            if c.extent is not None and c.assembled:
                self.taken[c.side].append(c.extent)
        for x, y, r in model.holes:
            for boxes in self.taken.values():
                boxes.append(_box(x, y, 2 * r + 1.5, 2 * r + 1.5))  # the head of the screw

    def put(
        self,
        text: str,
        side: str,
        spots: Iterable[tuple[float, float, float, Box]],
        *,
        size: float = SIZES[0],
        rim: float = 0.3,
    ) -> bool:
        x0, y0, x1, y1 = self.extent
        for x, y, angle, box in spots:
            if box[0] <= x0 + rim or box[1] <= y0 + rim or box[2] >= x1 - rim or box[3] >= y1 - rim:
                continue
            if not any(_meets(box, b) for b in self.taken[side]):
                self.out.append(Name(text, round(x, 3), round(y, 3), angle, side, size))
                self.taken[side].append(box)
                return True
        return False

    def signs(self, chips: Iterable[PlacedChip], rim: float) -> None:
        """The signs of the pins, once for the parts of a row: two that are the same and
        close to each other tell nothing more."""
        for c in chips:
            own = self.pads.get(c.ref, ())
            for pin, sign in _marks(c):
                here = _pads_of(c, pin, self.pads)
                others = [bounds((p,)) for p in own if p not in here]
                if not here:
                    continue
                spot = bounds(here)
                if any(n.text == sign and _far(n.x, n.y, spot) < ROW for n in self.out):
                    continue
                self.put(sign, c.side, _beside(spot, others, taken(c, own), sign), rim=rim)


class _Near:
    """Places for a word next to its part, nearer to it than to any other named part."""

    def __init__(self, chips: Iterable[PlacedChip], pads: Mapping[str, tuple[Pad, ...]]) -> None:
        self.chips = [c for c in chips if named(c)]
        self.boxes = {c.ref: taken(c, pads.get(c.ref, ())) for c in self.chips}

    def __call__(
        self, chip: PlacedChip, text: str, size: float
    ) -> Iterator[tuple[float, float, float, Box]]:
        own = self.boxes[chip.ref]
        rivals = [self.boxes[o.ref] for o in self.chips if o.side == chip.side and o is not chip]
        for spot in _places(own, text, size):
            far = gap_between(spot[3], own)
            if all(far < gap_between(spot[3], r) for r in rivals):
                yield spot


def reserved(
    model: BoardModel, pads: Mapping[str, tuple[Pad, ...]], rim: float = 0.3
) -> tuple[tuple[str, Box], ...]:
    """Room to keep, by side, in front of the parts that do not move: for the signs of their
    pins and for their designator. A + and a - next to a supply are worth more than a shorter
    track."""
    fixed = [c for c in model.chips if c.fixed or not c.assembled]
    print_ = _Print(model, pads, fixed)
    print_.signs(fixed, rim)
    near = _Near(fixed, pads)
    for c in near.chips:
        print_.put(c.ref, c.side, near(c, c.ref, SIZES[0]), rim=rim)
    boxes = ((n, _span(n.text, n.size, n.angle)) for n in print_.out)
    return tuple((n.side, _box(n.x, n.y, w + 2 * AIR, h + 2 * AIR)) for n, (w, h) in boxes)


def names(
    model: BoardModel, pads: Mapping[str, tuple[Pad, ...]], *, title: str = "", rim: float = 0.3
) -> tuple[list[Name], list[str]]:
    """The names that find room, and the parts that keep neither name nor designator."""
    chips = list(model.chips)
    print_ = _Print(model, pads, chips)
    print_.signs(sorted(chips, key=lambda c: not (c.fixed or not c.assembled)), rim)
    near = _Near(chips, pads)
    left = sorted(near.chips, key=lambda c: (-len(c.value), c.ref))
    for text in ("value", "ref"):
        for c in tuple(left):
            word = getattr(c, text)
            if any(print_.put(word, c.side, near(c, word, s), size=s, rim=rim) for s in SIZES):
                left.remove(c)
    if title:
        x0, y0, x1, y1 = model.extent
        centre = ((x0 + x1) / 2, (y0 + y1) / 2)
        spots = sorted(
            (math.hypot(x - centre[0], y - centre[1]), x, y)
            for x in _steps(x0, x1)
            for y in _steps(y0, y1)
        )
        w, h = _span(title, SIZES[0], 0)
        for side in ("bottom", "top"):
            free = ((x, y, 0.0, _box(x, y, w, h)) for _, x, y in spots)
            if print_.put(title, side, free, rim=rim):
                break
    return print_.out, [c.ref for c in left]


def unsaid(
    model: BoardModel, pads: Mapping[str, tuple[Pad, ...]], printed: Iterable[Name]
) -> list[str]:
    """The parts that nothing printed tells how to turn: no sign next to them, nor in their
    row, but at their very middle, where it says the same both ways round. Asked of those that
    have signs, and of the plugs that go in both ways."""
    marks = [
        (c, sign, bounds(here))
        for c in model.chips
        for pin, sign in _marks(c)
        if (here := _pads_of(c, pin, pads))
    ]
    said: set[int] = set()
    for n in printed:
        same = [k for k, (c, sign, _) in enumerate(marks) if (sign, c.side) == (n.text, n.side)]
        if same:
            said.add(min(same, key=lambda k: _far(n.x, n.y, marks[k][2])))
    left = set(range(len(marks))) - said
    while row := {k for k in left if any(_one_row(marks[k], marks[o]) for o in said)}:
        said |= row
        left -= row
    told = {
        _device(c)
        for c, _, spot in (marks[k] for k in said)
        if not _middle(spot, pads[c.ref])
    }  # fmt: skip
    asked = [c for c in model.chips if _marks(c) or c.footprint.startswith(BOTH_WAYS)]
    return [c.ref for c in asked if len(pads.get(c.ref, ())) > 1 and _device(c) not in told]


def _device(chip: PlacedChip) -> str:
    """What the part is a piece of: one sign is enough for the two sockets of a module."""
    return next((f.pins[0] for f in chip.facts if f.kind == "piece"), chip.ref)


def _marks(chip: PlacedChip) -> list[tuple[str, str]]:
    """The pins that have a sign, with it."""
    return [(f.pins[0], f.pins[1]) for f in chip.facts if f.kind == "mark"]


def _pads_of(chip: PlacedChip, pin: str, pads: Mapping[str, tuple[Pad, ...]]) -> tuple[Pad, ...]:
    return tuple(p for p in pads.get(chip.ref, ()) if p.number in dict(chip.pins)[pin])


def _one_row(a: tuple[PlacedChip, str, Box], b: tuple[PlacedChip, str, Box]) -> bool:
    """Two pads with the same sign, so close that one sign is enough."""
    return (a[1], a[0].side) == (b[1], b[0].side) and gap_between(a[2], b[2]) < ROW


def _middle(spot: Box, own: tuple[Pad, ...]) -> bool:
    whole = bounds(own)
    return all(abs(spot[k] + spot[k + 2] - whole[k] - whole[k + 2]) < AIR for k in (0, 1))


def words_of(chips: Iterable[PlacedChip]) -> set[str]:
    """The signs that are words: the end of a part where something goes."""
    return {sign for c in chips for _, sign in _marks(c) if len(sign) > 1}


def shortened(chips: Iterable[PlacedChip], printed: Iterable[Name]) -> list[PlacedChip]:
    """The parts that carry their designator in place of their name."""
    texts = {(n.text, n.side) for n in printed}
    return [c for c in chips if named(c) and (c.ref, c.side) in texts]


def _steps(low: float, high: float) -> list[float]:
    n = max(int((high - low) / STEP), 1)
    return [low + (high - low) * k / n for k in range(n + 1)]
