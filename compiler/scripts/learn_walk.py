"""Learn to walk on a GPU, starting from the gait of walk_biped.py.

    python scripts/learn_walk.py train build/walk/robot.xml build/walk/gait.json --out build/learn
    python scripts/learn_walk.py test  build/walk/robot.xml build/walk/gait.json --out build/learn

It needs `mjlab` (MuJoCo Warp and PPO), which the compiler does not depend on; an NVIDIA
GPU trains 4096 robots at once, a CPU is enough for `test` and for a trial with `--envs 64`.

The policy does not start from nothing. The joints follow the tuned gait, with a stride set by
the speed asked for, and the network adds a correction to it. A network that answers zero
therefore walks as well as the gait. What it sees exists on the real robot: gyroscope, direction
of gravity, joint positions and speeds, its last answer, the speed asked for and the phase of the
gait. The neck is not its own: it turns at random during the training, as when the camera looks
around.

With `--scratch` the robot only knows how to stand: the network moves the joints around that
posture, falls, and is rewarded for resembling the gait, which it never receives. The policies
saved in `steps/` from the first iteration on show the progress (scripts/film_learning.py).

`test` replays the policy in plain MuJoCo, one robot at a time and with finer steps, on floors,
pushes, masses and batteries that it did not choose, next to the gait alone.
"""

from __future__ import annotations

import argparse
import json
import math
import shutil
import time
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

import mujoco
import numpy as np
import torch
import walk_biped as wb

DT = wb.CONTROL  # s, one decision
SCALE = 0.25  # rad of correction for an output of 1
TOP_SPEED, TOP_TURN = 0.16, 0.25  # m/s, rad/s
FEET = ("sole_l", "sole_r")


def trunk(xml: Path, servo: wb.Servo = wb.SERVO, extra: float = 0.03) -> mujoco.MjSpec:
    """The robot under a free body whose x axis points forward (forward is -Y in the CAD)."""
    robot = wb.robot(xml, extra, servo)
    model = robot.compile()
    data = mujoco.MjData(model)
    mujoco.mj_kinematics(model, data)
    for side in "lr":  # contacts: the rectangle of the sole instead of the mesh of the foot
        g = model.geom(f"foot_{side}")
        mesh = model.geom_dataid[g.id]
        first = model.mesh_vertadr[mesh]
        v = model.mesh_vert[first : first + model.mesh_vertnum[mesh]]
        v = v @ data.geom_xmat[g.id].reshape(3, 3).T + data.geom_xpos[g.id]
        flat = v[v[:, 2] < v[:, 2].min() + 5e-4]
        lo, hi = flat.min(0), flat.max(0)
        body = int(g.bodyid[0])
        r = data.xmat[body].reshape(3, 3)
        centre = np.array([*(lo + hi)[:2] / 2, lo[2] + 0.002])
        size = np.abs(r.T @ np.array([*(hi - lo)[:2] / 2, 0.002]))
        sole = robot.body(model.body(body).name).add_geom(
            name=f"sole_{side}",
            type=mujoco.mjtGeom.mjGEOM_BOX,
            pos=r.T @ (centre - data.xpos[body]),
            size=size,
        )
        sole.contype, sole.conaffinity, sole.condim, sole.mass, sole.group = 1, 1, 3, 0, 3
        sole.friction = [0.8, 0.005, 0.0001]
    top = mujoco.MjSpec()
    top.option.timestep, top.option.integrator = robot.option.timestep, robot.option.integrator
    body = top.worldbody.add_body(name="trunk")
    body.add_freejoint(name="free")
    # A free body needs a mass of its own: a tenth of a gram.
    body.mass, body.inertia, body.explicitinertial = 1e-4, [1e-7] * 3, True
    body.add_site(name="imu")
    turned = body.add_frame(quat=[math.sqrt(0.5), 0, 0, math.sqrt(0.5)])
    turned.attach_body(robot.worldbody.first_body(), "", "")
    return top


