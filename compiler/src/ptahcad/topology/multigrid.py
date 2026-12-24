"""Matrix-free elasticity on the whole voxel grid, with a geometric multigrid (ADR-023).

The voxels form a regular grid, so the stiffness never needs to be assembled:
``K u`` is the sum over the voxels of ``rho_e * Ke @ u_e``, and gathering the
24 displacements of every voxel is eight array slices. One 24 x 24 matrix,
the voxel densities and a few slices are all the operator holds, which keeps
memory linear and lets the same code run on a GPU through PyTorch.

Conjugate gradients are preconditioned by a geometric multigrid V-cycle:
Chebyshev smoothing on the Jacobi-scaled operator, trilinear transfer between levels, exact
Galerkin coarse operators built voxel by voxel (with trilinear transfer on
nested grids, ``P^T K P`` is a sum over coarse voxels of their eight children
mapped through fixed 24 x 24 interpolation matrices, so it never needs the
assembled fine matrix), and a sparse direct solve on the coarsest grid.
Nodes that touch no material and fixed nodes are frozen at zero on every
level.

Arrays are numpy by default. ``backend="torch"`` runs the operator, the
smoother and the transfers with torch tensors (on CUDA when available); the
coarsest solve stays on the CPU with scipy.
"""

from __future__ import annotations

import math
import time
from dataclasses import dataclass, field
from typing import Any

import numpy as np
import scipy.sparse as sp
from scipy.sparse.linalg import splu

from ptahcad.topology.fem import CORNERS, elasticity, element_stiffness, strain_matrix

COARSE_ELEMENTS = 3000  # stop coarsening when a level has about this many voxels
CHEBYSHEV_DEGREE = 3  # smoothing steps before and after each coarse correction
CHEBYSHEV_RANGE = 15.0  # the smoother damps eigenvalues of D^-1 K in [lmax / 15, lmax]
POWER_STEPS = 12
STALL = 50  # CG iterations that must halve the residual, else restart with a wider bound


# ---------------------------------------------------------------------------
# Array backends: numpy, or torch when asked for and installed.


class _Numpy:
    name = "numpy"
    device = "cpu"

    @staticmethod
    def asarray(a: np.ndarray, single: bool = False) -> Any:
        return np.ascontiguousarray(a, dtype=np.float32 if single else np.float64)

    @staticmethod
    def zeros(shape: tuple[int, ...], like: Any = None) -> Any:
        return np.zeros(shape, dtype=np.float64 if like is None else like.dtype)

    @staticmethod
    def numpy(a: Any) -> np.ndarray:
        return np.asarray(a)

    @staticmethod
    def dot(a: Any, b: Any) -> float:
        return float(np.vdot(a, b))

    @staticmethod
    def empty(shape: tuple[int, ...], like: Any = None) -> Any:
        return np.empty(shape, dtype=np.float64 if like is None else like.dtype)

    @staticmethod
    def single(a: Any) -> Any:
        return np.asarray(a, dtype=np.float32)

    @staticmethod
    def double(a: Any) -> Any:
        return np.asarray(a, dtype=np.float64)


class _Torch:
    name = "torch"

    def __init__(self, device: str | None = None) -> None:
        import torch  # noqa: PLC0415 - optional

        self.torch = torch
        if device is None:
            device = "cuda" if torch.cuda.is_available() else "cpu"
        self.device = device

    def asarray(self, a: np.ndarray, single: bool = False) -> Any:
        dtype = np.float32 if single else np.float64
        return self.torch.as_tensor(np.asarray(a, dtype=dtype), device=self.device)

    def zeros(self, shape: tuple[int, ...], like: Any = None) -> Any:
        dtype = self.torch.float64 if like is None else like.dtype
        return self.torch.zeros(shape, dtype=dtype, device=self.device)

    def empty(self, shape: tuple[int, ...], like: Any = None) -> Any:
        dtype = self.torch.float64 if like is None else like.dtype
        return self.torch.empty(shape, dtype=dtype, device=self.device)

    def single(self, a: Any) -> Any:
        return a.to(self.torch.float32)

    def double(self, a: Any) -> Any:
        return a.to(self.torch.float64)

    @staticmethod
    def numpy(a: Any) -> np.ndarray:
        return np.asarray(a.detach().cpu().numpy())

    @staticmethod
    def dot(a: Any, b: Any) -> float:
        return float((a * b).sum())


