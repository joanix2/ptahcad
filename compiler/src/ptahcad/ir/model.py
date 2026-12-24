"""System IR core: component definitions with typed interfaces, instances,
mates (fixed / revolute / prismatic), derived rigid bodies and placement.

Positions are never written by the author: every instance is placed by
chaining interface frames from the ground through the mates. Interface frames
are local to their component and their Z axis points *outward*; a mate puts
two frames face to face (origins coincident, Z axes opposite), optionally
moved by the joint coordinate.

The canonical model is plain frozen dataclasses; nothing here depends on a
graph library or a CAD kernel (ADR-014).
"""

from __future__ import annotations

import difflib
import math
from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any

from ptahcad import diagnostics as diag
from ptahcad.diagnostics import Diagnostic
from ptahcad.ir.quantity import Quantity
from ptahcad.ir.transform import FLIP, Transform
from ptahcad.units import ANGLE, LENGTH, Dimension

IR_FORMAT_VERSION = 1


class InterfaceKind(StrEnum):
    MOUNT = "mount"  # rigid attachment face
    SHAFT = "shaft"  # rotating output or pin; rotation about its Z axis
    BORE = "bore"  # receives a shaft
    RAIL = "rail"  # linear guide along its Z axis
    CARRIAGE = "carriage"  # rides on a rail


class MateKind(StrEnum):
    FIXED = "fixed"
    REVOLUTE = "revolute"
    PRISMATIC = "prismatic"


# Interface kinds each mate accepts, as an unordered pair.
_COMPATIBLE: dict[MateKind, frozenset[InterfaceKind]] = {
    MateKind.FIXED: frozenset({InterfaceKind.MOUNT}),
    MateKind.REVOLUTE: frozenset({InterfaceKind.SHAFT, InterfaceKind.BORE}),
    MateKind.PRISMATIC: frozenset({InterfaceKind.RAIL, InterfaceKind.CARRIAGE}),
}
_COORDINATE: dict[MateKind, Dimension | None] = {
    MateKind.FIXED: None,
    MateKind.REVOLUTE: ANGLE,
    MateKind.PRISMATIC: LENGTH,
}


# ---- definitions -----------------------------------------------------------


@dataclass(frozen=True, slots=True)
class InterfaceDef:
    name: str
    kind: InterfaceKind
    frame: Transform  # local to the component, Z outward
    actuated: bool = False  # a motor output drives whatever joint uses this interface
    doc: str = ""


@dataclass(frozen=True, slots=True)
class ComponentDef:
    """A reusable component: purchased (servo, board) or generated (printed link)."""

    name: str
    interfaces: tuple[InterfaceDef, ...]
    category: str = "purchased"
    properties: Mapping[str, Quantity] = field(default_factory=dict)
    doc: str = ""

    def interface(self, name: str) -> InterfaceDef | None:
        for i in self.interfaces:
            if i.name == name:
                return i
        return None


@dataclass(frozen=True, slots=True)
class InterfaceRef:
    instance: str
    interface: str

    def __str__(self) -> str:
        return f"{self.instance}.{self.interface}"


class InstanceHandle:
    """Returned by :meth:`Assembly.add`; ``handle.shaft`` names an interface."""

    def __init__(self, instance_id: str, definition: ComponentDef) -> None:
        self._id = instance_id
        self._definition = definition

    @property
    def id(self) -> str:
        return self._id

    def __getattr__(self, name: str) -> InterfaceRef:
        if name.startswith("_"):
            raise AttributeError(name)
        return InterfaceRef(self._id, name)

    def __getitem__(self, name: str) -> InterfaceRef:
        return InterfaceRef(self._id, name)


@dataclass(frozen=True, slots=True)
class Instance:
    id: str
    definition: ComponentDef


@dataclass(frozen=True, slots=True)
class Mate:
    id: str
    kind: MateKind
    parent: InterfaceRef
    child: InterfaceRef
    limits: tuple[Quantity, Quantity] | None = None
    # A coupled joint: its coordinate is ``ratio * follows`` (gear, rack, belt).
    follows: str | None = None
    ratio: float = 1.0
    # A fixed mate: the child turned by this angle (rad) about the mate axis.
    turn: float = 0.0