class Gait:
    """The gait of walk_biped.py for many robots at once, with a speed asked for."""

    def __init__(self, xml: Path, gait: dict[str, Any], n: int, device: str = "cpu") -> None:
        reference = wb.Robot(wb.build(xml))
        self.thigh, self.shin = float(reference.thigh), float(reference.shin)
        m = reference.m
        mujoco.mj_kinematics(m, reference.d)
        hips = reference.d.xanchor[[m.joint(f"hip_pitch_{s}").id for s in "lr"]]
        self.track = float(abs(hips[0][0] - hips[1][0]))
        self.g = {k: float(v) for k, v in gait["gait"].items()}
        self.speed = float(gait["walk_10s"]["speed"])
        self.names = [k for k in reference.act if k != "pan"]
        self.phase = torch.zeros(n, device=device)
        self.ramp = torch.zeros(n, device=device)

    def leg(self, y: torch.Tensor, z: torch.Tensor) -> tuple[torch.Tensor, ...]:
        a, b = self.thigh, self.shin
        r = torch.hypot(y, z).clamp(max=0.999 * (a + b))
        knee = math.pi - torch.acos(((a * a + b * b - r * r) / (2 * a * b)).clamp(-1, 1))
        hip = torch.atan2(y, z) - torch.acos(((a * a + r * r - b * b) / (2 * a * r)).clamp(-1, 1))
        return hip, knee, -(hip + knee)

    def advance(self, command: torch.Tensor) -> None:
        moving = (command.abs().sum(1) > 0.01).float()
        self.ramp = (self.ramp + (moving - self.ramp).clamp(-DT, DT)).clamp(0, 1)
        phase = (self.phase + 2 * math.pi * self.g["rate"] * DT) % (2 * math.pi)
        self.phase = torch.where(self.ramp > 0, phase, torch.zeros_like(phase))

    def targets(
        self, command: torch.Tensor, gravity: torch.Tensor, gyro: torch.Tensor
    ) -> torch.Tensor:
        """Joint angles (n, 14), from (vx, vy, turn), the gravity and the gyro in trunk axes."""
        g, ramp = self.g, self.ramp
        height = (self.thigh + self.shin) * math.cos(g["bend"] / 2)
        pitch = g["k_pitch"] * gravity[:, 0] + g["d_pitch"] * gyro[:, 1]
        roll = g["k_roll"] * gravity[:, 1] - g["d_roll"] * gyro[:, 0]
        sway = -ramp * g["sway"] * torch.sin(self.phase + g["shift"])
        q: dict[str, torch.Tensor] = {}
        for side, off, sign in (("l", 0.5, 1), ("r", 0.0, -1)):
            u = (self.phase / (2 * math.pi) + off) % 1.0
            air = 0.5 * (1 - g["duty"])
            start = 0.25 - air / 2
            s = (u - start) / air
            t = ((u - start - air) % 1.0) / (1 - air)
            flying = (u >= start) & (u < start + air)
            fwd = torch.where(flying, -torch.cos(math.pi * s), 1 - 2 * t)
            up = torch.where(flying, torch.sin(math.pi * s) ** 2, torch.zeros_like(s))
            speed = command[:, 0] - sign * command[:, 2] * self.track / 2
            stride = (g["stride"] * speed / self.speed).clamp(-0.13, 0.13)
            y = g["lean"] - ramp * fwd * stride / 2
            hip, knee, ankle = self.leg(y, height - ramp * up * g["lift"])
            q[f"hip_pitch_{side}"] = sign * hip
            q[f"knee_{side}"] = sign * knee
            q[f"ankle_pitch_{side}"] = sign * (ankle + pitch)
            q[f"hip_roll_{side}"] = sway
            q[f"ankle_roll_{side}"] = -sway + roll
            q[f"shoulder_{side}"] = -sign * 0.3 * fwd * ramp
            q[f"elbow_{side}"] = torch.full_like(ramp, -sign * 0.5)
        return torch.stack([q[k] for k in self.names], dim=1)

    def clock(self) -> torch.Tensor:
        """What the policy knows of the phase."""
        return torch.stack(
            [self.ramp * torch.sin(self.phase), self.ramp * torch.cos(self.phase), self.ramp], dim=1
        )


# ---- training -------------------------------------------------------------------------------


