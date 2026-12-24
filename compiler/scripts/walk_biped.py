"""First walk of examples/mini_bipede.ptah in MuJoCo: a parametric gait, tuned by evolution.

    ptahcad sim examples/mini_bipede.ptah --out build/walk
    python scripts/walk_biped.py build/walk/robot.xml --train 60 --out build/walk

The exported model is freed from the world, put on a floor and given the servo
model of the STS3215 measured by the Open Duck Mini project (apirrone/
Open_Duck_Playground: kp, damping, friction, armature), limited to the stall
torque of the datasheet. The gait is a foot trajectory followed by inverse
kinematics, with a small feedback from the trunk's tilt (an IMU). It is not a
learned policy: it says whether the robot *can* walk with these servos, and which
torques and power that takes.
"""

from __future__ import annotations

import argparse
import json
import math
import multiprocessing as mp
import time
from dataclasses import dataclass
from pathlib import Path

import mujoco
import numpy as np


@dataclass(frozen=True)
class Servo:
    """A position servo; the defaults are the 12 V STS3215 on a 3S battery (11.1 V)."""

    stall: float = 2.722  # N m, datasheet at 12 V, times 11.1 / 12 like the next two
    no_load: float = 4.363  # rad/s
    i_stall: float = 2.4975  # A
    volts: float = 11.1
    # Measured by Open Duck Mini on the 7.4 V STS3215 (1.912 N m), scaled to the torque.
    kp_per_nm: float = 13.37 / 1.912  # per rad
    friction_share: float = 0.068 / 1.912
    armature_per_nm: float = 0.027 / 1.912  # s2
    i_idle: float = 0.01  # A, electronics only: the friction is simulated

    @property
    def damping(self) -> float:
        """The back EMF takes `stall` off the drive at `no_load`: with it as joint
        damping, the drive limited to `stall` follows the torque/speed line."""
        return self.stall / self.no_load


SERVO = Servo()
CONTROL = 0.02  # s, the servo bus is written at 50 Hz
NAMES = (
    "rate",
    "sway",
    "lift",
    "stride",
    "bend",
    "lean",
    "duty",
    "shift",
    "k_pitch",
    "k_roll",
    "d_pitch",
    "d_roll",
)
# Hz, rad, m, m, rad, m, -, rad, -, -, s, s
LOW = np.array([0.5, 0.02, 0.008, 0.02, 0.35, -0.03, 0.05, -1.0, 0.0, 0.0, 0.0, 0.0])
HIGH = np.array([2.2, 0.139, 0.04, 0.12, 1.10, 0.03, 0.45, 1.0, 1.0, 1.0, 0.15, 0.15])


def robot(xml: Path, extra: float = 0.03, servo: Servo = SERVO) -> mujoco.MjSpec:
    """The exported assembly with real servos and the mass of its wires; no contacts."""
    spec = mujoco.MjSpec.from_file(str(xml))
    for g in spec.geoms:
        g.contype = g.conaffinity = 0
        printed = not g.name.startswith(("motor", "computer", "camera", "pack", "power_board"))
        g.rgba = (0.93, 0.55, 0.16, 1) if printed else (0.18, 0.2, 0.24, 1)
        if g.name in {"computer", "camera", "power_board"}:
            g.rgba = (0.16, 0.45, 0.3, 1)
        if g.name == "pack":
            g.rgba = (1.0, 0.8, 0.1, 1)
    for j in spec.joints:
        j.damping, j.frictionloss, j.armature = (
            [servo.damping, 0, 0],
            servo.friction_share * servo.stall,
            servo.armature_per_nm * servo.stall,
        )
    for a in spec.actuators:
        kp = servo.kp_per_nm * servo.stall
        a.gainprm[0], a.biasprm[1], a.biasprm[2] = kp, -kp, 0.0
        a.forcelimited, a.forcerange = True, [-servo.stall, servo.stall]
    # Wires and screws: a lump in the trunk, as in robots.sizing.
    lump = spec.worldbody.first_body().add_body(name="extras", pos=[0, 0.015, 0.03])
    lump.mass, lump.inertia, lump.ipos, lump.explicitinertial = extra, [1e-5] * 3, [0, 0, 0], True
    return spec


