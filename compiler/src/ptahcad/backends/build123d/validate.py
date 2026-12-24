"""Validity report of a realised solid: what was actually measured."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import build123d as bd
from OCP.BRep import BRep_Tool
from OCP.TopAbs import TopAbs_SHELL
from OCP.TopExp import TopExp_Explorer

from ptahcad import diagnostics as diag
from ptahcad.diagnostics import Diagnostic


@dataclass(frozen=True, slots=True)
class SolidReport:
    valid: bool
    solids: int
    closed: bool  # every shell is closed (no free edges)
    volume_mm3: float
    bbox_min_mm: tuple[float, float, float]
    bbox_max_mm: tuple[float, float, float]
    cylindrical_faces: int
    diagnostics: tuple[Diagnostic, ...]

    @property
    def size_mm(self) -> tuple[float, float, float]:
        return (
            self.bbox_max_mm[0] - self.bbox_min_mm[0],
            self.bbox_max_mm[1] - self.bbox_min_mm[1],
            self.bbox_max_mm[2] - self.bbox_min_mm[2],
        )

    def to_json(self) -> dict[str, Any]:
        return {
            "valid": self.valid,
            "solids": self.solids,
            "closed": self.closed,
            "volume_mm3": round(self.volume_mm3, 9),
            "bbox_min_mm": [round(v, 9) for v in self.bbox_min_mm],
            "bbox_max_mm": [round(v, 9) for v in self.bbox_max_mm],
            "cylindrical_faces": self.cylindrical_faces,
            "diagnostics": [d.to_json() for d in self.diagnostics],
        }


def _closed(shape: bd.Shape[Any]) -> bool:
    explorer = TopExp_Explorer(shape.wrapped, TopAbs_SHELL)
    found = False
    while explorer.More():
        found = True
        if not BRep_Tool.IsClosed_s(explorer.Current()):
            return False
        explorer.Next()
    return found


def validate(part: bd.Shape[Any], where: str = "part") -> SolidReport:
    bb = part.bounding_box()
    solids = len(part.solids())
    valid = bool(part.is_valid)
    closed = _closed(part)
    volume = float(part.volume)
    problems: list[Diagnostic] = []
    if not valid:
        problems.append(
            diag.error("E_GEOM_INVALID_SOLID", f"{where}: OpenCascade reports an invalid shape")
        )
    if solids == 0 or volume <= 0:
        problems.append(diag.error("E_GEOM_EMPTY", f"{where}: the result has no volume"))
    elif not closed:
        problems.append(diag.error("E_GEOM_OPEN_SHELL", f"{where}: a shell is not closed"))
    if solids > 1:
        problems.append(
            diag.warning("W_GEOM_DISCONNECTED", f"{where}: the result has {solids} disjoint solids")
        )
    return SolidReport(
        valid=valid,
        solids=solids,
        closed=closed,
        volume_mm3=volume,
        bbox_min_mm=(bb.min.X, bb.min.Y, bb.min.Z),
        bbox_max_mm=(bb.max.X, bb.max.Y, bb.max.Z),
        cylindrical_faces=len(part.faces().filter_by(bd.GeomType.CYLINDER)),
        diagnostics=tuple(problems),
    )
