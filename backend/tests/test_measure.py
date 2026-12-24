"""Dimensions measured on a scan (ADR-032): a part of known size, scanned with noise,
rounded edges, no underside, a slightly wrong scale and any orientation."""

import struct

import manifold3d as m3d
import numpy as np
import pytest
from scipy import ndimage
from skimage.measure import marching_cubes

from studio_api.services import measure, scan

SIZE = (50.3, 34.7, 12.4)
HOLES = [(-20.2, -12.1, 1.6), (20.2, -12.1, 1.6), (-20.2, 12.1, 1.6)]
BOSS = (12.0, 7.0, 6.05, 5.2)  # x, y, radius, height above the top


def true_part() -> m3d.Manifold:
    z = SIZE[2]
    part = m3d.Manifold.cube(SIZE, True).translate((0, 0, z / 2))
    bx, by, r, h = BOSS
    part += m3d.Manifold.cylinder(h + 1, r, r, 96).translate((bx, by, z - 1))
    for hx, hy, r in HOLES:
        part -= m3d.Manifold.cylinder(60, r, r, 96).translate((hx, hy, -10))
    return part


def scanned(ppm: float = 0.0, h: float = 0.35) -> tuple[np.ndarray, np.ndarray]:
    sx, sy, sz = SIZE
    bx, by, br, bh = BOSS
    axes = [np.arange(-sx / 2 - 2, sx / 2 + 2, h), np.arange(-sy / 2 - 2, sy / 2 + 2, h)]
    axes.append(np.arange(-2, sz + bh + 2, h))
    x, y, z = np.meshgrid(*axes, indexing="ij")
    q = np.stack([abs(x) - sx / 2, abs(y) - sy / 2, abs(z - sz / 2) - sz / 2])
    d = np.linalg.norm(np.maximum(q, 0), axis=0) + np.minimum(q.max(axis=0), 0)
    d = np.minimum(d, np.maximum(np.hypot(x - bx, y - by) - br, abs(z - sz) - bh))
    for hx, hy, r in HOLES:
        d = np.maximum(d, r - np.hypot(x - hx, y - hy))
    rng = np.random.default_rng(4)
    d = ndimage.gaussian_filter(np.clip(d, -1, 1), 0.15 / h)
    wave = ndimage.gaussian_filter(rng.normal(size=d.shape), 1.0 / h)
    v, f, _, _ = marching_cubes(d + 0.014 * wave / wave.std(), 0, spacing=(h, h, h))
    v = v + [a[0] for a in axes] + rng.normal(0, 0.02, v.shape)
    f = f[v[f].mean(axis=1)[:, 2] > 0.4]  # the turntable hides the underside
    used = np.unique(f)
    index = np.full(len(v), -1)
    index[used] = np.arange(len(used))
    a, b = 0.6, 0.3
    rz = np.array([[np.cos(a), -np.sin(a), 0], [np.sin(a), np.cos(a), 0], [0, 0, 1]])
    rx = np.array([[1, 0, 0], [0, np.cos(b), -np.sin(b)], [0, np.sin(b), np.cos(b)]])
    return v[used] * (1 + ppm * 1e-6) @ (rz @ rx).T + [9, -4, 20], index[f]


def ply(v: np.ndarray, f: np.ndarray) -> bytes:
    head = (
        "ply\nformat binary_little_endian 1.0\n"
        f"element vertex {len(v)}\nproperty float x\nproperty float y\nproperty float z\n"
        f"element face {len(f)}\nproperty list uchar int vertex_indices\nend_header\n"
    ).encode()
    body = v.astype("<f4").tobytes()
    return head + body + b"".join(struct.pack("<B3i", 3, *t) for t in f)


@pytest.fixture(scope="module")
def good() -> scan.Prepared:
    known = (("x", SIZE[0]), ("z", SIZE[2] + BOSS[3]))
    return scan.prepare("part.ply", ply(*scanned(ppm=4000)), scan.Options(known=known))


def test_faces_and_holes_are_found_to_a_few_hundredths(good: scan.Prepared) -> None:
    m = good.report["measures"]
    size = {d["axis"]: d.get("size_mm") for d in m["dimensions"]}
    # The scan is 0.4 % too large: the length measured along X corrects Y as well.
    assert good.report["scale_correction"] == pytest.approx(1 / 1.004, abs=4e-4)
    assert size["x"] == pytest.approx(SIZE[0], abs=0.001)
    assert size["y"] == pytest.approx(SIZE[1], abs=0.02)
    assert size["z"] is None  # the underside was not seen
    holes = [r for r in m["rounds"] if r["kind"] == "hole"]
    assert len(holes) == 3
    assert all(r["d"] == pytest.approx(3.2, abs=0.06) for r in holes)
    centers = np.array([r["center"] for r in holes])
    apart = sorted(np.linalg.norm(centers[i] - centers[j]) for i, j in ((0, 1), (0, 2), (1, 2)))
    assert apart == pytest.approx([24.2, 40.4, np.hypot(24.2, 40.4)], abs=0.02)
    (boss,) = [r for r in m["rounds"] if r["kind"] == "boss"]
    assert boss["d"] == pytest.approx(2 * BOSS[2], abs=0.04)


def test_the_envelope_follows_the_part_and_keeps_its_holes(good: scan.Prepared) -> None:
    mesh = good.mesh
    solid = m3d.Manifold(m3d.Mesh(mesh.vertices.astype("f4"), mesh.faces.astype("u4")))
    part = true_part()
    gaps = []
    for turn in (0, 180):
        turned = solid.rotate((0, 0, turn))
        gaps.append((turned - part).volume() + (part - turned).volume())
    # Volume between the two surfaces, spread over the part: the average distance.
    assert min(gaps) / part.surface_area() < 0.03
    assert solid.genus() == 3
    assert len(mesh.faces) <= 4000


def test_a_wrong_or_useless_length_is_refused_aloud() -> None:
    data = ply(*scanned())
    prepared = scan.prepare("p.ply", data, scan.Options(known=(("x", 60.0),)))
    assert "scale_correction" not in prepared.report
    assert any("cote X ignorée" in w for w in prepared.report["warnings"])
    with pytest.raises(ValueError, match="cote connue invalide"):
        scan.Options.from_json({"known": {"w": 12}})


def test_the_library_entry_names_the_measured_sizes(good: scan.Prepared) -> None:
    text = scan.entry_text("part", {}, good.report)
    assert "let part_size = (50.3mm, 34.7" in text
    assert "17.6mm)" in text  # the thickness given by hand
    assert "let part_faces_z = [" in text
    assert "let part_bosses = [" in text
    assert "échelle calée" in text


def test_a_round_part_has_no_faces_and_inward_triangles_are_turned() -> None:
    ball = m3d.Manifold.sphere(15, 96).to_mesh()
    v, f = np.asarray(ball.vert_properties[:, :3], float), np.asarray(ball.tri_verts, np.int64)
    found = measure.measure(v, f[:, ::-1])
    assert found.planes == []
    assert np.all((found.surface.normal * found.surface.center).sum(axis=1) > 0)
