"""Check, solve and build a PtahCAD program for the studio.

The compiler (``ptahcad``) stays the single source of semantics: this module
only calls its public API and reshapes the results for the web client.
"""

from __future__ import annotations

import hashlib
import io
import json
import tempfile
import threading
import zipfile
from functools import lru_cache
from pathlib import Path
from typing import Any

from ptahcad import api
from ptahcad import diagnostics as diag
from ptahcad.assembly import lower_assemblies
from ptahcad.constraints.solve import solve_program
from ptahcad.ir.quantity import Quantity
from ptahcad.syntax import ast
from ptahcad.syntax.parser import parse
from ptahcad.units import UnknownUnitError

from studio_api.services.mesh import read_stl

FILENAME = "<studio>"


def diagnostics_json(items: tuple[diag.Diagnostic, ...] | list[diag.Diagnostic]) -> list[dict]:
    return [d.to_json() for d in items]


def check(source: str) -> dict[str, Any]:
    """Parse and type-check. Never builds geometry."""
    result = api.check_source(source, FILENAME)
    report = result.report()
    typed = result.typed
    report["summary"] = (
        {
            "parts": [p.symbol.name for p in typed.parts],
            "sketches": [s.symbol.name for s in typed.sketches],
            "assemblies": [a.symbol.name for a in typed.assemblies],
            "generates": [g.symbol.name for g in typed.generates],
            "laser_cuts": [c.symbol.name for c in typed.laser_cuts],
            "boards": [b.symbol.name for b in typed.boards],
            "unknowns": [u.symbol.qualified for u in typed.unknowns],
        }
        if typed is not None
        else None
    )
    return report


def solve(source: str) -> dict[str, Any]:
    result = api.check_source(source, FILENAME)
    report = api.solve(result)
    out = report.to_json() if result.ok else {"status": None}
    out["ok"] = result.ok and report.ok
    shown: dict[str, str] = {}
    if result.typed is not None:
        dims = {
            u.symbol.qualified: getattr(u.type, "dimension", None) for u in result.typed.unknowns
        }
        for name, value in report.values.items():
            dim = dims.get(name)
            shown[name] = api.display(value, dim) if dim is not None else str(value)
    out["values"] = shown
    out["diagnostics"] = diagnostics_json(report.diagnostics)
    return out


def _pose(values: dict[str, str]) -> tuple[dict[str, Quantity], list[str]]:
    coords: dict[str, Quantity] = {}
    errors: list[str] = []
    for name, text in values.items():
        try:
            coords[name] = Quantity.parse(text)
        except (ValueError, UnknownUnitError) as exc:
            errors.append(f"{name}={text}: {exc}")
    return coords, errors


def scene(
    source: str, pose: dict[str, str] | None = None, part: str | None = None
) -> dict[str, Any]:
    """Build the parts (or only ``part``), tessellate them, place assembly instances.

    The client receives one mesh per part (millimetres, Z up) and, per
    assembly, the world transform of each instance at the requested pose.
    Builds at rest are cached: clicking back and forth in the tree is free.
    """
    if not pose:
        return _scene_at_rest(source, part)
    return _scene(source, pose, part)


@lru_cache(maxsize=32)
def _scene_at_rest(source: str, part: str | None) -> dict[str, Any]:
    return _scene(source, {}, part)


def _scene(source: str, pose: dict[str, str], part: str | None) -> dict[str, Any]:
    result = api.check_source(source, FILENAME)
    if not result.ok or result.typed is None:
        return {
            "ok": False,
            "parts": [],
            "assemblies": [],
            "laser_sheets": [],
            "diagnostics": diagnostics_json(result.diagnostics),
        }
    with tempfile.TemporaryDirectory(prefix="ptahcad-studio-") as tmp:
        built = api.build(result, tmp, part=part, formats=("stl", "svg", "view"))
        parts = []
        for p in built.parts:
            mesh = None
            for export in p.exports:
                path = Path(str(export.get("path", "")))
                if path.suffix == ".stl" and path.exists():
                    mesh = read_stl(path.read_bytes())
            parts.append({"name": p.name, "mesh": mesh, "solid": p.solid})
        sheets = []
        for box in built.laser_cuts:
            view = box.pop("view3d", None)
            if view is not None:
                parts.append({"name": f"{box.get('name')} (plaques)", "mesh": view, "solid": None})
            for f in box.get("exports", []) or []:
                path = Path(str(f.get("path", "")))
                if path.suffix == ".svg" and path.exists():
                    sheets.append(
                        {"box": box.get("name"), "name": path.name, "svg": path.read_text()}
                    )
    problems = list(built.diagnostics)
    assemblies = _placements(result.typed, built.solution, pose, problems) if part is None else []
    return {
        "ok": not diag.has_errors(problems),
        "parts": parts,
        "assemblies": assemblies,
        "laser_sheets": sheets,
        "solution": built.solution.to_json() if built.solution else None,
        "diagnostics": diagnostics_json(problems),
    }


