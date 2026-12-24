"""From a typed ``generate`` block to an optimised, printable shape (ADR-020).

The regions are ordinary Solid expressions: they are lowered and realised by
the CAD backend, tessellated, then voxelised on a grid that covers the
domain. BESO removes material where it carries little strain energy; the
voxels are smoothed into a surface, the exact keep shapes are added back and
the keep-out shapes cut out.

What the result means: the stiffest shape found for the given volume under
these loads, for a linear elastic isotropic material. It is not a strength
certificate: the reported stress is a linear estimate on a voxel model, not a
check against a printed part's failure.
"""

from __future__ import annotations

import math
import struct
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from fractions import Fraction
from typing import Any

import numpy as np
from scipy import ndimage

from ptahcad import diagnostics as diag
from ptahcad.diagnostics import Diagnostic
from ptahcad.geometry.ir import Profile
from ptahcad.geometry.lower import lower_solid
from ptahcad.semantic import evaluate as ev
from ptahcad.semantic.typed import (
    SymbolKind,
    TExpr,
    TGenerate,
    TLet,
    TList,
    TRef,
    TTuple,
    TypedProgram,
)
from ptahcad.topology.beso import Load, Problem, Step, optimise
from ptahcad.topology.surface import Mesh, smooth_surface, vertex_values, voxel_surface, voxelize

MM_PER_M = 1000.0
TARGET_VOXELS = 15_000  # default resolution: about this many voxels in the domain's box
MAX_VOXELS = 200_000
NOZZLE_MM = 0.4  # default nozzle of the printer (ADR-029)
LINES_PER_MEMBER = 5  # thinnest member, in nozzle widths, when min_member is not given
PA_PER_MPA = 1e6


@dataclass
class Region:
    role: str  # domain, keep, avoid, fixed, load
    mesh: Mesh
    force: tuple[float, float, float] | None = None  # newtons, for loads
    case: int = 0  # load case, for loads


@dataclass
class GenerateResult:
    name: str
    regions: list[Region] = field(default_factory=list)
    history: list[Step] = field(default_factory=list)
    mesh: Mesh | None = None
    stress: np.ndarray | None = None  # von Mises at each vertex, MPa
    converged: bool = False
    cancelled: bool = False
    stats: dict[str, Any] = field(default_factory=dict)
    diagnostics: tuple[Diagnostic, ...] = ()

    @property
    def ok(self) -> bool:
        return self.mesh is not None and not diag.has_errors(self.diagnostics)

    def summary(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "ok": self.ok,
            "converged": self.converged,
            "cancelled": self.cancelled,
            "stats": self.stats,
            "history": [
                {
                    "iteration": s.iteration,
                    "compliance_nmm": s.compliance,
                    "volume_fraction": s.volume,
                    "seconds": s.seconds,
                }
                for s in self.history
            ],
        }


class _BadValueError(Exception):
    def __init__(self, diagnostic: Diagnostic) -> None:
        self.diagnostic = diagnostic


def _resolve(program: TypedProgram, expr: TExpr) -> TExpr:
    """Follow references to lets, so that lists and tuples can be taken apart."""
    seen = 0
    while isinstance(expr, TRef) and expr.symbol.kind is SymbolKind.LET and seen < 64:
        definition = program.definitions.get(expr.symbol.qualified)
        if not isinstance(definition, TLet) or not isinstance(
            definition.value, TList | TTuple | TRef
        ):
            break
        expr = definition.value
        seen += 1
    return expr


def _items(program: TypedProgram, expr: TExpr | None) -> tuple[TExpr, ...]:
    if expr is None:
        return ()
    resolved = _resolve(program, expr)
    if isinstance(resolved, TList):
        return resolved.items
    return (expr,)


def _case_items(program: TypedProgram, expr: TExpr) -> tuple[TExpr, ...]:
    """The loads of one case: a load, or a list of loads."""
    resolved = _resolve(program, expr)
    if isinstance(resolved, TList):
        return resolved.items
    return (expr,)


