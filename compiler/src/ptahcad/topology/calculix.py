"""Independent check of a generated design with CalculiX (ADR-023).

The final voxels are written as an Abaqus/CalculiX input deck (one hexahedron
per solid voxel, the same supports and nodal forces as the optimisation, one
static step per load case) and solved by ``ccx``. By default the elements are
C3D8I (incompatible modes), which bend much better than the plain eight-node
bricks used during the optimisation, so the check also says how much the
voxel model flattered the design.

What comes back: compliance and largest displacement per load case, and the
largest von Mises stress over the integration points. ``ccx`` is an external
program (GPL, ``apt install calculix-ccx``); without it the check says so and
nothing else changes.
"""

from __future__ import annotations

import re
import shutil
import subprocess
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

from ptahcad.topology.fem import CORNERS

TIMEOUT_S = 900


@dataclass
class CaseCheck:
    compliance: float  # N.mm, f . u with CalculiX's displacements
    max_displacement: float  # mm
    max_von_mises: float  # MPa, over every integration point


@dataclass
class CalculixCheck:
    ran: bool
    element: str
    cases: list[CaseCheck] = field(default_factory=list)
    seconds: float = 0.0
    elements: int = 0
    nodes: int = 0
    problem: str = ""
    version: str = ""

    def summary(self) -> dict[str, object]:
        return {
            "ran": self.ran,
            "element": self.element,
            "seconds": self.seconds,
            "elements": self.elements,
            "nodes": self.nodes,
            "problem": self.problem,
            "version": self.version,
            "cases": [
                {
                    "compliance_nmm": c.compliance,
                    "max_displacement_mm": c.max_displacement,
                    "max_von_mises_mpa": c.max_von_mises,
                }
                for c in self.cases
            ],
        }


def available() -> bool:
    return shutil.which("ccx") is not None


def write_deck(  # noqa: PLR0917 - one deck, every ingredient named
    path: Path,
    solid: np.ndarray,
    h: float,
    origin: np.ndarray,
    fixed: np.ndarray,
    forces: list[np.ndarray],
    modulus: float,
    poisson: float,
    element: str = "C3D8I",
) -> tuple[int, int, np.ndarray]:
    """Write ``path`` (.inp); return the element and node counts and the node ids grid."""
    nx, ny, nz = solid.shape
    cells = np.argwhere(solid)
    corners = cells[:, None, :] + CORNERS[None, :, :]
    used = np.zeros((nx + 1, ny + 1, nz + 1), dtype=bool)
    used[tuple(corners.reshape(-1, 3).T)] = True
    ids = np.zeros(used.shape, dtype=np.int64)
    ids[used] = np.arange(1, int(used.sum()) + 1)
    coords = origin + h * np.argwhere(used)
    lines = ["*HEADING", "ptahcad generate: voxel check", "*NODE, NSET=NALL"]
    lines += [f"{n},{x:.6g},{y:.6g},{z:.6g}" for n, (x, y, z) in enumerate(coords, 1)]
    lines.append(f"*ELEMENT, TYPE={element}, ELSET=EALL")
    conn = ids[tuple(corners.reshape(-1, 3).T)].reshape(-1, 8)
    lines += [f"{e}," + ",".join(str(int(n)) for n in row) for e, row in enumerate(conn, 1)]
    held = ids[fixed & used]
    lines.append("*NSET, NSET=NFIX")
    lines += [",".join(str(int(n)) for n in held[i : i + 16]) for i in range(0, len(held), 16)]
    lines += [
        "*BOUNDARY",
        "NFIX,1,3",
        "*MATERIAL, NAME=M",
        "*ELASTIC",
        f"{modulus:.6g},{poisson:.6g}",
        "*SOLID SECTION, ELSET=EALL, MATERIAL=M",
    ]
    for force in forces:
        lines += ["*STEP", "*STATIC", "*CLOAD, OP=NEW"]
        loaded = np.argwhere(np.abs(force).sum(axis=-1) > 0)
        for i, j, k in loaded:
            if not used[i, j, k]:
                continue
            for d in range(3):
                value = force[i, j, k, d]
                if value:
                    lines.append(f"{ids[i, j, k]},{d + 1},{value:.9g}")
        lines += [
            "*NODE PRINT, NSET=NALL",
            "U",
            "*EL PRINT, ELSET=EALL",
            "S",
            "*END STEP",
        ]
    path.write_text("\n".join(lines) + "\n")
    return len(cells), int(used.sum()), ids