def pose(source: str, values: dict[str, str]) -> dict[str, Any]:
    """Assembly placements only, without rebuilding solids: fast enough for sliders."""
    result = api.check_source(source, FILENAME)
    if not result.ok or result.typed is None:
        return {"ok": False, "assemblies": [], "diagnostics": diagnostics_json(result.diagnostics)}
    problems: list[diag.Diagnostic] = []
    assemblies = _placements(result.typed, None, values, problems)
    return {
        "ok": not diag.has_errors(problems),
        "assemblies": assemblies,
        "diagnostics": diagnostics_json(problems),
    }


def _placements(
    program: Any, solution: Any, pose: dict[str, str], problems: list
) -> list[dict[str, Any]]:
    if not program.assemblies:
        return []
    values: dict[str, Any] = {}
    if program.unknowns:
        solved = solution or solve_program(program)
        if not solved.ok:
            return []
        values = dict(solved.values)
    coords, errors = _pose(pose)
    for e in errors:
        problems.append(diag.error("E_SET_INVALID", f"pose {e}"))
    out = []
    for lowered in lower_assemblies(program, values):
        if not lowered.ok or lowered.model is None:
            continue
        model = lowered.model
        known = {j.id for j in model.joints}
        posed = model.pose({k: v for k, v in coords.items() if k in known})
        problems.extend(posed.diagnostics)
        if not posed.ok:
            continue
        instances = []
        for inst in model.instances:
            t = posed.placements.get(inst.id)
            if t is None:
                continue
            instances.append(
                {
                    "id": inst.id,
                    "part": lowered.parts[inst.id].symbol.name,
                    "rotation": [list(row) for row in t.rotation],
                    "translation_mm": [v * 1000 for v in t.translation],
                }
            )
        joints = []
        for j in model.joints:
            lo, hi = j.limits if j.limits is not None else (None, None)
            joints.append(
                {
                    "id": j.id,
                    "kind": j.kind.value,
                    "lower": str(lo) if lo is not None else None,
                    "upper": str(hi) if hi is not None else None,
                    "lower_si": float(lo.si) if lo is not None else None,
                    "upper_si": float(hi.si) if hi is not None else None,
                    "unit": {"revolute": "deg", "prismatic": "mm"}.get(j.kind.value),
                    "follows": j.follows,
                    "ratio": j.ratio if j.follows else None,
                }
            )
        out.append({"name": lowered.name, "instances": instances, "joints": joints})
    return out


# The machines of the Usinage tab, in the order the tab shows them.
MACHINES: tuple[tuple[str, str, str], ...] = (
    (
        "impression-3d",
        "Imprimante 3D",
        "3MF pour le trancheur (Bambu Studio, PrusaSlicer, Cura) ; STL et STEP en secours.",
    ),
    (
        "decoupe-laser",
        "Découpeuse laser",
        "Une planche SVG par feuille, kerf compensé ; le STEP de chaque plaque en référence.",
    ),
    (
        "jlcpcb",
        "JLCPCB",
        "BOM et placement (CPL) pour l'assemblage. Les Gerber et le perçage se tracent "
        "depuis KiCad (Fichier, Tracer), la carte n'étant pas routée.",
    ),
    (
        "kicad",
        "KiCad",
        "Netlist et carte (.kicad_pcb) avec contour, empreintes et pastilles ; à router.",
    ),
    (
        "assemblages",
        "Assemblages",
        "Pièces montées, pour vérifier ou documenter : pas à fabriquer.",
    ),
    ("rapports", "Rapports", "Le programme source et le rapport de construction."),
)
_MACHINE_IDS = {m[0] for m in MACHINES}
_CACHE: dict[str, dict[str, bytes]] = {}
_CACHE_SIZE = 4
_LOCK = threading.Lock()