def _axis(expr: TExpr, lookup: Callable[[str], ev.Value | None]) -> int:
    """0, 1 or 2 for a symmetry plane given by its normal X, Y or Z."""
    try:
        value = ev.evaluate_with(expr, lookup)
    except ev.EvalError as exc:
        raise _BadValueError(diag.error(exc.code, exc.message, exc.span)) from None
    parts = (
        [float(v) for v in value if isinstance(v, Fraction | float)]
        if isinstance(value, tuple)
        else []
    )
    nonzero = [i for i, v in enumerate(parts) if abs(v) > 1e-12]
    if len(parts) != 3 or len(nonzero) != 1:
        raise _BadValueError(
            diag.error(
                "E_GENERATE_BAD_VALUE",
                "a symmetry plane is given by its normal: X, Y or Z",
                expr.span,
            )
        )
    return nonzero[0]


def _number(expr: TExpr, lookup: Callable[[str], ev.Value | None], name: str) -> Fraction | float:
    try:
        value = ev.evaluate_with(expr, lookup)
    except ev.EvalError as exc:
        raise _BadValueError(diag.error(exc.code, exc.message, exc.span)) from None
    if not isinstance(value, Fraction | float) or isinstance(value, bool):
        raise _BadValueError(  # pragma: no cover - the checker types the fields
            diag.error("E_GENERATE_BAD_VALUE", f"field '{name}' is not a number", expr.span)
        )
    return value


def _vector(expr: TExpr, lookup: Callable[[str], ev.Value | None]) -> tuple[float, float, float]:
    try:
        value = ev.evaluate_with(expr, lookup)
    except ev.EvalError as exc:
        raise _BadValueError(diag.error(exc.code, exc.message, exc.span)) from None
    if not isinstance(value, tuple) or len(value) != 3:  # pragma: no cover - typed
        raise _BadValueError(diag.error("E_GENERATE_BAD_VALUE", "not a vector", expr.span))
    x, y, z = (float(v) for v in value if isinstance(v, Fraction | float))
    return (x, y, z)


def _mesh(
    program: TypedProgram,
    expr: TExpr,
    what: str,
    assignment: Mapping[str, ev.Value],
    profiles: Mapping[str, Profile],
) -> Mesh:
    from ptahcad.backends.build123d import realise  # noqa: PLC0415 - optional backend

    lowered = lower_solid(program, expr, what, assignment, profiles)
    if lowered.shape is None:
        raise _BadValueError(lowered.diagnostics[0])
    realised = realise(lowered.shape)
    if realised.part is None:
        raise _BadValueError(realised.diagnostics[0])
    vertices, triangles = realised.part.tessellate(0.02, 0.2)
    v = np.array([[p.X, p.Y, p.Z] for p in vertices], dtype=float)
    f = np.array(triangles, dtype=np.int64).reshape(-1, 3)
    # OpenCascade tessellates face by face: weld the shared edges into one closed mesh.
    _, first, inverse = np.unique(
        np.round(v / 1e-5).astype(np.int64), axis=0, return_index=True, return_inverse=True
    )
    f = inverse.reshape(-1)[f]
    f = f[(f[:, 0] != f[:, 1]) & (f[:, 1] != f[:, 2]) & (f[:, 2] != f[:, 0])]
    return Mesh(v[first], f)


def _contact(region: np.ndarray, design: np.ndarray) -> np.ndarray:
    """Design voxels inside the region, or touching it if the region is thinner than a voxel."""
    inside: np.ndarray = region & design
    if inside.any():
        return inside
    out: np.ndarray = np.asarray(ndimage.binary_dilation(region, iterations=1) & design)
    return out


