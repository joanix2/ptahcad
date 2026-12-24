"""Extract the outlines used by the ``text`` built-in from a TrueType font (ADR-031).

Run it only to change the font; the compiler reads the JSON file it writes:

    uv run --with fonttools python scripts/make_font.py Overpass-Bold.ttf \
        src/ptahcad/geometry/font.json

One capital height is 1000 units and the baseline is y = 0. Curves become polylines
within one unit. Overlapping contours are merged, so that solid outlines turn
counter-clockwise, holes turn clockwise, and none of them cross.
"""

from __future__ import annotations

import argparse
import json
import math
from itertools import pairwise
from pathlib import Path

from fontTools.pens.recordingPen import DecomposingRecordingPen
from fontTools.ttLib import TTFont
from manifold3d import CrossSection

UNITS = 1000  # one capital height
TOLERANCE = 1.0  # curve to chord, in these units
EXTRA = "ŒœŸ‘’“”–—…€→←↑↓"
CHARACTERS = [chr(c) for c in (*range(32, 127), *range(161, 256)) if c != 173] + list(EXTRA)

Point = tuple[float, float]


def curve(points: list[Point]) -> list[Point]:
    """Points of a quadratic or cubic Bezier arc, without its start."""
    n = len(points) - 1
    bend = max(
        math.dist((a[0] + c[0], a[1] + c[1]), (2 * b[0], 2 * b[1]))
        for a, b, c in zip(points, points[1:], points[2:], strict=False)
    )
    steps = max(1, math.ceil(math.sqrt(n * (n - 1) * bend / (8 * TOLERANCE))))
    out = []
    for i in range(1, steps + 1):
        t = i / steps
        weights = [math.comb(n, k) * t**k * (1 - t) ** (n - k) for k in range(n + 1)]
        out.append(
            (
                sum(w * p[0] for w, p in zip(weights, points, strict=True)),
                sum(w * p[1] for w, p in zip(weights, points, strict=True)),
            )
        )
    return out


def contours(glyphs: object, name: str, scale: float) -> list[list[Point]]:
    pen = DecomposingRecordingPen(glyphs)
    glyphs[name].draw(pen)  # type: ignore[index]
    out: list[list[Point]] = []
    for operation, raw in pen.value:
        points = [None if p is None else (p[0] * scale, p[1] * scale) for p in raw]
        if operation == "moveTo":
            out.append([points[0]])
        elif operation == "lineTo":
            out[-1].append(points[0])
        elif operation == "curveTo":
            out[-1] += curve([out[-1][-1], *points])
        elif operation == "qCurveTo":
            controls, end = points[:-1], points[-1]
            if end is None:  # a closed contour without any on-curve point
                end = middle(controls[-1], controls[0])
                out.append([end])
            knots = [middle(a, b) for a, b in pairwise(controls)]
            for control, knot in zip(controls, [*knots, end], strict=True):
                out[-1] += curve([out[-1][-1], control, knot])
    return out


def middle(a: Point, b: Point) -> Point:
    return ((a[0] + b[0]) / 2, (a[1] + b[1]) / 2)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("font", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    font = TTFont(args.font)
    glyphs, names = font.getGlyphSet(), font.getBestCmap()
    capital = max(y for contour in contours(glyphs, names[ord("H")], 1.0) for _, y in contour)
    scale = UNITS / capital
    table = {}
    for character in CHARACTERS:
        if (name := names.get(ord(character))) is None:
            print(f"no glyph for {character!r}")
            continue
        drawn = contours(glyphs, name, scale)
        clean = CrossSection.non_zero(drawn).to_polygons() if drawn else []
        table[character] = [
            round(glyphs[name].width * scale),
            [[round(v) for point in polygon for v in point] for polygon in clean],
        ]
    data = {
        "font": font["name"].getDebugName(4),
        "copyright": font["name"].getDebugName(0),
        "license": "SIL Open Font License 1.1, see font-OFL.txt",
        "capital_height": UNITS,
        "glyphs": table,
    }
    args.output.write_text(json.dumps(data, ensure_ascii=False, separators=(",", ":")) + "\n")
    print(f"{len(table)} glyphs, {args.output.stat().st_size} bytes")


if __name__ == "__main__":
    main()