def environment(
    xml: Path, gait: dict[str, Any], envs: int, servo: wb.Servo, scratch: bool = False
) -> Any:
    """The mjlab environment: robot, observations, rewards, and what changes between robots."""
    from mjlab.actuator import XmlActuatorCfg  # noqa: PLC0415 - only the training needs mjlab
    from mjlab.entity import EntityArticulationInfoCfg, EntityCfg  # noqa: PLC0415
    from mjlab.envs import ManagerBasedRlEnvCfg, mdp  # noqa: PLC0415
    from mjlab.envs.mdp import dr  # noqa: PLC0415
    from mjlab.managers.action_manager import ActionTerm, ActionTermCfg  # noqa: PLC0415
    from mjlab.managers.event_manager import EventTermCfg  # noqa: PLC0415
    from mjlab.managers.observation_manager import (  # noqa: PLC0415
        ObservationGroupCfg,
        ObservationTermCfg,
    )
    from mjlab.managers.reward_manager import RewardTermCfg  # noqa: PLC0415
    from mjlab.managers.scene_entity_config import SceneEntityCfg  # noqa: PLC0415
    from mjlab.managers.termination_manager import TerminationTermCfg  # noqa: PLC0415
    from mjlab.scene import SceneCfg  # noqa: PLC0415
    from mjlab.sensor import ContactMatch, ContactSensorCfg  # noqa: PLC0415
    from mjlab.sim import MujocoCfg, SimulationCfg  # noqa: PLC0415
    from mjlab.tasks.velocity.mdp import UniformVelocityCommandCfg  # noqa: PLC0415
    from mjlab.terrains import TerrainEntityCfg  # noqa: PLC0415
    from mjlab.utils.noise import UniformNoiseCfg  # noqa: PLC0415

    still = Gait(xml, gait, 1)
    zero = torch.zeros(1, 3)
    stand = dict(zip(still.names, still.targets(zero, zero, zero)[0].tolist(), strict=True))
    height = standing_height(xml, stand, servo)

    class Follow(ActionTerm):
        """The gait, or the standing posture, plus the policy; the neck looks around."""

        def __init__(self, cfg: ActionTermCfg, env: Any) -> None:
            super().__init__(cfg, env)
            self.gait = Gait(xml, gait, env.num_envs, env.device)
            ids, names = self._entity.find_joints(self.gait.names, preserve_order=True)
            assert list(names) == self.gait.names
            self.ids = torch.tensor(ids, device=env.device)
            self.pan = torch.tensor(self._entity.find_joints(["pan"])[0], device=env.device)
            self.raw = torch.zeros(env.num_envs, len(ids), device=env.device)
            self.target = torch.zeros_like(self.raw)
            self.example = torch.zeros_like(self.raw)
            self.rest = torch.tensor([stand[k] for k in names], device=env.device)
            self.look = torch.zeros(env.num_envs, 2, device=env.device)
            self.clock_time = torch.zeros(env.num_envs, device=env.device)
            # Mean speed over about one step: the trunk sways, and that is wanted.
            self.mean = torch.zeros(env.num_envs, 3, device=env.device)

        @property
        def action_dim(self) -> int:
            return len(self.ids)

        @property
        def raw_action(self) -> torch.Tensor:
            return self.raw

        def process_actions(self, actions: torch.Tensor) -> None:
            self.raw[:] = actions
            data, command = self._entity.data, self._env.command_manager.get_command("twist")
            self.gait.advance(command)
            gravity = data.projected_gravity_b + 0.02 * torch.randn_like(command)
            gyro = data.root_link_ang_vel_b + 0.05 * torch.randn_like(command)
            self.example = self.gait.targets(command, gravity, gyro)
            base = self.rest if scratch else self.example
            self.target = base + SCALE * actions.clamp(-4, 4)
            self.clock_time += DT
            v = torch.cat([data.root_link_lin_vel_b[:, :2], data.root_link_ang_vel_b[:, 2:]], 1)
            self.mean += (v - self.mean) * DT * self.gait.g["rate"]

        def apply_actions(self) -> None:
            bias = self._entity.data.encoder_bias
            self._entity.set_joint_position_target(self.target - bias[:, self.ids], self.ids)
            pan = self.look[:, 0] * torch.sin(self.look[:, 1] * self.clock_time)
            self._entity.set_joint_position_target(pan[:, None], self.pan)

        def reset(self, env_ids: Any = None) -> None:
            ids = slice(None) if env_ids is None else env_ids
            for t in (self.gait.phase, self.gait.ramp, self.raw, self.clock_time, self.mean):
                t[ids] = 0
            n = self.look[ids].shape[0]
            self.look[ids] = torch.rand(n, 2, device=self.look.device) * torch.tensor(
                [math.pi / 2, 1.5], device=self.look.device
            )

    @dataclass(kw_only=True)
    class FollowCfg(ActionTermCfg):
        def build(self, env: Any) -> Follow:
            return Follow(self, env)

    def term(env: Any) -> Follow:
        return env.action_manager.get_term("follow")

    def tracking(env: Any, std: float, axes: tuple[int, ...]) -> torch.Tensor:
        error = (term(env).mean - env.command_manager.get_command("twist"))[:, axes]
        return torch.exp(-(error**2).sum(1) / std**2)

    def level(env: Any, std: float) -> torch.Tensor:
        lean = env.scene["robot"].data.projected_gravity_b[:, :2]
        return torch.exp(-(lean**2).sum(1) / std**2)

    def shaking(env: Any) -> torch.Tensor:
        return (env.scene["robot"].data.root_link_ang_vel_b[:, :2] ** 2).sum(1)

    def effort(env: Any) -> torch.Tensor:
        return ((env.scene["robot"].data.actuator_force / servo.stall) ** 2).sum(1)

    def correction(env: Any) -> torch.Tensor:
        return (term(env).raw ** 2).sum(1)

    def resemblance(env: Any, std: float) -> torch.Tensor:
        me = term(env)
        error = env.scene["robot"].data.joint_pos[:, me.ids] - me.example
        return torch.exp(-(error**2).mean(1) / std**2)

    def slipping(env: Any, asset_cfg: SceneEntityCfg) -> torch.Tensor:
        data = env.scene["robot"].data
        touch = env.scene["feet"].data.found.reshape(env.num_envs, 2) > 0
        speed = (data.geom_lin_vel_w[:, asset_cfg.geom_ids, :2] ** 2).sum(2)
        return (speed * touch).sum(1)

    def touching(env: Any) -> torch.Tensor:
        return (env.scene["feet"].data.found.reshape(env.num_envs, 2) > 0).float()

    def low(env: Any) -> torch.Tensor:
        return env.scene["robot"].data.root_link_pos_w[:, 2] < 0.6 * height

    legs = SceneEntityCfg("robot", joint_names=tuple(still.names), preserve_order=True)
    soles = SceneEntityCfg("robot", geom_names=FEET, preserve_order=True)

    def noisy(func: Any, by: float = 0.0, **params: Any) -> ObservationTermCfg:
        noise = UniformNoiseCfg(n_min=-by, n_max=by) if by else None
        return ObservationTermCfg(func=func, noise=noise, params=params)

    seen = {
        "gyro": noisy(mdp.base_ang_vel, 0.1),
        "gravity": noisy(mdp.projected_gravity, 0.03),
        "position": noisy(mdp.joint_pos_rel, 0.01, biased=True, asset_cfg=legs),
        "speed": noisy(mdp.joint_vel_rel, 0.3, asset_cfg=legs),
        "action": noisy(mdp.last_action),
        "command": noisy(mdp.generated_commands, command_name="twist"),
        "clock": noisy(lambda env: term(env).gait.clock()),
    }
    # The critic, which only exists during the training, also knows the true speed and contacts.
    known = {
        **seen,
        "velocity": noisy(mdp.base_lin_vel),
        "mean": noisy(lambda env: term(env).mean),
        "touching": noisy(touching),
    }
    robot = SceneEntityCfg("robot")

    def event(func: Any, mode: str = "startup", **params: Any) -> EventTermCfg:
        return EventTermCfg(func=func, mode=mode, params=params)

    def reward(func: Any, weight: float, **params: Any) -> RewardTermCfg:
        return RewardTermCfg(func=func, weight=weight, params=params)

    return ManagerBasedRlEnvCfg(
        decimation=4,
        episode_length_s=20.0,
        sim=SimulationCfg(
            nconmax=16,
            njmax=80,
            mujoco=MujocoCfg(timestep=DT / 4, iterations=10, ls_iterations=20),
        ),
        scene=SceneCfg(
            num_envs=envs,
            env_spacing=1.0,
            extent=1.0,
            terrain=TerrainEntityCfg(terrain_type="plane"),
            entities={
                "robot": EntityCfg(
                    spec_fn=lambda: trunk(xml, servo),
                    init_state=EntityCfg.InitialStateCfg(
                        pos=(0, 0, height), joint_pos={**stand, "pan": 0.0}
                    ),
                    articulation=EntityArticulationInfoCfg(
                        # An order reaches the servos 0 to 20 ms after it is decided.
                        actuators=(
                            XmlActuatorCfg(
                                target_names_expr=(".*",), delay_min_lag=0, delay_max_lag=4
                            ),
                        ),
                        soft_joint_pos_limit_factor=0.95,
                    ),
                )
            },
            sensors=(
                ContactSensorCfg(
                    name="feet",
                    primary=ContactMatch(mode="geom", pattern=FEET, entity="robot"),
                    secondary=ContactMatch(mode="body", pattern="terrain"),
                    fields=("found",),
                ),
            ),
        ),
        observations={
            "actor": ObservationGroupCfg(terms=seen, enable_corruption=True),
            "critic": ObservationGroupCfg(terms=known, enable_corruption=False),
        },
        actions={"follow": FollowCfg(entity_name="robot")},
        commands={
            "twist": UniformVelocityCommandCfg(
                entity_name="robot",
                resampling_time_range=(4.0, 8.0),
                rel_standing_envs=0.15,
                ranges=UniformVelocityCommandCfg.Ranges(
                    lin_vel_x=(-0.06, TOP_SPEED),
                    lin_vel_y=(0.0, 0.0),
                    ang_vel_z=(-TOP_TURN, TOP_TURN),
                ),
            )
        },
        events={
            "place": event(
                mdp.reset_root_state_uniform,
                "reset",
                pose_range={"yaw": (-math.pi, math.pi), "z": (0.0, 0.005)},
                velocity_range={"x": (-0.05, 0.05), "y": (-0.05, 0.05)},
            ),
            "joints": event(
                mdp.reset_joints_by_offset,
                "reset",
                position_range=(-0.05, 0.05),
                velocity_range=(0.0, 0.0),
                asset_cfg=robot,
            ),
            "push": EventTermCfg(
                func=mdp.push_by_setting_velocity,
                mode="interval",
                interval_range_s=(2.0, 5.0),
                params={
                    "velocity_range": {
                        "x": (-0.2, 0.2),
                        "y": (-0.2, 0.2),
                        "roll": (-0.4, 0.4),
                        "pitch": (-0.4, 0.4),
                        "yaw": (-0.4, 0.4),
                    }
                },
            ),
            "floor": event(
                dr.geom_friction,
                asset_cfg=SceneEntityCfg("robot", geom_names=FEET),
                operation="abs",
                ranges=(0.35, 1.2),
                shared_random=True,
            ),
            "zero_of_the_servos": event(
                dr.encoder_bias, asset_cfg=robot, bias_range=(-0.025, 0.025)
            ),
            "density": event(
                dr.pseudo_inertia, asset_cfg=robot, alpha_range=(-0.06, 0.06)
            ),  # masses from -11 to +13 %
            "balance": event(
                dr.body_com_offset,
                asset_cfg=SceneEntityCfg("robot", body_names=("body:pelvis",)),
                operation="add",
                ranges={0: (-0.008, 0.008), 1: (-0.008, 0.008), 2: (-0.008, 0.008)},
            ),
            "battery": event(  # 3S from 9.6 to 12.6 V, for a model at 11.1 V
                dr.effort_limits, asset_cfg=robot, effort_limit_range=(0.86, 1.14)
            ),
            "stiffness": event(
                dr.pd_gains, asset_cfg=robot, kp_range=(0.8, 1.2), kd_range=(1.0, 1.0)
            ),
            "friction": event(
                dr.joint_friction, asset_cfg=robot, operation="scale", ranges=(0.5, 1.8)
            ),
            "damping": event(
                dr.joint_damping, asset_cfg=robot, operation="scale", ranges=(0.85, 1.2)
            ),
        },
        rewards={
            "forward": reward(tracking, 3.0, std=0.06, axes=(0, 1)),
            "turn": reward(tracking, 1.0, std=0.2, axes=(2,)),
            "level": reward(level, 1.0, std=0.12),
            "alive": reward(mdp.is_alive, 1.0),
            "fall": reward(mdp.is_terminated, -100.0),
            "shaking": reward(shaking, -0.1),
            "effort": reward(effort, -0.3),
            "smooth": reward(mdp.action_rate_l2, -0.05),
            "correction": reward(correction, -0.002 if scratch else -0.01),
            "resemblance": reward(resemblance, 2.0 if scratch else 0.0, std=0.1),
            "slip": reward(slipping, -2.0, asset_cfg=soles),
            "limits": reward(mdp.joint_pos_limits, -1.0),
        },
        terminations={
            "time_out": TerminationTermCfg(func=mdp.time_out, time_out=True),
            "tilted": TerminationTermCfg(
                func=mdp.bad_orientation, params={"limit_angle": math.radians(50)}
            ),
            "low": TerminationTermCfg(func=low),
            "broken": TerminationTermCfg(func=mdp.nan_detection),
        },
    )