@dataclass(frozen=True, slots=True)
class RigidBody:
    id: str
    members: tuple[str, ...]  # instance ids, in declaration order
    grounded: bool


@dataclass(frozen=True, slots=True)
class Relation:
    """A typed edge of the system graph."""

    source: str
    kind: str  # instance_of | exposes | belongs_to | connected_by | drives
    target: str


@dataclass(frozen=True, slots=True)
class PoseResult:
    placements: Mapping[str, Transform]
    diagnostics: tuple[Diagnostic, ...]

    @property
    def ok(self) -> bool:
        return not diag.has_errors(self.diagnostics)


# ---- the built model -------------------------------------------------------


@dataclass(frozen=True, slots=True)
class SystemModel:
    name: str
    instances: tuple[Instance, ...]
    mates: tuple[Mate, ...]
    ground: InterfaceRef | None
    bodies: tuple[RigidBody, ...]
    rest: Mapping[str, Transform]  # instance id -> world placement at q = 0
    relations: tuple[Relation, ...]
    dof: int | None  # None when loops make the count unknown
    diagnostics: tuple[Diagnostic, ...]

    @property
    def ok(self) -> bool:
        return not diag.has_errors(self.diagnostics)

    @property
    def joints(self) -> tuple[Mate, ...]:
        return tuple(m for m in self.mates if m.kind is not MateKind.FIXED)

    def instance(self, instance_id: str) -> Instance:
        for i in self.instances:
            if i.id == instance_id:
                return i
        raise KeyError(instance_id)

    def body_of(self, instance_id: str) -> RigidBody:
        for b in self.bodies:
            if instance_id in b.members:
                return b
        raise KeyError(instance_id)

    def interface_frame(
        self, ref: InterfaceRef, placements: Mapping[str, Transform] | None = None
    ) -> Transform:
        """World frame of an interface (at rest unless ``placements`` is given)."""
        where = self.rest if placements is None else placements
        definition = self.instance(ref.instance).definition.interface(ref.interface)
        if definition is None:
            raise KeyError(str(ref))
        return where[ref.instance] @ definition.frame

    @property
    def free_joints(self) -> tuple[Mate, ...]:
        """Joints whose coordinate is chosen, not derived from another joint."""
        return tuple(m for m in self.joints if m.follows is None)

    def coordinates(self, values: Mapping[str, float]) -> dict[str, float]:
        """Every joint coordinate (SI), the coupled ones derived from their leaders."""
        joints = {m.id: m for m in self.joints}
        out: dict[str, float] = {}

        def value(name: str) -> float:
            if name not in out:
                m = joints[name]
                out[name] = (
                    m.ratio * value(m.follows) if m.follows is not None else values.get(name, 0.0)
                )
            return out[name]

        for m in self.joints:
            value(m.id)
        return out

    def pose(self, coordinates: Mapping[str, Quantity]) -> PoseResult:
        """Forward kinematics: world placements for the given joint coordinates."""
        problems: list[Diagnostic] = []
        joints = {m.id: m for m in self.joints}
        values: dict[str, float] = {}
        for name, value in coordinates.items():
            joint = joints.get(name)
            if joint is None:
                problems.append(
                    _error(
                        "E_IR_POSE_UNKNOWN_JOINT",
                        f"'{name}' is not a joint of '{self.name}'",
                        (name,),
                        _did_you_mean(name, joints),
                    )
                )
                continue
            if joint.follows is not None:
                problems.append(
                    _error(
                        "E_IR_POSE_COUPLED",
                        f"joint '{name}' follows '{joint.follows}' and cannot be set",
                        (name,),
                        f"set '{_leader(joint, joints)}' instead",
                    )
                )
                continue
            expected = _COORDINATE[joint.kind]
            if value.dimension != expected:
                problems.append(
                    _error(
                        "E_IR_POSE_DIMENSION",
                        f"joint '{name}' takes {expected.name() if expected else '-'}, "
                        f"got {value.dimension.name()}",
                        (name,),
                    )
                )
                continue
            if joint.limits is not None:
                lo, hi = joint.limits
                if not lo.si <= value.si <= hi.si:
                    problems.append(
                        _error(
                            "E_IR_POSE_OUT_OF_LIMITS",
                            f"joint '{name}' = {value} is outside [{lo}, {hi}]",
                            (name,),
                        )
                    )
                    continue
            values[name] = float(value.si)
        if problems or not self.ok:
            return PoseResult({}, tuple(problems))
        values = self.coordinates(values)
        for m in self.joints:
            if m.follows is None or m.limits is None:
                continue
            lo, hi = m.limits
            if not float(lo.si) - 1e-12 <= values[m.id] <= float(hi.si) + 1e-12:
                problems.append(
                    _error(
                        "E_IR_POSE_OUT_OF_LIMITS",
                        f"joint '{m.id}' = {Quantity(values[m.id], lo.dimension)}, driven by "
                        f"'{_leader(m, joints)}', is outside [{lo}, {hi}]",
                        (m.id,),
                    )
                )
        if problems:
            return PoseResult({}, tuple(problems))
        placements, loop_problems = _place(self.instances, self.mates, self.ground, values)
        return PoseResult(placements, tuple(loop_problems))

    def to_json(self) -> dict[str, Any]:
        return {
            "format_version": IR_FORMAT_VERSION,
            "name": self.name,
            "definitions": [
                {
                    "name": d.name,
                    "category": d.category,
                    "interfaces": [
                        {
                            "name": i.name,
                            "kind": i.kind.value,
                            "actuated": i.actuated,
                            "frame": i.frame.to_json(),
                        }
                        for i in d.interfaces
                    ],
                    "properties": {k: str(v) for k, v in sorted(d.properties.items())},
                }
                for d in _unique_definitions(self.instances)
            ],
            "instances": [{"id": i.id, "definition": i.definition.name} for i in self.instances],
            "mates": [
                {
                    "id": m.id,
                    "kind": m.kind.value,
                    "parent": str(m.parent),
                    "child": str(m.child),
                    "limits": [str(m.limits[0]), str(m.limits[1])] if m.limits else None,
                    **({"follows": m.follows, "ratio": m.ratio} if m.follows else {}),
                    **({"turn": m.turn} if m.turn else {}),
                }
                for m in self.mates
            ],
            "ground": str(self.ground) if self.ground else None,
            "bodies": [
                {"id": b.id, "members": list(b.members), "grounded": b.grounded}
                for b in self.bodies
            ],
            "rest": {k: v.to_json() for k, v in sorted(self.rest.items())},
            "relations": sorted([r.source, r.kind, r.target] for r in self.relations),
            "dof": self.dof,
            "diagnostics": [d.to_json() for d in self.diagnostics],
        }


