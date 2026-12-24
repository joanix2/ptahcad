"""ADR-030: reading triangle meshes (STL, OBJ, PLY) for ``mesh("...")``."""

from __future__ import annotations

import struct
from pathlib import Path

import pytest

from ptahcad.api import check_source
from ptahcad.geometry import meshfile
from ptahcad.geometry.ir import MeshFile, bounding_box, primitive_volume, to_json
from ptahcad.geometry.lower import lower_part

# A closed unit-cube-like tetrahedron set: a cube of side 10 mm, 12 triangles.
V = [
    (0, 0, 0),
    (10, 0, 0),
    (10, 10, 0),
    (0, 10, 0),
    (0, 0, 10),
    (10, 0, 10),
    (10, 10, 10),
    (0, 10, 10),
]
F = [
    (0, 2, 1), (0, 3, 2), (4, 5, 6), (4, 6, 7), (0, 1, 5), (0, 5, 4),
    (1, 2, 6), (1, 6, 5), (2, 3, 7), (2, 7, 6), (3, 0, 4), (3, 4, 7),
]  # fmt: skip
CUBE = meshfile.TriangleMesh(tuple((float(a), float(b), float(c)) for a, b, c in V), tuple(F))


def ascii_stl(mesh: meshfile.TriangleMesh) -> bytes:
    out = ["solid cube"]
    for a, b, c in mesh.triangles:
        out.append("facet normal 0 0 0\nouter loop")
        out += [f"vertex {x} {y} {z}" for x, y, z in (mesh.vertices[i] for i in (a, b, c))]
        out.append("endloop\nendfacet")
    out.append("endsolid cube")
    return "\n".join(out).encode()


def obj(mesh: meshfile.TriangleMesh) -> bytes:
    lines = [f"v {x} {y} {z}" for x, y, z in mesh.vertices]
    lines += [f"f {a + 1}/1 {b + 1} {c + 1}" for a, b, c in mesh.triangles]
    return ("# cube\n" + "\n".join(lines)).encode()


def ply_ascii(mesh: meshfile.TriangleMesh) -> bytes:
    head = (
        "ply\nformat ascii 1.0\n"
        f"element vertex {len(mesh.vertices)}\nproperty float x\nproperty float y\n"
        "property float z\nproperty uchar red\n"
        f"element face {len(mesh.triangles)}\nproperty list uchar int vertex_indices\n"
        "end_header\n"
    )
    body = [f"{x} {y} {z} 200" for x, y, z in mesh.vertices]
    body += [f"3 {a} {b} {c}" for a, b, c in mesh.triangles]
    return (head + "\n".join(body) + "\n").encode()


def ply_binary(mesh: meshfile.TriangleMesh) -> bytes:
    # Two cube faces as one quad each would fan; here: triangles, with a double
    # coordinate and an int16 property to exercise the types.
    head = (
        "ply\nformat binary_little_endian 1.0\n"
        f"element vertex {len(mesh.vertices)}\nproperty double x\nproperty double y\n"
        "property double z\nproperty short flag\n"
        f"element face {len(mesh.triangles)}\nproperty list uchar uint vertex_indices\n"
        "end_header\n"
    ).encode()
    body = b"".join(struct.pack("<3dh", *v, 1) for v in mesh.vertices)
    body += b"".join(struct.pack("<B3I", 3, *t) for t in mesh.triangles)
    return head + body


@pytest.mark.parametrize(
    ("suffix", "data"),
    [
        (".stl", meshfile.stl_bytes(CUBE)),
        (".stl", ascii_stl(CUBE)),
        (".obj", obj(CUBE)),
        (".ply", ply_ascii(CUBE)),
        (".ply", ply_binary(CUBE)),
    ],
)
def test_every_format_reads_the_same_closed_cube(suffix: str, data: bytes) -> None:
    mesh = meshfile.parse(data, suffix)
    assert len(mesh.vertices) == 8
    assert len(mesh.triangles) == 12
    assert mesh.open_edges() == 0
    assert mesh.volume() == pytest.approx(1000.0)
    assert mesh.bounds() == ((0, 0, 0), (10, 10, 10))


def test_quads_are_split_and_degenerate_triangles_dropped() -> None:
    data = b"v 0 0 0\nv 1 0 0\nv 1 1 0\nv 0 1 0\nf 1 2 3 4\nf 1 1 2\nf -4 -3 -2\n"
    mesh = meshfile.parse(data, ".obj")
    assert mesh.triangles == ((0, 1, 2), (0, 2, 3), (0, 1, 2))
    assert mesh.open_edges() > 0