def build(
    xml: Path, friction: float = 0.8, extra: float = 0.03, servo: Servo = SERVO
) -> mujoco.MjModel:
    """The robot, free, on a floor."""
    spec = robot(xml, extra, servo)
    root = spec.worldbody.first_body()
    root.add_freejoint(name="free")
    spec.option.timestep = 0.002
    scene(spec)
    floor = spec.geom("floor")
    floor.friction = [friction, 0.005, 0.0001]
    spec.add_sensor(
        name="gyro",
        type=mujoco.mjtSensor.mjSENS_FRAMEANGVEL,
        objtype=mujoco.mjtObj.mjOBJ_XBODY,
        objname=root.name,
    )
    for g in spec.geoms:
        if g.name in {"foot_l", "foot_r"}:
            g.contype = g.conaffinity = 1
            g.friction = [friction, 0.005, 0.0001]
    floor.contype = floor.conaffinity = 1
    return spec.compile()


def scene(spec: mujoco.MjSpec) -> None:
    """A floor, light and sky."""
    spec.visual.global_.offwidth, spec.visual.global_.offheight = 1280, 960
    spec.worldbody.add_light(pos=[0.5, -1, 2], dir=[-0.2, 0.4, -1], diffuse=[0.7] * 3)
    tex = spec.add_texture(
        name="grid",
        type=mujoco.mjtTexture.mjTEXTURE_2D,
        builtin=mujoco.mjtBuiltin.mjBUILTIN_CHECKER,
        width=256,
        height=256,
        rgb1=[0.86, 0.88, 0.9],
        rgb2=[0.78, 0.8, 0.84],
    )
    spec.add_texture(
        name="sky",
        type=mujoco.mjtTexture.mjTEXTURE_SKYBOX,
        builtin=mujoco.mjtBuiltin.mjBUILTIN_GRADIENT,
        width=64,
        height=384,
        rgb1=[0.93, 0.95, 0.97],
        rgb2=[0.72, 0.78, 0.85],
    )
    spec.visual.headlight.ambient = [0.45] * 3
    mat = spec.add_material(name="grid", texrepeat=[10, 10], texuniform=True)
    mat.textures[mujoco.mjtTextureRole.mjTEXROLE_RGB] = tex.name
    spec.worldbody.add_geom(
        name="floor", type=mujoco.mjtGeom.mjGEOM_PLANE, size=[0, 0, 0.05], material="grid"
    )


