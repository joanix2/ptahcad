"""Matrix-free multigrid, load cases, symmetry and the CalculiX check (ADR-023)."""

from __future__ import annotations

import numpy as np
import pytest
from scipy import ndimage

from ptahcad.topology import Load, Problem, calculix, multigrid, optimise
from ptahcad.topology.fem import Grid, Solver, elasticity, element_stiffness


def _structure(shape: tuple[int, int, int], seed: int = 0) -> np.ndarray:
    """A smooth random solid, clamped end and tip kept, in one face-connected piece."""
    rng = np.random.default_rng(seed)
    field = ndimage.gaussian_filter(rng.random(shape), 1.5)
    solid = field > np.quantile(field, 0.4)
    solid[:2] = True
    solid[-2:] = True
    labels, _ = ndimage.label(solid)
    return np.asarray(labels == labels[0, 0, 0])


def _cantilever(shape: tuple[int, int, int]) -> tuple[np.ndarray, np.ndarray]:
    nx, ny, nz = shape
    fixed = np.zeros((nx + 1, ny + 1, nz + 1), dtype=bool)
    fixed[0] = True
    force = np.zeros((nx + 1, ny + 1, nz + 1, 3))
    force[-1, :, :, 2] = -10.0 / ((ny + 1) * (nz + 1))
    return fixed, force


