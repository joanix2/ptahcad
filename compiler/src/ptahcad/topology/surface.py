"""From voxels to printable surfaces, and from surfaces to voxels (ADR-020).

* ``voxelize``: which voxel centres lie inside a closed triangle mesh, by ray
  parity along +Z (numpy only).
* ``smooth_surface``: blur the 0/1 voxel field, take its 0.5 iso-surface by
  marching cubes, relax it with Taubin smoothing (no shrinkage), then clip it to
  the exact domain, add the exact keep shapes and cut the exact keep-out shapes
  with Manifold booleans.
  The crumbs that the cuts leave are dropped.
"""

from __future__ import annotations

from dataclasses import dataclass

import manifold3d as m3d
import numpy as np
from scipy import ndimage
from skimage.measure import marching_cubes


@dataclass(frozen=True)
class Mesh:
    vertices: np.ndarray  # (n, 3) float, mm
    faces: np.ndarray  # (m, 3) int

    @property
    def volume(self) -> float:
        v = self.vertices[self.faces]
        return float(np.einsum("ij,ij->i", v[:, 0], np.cross(v[:, 1], v[:, 2])).sum() / 6)


def voxelize(mesh: Mesh, shape: tuple[int, int, int], h: float, origin: np.ndarray) -> np.ndarray:
    """Bool grid of the voxels whose centre is inside the closed mesh."""
    out = np.zeros(shape, dtype=bool)
    tri = mesh.vertices[mesh.faces]
    if not len(tri):
        return out
    nx, ny, nz = shape
    # Tiny offsets so that rays never graze an edge or a vertex of the mesh.
    xs = origin[0] + h * (np.arange(nx) + 0.5) + 1.234e-7 * h
    ys = origin[1] + h * (np.arange(ny) + 0.5) + 2.345e-7 * h
    zs = origin[2] + h * (np.arange(nz) + 0.5)
    a, b, c = tri[:, 0], tri[:, 1], tri[:, 2]
    lo = tri[:, :, :2].min(axis=1)
    hi = tri[:, :, :2].max(axis=1)
    for i, x in enumerate(xs):
        in_x = (lo[:, 0] <= x) & (hi[:, 0] >= x)
        if not in_x.any():
            continue
        ta, tb, tc = a[in_x], b[in_x], c[in_x]
        tlo, thi = lo[in_x, 1], hi[in_x, 1]
        for j, y in enumerate(ys):
            sel = (tlo <= y) & (thi >= y)
            if not sel.any():
                continue
            pa, pb, pc = ta[sel], tb[sel], tc[sel]
            d = (pb[:, 1] - pc[:, 1]) * (pa[:, 0] - pc[:, 0]) + (pc[:, 0] - pb[:, 0]) * (
                pa[:, 1] - pc[:, 1]
            )
            ok = np.abs(d) > 1e-12
            if not ok.any():
                continue
            pa, pb, pc, d = pa[ok], pb[ok], pc[ok], d[ok]
            w1 = (
                (pb[:, 1] - pc[:, 1]) * (x - pc[:, 0]) + (pc[:, 0] - pb[:, 0]) * (y - pc[:, 1])
            ) / d
            w2 = (
                (pc[:, 1] - pa[:, 1]) * (x - pc[:, 0]) + (pa[:, 0] - pc[:, 0]) * (y - pc[:, 1])
            ) / d
            w3 = 1 - w1 - w2
            hit = (w1 >= 0) & (w2 >= 0) & (w3 >= 0)
            if not hit.any():
                continue
            z_hits = np.sort(w1[hit] * pa[hit, 2] + w2[hit] * pb[hit, 2] + w3[hit] * pc[hit, 2])
            crossings = np.searchsorted(z_hits, zs)
            out[i, j, :] = crossings % 2 == 1
    return out


def to_manifold(mesh: Mesh) -> m3d.Manifold:
    return m3d.Manifold(
        m3d.Mesh(
            vert_properties=np.ascontiguousarray(mesh.vertices, dtype=np.float32),
            tri_verts=np.ascontiguousarray(mesh.faces, dtype=np.uint32),
        )
    )


def from_manifold(solid: m3d.Manifold) -> Mesh:
    out = solid.to_mesh()
    return Mesh(
        np.asarray(out.vert_properties[:, :3], dtype=float),
        np.asarray(out.tri_verts, dtype=np.int64),
    )


def _taubin(mesh: Mesh, iterations: int = 12, lam: float = 0.5, mu: float = -0.53) -> Mesh:
    v = mesh.vertices.copy()
    f = mesh.faces
    edges = np.concatenate([f[:, [0, 1]], f[:, [1, 2]], f[:, [2, 0]]])
    edges = np.unique(np.sort(edges, axis=1), axis=0)
    i = np.concatenate([edges[:, 0], edges[:, 1]])
    j = np.concatenate([edges[:, 1], edges[:, 0]])
    degree = np.bincount(i, minlength=len(v)).astype(float)
    degree[degree == 0] = 1
    for _ in range(iterations):
        for factor in (lam, mu):
            mean = np.zeros_like(v)
            np.add.at(mean, i, v[j])
            v = v + factor * (mean / degree[:, None] - v)
    return Mesh(v, f)