def standing_height(xml: Path, stand: dict[str, float], servo: wb.Servo) -> float:
    """Height of the trunk when the soles are on the ground."""
    model = trunk(xml, servo).compile()
    data = mujoco.MjData(model)
    for k, v in stand.items():
        data.qpos[model.joint(k).qposadr[0]] = v
    mujoco.mj_kinematics(model, data)
    low = math.inf
    for name in FEET:
        g = model.geom(name).id
        low = min(low, data.geom_xpos[g][2] - np.abs(data.geom_xmat[g][6:9]) @ model.geom_size[g])
    return -float(low) + 0.001


def runner_settings(iterations: int, seed: int, scratch: bool = False) -> Any:
    from mjlab.rl import (  # noqa: PLC0415
        RslRlModelCfg,
        RslRlOnPolicyRunnerCfg,
        RslRlPpoAlgorithmCfg,
    )

    layers = {"hidden_dims": (256, 128, 64), "activation": "elu", "obs_normalization": True}
    noise = {"class_name": "GaussianDistribution", "init_std": 1.0 if scratch else 0.3}
    noise["std_type"] = "scalar"
    return RslRlOnPolicyRunnerCfg(
        seed=seed,
        actor=RslRlModelCfg(**layers, distribution_cfg=noise),
        critic=RslRlModelCfg(**layers),
        algorithm=RslRlPpoAlgorithmCfg(
            entropy_coef=0.005 if scratch else 0.002, learning_rate=1e-3 if scratch else 5e-4
        ),
        num_steps_per_env=24,
        max_iterations=iterations,
        save_interval=100,
        logger="tensorboard",
        upload_model=False,
    )