def _assembled_compliance(solid: np.ndarray, force: np.ndarray) -> float:
    """The same problem with the assembled solver of ADR-020."""
    nx, ny, nz = solid.shape
    grid = Grid(solid.shape, 1.0, np.zeros(3), np.argwhere(solid))
    ids = np.arange((nx + 1) * (ny + 1) * (nz + 1))
    i = ids % (nx + 1)
    j = (ids // (nx + 1)) % (ny + 1)
    k = ids // ((nx + 1) * (ny + 1))
    end = ids[i == nx]
    vectors = force[i[end], j[end], k[end]]
    solution = Solver(grid, 2100.0, 0.35).solve(ids[i == 0], end, vectors, tol=1e-10)
    return solution.compliance


def test_transfers_are_transposes_and_coarse_operators_are_galerkin() -> None:
    xp = multigrid.make_backend("numpy")
    fine, coarse = (5, 5, 3), (3, 3, 2)
    n_coarse = 3 * int(np.prod(coarse))
    p = np.zeros((3 * int(np.prod(fine)), n_coarse))
    for col in range(n_coarse):
        e = np.zeros(n_coarse)
        e[col] = 1
        p[:, col] = multigrid.prolong(e.reshape(3, *coarse), fine, xp).ravel()
    r = np.random.default_rng(1).random((3, *fine))
    assert np.allclose(multigrid.restrict(r, coarse, xp).ravel(), p.T @ r.ravel())

    shape = (4, 4, 2)
    density = np.random.default_rng(2).random(shape)
    ke = element_stiffness(1.0, elasticity(2100.0, 0.35))
    a = multigrid._assemble(shape, density.reshape(-1, 1, 1) * ke[None]).toarray()
    # The assembled matrix is node-major; the transfers work component-major.
    nodes = int(np.prod([n + 1 for n in shape]))
    perm = np.arange(3 * nodes).reshape(nodes, 3).T.ravel()
    a_cm = a[np.ix_(perm, perm)]
    coarse_nodes = int(np.prod([n // 2 + 1 for n in shape]))
    q = np.zeros((3 * nodes, 3 * coarse_nodes))
    for col in range(3 * coarse_nodes):
        e = np.zeros(3 * coarse_nodes)
        e[col] = 1
        q[:, col] = multigrid.prolong(e.reshape(3, 3, 3, 2), (5, 5, 3), xp).ravel()
    galerkin = q.T @ a_cm @ q
    free = np.zeros((shape[0] + 1, shape[1] + 1, shape[2] + 1), dtype=bool)
    kmat = multigrid._galerkin_from_density(shape, density, ke, free)
    coarse_a = multigrid._assemble((2, 2, 1), kmat).toarray()
    cperm = np.arange(3 * coarse_nodes).reshape(coarse_nodes, 3).T.ravel()
    assert np.allclose(coarse_a[np.ix_(cperm, cperm)], galerkin)
    general = multigrid._galerkin(shape, density.reshape(-1, 1, 1) * ke[None])
    assert np.allclose(general, kmat)
    # Supports: the coarse operator is the one of the fine grid with its held nodes at rest.
    held = np.random.default_rng(2).random(free.shape) < 0.2
    still = np.repeat(~held[None], 3, axis=0).ravel().astype(float)
    kmat = multigrid._galerkin_from_density(shape, density, ke, held)
    coarse_a = multigrid._assemble((2, 2, 1), kmat).toarray()
    expected = q.T @ (still[:, None] * a_cm * still[None, :]) @ q
    assert np.allclose(coarse_a[np.ix_(cperm, cperm)], expected)


def test_small_supports_do_not_slow_the_solver_down() -> None:
    # A plate on four posts of one voxel, off the nodes of the coarse grids.
    shape = (24, 24, 8)
    solid = np.zeros(shape, dtype=bool)
    solid[:, :, 4:7] = True
    fixed = np.zeros((25, 25, 9), dtype=bool)
    for x in (1, 21):
        for y in (1, 21):
            solid[x, y, 3] = True
            fixed[x : x + 2, y : y + 2, 3] = True
    force = np.zeros((25, 25, 9, 3))
    force[12, 12, 7, 2] = -10.0
    solver = multigrid.GridSolver(shape, 1.0, 2100.0, 0.35, backend="numpy")
    solution = solver.solve(solid.astype(float), fixed, force, tol=1e-6)
    assert solution.converged
    assert solution.cg_iterations < 60


@pytest.mark.parametrize("shape", [(16, 8, 8), (24, 12, 12)])
def test_multigrid_matches_the_assembled_solver_on_a_holed_structure(
    shape: tuple[int, int, int],
) -> None:
    solid = _structure(shape)
    fixed, force = _cantilever(shape)
    solver = multigrid.GridSolver(shape, 1.0, 2100.0, 0.35, backend="numpy")
    solution = solver.solve(solid.astype(float), fixed, force, tol=1e-9)
    assert solution.converged
    assert solution.cg_iterations < 60
    assert solution.compliance == pytest.approx(_assembled_compliance(solid, force), rel=1e-6)
    # Frozen nodes (void and fixed) do not move.
    assert np.all(solution.u[0] == 0)


def test_warm_start_and_cached_levels_save_iterations() -> None:
    shape = (32, 12, 12)
    solid = _structure(shape, seed=3).astype(float)
    fixed, force = _cantilever(shape)
    solver = multigrid.GridSolver(shape, 1.0, 2100.0, 0.35, backend="numpy")
    assert solver.n_levels >= 2
    cold = solver.solve(solid, fixed, force, tol=1e-8)
    warm = solver.solve(solid, fixed, 1.01 * force, cold.u, tol=1e-8)
    assert warm.cg_iterations < cold.cg_iterations
    assert warm.compliance == pytest.approx(1.01**2 * cold.compliance, rel=1e-4)


@pytest.mark.skipif("torch" not in multigrid.available_backends(), reason="torch not installed")
def test_torch_backend_gives_the_numpy_answer() -> None:
    shape = (16, 8, 8)
    solid = _structure(shape).astype(float)
    fixed, force = _cantilever(shape)
    a = multigrid.GridSolver(shape, 1.0, 2100.0, 0.35, backend="numpy").solve(solid, fixed, force)
    b = multigrid.GridSolver(shape, 1.0, 2100.0, 0.35, backend="torch").solve(solid, fixed, force)
    assert b.compliance == pytest.approx(a.compliance, rel=1e-5)


def _beam_problem(**kw: object) -> Problem:
    shape = (24, 8, 8)
    design = np.ones(shape, dtype=bool)
    fixed = np.zeros(shape, dtype=bool)
    fixed[0] = True
    tip = np.zeros(shape, dtype=bool)
    tip[-1, 3:5, 3:5] = True
    loads = kw.pop("loads", (Load(tip, (0.0, 0.0, -10.0)),))
    return Problem(
        shape=shape,
        h=1.0,
        origin=(0.0, 0.0, 0.0),
        design=design,
        keep=np.zeros(shape, dtype=bool),
        fixed=fixed,
        loads=loads,  # type: ignore[arg-type]
        volume=0.35,
        modulus=2100.0,
        max_iterations=60,
        backend="numpy",
        **kw,  # type: ignore[arg-type]
    )


def test_symmetry_keeps_the_design_mirrored() -> None:
    outcome = optimise(_beam_problem(symmetry=(1, 2)))
    solid = outcome.solid
    assert np.array_equal(solid, np.flip(solid, axis=1))
    assert np.array_equal(solid, np.flip(solid, axis=2))


def test_load_cases_are_solved_one_at_a_time_and_added() -> None:
    shape = (24, 8, 8)
    tip = np.zeros(shape, dtype=bool)
    tip[-1, 3:5, 3:5] = True
    down = Load(tip, (0.0, 0.0, -10.0), case=0)
    side = Load(tip, (0.0, 10.0, 0.0), case=1)
    both = optimise(_beam_problem(loads=(down, side)))
    assert both.solver["load_cases"] == 2
    last = both.history[-1]
    assert len(last.case_compliance) == 2
    assert last.compliance == pytest.approx(sum(last.case_compliance))
    # Pushed down and sideways one at a time, the section ends up much like a cross
    # or a tube; pushed down only, it grows tall and thin. Compare the stiffness
    # against the side load: the two-case design must be clearly stiffer.
    only_down = optimise(_beam_problem(loads=(down,)))
    solver = multigrid.GridSolver(shape, 1.0, 2100.0, 0.35, backend="numpy")
    fixed = np.zeros((25, 9, 9), dtype=bool)
    fixed[0] = True
    assert both.forces
    assert only_down.forces
    side_force = both.forces[1]

    def side_compliance(solid: np.ndarray) -> float:
        return solver.solve(solid.astype(float), fixed, side_force).compliance

    assert side_compliance(both.solid) < 0.8 * side_compliance(only_down.solid)


@pytest.mark.skipif(not calculix.available(), reason="CalculiX (ccx) not installed")
def test_calculix_agrees_with_the_voxel_model_and_bends_softer_with_c3d8i(
    tmp_path: object,
) -> None:
    shape = (16, 4, 4)
    solid = np.ones(shape, dtype=bool)
    fixed, force = _cantilever(shape)
    ours = multigrid.GridSolver(shape, 1.0, 2100.0, 0.35, backend="numpy").solve(
        solid.astype(float), fixed, force, tol=1e-10
    )
    plain = calculix.check(solid, 1.0, np.zeros(3), fixed, [force, 2 * force], 2100.0, 0.35, "C3D8")
    assert plain.ran, plain.problem
    assert plain.cases[0].compliance == pytest.approx(ours.compliance, rel=1e-5)
    assert plain.cases[1].compliance == pytest.approx(4 * ours.compliance, rel=1e-5)
    better = calculix.check(solid, 1.0, np.zeros(3), fixed, [force], 2100.0, 0.35)
    assert better.element == "C3D8I"
    assert better.cases[0].compliance > ours.compliance
    assert better.cases[0].max_von_mises > 0
