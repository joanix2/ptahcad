"""3D scans: from a scanner's file to an object of the reference library (ADR-030).

A scan arrives as an STL, OBJ or PLY file: uploaded from the browser, or
dropped by the scanner's own software in the scan inbox folder
(``PTAHCAD_SCAN_INBOX``, by default ``~/PtahCAD/scans``). It is rarely a
solid: holes where the scanner did not see, a missing bottom, floating
specks, too many triangles, an arbitrary unit and orientation. ``prepare``
makes it one, deterministically:

1. unit (guessed from the size when ``auto``), principal axes (longest along
   X, thinnest along Z) and the quarter turns asked for;
2. the flat faces and round holes are measured on the raw triangles
   (``services.measure``), the part is squared up on them, and brought to its
   true size when one of its dimensions, taken with a caliper, is given;
3. the surface is drawn into voxels, closed, and its inside filled; when the
   scan is open (no bottom), each vertical column is filled between its
   lowest and highest surface voxel instead, which can only make the object
   bigger, the safe side for an envelope;
4. the largest connected piece is kept, its smoothed iso-surface taken by
   marching cubes, moved back onto the scan and its measured faces, its holes
   cut at their measured size, and simplified to at most ``max_triangles``;
5. it is set on the XY plane, centred.

``save`` writes the closed mesh to ``compiler/library/scans/<id>.stl`` and a
library entry ``compiler/library/<id>.ptah``: an envelope ``mesh(...)``, the
mounting holes and the mount interface pointed on the scan, the zones to keep
clear (``keep_clear``) and the mass. The program text stays the only source of
truth: inserting the object appends that text.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
from dataclasses import dataclass, field, replace
from datetime import date
from pathlib import Path
from typing import Any

import numpy as np
from ptahcad import api
from ptahcad.geometry import meshfile
from ptahcad.topology.surface import Mesh, from_manifold, to_manifold, voxel_surface
from scipy import ndimage

from studio_api.services import measure
from studio_api.services.library import LIBRARY

UNITS = {"mm": 1.0, "cm": 10.0, "m": 1000.0, "in": 25.4}
MAX_BYTES = 200 * 1024 * 1024
_ID = re.compile(r"^[a-z][a-z0-9_]{1,40}$")
_uploads: dict[str, tuple[str, bytes]] = {}  # upload id -> (file name, bytes)
_facts: dict[str, dict[str, Any]] = {}  # upload id -> what our own scanner knows of its file


def inbox_dir() -> Path:
    return Path(os.environ.get("PTAHCAD_SCAN_INBOX", Path.home() / "PtahCAD" / "scans"))


def scans_dir() -> Path:
    return LIBRARY / "scans"


# ---- receiving files --------------------------------------------------------------------


def _suffix(name: str) -> str:
    suffix = Path(name).suffix.lower()
    if suffix not in meshfile.FORMATS:
        raise ValueError(f"« {name} » : format inconnu (STL, OBJ ou PLY attendus)")
    return suffix


def receive(name: str, data: bytes) -> str:
    """Keep the uploaded bytes; the id is their hash (same file, same id)."""
    _suffix(name)
    if not data:
        raise ValueError("fichier vide")
    if len(data) > MAX_BYTES:
        raise ValueError("fichier trop gros (200 Mo au plus)")
    upload = hashlib.sha256(data).hexdigest()[:16]
    _uploads[upload] = (Path(name).name, data)
    return upload


def upload(upload_id: str) -> tuple[str, bytes]:
    found = _uploads.get(upload_id)
    if found is None:
        raise KeyError(upload_id)
    return found


def inbox() -> dict[str, Any]:
    """Scans waiting in the scanner's export folder, newest first."""
    folder = inbox_dir()
    files: list[dict[str, Any]] = []
    if folder.is_dir():
        for p in folder.iterdir():
            if p.is_file() and p.suffix.lower() in meshfile.FORMATS:
                st = p.stat()
                files.append(
                    {
                        "name": p.name,
                        "bytes": st.st_size,
                        "modified": st.st_mtime,
                        "mass_g": _facts_beside(p).get("mass_g"),
                    }
                )
    files.sort(key=lambda f: (-float(f["modified"]), str(f["name"])))
    return {"folder": str(folder), "exists": folder.is_dir(), "files": files}


