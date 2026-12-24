"""A film of the learning: the same robot at several moments of its training.

    python scripts/film_learning.py ROBOT.xml GAIT.json SCENES.json FILM.mp4

SCENES.json is a list of scenes, one after the other:

    {"caption": "Au tout début", "policy": "steps/00000.npz", "seconds": 5,
     "robots": 9, "explore": true, "speed": 0.08, "push": 0, "pose": false}

Only the caption and the seconds are needed. Without `policy`, the gait of walk_biped.py drives
the robot. `explore` adds the random trials that the robot made at that moment of the training,
`push` is a random force on the trunk (N). `pose` ends the scene with the arms of a bodybuilder:
that movement is written here, not learned; the network keeps the balance;
`pose_caption` is then shown.

The bodies fall on the floor here, while a training stops as soon as the robot is down. Each
scene is a process and a piece of film (ffmpeg); the pieces are then joined.
"""

from __future__ import annotations

import json
import math
import multiprocessing as mp
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

import learn_walk as lw
import mujoco
import numpy as np
import torch
import walk_biped as wb
from PIL import Image, ImageDraw, ImageFont

WIDTH, HEIGHT, FPS = 1280, 720, 25
FONT = "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"
POSE = 4.5  # s


def arena(xml: Path) -> mujoco.MjModel:
    """The robot on a floor that stops its whole body, not only its soles."""
    spec = lw.trunk(xml)
    spec.option.timestep = 0.002
    wb.scene(spec)
    spec.visual.global_.offwidth, spec.visual.global_.offheight = WIDTH, HEIGHT
    spec.visual.quality.shadowsize = 2048
    spec.lights[0].cutoff, spec.lights[0].pos = 80, [0.8, -1.6, 3.2]
    for g in spec.geoms:
        if g.name == "floor":
            g.contype, g.conaffinity = 1, 3
        elif g.name in lw.FEET:
            g.contype = g.conaffinity = 1
        elif not g.name.startswith("foot"):
            g.contype, g.conaffinity = 2, 0
    return spec.compile()


class Actor:
    """One robot of a scene."""

    def __init__(self, m: mujoco.MjModel, xml: Path, scene: dict[str, Any], **at: Any) -> None:
        self.m, self.d, self.scene = m, mujoco.MjData(m), scene
        self.rng = np.random.default_rng(at["seed"])
        self.robot = lw._Joints(m, lw.Gait(xml, at["gait"], 1), np.zeros(14))
        path = scene.get("policy")
        self.policy = lw.Policy(Path(path), scene.get("explore", False)) if path else None
        r, d = self.robot, self.d
        self.height = lw.standing_height(xml, r.stand, wb.SERVO)
        d.qpos[:3] = [*at["place"], self.height]
        d.qpos[r.qpos] = d.ctrl[r.ctrl] = r.rest
        mujoco.mj_forward(m, d)
        self.arms = {
            k: i for i, k in enumerate(r.gait.names) if k.startswith(("shoulder", "elbow"))
        }
        which = list(self.arms.values())
        self.arm_qpos, self.arm_qvel = r.qpos[which], r.qvel[which]
        self.still = d.qpos[self.arm_qpos].copy()

    def step(self, t: float) -> None:
        r, d, scene = self.robot, self.d, self.scene
        left = scene["seconds"] - t if scene.get("pose") else math.inf
        walking = t > 0.4 and left > POSE + 1.5
        asked = np.array(
            [scene.get("speed", 0.08) * walking, 0.0, scene.get("turn", 0.0) * walking]
        )
        pan = 0.5 * math.sin(0.8 * t)
        if left >= POSE:
            order = r.decide(d, asked, self.policy, self.rng)
            self.still = d.qpos[self.arm_qpos].copy()
        else:  # the network never saw such arms: it only gets to know the rest of the body
            real = d.qpos[self.arm_qpos].copy(), d.qvel[self.arm_qvel].copy()
            d.qpos[self.arm_qpos], d.qvel[self.arm_qvel] = self.still, 0
            order = r.decide(d, asked, self.policy, self.rng)
            d.qpos[self.arm_qpos], d.qvel[self.arm_qvel] = real
            pan = self.flex(order, POSE - left)
        d.ctrl[r.ctrl], d.ctrl[r.pan] = order, pan
        push = scene.get("push", 0.0)
        d.xfrc_applied[r.trunk, :2] = self.rng.normal(0, push, 2) if push else 0
        for _ in range(round(lw.DT / self.m.opt.timestep)):
            mujoco.mj_step(self.m, d)

    def flex(self, order: np.ndarray, t: float) -> float:
        """Arms up and bent, twice, looking at one then the other."""
        rise = 0.5 - 0.5 * math.cos(math.pi * min(t / 0.8, 1))
        bend = 1.25 + 0.6 * math.sin(2 * math.pi * max(0, t - 0.8) / 1.2) * (t > 0.8)
        for side, sign in (("l", -1), ("r", 1)):
            for joint, angle in (("shoulder", 1.45), ("elbow", bend)):
                i = self.arms[f"{joint}_{side}"]
                order[i] += rise * (sign * angle - order[i])
        return 0.9 * math.sin(2 * math.pi * max(0, t - 0.8) / 2.4)


