"""Geometry IR -> build123d shape (a ``Solid`` for valid single-body parts)."""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Any

import build123d as bd

from ptahcad import diagnostics as diag
from ptahcad.diagnostics import Diagnostic
from ptahcad.geometry import meshfile
from ptahcad.geometry.ir import (
    ArcSeg,
    Box,
    Cone,
    Cylinder,
    Difference,
    Extrude,
    Intersection,
    LineSeg,
    MeshFile,
    Profile,
    Real,
    Revolve,
    Rotate,
    Shape,
    Sphere,
    Translate,
    Union,
)

MM_PER_M = 1000.0


def _mm(v: Real) -> float:
    return float(v) * MM_PER_M


@dataclass(frozen=True, slots=True)
class BackendResult:
    part: bd.Shape[Any] | None
    diagnostics: tuple[Diagnostic, ...] = field(default_factory=tuple)

    @property
    def ok(self) -> bool:
        return self.part is not None and not diag.has_errors(self.diagnostics)


class _BackendError(Exception):
    def __init__(self, diagnostic: Diagnostic) -> None:
        super().__init__(diagnostic.message)
        self.diagnostic = diagnostic


def _build(shape: Shape) -> bd.Shape[Any]:
    match shape:
        case Box(width=w, depth=d, height=h):
            return bd.Box(_mm(w), _mm(d), _mm(h))
        case Cylinder(radius=r, height=h):
            return bd.Cylinder(_mm(r), _mm(h))
        case Cone(radius1=r1, radius2=r2, height=h):
            return bd.Cone(_mm(r1), _mm(r2), _mm(h))
        case Sphere(radius=r):
            return bd.Sphere(_mm(r))
        case MeshFile(path=p, sha256=h):
            return _mesh_solid(p, h)
        case Union(shapes=s):
            # One boolean for all the operands: one by one, a line of text takes twice as long.
            return _as_part(_build(s[0]).fuse(*(_build(x) for x in s[1:])), shape)
        case Intersection(shapes=s):
            result = _build(s[0])
            for x in s[1:]:
                # intersect() may return a ShapeList: wrap it before the next operand.
                result = _as_part(result.intersect(_build(x)), shape)
            return result
        case Difference(base=b, tools=t):
            return _as_part(_build(b).cut(*(_build(x) for x in t)), shape)
        case Translate(shape=s, offset=o):
            return _build(s).moved(bd.Location((_mm(o[0]), _mm(o[1]), _mm(o[2]))))
        case Rotate(shape=s, angle=a, axis=ax):
            axis = bd.Axis((0, 0, 0), (float(ax[0]), float(ax[1]), float(ax[2])))
            return _build(s).rotate(axis, math.degrees(float(a)))
        case Revolve(profile=pr, angle=a):
            face = _face(pr, plane="XZ")
            return _as_part(bd.revolve(face, bd.Axis.Z, math.degrees(float(a))), shape)
        case Extrude(profile=pr, height=h, scale=k) if k != 1:
            bottom = _face(pr, plane="XY").outer_wire()
            top = bottom.scale(float(k)).moved(bd.Location((0, 0, _mm(h))))
            return _as_part(bd.Solid.make_loft([bottom, top], ruled=True), shape)
        case Extrude(profile=pr, height=h):
            face = _face(pr, plane="XY")
            # The face normal follows the winding of the profile: extrude
            # along +Z whatever the direction in which the sketch was drawn.
            return _as_part(bd.extrude(face, amount=_mm(h), dir=(0, 0, 1)), shape)
    raise _BackendError(  # pragma: no cover - every IR node is handled above
        diag.error(
            "E_BACKEND_UNSUPPORTED", f"build123d backend cannot realise {type(shape).__name__}"
        )
    )