def _facts_beside(path: Path) -> dict[str, Any]:
    """A scanner may write ``<name>.json`` beside its surface: ``unit``,
    ``upright`` (its Z axis is the vertical of the turntable) and ``mass_g``, weighed."""
    try:
        facts = json.loads(path.with_suffix(".json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return facts if isinstance(facts, dict) else {}


def receive_from_inbox(name: str) -> str:
    folder = inbox_dir().resolve()
    path = (folder / name).resolve()
    if path.parent != folder or not path.is_file():
        raise KeyError(name)
    received = receive(path.name, path.read_bytes())
    _facts[received] = _facts_beside(path)
    return received


def _informed(upload_id: str, options: Options) -> Options:
    """What the scanner knows replaces what would be guessed, never what the user chose."""
    facts = _facts.get(upload_id, {})
    if options.unit == "auto" and facts.get("unit") in UNITS:
        options = replace(options, unit=facts["unit"])
    return replace(options, upright=bool(facts.get("upright")))


# ---- preparing a scan -------------------------------------------------------------------


@dataclass(frozen=True)
class Options:
    unit: str = "auto"  # auto, mm, cm, m, in
    align: bool = True  # principal axes: longest along X, thinnest along Z
    turns: tuple[tuple[str, int], ...] = ()  # quarter turns, ("x", 1) = +90° about X
    voxel_mm: float | None = None  # repair resolution; None: 1/150 of the longest side
    max_triangles: int = 4000
    # Overall sizes measured on the real part, in mm, by axis: they set the scale. Along Z,
    # when the scanner did not see the underside, the thickness sets where it is.
    known: tuple[tuple[str, float], ...] = ()
    # The file's Z is already the vertical: only turn the part around it.
    upright: bool = False

    @staticmethod
    def from_json(data: dict[str, Any] | None) -> Options:
        data = data or {}
        unit = str(data.get("unit", "auto"))
        if unit != "auto" and unit not in UNITS:
            raise ValueError(f"unité inconnue : {unit}")
        turns: list[tuple[str, int]] = []
        for t in data.get("turns", []):
            axis, quarter = str(t[0]).lower(), int(t[1])
            if axis not in ("x", "y", "z"):
                raise ValueError(f"axe inconnu : {axis}")
            turns.append((axis, quarter))
        voxel = data.get("voxel_mm")
        known: list[tuple[str, float]] = []
        for axis, length in sorted((data.get("known") or {}).items()):
            if axis not in ("x", "y", "z") or not 0.5 <= float(length) <= 3000:
                raise ValueError(f"cote connue invalide : {axis} = {length}")
            known.append((axis, float(length)))
        return Options(
            unit=unit,
            align=bool(data.get("align", True)),
            turns=tuple(turns),
            voxel_mm=float(voxel) if voxel else None,
            max_triangles=max(200, min(20000, int(data.get("max_triangles", 4000)))),
            known=tuple(known),
        )


@dataclass
class Prepared:
    mesh: Mesh
    measured: measure.Measured
    report: dict[str, Any] = field(default_factory=dict)


def _guess_scale(size: float) -> tuple[float, str]:
    """Scanners write millimetres or metres: a part of 5 units is in metres."""
    return (1000.0, "m") if size < 5 else (1.0, "mm")


def _principal(v: np.ndarray, upright: bool = False) -> np.ndarray:
    """Rotation whose rows are the principal axes, longest first, right-handed. ``upright``: Z
    stays, only the two others are sought."""
    if upright:
        flat = v[:, :2] - v[:, :2].mean(axis=0)
        x, y = np.linalg.eigh(flat.T @ flat)[1][:, 1]
        way = 1 if x > 0 or (x == 0 and y > 0) else -1  # the smallest turn
        return np.array([[way * x, way * y, 0], [-way * y, way * x, 0], [0, 0, 1]])
    centred = v - v.mean(axis=0)
    _, vectors = np.linalg.eigh(centred.T @ centred)
    axes = vectors[:, ::-1].T.copy()  # largest variance first
    for i in range(3):  # deterministic signs: the farthest extent on the + side
        proj = centred @ axes[i]
        if -proj.min() > proj.max() + 1e-9:
            axes[i] = -axes[i]
    if np.linalg.det(axes) < 0:
        axes[2] = -axes[2]
    return axes


def _turn(axis: str, quarter: int) -> np.ndarray:
    c, s = round(math.cos(quarter * math.pi / 2)), round(math.sin(quarter * math.pi / 2))
    return {
        "x": np.array([[1, 0, 0], [0, c, -s], [0, s, c]], dtype=float),
        "y": np.array([[c, 0, s], [0, 1, 0], [-s, 0, c]], dtype=float),
        "z": np.array([[c, -s, 0], [s, c, 0], [0, 0, 1]], dtype=float),
    }[axis]


def _surface_voxels(v: np.ndarray, f: np.ndarray, h: float, origin: np.ndarray, shape: Any) -> Any:
    """Voxels touched by the triangles (points sampled closer than half a voxel)."""
    grid = np.zeros(shape, dtype=bool)
    tri = v[f]
    longest = np.max(
        np.linalg.norm(tri[:, [1, 2, 0]] - tri, axis=2), axis=1
    )  # longest edge per triangle
    steps = np.maximum(1, np.ceil(longest / (0.5 * h))).astype(int)
    for n in np.unique(steps):
        sel = tri[steps == n]
        i, j = np.meshgrid(np.arange(n + 1), np.arange(n + 1), indexing="ij")
        keep = i + j <= n
        a, b = i[keep] / n, j[keep] / n
        pts = (
            sel[:, None, 0] * (1 - a - b)[None, :, None]
            + sel[:, None, 1] * a[None, :, None]
            + sel[:, None, 2] * b[None, :, None]
        ).reshape(-1, 3)
        idx = np.floor((pts - origin) / h).astype(int)
        idx = np.clip(idx, 0, np.array(shape) - 1)
        grid[idx[:, 0], idx[:, 1], idx[:, 2]] = True
    return grid


def _columns(shell: np.ndarray, floor_below: bool) -> np.ndarray:
    """Fill each column of the footprint from the floor to its farthest surface voxel.

    The floor is the plane the object stood on while scanned (the open side):
    below the object when ``floor_below``, above it otherwise.
    """
    nz = shell.shape[2]
    any_z = shell.any(axis=2)
    z = np.arange(nz)[None, None, :]
    if floor_below:
        floor = int(np.argmax(shell.any(axis=(0, 1))))
        high = nz - 1 - np.argmax(shell[:, :, ::-1], axis=2)
        return any_z[:, :, None] & (z >= floor) & (z <= high[:, :, None])
    ceiling = nz - 1 - int(np.argmax(shell.any(axis=(0, 1))[::-1]))
    low = np.argmax(shell, axis=2)
    return any_z[:, :, None] & (z <= ceiling) & (z >= low[:, :, None])


def _border(f: np.ndarray) -> np.ndarray:
    """Vertices of the open edges (where the scanner did not see)."""
    edges = np.sort(np.concatenate([f[:, [0, 1]], f[:, [1, 2]], f[:, [2, 0]]]), axis=1)
    key = edges[:, 0].astype(np.int64) * (int(f.max()) + 1) + edges[:, 1]
    unique, counts = np.unique(key, return_counts=True)
    single = unique[counts == 1]
    return np.unique(np.concatenate([single // (int(f.max()) + 1), single % (int(f.max()) + 1)]))


def _open_side_below(v: np.ndarray, border: np.ndarray) -> bool:
    """Whether the scan's open edges lie low."""
    if not len(border):
        return True
    z = v[:, 2]
    return bool(np.mean(z[border]) <= (z.min() + z.max()) / 2)


def _border_level(v: np.ndarray, border: np.ndarray) -> float:
    """Height of the open edges under the part (the lowest tenth: some may be higher holes)."""
    return float(np.quantile(v[border][:, 2], 0.1))


def _main_pieces(v: np.ndarray, f: np.ndarray) -> tuple[np.ndarray, np.ndarray, int]:
    """Drop the pieces of surface under 5 % of the area of the largest one."""
    from scipy.sparse import coo_matrix
    from scipy.sparse.csgraph import connected_components

    edges = np.concatenate([f[:, [0, 1]], f[:, [1, 2]], f[:, [2, 0]]])
    graph = coo_matrix((np.ones(len(edges)), (edges[:, 0], edges[:, 1])), shape=(len(v), len(v)))
    count, labels = connected_components(graph, directed=False)
    if count == 1:
        return v, f, 0
    tri = v[f]
    area = np.linalg.norm(np.cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0]), axis=1) / 2
    piece = labels[f[:, 0]]
    areas = np.bincount(piece, weights=area, minlength=count)
    kept = areas >= 0.05 * areas.max()
    used = kept[piece]
    dropped = int(np.count_nonzero(areas > 0) - np.count_nonzero(kept))
    f = f[used]
    keep = np.unique(f)
    remap = np.full(len(v), -1, dtype=np.int64)
    remap[keep] = np.arange(len(keep))
    return v[keep], remap[f], dropped


def _apply_known(
    measured: measure.Measured, options: Options, report: dict[str, Any], warnings: list[str]
) -> float | None:
    """Bring the scan to the sizes measured by hand; return the thickness to give to a part
    whose underside was not seen."""
    thickness = None
    ratios = []
    for axis, length in options.known:
        seen = measured.size(axis)
        if seen is None and axis == "z" and measured.top() is not None:
            thickness = length
        elif seen is None:
            warnings.append(
                f"cote {axis.upper()} ignorée : le scan ne montre pas deux faces opposées"
            )
        elif abs(length / seen - 1) > 0.05:
            warnings.append(
                f"cote {axis.upper()} ignorée : {length:g} mm donnés pour {seen:.2f} mm scannés "
                "(plus de 5 % d'écart)"
            )
        else:
            ratios.append(length / seen)
    if ratios:
        if max(ratios) - min(ratios) > 0.005:
            warnings.append("les cotes données ne s'accordent pas entre elles à 0,5 % près")
        measured.scaled(float(np.mean(ratios)))
        report["scale_correction"] = round(float(np.mean(ratios)), 6)
    return thickness


def prepare(name: str, data: bytes, options: Options) -> Prepared:
    raw = meshfile.parse(data, _suffix(name))
    v = np.asarray(raw.vertices, dtype=float)
    f = np.asarray(raw.triangles, dtype=np.int64)
    open_edges = raw.open_edges()
    report: dict[str, Any] = {
        "file": name,
        "raw": {"vertices": len(v), "triangles": len(f), "open_edges": open_edges},
    }
    warnings: list[str] = []

    v, f, specks = _main_pieces(v, f)
    if specks:
        warnings.append(f"{specks} morceau(x) isolé(s) du scan retiré(s) (poussières, support)")
    border = _border(f)
    size = float(np.max(v.max(axis=0) - v.min(axis=0)))
    if options.unit == "auto":
        scale, unit = _guess_scale(size)
    else:
        scale, unit = UNITS[options.unit], options.unit
    report["unit"] = unit
    v = v * scale
    rotation = _principal(v, options.upright) if options.align else np.eye(3)
    # Upright: the side the scanner did not see (the turntable) goes down.
    if options.align and not options.upright and not _open_side_below(v @ rotation.T, border):
        rotation = _turn("x", 2) @ rotation
    for axis, quarter in options.turns:
        rotation = _turn(axis, quarter) @ rotation
    v = (v - v.mean(axis=0)) @ rotation.T

    longest = float(np.max(v.max(axis=0) - v.min(axis=0)))
    measured = measure.measure(v, f, tolerance=float(np.clip(longest / 500, 0.15, 1.0)))
    thickness = _apply_known(measured, options, report, warnings)
    v, f = measured.surface.v, measured.surface.f

    low, high = v.min(axis=0), v.max(axis=0)
    longest = float(np.max(high - low))
    if longest < 1 or longest > 3000:
        warnings.append(f"taille surprenante ({longest:.1f} mm) : vérifier l'unité")
    h = options.voxel_mm or max(longest / 250, 0.2)
    h = max(h, longest / 400)  # at most 400 voxels along the longest side
    origin = low - 2 * h
    shape = tuple(int(n) for n in np.ceil((high - low) / h).astype(int) + 4)
    shell = _surface_voxels(v, f, h, origin, shape)
    closed = ndimage.binary_closing(shell, iterations=1, border_value=0) | shell
    method = "fermé"
    if open_edges:
        # The side the scanner did not see (the turntable) gets a lid: the
        # footprint of the object, one voxel thick, at its lowest (or highest) level.
        below = _open_side_below(v, border)
        footprint = closed.any(axis=2)
        layer = np.nonzero(closed.any(axis=(0, 1)))[0]
        closed[:, :, layer[0] if below else layer[-1]] |= footprint
        method = "fermé par le dessous" if below else "fermé par le dessus"
    solid = ndimage.binary_fill_holes(closed)
    # Still open (holes on the sides too): fill each column from the floor.
    if solid.sum() < 1.15 * closed.sum():
        solid = _columns(closed, _open_side_below(v, border)) | closed
        method = "par colonnes (scan ouvert : enveloppe majorante)"
        warnings.append(
            "scan ouvert : l'intérieur a été rempli verticalement ; les contre-dépouilles "
            "sont comblées (l'enveloppe ne peut être que plus grande que l'objet)"
        )
    labels, count = ndimage.label(solid)
    if count > 1:
        sizes = ndimage.sum(solid, labels, range(1, count + 1))
        biggest = int(np.argmax(sizes)) + 1
        dropped = int(solid.sum() - sizes[biggest - 1])
        solid = labels == biggest
        warnings.append(f"{count - 1} morceau(x) isolé(s) retiré(s) ({dropped} voxels)")
    surface = voxel_surface(solid, h, origin, blur=0.6)
    voxelised = to_manifold(surface)
    placed = measure.snap(measured, surface.vertices, 1.2 * h)
    if open_edges and measured.size("z") is None and _open_side_below(v, border):
        # The lid lies in the plane of the edges, or where the measured thickness puts it.
        floor = _border_level(v, border)
        lid = surface.vertices[:, 2] < floor + 1.2 * h
        top = measured.top()
        if thickness is not None and top is not None:
            if abs(top - thickness - floor) > 3:
                warnings.append(
                    f"épaisseur donnée : {thickness:g} mm, le scan en montre {top - floor:.1f}"
                )
            floor = top - thickness
        placed[lid, 2] = floor
        report["underside"] = "given" if thickness is not None else "unseen"
        if thickness is not None:
            report["thickness_mm"] = thickness
    manifold = to_manifold(Mesh(placed, surface.faces))
    # Moving vertices may cross two thin walls: then the plain envelope is the safe one.
    if manifold.is_empty() or abs(manifold.volume() / voxelised.volume() - 1) > 0.1:
        manifold = voxelised
        warnings.append("enveloppe gardée au voxel : les faces mesurées n'ont pas pu y être posées")
    manifold = measure.cut_holes(measured, manifold, low[2], 2 * h)
    tolerance = 0.01
    while manifold.num_tri() > options.max_triangles and tolerance < h * 4:
        manifold = manifold.simplify(tolerance)
        tolerance *= 1.5
    out = from_manifold(manifold)
    if not len(out.faces):
        raise ValueError("le scan ne contient aucun volume exploitable")
    vertices = out.vertices.copy()
    lo, hi = vertices.min(axis=0), vertices.max(axis=0)
    shift = -np.array([(lo[0] + hi[0]) / 2, (lo[1] + hi[1]) / 2, lo[2]])
    vertices += shift
    measured.moved(shift)
    mesh = Mesh(vertices, out.faces)
    lo, hi = vertices.min(axis=0), vertices.max(axis=0)
    report.update(
        method=method,
        voxel_mm=round(h, 3),
        triangles=len(mesh.faces),
        size_mm=[round(float(x), 2) for x in hi - lo],
        bbox_mm=[[round(float(x), 3) for x in lo], [round(float(x), 3) for x in hi]],
        volume_mm3=round(mesh.volume, 1),
        measures=measure.report(measured),
        warnings=warnings,
    )
    return Prepared(mesh, measured, report)


def preview(upload_id: str, options: Options) -> dict[str, Any]:
    name, data = upload(upload_id)
    prepared = prepare(name, data, _informed(upload_id, options))
    return {
        "upload": upload_id,
        "mass_g": _facts.get(upload_id, {}).get("mass_g"),
        **prepared.report,
        "mesh": {
            "positions": [round(float(x), 4) for x in prepared.mesh.vertices.ravel()],
            "indices": [int(i) for i in prepared.mesh.faces.ravel()],
        },
    }


# ---- saving to the library ---------------------------------------------------------------


def _mm(x: float) -> str:
    text = f"{x:.2f}".rstrip("0").rstrip(".")
    return f"{'0' if text in ('-0', '') else text}mm"


def _vec(p: Any) -> str:
    return f"({_mm(float(p[0]))}, {_mm(float(p[1]))}, {_mm(float(p[2]))})"


def _axis(a: Any) -> str:
    n = math.sqrt(sum(float(x) ** 2 for x in a)) or 1.0
    parts = [f"{float(x) / n:.4f}".rstrip("0").rstrip(".") for x in a]
    return "(" + ", ".join("0" if p in ("-0", "") else p for p in parts) + ")"


def _note(report: dict[str, Any]) -> str:
    if not (report.get("measures") or {}).get("dimensions"):
        return (
            "// @note Enveloppe scannée (précision de l'ordre du voxel). Trous et repère pointés "
            "sur le scan : à vérifier au pied à coulisse avant de percer."
        )
    scale = (
        "échelle calée sur une cote mesurée à la main"
        if "scale_correction" in report
        else "échelle du scanner, non vérifiée"
    )
    return f"// @note Cotes mesurées sur les faces et les trous du scan ; {scale}."


def _measured_lines(item_id: str, report: dict[str, Any]) -> list[str]:
    """The measured sizes, as names a cover or a mating part can be built on."""
    lines = []
    found = {d["axis"]: d for d in (report.get("measures") or {}).get("dimensions", [])}
    size, sure = [], []
    for i, axis in enumerate("xyz"):
        measured = found.get(axis, {}).get("size_mm")
        if measured is None and axis == "z":
            measured_or_box = report.get("thickness_mm", report["size_mm"][i])
        else:
            measured_or_box = report["size_mm"][i] if measured is None else measured
        size.append(float(measured_or_box))
        sure.append(measured is not None)
    if any(sure):
        guessed = [a.upper() for a, ok in zip("xyz", sure, strict=True) if not ok]
        if guessed == ["Z"] and report.get("underside") == "given":
            note = "entre faces opposées ; épaisseur donnée à la main"
        elif guessed:
            note = f"entre faces opposées ; {', '.join(guessed)} : encombrement, une face non vue"
        else:
            note = "entre faces opposées"
        lines.append(f"let {item_id}_size = ({', '.join(_mm(x) for x in size)})   // {note}")
    for axis, d in found.items():
        levels = ", ".join(_mm(x["at"]) for x in d["levels"])
        lines.append(
            f"let {item_id}_faces_{axis} = [{levels}]   // faces perpendiculaires à {axis.upper()}"
        )
    bosses = [
        c
        for c in report.get("measures", {}).get("rounds", [])
        if c["kind"] == "boss" and c["axis"] == "z"
    ]
    if bosses:
        pts = ", ".join(
            f"({_mm(c['center'][0])}, {_mm(c['center'][1])}, {_mm(c['d'] / 2)})" for c in bosses
        )
        lines.append(f"let {item_id}_bosses = [{pts}]   // parties rondes verticales : x, y, rayon")
    return lines


def entry_text(item_id: str, meta: dict[str, Any], report: dict[str, Any]) -> str:
    """The library file of a scanned object, frame already moved to the mount point."""
    label = str(meta.get("label") or item_id).replace("\n", " ")
    category = str(meta.get("category") or "Scans").replace("\n", " ")
    size = " × ".join(f"{x:.1f}".replace(".", ",") for x in report["size_mm"])
    lines = [
        f"// @label {label}",
        f"// @category {category}",
        f"// @source Scan 3D du {date.today().isoformat()} ({report['file']}), "
        f"réparé ({report['method'].split(' (')[0]}) au voxel de "
        f"{str(report['voxel_mm']).replace('.', ',')} mm : {size} mm",
        _note(report),
    ]
    if meta.get("note"):
        lines.append(f"// {str(meta['note']).replace(chr(10), ' ')}")
    lines.append("")
    lines.append(f'let {item_id}_envelope = mesh("scans/{item_id}.stl")')
    lines += _measured_lines(item_id, report)
    holes = meta.get("holes") or []
    if holes:
        pts = ", ".join(f"({_mm(h['x'])}, {_mm(h['y'])})" for h in holes)
        lines.append(
            f"let {item_id}_holes = [{pts}]   // trous de fixation, dans le repère du montage"
        )
        radius = float(holes[0].get("d", 3.0)) / 2
        lines.append(f"let {item_id}_hole_r = {_mm(radius)}")
    zones = meta.get("keep_clear") or []
    boxes = [
        f"translate(box({_mm(z['size'][0])}, {_mm(z['size'][1])}, {_mm(z['size'][2])}), "
        f"{_vec(z['center'])})"
        for z in zones
    ]
    if boxes:
        joined = boxes[0] if len(boxes) == 1 else "union(" + ", ".join(boxes) + ")"
        lines.append(f"let {item_id}_keep_clear = {joined}")
    lines.append("")
    lines.append(f"component {item_id} {{")
    mass = meta.get("mass_g")
    if mass:
        lines.append(f"    material = lumped({float(mass):g}g)")
    lines.append(f"    geometry = {item_id}_envelope")
    if boxes:
        lines.append(f"    keep_clear = {item_id}_keep_clear")
    axis = meta.get("mount_axis") or [0, 0, -1]
    lines.append(f"    interface under = mount(axis = {_axis(axis)}, xaxis = X)")
    lines.append("}")
    return "\n".join(lines) + "\n"


def save(upload_id: str, options: Options, meta: dict[str, Any]) -> dict[str, Any]:
    """Write the closed mesh and the library entry; check that the entry compiles."""
    item_id = str(meta.get("id", "")).strip()
    if not _ID.match(item_id):
        raise ValueError(
            "nom invalide : minuscules, chiffres et _ (2 à 41 caractères), "
            "commençant par une lettre"
        )
    name, data = upload(upload_id)
    prepared = prepare(name, data, _informed(upload_id, options))
    # The mount point becomes the origin: holes, zones and mesh are moved with it.
    mount = np.asarray(meta.get("mount") or _default_mount(prepared, meta), dtype=float)
    vertices = prepared.mesh.vertices - mount
    moved = dict(meta)
    moved["holes"] = [
        {**h, "x": float(h["x"]) - mount[0], "y": float(h["y"]) - mount[1]}
        for h in meta.get("holes") or []
    ]
    moved["keep_clear"] = [
        {"center": list(np.asarray(z["center"], dtype=float) - mount), "size": z["size"]}
        for z in meta.get("keep_clear") or []
    ]
    prepared.measured.moved(-mount)
    measures = {"measures": measure.report(prepared.measured)}
    text = entry_text(item_id, moved, {**prepared.report, **measures})
    target = LIBRARY / f"{item_id}.ptah"
    if target.exists() and not meta.get("replace"):
        raise FileExistsError(f"« {item_id} » existe déjà dans la bibliothèque")
    scans_dir().mkdir(parents=True, exist_ok=True)
    stl = scans_dir() / f"{item_id}.stl"
    mesh = meshfile.TriangleMesh(
        tuple((float(a), float(b), float(c)) for a, b, c in vertices),
        tuple((int(a), int(b), int(c)) for a, b, c in prepared.mesh.faces),
    )
    stl.write_bytes(meshfile.stl_bytes(mesh, item_id))
    target.write_text(text, encoding="utf-8")
    report = api.check_source(text)
    return {
        "id": item_id,
        "source": text,
        "ok": report.ok,
        "diagnostics": [d.to_json() for d in report.diagnostics],
        "files": [str(target.relative_to(LIBRARY)), str(stl.relative_to(LIBRARY))],
    }


def _default_mount(prepared: Prepared, meta: dict[str, Any]) -> list[float]:
    """Centre of the holes on the underside, else the centre of the underside."""
    holes = meta.get("holes") or []
    z0 = float(prepared.mesh.vertices[:, 2].min())
    if holes:
        return [
            sum(float(h["x"]) for h in holes) / len(holes),
            sum(float(h["y"]) for h in holes) / len(holes),
            z0,
        ]
    return [0.0, 0.0, z0]