def film(job: tuple[Path, dict[str, Any], dict[str, Any], int, Path]) -> str:
    xml, gait, scene, number, out = job
    torch.set_num_threads(1)
    m = arena(xml)
    side = round(math.sqrt(scene.get("robots", 1)))
    places = [((i - (side - 1) / 2) * 0.55, (j - (side - 1) / 2) * 0.5)
              for i in range(side) for j in range(side)]  # fmt: skip
    actors = [
        Actor(m, xml, scene, gait=gait, place=p, seed=100 * number + k)
        for k, p in enumerate(places)
    ]
    renderer = mujoco.Renderer(m, HEIGHT, WIDTH, max_geom=100 * len(actors) + 100)
    option, pert = mujoco.MjvOption(), mujoco.MjvPerturb()
    option.geomgroup[3] = 0
    camera = mujoco.MjvCamera()
    camera.azimuth, camera.elevation = scene.get("azimuth", 140), -10 if side == 1 else -18
    camera.distance = 1.0 if side == 1 else 0.8 + 0.5 * side
    height = actors[0].height
    look = np.array([0.0, 0.0, 0.8 * height if side == 1 else 0.4 * height])
    try:
        font: Any = ImageFont.truetype(FONT, 34)
    except OSError:  # another system: Pillow's own font
        font = ImageFont.load_default(34)
    encoder = subprocess.Popen(
        ["ffmpeg", "-y", "-loglevel", "error", "-f", "rawvideo", "-pix_fmt", "rgb24",
         "-s", f"{WIDTH}x{HEIGHT}", "-r", str(FPS), "-i", "-", "-c:v", "libx264", "-crf", "20",
         "-pix_fmt", "yuv420p", str(out)], stdin=subprocess.PIPE)  # fmt: skip
    assert encoder.stdin is not None
    every = round(1 / FPS / lw.DT)
    for k in range(round(scene["seconds"] / lw.DT)):
        for a in actors:
            a.step(k * lw.DT)
        if k % every:
            continue
        if side == 1:
            look[:2] += 0.15 * (actors[0].d.qpos[:2] - look[:2])
            camera.azimuth += scene.get("orbit", 0.0) / FPS
        camera.lookat[:] = look
        renderer.update_scene(actors[0].d, camera, option)
        for a in actors[1:]:
            mujoco.mjv_addGeoms(
                m, a.d, option, pert, mujoco.mjtCatBit.mjCAT_DYNAMIC, renderer.scene
            )
        image = Image.fromarray(renderer.render())
        draw = ImageDraw.Draw(image, "RGBA")
        posing = scene.get("pose") and scene["seconds"] - k * lw.DT < POSE
        caption = scene.get("pose_caption", scene["caption"]) if posing else scene["caption"]
        box = draw.textbbox((48, HEIGHT - 84), caption, font=font)
        frame = (box[0] - 18, box[1] - 14, box[2] + 18, box[3] + 14)
        draw.rounded_rectangle(frame, 10, (20, 24, 32, 205))
        draw.text((48, HEIGHT - 84), caption, font=font, fill=(255, 255, 255, 255))
        encoder.stdin.write(image.tobytes())
    encoder.stdin.close()
    encoder.wait()
    up = [bool(a.d.qpos[2] > 0.6 * a.height) for a in actors]
    ahead = np.mean([a.d.qpos[0] - p[0] for a, p in zip(actors, places, strict=True)])
    return f"{scene['caption']}: {sum(up)}/{len(up)} debout, {ahead:.2f} m"


def main(xml: Path, gait: Path, scenes: Path, out: Path) -> None:
    todo = json.loads(scenes.read_text())
    walk = json.loads(gait.read_text())
    with tempfile.TemporaryDirectory() as folder:
        pieces = [Path(folder) / f"{k}.mp4" for k in range(len(todo))]
        jobs = [(xml, walk, s, k, p) for k, (s, p) in enumerate(zip(todo, pieces, strict=True))]
        with mp.get_context("spawn").Pool(min(4, len(jobs))) as pool:
            for line in pool.imap(film, jobs):
                print(line, flush=True)
        listing = Path(folder) / "list.txt"
        listing.write_text("".join(f"file '{p}'\n" for p in pieces))
        subprocess.run(
            ["ffmpeg", "-y", "-loglevel", "error", "-f", "concat", "-safe", "0", "-i", str(listing),
             "-c", "copy", "-movflags", "+faststart", str(out)], check=True)  # fmt: skip


if __name__ == "__main__":
    main(*(Path(a) for a in sys.argv[1:5]))
