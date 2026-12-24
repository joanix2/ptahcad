"""Copper as pixels: areas, distances and outlines on a grid (ADR-033).

The copper of a board is a set of polygons per layer and net. Growing an area, checking
a gap or computing a current is simpler on a grid; this module goes from polygons to
pixels and back. Coordinates are those of KiCad: millimetres, y down.
"""

from __future__ import annotations

import math
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import Any

import numpy as np
import numpy.typing as npt
from scipy import ndimage
from skimage import measure

Mask = npt.NDArray[np.bool_]
Field = npt.NDArray[np.float64]
Points = Sequence[Sequence[float]]


@dataclass(frozen=True, slots=True)
class Grid:
    """Square pixels of ``pitch`` mm; pixel (i, j) is centred on (x0 + j, y0 + i) pitches."""

    x0: float
    y0: float
    pitch: float
    shape: tuple[int, int]  # rows (y), columns (x)

    def index(self, x: float, y: float) -> tuple[int, int]:
        return round((y - self.y0) / self.pitch), round((x - self.x0) / self.pitch)

    def at(self, i: float, j: float) -> tuple[float, float]:
        return self.x0 + j * self.pitch, self.y0 + i * self.pitch

    def empty(self) -> Mask:
        return np.zeros(self.shape, dtype=bool)

    def inside(self, rings: Iterable[Points]) -> tuple[slice, slice, Mask]:
        """The pixels whose centre is inside an odd number of rings, in the window that
        holds them: an outline with its holes. Each edge toggles, on every row it meets,
        the pixels at its right."""
        starts, ends = [], []
        for ring in rings:
            p = np.asarray(ring, dtype=float)
            starts.append(p)
            ends.append(np.roll(p, -1, axis=0))
        a = (np.concatenate(starts) - (self.x0, self.y0)) / self.pitch
        b = (np.concatenate(ends) - (self.x0, self.y0)) / self.pitch
        top = max(int(np.ceil(a[:, 1].min())), 0)
        bottom = min(int(np.floor(a[:, 1].max())) + 1, self.shape[0])
        left = min(max(int(np.ceil(a[:, 0].min())), 0), self.shape[1])
        right = min(int(np.floor(a[:, 0].max())) + 1, self.shape[1])
        window = (slice(top, max(bottom, top)), slice(left, max(right, left)))
        if bottom <= top or right <= left:
            return (*window, np.zeros((max(bottom - top, 0), max(right - left, 0)), dtype=bool))
        down = a[:, 1] > b[:, 1]
        a[down], b[down] = b[down], a[down].copy()
        first = np.clip(np.ceil(a[:, 1]).astype(int), top, bottom)
        last = np.clip(np.ceil(b[:, 1]).astype(int), top, bottom)  # a row on a corner counts once
        rows = last - first
        edge = np.repeat(np.arange(len(a)), rows)
        row = np.concatenate([np.arange(i, j) for i, j in zip(first, last, strict=True)] or [first])
        slope = (b[edge, 0] - a[edge, 0]) / (b[edge, 1] - a[edge, 1])
        x = a[edge, 0] + (row - a[edge, 1]) * slope
        column = np.clip(np.ceil(x).astype(int) - left, 0, right - left)
        toggles = np.zeros((bottom - top, right - left + 1), dtype=np.int32)
        np.add.at(toggles, (row - top, column), 1)
        return (*window, np.cumsum(toggles[:, :-1], axis=1) % 2 == 1)

    def polygon(self, mask: Mask, points: Points, value: bool = True) -> None:
        """Fill (or clear) the pixels whose centre is inside a polygon."""
        rows, columns, found = self.inside([points])
        mask[rows, columns][found] = value

    def shapes(self, mask: Mask, shapes: Iterable[dict[str, Any]]) -> None:
        """Fill polygons with holes, as KiCad gives them."""
        for s in shapes:
            rows, columns, found = self.inside([s["outline"], *s["holes"]])
            mask[rows, columns] |= found

    def disc(self, mask: Mask, x: float, y: float, r: float) -> None:
        i, j = (y - self.y0) / self.pitch, (x - self.x0) / self.pitch
        reach = max(r / self.pitch, 0.6)
        top, left = max(math.ceil(i - reach), 0), max(math.ceil(j - reach), 0)
        window = mask[top : math.floor(i + reach) + 1, left : math.floor(j + reach) + 1]
        rows, columns = np.ogrid[: window.shape[0], : window.shape[1]]
        window |= (rows + top - i) ** 2 + (columns + left - j) ** 2 < reach**2

    def track(self, mask: Mask, a: Sequence[float], b: Sequence[float], width: float) -> None:
        """A segment with round ends."""
        dx, dy = b[0] - a[0], b[1] - a[1]
        length = math.hypot(dx, dy)
        if length > 0:
            nx, ny = -dy / length * width / 2, dx / length * width / 2
            corners = [
                (a[0] + nx, a[1] + ny),
                (b[0] + nx, b[1] + ny),
                (b[0] - nx, b[1] - ny),
                (a[0] - nx, a[1] - ny),
            ]
            self.polygon(mask, corners)
        for x, y in (a, b):
            self.disc(mask, x, y, width / 2)


def grid_for(edge: Iterable[dict[str, Any]], pitch: float, margin: float = 0.5) -> Grid:
    """The grid that covers the outline of a board."""
    points = np.concatenate([np.asarray(s["outline"], dtype=float) for s in edge])
    x0, y0 = points.min(axis=0) - margin
    x1, y1 = points.max(axis=0) + margin
    shape = (int((y1 - y0) / pitch) + 2, int((x1 - x0) / pitch) + 2)
    return Grid(float(x0), float(y0), pitch, shape)


def distance(mask: Mask, pitch: float) -> Field:
    """Distance in mm from each pixel to the nearest pixel of the mask."""
    if not mask.any():
        return np.full(mask.shape, np.inf)
    out: Field = ndimage.distance_transform_edt(~mask) * pitch
    return out


def clear(mask: Mask, pitch: float, gap: float) -> Mask:
    """The pixels surely farther than ``gap`` mm from the mask: its true edge is up to one
    pixel away from the centre of its last pixel."""
    out: Mask = distance(mask, pitch) >= gap + pitch
    return out


def wide(mask: Mask, pitch: float, width: float) -> Mask:
    """The mask without its parts narrower than ``width`` mm: a pencil that thick draws it."""
    inside = distance(~mask, pitch) > width / 2
    out: Mask = mask & (distance(inside, pitch) <= width / 2)
    return out


def joined(mask: Mask, seeds: Mask) -> Mask:
    """The parts of the mask that touch the seeds."""
    labels, count = ndimage.label(mask)
    if count == 0:
        return np.zeros_like(mask)
    keep = np.zeros(count + 1, dtype=bool)
    keep[np.unique(labels[seeds & mask])] = True
    keep[0] = False
    out: Mask = keep[labels]
    return out


def outlines(mask: Mask, grid: Grid, tolerance: float) -> list[list[list[float]]]:
    """The outer outlines of the mask, simplified, in mm. Holes are left to KiCad, which
    cuts around the copper of the other nets by itself."""
    padded = np.pad(ndimage.binary_fill_holes(mask), 1)
    found = []
    for contour in measure.find_contours(padded.astype(float), 0.5):
        line = measure.approximate_polygon(contour, tolerance / grid.pitch)
        if len(line) < 4:
            continue
        found.append([[round(v, 3) for v in grid.at(i - 1, j - 1)] for i, j in line[:-1]])
    return found