class Robot:
    def __init__(self, model: mujoco.MjModel) -> None:
        self.m, self.d = model, mujoco.MjData(model)
        d = self.d
        mujoco.mj_resetData(model, d)
        mujoco.mj_kinematics(model, d)
        self.act = {model.actuator(i).name.split(":")[1]: i for i in range(model.nu)}
        self.qadr = np.array([model.joint(n).qposadr[0] for n in self.act])
        at = {n: d.xanchor[model.joint(n).id].copy() for n in self.act}
        self.thigh = at["hip_pitch_l"][2] - at["knee_l"][2]
        self.shin = at["knee_l"][2] - at["ankle_pitch_l"][2]
        self.root = model.joint("free").qposadr[0]
        self.vert = {}
        for side in "lr":
            g = model.geom(f"foot_{side}").id
            mesh = model.geom_dataid[g]
            a, n = model.mesh_vertadr[mesh], model.mesh_vertnum[mesh]
            self.vert[side] = (g, model.mesh_vert[a : a + n])

    def lowest(self) -> float:
        z = [
            (self.d.geom_xpos[g][2] + (v @ self.d.geom_xmat[g].reshape(3, 3).T)[:, 2]).min()
            for g, v in self.vert.values()
        ]
        return float(min(z))

    def leg(self, y: float, z: float) -> tuple[float, float, float]:
        """Left leg angles putting the ankle at (y, -z) from the hip, sole level."""
        r = min(math.hypot(y, z), 0.999 * (self.thigh + self.shin))
        c = (self.thigh**2 + self.shin**2 - r * r) / (2 * self.thigh * self.shin)
        knee = math.pi - math.acos(max(-1.0, min(1.0, c)))
        c = (self.thigh**2 + r * r - self.shin**2) / (2 * self.thigh * r)
        hip = math.atan2(y, z) - math.acos(max(-1.0, min(1.0, c)))
        return hip, knee, -(hip + knee)

    def targets(
        self, p: np.ndarray, phase: float, ramp: float, tilt: np.ndarray, rate: np.ndarray
    ) -> np.ndarray:
        g = dict(zip(NAMES, p, strict=True))
        height = (self.thigh + self.shin) * math.cos(g["bend"] / 2)
        pitch = g["k_pitch"] * tilt[0] + g["d_pitch"] * rate[0]
        roll = g["k_roll"] * tilt[1] + g["d_roll"] * rate[1]
        sway = -ramp * g["sway"] * math.sin(phase + g["shift"])  # + : trunk to the right
        q = np.zeros(self.m.nu)
        for side, off in (("l", math.pi), ("r", 0.0)):
            # In the air for (1 - duty) of its half cycle, on the ground otherwise.
            u = ((phase + off) / (2 * math.pi)) % 1.0
            air = 0.5 * (1 - g["duty"])
            start = 0.25 - air / 2
            if start <= u < start + air:
                s = (u - start) / air
                fwd, up = -math.cos(math.pi * s), math.sin(math.pi * s) ** 2
            else:
                s = ((u - start - air) % 1.0) / (1 - air)
                fwd, up = 1 - 2 * s, 0.0
            y = g["lean"] - ramp * fwd * g["stride"] / 2
            hip, knee, ankle = self.leg(y, height - ramp * up * g["lift"])
            sign = 1 if side == "l" else -1
            q[self.act[f"hip_pitch_{side}"]] = sign * hip
            q[self.act[f"knee_{side}"]] = sign * knee
            q[self.act[f"ankle_pitch_{side}"]] = sign * (ankle + pitch)
            q[self.act[f"hip_roll_{side}"]] = sway
            q[self.act[f"ankle_roll_{side}"]] = -sway + roll
            q[self.act[f"shoulder_{side}"]] = sign * 0.3 * fwd * ramp * -1
            q[self.act[f"elbow_{side}"]] = -sign * 0.5
        if "pan" in self.act:
            q[self.act["pan"]] = ramp * math.radians(45) * math.sin(phase / 8)  # looks around
        return q

    def tilt(self) -> tuple[np.ndarray, np.ndarray]:
        """Pitch (+ forward) and roll (+ to the left) of the trunk, and their rates."""
        w, x, y, z = self.d.qpos[self.root + 3 : self.root + 7]
        up = np.array([2 * (x * z + w * y), 2 * (y * z - w * x), 1 - 2 * (x * x + y * y)])
        gyro = self.d.sensor("gyro").data
        return np.array([-up[1], up[0]]), np.array([gyro[0], gyro[1]])


