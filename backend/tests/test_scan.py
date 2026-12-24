"""3D scans (ADR-030): a scan-like file becomes a closed library object."""

import struct

import numpy as np
import pytest
from ptahcad import api
from ptahcad.geometry import meshfile

from studio_api.services import scan

# A 60 x 40 x 20 mm block with a 20 x 20 x 10 mm boss on top, scanned on a
# turntable: no bottom, noisy, in metres, tilted, with a speck of dust.
W, D, H = 60.0, 40.0, 20.0


def _box(lo, hi, faces_wanted):
    (x0, y0, z0), (x1, y1, z1) = lo, hi
    corners = np.array(
        [[x, y, z] for z in (z0, z1) for y in (y0, y1) for x in (x0, x1)], dtype=float
    )
    quads = {
        "bottom": (0, 2, 3, 1),
        "top": (4, 5, 7, 6),
        "front": (0, 1, 5, 4),
        "back": (2, 6, 7, 3),
        "left": (0, 4, 6, 2),
        "right": (1, 3, 7, 5),
    }
    tris = []
    for name in faces_wanted:
        a, b, c, d = quads[name]
        tris += [(a, b, c), (a, c, d)]
    return corners, np.array(tris)


def _subdivide(v, f, times):
    for _ in range(times):
        mids: dict[tuple[int, int], int] = {}
        verts = list(map(tuple, v))

        def mid(i, j, mids=mids, verts=verts, v=v):
            k = (min(i, j), max(i, j))
            if k not in mids:
                mids[k] = len(verts)
                verts.append(tuple((v[i] + v[j]) / 2))
            return mids[k]

        out = []
        for i, j, k in f:
            ij, jk, ki = mid(i, j), mid(j, k), mid(k, i)
            out += [(i, ij, ki), (ij, j, jk), (ki, jk, k), (ij, jk, ki)]
        v, f = np.array(verts), np.array(out)
    return v, f


def scan_like() -> bytes:
    sides = ("top", "front", "back", "left", "right")
    v1, f1 = _box((-W / 2, -D / 2, 0), (W / 2, D / 2, H), sides)
    v2, f2 = _box((-10, -10, H), (10, 10, H + 10), sides)
    v1, f1 = _subdivide(v1, f1, 3)
    v2, f2 = _subdivide(v2, f2, 3)
    v = np.vstack([v1, v2])
    f = np.vstack([f1, f2 + len(v1)])
    v = v + np.random.default_rng(3).normal(0, 0.05, v.shape)
    a, b = 0.4, 0.25
    rz = np.array([[np.cos(a), -np.sin(a), 0], [np.sin(a), np.cos(a), 0], [0, 0, 1]])
    rx = np.array([[1, 0, 0], [0, np.cos(b), -np.sin(b)], [0, np.sin(b), np.cos(b)]])
    v = v @ (rz @ rx).T + [5, 6, 7]
    speck = np.array([[80, 80, 80], [81, 80, 80], [80, 81, 80], [80, 80, 81]], float)
    f = np.vstack([f, np.array([[0, 2, 1], [0, 1, 3], [0, 3, 2], [1, 2, 3]]) + len(v)])
    v = np.vstack([v, speck]) / 1000
    head = (
        "ply\nformat binary_little_endian 1.0\n"
        f"element vertex {len(v)}\nproperty float x\nproperty float y\nproperty float z\n"
        f"element face {len(f)}\nproperty list uchar int vertex_indices\nend_header\n"
    ).encode()
    body = b"".join(struct.pack("<3f", *p) for p in v)
    body += b"".join(struct.pack("<B3i", 3, *t) for t in f)
    return head + body


@pytest.fixture
def library(tmp_path, monkeypatch):
    monkeypatch.setattr(scan, "LIBRARY", tmp_path)
    monkeypatch.setenv("PTAHCAD_MESH_PATH", str(tmp_path))
    return tmp_path


def test_a_scan_becomes_a_closed_upright_solid(client):
    r = client.post("/api/scan/upload?name=bloc.ply", content=scan_like())
    assert r.status_code == 200, r.text
    p = r.json()
    assert p["unit"] == "m"
    assert p["raw"]["open_edges"] > 0
    assert p["method"] == "fermé par le dessous"
    assert any("isolé" in w for w in p["warnings"])
    sx, sy, sz = p["size_mm"]
    # Envelope: never smaller than the object, about one voxel bigger at most.
    assert W - 0.5 <= sx <= W + 2.5 and D - 0.5 <= sy <= D + 2.5 and H + 10 - 0.5 <= sz <= H + 12
    assert p["bbox_mm"][0][2] == 0.0
    assert p["triangles"] <= 4000
    pos = np.array(p["mesh"]["positions"]).reshape(-1, 3)
    top = pos[pos[:, 2] > H + 5]
    assert np.ptp(top[:, 0]) < 25  # the boss is up: the open side went down
    mesh = meshfile.TriangleMesh(
        tuple(map(tuple, pos)), tuple(map(tuple, np.array(p["mesh"]["indices"]).reshape(-1, 3)))
    )
    assert mesh.open_edges() == 0 and mesh.volume() > 0


