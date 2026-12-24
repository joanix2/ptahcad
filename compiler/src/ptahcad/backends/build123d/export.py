"""STEP, STL and 3MF export, each followed by a re-import check."""

from __future__ import annotations

import math
import struct
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import build123d as bd

from ptahcad import diagnostics as diag
from ptahcad.backends.build123d.validate import SolidReport, validate
from ptahcad.diagnostics import Diagnostic

# STL is a tessellation: the re-imported bounding box can only match the B-Rep
# one to within the linear deflection used for meshing.
STL_TOLERANCE_MM = 0.001
STL_ANGULAR_TOLERANCE = 0.1


@dataclass(frozen=True, slots=True)
class ExportReport:
    path: str
    format: str
    reimported: SolidReport | None
    detail: dict[str, Any]
    diagnostics: tuple[Diagnostic, ...]

    @property
    def ok(self) -> bool:
        return not diag.has_errors(self.diagnostics)

    def to_json(self) -> dict[str, Any]:
        return {
            "path": self.path,
            "format": self.format,
            "reimported": self.reimported.to_json() if self.reimported else None,
            "detail": self.detail,
            "diagnostics": [d.to_json() for d in self.diagnostics],
        }


def _close(a: tuple[float, ...], b: tuple[float, ...], tol: float) -> bool:
    return all(abs(x - y) <= tol for x, y in zip(a, b, strict=True))


def export_step(part: bd.Shape[Any], path: str | Path) -> ExportReport:
    target = Path(path)
    if not bd.export_step(part, str(target)):
        return ExportReport(
            str(target),
            "step",
            None,
            {},
            (diag.error("E_EXPORT_FAILED", f"cannot write {target}"),),
        )
    original = validate(part)
    back = bd.import_step(str(target))
    report = validate(back, f"re-imported {target.name}")
    problems = list(report.diagnostics)
    if not _close(
        report.bbox_min_mm + report.bbox_max_mm, original.bbox_min_mm + original.bbox_max_mm, 1e-6
    ):
        problems.append(
            diag.error("E_EXPORT_MISMATCH", f"{target.name}: bounding box changed on re-import")
        )
    if abs(report.volume_mm3 - original.volume_mm3) > 1e-6 * max(1.0, original.volume_mm3):
        problems.append(
            diag.error("E_EXPORT_MISMATCH", f"{target.name}: volume changed on re-import")
        )
    if report.cylindrical_faces != original.cylindrical_faces:
        problems.append(
            diag.error("E_EXPORT_MISMATCH", f"{target.name}: analytic cylindrical faces were lost")
        )
    return ExportReport(str(target), "step", report, {}, tuple(problems))


def export_stl(part: bd.Shape[Any], path: str | Path) -> ExportReport:
    target = Path(path)
    ok = bd.export_stl(
        part, str(target), tolerance=STL_TOLERANCE_MM, angular_tolerance=STL_ANGULAR_TOLERANCE
    )
    if not ok:
        return ExportReport(
            str(target), "stl", None, {}, (diag.error("E_EXPORT_FAILED", f"cannot write {target}"),)
        )
    original = validate(part)
    mesh = bd.Mesher().read(str(target))  # list of shapes
    problems: list[Diagnostic] = []
    detail: dict[str, Any] = {}
    triangles, edges = _read_stl(target)
    detail["triangles"] = triangles
    # Watertight and manifold: every undirected edge is shared by exactly two triangles.
    bad = sum(1 for n in edges.values() if n != 2)
    detail["non_manifold_edges"] = bad
    if bad:
        problems.append(
            diag.error(
                "E_EXPORT_NOT_WATERTIGHT",
                f"{target.name}: {bad} edges are not shared by exactly two triangles",
            )
        )
    report = validate(mesh[0], f"re-imported {target.name}") if mesh else None
    if report is None:
        problems.append(diag.error("E_EXPORT_MISMATCH", f"{target.name}: nothing re-imported"))
    elif not _close(
        report.bbox_min_mm + report.bbox_max_mm,
        original.bbox_min_mm + original.bbox_max_mm,
        _bbox_tolerance(original),
    ):
        problems.append(
            diag.error("E_EXPORT_MISMATCH", f"{target.name}: bounding box changed on re-import")
        )
    return ExportReport(str(target), "stl", report, detail, tuple(problems))


