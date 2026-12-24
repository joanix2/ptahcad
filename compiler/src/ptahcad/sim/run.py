"""Load a generated MJCF in MuJoCo and check it against the System IR (ADR-008).

Three checks, all executed, none assumed:

1. poses: for every pose of the grid (rest, then each joint at each limit),
   MuJoCo's forward kinematics must give the same body frames as the IR;
2. mass: MuJoCo's total mass must equal the mass computed from the solids;
3. dynamics: a short simulation with every actuator holding 0 must stay finite.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ptahcad import diagnostics as diag
from ptahcad.diagnostics import Diagnostic
from ptahcad.ir.model import SystemModel
from ptahcad.ir.quantity import Quantity
from ptahcad.sim.mjcf import MjcfModel

POSE_TOLERANCE = 1e-6  # m, and on rotation matrix entries
MASS_TOLERANCE = 1e-9  # relative


@dataclass(frozen=True, slots=True)
class RunReport:
    poses: tuple[dict[str, Any], ...]
    mass: dict[str, float]
    dynamics: dict[str, Any] | None

    def to_json(self) -> dict[str, Any]:
        return {"poses": list(self.poses), "mass": self.mass, "dynamics": self.dynamics}


def _mujoco() -> Any:
    import mujoco  # noqa: PLC0415 - optional dependency (sim extra)

    return mujoco


def available() -> bool:
    try:
        _mujoco()
    except ImportError:  # pragma: no cover - installed with the sim extra
        return False
    return True


def run(
    path: Path,
    mjcf: MjcfModel,
    model: SystemModel,
    poses: list[dict[str, Quantity]],
    steps: int,
) -> tuple[RunReport | None, list[Diagnostic]]:
    mujoco = _mujoco()
    try:
        m = mujoco.MjModel.from_xml_path(str(path))
    except ValueError as exc:
        return None, [diag.error("E_SIM_LOAD_FAILED", f"{path.name}: {exc}")]
    d = mujoco.MjData(m)
    problems: list[Diagnostic] = []

    checked: list[dict[str, Any]] = []
    for pose in poses:
        mujoco.mj_resetData(m, d)
        coordinates = model.coordinates({k: float(v.si) for k, v in pose.items()})
        for name, value in coordinates.items():
            d.qpos[m.joint(name).qposadr[0]] = value
        mujoco.mj_kinematics(m, d)
        expected = model.pose(pose).placements
        worst = 0.0
        for body_id in mjcf.bodies:
            want = expected[mjcf.first_member[body_id]]
            b = m.body(body_id).id
            got_pos = d.xpos[b]
            got_rot = d.xmat[b].reshape(3, 3)
            worst = max(
                worst,
                *(abs(got_pos[k] - want.translation[k]) for k in range(3)),
                *(abs(got_rot[i][j] - want.rotation[i][j]) for i in range(3) for j in range(3)),
            )
        shown = {k: str(v) for k, v in pose.items()} or {"rest": "all joints at 0"}
        checked.append({"pose": shown, "max_error": float(f"{worst:.3g}")})
        if worst > POSE_TOLERANCE:
            problems.append(
                diag.error(
                    "E_SIM_POSE_MISMATCH",
                    f"MuJoCo and the System IR disagree by {worst:.3g} at "
                    + ", ".join(f"{k} = {v}" for k, v in shown.items()),
                )
            )

    total = float(sum(m.body_mass))
    if abs(total - mjcf.mass) > MASS_TOLERANCE * max(mjcf.mass, 1e-12):
        problems.append(
            diag.error(
                "E_SIM_MASS_MISMATCH",
                f"MuJoCo total mass {total:.9g} kg, computed {mjcf.mass:.9g} kg",
            )
        )
    mass = {"computed_kg": round(mjcf.mass, 12), "mujoco_kg": round(total, 12)}

    mujoco.mj_resetData(m, d)
    d.ctrl[:] = 0.0
    deviation = dict.fromkeys((j.name for j in mjcf.joints), 0.0)
    contacts = 0
    stable = True
    for _ in range(steps):
        mujoco.mj_step(m, d)
        contacts = max(contacts, int(d.ncon))
        if not all(math.isfinite(v) for v in d.qpos):
            stable = False
            break
        for name in deviation:
            deviation[name] = max(deviation[name], abs(float(d.qpos[m.joint(name).qposadr[0]])))
    if not stable:
        problems.append(
            diag.error("E_SIM_UNSTABLE", f"{path.name}: non-finite state after {d.time:.4f} s")
        )
    dynamics = {
        "steps": steps,
        "duration_s": round(steps * float(m.opt.timestep), 9),
        "stable": stable,
        "actuated": [j.name for j in mjcf.joints if j.actuated],
        "passive": [j.name for j in mjcf.joints if not j.actuated],
        "max_abs_coordinate": {k: float(f"{v:.6g}") for k, v in sorted(deviation.items())},
        "final_coordinate": {
            j.name: float(f"{d.qpos[m.joint(j.name).qposadr[0]]:.6g}") for j in mjcf.joints
        },
        "max_contacts": contacts,
    }
    return RunReport(tuple(checked), mass, dynamics), problems
