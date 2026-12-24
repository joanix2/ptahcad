"""Bi-directional evolutionary structural optimisation on a voxel grid (ADR-020).

Hard-kill BESO after Huang and Xie (2007, 2010): solve, rank the voxels by
their filtered strain energy, keep the best ones for the next volume, repeat
until the target volume is reached and the compliance stops changing.

* Voxels in ``keep`` (and the support and load regions) never leave.
* Voxels outside ``design`` (the domain minus the keep-out zones) never enter.
* Removed voxels get a sensitivity from the filter, so they can come back.
* Pieces cut off from the supports are dropped: they carry nothing and would
  make the stiffness matrix singular.
* Several load cases (ADR-023): each case is solved on its own and the
  sensitivities are added, so the design is the stiffest for all of them
  together (sum of the compliances).
* No member thinner than ``min_member`` (ADR-029): every voxel of a strand,
  sheet or rib thinner than that gets a ball of that diameter around it
  (``_thicken``), at each iteration once the target volume is reached and on
  the final design, so that BESO sees and pays for the added matter. Then no
  member thinner than two voxels (``_sturdy``). Stress, displacement and
  compliance are computed after that.
* Symmetry planes through the middle of the grid: the sensitivities are
  averaged with their mirror image, so the design stays symmetric.

The equilibrium is solved on the whole grid by the matrix-free multigrid of
``ptahcad.topology.multigrid``, warm-started from the previous iteration.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass, field

import numpy as np
from scipy import ndimage

from ptahcad.topology.fem import CORNERS
from ptahcad.topology.multigrid import GridSolver


@dataclass(frozen=True)
class Load:
    cells: np.ndarray  # bool grid: voxels whose nodes share the force
    force: tuple[float, float, float]  # newtons
    case: int = 0  # loads of the same case act together; cases act one at a time


@dataclass(frozen=True)
class Problem:
    """A design problem on a grid of ``shape`` voxels of side ``h`` (mm)."""

    shape: tuple[int, int, int]
    h: float
    origin: tuple[float, float, float]
    design: np.ndarray  # bool grid: voxels that may hold material
    keep: np.ndarray  # bool grid: voxels that always hold material
    fixed: np.ndarray  # bool grid: voxels whose nodes cannot move
    loads: tuple[Load, ...]
    volume: float  # target fraction of the design voxels
    modulus: float = 3500.0  # MPa
    poisson: float = 0.35
    filter_radius: float = 3.0  # mm: the smallest member is about this wide
    min_member: float = 0.0  # mm: no strand, sheet or rib thinner than this (0: two voxels)
    evolution: float = 0.03  # volume removed per iteration (ER)
    admission: float = 0.02  # most voxels added back per iteration (AR max)
    max_iterations: int = 80
    tolerance: float = 0.002  # compliance change that counts as converged
    symmetry: tuple[int, ...] = ()  # axes (0 x, 1 y, 2 z) normal to a mirror plane
    backend: str = "auto"  # numpy, torch, or auto (torch on a GPU when there is one)
    # bool grid: bodies screwed to the part, as stiff as it, that are not part of the design
    attached: np.ndarray | None = None


@dataclass
class Step:
    iteration: int
    compliance: float  # N.mm
    volume: float  # fraction of design voxels
    seconds: float
    cg_iterations: int
    case_compliance: tuple[float, ...] = ()  # one per load case, N.mm


@dataclass
class Outcome:
    solid: np.ndarray  # bool grid: the final design
    history: list[Step] = field(default_factory=list)
    converged: bool = False
    cancelled: bool = False
    stress: np.ndarray | None = None  # von Mises per voxel (MPa), 0 where void
    displacement: float = 0.0  # largest nodal displacement, mm
    problems: list[str] = field(default_factory=list)
    solver: dict[str, object] = field(default_factory=dict)  # backend, device, levels
    fixed_nodes: np.ndarray | None = None  # (nx+1, ny+1, nz+1) bool, nodes held in place
    forces: list[np.ndarray] = field(default_factory=list)  # nodal forces, one per case
    case_compliance: list[float] = field(default_factory=list)  # of the final design, N.mm
    thickened: int = 0  # voxels added so that no member is thinner than min_member
    thin_left: int = 0  # medial voxels still thinner (no room in the design), keep excluded


Progress = Callable[[Step, np.ndarray], bool]  # return False to stop


def _nodes(cells: np.ndarray) -> np.ndarray:
    """(nx+1, ny+1, nz+1) bool grid of the corners of the given voxels."""
    nx, ny, nz = cells.shape
    out = np.zeros((nx + 1, ny + 1, nz + 1), dtype=bool)
    for i, j, k in CORNERS.tolist():
        out[i : i + nx, j : j + ny, k : k + nz] |= cells
    return out


def _symmetrise(field: np.ndarray, axes: tuple[int, ...]) -> np.ndarray:
    for axis in axes:
        field = (field + np.flip(field, axis=axis)) / 2
    return field


def _kernel(radius_cells: float) -> np.ndarray:
    r = max(1, int(np.floor(radius_cells)))
    ax = np.arange(-r, r + 1)
    dx, dy, dz = np.meshgrid(ax, ax, ax, indexing="ij")
    w = radius_cells - np.sqrt(dx**2 + dy**2 + dz**2)
    return np.asarray(np.maximum(w, 0.0))


def _specks_removed(cells: np.ndarray, share: float = 0.05) -> np.ndarray:
    """``cells`` without the pieces under ``share`` of the largest one.

    Voxelising a thin ring can leave a lone voxel that only touches the rest by an edge:
    no design can join it, and it would hold a share of the load in the air.
    """
    labels, count = ndimage.label(cells)
    if count < 2:
        return cells
    sizes = np.bincount(labels.ravel())[1:]
    big = np.flatnonzero(sizes >= share * sizes.max()) + 1
    return np.asarray(np.isin(labels, big))


def _connected(solid: np.ndarray, anchors: np.ndarray) -> np.ndarray:
    """Voxels of solid that are face-connected to an anchor voxel."""
    labels, _ = ndimage.label(solid)
    good = np.unique(labels[anchors & solid])
    good = good[good > 0]
    return np.asarray(np.isin(labels, good) & solid)


def _bridged(
    solid: np.ndarray, before: np.ndarray, anchors: np.ndarray, loaded: np.ndarray
) -> np.ndarray:
    """``solid``, with the voxels just removed that still tied a load to the supports.

    A link can thin down to voxels that only share an edge, or be made idle by an attached
    body: the equations still hold, but the part would be in two pieces.
    """
    kept = _connected(solid, anchors)
    held = loaded & _connected(before, anchors)
    if not (held & ~kept).any():
        return solid
    removed = before & ~solid
    cube = np.ones((3, 3, 3), dtype=bool)
    for reach in (1, 2, 4):
        near = ndimage.binary_dilation(solid & ~kept, cube, iterations=reach)
        trial = solid | (near & removed)
        if not (held & ~_connected(trial, anchors)).any():
            return np.asarray(trial)
    return np.asarray(solid | removed)


def ball(diameter_cells: float) -> np.ndarray:
    """Voxels of a ball whose width, counted in voxels, is ``diameter_cells`` (at least 1)."""
    width = max(1, round(diameter_cells))
    ax = np.arange(width) - (width - 1) / 2  # voxel centres, on half voxels when even
    dx, dy, dz = np.meshgrid(ax, ax, ax, indexing="ij")
    r = max(diameter_cells, 1.0) / 2
    return np.asarray(dx**2 + dy**2 + dz**2 <= r * r + 1e-9)


def thickness(solid: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Medial voxels of the solid and the local width of the member there, in voxels.

    The distance to the nearest void is largest along the middle of each member (its
    medial axis). It is measured on a grid twice as fine, so that members of an even
    number of voxels are not read one voxel thinner: the width is (2 d - 1) / 2 with d in
    half voxels, exact for a slab to half a voxel. Corners and edges are not on the medial
    axis, so they are not counted as thin.
    """
    fine = np.pad(solid, 1).repeat(2, 0).repeat(2, 1).repeat(2, 2)
    dist = ndimage.distance_transform_edt(fine)
    nx, ny, nz = solid.shape
    # Of the 8 fine cells of a voxel, the deepest one.
    d = dist.reshape(nx + 2, 2, ny + 2, 2, nz + 2, 2).max(axis=(1, 3, 5))[1:-1, 1:-1, 1:-1]
    ridge = solid & (d >= ndimage.maximum_filter(d, size=3) - 1e-9)
    return np.asarray(ridge), np.asarray((2 * d - 1) / 2)