def record(mode: str) -> None:
    """What of the physics is recorded as CUDA graphs, for all the environments made after.

    Rented GPUs behind a virtual driver may refuse the graphs that hold a loop (`loops`, the
    default of mjlab), or any graph. `graphs` records the solver with all its iterations, `none`
    and `none-loops` launch each kernel from Python.
    """
    from mjlab.sim import Simulation, SimulationCfg  # noqa: PLC0415

    if not mode.endswith("loops"):
        apply = SimulationCfg.apply_wp_opt

        def without_loops(self: Any, option: Any) -> None:
            apply(self, option)
            option.graph_conditional = False

        SimulationCfg.apply_wp_opt = without_loops
    if mode.startswith("none"):
        Simulation._should_use_cuda_graph = lambda self: False


def chosen(a: argparse.Namespace, gait: dict[str, Any], servo: wb.Servo) -> Any:
    """The environment with the options of the command line."""
    cfg = environment(a.xml, gait, a.envs, servo, a.scratch)
    cfg.seed = a.seed
    cfg.sim.mujoco.iterations, cfg.sim.mujoco.ls_iterations = a.solver, 2 * a.solver
    for change in filter(None, a.weights.split(",")):
        name, value = change.split("=")
        cfg.rewards[name].weight = float(value)
    return cfg


def probe(a: argparse.Namespace, gait: dict[str, Any], servo: wb.Servo) -> None:
    """Speed of the physics on this machine, and where 0.2 s of the same trials lead."""
    from mjlab.envs import ManagerBasedRlEnv  # noqa: PLC0415

    device = "cuda:0" if torch.cuda.is_available() else "cpu"
    cfg = chosen(a, gait, servo)
    env = ManagerBasedRlEnv(cfg=cfg, device=device)
    env.reset()
    rng = np.random.default_rng(0)
    trials = [rng.normal(size=(a.envs, env.action_manager.total_action_dim)) for _ in range(10)]
    actions = [torch.as_tensor(t, dtype=torch.float32, device=device) for t in trials]
    for action in actions:
        env.step(action)
    q = env.scene["robot"].data.joint_pos.detach().cpu().numpy()
    height = env.scene["robot"].data.root_link_pos_w[:, 2].detach().cpu().numpy()
    start = time.time()
    for k in range(a.iterations):
        env.step(actions[k % 10])
    float(env.scene["robot"].data.joint_pos.sum())  # wait for the GPU
    rate = a.envs * a.iterations / (time.time() - start)
    where = [*q[0, :4], q.std(), height.mean(), height.std()]
    print(
        "PROBE",
        a.record,
        a.solver,
        f"{rate:.0f} steps/s",
        [round(float(x), 4) for x in where],
        flush=True,
    )