def test_options_turn_the_scan_and_change_the_unit(client):
    upload = client.post("/api/scan/upload?name=bloc.ply", content=scan_like()).json()["upload"]
    turned = client.post(
        "/api/scan/prepare", json={"upload": upload, "options": {"turns": [["x", 1]]}}
    ).json()
    _sx, sy, sz = turned["size_mm"]
    assert sz > sy  # a quarter turn about X swaps Y and Z
    assert sz == pytest.approx(D, abs=2.5)
    bad = client.post("/api/scan/prepare", json={"upload": upload, "options": {"unit": "yd"}})
    assert bad.status_code == 422
    assert client.post("/api/scan/prepare", json={"upload": "nope"}).status_code == 404


def test_bad_files_are_refused(client):
    assert client.post("/api/scan/upload?name=x.dxf", content=b"0").status_code == 422
    assert client.post("/api/scan/upload?name=x.stl", content=b"").status_code == 422
    r = client.post("/api/scan/upload?name=x.stl", content=b"solid x\nvertex 1 2\n")
    assert r.status_code == 422


def test_inbox_lists_and_imports_the_scanner_exports(client, tmp_path, monkeypatch):
    monkeypatch.setenv("PTAHCAD_SCAN_INBOX", str(tmp_path))
    (tmp_path / "bloc.ply").write_bytes(scan_like())
    (tmp_path / "notes.txt").write_text("x")
    listing = client.get("/api/scan/inbox").json()
    assert listing["exists"] and [f["name"] for f in listing["files"]] == ["bloc.ply"]
    assert client.post("/api/scan/inbox/bloc.ply").json()["unit"] == "m"
    assert client.post("/api/scan/inbox/..%2Fsecret.ply").status_code == 404
    assert client.post("/api/scan/inbox/absent.ply").status_code == 404


def test_save_writes_a_library_object_that_builds(client, library):
    upload = client.post("/api/scan/upload?name=bloc.ply", content=scan_like()).json()["upload"]
    meta = {
        "id": "bloc_scan",
        "label": "Bloc (scan)",
        "mass_g": 42,
        "holes": [
            {"x": -25, "y": -15, "z": 0, "d": 3},
            {"x": 25, "y": -15, "z": 0, "d": 3},
            {"x": -25, "y": 15, "z": 0, "d": 3},
            {"x": 25, "y": 15, "z": 0, "d": 3},
        ],
        "keep_clear": [{"center": [40, 0, 10], "size": [20, 30, 20]}],
    }
    r = client.post("/api/scan/save", json={"upload": upload, "meta": meta})
    assert r.status_code == 200, r.text
    saved = r.json()
    assert saved["ok"], saved["diagnostics"]
    text = (library / "bloc_scan.ptah").read_text()
    assert 'mesh("scans/bloc_scan.stl")' in text and "lumped(42g)" in text
    assert "let bloc_scan_holes = [(-25mm, -15mm)" in text
    assert "keep_clear = bloc_scan_keep_clear" in text
    assert (library / "scans" / "bloc_scan.stl").is_file()
    again = client.post("/api/scan/save", json={"upload": upload, "meta": meta})
    assert again.status_code == 409
    bad = client.post("/api/scan/save", json={"upload": upload, "meta": {"id": "Bad Name"}})
    assert bad.status_code == 422

    # Placed on a plate, with a wall inside its keep-clear zone: built and warned.
    program = (
        text
        + """
part plate {
    geometry = translate(box(120mm, 60mm, 3mm), (0mm, 0mm, -1.5mm))
    interface top = mount(axis = Z)
    interface side = mount(origin = (40mm, 0mm, 0mm), axis = Z)
}
part wall {
    geometry = translate(box(4mm, 40mm, 25mm), (0mm, 0mm, 12.5mm))
    interface under = mount(axis = (0, 0, -1))
}
assembly test {
    instance p = plate
    instance s = bloc_scan
    instance w = wall
    ground p.top
    joint seat = fixed(p.top, s.under)
    joint stop = fixed(p.side, w.under)
}
"""
    )
    built = api.build(api.check_source(program), None)
    codes = [d.code for d in built.diagnostics]
    assert "W_ASM_KEEP_CLEAR" in codes, codes
    assert not any(c.startswith("E_") for c in codes), codes