def thin_voxels(solid: np.ndarray, diameter_cells: float) -> np.ndarray:
    """Medial voxels of members narrower than ``diameter_cells`` (half a voxel of slack)."""
    ridge, width = thickness(solid)
    return np.asarray(ridge & (width < diameter_cells - 0.5 - 1e-9))


def _thicken(
    solid: np.ndarray,
    design: np.ndarray,
    forced: np.ndarray,
    diameter_cells: float,
    symmetry: tuple[int, ...],
) -> np.ndarray:
    """``solid`` with every member at least ``diameter_cells`` wide, where the design allows.

    Each voxel of a thinner member gets the ball of that diameter around it (four times
    at most, as a pass can leave a thin rim on a bulge). What the program asks to
    keep counts as solid but is not measured: it is exact geometry, added after.
    """
    out = solid
    b = ball(diameter_cells)
    for _ in range(4):
        thin = thin_voxels(out, diameter_cells) & ~forced
        if not thin.any():
            break
        out = out | (ndimage.binary_dilation(thin, b) & design)
        if symmetry:
            out = (_symmetrise(out.astype(float), symmetry) > 0) & design
    return np.asarray(out)


def _sturdy(
    solid: np.ndarray, design: np.ndarray, forced: np.ndarray, symmetry: tuple[int, ...]
) -> np.ndarray:
    """``solid`` without members thinner than two voxels, so that it can be printed.

    The filter only smooths the ranking: strands, sheets and bumps one voxel wide remain.
    Each of their voxels is completed to a block of 2 x 2 x 2, the one that needs the least
    new matter inside the design. Only the bumps go: one voxel high, on a single place. What
    the program asks to keep is not touched.
    """
    corners = [
        tuple(slice(c, c + n - 1) for c, n in zip(corner, solid.shape, strict=True))
        for corner in np.ndindex(2, 2, 2)
    ]
    # Of each block: how many voxels are missing, or 9 if the design does not hold them all.
    missing = np.zeros(tuple(n - 1 for n in solid.shape), dtype=np.int8)
    for corner in corners:
        missing += ~solid[corner]
    for corner in corners:
        missing[~design[corner]] = 9
    sound = forced & solid
    for corner in corners:
        sound[corner] |= missing == 0
    cube = np.ones((3, 3, 3), dtype=bool)
    beside = ndimage.binary_dilation(sound, cube)
    thin = np.zeros_like(solid)
    pieces, _ = ndimage.label(solid & ~sound, cube)
    for i, box in enumerate(ndimage.find_objects(pieces), start=1):
        around = tuple(slice(max(0, side.start - 1), side.stop + 1) for side in box)
        piece = pieces[around] == i
        contact = ndimage.binary_dilation(piece, cube) & sound[around]
        if ndimage.label(contact)[1] > 1 or (piece & ~beside[around]).any():
            thin[around] |= piece
    least = np.full(solid.shape, 9, dtype=np.int8)
    for corner in corners:
        least[corner] = np.minimum(least[corner], missing)
    out = sound | thin
    for corner in corners:
        chosen = thin[corner] & (missing == least[corner]) & (missing < 9)
        thin[corner] &= ~chosen  # each voxel asks for one block only
        for other in corners:
            out[other] |= chosen
    for axis in symmetry:
        first = [slice(None)] * 3
        first[axis] = slice(0, (solid.shape[axis] + 1) // 2)
        half = np.zeros_like(out)
        half[tuple(first)] = out[tuple(first)]
        out = half | sound | (np.flip(half, axis=axis) & design)
    return np.asarray(out)


def optimise(  # noqa: PLR0915 - the BESO loop reads best in one piece
    problem: Problem, progress: Progress | None = None
) -> Outcome:
    p = problem
    design = p.design | p.keep
    forced = p.keep | p.fixed
    loaded = np.zeros(p.shape, dtype=bool)
    load_cells = [_specks_removed(load.cells & (p.design | p.keep)) for load in p.loads]
    for cells in load_cells:
        loaded |= cells
    loaded &= design
    forced = (forced | loaded) & design
    n_design = int(design.sum())
    solid = design.copy()
    others = np.zeros(p.shape, dtype=bool) if p.attached is None else p.attached & ~design

    def matter(solid: np.ndarray) -> np.ndarray:
        """Everything that carries load: the design and the bodies that touch it."""
        whole = _connected(solid | others, p.fixed & design) if others.any() else solid
        return np.asarray(whole, dtype=float)

    kernel = _kernel(p.filter_radius / p.h)
    member = p.min_member / p.h  # in voxels
    weight = ndimage.convolve(design.astype(float), kernel, mode="constant")
    weight[weight == 0] = 1.0

    fixed_nodes = _nodes(p.fixed & design)
    cases: dict[int, np.ndarray] = {}
    for load, cells in zip(p.loads, load_cells, strict=True):
        nodes = _nodes(cells)
        count = int(nodes.sum())
        if count:
            force = cases.setdefault(load.case, np.zeros((*nodes.shape, 3)))
            force[nodes] += np.array(load.force) / count
    outcome = Outcome(solid)
    if not fixed_nodes.any():
        outcome.problems.append("no support: the fixed regions do not meet the domain")
        return outcome
    if not cases:
        outcome.problems.append("no load: the load regions do not meet the domain")
        return outcome
    forces = [cases[k] for k in sorted(cases)]
    outcome.fixed_nodes = fixed_nodes
    outcome.forces = forces
    solver = GridSolver(p.shape, p.h, p.modulus, p.poisson, p.backend)
    outcome.solver = {
        "backend": solver.xp.name,
        "device": solver.xp.device,
        "levels": solver.n_levels,
        "load_cases": len(forces),
    }

    # Mirror images share an orbit id, so that ties sort next to each other.
    flat = np.arange(solid.size).reshape(p.shape)
    orbit = flat.copy()
    for axis in p.symmetry:
        orbit = np.minimum(orbit, np.flip(orbit, axis=axis))
    volume = 1.0
    previous_alpha: np.ndarray | None = None
    warm: list[np.ndarray | None] = [None] * len(forces)
    for iteration in range(1, p.max_iterations + 1):
        started = time.perf_counter()
        solid = _connected(solid, p.fixed & design)
        density = matter(solid)
        energy = np.zeros(p.shape)
        compliances: list[float] = []
        cg = 0
        for case, force in enumerate(forces):
            # The energies are then exact to about 1e-4, and the weakest voxels the same.
            solution = solver.solve(density, fixed_nodes, force, warm[case], tol=1e-3)
            warm[case] = solution.u
            compliances.append(solution.compliance)
            cg += solution.cg_iterations
            energy += 0.5 * solver.element_energy(solution.u) * solid
        alpha = ndimage.convolve(energy, kernel, mode="constant") / weight
        alpha = _symmetrise(alpha, p.symmetry)
        if previous_alpha is not None:
            alpha = (alpha + previous_alpha) / 2
        previous_alpha = alpha
        step = Step(
            iteration,
            float(sum(compliances)),
            float(solid[design].sum()) / n_design,
            time.perf_counter() - started,
            cg,
            tuple(compliances),
        )
        outcome.history.append(step)
        if progress is not None and not progress(step, solid):
            outcome.cancelled = True
            break
        if _converged(outcome.history, p):
            outcome.converged = True
            break
        volume = max(p.volume, volume * (1 - p.evolution))
        before = solid
        solid = _update(solid, alpha, design, forced, round(volume * n_design), p.admission, orbit)
        if p.symmetry:
            # A budget or admission cut can split a mirrored pair: keep both halves.
            solid = _symmetrise(solid.astype(float), p.symmetry) > 0
            solid &= design
        solid = _bridged(solid, before, p.fixed & design, loaded)

    solid = _connected(solid, p.fixed & design)
    sturdy = _sturdy(solid, design, forced, p.symmetry)
    solid = _connected(_bridged(sturdy, solid | sturdy, p.fixed & design, loaded), p.fixed & design)
    if member > 2:
        thick = _connected(_thicken(solid, design, forced, member, p.symmetry), p.fixed & design)
        outcome.thickened = int((thick & ~solid).sum())
        solid = thick
    outcome.thin_left = int((thin_voxels(solid, max(member, 2.0)) & ~forced).sum())
    outcome.solid = solid
    if (loaded & ~solid).any():
        outcome.problems.append("a load is on material that nothing joins to the supports")
        return outcome
    if outcome.history:
        # Stress and displacement of the final design, worst case per voxel.
        density = matter(solid)
        stress = np.zeros(p.shape)
        for case, force in enumerate(forces):
            solution = solver.solve(density, fixed_nodes, force, warm[case], tol=1e-6)
            outcome.case_compliance.append(solution.compliance)
            stress = np.maximum(stress, solver.von_mises(solution.u) * solid)
            moving = _nodes(solid)
            outcome.displacement = max(
                outcome.displacement,
                float(np.linalg.norm(solution.u[moving], axis=1).max(initial=0.0)),
            )
        outcome.stress = stress
    return outcome


def _converged(history: list[Step], p: Problem, n: int = 5) -> bool:
    if len(history) < 2 * n or abs(history[-1].volume - p.volume) > 0.005:
        return False
    recent = sum(s.compliance for s in history[-n:])
    before = sum(s.compliance for s in history[-2 * n : -n])
    return abs(recent - before) / recent < p.tolerance


def _update(  # noqa: PLR0917 - internal helper of optimise()
    solid: np.ndarray,
    alpha: np.ndarray,
    design: np.ndarray,
    forced: np.ndarray,
    target: int,
    admission: float,
    orbit: np.ndarray | None = None,
) -> np.ndarray:
    """Keep the ``target`` design voxels of highest sensitivity, admitting few new ones."""
    free = design & ~forced
    budget = max(0, target - int(forced.sum()))
    if orbit is None:
        order = np.argsort(-alpha[free], kind="stable")
    else:
        order = np.lexsort((orbit[free], -alpha[free]))
    free_idx = np.flatnonzero(free.ravel())[order]
    chosen = free_idx[:budget]
    was_solid = solid.ravel()[chosen]
    limit = max(1, int(admission * design.sum()))
    if (~was_solid).sum() > limit:
        added = chosen[~was_solid][:limit]
        kept_pool = free_idx[solid.ravel()[free_idx]]
        kept = kept_pool[: budget - len(added)]
        chosen = np.concatenate([added, kept])
    out = forced.copy().ravel()
    out[chosen] = True
    return out.reshape(solid.shape)
