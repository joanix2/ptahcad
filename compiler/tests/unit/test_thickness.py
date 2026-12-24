"""Minimum member size and the distance-field surface (ADR-029)."""

from __future__ import annotations

import numpy as np
import pytest

from ptahcad.topology import Load, Problem, optimise
from ptahcad.topology.beso import _thicken, ball, thickness, thin_voxels
from ptahcad.topology.surface import distance_surface, to_manifold, voxel_surface


@pytest.mark.parametrize("width", [1, 2, 3, 4, 5, 6])
def test_the_width_of_a_slab_is_read_to_half_a_voxel(width: int) -> None:
    solid = np.zeros((12, 12, 12), dtype=bool)
    solid[1:11, 1:11, 3 : 3 + width] = True
    ridge, measured = thickness(solid)
    middle = ridge[4:8, 4:8]
    assert middle.any()
    assert np.all(np.abs(measured[4:8, 4:8][middle] - width) <= 0.5)


def test_thin_members_are_found_but_not_corners() -> None:
    block = np.zeros((10, 10, 10), dtype=bool)
    block[2:8, 2:8, 2:8] = True
    assert not thin_voxels(block, 4).any()  # corners of a thick block are not thin
    strand = block.copy()
    strand[8:10, 5, 5] = True  # one voxel wide
    thin = thin_voxels(strand, 4)
    assert thin[8:10, 5, 5].any()
    assert not thin[2:8, 2:8, 2:8].any()


@pytest.mark.parametrize("width", [3, 4, 5])
def test_ball_has_the_asked_width(width: int) -> None:
    b = ball(width)
    assert b.shape == (width,) * 3
    assert b[:, width // 2, width // 2].all()


def test_thicken_widens_a_strand_inside_the_design() -> None:
    solid = np.zeros((16, 12, 12), dtype=bool)
    solid[2:14, 6, 6] = True
    design = np.ones_like(solid)
    forced = np.zeros_like(solid)
    out = _thicken(solid, design, forced, 4.0, ())
    assert out[solid].all()
    assert not (thin_voxels(out, 4) & ~forced)[3:13].any()
    room = np.zeros_like(solid)
    room[:, 5:8, 5:8] = True  # three voxels of room: it cannot reach four
    squeezed = _thicken(solid, room, forced, 4.0, ())
    assert not (squeezed & ~room).any()


def _cantilever(min_member: float) -> Problem:
    shape = (32, 16, 16)
    design = np.ones(shape, dtype=bool)
    fixed = np.zeros(shape, dtype=bool)
    fixed[0] = True
    tip = np.zeros(shape, dtype=bool)
    tip[-1, 7:9, :2] = True
    return Problem(
        shape=shape,
        h=1.0,
        origin=(0.0, 0.0, 0.0),
        design=design,
        keep=np.zeros(shape, dtype=bool),
        fixed=fixed,
        loads=(Load(tip, (0.0, 0.0, -10.0)),),
        volume=0.12,
        modulus=2100.0,
        filter_radius=max(1.5, min_member),
        min_member=min_member,
        max_iterations=80,
        backend="numpy",
    )


def test_beso_leaves_no_member_thinner_than_min_member() -> None:
    free = optimise(_cantilever(0.0))
    sized = optimise(_cantilever(4.0))
    forced = np.zeros(free.solid.shape, dtype=bool)
    forced[0] = True
    forced[-1, 7:9, :2] = True
    before = int((thin_voxels(free.solid, 4) & ~forced).sum())
    after = int((thin_voxels(sized.solid, 4) & ~forced).sum())
    assert sized.thin_left == after
    assert after < 0.05 * sized.solid.sum()
    assert after < before / 5
    assert sized.case_compliance[0] > 0


def test_the_distance_surface_keeps_the_volume_and_rounds_the_stairs() -> None:
    n = 24
    ax = np.arange(n) + 0.5 - n / 2
    x, y, z = np.meshgrid(ax, ax, ax, indexing="ij")
    sphere = x**2 + y**2 + z**2 <= 9.0**2
    smooth = distance_surface(sphere, 1.0, np.zeros(3))
    assert to_manifold(smooth).status().name == "NoError"
    assert smooth.volume == pytest.approx(sphere.sum(), rel=0.03)

    # A staircase has more area than the sphere it approximates; smoothing removes it.
    def area(mesh: object) -> float:
        v = mesh.vertices[mesh.faces]  # type: ignore[attr-defined]
        return float(
            np.linalg.norm(np.cross(v[:, 1] - v[:, 0], v[:, 2] - v[:, 0]), axis=1).sum() / 2
        )

    exact = 4 * np.pi * 9.0**2
    assert (
        abs(area(smooth) - exact)
        < abs(area(voxel_surface(sphere, 1.0, np.zeros(3))) - exact) + 0.02 * exact
    )
    assert area(smooth) == pytest.approx(exact, rel=0.05)
    centre = smooth.vertices.mean(axis=0)
    assert np.allclose(centre, n / 2, atol=0.2)
    assert not distance_surface(np.zeros((3, 3, 3), dtype=bool), 1.0, np.zeros(3)).faces.size
