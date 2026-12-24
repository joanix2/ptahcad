"""Linear elasticity on a regular voxel grid with 8-node hexahedra (ADR-020).

Units: millimetres, newtons and megapascals, so displacements are in mm and
energies in N.mm. Every voxel has the same shape, so one 24 x 24 element
stiffness serves the whole grid; an element's stiffness is that matrix times
its relative modulus. The sparse pattern is built once and only the values
change between iterations.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import numpy as np
import pyamg
import scipy.sparse as sp
from scipy.sparse.linalg import cg

# Corner offsets of a hexahedron, in the usual order (bottom face, then top).
CORNERS = np.array(
    [[0, 0, 0], [1, 0, 0], [1, 1, 0], [0, 1, 0], [0, 0, 1], [1, 0, 1], [1, 1, 1], [0, 1, 1]],
    dtype=np.int64,
)
_GAUSS = (-1 / np.sqrt(3), 1 / np.sqrt(3))


def elasticity(modulus: float, poisson: float) -> np.ndarray:
    """Isotropic constitutive matrix D (Voigt order xx yy zz xy yz zx)."""
    e, nu = modulus, poisson
    lam = e * nu / ((1 + nu) * (1 - 2 * nu))
    mu = e / (2 * (1 + nu))
    d = np.zeros((6, 6))
    d[:3, :3] = lam
    d[np.arange(3), np.arange(3)] += 2 * mu
    d[3:, 3:] = np.eye(3) * mu
    return d


def strain_matrix(h: float, xi: float, eta: float, zeta: float) -> np.ndarray:
    """B (6 x 24) of a cube of side h at the natural coordinates (xi, eta, zeta)."""
    signs = CORNERS * 2 - 1  # -1 or +1 per corner and axis
    nat = np.array([xi, eta, zeta])
    d_nat = np.empty((8, 3))
    for a in range(3):
        others = [b for b in range(3) if b != a]
        d_nat[:, a] = (
            signs[:, a]
            * (1 + signs[:, others[0]] * nat[others[0]])
            * (1 + signs[:, others[1]] * nat[others[1]])
            / 8
        )
    grad = d_nat * (2 / h)  # dN/dx: the mapping is a uniform scaling
    b = np.zeros((6, 24))
    for n in range(8):
        gx, gy, gz = grad[n]
        c = 3 * n
        b[0, c] = gx
        b[1, c + 1] = gy
        b[2, c + 2] = gz
        b[3, c], b[3, c + 1] = gy, gx
        b[4, c + 1], b[4, c + 2] = gz, gy
        b[5, c], b[5, c + 2] = gz, gx
    return b


def element_stiffness(h: float, d: np.ndarray) -> np.ndarray:
    """24 x 24 stiffness of a full voxel, by 2 x 2 x 2 Gauss quadrature."""
    k = np.zeros((24, 24))
    det = (h / 2) ** 3
    for xi in _GAUSS:
        for eta in _GAUSS:
            for zeta in _GAUSS:
                b = strain_matrix(h, xi, eta, zeta)
                k += b.T @ d @ b * det
    return k


@dataclass
class Grid:
    """Active voxels of a (nx, ny, nz) grid of pitch h whose first corner is at origin."""

    shape: tuple[int, int, int]
    h: float
    origin: np.ndarray
    cells: np.ndarray  # (ne, 3) integer indices of the active voxels

    def __post_init__(self) -> None:
        nx, ny, _ = self.shape
        corners = self.cells[:, None, :] + CORNERS[None, :, :]
        node_ids = corners[..., 0] + (nx + 1) * (corners[..., 1] + (ny + 1) * corners[..., 2])
        used, self.element_nodes = np.unique(node_ids, return_inverse=True)
        self.element_nodes = self.element_nodes.reshape(-1, 8)
        self.node_grid = used  # grid node id of each local node
        self.n_nodes = len(used)
        self.edof = (3 * self.element_nodes[:, :, None] + np.arange(3)[None, None, :]).reshape(
            -1, 24
        )

    def node_coords(self) -> np.ndarray:
        nx, ny, _ = self.shape
        g = self.node_grid
        i = g % (nx + 1)
        j = (g // (nx + 1)) % (ny + 1)
        k = g // ((nx + 1) * (ny + 1))
        return self.origin + self.h * np.stack([i, j, k], axis=1)

    def centres(self) -> np.ndarray:
        return self.origin + self.h * (self.cells + 0.5)


class Solver:
    """Assemble and solve K u = f on the active voxels of a grid (hard kill).

    Only solid voxels enter the system, so it shrinks as material is removed
    and stays well conditioned. ``fixed_grid_nodes`` are grid node ids whose
    three displacements are zero.
    """

    def __init__(self, grid: Grid, modulus: float, poisson: float) -> None:
        self.grid = grid
        self.d = elasticity(modulus, poisson)
        self.ke = element_stiffness(grid.h, self.d)

    def solve(
        self,
        fixed_grid_nodes: np.ndarray,
        force_nodes: np.ndarray,
        force_vectors: np.ndarray,
        warm: Solution | None = None,
        tol: float = 1e-8,
    ) -> Solution:
        """Displacements of every local node.

        ``force_nodes`` are grid node ids and ``force_vectors`` their (fx, fy, fz)
        in newtons; ``warm`` is the previous solution, used as the first guess.
        """
        g = self.grid
        n_dof = 3 * g.n_nodes
        fixed = np.isin(g.node_grid, fixed_grid_nodes)
        dof_fixed = np.repeat(fixed, 3)
        free_index = np.full(n_dof, -1, dtype=np.int64)
        free = np.flatnonzero(~dof_fixed)
        free_index[free] = np.arange(len(free))
        e = free_index[g.edof]  # (ne, 24), -1 where fixed
        rows = np.repeat(e, 24, axis=1).ravel()
        cols = np.tile(e, (1, 24)).ravel()
        vals = np.tile(self.ke.ravel(), len(e))
        keep = (rows >= 0) & (cols >= 0)
        k = sp.coo_matrix(
            (vals[keep], (rows[keep], cols[keep])), shape=(len(free), len(free))
        ).tocsr()
        f3 = np.zeros((g.n_nodes, 3))
        at, found = _locate(g.node_grid, force_nodes)
        np.add.at(f3, at[found], force_vectors[found])
        f = f3.ravel()
        u03 = np.zeros((g.n_nodes, 3))
        if warm is not None:
            at, found = _locate(warm.nodes, g.node_grid)
            u03[found] = warm.u.reshape(-1, 3)[at[found]]
        u0 = u03.ravel()
        ml: Any = pyamg.smoothed_aggregation_solver(
            k,
            B=_rigid_modes(g.node_coords())[free],
            max_coarse=1000,
            coarse_solver="splu",
        )
        iterations = [0]

        def count(_: np.ndarray) -> None:
            iterations[0] += 1

        u_free, info = cg(
            k,
            f[free],
            x0=u0[free],
            rtol=tol,
            maxiter=500,
            M=ml.aspreconditioner(cycle="V"),
            callback=count,
        )
        u = np.zeros(n_dof)
        u[free] = u_free
        return Solution(g.node_grid, u, float(f @ u), iterations[0], info == 0)

    def element_energy(self, u: np.ndarray) -> np.ndarray:
        """u_e^T K0 u_e per element: twice its strain energy, in N.mm."""
        ue = u[self.grid.edof]
        out: np.ndarray = np.einsum("ei,ij,ej->e", ue, self.ke, ue)
        return out

    def von_mises(self, u: np.ndarray) -> np.ndarray:
        """Von Mises stress at each element centre, in MPa."""
        b = strain_matrix(self.grid.h, 0, 0, 0)
        stress = (u[self.grid.edof] @ b.T) @ self.d.T
        sx, sy, sz, txy, tyz, tzx = stress.T
        return np.asarray(
            np.sqrt(
                0.5 * ((sx - sy) ** 2 + (sy - sz) ** 2 + (sz - sx) ** 2)
                + 3 * (txy**2 + tyz**2 + tzx**2)
            )
        )


@dataclass
class Solution:
    nodes: np.ndarray  # grid node id of each local node (sorted)
    u: np.ndarray  # displacement of each local node dof, mm
    compliance: float  # f . u, N.mm
    cg_iterations: int
    converged: bool


def _locate(sorted_ids: np.ndarray, wanted: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Index of each wanted id in sorted_ids, and whether it is there."""
    at = np.searchsorted(sorted_ids, wanted)
    at = np.minimum(at, len(sorted_ids) - 1)
    return at, sorted_ids[at] == wanted


def _rigid_modes(coords: np.ndarray) -> np.ndarray:
    """Six rigid-body modes, the near null space that elasticity AMG needs."""
    n = len(coords)
    centred = coords - coords.mean(axis=0)
    x, y, z = centred.T
    b = np.zeros((3 * n, 6))
    for a in range(3):
        b[a::3, a] = 1
    b[0::3, 3], b[1::3, 3] = -y, x
    b[1::3, 4], b[2::3, 4] = -z, y
    b[0::3, 5], b[2::3, 5] = z, -x
    return b
