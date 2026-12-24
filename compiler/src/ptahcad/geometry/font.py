"""Outlines of the font of the ``text`` built-in (ADR-031).

``font.json`` is written by ``scripts/make_font.py``: the compiler needs no font
library and the same program gives the same letters on every computer.
"""

from __future__ import annotations

import json
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from fractions import Fraction
from functools import lru_cache
from importlib import resources

Point = tuple[Fraction, Fraction]
Outline = tuple[Point, ...]


@dataclass(frozen=True, slots=True)
class Glyph:
    """A character on the baseline y = 0, in capital heights.

    Solid outlines turn counter-clockwise, holes turn clockwise; none of them cross.
    """

    advance: Fraction
    outlines: tuple[Outline, ...]


@lru_cache(maxsize=1)
def glyphs() -> Mapping[str, Glyph]:
    data = json.loads(resources.files(__package__).joinpath("font.json").read_text("utf-8"))
    units = data["capital_height"]
    return {
        character: Glyph(
            Fraction(advance, units),
            tuple(
                tuple(
                    (Fraction(x, units), Fraction(y, units))
                    for x, y in zip(flat[::2], flat[1::2], strict=True)
                )
                for flat in outlines
            ),
        )
        for character, (advance, outlines) in data["glyphs"].items()
    }


def layout(content: str) -> tuple[tuple[Outline, tuple[Outline, ...]], ...]:
    """The strokes of ``content`` on one line, each with its holes.

    The ink is centred on x = 0 and the capitals on y = 0. Every character must be in
    :func:`glyphs`.
    """
    table = glyphs()
    pen = Fraction(0)
    strokes: list[tuple[Outline, tuple[Outline, ...]]] = []
    for character in content:
        glyph = table[character]
        placed = [tuple((x + pen, y) for x, y in outline) for outline in glyph.outlines]
        pen += glyph.advance
        solids = sorted((o for o in placed if _area(o) > 0), key=_area)
        holes: dict[Outline, list[Outline]] = {solid: [] for solid in solids}
        for hole in placed:
            if _area(hole) < 0:  # it belongs to the smallest stroke around it
                holes[next(s for s in solids if _inside(hole[0], s))].append(hole)
        strokes += [(solid, tuple(holes[solid])) for solid in solids]
    if not strokes:
        return ()
    xs = [x for solid, _ in strokes for x, _ in solid]
    middle = (min(xs) + max(xs)) / 2

    def centred(outline: Outline) -> Outline:
        return tuple((x - middle, y - Fraction(1, 2)) for x, y in outline)

    return tuple((centred(solid), tuple(map(centred, own))) for solid, own in strokes)


def _edges(outline: Outline) -> Iterator[tuple[Point, Point]]:
    return zip(outline, (*outline[1:], outline[0]), strict=True)


def _area(outline: Outline) -> Fraction:
    """Twice the signed area: positive for a stroke, negative for a hole."""
    return sum((a[0] * b[1] - b[0] * a[1] for a, b in _edges(outline)), Fraction(0))


def _inside(point: Point, outline: Outline) -> bool:
    x, y = point
    crossings = 0
    for (ax, ay), (bx, by) in _edges(outline):
        if (ay > y) != (by > y) and x < ax + (bx - ax) * (y - ay) / (by - ay):
            crossings += 1
    return crossings % 2 == 1
