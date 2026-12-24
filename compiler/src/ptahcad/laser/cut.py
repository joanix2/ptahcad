"""From a typed ``laser_cut`` to flat panels, a sheet layout and SVG files (ADR-021).

Each listed part must be a plate: one of its bounding-box sizes equals the sheet
thickness. The part is realised by the CAD backend, tessellated, sliced at
half thickness; the cross-section is the cut outline, its inner loops are the
holes. The kerf is compensated with a mitred offset (outline grown, holes
shrunk by half the kerf), then the panels are nested like a laser box, or by their
true shape with ``tight = true``. A solid
given in ``engrave`` is sliced by the same plane: its section is engraved.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from fractions import Fraction
from typing import Any

import numpy as np

from ptahcad import diagnostics as diag
from ptahcad.diagnostics import Diagnostic
from ptahcad.geometry.ir import Profile
from ptahcad.geometry.lower import lower_part, lower_solid
from ptahcad.laser.nest import Layout, nest
from ptahcad.laser.panel import Panel, Polygon, area
from ptahcad.laser.svg import sheet_svg
from ptahcad.laser.tight import nest_tight
from ptahcad.semantic import evaluate as ev
from ptahcad.semantic.typed import TLaserCut, TPart, TypedProgram

MM_PER_M = 1000.0
FLAT_TOLERANCE = 0.02  # mm between the plate and the sheet thickness
Plane = tuple[int, float]  # the axis across a plate, and the middle of the plate along it


@dataclass(frozen=True, slots=True)
class CutPart:
    name: str
    count: int
    w: float
    h: float
    area: float  # mm2, holes removed
    holes: int


@dataclass(frozen=True, slots=True)
class CutResult:
    name: str
    thickness: float
    kerf: float
    sheet: tuple[float, float]
    parts: tuple[CutPart, ...]
    layout: Layout | None
    panels: tuple[Panel, ...]
    svgs: tuple[str, ...]
    diagnostics: tuple[Diagnostic, ...]

    @property
    def ok(self) -> bool:
        return self.layout is not None and not diag.has_errors(self.diagnostics)

    def summary(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "name": self.name,
            "kind": "laser_cut",
            "thickness_mm": round(self.thickness, 4),
            "kerf_mm": self.kerf,
            "sheet_mm": list(self.sheet),
            "panels": [
                {
                    "id": p.name,
                    "name": p.name,
                    "w_mm": round(p.w, 3),
                    "h_mm": round(p.h, 3),
                    "area_mm2": round(p.area, 1),
                    "holes": p.holes,
                    "count": p.count,
                }
                for p in self.parts
            ],
        }
        if self.layout is not None:
            out["sheets"] = len(self.layout.sheets)
            out["fill"] = round(self.layout.fill, 4)
        return out


def _mm(lookup: Any, block: TLaserCut, field: str, default: Any) -> Any:
    expr = block.field(field)
    if expr is None:
        return default
    value = ev.evaluate(expr, lookup)
    if isinstance(value, tuple):
        return tuple(float(v) * MM_PER_M for v in value if isinstance(v, Fraction | float))
    if isinstance(value, bool):
        return value
    assert isinstance(value, Fraction | float)
    return float(value) * MM_PER_M


def _mesh(solid: Any) -> tuple[Any, Any]:
    """Vertices (mm) and triangles of a solid, with equal vertices merged."""
    vertices, triangles = solid.tessellate(0.01, 0.1)
    v = np.array([[p.X, p.Y, p.Z] for p in vertices], dtype=float)
    f = np.array(triangles, dtype=np.int64).reshape(-1, 3)
    _, first, inverse = np.unique(
        np.round(v / 1e-5).astype(np.int64), axis=0, return_index=True, return_inverse=True
    )
    f = inverse.reshape(-1)[f]
    f = f[(f[:, 0] != f[:, 1]) & (f[:, 1] != f[:, 2]) & (f[:, 2] != f[:, 0])]
    return v[first], f


def _middle(v: Any, thickness: float) -> tuple[Plane | None, str | None]:
    """The plane half-way through a plate, or why the solid is not a plate."""
    size = v.max(axis=0) - v.min(axis=0)
    flat = [i for i in (2, 1, 0) if abs(size[i] - thickness) <= FLAT_TOLERANCE]
    if not flat:
        dims = " x ".join(f"{s:.2f}" for s in size)
        return None, f"is {dims} mm: no side is the sheet thickness {thickness:g} mm"
    axis = flat[0]
    return (axis, (float(v[:, axis].min()) + float(v[:, axis].max())) / 2), None


def _slice(v: Any, f: Any, plane: Plane) -> Any:
    """Section of a mesh by a plate's plane (a manifold3d ``CrossSection``), or None."""
    import manifold3d as m3d  # noqa: PLC0415 - topo extra

    axis, height = plane
    v = v[:, {2: (0, 1, 2), 1: (0, 2, 1), 0: (1, 2, 0)}[axis]]
    if axis == 1:  # (x, z, y) is a mirror: flip the triangles back
        f = f[:, ::-1]
    mesh = m3d.Mesh(
        vert_properties=np.ascontiguousarray(v, dtype=np.float32),
        tri_verts=np.ascontiguousarray(f, dtype=np.uint32),
    )
    manifold = m3d.Manifold(mesh)
    return None if manifold.is_empty() else manifold.slice(height)


