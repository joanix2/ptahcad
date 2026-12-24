"""Nest panels by their true shape: in each other's hollows, notches and cut-outs.

``ptahcad.laser.nest`` packs bounding rectangles, which is quick and fits boxes. Here every
panel becomes a mask of 1 mm cells, tried in its four quarter turns at every place of the
sheet at once (a correlation), and goes to the first free one. A cell belongs to a panel as
soon as it could lie within half a gap of it, so two panels whose masks do not meet are at
least one gap apart. Deterministic: the shuffled orders come from a fixed generator.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, replace
from typing import Any

import numpy as np

from ptahcad.laser.nest import SHEET_MARGIN, Item, Layout, Orientation, Placed, shuffles
from ptahcad.laser.panel import Panel, Polygon, area

CELL = 1.0  # mm
# Half the diagonal of a cell, plus the sagitta of the rounded corners of an offset.
SAFETY = CELL * math.sqrt(0.5) + 0.05
ORDERS = 10


@dataclass(slots=True)
class _Turn:
    """A panel in one orientation, ready to be tried everywhere on a sheet."""

    o: Orientation
    mask: Any  # cells, padded all around
    spectrum: Any
    across: int  # how many cells it can move by on an empty sheet, along x and y
    down: int


@dataclass(slots=True)
class _Sheet:
    cells: Any
    spectrum: Any
    placed: list[Placed]


def _fill(loops: list[Polygon], width: int, height: int) -> Any:
    """The cells whose centre is inside the loops (even-odd), as a boolean grid."""
    flips = np.zeros((height, width + 1), dtype=np.int64)
    for loop in loops:
        for (xa, ya), (xb, yb) in zip(loop, [*loop[1:], loop[0]], strict=True):
            if ya == yb:
                continue
            low, high = min(ya, yb), max(ya, yb)
            rows = np.arange(math.ceil(low / CELL - 0.5), math.ceil(high / CELL - 0.5))
            if len(rows) == 0:
                continue
            xs = xa + ((rows + 0.5) * CELL - ya) * (xb - xa) / (yb - ya)
            columns = np.clip(np.ceil(xs / CELL - 0.5).astype(np.int64), 0, width)
            np.add.at(flips, (rows, columns), 1)
    return np.cumsum(flips, axis=1)[:, :width] % 2 == 1


def _turning_left(there: Placed, loop: Polygon) -> Polygon:
    placed = [there.to_sheet(p) for p in loop]
    return placed if area(placed) > 0 else placed[::-1]


def _turns(item: Item, room: tuple[float, float], gap: float, pad: int, shape: Any) -> list[_Turn]:
    import manifold3d as m3d  # noqa: PLC0415 - topo extra

    out: list[_Turn] = []
    for first in item.orientations:
        for half in (False, True):
            o = replace(first, free=None, half_turn=half)
            if o.w > room[0] + 1e-6 or o.h > room[1] + 1e-6:
                continue
            there = Placed(item, pad * CELL, pad * CELL, o)
            section = m3d.CrossSection([_turning_left(there, item.poly)])
            if item.cuts:
                section -= m3d.CrossSection([_turning_left(there, c) for c in item.cuts])
            section = section.offset(gap / 2 + SAFETY, m3d.JoinType.Round, 2.0, 64)
            grown = [[(float(x), float(y)) for x, y in loop] for loop in section.to_polygons()]
            columns = math.ceil(o.w / CELL) + 2 * pad
            rows = math.ceil(o.h / CELL) + 2 * pad
            mask = _fill(grown, columns, rows)
            if any(t.mask.shape == mask.shape and bool((t.mask == mask).all()) for t in out):
                continue
            spectrum = np.conj(np.fft.rfft2(mask, shape))
            across = int((room[0] - o.w + 1e-6) / CELL)
            down = int((room[1] - o.h + 1e-6) / CELL)
            out.append(_Turn(o, mask, spectrum, across, down))
    return out


def _place(sheet: _Sheet, turns: list[_Turn], shape: Any, x_first: bool) -> tuple[_Turn, int, int]:
    """The free place nearest to the corner of the sheet, over the turns; -1 if none."""
    best: tuple[float, _Turn, int, int] | None = None
    for turn in turns:
        meets = np.fft.irfft2(sheet.spectrum * turn.spectrum, shape)
        free = meets[: turn.down + 1, : turn.across + 1] < 0.5
        if not free.any():
            continue
        ys, xs = np.nonzero(free)
        # What counts is how far the panel reaches, then how far it is pushed aside.
        ends = (xs + turn.o.w, ys + turn.o.h) if x_first else (ys + turn.o.h, xs + turn.o.w)
        score = ends[0] * 1e4 + ends[1]
        k = int(np.argmin(score))
        if best is None or float(score[k]) < best[0] - 1e-6:
            best = (float(score[k]), turn, int(xs[k]), int(ys[k]))
    return (turns[0], -1, -1) if best is None else best[1:]


def _pack(order: list[tuple[Item, list[_Turn]]], shape: Any, x_first: bool) -> list[list[Placed]]:
    sheets: list[_Sheet] = []
    for item, turns in order:
        for sheet in sheets:
            turn, x, y = _place(sheet, turns, shape, x_first)
            if x >= 0:
                break
        else:
            sheet = _Sheet(np.zeros(shape, dtype=bool), None, [])
            sheets.append(sheet)
            turn, x, y = turns[0], 0, 0
        rows, columns = turn.mask.shape
        sheet.cells[y : y + rows, x : x + columns] |= turn.mask
        sheet.spectrum = np.fft.rfft2(sheet.cells)
        at = (SHEET_MARGIN + x * CELL, SHEET_MARGIN + y * CELL)
        sheet.placed.append(Placed(item, *at, turn.o))
    return [s.placed for s in sheets]


def nest_tight(panels: list[Panel], sheet: tuple[float, float], kerf: float, gap: float) -> Layout:
    """Pack the panels on as few sheets as possible, the last one as little used as possible."""
    room = (sheet[0] - 2 * SHEET_MARGIN, sheet[1] - 2 * SHEET_MARGIN)
    pad = math.ceil((gap / 2 + SAFETY) / CELL) + 1
    # One size for every transform, with room for a mask at any place and no wrap-around.
    shape = tuple(_smooth(math.ceil(r / CELL) + 2 * pad) for r in (room[1], room[0]))
    ready: list[tuple[Item, list[_Turn]]] = []
    items, too_big = [], []
    for panel in panels:
        item, fits = Item.of(panel, sheet, kerf, gap)
        turns = _turns(item, room, gap, pad, shape) if fits else []
        if turns:
            items.append(item)
            ready.append((item, turns))
        else:
            too_big.append(panel.name)
    best: tuple[float, list[list[Placed]]] | None = None
    for order in shuffles(ready, ORDERS, lambda pair: pair[0]):
        for x_first in (True, False):
            sheets = _pack(order, shape, x_first)
            last = sheets[-1] if sheets else []
            reach = max((p.x + p.w for p in last), default=0.0) * sheet[1]
            score = len(sheets) * 1e12 + min(
                reach, max((p.y + p.h for p in last), default=0.0) * sheet[0]
            )
            if best is None or score < best[0]:
                best = (score, sheets)
    placed = best[1] if best is not None else []
    used = sum(i.net_area for i in items)
    fill = used / (len(placed) * sheet[0] * sheet[1]) if placed else 0.0
    return Layout(placed, fill, too_big)


def _smooth(n: int) -> int:
    """The next length whose only factors are 2, 3 and 5: quick to transform."""
    while True:
        rest = n
        for factor in (2, 3, 5):
            while rest % factor == 0:
                rest //= factor
        if rest == 1:
            return n
        n += 1
