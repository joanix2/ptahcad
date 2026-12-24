"""The files a board house asks for, and a check that they say what the board says (ADR-033).

KiCad draws the Gerber files and the holes from the finished board. They are then read
back: each copper layer must hold its pads, the holes must be as many as on the board, and
the outline must have the size and the place that the program gives. Gerbers, holes and the
placement of the parts all count from the origin of the board, so that the house lays the
parts where they belong.
"""

from __future__ import annotations

import re
import subprocess
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ptahcad.electronics import tools
from ptahcad.electronics.job import Job
from ptahcad.electronics.route import RouteError

DRAWINGS = ("Paste", "SilkS", "Mask")
NEAR = 0.02  # mm


@dataclass(frozen=True, slots=True)
class Gerber:
    """What a Gerber file holds: flashed shapes, drawn lines, and its box in mm."""

    flashes: int
    lines: int
    box: tuple[float, float, float, float] | None


def _kicad(arguments: list[str]) -> None:
    cli = tools.kicad_cli()
    if cli is None:
        raise RouteError("kicad-cli is not installed (see ptahcad doctor)")
    done = subprocess.run(
        [cli, "pcb", "export", *arguments], capture_output=True, text=True, timeout=300, check=False
    )
    if done.returncode != 0:
        said = (done.stderr + done.stdout).strip().splitlines() or ["no message"]
        raise RouteError(f"kicad-cli failed ({arguments[0]}): {said[-1]}")


def export(job: Job, board: Path, folder: Path) -> list[Path]:
    """Gerber and drill files of a finished board, in ``folder``."""
    folder.mkdir(parents=True, exist_ok=True)
    for old in folder.iterdir():
        if old.suffix in (".drl", ".gbrjob") or re.fullmatch(r"\.g\w+", old.suffix):
            old.unlink()
    sides = ["F", "B"] if len(job.layers.copper) > 1 else ["F"]
    layers = [*job.layers.copper, *(f"{s}.{d}" for d in DRAWINGS for s in sides), "Edge.Cuts"]
    here = ["--output", str(folder) + "/"]
    origin = ["--subtract-soldermask", "--use-drill-file-origin"]
    _kicad(["gerbers", *here, "--layers", ",".join(layers), *origin, str(board)])
    units = ["--format", "excellon", "--excellon-units", "mm", "--excellon-separate-th"]
    _kicad(["drill", *here, *units, "--drill-origin", "plot", str(board)])
    return sorted(p for p in folder.iterdir() if p.is_file())


def pack(files: list[Path], archive: Path) -> Path:
    with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as z:
        for f in files:
            z.write(f, f.name)
    return archive


def read_gerber(text: str) -> Gerber:
    """Count what a Gerber file draws, and measure it."""
    decimals = re.search(r"%FSLAX\d(\d)Y\d(\d)\*%", text)
    scale = 10.0 ** -int(decimals.group(1)) if decimals else 1e-6
    if "%MOIN*%" in text:
        scale *= 25.4
    xs, ys = [], []
    x = y = 0.0
    moves = r"^(?:X(-?\d+))?(?:Y(-?\d+))?(?:I-?\d+J-?\d+)?D0?([123])\*"
    for a, b, code in re.findall(moves, text, re.M):
        x = int(a) * scale if a else x
        y = int(b) * scale if b else y
        if code:
            xs.append(x)
            ys.append(y)
    flashes = len(re.findall(r"D0?3\*", text))
    lines = len(re.findall(r"D0?1\*", text))
    return Gerber(flashes, lines, (min(xs), min(ys), max(xs), max(ys)) if xs else None)


def count_holes(text: str) -> int:
    """Round and slotted holes of an Excellon file."""
    body = text.partition("\n%\n")[2]
    return len(re.findall(r"^X-?[\d.]+Y-?[\d.]+", body, re.M))


def verify(job: Job, copper: dict[str, Any], files: list[Path]) -> list[str]:
    """What the files do not say as the board does; empty when they agree."""
    wrong: list[str] = []
    texts = {p.name: p.read_text(encoding="utf-8", errors="replace") for p in files}

    def named(end: str) -> str | None:
        return next((n for n in texts if n.endswith(end)), None)

    layers = [k.replace(".", "_") + "." for k in job.layers.copper]
    for layer, stem in zip(job.layers.copper, layers, strict=True):
        name = next((n for n in texts if stem in n and "-drl" not in n), None)
        if name is None:
            wrong.append(f"no file for the layer {layer}")
            continue
        # A bare hole (the peg of a connector) has no copper to draw.
        pads = sum(
            layer in p["layers"] and (p["plated"] or p["hole"][0] <= 0) for p in copper["pads"]
        )
        found = read_gerber(texts[name])
        if found.flashes < pads + len(copper["vias"]):
            wrong.append(f"{name}: {found.flashes} pads and vias, {pads + len(copper['vias'])} due")
    edge = next((n for n in texts if "Edge_Cuts" in n), None)
    box = read_gerber(texts[edge]).box if edge else None
    due = job.model.extent
    if box is None or max(abs(a - b) for a, b in zip(box, due, strict=True)) > NEAR:
        wrong.append(f"outline: {box} in the files, {due} in the program")
    plated = sum(p["hole"][0] > 0 and p["plated"] for p in copper["pads"]) + len(copper["vias"])
    bare = sum(p["hole"][0] > 0 and not p["plated"] for p in copper["pads"])
    for end, holes in (("-PTH.drl", plated), ("-NPTH.drl", bare)):
        name = (
            named("NPTH.drl")
            if end == "-NPTH.drl"
            else next(
                (n for n in texts if n.endswith("PTH.drl") and not n.endswith("NPTH.drl")), None
            )
        )
        found_holes = count_holes(texts[name]) if name else 0
        if found_holes != holes:
            wrong.append(f"holes ({end.strip('-.drl')}): {found_holes} in the files, {holes} due")
    return wrong
