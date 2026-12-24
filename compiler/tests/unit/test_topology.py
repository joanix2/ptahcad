"""Voxel FEM, BESO and surfaces of the generative-design layer (ADR-020)."""

from __future__ import annotations

import manifold3d as m3d
import numpy as np
import pytest
from scipy import ndimage

from ptahcad.topology import Load, Problem, optimise
from ptahcad.topology.beso import Outcome, _sturdy
from ptahcad.topology.fem import Grid, Solver, elasticity, element_stiffness
from ptahcad.topology.surface import (
    Mesh,
    distance_surface,
    from_manifold,
    smooth_surface,
    to_manifold,
    vertex_values,
    voxel_surface,
    voxelize,
)


def _bar(nx: int, ny: int, nz: int, h: float = 1.0) -> tuple[Grid, np.ndarray]:
    cells = np.argwhere(np.ones((nx, ny, nz), dtype=bool))
    grid = Grid((nx, ny, nz), h, np.zeros(3), cells)
    return grid, grid.node_coords()


def test_element_stiffness_is_symmetric_with_six_rigid_modes() -> None:
    ke = element_stiffness(2.0, elasticity(1000.0, 0.3))
    assert np.allclose(ke, ke.T)
    eigen = np.sort(np.linalg.eigvalsh(ke))
    assert np.allclose(eigen[:6], 0, atol=1e-8 * eigen[-1])
    assert eigen[6] > 1e-3 * eigen[-1]


def test_tension_of_a_bar_matches_the_exact_compliance() -> None:
    # With nu = 0 a clamped bar in tension is exact for trilinear hexahedra.
    grid, xyz = _bar(10, 2, 2)
    solver = Solver(grid, 1000.0, 0.0)
    fixed = grid.node_grid[xyz[:, 0] == 0]
    on_end = xyz[:, 0] == 10
    end = grid.node_grid[on_end]
    # Consistent loads of a uniform traction: each node gets a share per face it touches.
    y, z = xyz[on_end, 1], xyz[on_end, 2]
    share = np.where((y > 0) & (y < 2), 2.0, 1.0) * np.where((z > 0) & (z < 2), 2.0, 1.0)
    forces = np.zeros((len(end), 3))
    forces[:, 0] = 10.0 * share / share.sum()
    solution = solver.solve(fixed, end, forces)
    exact = 10.0**2 * 10 / (1000.0 * 4)  # F^2 L / (E A)
    assert solution.converged
    assert solution.compliance == pytest.approx(exact, rel=1e-6)


def test_cantilever_bending_is_close_to_timoshenko() -> None:
    e, nu, f = 3500.0, 0.35, 10.0
    grid, xyz = _bar(40, 8, 8)
    solver = Solver(grid, e, nu)
    fixed = grid.node_grid[xyz[:, 0] == 0]
    tip = grid.node_grid[xyz[:, 0] == 40]
    forces = np.tile([0.0, 0.0, -f / len(tip)], (len(tip), 1))
    solution = solver.solve(fixed, tip, forces)
    inertia = 8**4 / 12
    shear = e / (2 * (1 + nu))
    deflection = f * 40**3 / (3 * e * inertia) + f * 40 / (5 / 6 * shear * 64)
    assert solution.compliance == pytest.approx(f * deflection, rel=0.1)
    stress = solver.von_mises(solution.u)
    root = 6 * f * 40 / 8**3  # M c / I at the clamp
    assert stress.max() == pytest.approx(root, rel=0.35)


def test_warm_start_gives_the_same_answer_faster() -> None:
    grid, xyz = _bar(12, 4, 4)
    solver = Solver(grid, 2000.0, 0.3)
    fixed = grid.node_grid[xyz[:, 0] == 0]
    tip = grid.node_grid[xyz[:, 0] == 12]
    forces = np.tile([0.0, 1.0, 0.0], (len(tip), 1))
    cold = solver.solve(fixed, tip, forces)
    warm = solver.solve(fixed, tip, forces, warm=cold)
    assert warm.compliance == pytest.approx(cold.compliance, rel=1e-6)
    assert warm.cg_iterations <= 1


