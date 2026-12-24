"""3D view of the plates of a laser cut, lying flat as they come off the sheet.

Each panel's outline (with its cut-outs and holes) is extruded by the plywood
thickness. An assembled box is an ordinary part (``stdlib/laser/box.ptah``,
ADR-022). Coordinates in millimetres.
"""

from __future__ import annotations

import math
from typing import Any

import numpy as np

from ptahcad.laser.panel import Panel, Polygon


def _circle(x: float, y: float, r: float, n: int = 24) -> Polygon:
    return [
        (x + r * math.cos(-2 * math.pi * k / n), y + r * math.sin(-2 * math.pi * k / n))
        for k in range(n)
    ]


def _section(panel: Panel) -> Any:
    import manifold3d as m3d  # noqa: PLC0415 - topo extra

    outline = m3d.CrossSection([np.asarray(panel.poly, dtype=float)])
    cuts = [np.asarray(c, dtype=float) for c in panel.cutouts]
    cuts += [np.asarray(_circle(h.x, h.y, h.r), dtype=float) for h in panel.holes]
    if cuts:
        outline = outline - m3d.CrossSection(cuts)
    return outline


def _mesh(solids: list[Any]) -> dict[str, list[float] | list[int]]:
    positions: list[float] = []
    indices: list[int] = []
    for solid in solids:
        mesh = solid.to_mesh()
        vertices = np.asarray(mesh.vert_properties[:, :3], dtype=float)
        faces = np.asarray(mesh.tri_verts, dtype=np.int64)
        indices.extend((faces + len(positions) // 3).ravel().tolist())
        positions.extend(np.round(vertices, 4).ravel().tolist())
    return {"positions": positions, "indices": indices}


def plates_view(panels: list[Panel], thickness: float, gap: float = 10.0) -> dict[str, Any]:
    """The plates of a laser_cut lying flat in a row, as they come off the sheet."""
    solids: list[Any] = []
    x = 0.0
    for panel in panels:
        solids.append(_section(panel).translate((x, 0)).extrude(thickness))
        x += panel.w + gap
    return _mesh(solids)