def make_generate(  # noqa: PLR0915 - one linear recipe, easier to read whole
    program: TypedProgram,
    block: TGenerate,
    assignment: Mapping[str, ev.Value] | None = None,
    profiles: Mapping[str, Profile] | None = None,
    progress: Callable[[Step, np.ndarray, GenerateResult], bool] | None = None,
    *,
    dry_run: bool = False,
    backend: str = "auto",
    verify: bool = False,
) -> GenerateResult:
    """Optimise the block; with ``dry_run``, stop after building the regions and the grid.

    ``backend`` picks the array library of the solver (numpy, torch, or auto:
    torch on a CUDA GPU when there is one). ``verify`` solves the final voxels
    again with CalculiX, when it is installed (ADR-023).
    """
    name = block.symbol.name
    values = dict(assignment or {})
    sketches = dict(profiles or {})
    result = GenerateResult(name)
    lookup = ev.program_lookup(program.definitions, values)
    started = time.perf_counter()
    try:
        domain_expr = block.field("domain")
        assert domain_expr is not None  # the checker requires it
        domain = _mesh(program, domain_expr, f"{name}.domain", values, sketches)
        result.regions.append(Region("domain", domain))
        keep = [
            _mesh(program, e, f"{name}.keep", values, sketches)
            for e in _items(program, block.field("keep"))
        ]
        avoid = [
            _mesh(program, e, f"{name}.avoid", values, sketches)
            for e in _items(program, block.field("avoid"))
        ]
        attached = [
            _mesh(program, e, f"{name}.attached", values, sketches)
            for e in _items(program, block.field("attached"))
        ]
        fixed = [
            _mesh(program, e, f"{name}.fixed", values, sketches)
            for e in _items(program, block.field("fixed"))
        ]
        loads: list[tuple[Mesh, tuple[float, float, float], int]] = []
        if block.field("cases") is not None:
            load_exprs = [
                (e, case)
                for case, group in enumerate(_items(program, block.field("cases")))
                for e in _case_items(program, group)
            ]
        else:
            load_exprs = [(e, 0) for e in _items(program, block.field("loads"))]
        for e, case in load_exprs:
            pair = _resolve(program, e)
            if not isinstance(pair, TTuple) or len(pair.items) != 2:
                raise _BadValueError(
                    diag.error(
                        "E_GENERATE_BAD_VALUE",
                        "write each load as (region, (Fx, Fy, Fz))",
                        e.span,
                    )
                )
            region = _mesh(program, pair.items[0], f"{name}.load", values, sketches)
            loads.append((region, _vector(pair.items[1], lookup), case))
        result.regions += [Region("keep", m) for m in keep]
        result.regions += [Region("avoid", m) for m in avoid]
        result.regions += [Region("attached", m) for m in attached]
        result.regions += [Region("fixed", m) for m in fixed]
        result.regions += [Region("load", m, f, c) for m, f, c in loads]
        symmetry = tuple(_axis(e, lookup) for e in _items(program, block.field("symmetry")))

        volume_expr = block.field("volume")
        assert volume_expr is not None
        volume = float(_number(volume_expr, lookup, "volume"))
        if not 0 < volume <= 1:
            raise _BadValueError(
                diag.error(
                    "E_GENERATE_BAD_VALUE",
                    f"volume is a fraction of the domain, from 0 to 1; got {volume:g}",
                    volume_expr.span,
                )
            )
        lo = domain.vertices.min(axis=0)
        hi = domain.vertices.max(axis=0)
        size = hi - lo
        voxel_expr = block.field("voxel")
        if voxel_expr is not None:
            h = float(_number(voxel_expr, lookup, "voxel")) * MM_PER_M
        else:
            h = float((np.prod(size) / TARGET_VOXELS) ** (1 / 3))
            h = max(0.1, round(h * 20) / 20)
        if h <= 0:
            raise _BadValueError(
                diag.error("E_GENERATE_BAD_VALUE", "voxel must be positive", block.symbol.span)
            )
        shape = tuple(max(1, math.ceil(s / h)) for s in size)
        n_cells = shape[0] * shape[1] * shape[2]
        if n_cells > MAX_VOXELS:
            raise _BadValueError(
                diag.error(
                    "E_GENERATE_BAD_VALUE",
                    f"{n_cells} voxels is too many (at most {MAX_VOXELS}); use a larger voxel",
                    (voxel_expr or block).span,
                )
            )
        grid_shape = (int(shape[0]), int(shape[1]), int(shape[2]))
        # Centre the grid on the domain's box.
        origin = (lo + hi) / 2 - h * np.array(grid_shape) / 2

        def vox(m: Mesh) -> np.ndarray:
            return voxelize(m, grid_shape, h, origin)

        design = vox(domain)
        for m in avoid:
            design &= ~vox(m)
        if not design.any():
            raise _BadValueError(
                diag.error(
                    "E_GENERATE_FAILED",
                    f"generate '{name}': the domain holds no voxel (voxel {h:g} mm)",
                    block.symbol.span,
                )
            )
        keep_cells = np.zeros(grid_shape, dtype=bool)
        for m in keep:
            keep_cells |= vox(m) & design
        attached_cells = np.zeros(grid_shape, dtype=bool)
        for m in attached:
            attached_cells |= vox(m) & ~design
        fixed_cells = np.zeros(grid_shape, dtype=bool)
        for m in fixed:
            fixed_cells |= _contact(vox(m), design)
        load_list = tuple(Load(_contact(vox(m), design), f, c) for m, f, c in loads)

        def number(field_name: str, default: float, scale: float = 1.0) -> float:
            e = block.field(field_name)
            return default if e is None else float(_number(e, lookup, field_name)) * scale

        modulus = number("modulus", 3.5e9) / PA_PER_MPA
        poisson = number("poisson", 0.35)
        # Defaults are in the final unit (mm); a given value is in metres, hence the scale.
        radius = number("min_member", 1.5 * h, MM_PER_M)
        # The thinnest member the printer makes well: five lines of the nozzle by default
        # (two walls of two lines and a bit), or min_member when the program gives one.
        nozzle = number("nozzle", NOZZLE_MM, MM_PER_M)
        member = radius if block.field("min_member") is not None else LINES_PER_MEMBER * nozzle
        iterations = int(number("iterations", 80))
        if not (0 <= poisson < 0.5) or modulus <= 0 or radius <= 0 or nozzle <= 0 or iterations < 1:
            raise _BadValueError(
                diag.error(
                    "E_GENERATE_BAD_VALUE",
                    "modulus, min_member and nozzle must be positive, poisson in [0, 0.5),"
                    " iterations at least 1",
                    block.symbol.span,
                )
            )
        problem = Problem(
            shape=grid_shape,
            h=h,
            origin=(float(origin[0]), float(origin[1]), float(origin[2])),
            design=design,
            keep=keep_cells,
            attached=attached_cells if attached else None,
            fixed=fixed_cells,
            loads=load_list,
            volume=volume,
            modulus=modulus,
            poisson=poisson,
            filter_radius=max(radius, 1.5 * h),
            min_member=member,
            max_iterations=iterations,
            symmetry=symmetry,
            backend=backend,
        )
    except _BadValueError as exc:
        result.diagnostics = (exc.diagnostic,)
        return result

    result.stats = {
        "voxel_mm": h,
        "grid": list(grid_shape),
        "origin_mm": [float(o) for o in origin],
        "design_voxels": int(design.sum()),
        "keep_voxels": int(keep_cells.sum()),
        "attached_voxels": int(attached_cells.sum()),
        "fixed_voxels": int(fixed_cells.sum()),
        "load_voxels": [int(load.cells.sum()) for load in load_list],
        "load_cases": len({load.case for load in load_list}),
        "symmetry": ["xyz"[a] for a in symmetry],
        "nozzle_mm": nozzle,
        # Members thinner than two voxels cannot be told apart from noise: never below.
        "min_member_mm": max(member, 2 * h),
    }
    if dry_run:
        return result

    def relay(step: Step, solid: np.ndarray) -> bool:
        result.history.append(step)
        return progress is None or progress(step, solid, result)

    outcome = optimise(problem, relay)
    result.stats["solver"] = outcome.solver
    result.history = outcome.history
    result.converged = outcome.converged
    result.cancelled = outcome.cancelled
    found: list[Diagnostic] = [
        diag.error("E_GENERATE_FAILED", f"generate '{name}': {p}", block.symbol.span)
        for p in outcome.problems
    ]
    if not outcome.problems:
        mesh, notes = smooth_surface(outcome.solid, h, origin, keep, avoid, domain=domain)
        if block.field("min_member") is not None and member < 2 * h:
            notes.append(
                f"members are at least two voxels ({2 * h:g} mm), thicker than the"
                f" {member:g} mm asked; use a smaller voxel for thinner members"
            )
        if outcome.thin_left:
            notes.append(
                f"{outcome.thin_left} voxels stay thinner than {max(member, 2 * h):g} mm,"
                " where the domain or a keep-out zone leaves no room"
            )
        found += [
            diag.warning("W_GENERATE_NOTE", f"generate '{name}': {n}", block.symbol.span)
            for n in notes
        ]
        if not outcome.converged and not outcome.cancelled:
            found.append(
                diag.warning(
                    "W_GENERATE_NOTE",
                    f"generate '{name}': stopped after {iterations} iterations without"
                    " converging; raise 'iterations' or the volume",
                    block.symbol.span,
                )
            )
        result.mesh = mesh
        if outcome.stress is not None:
            result.stress = vertex_values(mesh, outcome.stress, outcome.solid, h, origin)
        first = outcome.history[0].compliance if outcome.history else 0.0
        last = float(sum(outcome.case_compliance))
        result.stats |= {
            "solid_voxels": int(outcome.solid.sum()),
            "volume_fraction": float(outcome.solid[design].sum() / design.sum()),
            "target_volume": volume,
            "compliance_full_nmm": first,
            "compliance_nmm": last,
            "max_von_mises_mpa": float(outcome.stress.max()) if outcome.stress is not None else 0,
            "max_displacement_mm": outcome.displacement,
            "thickened_voxels": outcome.thickened,
            "thin_voxels_left": outcome.thin_left,
            "case_compliance_nmm": outcome.case_compliance,
            "modulus_mpa": modulus,
            "poisson": poisson,
            "mesh_volume_mm3": mesh.volume,
            "triangles": len(mesh.faces),
            "seconds": time.perf_counter() - started,
        }
        if verify and outcome.fixed_nodes is not None and not outcome.cancelled:
            from ptahcad.topology import calculix  # noqa: PLC0415

            checked = calculix.check(
                outcome.solid | attached_cells,
                h,
                origin,
                outcome.fixed_nodes,
                outcome.forces,
                modulus,
                poisson,
            )
            result.stats["calculix"] = checked.summary()
            if not checked.ran:
                found.append(
                    diag.warning(
                        "W_GENERATE_NOTE",
                        f"generate '{name}': no CalculiX check: {checked.problem}",
                        block.symbol.span,
                    )
                )
        material = block.field("material")
        if material is not None:
            density = float(ev.evaluate_with(material, lookup))  # type: ignore[arg-type]
            result.stats["mass_g"] = density * mesh.volume * 1e-9 * 1000
    result.diagnostics = tuple(found)
    return result


def preview_mesh(solid: np.ndarray, h: float, origin: Any) -> Mesh:
    """A quick surface of the current voxels, for showing the run as it goes."""
    return voxel_surface(solid, h, np.asarray(origin), blur=0.6)


def stl_bytes(mesh: Mesh, name: str = "ptahcad") -> bytes:
    """Binary STL of a mesh in millimetres."""
    tri = mesh.vertices[mesh.faces].astype(np.float32)
    normals = np.cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0])
    lengths = np.linalg.norm(normals, axis=1, keepdims=True)
    lengths[lengths == 0] = 1
    normals = (normals / lengths).astype(np.float32)
    header = name.encode("ascii", "replace")[:80].ljust(80, b" ")
    record = np.zeros(len(tri), dtype=[("n", "<f4", 3), ("v", "<f4", (3, 3)), ("a", "<u2")])
    record["n"] = normals
    record["v"] = tri
    return header + struct.pack("<I", len(tri)) + record.tobytes()