@lru_cache(maxsize=16)
def _mesh_solid(path: str, sha256: str) -> bd.Solid:
    """A solid bounded by the triangles of a closed mesh (one planar face each)."""
    del sha256  # part of the cache key: new content, new solid
    from OCP.BRepBuilderAPI import (  # noqa: PLC0415
        BRepBuilderAPI_MakeFace,
        BRepBuilderAPI_MakePolygon,
        BRepBuilderAPI_MakeSolid,
        BRepBuilderAPI_Sewing,
    )
    from OCP.gp import gp_Pnt  # noqa: PLC0415
    from OCP.TopAbs import TopAbs_SHELL  # noqa: PLC0415
    from OCP.TopoDS import TopoDS  # noqa: PLC0415

    mesh = meshfile.load(Path(path))
    points = [gp_Pnt(*v) for v in mesh.vertices]
    sewing = BRepBuilderAPI_Sewing(1e-6)
    for a, b, c in mesh.triangles:
        wire = BRepBuilderAPI_MakePolygon(points[a], points[b], points[c], True).Wire()
        sewing.Add(BRepBuilderAPI_MakeFace(wire, True).Face())
    sewing.Perform()
    sewn = sewing.SewedShape()
    if sewn.ShapeType() != TopAbs_SHELL:
        raise _BackendError(
            diag.error(
                "E_MESH_NOT_CLOSED", f"{Path(path).name}: the triangles do not sew into one shell"
            )
        )
    solid = bd.Solid(BRepBuilderAPI_MakeSolid(TopoDS.Shell(sewn)).Solid())
    if solid.volume < 0:  # pragma: no cover - meshfile refuses inward-facing meshes
        solid = bd.Solid(solid.wrapped.Reversed())
    return solid


def _face(profile: Profile, plane: str) -> bd.Face:
    """Planar face of a closed profile; sketch (u, v) maps to (x, 0, z) or (x, y, 0)."""

    def at(p: tuple[Real, Real]) -> bd.Vector:
        u, v = _mm(p[0]), _mm(p[1])
        return bd.Vector(u, 0, v) if plane == "XZ" else bd.Vector(u, v, 0)

    if all(
        isinstance(seg, LineSeg) for seg in profile.segments
    ):  # ten times faster than edge by edge
        return bd.Face(bd.Wire.make_polygon([at(seg.start) for seg in profile.segments]))
    edges: list[bd.Edge] = []
    for seg in profile.segments:
        if isinstance(seg, LineSeg):
            edges.append(bd.Edge.make_line(at(seg.start), at(seg.end)))
            continue
        assert isinstance(seg, ArcSeg)
        cx, cy = float(seg.center[0]), float(seg.center[1])
        a0 = math.atan2(float(seg.start[1]) - cy, float(seg.start[0]) - cx)
        a1 = math.atan2(float(seg.end[1]) - cy, float(seg.end[0]) - cx)
        sweep = (a1 - a0) % (2 * math.pi) or 2 * math.pi
        r = math.hypot(float(seg.start[0]) - cx, float(seg.start[1]) - cy)
        mid = (cx + r * math.cos(a0 + sweep / 2), cy + r * math.sin(a0 + sweep / 2))
        edges.append(bd.Edge.make_three_point_arc(at(seg.start), at(mid), at(seg.end)))
    wire = bd.Wire(edges, sequenced=True)
    if not wire.is_closed:
        raise _BackendError(
            diag.error("E_BACKEND_FAILED", f"profile of sketch '{profile.name}' is not closed")
        )
    return bd.Face(wire)


def _as_part(value: object, shape: Shape) -> bd.Shape[Any]:
    # Note: wrapping the result in ``bd.Part`` would lose its volume; keep the Solid.
    if isinstance(value, bd.Shape):
        return value
    if isinstance(value, bd.ShapeList):  # intersect() may return several pieces, or none
        pieces = list(value)
        return pieces[0] if len(pieces) == 1 else bd.Compound(pieces)
    if value is None:
        return bd.Compound([])
    raise _BackendError(  # pragma: no cover - OCCT booleans return shapes
        diag.error(
            "E_BACKEND_FAILED",
            f"boolean operation returned {type(value).__name__}",
            getattr(shape, "span", None),
        )
    )


def realise(shape: Shape) -> BackendResult:
    try:
        part = _build(shape)
    except _BackendError as exc:
        return BackendResult(None, (exc.diagnostic,))
    except Exception as exc:  # OCCT raises bare exceptions (Standard_Failure)
        return BackendResult(
            None,
            (
                diag.error(
                    "E_BACKEND_FAILED",
                    f"OpenCascade failed: {type(exc).__name__}: {exc}",
                    getattr(shape, "span", None),
                ),
            ),
        )
    return BackendResult(part)
