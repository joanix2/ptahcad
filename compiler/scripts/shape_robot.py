"""Put the optimised shapes of `ptahcad generate` on an exported robot.

    ptahcad sim examples/mini_bipede.ptah --out build/robot
    ptahcad generate examples/mini_bipede.ptah limb_shape --out build/shapes     # and the others
    python scripts/shape_robot.py build/robot build/shapes build/shaped \\
        thigh=limb shin=limb upper_arm=limb

A shape `<part>_shape.stl` replaces the mesh of `<part>`, or of `<part>_l` and,
mirrored in X, of `<part>_r`. `a=b` gives the shape `b` to the part `a`. The
mass and inertia of the bodies are corrected for the difference: old mesh out, new
mesh in, same density.
"""

from __future__ import annotations

import json
import shutil
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

import numpy as np

DENSITY = 1240.0  # kg/m3, PLA


def read_stl(path: Path) -> np.ndarray:
    """Triangles (n, 3, 3) of a binary STL, in its own unit."""
    data = path.read_bytes()
    n = int.from_bytes(data[80:84], "little")
    kind = np.dtype([("n", "<f4", 3), ("v", "<f4", (3, 3)), ("a", "<u2")])
    return np.frombuffer(data, kind, n, 84)["v"].astype(float)


def stl_bytes(tri: np.ndarray) -> bytes:
    out = np.zeros(len(tri), dtype=[("n", "<f4", 3), ("v", "<f4", (3, 3)), ("a", "<u2")])
    normal = np.cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0])
    out["n"] = normal / np.maximum(np.linalg.norm(normal, axis=1, keepdims=True), 1e-12)
    out["v"] = tri
    return b"ptahcad".ljust(80) + len(tri).to_bytes(4, "little") + out.tobytes()


def write_stl(path: Path, tri: np.ndarray) -> None:
    path.write_bytes(stl_bytes(tri))


def mirrored(tri: np.ndarray) -> np.ndarray:
    return tri[:, ::-1] * np.array([-1.0, 1.0, 1.0])


def moments(tri: np.ndarray) -> tuple[float, np.ndarray, np.ndarray]:
    """Volume, first and second moments (integrals of 1, x and x x^T) of a closed mesh."""
    det = np.einsum("ij,ij->i", tri[:, 0], np.cross(tri[:, 1], tri[:, 2])) / 6
    total = tri.sum(1)
    second = np.einsum("n,nki,nkj->ij", det, tri, tri) + np.einsum("n,ni,nj->ij", det, total, total)
    return float(det.sum()), (det[:, None] * total).sum(0) / 4, second / 20


def rotation(quat: str) -> np.ndarray:
    w, x, y, z = (float(v) for v in quat.split())
    return np.array(
        [
            [1 - 2 * (y * y + z * z), 2 * (x * y - w * z), 2 * (x * z + w * y)],
            [2 * (x * y + w * z), 1 - 2 * (x * x + z * z), 2 * (y * z - w * x)],
            [2 * (x * z - w * y), 2 * (y * z + w * x), 1 - 2 * (x * x + y * y)],
        ]
    )


def main(robot: Path, shapes: Path, out: Path, same: dict[str, str]) -> None:
    shutil.copytree(robot, out, dirs_exist_ok=True)
    tree = ET.parse(robot / "robot.xml")
    found = {f.stem.removesuffix("_shape"): read_stl(f) for f in sorted(shapes.glob("*_shape.stl"))}
    found |= {part: found[other] for part, other in same.items()}
    new: dict[str, np.ndarray] = {}
    for part, tri in found.items():
        if (robot / "meshes" / f"{part}.stl").exists():
            new[part] = tri
        elif (robot / "meshes" / f"{part}_l.stl").exists():
            new[f"{part}_l"], new[f"{part}_r"] = tri, mirrored(tri)
        elif part not in same.values():
            sys.exit(f"{part}_shape.stl: the robot has no part {part!r}; use PART={part}")
    masses = {}
    for name, tri in new.items():
        old = read_stl(robot / "meshes" / f"{name}.stl")
        masses[name] = [round(DENSITY * abs(moments(t)[0]) * 1e-6, 2) for t in (old, tri)]
        write_stl(out / "meshes" / f"{name}.stl", tri)
    for body in tree.iter("body"):
        inertial = body.find("inertial")
        if inertial is None:
            continue
        # Integrals of density x (1, x, x x^T) over the body, in its own axes.
        m = float(inertial.get("mass", "0"))
        c = np.array([float(v) for v in inertial.get("pos", "").split()])
        xx, yy, zz, xy, xz, yz = (float(v) for v in inertial.get("fullinertia", "").split())
        inertia = np.array([[xx, xy, xz], [xy, yy, yz], [xz, yz, zz]])
        first, second = m * c, (np.trace(inertia) / 2) * np.eye(3) - inertia + m * np.outer(c, c)
        for geom in body.findall("geom"):
            name = geom.get("mesh", "")
            if name not in new:
                continue
            r, p = (
                rotation(geom.get("quat", "")),
                np.array([float(v) for v in geom.get("pos", "").split()]),
            )
            for tri, sign in ((read_stl(robot / "meshes" / f"{name}.stl"), -1), (new[name], 1)):
                v, f, s = moments((tri * 1e-3) @ r.T + p)
                m, first, second = (
                    m + sign * DENSITY * v,
                    first + sign * DENSITY * f,
                    second + sign * DENSITY * s,
                )
        c = first / m
        second = second - m * np.outer(c, c)
        inertia = np.trace(second) * np.eye(3) - second
        inertial.set("mass", f"{m:.12g}")
        inertial.set("pos", " ".join(f"{v:.12g}" for v in c))
        order = ((0, 0), (1, 1), (2, 2), (0, 1), (0, 2), (1, 2))
        inertial.set("fullinertia", " ".join(f"{inertia[i]:.10g}" for i in order))
    tree.write(out / "robot.xml")
    total = [sum(x[k] for x in masses.values()) for k in (0, 1)]
    print(json.dumps({"grams_before_after": masses, "total": total}, indent=1))


if __name__ == "__main__":
    main(
        *(Path(a) for a in sys.argv[1:4]),
        same={a.partition("=")[0]: a.partition("=")[2] for a in sys.argv[4:]},
    )