# ---- builder ---------------------------------------------------------------


class Assembly:
    """Collects declarations; :meth:`build` validates them and derives the model.

    Errors are collected as diagnostics instead of raised, so that one call
    reports every problem of a generated assembly at once.
    """

    def __init__(self, name: str) -> None:
        self.name = name
        self._instances: list[Instance] = []
        self._mates: list[Mate] = []
        self._grounds: list[InterfaceRef] = []
        self._problems: list[Diagnostic] = []
        # Instances and mates have separate namespaces (as links and joints in URDF).
        self._ids: dict[str, set[str]] = {"instance": set(), "mate": set()}

    def _claim(self, ident: str, namespace: str, what: str) -> bool:
        if ident in self._ids[namespace]:
            self._problems.append(
                _error("E_IR_DUPLICATE_ID", f"{what} id '{ident}' is already used", (ident,))
            )
            return False
        self._ids[namespace].add(ident)
        return True

    def add(self, instance_id: str, definition: ComponentDef) -> InstanceHandle:
        if self._claim(instance_id, "instance", "instance"):
            self._instances.append(Instance(instance_id, definition))
        return InstanceHandle(instance_id, definition)

    def ground(self, ref: InterfaceRef) -> None:
        self._grounds.append(ref)

    def fix(
        self, mate_id: str, parent: InterfaceRef, child: InterfaceRef, *, turn: float = 0.0
    ) -> None:
        self._mate(mate_id, MateKind.FIXED, parent, child, None, turn=turn)

    def revolute(
        self,
        joint_id: str,
        parent: InterfaceRef,
        child: InterfaceRef,
        limits: tuple[Quantity, Quantity],
        *,
        follows: str | None = None,
        ratio: float = 1.0,
    ) -> None:
        self._mate(joint_id, MateKind.REVOLUTE, parent, child, limits, follows=follows, ratio=ratio)

    def prismatic(
        self,
        joint_id: str,
        parent: InterfaceRef,
        child: InterfaceRef,
        limits: tuple[Quantity, Quantity],
        *,
        follows: str | None = None,
        ratio: float = 1.0,
    ) -> None:
        self._mate(
            joint_id, MateKind.PRISMATIC, parent, child, limits, follows=follows, ratio=ratio
        )

    def _mate(
        self,
        ident: str,
        kind: MateKind,
        parent: InterfaceRef,
        child: InterfaceRef,
        limits: tuple[Quantity, Quantity] | None,
        *,
        follows: str | None = None,
        ratio: float = 1.0,
        turn: float = 0.0,
    ) -> None:
        if self._claim(ident, "mate", f"{kind.value} mate"):
            self._mates.append(Mate(ident, kind, parent, child, limits, follows, ratio, turn))

    def build(self) -> SystemModel:
        problems = list(self._problems)
        instances = {i.id: i for i in self._instances}
        valid_mates = [m for m in self._mates if _check_mate(m, instances, problems)]
        # Instances whose mate was rejected are already reported: do not cascade.
        rejected = {
            ref.instance for m in self._mates if m not in valid_mates for ref in (m.parent, m.child)
        }
        _check_reuse(valid_mates, problems)
        _check_couplings(valid_mates, problems)

        ground = None
        if not self._grounds:
            problems.append(
                _error(
                    "E_IR_NO_GROUND",
                    f"assembly '{self.name}' has no ground",
                    (self.name,),
                    "call ground(<instance>.<mount interface>)",
                )
            )
        elif len(self._grounds) > 1:
            problems.append(
                _error(
                    "E_IR_MULTIPLE_GROUND",
                    "assembly is grounded more than once: "
                    + ", ".join(str(g) for g in self._grounds),
                    tuple(str(g) for g in self._grounds),
                    "ground one interface and attach the rest with fix(...)",
                )
            )
        elif _check_ref(self._grounds[0], instances, problems, "ground"):
            g = self._grounds[0]
            definition = instances[g.instance].definition.interface(g.interface)
            assert definition is not None
            if definition.kind is not InterfaceKind.MOUNT:
                problems.append(
                    _error(
                        "E_IR_INTERFACE_KIND",
                        f"ground needs a mount interface, '{g}' is a {definition.kind.value}",
                        (str(g),),
                    )
                )
            else:
                ground = g

        bodies = _bodies(self._instances, valid_mates, ground)
        for m in valid_mates:
            if m.kind is MateKind.FIXED:
                continue
            a = _body_id(bodies, m.parent.instance)
            if a == _body_id(bodies, m.child.instance):
                problems.append(
                    _error(
                        "E_IR_SAME_BODY_JOINT",
                        f"joint '{m.id}' connects two instances of the same rigid body '{a}'; "
                        "it can never move",
                        (m.id, a),
                    )
                )

        placements: dict[str, Transform] = {}
        loops = 0
        if ground is not None:
            placements, loop_problems = _place(self._instances, valid_mates, ground, {})
            problems.extend(loop_problems)
            loops = len(valid_mates) - _tree_edges(self._instances, valid_mates, ground)
            for inst in self._instances:
                if inst.id not in placements and inst.id not in rejected:
                    problems.append(
                        _error(
                            "E_IR_NOT_ATTACHED",
                            f"'{inst.id}' is not attached to the grounded assembly, so it "
                            "has no position and would not move with any joint",
                            (inst.id,),
                            "attach it with fix(...) or a joint to a placed instance",
                        )
                    )
        dof: int | None = None
        if ground is not None and loops == 0:
            # Joints of the grounded assembly only; detached parts are reported above.
            dof = sum(
                1
                for m in valid_mates
                if m.kind is not MateKind.FIXED
                and m.follows is None
                and m.parent.instance in placements
                and m.child.instance in placements
            )
        elif loops > 0:
            problems.append(
                diag.warning(
                    "W_IR_LOOP_NOT_ANALYSED",
                    f"assembly has {loops} closed loop(s); mobility is not computed",
                )
            )

        relations = _relations(self._instances, valid_mates, bodies)
        return SystemModel(
            name=self.name,
            instances=tuple(self._instances),
            mates=tuple(valid_mates),
            ground=ground,
            bodies=tuple(bodies),
            rest=placements,
            relations=tuple(relations),
            dof=dof,
            diagnostics=tuple(problems),
        )