def voxel_surface(solid: np.ndarray, h: float, origin: np.ndarray, blur: float = 0.8) -> Mesh:
    """Smoothed iso-surface of a voxel design (no booleans)."""
    padded = np.pad(solid.astype(float), 2)
    field = ndimage.gaussian_filter(padded, blur) if blur > 0 else padded
    if field.max() < 0.5:
        return Mesh(np.zeros((0, 3)), np.zeros((0, 3), dtype=np.int64))
    # Blurring thins slender members; pick the level that keeps the voxel volume.
    n = int(solid.sum())
    level = float(np.partition(field.ravel(), -n)[-n]) if 0 < n < field.size else 0.5
    level = min(0.5, max(0.25, level))
    verts, faces, _, _ = marching_cubes(  # type: ignore[no-untyped-call]
        field, level=level, spacing=(h, h, h)
    )
    # Padding shifts indices by 2 voxels; voxel i spans [i, i+1] h, centre at i + 0.5.
    verts = verts + np.asarray(origin) + h * (0.5 - 2)
    # marching_cubes orients faces towards lower values: flip to point outwards.
    mesh = Mesh(verts, faces[:, ::-1].astype(np.int64))
    return _taubin(mesh)


def distance_surface(
    solid: np.ndarray, h: float, origin: np.ndarray, smoothing: float = 0.8, refine: int = 2
) -> Mesh:
    """Smooth surface of a voxel design from its signed distance field (ADR-029).

    The voxels are split ``refine`` times per side; the signed distance to their
    boundary is blurred by ``smoothing`` voxels, which rounds the stairs of the voxel
    faces into continuous curvature without eating thin members as a blur of the 0/1
    field does; the iso-level is the one that keeps the voxel volume. A light Taubin
    pass then evens the triangles.
    """
    if not solid.any():
        return Mesh(np.zeros((0, 3)), np.zeros((0, 3), dtype=np.int64))
    pad = 2
    fine = np.pad(solid, pad).repeat(refine, 0).repeat(refine, 1).repeat(refine, 2)
    outside = ndimage.distance_transform_edt(~fine)
    inside = ndimage.distance_transform_edt(fine)
    sdf = np.where(fine, 0.5 - inside, outside - 0.5)  # in fine cells, negative inside
    field = ndimage.gaussian_filter(sdf, smoothing * refine) if smoothing > 0 else sdf
    n = int(fine.sum())
    level = float(np.partition(field.ravel(), n - 1)[n - 1]) if n < field.size else 0.0
    level = min(max(level, -0.5 * refine), 0.5 * refine)
    step = h / refine
    verts, faces, _, _ = marching_cubes(  # type: ignore[no-untyped-call]
        -field, level=-level, spacing=(step, step, step)
    )
    # Fine cell i spans [i, i + 1] step from the padded origin; its centre is at i + 0.5.
    verts = verts + np.asarray(origin) + step * 0.5 - h * pad
    return _taubin(Mesh(verts, faces[:, ::-1].astype(np.int64)), iterations=4)


def _main_pieces(
    body: m3d.Manifold, kept: m3d.Manifold, crumb: float = 0.02
) -> tuple[m3d.Manifold, int]:
    """The body without its crumbs, and how many pieces remain besides the largest one.

    A crumb is a piece under ``crumb`` of the largest one that is not mostly a ``kept`` shape.
    """
    pieces = sorted(body.decompose(), key=lambda piece: -piece.volume())
    if len(pieces) < 2:
        return body, 0
    whole = [
        piece
        for piece in pieces
        if piece.volume() >= crumb * pieces[0].volume()
        or (piece ^ kept).volume() > 0.5 * piece.volume()
    ]
    return m3d.Manifold.batch_boolean(whole, m3d.OpType.Add), len(whole) - 1


def smooth_surface(
    solid: np.ndarray,
    h: float,
    origin: np.ndarray,
    keep: list[Mesh],
    avoid: list[Mesh],
    *,
    domain: Mesh | None = None,
) -> tuple[Mesh, list[str]]:
    """Printable surface: smoothed voxels inside the domain, plus keep, minus keep-out shapes."""
    notes: list[str] = []
    raw = distance_surface(solid, h, origin)
    try:
        body = to_manifold(raw)
        if body.status() != m3d.Error.NoError:
            raise ValueError(str(body.status()))
        if domain is not None:  # smoothing swells the voxels by a fraction of their side
            body = body ^ to_manifold(domain)
        kept = m3d.Manifold.batch_boolean([to_manifold(shape) for shape in keep], m3d.OpType.Add)
        body = body + kept
        for shape in avoid:
            body = body - to_manifold(shape)
        body, loose = _main_pieces(body, kept)
        if loose:
            notes.append(f"the part is in {loose + 1} pieces: join them with a keep shape")
        return from_manifold(body), notes
    except Exception as exc:  # Manifold rejects meshes that are not closed 2-manifolds
        notes.append(f"booleans skipped ({exc}); the surface is the smoothed voxels only")
        return raw, notes


def vertex_values(
    mesh: Mesh, grid: np.ndarray, solid: np.ndarray, h: float, origin: np.ndarray
) -> np.ndarray:
    """Value of the nearest solid voxel at each vertex (stress map for display)."""
    if not len(mesh.vertices) or not solid.any():
        return np.zeros(len(mesh.vertices))
    _, nearest = ndimage.distance_transform_edt(~solid, return_indices=True)
    idx = np.floor((mesh.vertices - origin) / h).astype(int)
    for a in range(3):
        idx[:, a] = np.clip(idx[:, a], 0, solid.shape[a] - 1)
    ni = nearest[:, idx[:, 0], idx[:, 1], idx[:, 2]]
    out: np.ndarray = np.asarray(grid[ni[0], ni[1], ni[2]])
    return out