def _loops(section: Any) -> list[Polygon]:
    return [[(float(x), float(y)) for x, y in loop] for loop in section.to_polygons()]


def _panel(
    name: str, loops: list[Polygon], marks: list[Polygon]
) -> tuple[Panel | None, str | None]:
    outers = [lp for lp in loops if area(lp) > 0]
    holes = [lp[::-1] for lp in loops if area(lp) < 0]
    if len(outers) != 1:
        return None, f"cuts into {len(outers)} separate pieces; make one part per piece"
    outer = outers[0]
    x0 = min(p[0] for p in outer)
    y0 = min(p[1] for p in outer)

    def moved(poly: Polygon) -> Polygon:
        return [(x - x0, y - y0) for x, y in poly]

    poly = moved(outer)
    w = max(p[0] for p in poly)
    h = max(p[1] for p in poly)
    panel = Panel(name, name, w, h, host=False)
    panel.poly = poly
    panel.cutouts = [moved(c) for c in holes]
    panel.marks = [moved(m) for m in marks]
    return panel, None


def make_laser_cut(  # noqa: PLR0915 - one linear recipe, read top-down
    program: TypedProgram,
    block: TLaserCut,
    assignment: Mapping[str, ev.Value] | None = None,
    profiles: Mapping[str, Profile] | None = None,
    *,
    realise: Callable[[Any], Any],
) -> CutResult:
    """``realise`` is the CAD backend's (``ptahcad.backends.build123d.realise``),
    passed in by the API: the laser layer sits below the backends."""
    name = block.symbol.name
    lookup = ev.program_lookup(program.definitions, assignment or {})
    thickness = float(_mm(lookup, block, "thickness", 3.0))
    kerf = float(_mm(lookup, block, "kerf", 0.1))
    sheet = _mm(lookup, block, "sheet", (420.0, 297.0))
    gap = float(_mm(lookup, block, "gap", 3.0))
    labels = bool(_mm(lookup, block, "labels", False))
    tight = bool(_mm(lookup, block, "tight", False))
    by_name: dict[str, TPart] = {p.symbol.name: p for p in program.parts}
    engraved = dict(block.engravings)
    found: list[Diagnostic] = []
    panels: list[Panel] = []
    parts: list[CutPart] = []

    def problem(text: str) -> None:
        found.append(diag.error("E_LASER_BAD_VALUE", f"laser_cut '{name}': {text}", block.span))

    cache: dict[str, Panel] = {}
    for index, part_name in enumerate(block.parts):
        copies = block.parts[:index].count(part_name)
        if part_name in cache:
            first = cache[part_name]
            copy = Panel(f"{part_name}_{copies + 1}", first.name, first.w, first.h, host=False)
            copy.poly, copy.cutouts, copy.marks = first.poly, first.cutouts, first.marks
            panels.append(copy)
            continue
        piece = dict(block.pieces).get(part_name)
        part = by_name.get(part_name)
        if piece is not None:
            lowered = lower_solid(program, piece, part_name, assignment or {}, profiles or {})
        elif part is None or part.geometry is None:
            problem(f"part '{part_name}' has no geometry")
            continue
        else:
            lowered = lower_part(program, part, assignment or {}, profiles or {})
        found.extend(lowered.diagnostics)
        if lowered.shape is None:
            continue
        realised = realise(lowered.shape)
        found.extend(realised.diagnostics)
        if realised.part is None:
            continue
        vertices, triangles = _mesh(realised.part)
        plane, why = _middle(vertices, thickness)
        section = None if plane is None else _slice(vertices, triangles, plane)
        if plane is None or section is None:
            problem(f"part '{part_name}' {why or 'could not be turned into a closed mesh'}")
            continue
        marks: list[Polygon] = []
        if part_name in engraved:
            lowered = lower_solid(
                program, engraved[part_name], part_name, assignment or {}, profiles or {}
            )
            found.extend(lowered.diagnostics)
            tool = None if lowered.shape is None else realise(lowered.shape)
            if tool is None:
                continue
            found.extend(tool.diagnostics)
            if tool.part is None:
                continue
            pattern = _slice(*_mesh(tool.part), plane)
            marks = [] if pattern is None else _loops(pattern ^ section)
            if not marks:
                problem(f"the engraving of '{part_name}' does not cross the plate")
                continue
        panel, why = _panel(part_name, _loops(section), marks)
        if panel is None:
            problem(f"part '{part_name}' {why}")
            continue
        cache[part_name] = panel
        panels.append(panel)
        net = area(panel.poly) - sum(area(c) for c in panel.cutouts)
        parts.append(
            CutPart(
                part_name, block.parts.count(part_name), panel.w, panel.h, net, len(panel.cutouts)
            )
        )
    if diag.has_errors(found) or not panels:
        return CutResult(name, thickness, kerf, sheet, tuple(parts), None, (), (), tuple(found))
    layout = (nest_tight if tight else nest)(panels, sheet, kerf, gap)
    if layout.too_big:
        found.append(
            diag.warning(
                "W_LASER_LAYOUT",
                f"laser_cut '{name}': part larger than the sheet: " + ", ".join(layout.too_big),
                block.span,
            )
        )
    svgs = tuple(sheet_svg(s, sheet, labels=labels) for s in layout.sheets)
    distinct = tuple(cache.values())
    return CutResult(
        name, thickness, kerf, sheet, tuple(parts), layout, distinct, svgs, tuple(found)
    )