# ---- validation -----------------------------------------------------------


def _error(
    code: str, message: str, subjects: tuple[str, ...] = (), hint: str | None = None
) -> Diagnostic:
    return diag.error(code, message, hint=hint, subjects=subjects)


def _did_you_mean(name: str, candidates: Mapping[str, object]) -> str | None:
    close = difflib.get_close_matches(name, sorted(candidates), n=1, cutoff=0.6)
    return f"did you mean '{close[0]}'?" if close else None


def _check_ref(
    ref: InterfaceRef, instances: Mapping[str, Instance], problems: list[Diagnostic], role: str
) -> bool:
    inst = instances.get(ref.instance)
    if inst is None:
        problems.append(
            _error(
                "E_IR_UNKNOWN_INSTANCE",
                f"{role} refers to unknown instance '{ref.instance}'",
                (str(ref),),
                _did_you_mean(ref.instance, instances),
            )
        )
        return False
    if inst.definition.interface(ref.interface) is None:
        names = {i.name: i for i in inst.definition.interfaces}
        problems.append(
            _error(
                "E_IR_UNKNOWN_INTERFACE",
                f"'{inst.definition.name}' has no interface '{ref.interface}' "
                f"(available: {', '.join(sorted(names)) or 'none'})",
                (str(ref),),
                _did_you_mean(ref.interface, names),
            )
        )
        return False
    return True