def _cube_mesh(size: float, at: tuple[float, float, float]) -> Mesh:
    return from_manifold(m3d.Manifold.cube((size, size, size)).translate(at))


def test_voxelize_counts_the_centres_inside() -> None:
    cube = _cube_mesh(10, (5, 3, 2))
    grid = voxelize(cube, (20, 20, 20), 1.0, np.zeros(3))
    assert grid.sum() == 1000
    assert grid[5:15, 3:13, 2:12].all()
    cylinder = from_manifold(m3d.Manifold.cylinder(10, 5, 5, 64).translate((10, 10, 0)))
    count = voxelize(cylinder, (20, 20, 20), 1.0, np.zeros(3)).sum()
    assert count == pytest.approx(np.pi * 25 * 10, rel=0.05)
    empty = Mesh(np.zeros((0, 3)), np.zeros((0, 3), dtype=np.int64))
    assert not voxelize(empty, (4, 4, 4), 1.0, np.zeros(3)).any()


def test_voxel_surface_is_closed_and_keeps_the_volume() -> None:
    solid = np.zeros((12, 12, 12), dtype=bool)
    solid[2:10, 3:9, 4:8] = True
    mesh = voxel_surface(solid, 0.5, np.array([1.0, 2.0, 3.0]))
    assert to_manifold(mesh).status() == m3d.Error.NoError
    assert mesh.volume == pytest.approx(solid.sum() * 0.125, rel=0.15)
    lo = mesh.vertices.min(axis=0)
    assert lo[0] == pytest.approx(1.0 + 2 * 0.5, abs=0.5)
    assert not len(voxel_surface(np.zeros((3, 3, 3), dtype=bool), 1.0, np.zeros(3)).faces)


def test_smooth_surface_adds_keep_and_cuts_avoid() -> None:
    solid = np.zeros((10, 10, 10), dtype=bool)
    solid[2:8, 2:8, 2:8] = True
    base = distance_surface(solid, 1.0, np.zeros(3))
    keep = _cube_mesh(2, (7.5, 4, 4))  # sticks out of the block
    avoid = _cube_mesh(2, (4, 4, 6.5))  # bites into its top
    mesh, notes = smooth_surface(solid, 1.0, np.zeros(3), [keep], [avoid])
    assert notes == []
    assert mesh.vertices[:, 0].max() == pytest.approx(9.5, abs=1e-4)
    assert mesh.volume < base.volume + 8
    # The smoothed voxels never leave the domain; a keep shape may.
    room = _cube_mesh(5, (2.5, 2.5, 2.5))
    mesh, _ = smooth_surface(solid, 1.0, np.zeros(3), [], [], domain=room)
    assert mesh.vertices.min() == pytest.approx(2.5, abs=1e-4)
    assert mesh.vertices.max() == pytest.approx(7.5, abs=1e-4)
    broken = Mesh(np.array([[0.0, 0, 0], [1, 0, 0], [0, 1, 0]]), np.array([[0, 1, 2]]))
    _, notes = smooth_surface(solid, 1.0, np.zeros(3), [broken], [])
    assert notes
    assert "booleans skipped" in notes[0]


def test_smooth_surface_drops_the_crumbs_and_reports_a_part_in_two() -> None:
    solid = np.zeros((24, 10, 10), dtype=bool)
    solid[2:12, 1:9, 1:9] = True
    solid[18:20, 4:6, 4:6] = True  # a crumb
    mesh, notes = smooth_surface(solid, 1.0, np.zeros(3), [], [])
    assert notes == []
    assert mesh.vertices[:, 0].max() < 13
    # As small, but the program asks for it.
    kept = _cube_mesh(2, (18, 4, 4))
    mesh, notes = smooth_surface(solid, 1.0, np.zeros(3), [kept], [])
    assert "2 pieces" in notes[0]
    assert mesh.vertices[:, 0].max() == pytest.approx(20, abs=0.2)


