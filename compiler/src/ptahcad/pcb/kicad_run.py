"""Optional step: let an installed KiCad check the pads against its footprints.

When ``kicad-cli`` and KiCad's Python (``pcbnew``) are found, the exported board
is filled with the library footprints and its pads are connected from the
netlist (:mod:`ptahcad.pcb.kicad_fill`). A footprint missing from the libraries
or a netlist pad missing from its footprint is an error: the program and the
footprint disagree on the pinout. Nothing is routed: the filled board shows the
ratsnest, routing stays to be done in KiCad (or by Freerouting).

Without KiCad the step is skipped with a note in the report, never silently.
"""

from __future__ import annotations

import difflib
import json
import os
import shutil
import subprocess
from importlib.resources import files
from pathlib import Path
from typing import Any

from ptahcad import diagnostics as diag
from ptahcad.diagnostics import Diagnostic, SourceSpan

_DRC_NAMES = {
    "courtyards_overlap": "courtyard overlaps",
    "clearance": "pad clearance violations",
    "copper_edge_clearance": "copper-to-edge violations",
}
_FOOTPRINT_DIRS = ("KICAD9_FOOTPRINT_DIR", "KICAD8_FOOTPRINT_DIR", "KICAD7_FOOTPRINT_DIR")
_DEFAULT_DIRS = (
    "/usr/share/kicad/footprints",
    "/Applications/KiCad/KiCad.app/Contents/SharedSupport/footprints",
)


def kicad_python() -> str | None:
    """A Python that can import ``pcbnew``: $PTAHCAD_KICAD_PYTHON or the system one."""
    candidates = [os.environ.get("PTAHCAD_KICAD_PYTHON"), "/usr/bin/python3"]
    for python in candidates:
        if not python or not Path(python).exists():
            continue
        probe = subprocess.run(
            [python, "-I", "-c", "import pcbnew"], capture_output=True, timeout=60, check=False
        )
        if probe.returncode == 0:
            return python
    return None


def footprint_dirs() -> tuple[str, ...]:
    """Every folder of footprints found: the one named by KiCad's variables, the usual ones."""
    named = [os.environ.get(name) for name in _FOOTPRINT_DIRS]
    found = [d for d in (*named, *_DEFAULT_DIRS) if d and Path(d).is_dir()]
    return tuple(dict.fromkeys(found))


def footprint_dir() -> str | None:
    return next(iter(footprint_dirs()), None)


def _nearest(item: str, footprints: str) -> str | None:
    """The footprint of the same library whose name looks most like a missing one."""
    library, _, name = item.split(": ", 1)[-1].partition(":")
    names = [p.stem for p in (Path(footprints) / f"{library}.pretty").glob("*.kicad_mod")]
    close = difflib.get_close_matches(name, names, n=1, cutoff=0.5)
    return f"this KiCad has {library}:{close[0]}" if close else None


def fill(
    board: Path, net: Path, span: SourceSpan | None
) -> tuple[dict[str, Any], list[Diagnostic]]:
    """Run :mod:`ptahcad.pcb.kicad_fill`; returns its report and the diagnostics."""
    python, footprints = kicad_python(), footprint_dir()
    if python is None or footprints is None or shutil.which("kicad-cli") is None:
        return {"kicad": "not found: footprints not checked"}, []
    out = board.with_name(board.stem + "-kicad.kicad_pcb")
    script = str(files("ptahcad.pcb").joinpath("kicad_fill.py"))
    run = subprocess.run(
        [python, "-I", script, str(board), str(net), str(out), footprints],
        capture_output=True,
        text=True,
        timeout=600,
        check=False,
    )
    # KiCad's bindings may print leak notices after the report.
    start, end = run.stdout.find("{"), run.stdout.rfind("}")
    try:
        report: dict[str, Any] = json.loads(run.stdout[start : end + 1]) if start >= 0 else {}
    except json.JSONDecodeError:
        report = {}
    if not report:
        message = (run.stderr.strip().splitlines() or ["no report"])[-1]
        return {"kicad": "failed"}, [
            diag.warning("W_PCB_KICAD", f"KiCad could not fill {board.name}: {message}", span)
        ]
    problems: list[Diagnostic] = []
    for item in report.get("missing_footprints", []):
        problems.append(
            diag.error(
                "E_PCB_FOOTPRINT_NOT_FOUND",
                f"footprint not in the KiCad libraries: {item}",
                span,
                hint=_nearest(item, footprints)
                or "check the library and footprint names, as written in KiCad",
            )
        )
    for item in report.get("missing_pads", []):
        problems.append(
            diag.error(
                "E_PCB_PAD_NOT_IN_FOOTPRINT",
                f"pad {item} of the netlist does not exist in its footprint",
                span,
                hint="the pin's pad number does not match the footprint",
            )
        )
    drc = report.get("drc") or {}
    found = {k: v for k, v in drc.items() if v and k != "unconnected_items"}
    if found:
        problems.append(
            diag.warning(
                "W_PCB_KICAD_DRC",
                f"KiCad DRC on {board.name} with its footprints: "
                + ", ".join(f"{v} {_DRC_NAMES.get(k, k)}" for k, v in sorted(found.items()))
                + f"; {drc.get('unconnected_items', 0)} connections to route",
                span,
                hint="the placement needs room: move or turn chips, or enlarge the outline",
            )
        )
    report["kicad"] = "filled"
    report["path"] = str(out)
    return report, problems
