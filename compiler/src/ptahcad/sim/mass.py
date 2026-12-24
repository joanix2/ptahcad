"""Mass properties of instances and rigid bodies, from materials and solids."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from fractions import Fraction
from typing import Any

from ptahcad import diagnostics as diag
from ptahcad.backends.build123d.mass import volume_properties
from ptahcad.diagnostics import Diagnostic
from ptahcad.ir.model import SystemModel
from ptahcad.ir.transform import Mat3, Transform, Vec3
from ptahcad.semantic import evaluate as ev
from ptahcad.semantic.builtins import CONSTANTS
from ptahcad.semantic.typed import SymbolKind, TCall, TLet, TPart, TRef, TypedProgram

# A component with a lumped mass and no envelope is a point mass; MuJoCo needs a
# positive inertia, so it is given that of a solid sphere of this radius.
POINT_MASS_RADIUS = 0.001


@dataclass(frozen=True, slots=True)
class MassProperties:
    mass: float  # kg
    centre: Vec3  # m, in the frame the properties are expressed in
    inertia: Mat3  # kg m^2, about the centre

    def to_json(self) -> dict[str, Any]:
        return {
            "mass_kg": round(self.mass, 12),
            "centre_m": [round(v, 12) for v in self.centre],
            "inertia_kg_m2": [[round(v, 15) for v in row] for row in self.inertia],
        }


def _scaled(m: Mat3, k: float) -> Mat3:
    return tuple(tuple(v * k for v in row) for row in m)  # type: ignore[return-value]


def material_of(program: TypedProgram, part: TPart) -> tuple[str, float] | None:
    """('density', kg/m^3) or ('lumped', kg), or None when the part declares no material."""
    expr = part.material
    if expr is None:
        return None
    lookup = ev.program_lookup(program.definitions, {})
    while isinstance(expr, TRef) and expr.symbol.kind is SymbolKind.LET:
        definition = program.definitions[expr.symbol.qualified]
        assert isinstance(definition, TLet)
        expr = definition.value
    if isinstance(expr, TRef):
        value = CONSTANTS[expr.symbol.name].value
        assert isinstance(value, Fraction)
        return ("density", float(value))
    assert isinstance(expr, TCall)
    ((_, argument),) = expr.arguments
    assert not isinstance(argument, tuple)
    number = ev.evaluate_with(argument, lookup)
    assert isinstance(number, Fraction | float)
    return ("density" if expr.function == "density" else "lumped", float(number))


def part_masses(
    program: TypedProgram, parts: Mapping[str, TPart], solids: Mapping[str, Any]
) -> tuple[dict[str, MassProperties], list[Diagnostic]]:
    """Mass properties of each part, in the part's own frame."""
    out: dict[str, MassProperties] = {}
    problems: list[Diagnostic] = []
    for name, part in parts.items():
        material = material_of(program, part)
        solid = solids.get(name)
        if material is None:
            problems.append(
                diag.error(
                    "E_SIM_NO_MATERIAL",
                    f"'{name}' has no material, so its mass is unknown",
                    part.symbol.span,
                    hint="add 'material = PLA' (or density(...)), or 'material = lumped(9g)' "
                    "for a purchased component",
                )
            )
            continue
        kind, value = material
        if value <= 0:
            problems.append(
                diag.error(
                    "E_SIM_NO_MASS",
                    f"'{name}' has a non-positive {'density' if kind == 'density' else 'mass'}",
                    part.material.span if part.material is not None else part.symbol.span,
                )
            )
            continue
        if solid is None:
            if kind == "density":
                problems.append(
                    diag.error(
                        "E_SIM_NO_GEOMETRY",
                        f"'{name}' has a density but no geometry to integrate it over",
                        part.symbol.span,
                        hint="give it a geometry, or use lumped(<mass>)",
                    )
                )
                continue
            i = 2 / 5 * value * POINT_MASS_RADIUS**2
            out[name] = MassProperties(value, (0.0, 0.0, 0.0), ((i, 0, 0), (0, i, 0), (0, 0, i)))
            problems.append(
                diag.warning(
                    "W_SIM_POINT_MASS",
                    f"'{name}' has no envelope: modelled as a point mass at its origin",
                    part.symbol.span,
                )
            )
            continue
        props = volume_properties(solid)
        density = value if kind == "density" else value / props.volume
        out[name] = MassProperties(
            density * props.volume, props.centre, _scaled(props.inertia, density)
        )
    return out, problems


def _apply(t: Transform, p: MassProperties) -> MassProperties:
    r = t.rotation
    rt = tuple(zip(*r, strict=True))
    rotated = tuple(
        tuple(
            sum(r[i][a] * p.inertia[a][b] * rt[b][j] for a in range(3) for b in range(3))
            for j in range(3)
        )
        for i in range(3)
    )
    return MassProperties(p.mass, t.apply(p.centre), rotated)  # type: ignore[arg-type]


def combine(items: list[MassProperties]) -> MassProperties:
    total = sum(i.mass for i in items)
    centre = tuple(sum(i.mass * i.centre[k] for i in items) / total for k in range(3))
    inertia = [[0.0] * 3 for _ in range(3)]
    for item in items:
        d = [item.centre[k] - centre[k] for k in range(3)]
        dd = sum(v * v for v in d)
        for a in range(3):
            for b in range(3):
                shift = item.mass * ((dd if a == b else 0.0) - d[a] * d[b])
                inertia[a][b] += item.inertia[a][b] + shift
    return MassProperties(total, centre, tuple(tuple(row) for row in inertia))  # type: ignore[arg-type]


def body_masses(
    model: SystemModel,
    instance_parts: Mapping[str, str],
    masses: Mapping[str, MassProperties],
    frames: Mapping[str, Transform],
) -> dict[str, MassProperties]:
    """Combined properties of each rigid body, in that body's frame (``frames[body id]``)."""
    out: dict[str, MassProperties] = {}
    for body in model.bodies:
        inverse = frames[body.id].inverse()
        items = [
            _apply(inverse @ model.rest[m], masses[instance_parts[m]])
            for m in body.members
            if instance_parts[m] in masses
        ]
        if items:
            out[body.id] = combine(items)
    return out