_NUMBER = r"[-+]?\d*\.?\d+(?:[eE][-+]?\d+)?"


def _parse_dat(text: str, n_steps: int) -> list[tuple[np.ndarray, np.ndarray]]:
    """Displacements (node id -> u) and stresses (rows of 6) for each step."""
    out: list[tuple[np.ndarray, np.ndarray]] = []
    blocks = re.split(r"\n\s*displacements \(vx,vy,vz\)", text)[1:]
    for block in blocks[:n_steps]:
        disp_part, _, stress_part = block.partition("stresses (elem, integ.pnt.")
        disp = [
            [float(v) for v in line.split()]
            for line in disp_part.splitlines()
            if re.fullmatch(rf"\s*\d+(\s+{_NUMBER}){{3}}\s*", line)
        ]
        stress = [
            [float(v) for v in line.split()[2:8]]
            for line in stress_part.splitlines()
            if re.fullmatch(rf"\s*\d+\s+\d+(\s+{_NUMBER}){{6}}\s*", line)
        ]
        out.append((np.array(disp).reshape(-1, 4), np.array(stress).reshape(-1, 6)))
    return out


def check(  # noqa: PLR0917
    solid: np.ndarray,
    h: float,
    origin: np.ndarray,
    fixed: np.ndarray,
    forces: list[np.ndarray],
    modulus: float,
    poisson: float,
    element: str = "C3D8I",
    keep_dir: Path | None = None,
) -> CalculixCheck:
    """Solve the voxel design with ``ccx`` and compare nothing: just measure."""
    result = CalculixCheck(ran=False, element=element)
    ccx = shutil.which("ccx")
    if ccx is None:
        result.problem = "CalculiX (ccx) is not installed"
        return result
    started = time.perf_counter()
    with tempfile.TemporaryDirectory(prefix="ptahcad-ccx-") as tmp:
        work = keep_dir or Path(tmp)
        work.mkdir(parents=True, exist_ok=True)
        deck = work / "design.inp"
        result.elements, result.nodes, ids = write_deck(
            deck,
            solid,
            h,
            np.asarray(origin, dtype=float),
            fixed,
            forces,
            modulus,
            poisson,
            element,
        )
        try:
            run = subprocess.run(
                [ccx, "-i", "design"],
                cwd=work,
                capture_output=True,
                text=True,
                timeout=TIMEOUT_S,
                check=False,
            )
        except subprocess.TimeoutExpired:
            result.problem = f"CalculiX took more than {TIMEOUT_S} s"
            return result
        found = re.search(r"Version\s+([\d.]+)", run.stdout)
        result.version = found.group(1) if found else ""
        dat = work / "design.dat"
        if run.returncode != 0 or not dat.exists() or "*ERROR" in run.stdout:
            tail = (run.stdout + run.stderr).strip().splitlines()[-3:]
            result.problem = "CalculiX failed: " + " | ".join(tail)
            return result
        steps = _parse_dat(dat.read_text(), len(forces))
        if len(steps) != len(forces):
            result.problem = "CalculiX output has fewer steps than load cases"
            return result
        for force, (disp, stress) in zip(forces, steps, strict=True):
            u = np.zeros((int(ids.max()) + 1, 3))
            u[disp[:, 0].astype(int)] = disp[:, 1:]
            node_force = np.zeros_like(u)
            mask = ids > 0
            node_force[ids[mask]] = force[mask]
            sx, sy, sz, txy, txz, tyz = stress.T if len(stress) else np.zeros((6, 1))
            vm = np.sqrt(
                0.5 * ((sx - sy) ** 2 + (sy - sz) ** 2 + (sz - sx) ** 2)
                + 3 * (txy**2 + txz**2 + tyz**2)
            )
            result.cases.append(
                CaseCheck(
                    compliance=float(np.vdot(node_force, u)),
                    max_displacement=float(np.linalg.norm(u, axis=1).max(initial=0.0)),
                    max_von_mises=float(vm.max(initial=0.0)),
                )
            )
    result.ran = True
    result.seconds = time.perf_counter() - started
    return result