def train(a: argparse.Namespace, gait: dict[str, Any], servo: wb.Servo) -> None:
    from dataclasses import asdict  # noqa: PLC0415

    from mjlab.envs import ManagerBasedRlEnv  # noqa: PLC0415
    from mjlab.rl import MjlabOnPolicyRunner, RslRlVecEnvWrapper  # noqa: PLC0415

    device = "cuda:0" if torch.cuda.is_available() else "cpu"
    a.out.mkdir(parents=True, exist_ok=True)
    cfg = chosen(a, gait, servo)
    env = RslRlVecEnvWrapper(ManagerBasedRlEnv(cfg=cfg, device=device))
    settings = asdict(runner_settings(a.iterations, a.seed, a.scratch))
    if a.entropy is not None:
        settings["algorithm"]["entropy_coef"] = a.entropy
    runner = MjlabOnPolicyRunner(env, settings, str(a.out), device)
    if not a.scratch:  # start from the gait: a last layer at zero corrects nothing
        last = [m for m in runner.alg.get_policy().modules() if isinstance(m, torch.nn.Linear)][-1]
        torch.nn.init.zeros_(last.weight)
        torch.nn.init.zeros_(last.bias)
    if a.resume:
        runner.load(str(a.resume), map_location=device)
    start = time.time()
    done = first = int(runner.current_learning_iteration)
    steps = a.out / "steps"
    steps.mkdir(exist_ok=True)
    save_policy(runner.alg.get_policy(), steps / f"{done:05d}.npz", a.scratch)
    while done < a.iterations and time.time() - start < 60 * a.minutes:
        # In parts, so that a run cut short leaves its last policy, and the first falls are kept.
        part = min(10 if done < 100 else 50, a.iterations - done)
        runner.learn(num_learning_iterations=part, init_at_random_ep_len=done == first)
        done += part
        runner.current_learning_iteration = done  # it counts from the last one done
        save_policy(runner.alg.get_policy(), a.out / "policy.npz", a.scratch)
        if done <= 100 or done % 100 == 0:
            shutil.copy(a.out / "policy.npz", steps / f"{done:05d}.npz")
        minutes = (time.time() - start) / 60
        print(f"PROGRESS {done} iterations {minutes:.1f} min", flush=True)
        runner.save(str(a.out / "last.pt"))
    runner.export_policy_to_onnx(str(a.out), "policy.onnx")
    print(f"{done} iterations in {(time.time() - start) / 60:.1f} min on {device}")
    env.close()


def save_policy(actor: Any, path: Path, scratch: bool = False) -> None:
    """The network as plain arrays: a few matrix products, for any computer."""
    layers = [m for m in actor.modules() if isinstance(m, torch.nn.Linear)]
    arrays = {f"w{k}": m.weight for k, m in enumerate(layers)}
    arrays |= {f"b{k}": m.bias for k, m in enumerate(layers)}
    arrays |= {"mean": actor.obs_normalizer._mean, "std": actor.obs_normalizer._std}
    arrays |= {"noise": actor.distribution.std_param}  # what it still tried at random
    found = {k: v.detach().cpu().numpy() for k, v in arrays.items()}
    np.savez_compressed(path, **found, scratch=np.array(scratch))


# ---- test in plain MuJoCo --------------------------------------------------------------------


class Policy:
    """The network saved by `save_policy`."""

    def __init__(self, path: Path, explore: bool = False) -> None:
        self.a = dict(np.load(path))
        self.explore = explore  # with the random trials of the training
        self.n = sum(k.startswith("w") for k in self.a)
        self.scratch = bool(self.a.get("scratch", False))

    def __call__(self, seen: np.ndarray) -> np.ndarray:
        x = (seen - self.a["mean"].ravel()) / (self.a["std"].ravel() + 1e-2)
        for k in range(self.n):
            x = self.a[f"w{k}"] @ x + self.a[f"b{k}"]
            if k < self.n - 1:
                x = np.where(x > 0, x, np.expm1(np.minimum(x, 0)))
        return np.asarray(x)


@dataclass(frozen=True)
class Trial:
    """What the robot meets: nothing here is told to the policy."""

    command: tuple[float, float]  # m/s, rad/s
    friction: float = 0.8
    push: float = 0.0  # N, random force on the trunk, a new one every 20 ms
    extra: float = 0.03  # kg on the trunk
    battery: float = 1.0
    late: int = 0  # ms between the decision and the servos
    zero: float = 0.0  # rad, error on the zero of the servos
    seed: int = 0


