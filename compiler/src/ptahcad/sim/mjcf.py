"""MJCF (MuJoCo XML) generation from a lowered assembly (milestone 5, ADR-008).

Each rigid body of the System IR becomes one ``<body>``; its frame is the rest
placement of its first member. Bodies are nested breadth-first from the
grounded body, which is fixed to the world. Each joint lives in the body it
moves, with its axis and anchor taken from the parent interface frame at rest,
so that MuJoCo's joint coordinate equals the System IR's coordinate. The output
is deterministic: the same assembly always gives the same bytes.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass, field
from xml.sax.saxutils import quoteattr

from ptahcad import diagnostics as diag
from ptahcad.assembly import LoweredAssembly
from ptahcad.diagnostics import Diagnostic
from ptahcad.ir.model import Mate, MateKind, RigidBody
from ptahcad.ir.transform import Mat3, Transform, Vec3
from ptahcad.sim.mass import MassProperties, body_masses

MJCF_TIMESTEP = 0.001  # s
GRAVITY = -9.81  # m/s^2, along world -Z
# Default gains of the position actuators that stand in for servos. They are
# placeholders chosen for stability, not datasheet values (see ADR-008).
DEFAULT_KP = 1.0  # N m / rad (or N / m)
DEFAULT_KV = 0.01  # N m s / rad (or N s / m)


@dataclass(frozen=True, slots=True)
class MjcfJoint:
    name: str
    kind: str  # hinge | slide
    body: str  # MJCF body that it moves
    actuated: bool
    range: tuple[float, float] | None  # SI


@dataclass(frozen=True, slots=True)
class MjcfModel:
    xml: str
    bodies: tuple[str, ...]  # body ids, parents before children
    frames: Mapping[str, Transform]  # body id -> world frame at rest
    first_member: Mapping[str, str]  # body id -> instance whose placement is the body frame
    joints: tuple[MjcfJoint, ...]
    meshes: tuple[str, ...]  # part names, one STL each
    mass: float  # kg, sum over every body


def _num(v: float) -> str:
    text = f"{round(v, 12):.12g}"
    return "0" if text in {"-0", "0"} else text


def _vec(v: Vec3 | tuple[float, ...]) -> str:
    return " ".join(_num(x) for x in v)


def quaternion(m: Mat3) -> tuple[float, float, float, float]:
    """(w, x, y, z) of a rotation matrix, with w >= 0 (Shepperd's method)."""
    trace = m[0][0] + m[1][1] + m[2][2]
    if trace > 0:
        s = math.sqrt(trace + 1.0) * 2
        q = (s / 4, (m[2][1] - m[1][2]) / s, (m[0][2] - m[2][0]) / s, (m[1][0] - m[0][1]) / s)
    elif m[0][0] > m[1][1] and m[0][0] > m[2][2]:
        s = math.sqrt(1.0 + m[0][0] - m[1][1] - m[2][2]) * 2
        q = ((m[2][1] - m[1][2]) / s, s / 4, (m[0][1] + m[1][0]) / s, (m[0][2] + m[2][0]) / s)
    elif m[1][1] > m[2][2]:
        s = math.sqrt(1.0 + m[1][1] - m[0][0] - m[2][2]) * 2
        q = ((m[0][2] - m[2][0]) / s, (m[0][1] + m[1][0]) / s, s / 4, (m[1][2] + m[2][1]) / s)
    else:
        s = math.sqrt(1.0 + m[2][2] - m[0][0] - m[1][1]) * 2
        q = ((m[1][0] - m[0][1]) / s, (m[0][2] + m[2][0]) / s, (m[1][2] + m[2][1]) / s, s / 4)
    return q if q[0] >= 0 else (-q[0], -q[1], -q[2], -q[3])


def _placement(t: Transform) -> str:
    return f"pos={quoteattr(_vec(t.translation))} quat={quoteattr(_vec(quaternion(t.rotation)))}"


def _tree(
    bodies: tuple[RigidBody, ...], joints: tuple[Mate, ...], body_of: Mapping[str, str]
) -> tuple[list[str], dict[str, tuple[str, Mate]], list[Mate]]:
    """Breadth-first order from the ground, each body's (parent, joint), and loop joints."""
    ground = next(b.id for b in bodies if b.grounded)
    order = [ground]
    parent: dict[str, tuple[str, Mate]] = {}
    loops: list[Mate] = []
    used: set[str] = set()
    k = 0
    while k < len(order):
        current = order[k]
        k += 1
        for j in joints:
            if j.id in used:
                continue
            a, b = body_of[j.parent.instance], body_of[j.child.instance]
            if current not in (a, b):
                continue
            used.add(j.id)
            other = b if a == current else a
            if other in order:
                loops.append(j)
                continue
            parent[other] = (current, j)
            order.append(other)
    return order, parent, loops


@dataclass
class _Writer:
    """Writes the ``<body>`` tree; collects joints and actuators on the way."""

    lowered: LoweredAssembly
    meshes: Mapping[str, str]
    frames: Mapping[str, Transform]
    inertials: Mapping[str, MassProperties]
    parent: Mapping[str, tuple[str, Mate]]
    gains: tuple[float, float]
    joints: list[MjcfJoint] = field(default_factory=list)
    actuators: list[str] = field(default_factory=list)

    def __post_init__(self) -> None:
        model = self.lowered.model
        assert model is not None
        self.model = model
        self.parts = {i: p.symbol.name for i, p in self.lowered.parts.items()}
        self.body_of = {m: b.id for b in model.bodies for m in b.members}
        self.members = {b.id: b.members for b in model.bodies}
        self.children: dict[str, list[str]] = {}
        for body_id, (up, _) in self.parent.items():
            self.children.setdefault(up, []).append(body_id)

    def joint(self, body_id: str, mate: Mate) -> str:
        interface = self.model.interface_frame(mate.parent)
        axis, anchor = interface.z_axis, interface.translation
        if self.body_of[mate.parent.instance] == body_id:
            axis = (-axis[0], -axis[1], -axis[2])  # the parent side moves: opposite sense
        local = self.frames[body_id].inverse()
        kind = "hinge" if mate.kind is MateKind.REVOLUTE else "slide"
        limits = (float(mate.limits[0].si), float(mate.limits[1].si)) if mate.limits else None
        definitions = (
            self.model.instance(r.instance).definition.interface(r.interface)
            for r in (mate.parent, mate.child)
        )
        actuated = any(d is not None and d.actuated for d in definitions)
        self.joints.append(MjcfJoint(mate.id, kind, body_id, actuated, limits))
        attrs = [
            f"name={quoteattr(mate.id)}",
            f'type="{kind}"',
            f"pos={quoteattr(_vec(local.apply(anchor)))}",
            f"axis={quoteattr(_vec(local.apply_direction(axis)))}",
        ]
        if limits is not None:
            attrs.append(f'limited="true" range="{_num(limits[0])} {_num(limits[1])}"')
        if actuated:
            kp, kv = self.gains
            ctrl = f' ctrlrange="{_num(limits[0])} {_num(limits[1])}"' if limits else ""
            self.actuators.append(
                f"    <position name={quoteattr('servo:' + mate.id)} joint={quoteattr(mate.id)} "
                f'kp="{_num(kp)}" kv="{_num(kv)}"{ctrl}/>'
            )
        return "<joint " + " ".join(attrs) + "/>"

    def body(self, body_id: str, depth: int) -> list[str]:
        pad = "  " * depth
        frame = self.frames[body_id]
        up = self.frames[self.parent[body_id][0]] if body_id in self.parent else Transform()
        lines = [f"{pad}<body name={quoteattr(body_id)} {_placement(up.inverse() @ frame)}>"]
        if body_id in self.parent:
            lines.append(f"{pad}  {self.joint(body_id, self.parent[body_id][1])}")
        if body_id in self.inertials:
            p = self.inertials[body_id]
            i = p.inertia
            full = (i[0][0], i[1][1], i[2][2], i[0][1], i[0][2], i[1][2])
            lines.append(
                f'{pad}  <inertial pos="{_vec(p.centre)}" mass="{_num(p.mass)}" '
                f'fullinertia="{_vec(full)}"/>'
            )
        for m in self.members[body_id]:
            part = self.parts[m]
            if part in self.meshes:
                offset = frame.inverse() @ self.model.rest[m]
                lines.append(
                    f'{pad}  <geom name={quoteattr(m)} type="mesh" mesh={quoteattr(part)} '
                    f"{_placement(offset)}/>"
                )
        for child in self.children.get(body_id, []):
            lines.extend(self.body(child, depth + 1))
        lines.append(f"{pad}</body>")
        return lines


def to_mjcf(
    lowered: LoweredAssembly,
    masses: Mapping[str, MassProperties],
    meshes: Mapping[str, str],
    *,
    kp: float = DEFAULT_KP,
    kv: float = DEFAULT_KV,
) -> tuple[MjcfModel | None, list[Diagnostic]]:
    """MJCF for ``lowered``; ``masses`` and ``meshes`` (part -> STL file name) are by part."""
    model = lowered.model
    assert model is not None
    problems: list[Diagnostic] = []
    instance_parts = {i: p.symbol.name for i, p in lowered.parts.items()}
    body_of = {m: b.id for b in model.bodies for m in b.members}
    order, parent, loops = _tree(model.bodies, model.joints, body_of)
    for j in loops:
        problems.append(
            diag.error(
                "E_SIM_LOOP",
                f"joint '{j.id}' closes a kinematic loop; MJCF export of loops "
                "(equality constraints) is not implemented",
                subjects=(j.id,),
            )
        )
    frames = {b.id: model.rest[b.members[0]] for b in model.bodies}
    inertials = body_masses(model, instance_parts, masses, frames)
    for body in model.bodies:
        if not body.grounded and (body.id not in inertials or inertials[body.id].mass <= 0):
            problems.append(
                diag.error(
                    "E_SIM_NO_MASS",
                    f"movable body '{body.id}' has no mass",
                    subjects=body.members,
                )
            )
    if problems:
        return None, problems

    writer = _Writer(lowered, meshes, frames, inertials, parent, (kp, kv))
    world = writer.body(order[0], 2)
    used_meshes = sorted({p for p in instance_parts.values() if p in meshes})
    xml = [
        f"<mujoco model={quoteattr(lowered.name)}>",
        "  <!-- Generated by ptahcad; do not edit. Units: SI (m, kg, s, rad). -->",
        '  <compiler angle="radian" meshdir="meshes" inertiafromgeom="false" autolimits="true"/>',
        f'  <option timestep="{_num(MJCF_TIMESTEP)}" gravity="0 0 {_num(GRAVITY)}" '
        'integrator="implicitfast"/>',
        "  <asset>",
        *(
            f'    <mesh name={quoteattr(p)} file={quoteattr(meshes[p])} scale="0.001 0.001 0.001"/>'
            for p in used_meshes
        ),
        "  </asset>",
        "  <worldbody>",
        *world,
        "  </worldbody>",
    ]
    coupled = [m for m in model.joints if m.follows is not None]
    if coupled:  # gear and rack couplings: q_follower = ratio * q_leader
        xml += [
            "  <equality>",
            *(
                f"    <joint joint1={quoteattr(m.id)} joint2={quoteattr(m.follows or '')} "
                f'polycoef="0 {_num(m.ratio)} 0 0 0"/>'
                for m in coupled
            ),
            "  </equality>",
        ]
    if writer.actuators:
        xml += ["  <actuator>", *writer.actuators, "  </actuator>"]
    xml.append("</mujoco>")
    return (
        MjcfModel(
            "\n".join(xml) + "\n",
            tuple(order),
            frames,
            {b.id: b.members[0] for b in model.bodies},
            tuple(writer.joints),
            tuple(used_meshes),
            sum(p.mass for p in inertials.values()),
        ),
        [],
    )
