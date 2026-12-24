"""Do the meshes of a robot overlap, at rest, at each joint limit and along a walk?

    python scripts/check_shapes.py build/shaped [gait.json]

Exact mesh booleans (manifold3d) of every pair of meshes whose boxes meet.
Pairs that the CAD parts already have in contact (a servo on its seat) only count
above 1 mm3.
"""

from __future__ import annotations

import json
import math
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

import manifold3d as m3
import mujoco
import numpy as np
import walk_biped
from shape_robot import read_stl, rotation


def solid(tri: np.ndarray) -> m3.Manifold:
    points, index = np.unique(np.round(tri.reshape(-1, 3), 4), axis=0, return_inverse=True)
    faces = index.reshape(-1, 3)
    faces = faces[
        (faces[:, 0] != faces[:, 1]) & (faces[:, 1] != faces[:, 2]) & (faces[:, 0] != faces[:, 2])
    ]
    return m3.Manifold(m3.Mesh(points.astype(np.float32), faces.astype(np.uint32)))


def main(robot: Path, gait: Path | None) -> int:
    tree = ET.parse(robot / "robot.xml")
    solids = {f.stem: solid(read_stl(f)) for f in (robot / "meshes").glob("*.stl")}
    for name, s in solids.items():
        if s.status() != m3.Error.NoError:
            print(f"{name}: not a closed mesh ({s.status()})")
    geoms = [
        (
            g.get("name", ""),
            g.get("mesh", ""),
            b.get("name", ""),
            rotation(g.get("quat", "")),
            1e3 * np.array([float(v) for v in g.get("pos", "").split()]),
        )
        for b in tree.iter("body")
        for g in b.findall("geom")
        if g.get("mesh") in solids
    ]
    model = mujoco.MjModel.from_xml_path(str(robot / "robot.xml"))
    data = mujoco.MjData(model)
    poses: list[tuple[str, dict[str, float]]] = [("rest", {})]
    for j in range(model.njnt):
        name = model.joint(j).name
        poses += [
            (f"{name} = {math.degrees(v):.0f} deg", {name: v}) for v in model.jnt_range[j] if v
        ]
    if gait is not None:
        gaits = json.loads(gait.read_text())["gait"]
        walker = walk_biped.Robot(walk_biped.build(robot / "robot.xml"))
        p = np.array([gaits[k] for k in walk_biped.NAMES])
        for k in range(12):
            q = walker.targets(p, 2 * math.pi * k / 12, 1.0, np.zeros(2), np.zeros(2))
            poses.append(
                (
                    f"walk {k}/12",
                    {n: float(np.clip(q[i], *model.joint(n).range)) for n, i in walker.act.items()},
                )
            )
    seen: dict[tuple[str, str], tuple[float, str]] = {}
    for label, pose in poses:
        data.qpos[:] = 0
        for name, value in pose.items():
            data.qpos[model.joint(name).qposadr[0]] = value
        mujoco.mj_kinematics(model, data)
        placed = []
        for name, mesh, body, r, p in geoms:
            b = model.body(body).id
            big = data.xmat[b].reshape(3, 3)
            t = np.c_[big @ r, big @ p + 1e3 * data.xpos[b]]
            s = solids[mesh].transform(t)
            placed.append((name, body, s, np.array(s.bounding_box())))
        for i, (a, ba, sa, box_a) in enumerate(placed):
            for c, bc, sc, box_c in placed[i + 1 :]:
                if (
                    (ba == bc and label != "rest")
                    or np.any(box_a[3:] < box_c[:3])
                    or np.any(box_c[3:] < box_a[:3])
                ):
                    continue
                volume = (sa ^ sc).volume()
                if volume > max(1.0, seen.get((a, c), (0.0, ""))[0]):
                    seen[(a, c)] = (volume, label)
    for (a, c), (volume, label) in sorted(seen.items(), key=lambda x: -x[1][0]):
        print(f"{a} x {c}: {volume:.1f} mm3 at {label}")
    print(f"{len(poses)} poses, {len(geoms)} meshes, {len(seen)} overlapping pairs")
    return 1 if seen else 0


if __name__ == "__main__":
    sys.exit(main(Path(sys.argv[1]), Path(sys.argv[2]) if len(sys.argv) > 2 else None))