def _folder(name: str, plates: set[str], assemblies: set[str]) -> str | None:
    """The machine a built file goes to; None for a file left out."""
    path = Path(name)
    stem, suffix = path.stem, path.suffix
    if stem in plates and suffix in {".stl", ".3mf"}:
        return None  # plates are cut, not printed
    if stem in assemblies:
        return "assemblages"
    if name.endswith(("-bom.csv", "-cpl.csv")):
        return "jlcpcb"
    return {
        ".3mf": "impression-3d",
        ".stl": "impression-3d",
        ".step": "decoupe-laser" if stem in plates else "impression-3d",
        ".svg": "decoupe-laser",
        ".net": "kicad",
        ".kicad_pcb": "kicad",
        ".kicad_pro": "kicad",
    }.get(suffix, "rapports")


def fabrication_files(source: str) -> tuple[dict[str, bytes] | None, dict[str, Any]]:
    """Every manufacturing file of the program, by ``machine/name``: 3MF, STL and
    STEP per printed part, SVG per laser sheet, KiCad netlist and board, JLCPCB BOM
    and placement per circuit board, plus the source and the build report.
    The last few builds are kept, so that single downloads do not rebuild."""

    key = hashlib.sha256(source.encode()).hexdigest()
    with _LOCK:
        if key in _CACHE:
            return _CACHE[key], {"ok": True}
    result = api.check_source(source, FILENAME)
    if not result.ok:
        return None, {"ok": False, "diagnostics": diagnostics_json(result.diagnostics)}
    with tempfile.TemporaryDirectory(prefix="ptahcad-fab-") as tmp:
        built = api.build(result, tmp, formats=("3mf", "step", "stl", "svg", "pcb"))
        report = built.report()
        if not built.ok:
            return None, {"ok": False, "diagnostics": report["diagnostics"]}
        assert result.typed is not None
        plates = {name for cut in result.typed.laser_cuts for name in cut.parts}
        assemblies = {a.symbol.name for a in result.typed.assemblies}
        assemblies |= _made_of_plates(result.typed)
        files: dict[str, bytes] = {}
        for path in sorted(Path(tmp).rglob("*")):
            if path.is_file():
                folder = _folder(path.name, plates, assemblies)
                if folder is not None:
                    files[f"{folder}/{path.name}"] = path.read_bytes()
        files["rapports/programme.ptah"] = source.encode()
        files["rapports/rapport.json"] = (
            json.dumps(report, indent=2, ensure_ascii=False, default=str).replace(tmp, ".").encode()
        )
    with _LOCK:
        _CACHE[key] = files
        while len(_CACHE) > _CACHE_SIZE:
            del _CACHE[next(iter(_CACHE))]
    return files, {"ok": True}


def fabrication(source: str) -> dict[str, Any]:
    """The Usinage tab: the files of each machine, with their sizes."""
    files, status = fabrication_files(source)
    if files is None:
        return status
    groups = []
    for ident, label, note in MACHINES:
        entries = [
            {
                "path": path,
                "name": path.split("/", 1)[1],
                "format": Path(path).suffix.lstrip(".") or "txt",
                "size": len(data),
            }
            for path, data in files.items()
            if path.split("/", 1)[0] == ident
        ]
        groups.append({"id": ident, "label": label, "note": note, "files": entries})
    return {"ok": True, "groups": groups}


def fabrication_file(source: str, path: str) -> tuple[bytes | None, dict[str, Any]]:
    """One file of :func:`fabrication_files`."""
    files, status = fabrication_files(source)
    if files is None:
        return None, status
    if path not in files:
        return None, {"ok": False, "diagnostics": [], "missing": path}
    return files[path], {"ok": True}


def fabrication_zip(source: str, machine: str | None = None) -> tuple[bytes | None, dict[str, Any]]:
    """All the files in one zip, or the files of one machine (its folder at the root)."""
    files, status = fabrication_files(source)
    if files is None:
        return None, status
    if machine is not None and machine not in _MACHINE_IDS:
        return None, {"ok": False, "diagnostics": [], "unknown_machine": machine}
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as zf:
        for path, data in files.items():
            folder, name = path.split("/", 1)
            if machine is None:
                # Whole archive: the program and its report sit at the root.
                root = path in {"rapports/programme.ptah", "rapports/rapport.json"}
                zf.writestr(name if root else path, data)
            elif folder == machine:
                zf.writestr(name, data)
    return buffer.getvalue(), {"ok": True}