def test_sturdy_thickens_what_joins_and_drops_the_bumps() -> None:
    design = np.ones((20, 9, 9), dtype=bool)
    solid = np.zeros_like(design)
    solid[0:4], solid[16:20] = True, True
    bar = solid.copy()
    solid[4:16, 4, 4] = True  # a strand from one block to the other
    solid[4, 1, 1] = True  # a bump
    out = _sturdy(solid, design, np.zeros_like(design), ())
    assert (out[4:16].sum(axis=(1, 2)) == 4).all()
    assert out[4:16, 4, 4].all()
    assert not out[4, 1, 1]
    sheet = bar.copy()
    sheet[:, 4] = True
    assert (_sturdy(sheet, design, np.zeros_like(design), ())[4:16].sum(axis=(1, 2)) == 18).all()
    # A voxel the program keeps stays, as thin as it is; nothing leaves the design.
    kept = np.zeros_like(design)
    kept[4:16, 4, 4] = True
    assert (_sturdy(solid, design, kept, ()) == (bar | kept)).all()
    slab = np.ones_like(design)
    slab[:, 5:] = False
    assert not _sturdy(solid & slab, slab, np.zeros_like(design), (0,))[~slab].any()


def test_vertex_values_take_the_nearest_solid_voxel() -> None:
    solid = np.zeros((4, 4, 4), dtype=bool)
    solid[1, 1, 1] = True
    values = np.zeros((4, 4, 4))
    values[1, 1, 1] = 7.0
    mesh = Mesh(np.array([[0.2, 0.2, 0.2], [3.9, 3.9, 3.9]]), np.zeros((0, 3), dtype=np.int64))
    assert vertex_values(mesh, values, solid, 1.0, np.zeros(3)).tolist() == [7.0, 7.0]
    none = vertex_values(mesh, values, np.zeros_like(solid), 1.0, np.zeros(3))
    assert none.tolist() == [0.0, 0.0]


def _cantilever(**kw: object) -> Problem:
    shape = (16, 4, 6)
    design = np.ones(shape, dtype=bool)
    fixed = np.zeros(shape, dtype=bool)
    fixed[0] = True
    tip = np.zeros(shape, dtype=bool)
    tip[-1, 1:3, 0] = True
    keep = np.zeros(shape, dtype=bool)
    keep[8, :, -1] = True
    args: dict[str, object] = {
        "shape": shape,
        "h": 1.0,
        "origin": (0.0, 0.0, 0.0),
        "design": design,
        "keep": keep,
        "fixed": fixed,
        "loads": (Load(tip, (0.0, 0.0, -1.0)),),
        "volume": 0.5,
        "filter_radius": 1.5,
        "evolution": 0.06,
        "max_iterations": 60,
    }
    args.update(kw)
    return Problem(**args)  # type: ignore[arg-type]


def test_beso_leaves_no_member_thinner_than_two_voxels() -> None:
    shape = (24, 8, 12)
    fixed = np.zeros(shape, dtype=bool)
    fixed[:2] = True
    tip = np.zeros(shape, dtype=bool)
    tip[-2:, 3:5, :2] = True
    out = optimise(
        _cantilever(
            shape=shape,
            design=np.ones(shape, dtype=bool),
            keep=np.zeros(shape, dtype=bool),
            fixed=fixed,
            loads=(Load(tip, (0.0, 0.0, -1.0)),),
            volume=0.2,
        )
    )
    assert not out.problems
    assert (ndimage.binary_opening(out.solid, np.ones((2, 2, 2))) == out.solid).all()