def available_backends() -> list[str]:
    """Backends that can run here: numpy always, torch when it is installed."""
    names = ["numpy"]
    try:
        import torch  # noqa: F401, PLC0415

        names.append("torch")
    except ImportError:
        pass
    return names


def make_backend(name: str = "auto") -> Any:
    """``numpy``, ``torch`` or ``auto`` (torch on a CUDA GPU if there is one, else numpy)."""
    if name == "numpy":
        return _Numpy()
    if name in {"torch", "auto"}:
        try:
            backend = _Torch()
        except ImportError:
            if name == "torch":
                raise
            return _Numpy()
        if name == "auto" and backend.device == "cpu":
            return _Numpy()
        return backend
    raise ValueError(f"unknown backend {name!r}")


# ---------------------------------------------------------------------------
# One grid level.


@dataclass
class Level:
    shape: tuple[int, int, int]  # voxels
    h: float
    density: Any  # (nx, ny, nz) relative modulus of each voxel (finest level)
    free: Any  # (3, nx+1, ny+1, nz+1) 1.0 where the dof moves, 0.0 where frozen
    ke: Any  # 24 x 24 stiffness of a full voxel (finest level)
    kmat: Any = None  # (nx*ny*nz, 24, 24) Galerkin voxel matrices (coarse levels)
    inv_diag: Any = None  # (3, nx+1, ny+1, nz+1) inverse diagonal, 0 where frozen
    lmax: float = 1.0  # bound on the largest eigenvalue of D^-1 K


def _corner_slices(shape: tuple[int, int, int]) -> list[tuple[slice, slice, slice]]:
    nx, ny, nz = shape
    return [(slice(i, i + nx), slice(j, j + ny), slice(k, k + nz)) for i, j, k in CORNERS.tolist()]


def _nodal(s: tuple[slice, slice, slice]) -> tuple[slice, ...]:
    return (slice(None), *s)


def apply(level: Level, u: Any, xp: Any) -> Any:
    """K u on a level, frozen dofs excluded (rows and columns).

    Nodal arrays are laid out (3, nx+1, ny+1, nz+1) and voxel arrays
    (8, 3, nx, ny, nz), so that gathering and scattering are contiguous copies.
    """
    nx, ny, nz = level.shape
    slices = _corner_slices(level.shape)
    ue = xp.empty((8, 3, nx, ny, nz), like=u)
    for c, s in enumerate(slices):
        ue[c] = u[_nodal(s)]
    flat = ue.reshape(24, -1)
    if level.kmat is None:
        fe = (level.ke @ flat) * level.density.reshape(1, -1)
    else:
        fe = (level.kmat @ flat.T[..., None])[..., 0].T
    fe = fe.reshape(8, 3, nx, ny, nz)
    out = xp.zeros(tuple(u.shape), like=u)
    for c, s in enumerate(slices):
        out[_nodal(s)] += fe[c]
    return out * level.free


def diagonal(level: Level, xp: Any) -> Any:
    """Diagonal of K on a level, laid out (3, nx+1, ny+1, nz+1)."""
    nx, ny, nz = level.shape
    out = xp.zeros((3, nx + 1, ny + 1, nz + 1))
    if level.kmat is None:
        d = level.ke.diagonal()[:, None] * level.density.reshape(1, -1)
    else:
        d = level.kmat.diagonal(0, 1, 2).T
    d = d.reshape(8, 3, nx, ny, nz)
    for c, s in enumerate(_corner_slices(level.shape)):
        out[_nodal(s)] += d[c]
    return out


def _child_maps() -> np.ndarray:
    """(8, 24, 24) trilinear maps from a coarse voxel's dofs to each child's dofs."""
    q = np.zeros((8, 24, 24))
    for c, offset in enumerate(CORNERS):
        for n, corner in enumerate(CORNERS):
            x = (offset + corner) / 2  # child corner in the coarse voxel, in [0, 1]
            for m, coarse in enumerate(CORNERS):
                w = float(np.prod(1 - np.abs(x - coarse)))
                if w:
                    for d in range(3):
                        q[c, 3 * n + d, 3 * m + d] = w
    return q


CHILD_MAPS = _child_maps()


# Position in CORNERS of the child at (i, j, k), numbered 4 i + 2 j + k.
_CHILD_ORDER = np.argsort([4 * i + 2 * j + k for i, j, k in CORNERS.tolist()])