def _made_of_plates(program: Any) -> set[str]:
    """Parts built from the plates of a laser_cut, such as a box drawn closed by
    ``laser.box``: they show the assembly and are not printed."""
    pieces = {id(e) for cut in program.laser_cuts for _, e in cut.pieces}
    if not pieces:
        return set()

    def uses(e: Any, seen: set[int]) -> bool:
        if id(e) in pieces:
            return True
        if id(e) in seen:
            return False
        seen.add(id(e))
        for _, value in getattr(e, "arguments", ()):
            for item in value if isinstance(value, tuple) else (value,):
                if uses(item, seen):
                    return True
        return any(uses(i, seen) for i in getattr(e, "items", ()))

    found = set()
    for part in program.parts:
        geometry = part.geometry
        definition = None
        if geometry is not None and getattr(geometry, "symbol", None) is not None:
            definition = program.definitions.get(geometry.symbol.qualified)
        root = getattr(definition, "value", None) or geometry
        if root is not None and uses(root, set()):
            found.add(part.symbol.name)
    return found


PREVIEW = "__apercu"


def preview(source: str, part: str, start: int, end: int) -> dict[str, Any]:
    """Build one node of a part's geometry tree, as FreeCAD shows an intermediate
    feature: a copy of the part whose geometry is the sub-expression ``[start, end)``."""
    parsed = parse(source, FILENAME)
    node = next(
        (
            i
            for i in (parsed.program.items if parsed.program else ())
            if isinstance(i, ast.Part) and i.name == part
        ),
        None,
    )
    geometry = next((i for i in (node.items if node else ()) if isinstance(i, ast.Geometry)), None)
    if node is None or geometry is None:
        raise KeyError(f"no part '{part}' with a geometry")
    value = geometry.value.span
    if not value.start <= start < end <= value.end:
        raise ValueError("the node is not inside the geometry of the part")
    copy = (
        source[node.span.start : node.name_span.start]
        + PREVIEW
        + source[node.name_span.end : value.start]
        + source[start:end]
        + source[value.end : node.span.end]
    )
    out = scene(f"{source.rstrip()}\n\n{copy}\n", part=PREVIEW)
    # Positions of diagnostics refer to the appended copy, not to the user's text.
    return {**out, "expression": source[start:end]}


def simulate(source: str, assembly: str | None = None) -> dict[str, Any]:
    """Export assemblies to MJCF and check them in MuJoCo (masses, poses, stability)."""
    result = api.check_source(source, FILENAME)
    if not result.ok:
        return {"ok": False, "assemblies": [], "diagnostics": diagnostics_json(result.diagnostics)}
    with tempfile.TemporaryDirectory(prefix="ptahcad-sim-") as tmp:
        sim = api.simulate(result, tmp, assembly=assembly, steps=1000)
        report = sim.report()
        for a in report["assemblies"]:
            path = Path(a.pop("mjcf"))
            a["mjcf_xml"] = path.read_text(encoding="utf-8") if path.exists() else None
            a["meshes"] = [Path(m).name for m in a.get("meshes", [])]
    return report


def circuit(source: str, board: str | None = None) -> dict[str, Any]:
    """Simulate the electrical circuit of each board (ADR-025): DC operating point,
    transient when the board sets ``simulate``, and the ngspice cross-check."""
    result = api.check_source(source, FILENAME)
    return api.circuits(result, board=board).report()


def place(
    source: str,
    board: str | None = None,
    *,
    clearance_mm: float = 0.25,
    heat: float = 1.0,
    effort: float = 1.0,
) -> dict[str, Any]:
    """Place the components of each board automatically (ADR-026); the answer
    carries the program with the new positions, for the client to apply. Without
    ``effort`` nothing moves: it tells how good the present board is."""
    result = api.check_source(source, FILENAME)
    made = api.placements(result, board=board, clearance_mm=clearance_mm, heat=heat, effort=effort)
    return made.report()