def test_beso_reaches_the_volume_and_keeps_what_it_must() -> None:
    problem = _cantilever()
    seen: list[float] = []

    def progress(step: object, solid: np.ndarray) -> bool:
        seen.append(float(solid.mean()))
        return True

    out = optimise(problem, progress)
    assert out.problems == []
    assert out.converged
    assert out.history[-1].volume == pytest.approx(0.5, abs=0.01)
    assert out.history[-1].compliance > out.history[0].compliance
    assert out.solid[problem.keep].all()
    assert out.solid[problem.fixed].all()
    assert out.stress is not None
    assert out.stress.max() > 0
    assert (out.stress[~out.solid] == 0).all()
    assert out.displacement > 0
    assert len(seen) == len(out.history)


def test_an_attached_body_stiffens_the_part_without_joining_it() -> None:
    # A thin plate held at one end, with a block screwed on its middle.
    shape = (20, 6, 6)
    plate = np.zeros(shape, dtype=bool)
    plate[:, :, 0:2] = True
    block = np.zeros(shape, dtype=bool)
    block[5:15, :, 2:6] = True
    fixed = np.zeros(shape, dtype=bool)
    fixed[0, :, 0:2] = True
    tip = np.zeros(shape, dtype=bool)
    tip[-1, :, 0:2] = True

    def run(attached: np.ndarray | None, keep: np.ndarray) -> Outcome:
        return optimise(
            Problem(
                shape=shape,
                h=1.0,
                origin=(0.0, 0.0, 0.0),
                design=plate,
                keep=keep,
                fixed=fixed,
                loads=(Load(tip, (0.0, 0.0, -5.0)),),
                volume=0.7,
                max_iterations=25,
                attached=attached,
            )
        )

    skin = plate.copy()
    skin[:, :, 1] = False
    alone, stiffened = run(None, skin), run(block, skin)
    assert not (stiffened.solid & block).any()
    assert stiffened.solid.sum() == pytest.approx(0.7 * plate.sum(), abs=2)
    assert stiffened.case_compliance[0] < 0.7 * alone.case_compliance[0]
    assert stiffened.stress is not None
    assert stiffened.stress[block].max() == 0
    # Without the skin, the material under the block is idle; the part must stay in one piece.
    free = run(block, np.zeros(shape, dtype=bool))
    assert not free.problems
    assert ndimage.label(free.solid)[1] == 1
    assert free.solid[tip].all()


def test_a_load_away_from_the_supports_is_a_problem() -> None:
    shape = (12, 4, 4)
    design = np.ones(shape, dtype=bool)
    design[6] = False
    ends = [np.zeros(shape, dtype=bool) for _ in range(2)]
    ends[0][0], ends[1][-1] = True, True
    outcome = optimise(
        Problem(
            shape=shape,
            h=1.0,
            origin=(0.0, 0.0, 0.0),
            design=design,
            keep=np.zeros(shape, dtype=bool),
            fixed=ends[0],
            loads=(Load(ends[1], (0.0, 0.0, -5.0)),),
            volume=0.7,
            max_iterations=2,
        )
    )
    assert "nothing joins" in outcome.problems[0]


def test_beso_stops_when_asked_and_reports_missing_supports() -> None:
    out = optimise(_cantilever(), lambda step, solid: False)
    assert out.cancelled
    assert len(out.history) == 1
    no_support = _cantilever(fixed=np.zeros((16, 4, 6), dtype=bool))
    assert "no support" in optimise(no_support).problems[0]
    no_load = _cantilever(loads=(Load(np.zeros((16, 4, 6), dtype=bool), (0.0, 0.0, 1.0)),))
    assert "no load" in optimise(no_load).problems[0]
    short = optimise(_cantilever(max_iterations=3))
    assert not short.converged
    assert len(short.history) == 3


def test_beso_never_fills_the_keep_out_zone() -> None:
    design = np.ones((16, 4, 6), dtype=bool)
    design[6:10, :, 2:4] = False
    out = optimise(_cantilever(design=design))
    assert not out.solid[~design].any()