@dataclass
class Player:
    """One robot in MuJoCo, driven as on the real one."""

    xml: Path
    gait: dict[str, Any]
    policy: Policy | None = None
    servo: wb.Servo = field(default_factory=lambda: wb.SERVO)

    def arena(self, t: Trial, servo: wb.Servo) -> mujoco.MjModel:
        spec = trunk(self.xml, servo, t.extra)
        spec.option.timestep = 0.002
        wb.scene(spec)
        for g in spec.geoms:
            if g.name in FEET or g.name == "floor":
                g.contype = g.conaffinity = 1
                g.friction = [t.friction, 0.005, 0.0001]
        return spec.compile()

    def walk(
        self, t: Trial, seconds: float = 10.0, frames: list[Any] | None = None, renderer: Any = None
    ) -> dict[str, float]:
        b, own = t.battery, self.servo
        servo = replace(
            own,
            stall=own.stall * b,
            no_load=own.no_load * b,
            volts=own.volts * b,
            i_stall=own.i_stall * b,
        )
        m = self.arena(t, servo)
        d = mujoco.MjData(m)
        rng = np.random.default_rng(t.seed)
        robot = _Joints(m, Gait(self.xml, self.gait, 1), rng.uniform(-t.zero, t.zero, 14))
        start = standing_height(self.xml, robot.stand, servo)
        d.qpos[2] = start
        d.qpos[robot.qpos] = d.ctrl[robot.ctrl] = robot.rest + robot.wrong
        order = [d.ctrl[robot.ctrl].copy()] * 2
        steps, sub = round(seconds / DT), round(DT / m.opt.timestep)
        path, load, power = [], [], []
        for k in range(steps):
            asked = np.array([t.command[0], 0.0, t.command[1]]) * (k * DT > 0.4)
            mujoco.mj_kinematics(m, d)
            order = [order[1], robot.decide(d, asked, self.policy, rng)]
            d.ctrl[robot.pan] = 0.8 * math.sin(0.8 * k * DT)
            d.xfrc_applied[robot.trunk, :2] = rng.normal(0, t.push, 2) if t.push else 0
            for j in range(sub):
                d.ctrl[robot.ctrl] = order[j * m.opt.timestep * 1000 >= t.late]
                mujoco.mj_step(m, d)
            drive = d.actuator_force[robot.ctrl]
            tau = drive - servo.damping * d.qvel[robot.qvel]
            load.append(np.abs(tau))
            power.append(np.maximum(0, drive * tau).sum())
            r = d.xmat[robot.trunk].reshape(3, 3)
            path.append((d.qpos[0], d.qpos[1], math.atan2(r[1, 0], r[0, 0])))
            if frames is not None and k % 2 == 0:
                camera = mujoco.MjvCamera()
                camera.lookat[:] = [d.qpos[0], d.qpos[1], 0.72 * start]
                camera.distance, camera.azimuth, camera.elevation = 0.95, 140, -10
                renderer.update_scene(d, camera)
                frames.append(renderer.render())
            if r[2, 2] < 0.6 or d.qpos[2] < 0.6 * start:
                break
        alive = len(path) * DT
        x, y, heading = np.array(path[min(steps // 5, len(path) - 1) :]).T
        heading = np.unwrap(heading)
        # Progress along where the robot looks, not along a line that turning would bend.
        ahead = np.diff(x) * np.cos(heading[:-1]) + np.diff(y) * np.sin(heading[:-1])
        span = max(len(x) - 1, 1) * DT
        watts = servo.volts * servo.i_stall / servo.stall**2 * np.mean(power[len(power) // 5 :])
        return {
            "alive": alive,
            "speed": float(ahead.sum() / span),
            "turn": float((heading[-1] - heading[0]) / span),
            "power": float(watts + servo.volts * servo.i_idle * m.nu),
            "used": float(np.max(load[len(load) // 5 :]) / servo.stall),
        }


class _Joints:
    """The servos of one robot in MuJoCo, and the program that drives them."""

    def __init__(self, m: mujoco.MjModel, gait: Gait, wrong: np.ndarray) -> None:
        self.gait, self.wrong = gait, wrong
        self.qpos = np.array([m.joint(k).qposadr[0] for k in gait.names])
        self.qvel = np.array([m.joint(k).dofadr[0] for k in gait.names])
        self.ctrl = np.array([m.actuator(f"servo:{k}").id for k in gait.names])
        self.pan, self.trunk = m.actuator("servo:pan").id, m.body("trunk").id
        zero = torch.zeros(1, 3)
        self.rest = gait.targets(zero, zero, zero)[0].numpy()
        self.stand = dict(zip(gait.names, self.rest.tolist(), strict=True))
        self.action, self.clock = np.zeros(len(wrong)), np.zeros(3)

    def decide(
        self,
        d: mujoco.MjData,
        asked: np.ndarray,
        policy: Policy | None,
        rng: np.random.Generator,
    ) -> np.ndarray:
        """Targets of the servos, from what the sensors of the real robot give."""
        n = len(self.wrong)
        gravity = -d.xmat[self.trunk][6:9] + rng.normal(0, 0.01, 3)
        gyro = d.qvel[3:6] + rng.normal(0, 0.05, 3)
        if policy is not None:
            position = d.qpos[self.qpos] - self.wrong - self.rest + rng.normal(0, 0.005, n)
            speed = d.qvel[self.qvel] + rng.normal(0, 0.15, n)
            self.action = policy(
                np.concatenate([gyro, gravity, position, speed, self.action, asked, self.clock])
            )
            if policy.explore:
                self.action = self.action + policy.a["noise"] * rng.normal(size=n)
        command, down, turning = (
            torch.tensor(v[None], dtype=torch.float32) for v in (asked, gravity, gyro)
        )
        self.gait.advance(command)
        self.clock = self.gait.clock()[0].numpy()
        q = self.gait.targets(command, down, turning)[0].numpy()
        if policy is not None and policy.scratch:
            q = self.rest
        return np.asarray(q + SCALE * np.clip(self.action, -4, 4) + self.wrong)


def hard_trials(n: int, seed: int = 0) -> list[Trial]:
    rng = np.random.default_rng(seed)
    return [
        Trial(
            command=(float(rng.uniform(0.04, 0.14)), float(rng.uniform(-0.15, 0.15))),
            friction=float(rng.uniform(0.4, 1.2)),
            push=float(rng.uniform(0, 1.5)),
            extra=float(rng.uniform(0, 0.15)),
            battery=float(rng.uniform(0.88, 1.12)),
            late=int(rng.integers(0, 4)) * 4,
            zero=0.02,
            seed=k,
        )
        for k in range(n)
    ]


def _play(job: tuple[Path, dict[str, Any], str | None, wb.Servo, Trial]) -> dict[str, float]:
    torch.set_num_threads(1)
    xml, gait, policy, servo, trial = job
    return Player(xml, gait, Policy(Path(policy)) if policy else None, servo).walk(trial)


def test(a: argparse.Namespace, gait: dict[str, Any], servo: wb.Servo) -> None:
    import multiprocessing as mp  # noqa: PLC0415

    policy = a.policy or a.out / "policy.npz"
    drivers = {"gait": None} | ({"policy": str(policy)} if Path(policy).exists() else {})
    calm = [Trial((v, 0.0)) for v in (0.0, 0.05, 0.08, 0.12, 0.15)] + [Trial((0.06, 0.2))]
    hard = hard_trials(a.trials)
    report: dict[str, Any] = {}
    with mp.get_context("spawn").Pool(a.workers) as pool:
        for name, path in drivers.items():
            found = pool.map(_play, [(a.xml, gait, path, servo, t) for t in calm + hard])
            rows = found[len(calm) :]
            stood = [(r, t) for r, t in zip(rows, hard, strict=True) if r["alive"] > 10.0 - DT / 2]
            report[name] = {
                "calm": [
                    {"asked": t.command, **{k: round(v, 3) for k, v in r.items()}}
                    for t, r in zip(calm, found, strict=False)
                ],
                "hard_walks_without_a_fall": f"{len(stood)}/{len(hard)}",
                "speed_error": round(
                    float(
                        np.mean([abs(r["speed"] - t.command[0]) for r, t in stood] or [math.nan])
                    ),
                    3,
                ),
                "power": round(float(np.mean([r["power"] for r in rows])), 2),
            }
    a.out.mkdir(parents=True, exist_ok=True)
    (a.out / "test.json").write_text(json.dumps(report, indent=1))
    print(json.dumps(report, indent=1))


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    p.add_argument("what", choices=["train", "test", "probe"])
    p.add_argument("xml", type=Path)
    p.add_argument("gait", type=Path)
    p.add_argument("--out", type=Path, default=Path("build/learn"))
    p.add_argument("--envs", type=int, default=4096)
    p.add_argument("--iterations", type=int, default=1500)
    p.add_argument("--minutes", type=float, default=1e9, help="stop after this time")
    p.add_argument("--seed", type=int, default=1)
    p.add_argument("--scratch", action="store_true", help="learn from the standing posture")
    p.add_argument("--resume", type=Path)
    p.add_argument("--weights", default="", help="rewards to change, as effort=-0.6,turn=2")
    p.add_argument("--entropy", type=float, help="value of the random trials (PPO)")
    p.add_argument("--solver", type=int, default=10, help="iterations of the contact solver")
    p.add_argument("--record", choices=["loops", "graphs", "none-loops", "none"], default="loops")
    p.add_argument("--policy", type=Path)
    p.add_argument("--trials", type=int, default=30)
    p.add_argument("--workers", type=int, default=4)
    p.add_argument(
        "--servo",
        type=float,
        nargs=4,
        metavar=("STALL_NM", "NO_LOAD_RAD_S", "STALL_A", "VOLTS"),
        default=[wb.SERVO.stall, wb.SERVO.no_load, wb.SERVO.i_stall, wb.SERVO.volts],
    )
    a = p.parse_args()
    gait, servo = json.loads(a.gait.read_text()), wb.Servo(*a.servo)
    if a.what != "test":
        record(a.record)
    {"train": train, "test": test, "probe": probe}[a.what](a, gait, servo)


if __name__ == "__main__":
    main()
