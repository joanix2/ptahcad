"""The pads of a KiCad footprint, read from its ``.kicad_mod`` file (ADR-033).

Placement needs to know where the pads really are: two connections cross or not
according to the pads they join, not to the centres of the bodies. The files are only
read, from the library folder found on the machine or named by the caller; without them,
placement falls back on the bodies.

Pad positions are given in the frame of the program: millimetres, y up, before the
rotation of the part. A part on the bottom side is mirrored as KiCad does it.
"""

from __future__ import annotations

import math
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from ptahcad.pcb.make import BoardModel, PlacedChip
from ptahcad.pcb.sexpr import Tree, child, children, parse

Rect = tuple[float, float, float, float]
SERVED = 3.0  # mm: one capacitor serves the pads of a pin that are this near to each other
Spacing = tuple[tuple[str, str, float], ...]  # patterns of the names of two footprints, mm


@dataclass(frozen=True, slots=True)
class Pad:
    number: str
    x: float  # mm, from the origin of the footprint, y up
    y: float
    w: float  # mm, along x before `angle`
    h: float
    angle: float  # degrees, counter-clockwise
    through: bool  # goes through the board: copper on both sides

    def corners(self) -> tuple[tuple[float, float], ...]:
        a = math.radians(self.angle)
        c, s = math.cos(a), math.sin(a)
        half = ((-1, -1), (1, -1), (1, 1), (-1, 1))
        return tuple(
            (
                self.x + c * i * self.w / 2 - s * j * self.h / 2,
                self.y + s * i * self.w / 2 + c * j * self.h / 2,
            )
            for i, j in half
        )


def _floats(tree: Tree | None) -> list[float]:
    out: list[float] = []
    for item in tree or []:
        try:
            out.append(float(str(item)))
        except ValueError:
            continue
    return out


@lru_cache(maxsize=512)
def read(path: str) -> tuple[Pad, ...]:
    """The copper pads of a footprint file."""
    tree = parse(Path(path).read_text(encoding="utf-8"))
    pads: list[Pad] = []
    for item in children(tree, "pad"):
        layers = [str(x) for x in child(item, "layers") or []]
        if not any(x in ("F.Cu", "*.Cu", "F&B.Cu") for x in layers):
            continue
        at, size = _floats(child(item, "at")), _floats(child(item, "size"))
        if len(at) < 2 or len(size) < 2:
            continue
        angle = at[2] if len(at) > 2 else 0.0
        pads.append(
            Pad(str(item[1]), at[0], -at[1], size[0], size[1], angle, str(item[2]) == "thru_hole")
        )
    return tuple(pads)


def find(footprint: str, folders: tuple[str, ...]) -> tuple[Pad, ...] | None:
    """The pads of ``Library:Name``, from the first folder that has it."""
    library, _, name = footprint.partition(":")
    for folder in folders:
        path = Path(folder) / f"{library}.pretty" / f"{name}.kicad_mod"
        if path.is_file():
            return read(str(path))
    return None


def on_board(chip: PlacedChip, pads: tuple[Pad, ...]) -> tuple[Pad, ...]:
    """The pads of a part where the program puts it, in the board frame."""
    turn = math.radians(chip.rotation)
    c, s = math.cos(turn), math.sin(turn)
    flip = -1.0 if chip.side == "bottom" else 1.0
    return tuple(
        Pad(
            p.number,
            chip.x + c * p.x - s * flip * p.y,
            chip.y + s * p.x + c * flip * p.y,
            p.w,
            p.h,
            chip.rotation + flip * p.angle,
            p.through,
        )
        for p in pads
    )


def board_pads(model: BoardModel, folders: tuple[str, ...]) -> Mapping[str, tuple[Pad, ...]]:
    """The placed pads of every part whose footprint is found."""
    found: dict[str, tuple[Pad, ...]] = {}
    for chip in model.chips:
        pads = find(chip.footprint, folders)
        if pads:
            found[chip.ref] = on_board(chip, pads)
    return found


def apart(points: Sequence[tuple[float, float]]) -> list[int]:
    """Among the pads of one pin, those that each ask for a capacitor of their own: the four
    supply pads around a microcontroller, but one of the five side by side of a power switch."""
    kept: list[int] = []
    for k, (x, y) in enumerate(points):
        if all(math.hypot(x - points[j][0], y - points[j][1]) > SERVED for j in kept):
            kept.append(k)
    return kept


def bounds(pads: tuple[Pad, ...]) -> Rect:
    points = [q for p in pads for q in p.corners()]
    xs, ys = [q[0] for q in points], [q[1] for q in points]
    return (min(xs), min(ys), max(xs), max(ys))


def taken(chip: PlacedChip, pads: tuple[Pad, ...]) -> Rect:
    """What a part covers: its body and its pads."""
    boxes = [b for b in (chip.extent, bounds(pads) if pads else None) if b is not None]
    if not boxes:
        return (chip.x, chip.y, chip.x, chip.y)
    return (
        min(b[0] for b in boxes),
        min(b[1] for b in boxes),
        max(b[2] for b in boxes),
        max(b[3] for b in boxes),
    )


def room_between(a: str, b: str, spacing: Spacing) -> float:
    """What the machines of the house ask between two parts, by the names of their footprints:
    the first line that fits; 0 when it asks nothing."""
    one, other = (name.rsplit(":", 1)[-1] for name in (a, b))
    for first, second, room in spacing:
        for x, y in ((one, other), (other, one)):
            if re.search(first, x) and re.search(second, y):
                return room
    return 0.0