def _galerkin_from_density(
    shape: tuple[int, int, int], density: np.ndarray, ke: np.ndarray, fixed: np.ndarray
) -> np.ndarray:
    """First coarsening, when each fine voxel is rho * Ke: a weighted sum of 8 fixed matrices."""
    nx, ny, nz = shape
    m = np.einsum("cai,ab,cbj->cij", CHILD_MAPS, ke, CHILD_MAPS).reshape(8, 576)
    rho = density.reshape(nx // 2, 2, ny // 2, 2, nz // 2, 2)
    children = np.stack([rho[:, i, :, j, :, k] for i, j, k in CORNERS.tolist()], axis=-1)
    out = np.asarray((children.reshape(-1, 8) @ m).reshape(-1, 24, 24))
    # Voxels held at some corners: those corners do not move, so that the coarse grids
    # feel supports that are smaller than their voxels.
    held = np.stack([fixed[i : i + nx, j : j + ny, k : k + nz] for i, j, k in CORNERS.tolist()], -1)
    cells = np.argwhere(held.any(axis=-1) & (density > 0))
    if len(cells):
        x, y, z = cells.T
        free = np.repeat(~held[x, y, z], 3, axis=1).astype(float)
        change = density[x, y, z][:, None, None] * ke * (free[:, :, None] * free[:, None, :] - 1)
        child = 4 * (x % 2) + 2 * (y % 2) + z % 2
        q = CHILD_MAPS[_CHILD_ORDER[child]]
        parent = ((x // 2) * (ny // 2) + y // 2) * (nz // 2) + z // 2
        np.add.at(out, parent, np.einsum("eai,eab,ebj->eij", q, change, q, optimize=True))
    return out


def _galerkin(shape: tuple[int, int, int], kmat: np.ndarray) -> np.ndarray:
    """Coarse voxel matrices: sum over the eight children of Q_c^T K_child Q_c."""
    nx, ny, nz = shape
    k = kmat.reshape(nx // 2, 2, ny // 2, 2, nz // 2, 2, 24, 24)
    out = np.zeros((nx // 2, ny // 2, nz // 2, 24, 24))
    for c, (i, j, k_) in enumerate(CORNERS.tolist()):
        child = k[:, i, :, j, :, k_]
        out += np.einsum("ai,xyzab,bj->xyzij", CHILD_MAPS[c], child, CHILD_MAPS[c], optimize=True)
    return out.reshape(-1, 24, 24)


def prolong(coarse: Any, fine_nodes: tuple[int, int, int], xp: Any) -> Any:
    """Trilinear interpolation of nodal values (3, ...) from a grid to the one twice as fine."""
    out = coarse
    for axis in range(3):
        n_fine = fine_nodes[axis]
        shape = list(out.shape)
        shape[axis + 1] = n_fine
        nxt = xp.zeros(tuple(shape), like=out)
        even = [slice(None)] * 4
        even[axis + 1] = slice(0, n_fine, 2)
        nxt[tuple(even)] = out
        odd = [slice(None)] * 4
        odd[axis + 1] = slice(1, n_fine, 2)
        lo = [slice(None)] * 4
        lo[axis + 1] = slice(0, -1)
        hi = [slice(None)] * 4
        hi[axis + 1] = slice(1, None)
        nxt[tuple(odd)] = 0.5 * (out[tuple(lo)] + out[tuple(hi)])
        out = nxt
    return out


def restrict(fine: Any, coarse_nodes: tuple[int, int, int], xp: Any) -> Any:
    """Transpose of ``prolong``: full-weighting restriction of nodal residuals."""
    out = fine
    for axis in range(3):
        n_coarse = coarse_nodes[axis]
        shape = list(out.shape)
        shape[axis + 1] = n_coarse
        nxt = xp.zeros(tuple(shape), like=out)
        even = [slice(None)] * 4
        even[axis + 1] = slice(0, None, 2)
        nxt += out[tuple(even)]
        odd = [slice(None)] * 4
        odd[axis + 1] = slice(1, None, 2)
        lo = [slice(None)] * 4
        lo[axis + 1] = slice(0, n_coarse - 1)
        hi = [slice(None)] * 4
        hi[axis + 1] = slice(1, n_coarse)
        nxt[tuple(lo)] += 0.5 * out[tuple(odd)]
        nxt[tuple(hi)] += 0.5 * out[tuple(odd)]
        out = nxt
    return out


def _coarsen_density(density: np.ndarray) -> np.ndarray:
    nx, ny, nz = density.shape
    d = density.reshape(nx // 2, 2, ny // 2, 2, nz // 2, 2)
    return np.asarray(d.mean(axis=(1, 3, 5)))


def _node_touch(density: np.ndarray) -> np.ndarray:
    """Nodes that belong to at least one voxel with material."""
    nx, ny, nz = density.shape
    touch = np.zeros((nx + 1, ny + 1, nz + 1), dtype=bool)
    solid = density > 0
    for i, j, k in CORNERS.tolist():
        touch[i : i + nx, j : j + ny, k : k + nz] |= solid
    return touch


def _assemble(shape: tuple[int, int, int], kmat: np.ndarray) -> sp.csr_matrix:
    nx, ny, nz = shape
    flat = kmat.reshape(-1, 576)
    active = np.abs(flat).max(axis=1) > 0
    cells = np.argwhere(active.reshape(shape))
    corners = cells[:, None, :] + CORNERS[None, :, :]
    nodes = (corners[..., 0] * (ny + 1) + corners[..., 1]) * (nz + 1) + corners[..., 2]
    edof = (3 * nodes[:, :, None] + np.arange(3)).reshape(-1, 24)
    rows = np.repeat(edof, 24, axis=1).ravel()
    cols = np.tile(edof, (1, 24)).ravel()
    vals = flat[active].ravel()
    n = 3 * (nx + 1) * (ny + 1) * (nz + 1)
    return sp.coo_matrix((vals, (rows, cols)), shape=(n, n)).tocsr()


# ---------------------------------------------------------------------------
# The solver.


@dataclass
class GridSolution:
    u: np.ndarray  # (nx+1, ny+1, nz+1, 3) nodal displacements, mm
    compliance: float  # f . u, N.mm
    cg_iterations: int
    converged: bool
    seconds: float = 0.0


@dataclass
class GridSolver:
    """Solve K(rho) u = f on a (nx, ny, nz) voxel grid of pitch h (mm, N, MPa).

    ``density`` is the relative modulus of each voxel (0 for void, 1 for
    solid); ``fixed`` a (nx+1, ny+1, nz+1) bool grid of nodes held in place.
    """

    shape: tuple[int, int, int]
    h: float
    modulus: float
    poisson: float
    backend: str = "numpy"
    xp: Any = field(init=False)
    ke: np.ndarray = field(init=False)
    padded: tuple[int, int, int] = field(init=False)
    n_levels: int = field(init=False)

    def __post_init__(self) -> None:
        # Safety on the estimated largest eigenvalue of D^-1 K; a solve that stalls raises it.
        self._margin = 1.2
        self._cache: tuple[bytes, list[Level]] | None = None
        self._fine: Level | None = None
        self.xp = make_backend(self.backend)
        self.d = elasticity(self.modulus, self.poisson)
        self.ke = element_stiffness(self.h, self.d)
        n_levels = 1
        size = int(np.prod(self.shape))
        while size > COARSE_ELEMENTS and min(self.shape) >= 2 ** (n_levels + 1):
            size //= 8
            n_levels += 1
        self.n_levels = n_levels
        m = 2 ** (n_levels - 1)
        self.padded = (
            -(-self.shape[0] // m) * m,
            -(-self.shape[1] // m) * m,
            -(-self.shape[2] // m) * m,
        )

    # -- set-up -------------------------------------------------------------

    def _levels(self, density: np.ndarray, fixed: np.ndarray) -> list[Level]:
        xp = self.xp
        px, py, pz = self.padded
        nx, ny, nz = self.shape
        rho = np.zeros(self.padded)
        rho[:nx, :ny, :nz] = density
        fix = np.zeros((px + 1, py + 1, pz + 1), dtype=bool)
        fix[: nx + 1, : ny + 1, : nz + 1] = fixed
        levels: list[Level] = []
        kmat: np.ndarray | None = None
        shape = self.padded
        for depth in range(self.n_levels):
            free = _node_touch(rho) & ~fix
            free4 = np.repeat(free[None], 3, axis=0).astype(np.float64)
            # The preconditioner works in single precision; CG stays in double.
            level = Level(
                shape,
                self.h * 2**depth,
                xp.asarray(rho, single=True),
                xp.asarray(free4, single=True),
                xp.asarray(self.ke, single=True),
                None if kmat is None else xp.asarray(kmat, single=True),
            )
            if depth == 0:
                self._fine = Level(
                    shape, self.h, xp.asarray(rho), xp.asarray(free4), xp.asarray(self.ke)
                )
            inv = xp.numpy(diagonal(level, xp)).astype(np.float64)
            # A coarse node that only moves held nodes keeps rounding errors: it is held too.
            moves = inv > 1e-6 * inv.max(initial=0.0)
            free4 = free4 * moves
            level.free = xp.asarray(free4, single=True)
            inv = np.where(moves, 1.0 / np.where(moves, inv, 1.0), 0.0) * free4
            level.inv_diag = xp.asarray(inv, single=True)
            level.lmax = self._margin * self._largest_eigenvalue(level)
            levels.append(level)
            if depth == self.n_levels - 1:
                if kmat is None:
                    kmat = rho.reshape(-1, 1, 1) * self.ke[None]
                self._coarse_setup(shape, kmat, free4)
                break
            if kmat is None:
                kmat = _galerkin_from_density(shape, rho, self.ke, fix)
            else:
                kmat = _galerkin(shape, kmat)
            shape = (shape[0] // 2, shape[1] // 2, shape[2] // 2)
            rho = _coarsen_density(rho)
            fix = fix[::2, ::2, ::2]
        return levels

    def _coarse_setup(
        self, shape: tuple[int, int, int], kmat: np.ndarray, free4: np.ndarray
    ) -> None:
        k = _assemble(shape, kmat)
        free = np.flatnonzero(np.moveaxis(free4, 0, -1).ravel() > 0)  # node-major dofs
        kf = k[free][:, free].tocsc()
        shift = 1e-10 * float(kf.diagonal().mean()) if kf.shape[0] else 0.0
        self._coarse_free = free
        self._coarse_n = free4.size
        self._coarse_shape = (*free4.shape[1:], 3)
        self._coarse_lu = splu(kf + shift * sp.identity(kf.shape[0], format="csc"))

    def _largest_eigenvalue(self, level: Level) -> float:
        """Power iteration on D^-1 K (an estimate from below)."""
        xp = self.xp
        rng = np.random.default_rng(0)
        v = xp.asarray(rng.standard_normal(tuple(level.free.shape))) * level.free
        lam = 1.0
        for _ in range(POWER_STEPS):
            norm = np.sqrt(xp.dot(v, v))
            if norm == 0:
                return 1.0
            v = v / norm
            w = level.inv_diag * apply(level, v, xp)
            lam = xp.dot(v, w)
            v = w
        return max(lam, 1e-12)

    # -- cycle --------------------------------------------------------------

    def _smooth(self, level: Level, u: Any, f: Any) -> Any:
        """Chebyshev iteration on D^-1 K over [lmax / CHEBYSHEV_RANGE, lmax]."""
        xp = self.xp
        hi = level.lmax
        lo = hi / CHEBYSHEV_RANGE
        theta = (hi + lo) / 2
        delta = (hi - lo) / 2
        sigma = theta / delta
        rho = 1 / sigma
        d = level.inv_diag * (f - apply(level, u, xp)) / theta
        u = u + d
        for _ in range(CHEBYSHEV_DEGREE - 1):
            rho_new = 1 / (2 * sigma - rho)
            r = f - apply(level, u, xp)
            d = (rho_new * rho) * d + (2 * rho_new / delta) * (level.inv_diag * r)
            u = u + d
            rho = rho_new
        return u

    def _vcycle(self, levels: list[Level], depth: int, f: Any) -> Any:
        xp = self.xp
        level = levels[depth]
        if depth == len(levels) - 1:
            b = np.moveaxis(xp.numpy(f), 0, -1).ravel()[self._coarse_free]
            x = np.zeros(self._coarse_n)
            if len(b):
                x[self._coarse_free] = self._coarse_lu.solve(b.astype(np.float64))
            return xp.asarray(np.moveaxis(x.reshape(self._coarse_shape), -1, 0), single=True)
        u = self._smooth(level, xp.zeros(tuple(f.shape), like=f), f)
        r = f - apply(level, u, xp)
        coarse = levels[depth + 1]
        cx, cy, cz = coarse.shape
        rc = restrict(r, (cx + 1, cy + 1, cz + 1), xp) * coarse.free
        ec = self._vcycle(levels, depth + 1, rc)
        fx, fy, fz = level.shape
        u = u + prolong(ec, (fx + 1, fy + 1, fz + 1), xp) * level.free
        return self._smooth(level, u, f)

    # -- public -------------------------------------------------------------

    def solve(
        self,
        density: np.ndarray,
        fixed: np.ndarray,
        force: np.ndarray,
        warm: np.ndarray | None = None,
        *,
        tol: float = 1e-6,
        max_iterations: int = 400,
    ) -> GridSolution:
        """Displacements for nodal forces ``force`` ((nx+1, ny+1, nz+1, 3), newtons)."""
        started = time.perf_counter()
        xp = self.xp
        key = density.tobytes() + np.packbits(fixed).tobytes()
        if self._cache is not None and self._cache[0] == key:
            levels = self._cache[1]
        else:
            levels = self._levels(density, fixed)
            self._cache = (key, levels)
        fine = self._fine
        assert fine is not None

        def precondition(r: Any) -> Any:
            return xp.double(self._vcycle(levels, 0, xp.single(r)))

        nodes = tuple(n + 1 for n in self.padded)

        def pad(a: np.ndarray) -> Any:
            out = np.zeros((3, *nodes))
            out[:, : a.shape[0], : a.shape[1], : a.shape[2]] = np.moveaxis(a, -1, 0)
            return xp.asarray(out)

        f = pad(force) * fine.free
        u = pad(warm) * fine.free if warm is not None else xp.zeros((3, *nodes))
        norm_f = np.sqrt(xp.dot(f, f)) or 1.0
        iterations = 0
        converged = False
        while not converged and iterations < max_iterations:
            u, used, converged = self._cg(
                fine, f, u, precondition, tol * norm_f, max_iterations - iterations
            )
            iterations += max(used, 1)
            if not converged:
                # Stalled: the eigenvalue bound of the smoother was probably too low.
                # Keep the larger one for the next designs, which are close to this one.
                self._margin *= 1.6
                for level in levels:
                    level.lmax *= 1.6
        nx, ny, nz = self.shape
        u_np = np.moveaxis(xp.numpy(u)[:, : nx + 1, : ny + 1, : nz + 1], 0, -1)
        compliance = float(np.vdot(force, u_np))
        return GridSolution(
            u_np, compliance, iterations, bool(converged), time.perf_counter() - started
        )

    def _cg(  # noqa: PLR0917 - internal
        self, fine: Level, f: Any, u: Any, precondition: Any, stop: float, budget: int
    ) -> tuple[Any, int, bool]:
        """Preconditioned conjugate gradients from u; stop when |r| <= stop, or when stalled."""
        xp = self.xp
        r = f - apply(fine, u, xp)
        if np.sqrt(xp.dot(r, r)) <= stop:
            return u, 0, True
        z = precondition(r)
        p = z
        rz = xp.dot(r, z)
        before = math.inf
        for iteration in range(1, budget + 1):
            q = apply(fine, p, xp)
            alpha = rz / xp.dot(p, q)
            u = u + alpha * p
            r = r - alpha * q
            size = float(np.sqrt(xp.dot(r, r)))
            if size <= stop:
                return u, iteration, True
            if iteration % STALL == 0:
                if not size < before / 2:
                    return u, iteration, False
                before = size
            z = precondition(r)
            rz_new = xp.dot(r, z)
            p = z + (rz_new / rz) * p
            rz = rz_new
        return u, budget, False

    # -- post-processing ----------------------------------------------------

    def element_displacements(self, u: np.ndarray) -> np.ndarray:
        """(nx, ny, nz, 24) displacements of each voxel's corners."""
        nx, ny, nz = self.shape
        ue = np.empty((nx, ny, nz, 24))
        for c, s in enumerate(_corner_slices(self.shape)):
            ue[..., 3 * c : 3 * c + 3] = u[s]
        return ue

    def element_energy(self, u: np.ndarray) -> np.ndarray:
        """u_e^T K0 u_e per voxel (twice the strain energy of a full voxel), N.mm."""
        ue = self.element_displacements(u).reshape(-1, 24)
        out = np.einsum("ei,ij,ej->e", ue, self.ke, ue, optimize=True)
        return np.asarray(out.reshape(self.shape))

    def von_mises(self, u: np.ndarray) -> np.ndarray:
        """Von Mises stress at each voxel centre for a full voxel, MPa."""
        b = strain_matrix(self.h, 0, 0, 0)
        ue = self.element_displacements(u).reshape(-1, 24)
        sx, sy, sz, txy, tyz, tzx = ((ue @ b.T) @ self.d.T).T
        vm = np.sqrt(
            0.5 * ((sx - sy) ** 2 + (sy - sz) ** 2 + (sz - sx) ** 2)
            + 3 * (txy**2 + tyz**2 + tzx**2)
        )
        return np.asarray(vm.reshape(self.shape))