@pytest.mark.parametrize(
    ("suffix", "data", "code"),
    [
        (".stl", b"solid x\nvertex 1 2 3\nendsolid", "E_MESH_INVALID"),
        (".stl", b"solid x\nendsolid", "E_MESH_INVALID"),
        (".obj", b"v 1 2\n", "E_MESH_INVALID"),
        (".ply", b"ply\nformat binary_big_endian 1.0\nend_header\n", "E_MESH_INVALID"),
        (".ply", b"no header", "E_MESH_INVALID"),
        (".stl", b"solid x\nvertex nan 0 0\nvertex 1 0 0\nvertex 0 1 0\n", "E_MESH_INVALID"),
        (".step", b"", "E_MESH_FORMAT"),
    ],
)
def test_unreadable_files_are_diagnosed(suffix: str, data: bytes, code: str) -> None:
    with pytest.raises(meshfile.MeshFileError) as err:
        meshfile.parse(data, suffix)
    assert err.value.code == code


def test_resolve_searches_the_mesh_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / "scans").mkdir()
    (tmp_path / "scans" / "cube.stl").write_bytes(meshfile.stl_bytes(CUBE))
    monkeypatch.setenv("PTAHCAD_MESH_PATH", str(tmp_path))
    assert meshfile.resolve("scans/cube.stl") == tmp_path / "scans" / "cube.stl"
    assert meshfile.resolve(str(tmp_path / "scans" / "cube.stl")).is_file()
    for name, code in [
        ("scans/absent.stl", "E_MESH_NOT_FOUND"),
        ("../scans/cube.stl", "E_MESH_NOT_FOUND"),
        ("cube.dxf", "E_MESH_FORMAT"),
    ]:
        with pytest.raises(meshfile.MeshFileError) as err:
            meshfile.resolve(name)
        assert err.value.code == code


def _lower(source: str) -> object:
    result = check_source(source, "t.ptah")
    assert result.ok, result.render()
    assert result.typed is not None
    return lower_part(result.typed, result.typed.parts[0])


def test_mesh_lowers_to_a_mesh_node(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / "cube.stl").write_bytes(meshfile.stl_bytes(CUBE))
    monkeypatch.setenv("PTAHCAD_MESH_PATH", str(tmp_path))
    lowered = _lower('let name = "cube.stl"\npart p { geometry = mesh(name) }')
    shape = lowered.shape  # type: ignore[attr-defined]
    assert isinstance(shape, MeshFile)
    assert to_json(shape)["node"] == "mesh"
    assert to_json(shape)["file"] == "cube.stl"
    assert len(to_json(shape)["sha256"]) == 64
    assert primitive_volume(shape) == pytest.approx(1e-6)
    box = bounding_box(shape)
    assert box.exact
    assert box.high == pytest.approx((0.01, 0.01, 0.01))


def test_mesh_errors_point_at_the_call(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PTAHCAD_MESH_PATH", str(tmp_path))
    open_box = meshfile.TriangleMesh(CUBE.vertices, CUBE.triangles[2:])
    inward = meshfile.TriangleMesh(CUBE.vertices, tuple((a, c, b) for a, b, c in F))
    (tmp_path / "open.stl").write_bytes(meshfile.stl_bytes(open_box))
    (tmp_path / "inward.stl").write_bytes(meshfile.stl_bytes(inward))
    for name, code in [
        ("absent.stl", "E_MESH_NOT_FOUND"),
        ("open.stl", "E_MESH_NOT_CLOSED"),
        ("inward.stl", "E_MESH_INVALID"),
    ]:
        lowered = _lower(f'part p {{ geometry = mesh("{name}") }}')
        assert [d.code for d in lowered.diagnostics] == [code]  # type: ignore[attr-defined]
        assert lowered.diagnostics[0].span.line == 1  # type: ignore[attr-defined]


def test_mesh_takes_a_text() -> None:
    result = check_source("part p { geometry = mesh(3mm) }", "t.ptah")
    assert not result.ok


def test_keep_clear_is_a_single_solid() -> None:
    twice = check_source(
        "component c { keep_clear = box(1mm, 1mm, 1mm)\n keep_clear = box(1mm, 1mm, 1mm) }", "t"
    )
    assert [d.code for d in twice.diagnostics] == ["E_DUPLICATE_KEEP_CLEAR"]
    wrong = check_source("component c { keep_clear = 3mm }", "t.ptah")
    assert not wrong.ok
    fine = check_source("component c { keep_clear = box(1mm, 1mm, 1mm) }", "t.ptah")
    assert fine.ok, fine.render()
    assert fine.typed is not None
    assert fine.typed.parts[0].keep_clear is not None