def walk(
    model: mujoco.MjModel,
    p: np.ndarray,
    seconds: float = 8.0,
    *,
    frames: list | None = None,
    renderer=None,
    fps: int = 25,
    push: float = 0.0,
    seed: int = 0,
    servo: Servo = SERVO,
) -> dict:
    r = Robot(model)
    m, d = r.m, r.d
    rng = np.random.default_rng(seed)
    p = np.clip(p, LOW, HIGH)
    zero = np.zeros(2)
    d.qpos[r.qadr] = r.targets(p, 0.0, 0.0, zero, zero)
    mujoco.mj_kinematics(m, d)
    d.qpos[r.root + 2] -= r.lowest() - 0.0005
    d.ctrl[:] = d.qpos[r.qadr]
    top = d.qpos[r.root + 2]
    per = round(CONTROL / m.opt.timestep)
    n = round(seconds / CONTROL)
    tau, power, speed = (np.zeros((n, m.nu)) for _ in range(3))
    vadr = np.array([m.joint(a).dofadr[0] for a in r.act])
    root = m.body("body:pelvis").id
    alive, y0 = seconds, 0.0
    for k in range(n):
        t = k * CONTROL
        ramp = min(1.0, max(0.0, (t - 0.4) / 1.0))
        tilt, rate = r.tilt()
        d.ctrl[:] = r.targets(p, 2 * math.pi * p[0] * max(0.0, t - 0.4), ramp, tilt, rate)
        d.xfrc_applied[root, :2] = rng.normal(0, push, 2) if push else 0
        for _ in range(per):
            mujoco.mj_step(m, d)
        if k == n // 5:
            y0 = float(d.qpos[r.root + 1])
        speed[k] = d.qvel[vadr]
        tau[k] = d.actuator_force - servo.damping * speed[k]
        # Chopper: the battery gives the motor's current during the duty cycle only.
        power[k] = (
            servo.volts * servo.i_stall * np.maximum(0, d.actuator_force * tau[k]) / servo.stall**2
        )
        up = 1 - 2 * (d.qpos[r.root + 4] ** 2 + d.qpos[r.root + 5] ** 2)
        if frames is not None and k % round(1 / CONTROL / fps) == 0:
            camera = mujoco.MjvCamera()
            camera.lookat[:] = [0, d.qpos[r.root + 1], top * 0.72]
            camera.distance, camera.azimuth, camera.elevation = 0.95, 50, -10
            renderer.update_scene(d, camera)
            frames.append(renderer.render())
        if up < 0.6 or d.qpos[r.root + 2] < 0.6 * top:
            alive = t
            tau, power, speed = tau[: k + 1], power[: k + 1], speed[: k + 1]
            break
    w, x, y, z = d.qpos[r.root + 3 : r.root + 7]
    yaw = math.atan2(2 * (w * z + x * y), 1 - 2 * (y * y + z * z))
    idle = servo.volts * servo.i_idle * m.nu
    load, watts = np.abs(tau[len(tau) // 5 :]), power[len(tau) // 5 :].sum(1)
    return {
        "alive": alive,
        "forward": -float(d.qpos[r.root + 1]),
        "side": float(d.qpos[r.root]),
        "yaw": yaw,
        "speed": (y0 - float(d.qpos[r.root + 1])) / (0.8 * seconds),
        "peak": dict(zip(r.act, load.max(0).round(3).tolist(), strict=True)),
        "p95": dict(zip(r.act, np.percentile(load, 95, axis=0).round(3).tolist(), strict=True)),
        "mean": dict(zip(r.act, load.mean(0).round(3).tolist(), strict=True)),
        "rms": dict(zip(r.act, np.sqrt((load**2).mean(0)).round(3).tolist(), strict=True)),
        "over": float(np.maximum(0, load / servo.stall - 0.6).max(0).sum()),
        "used": float(load.max() / servo.stall),
        "servo_power": float(watts.mean() + idle),
        "peak_power": float(watts.max() + idle),
        "max_speed": float(np.abs(speed[len(speed) // 5 :]).max()),
    }


def score(res: dict, seconds: float, target: float) -> float:
    """Reach the target speed, straight, with the least peak torque and power."""
    if res["alive"] < seconds:
        return -4.0 + res["alive"] / seconds + 0.3 * min(res["forward"], 0.2)
    late = max(0.0, 1 - res["speed"] / target)
    return (
        -2 * late
        - 0.5 * abs(res["side"])
        - 0.3 * abs(res["yaw"])
        - 0.005 * res["servo_power"]
        - res["used"]
    )


_MODELS: list = []


def _init(xml: str, servo: Servo) -> None:
    path = Path(xml)
    _MODELS[:] = [
        build(path, servo=servo),
        build(path, 0.5, servo=servo),
        build(path, 1.1, 0.1, servo=servo),
    ]


def _eval(job: tuple[np.ndarray, float, float, Servo]) -> float:
    p, seconds, target, servo = job
    # A clean floor, a slippery one and a sticky one with a heavier trunk, both with random pushes.
    s = [
        score(walk(m, p, seconds, push=push, seed=k, servo=servo), seconds, target)
        for k, (m, push) in enumerate(zip(_MODELS, (0.0, 1.0, 1.0), strict=True))
    ]
    return 0.5 * min(s) + 0.5 * sum(s) / len(s)


def train(
    xml: Path,
    budget: float,
    *,
    workers: int,
    seed: int,
    start: np.ndarray | None,
    target: float,
    servo: Servo = SERVO,
) -> tuple[np.ndarray, float, int]:
    """CMA-ES in the unit box."""
    rng = np.random.default_rng(seed)
    n = len(LOW)
    lam, mu = 24, 12
    w = np.log(mu + 0.5) - np.log(np.arange(1, mu + 1))
    w /= w.sum()
    mueff = 1 / (w**2).sum()
    cc, cs = 4 / (n + 4), (mueff + 2) / (n + mueff + 5)
    c1 = 2 / ((n + 1.3) ** 2 + mueff)
    cmu = min(1 - c1, 2 * (mueff - 2 + 1 / mueff) / ((n + 2) ** 2 + mueff))
    damps = 1 + cs
    chi = math.sqrt(n) * (1 - 1 / (4 * n) + 1 / (21 * n * n))
    guess = (
        np.array([1.2, 0.09, 0.018, 0.035, 0.7, 0.0, 0.2, 0.0, 0.2, 0.2, 0.02, 0.02])
        if start is None
        else start
    )
    mean, sigma, c = (guess - LOW) / (HIGH - LOW), 0.18, np.eye(n)
    pc, ps = np.zeros(n), np.zeros(n)
    best, best_f, count, t0 = guess, -math.inf, 0, time.time()
    with mp.get_context("fork").Pool(workers, _init, (str(xml), servo)) as pool:
        while time.time() - t0 < budget:
            vals, b = np.linalg.eigh(c)
            root = np.sqrt(np.maximum(vals, 1e-12))
            z = rng.normal(size=(lam, n))
            x = np.clip(mean + sigma * (z * root) @ b.T, 0, 1)
            f = np.array(
                pool.map(
                    _eval, [(LOW + v * (HIGH - LOW), 6.0, target, servo) for v in x], chunksize=2
                )
            )
            count += lam
            order = np.argsort(-f)
            if f[order[0]] > best_f:
                best, best_f = LOW + x[order[0]] * (HIGH - LOW), float(f[order[0]])
            old, mean = mean, w @ x[order[:mu]]
            y = (mean - old) / sigma
            ps = (1 - cs) * ps + math.sqrt(cs * (2 - cs) * mueff) * (b @ ((b.T @ y) / root))
            h = (
                np.linalg.norm(ps) / math.sqrt(1 - (1 - cs) ** (2 * count / lam))
                < (1.4 + 2 / (n + 1)) * chi
            )
            pc = (1 - cc) * pc + h * math.sqrt(cc * (2 - cc) * mueff) * y
            steps = (x[order[:mu]] - old) / sigma
            c = (1 - c1 - cmu) * c + c1 * np.outer(pc, pc) + cmu * (steps.T * w) @ steps
            sigma *= math.exp((cs / damps) * (np.linalg.norm(ps) / chi - 1))
            sigma = min(sigma, 0.4)
    return best, best_f, count


def main() -> None:
    a = argparse.ArgumentParser(description=__doc__)
    a.add_argument("xml", type=Path)
    a.add_argument("--train", type=float, default=0, help="seconds of search (0: use --gait)")
    a.add_argument("--speed", type=float, default=0.08, help="walking speed to reach, m/s")
    a.add_argument("--workers", type=int, default=mp.cpu_count())
    a.add_argument("--seed", type=int, default=0)
    a.add_argument("--gait", type=Path, help="gait.json to start from")
    a.add_argument("--out", type=Path, default=Path("build/walk"))
    a.add_argument("--video", type=float, default=0, help="seconds of video")
    a.add_argument(
        "--servo",
        type=float,
        nargs=4,
        metavar=("STALL_NM", "NO_LOAD_RAD_S", "STALL_A", "VOLTS"),
        default=[SERVO.stall, SERVO.no_load, SERVO.i_stall, SERVO.volts],
        help="default: STS3215 of 12 V at 11.1 V",
    )
    args = a.parse_args()
    servo = Servo(*args.servo)
    start = None
    if args.gait:
        start = np.array([json.loads(args.gait.read_text())["gait"][k] for k in NAMES])
    gait, f, count = (start, math.nan, 0)
    if args.train:
        gait, f, count = train(
            args.xml,
            args.train,
            workers=args.workers,
            seed=args.seed,
            start=start,
            target=args.speed,
            servo=servo,
        )
    model = build(args.xml, servo=servo)
    res = walk(model, gait, 10.0, servo=servo)
    args.out.mkdir(parents=True, exist_ok=True)
    out = {
        "gait": dict(zip(NAMES, map(float, gait), strict=True)),
        "score": f,
        "evaluations": count,
        "walk_10s": res,
    }
    (args.out / "gait.json").write_text(json.dumps(out, indent=2))
    print(json.dumps(out, indent=1))
    if args.video:
        import imageio.v2 as imageio  # noqa: PLC0415 - only the video needs it

        renderer = mujoco.Renderer(model, 720, 960)
        frames: list = []
        walk(model, gait, args.video, frames=frames, renderer=renderer, servo=servo)
        imageio.imwrite(args.out / "marche.png", frames[len(frames) // 2])
        np.save(args.out / "frames.npy", np.array(frames))


if __name__ == "__main__":
    main()