def export_3mf(part: bd.Shape[Any], path: str | Path) -> ExportReport:
    """3MF for slicers (millimetres, one object per part), checked on re-import."""
    target = Path(path)
    try:
        mesher = bd.Mesher(unit=bd.Unit.MM)
        mesher.add_shape(
            part, linear_deflection=STL_TOLERANCE_MM, angular_deflection=STL_ANGULAR_TOLERANCE
        )
        mesher.write(str(target))
        back = bd.Mesher().read(str(target))
    except Exception as exc:  # lib3mf raises its own error types
        return ExportReport(
            str(target),
            "3mf",
            None,
            {},
            (diag.error("E_EXPORT_FAILED", f"cannot write {target}: {exc}"),),
        )
    original = validate(part)
    # A part of several solids (two pads, three electrodes) comes back as several meshes.
    whole = back[0] if len(back) == 1 else bd.Compound(list(back))
    report = validate(whole, f"re-imported {target.name}") if back else None
    problems: list[Diagnostic] = []
    if report is None:
        problems.append(diag.error("E_EXPORT_MISMATCH", f"{target.name}: nothing re-imported"))
    elif not _close(
        report.bbox_min_mm + report.bbox_max_mm,
        original.bbox_min_mm + original.bbox_max_mm,
        _bbox_tolerance(original),
    ):
        problems.append(
            diag.error("E_EXPORT_MISMATCH", f"{target.name}: bounding box changed on re-import")
        )
    return ExportReport(str(target), "3mf", report, {}, tuple(problems))


def _bbox_tolerance(original: SolidReport) -> float:
    """How far a meshed extreme may fall inside the B-Rep one.

    A chord of a curved face deviates by at most ``r (1 - cos(a / 2))`` for the
    angular tolerance ``a``; ``r`` is bounded by the largest extent of the part.
    """
    extent = max(hi - lo for lo, hi in zip(original.bbox_min_mm, original.bbox_max_mm, strict=True))
    return STL_TOLERANCE_MM * 2 + extent * (1 - math.cos(STL_ANGULAR_TOLERANCE / 2))


def _read_stl(path: Path) -> tuple[int, dict[tuple[tuple[float, ...], tuple[float, ...]], int]]:
    """Count triangles and edge usage, reading binary or ASCII STL with no third-party parser."""
    data = path.read_bytes()
    triangles: list[tuple[tuple[float, ...], ...]] = []
    if data[:5] == b"solid" and b"facet" in data[:400]:
        verts: list[tuple[float, ...]] = []
        for line in data.decode("ascii", "replace").splitlines():
            parts = line.split()
            if parts[:1] == ["vertex"]:
                verts.append(tuple(round(float(v), 9) for v in parts[1:4]))
                if len(verts) == 3:
                    triangles.append(tuple(verts))
                    verts = []
    else:
        (count,) = struct.unpack_from("<I", data, 80)
        for i in range(count):
            vals = struct.unpack_from("<12f", data, 84 + 50 * i)
            triangles.append(
                tuple(tuple(round(v, 6) for v in vals[3 + 3 * k : 6 + 3 * k]) for k in range(3))
            )
    edges: dict[tuple[tuple[float, ...], tuple[float, ...]], int] = {}
    for tri in triangles:
        if len(set(tri)) < 3:
            # OCCT emits zero-area triangles at the poles of revolved or spherical
            # faces; they enclose nothing and are not part of the surface.
            continue
        for a, b in ((tri[0], tri[1]), (tri[1], tri[2]), (tri[2], tri[0])):
            key = (a, b) if a <= b else (b, a)
            edges[key] = edges.get(key, 0) + 1
    return len(triangles), edges