def _check_mate(m: Mate, instances: Mapping[str, Instance], problems: list[Diagnostic]) -> bool:
    ok = _check_ref(m.parent, instances, problems, f"mate '{m.id}'")
    ok = _check_ref(m.child, instances, problems, f"mate '{m.id}'") and ok
    if not ok:
        return False
    if m.parent.instance == m.child.instance:
        problems.append(
            _error("E_IR_SELF_MATE", f"mate '{m.id}' connects '{m.parent.instance}' to itself")
        )
        return False
    pk = instances[m.parent.instance].definition.interface(m.parent.interface)
    ck = instances[m.child.instance].definition.interface(m.child.interface)
    assert pk is not None
    assert ck is not None
    allowed = _COMPATIBLE[m.kind]
    pair = {pk.kind, ck.kind}
    if not pair <= allowed or (len(allowed) == 2 and len(pair) != 2):
        expected = " + ".join(sorted(k.value for k in allowed))
        if len(allowed) == 1:
            expected = f"{expected} + {expected}"
        problems.append(
            _error(
                "E_IR_INTERFACE_KIND",
                f"{m.kind.value} mate '{m.id}' needs {expected}, got "
                f"{pk.kind.value} ({m.parent}) + {ck.kind.value} ({m.child})",
                (m.id,),
            )
        )
        return False
    expected_dim = _COORDINATE[m.kind]
    if expected_dim is not None:
        if m.limits is None:
            problems.append(_error("E_IR_JOINT_LIMITS", f"joint '{m.id}' has no limits", (m.id,)))
            return False
        lo, hi = m.limits
        if lo.dimension != expected_dim or hi.dimension != expected_dim:
            problems.append(
                _error(
                    "E_IR_JOINT_LIMITS",
                    f"limits of {m.kind.value} joint '{m.id}' must be {expected_dim.name()}",
                    (m.id,),
                )
            )
            return False
        if not lo.si < hi.si:
            problems.append(
                _error(
                    "E_IR_JOINT_LIMITS",
                    f"joint '{m.id}' has empty limits [{lo}, {hi}]",
                    (m.id,),
                )
            )
            return False
        if not lo.si <= 0 <= hi.si:
            problems.append(
                _error(
                    "E_IR_JOINT_LIMITS",
                    f"limits of joint '{m.id}' must contain the rest position 0",
                    (m.id,),
                )
            )
            return False
    return True


