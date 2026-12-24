"""Stress and stiffness of given meshes under the loads of the `generate` blocks.

    python scripts/check_strength.py examples/mini_bipede.ptah \\
        thigh_shape=build/shapes/thigh_shape.stl thigh_shape=build/robot/meshes/thigh_l.stl

Each mesh (millimetres, or metres for the ones of `ptahcad sim`) is cut into the voxels
of the block, held and loaded like it, and solved once. This compares a generated shape
with the part it replaces, or checks a shape under the loads of another part.
"""

from __future__ import annotations

import sys
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from typing import Any

import numpy as np

from ptahcad.api import check_file, generate
from ptahcad.topology import make
from ptahcad.topology.beso import Outcome, Problem, optimise
from ptahcad.topology.surface import Mesh, voxelize


def read(path: Path) -> Mesh:
    data = path.read_bytes()
    n = int.from_bytes(data[80:84], "little")
    kind = np.dtype([("n", "<f4", 3), ("v", "<f4", (3, 3)), ("a", "<u2")])
    v = np.frombuffer(data, kind, n, 84)["v"].astype(float).reshape(-1, 3)
    scale = 1000.0 if np.ptp(v, axis=0).max() < 1 else 1.0
    return Mesh(v * scale, np.arange(len(v)).reshape(-1, 3))


def solving(mesh: Mesh) -> Callable[..., Outcome]:
    def solve(p: Problem, _: Any = None) -> Outcome:
        solid = voxelize(mesh, p.shape, p.h, np.array(p.origin)) | p.keep
        return optimise(replace(p, design=solid, volume=1.0, max_iterations=1))

    return solve


def main(program: str, pairs: list[str]) -> None:
    result = check_file(program)
    print(f"{'mesh':44} {'g':>6} {'MPa':>6} {'99 %':>6} {'mm':>7} {'N.mm':>8}")
    for pair in pairs:
        block, _, path = pair.partition("=")
        mesh = read(Path(path))
        found: list[Outcome] = []

        def keep(p: Problem, _: Any = None, mesh: Mesh = mesh, found: Any = found) -> Outcome:
            found.append(solving(mesh)(p))
            return found[-1]

        make.optimise = keep  # type: ignore[assignment]
        generate(result, block)
        out = found[0]
        if out.stress is None:
            print(f"{path[-44:]:44} {out.problems}")
            continue
        high = float(np.percentile(out.stress[out.solid], 99))
        print(
            f"{path[-44:]:44} {abs(mesh.volume) * 1.24e-3:6.1f} {out.stress.max():6.1f} {high:6.1f}"
            f" {out.displacement:7.3f} {sum(out.case_compliance):8.1f}"
        )


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2:])
