"""STL (binary or ASCII) to an indexed triangle mesh for WebGL."""

from __future__ import annotations

import struct
from typing import Any


def _ascii_triangles(data: bytes) -> list[tuple[float, float, float]]:
    verts: list[tuple[float, float, float]] = []
    for line in data.decode("ascii", "replace").splitlines():
        parts = line.split()
        if len(parts) == 4 and parts[0] == "vertex":
            verts.append((float(parts[1]), float(parts[2]), float(parts[3])))
    return verts


def _binary_triangles(data: bytes) -> list[tuple[float, float, float]]:
    (count,) = struct.unpack_from("<I", data, 80)
    verts: list[tuple[float, float, float]] = []
    offset = 84
    for _ in range(count):
        values = struct.unpack_from("<12f", data, offset)
        verts.extend((values[3 + 3 * k], values[4 + 3 * k], values[5 + 3 * k]) for k in range(3))
        offset += 50
    return verts


def read_stl(data: bytes) -> dict[str, Any]:
    """Deduplicated vertices (mm) and triangle indices, plus the bounding box."""
    is_binary = len(data) >= 84 and len(data) == 84 + 50 * struct.unpack_from("<I", data, 80)[0]
    raw = _binary_triangles(data) if is_binary else _ascii_triangles(data)
    index: dict[tuple[float, float, float], int] = {}
    positions: list[float] = []
    indices: list[int] = []
    for v in raw:
        key = (round(v[0], 6), round(v[1], 6), round(v[2], 6))
        i = index.get(key)
        if i is None:
            i = index[key] = len(index)
            positions.extend(key)
        indices.append(i)
    if positions:
        xs, ys, zs = positions[0::3], positions[1::3], positions[2::3]
        bbox = [[min(xs), min(ys), min(zs)], [max(xs), max(ys), max(zs)]]
    else:
        bbox = [[0.0, 0.0, 0.0], [0.0, 0.0, 0.0]]
    return {"positions": positions, "indices": indices, "bbox_mm": bbox}