def _check_reuse(mates: list[Mate], problems: list[Diagnostic]) -> None:
    used: dict[InterfaceRef, str] = {}
    for m in mates:
        for ref in (m.parent, m.child):
            first = used.get(ref)
            if first is not None:
                problems.append(
                    _error(
                        "E_IR_INTERFACE_REUSED",
                        f"interface '{ref}' is used by both '{first}' and '{m.id}'",
                        (str(ref), first, m.id),
                    )
                )
            else:
                used[ref] = m.id


# ---- derivations ------------------------------------------------------------


def _bodies(
    instances: list[Instance], mates: list[Mate], ground: InterfaceRef | None
) -> list[RigidBody]:
    parent = {i.id: i.id for i in instances}

    def find(x: str) -> str:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    for m in mates:
        if m.kind is MateKind.FIXED:
            a, b = find(m.parent.instance), find(m.child.instance)
            if a != b:
                parent[b] = a
    groups: dict[str, list[str]] = {}
    for i in instances:
        groups.setdefault(find(i.id), []).append(i.id)
    out = []
    for members in groups.values():
        grounded = ground is not None and ground.instance in members
        out.append(RigidBody(f"body:{members[0]}", tuple(members), grounded))
    return out


def _body_id(bodies: list[RigidBody], instance_id: str) -> str:
    for b in bodies:
        if instance_id in b.members:
            return b.id
    raise KeyError(instance_id)  # pragma: no cover


def _check_couplings(mates: list[Mate], problems: list[Diagnostic]) -> None:
    joints = {m.id: m for m in mates}
    for m in mates:
        if m.follows is None:
            continue
        leader = joints.get(m.follows)
        if m.kind is MateKind.FIXED or leader is None or leader.kind is MateKind.FIXED:
            problems.append(
                _error(
                    "E_IR_COUPLING",
                    f"joint '{m.id}' follows '{m.follows}', which is not a revolute or "
                    "prismatic joint of this assembly"
                    if m.kind is not MateKind.FIXED
                    else f"fixed mate '{m.id}' cannot follow another joint",
                    (m.id,),
                )
            )
            continue
        if not math.isfinite(m.ratio):
            problems.append(
                _error("E_IR_COUPLING", f"joint '{m.id}': ratio is not finite", (m.id,))
            )
            continue
        seen = {m.id}
        current: Mate | None = leader
        while current is not None and current.follows is not None:
            if current.id in seen:
                problems.append(
                    _error(
                        "E_IR_COUPLING",
                        f"joint '{m.id}' is part of a cycle of coupled joints",
                        (m.id,),
                        "one joint of the chain must be free",
                    )
                )
                break
            seen.add(current.id)
            current = joints.get(current.follows)


def _leader(m: Mate, joints: Mapping[str, Mate]) -> str:
    """The free joint at the head of a chain of coupled joints."""
    seen = {m.id}
    while m.follows is not None and m.follows in joints and m.follows not in seen:
        seen.add(m.follows)
        m = joints[m.follows]
    return m.id


def _motion(kind: MateKind, value: float, turn: float = 0.0) -> Transform:
    if kind is MateKind.REVOLUTE:
        return Transform.rotate((0.0, 0.0, 1.0), value)
    if kind is MateKind.PRISMATIC:
        return Transform.translate(0.0, 0.0, value)
    if turn:
        return Transform.rotate((0.0, 0.0, 1.0), turn)
    return Transform.identity()


def _adjacency(mates: list[Mate] | tuple[Mate, ...]) -> dict[str, list[Mate]]:
    adj: dict[str, list[Mate]] = {}
    for m in mates:
        adj.setdefault(m.parent.instance, []).append(m)
        adj.setdefault(m.child.instance, []).append(m)
    return adj


def _tree_edges(instances: list[Instance], mates: list[Mate], ground: InterfaceRef) -> int:
    adj = _adjacency(mates)
    seen = {ground.instance}
    stack = [ground.instance]
    edges = 0
    while stack:
        current = stack.pop()
        for m in adj.get(current, []):
            other = m.child.instance if m.parent.instance == current else m.parent.instance
            if other not in seen:
                seen.add(other)
                edges += 1
                stack.append(other)
    # Mates outside the grounded component are neither tree edges nor loops of it.
    outside = sum(1 for m in mates if m.parent.instance not in seen)
    return edges + outside


def _place(
    instances: tuple[Instance, ...] | list[Instance],
    mates: tuple[Mate, ...] | list[Mate],
    ground: InterfaceRef | None,
    values: Mapping[str, float],
    tol: float = 1e-9,
) -> tuple[dict[str, Transform], list[Diagnostic]]:
    """Breadth-first placement from the ground; non-tree mates are checked for closure."""
    if ground is None:
        return {}, []
    defs = {i.id: i.definition for i in instances}

    def frame(ref: InterfaceRef) -> Transform:
        d = defs[ref.instance].interface(ref.interface)
        assert d is not None
        return d.frame

    placements: dict[str, Transform] = {
        ground.instance: FLIP @ frame(ground).inverse(),
    }
    adj = _adjacency(mates)
    queue = [ground.instance]
    used: set[str] = set()
    problems: list[Diagnostic] = []
    while queue:
        current = queue.pop(0)
        for m in adj.get(current, []):
            if m.id in used:
                continue
            used.add(m.id)
            motion = _motion(m.kind, values.get(m.id, 0.0), m.turn)
            if m.parent.instance == current:
                other = m.child.instance
                world = (
                    placements[current] @ frame(m.parent) @ motion @ FLIP @ frame(m.child).inverse()
                )
            else:
                other = m.parent.instance
                world = (
                    placements[current]
                    @ frame(m.child)
                    @ FLIP
                    @ motion.inverse()
                    @ frame(m.parent).inverse()
                )
            if other in placements:
                if not placements[other].close_to(world, tol):
                    problems.append(
                        _error(
                            "E_IR_LOOP_MISMATCH",
                            f"mate '{m.id}' closes a loop but its interfaces do not coincide "
                            f"(offset {_distance(placements[other], world) * 1000:.3f} mm)",
                            (m.id,),
                            "the loop is over-constrained at this configuration",
                        )
                    )
                continue
            placements[other] = world
            queue.append(other)
    return placements, problems


def _distance(a: Transform, b: Transform) -> float:
    return float(
        sum((x - y) ** 2 for x, y in zip(a.translation, b.translation, strict=True)) ** 0.5
    )


def _relations(
    instances: list[Instance], mates: list[Mate], bodies: list[RigidBody]
) -> list[Relation]:
    out: list[Relation] = []
    for inst in instances:
        out.append(Relation(f"instance:{inst.id}", "instance_of", f"def:{inst.definition.name}"))
        for i in inst.definition.interfaces:
            out.append(Relation(f"instance:{inst.id}", "exposes", f"interface:{inst.id}.{i.name}"))
        out.append(Relation(f"instance:{inst.id}", "belongs_to", _body_id(bodies, inst.id)))
    defs = {i.id: i.definition for i in instances}
    for m in mates:
        if m.kind is MateKind.FIXED:
            continue
        for ref in (m.parent, m.child):
            out.append(Relation(_body_id(bodies, ref.instance), "connected_by", f"joint:{m.id}"))
            interface = defs[ref.instance].interface(ref.interface)
            if interface is not None and interface.actuated:
                out.append(Relation(f"instance:{ref.instance}", "drives", f"joint:{m.id}"))
    return out


def _unique_definitions(instances: tuple[Instance, ...]) -> list[ComponentDef]:
    seen: dict[str, ComponentDef] = {}
    for i in instances:
        seen.setdefault(i.definition.name, i.definition)
    return [seen[k] for k in sorted(seen)]
