"""Triangle meshes read from files: the geometry of scanned objects (ADR-030).

``mesh("scans/jetson_nano.stl")`` makes a solid of a closed triangle mesh, in
millimetres. The file is looked up in the mesh search path: the directories of
``PTAHCAD_MESH_PATH`` (separated by ``os.pathsep``), the reference library
(``compiler/library``) and the current directory. STL (binary or ASCII), OBJ
and PLY (ASCII or binary little-endian) are read with the standard library
only, so that the geometry layer stays free of numerical and CAD packages.
"""

from __future__ import annotations

import hashlib
import math
import os
import struct
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

Vertex = tuple[float, float, float]
Triangle = tuple[int, int, int]

FORMATS = (".stl", ".obj", ".ply")

# compiler/src/ptahcad/geometry/meshfile.py -> compiler/library
LIBRARY_DIR = Path(__file__).resolve().parents[3] / "library"


class MeshFileError(ValueError):
    """A mesh file that cannot be found or read; ``code`` is a diagnostic code."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass(frozen=True, slots=True)
class TriangleMesh:
    """Indexed triangles, vertices in the file's unit (millimetres for ``mesh``)."""

    vertices: tuple[Vertex, ...]
    triangles: tuple[Triangle, ...]

    def bounds(self) -> tuple[Vertex, Vertex]:
        if not self.vertices:
            return (0.0, 0.0, 0.0), (0.0, 0.0, 0.0)
        xs = [v[0] for v in self.vertices]
        ys = [v[1] for v in self.vertices]
        zs = [v[2] for v in self.vertices]
        return (min(xs), min(ys), min(zs)), (max(xs), max(ys), max(zs))

    def volume(self) -> float:
        """Signed volume (positive when the triangles face outwards)."""
        total = 0.0
        v = self.vertices
        for a, b, c in self.triangles:
            (ax, ay, az), (bx, by, bz), (cx, cy, cz) = v[a], v[b], v[c]
            total += ax * (by * cz - bz * cy) - ay * (bx * cz - bz * cx) + az * (bx * cy - by * cx)
        return total / 6

    def open_edges(self) -> int:
        """Edges used by one triangle only: zero for a closed surface."""
        count: dict[tuple[int, int], int] = {}
        for a, b, c in self.triangles:
            for e in ((a, b), (b, c), (c, a)):
                key = (min(e), max(e))
                count[key] = count.get(key, 0) + 1
        return sum(1 for n in count.values() if n == 1)


def search_path() -> list[Path]:
    extra = [Path(p) for p in os.environ.get("PTAHCAD_MESH_PATH", "").split(os.pathsep) if p]
    return [*extra, LIBRARY_DIR, Path.cwd()]


def resolve(name: str) -> Path:
    """The file a ``mesh("...")`` call names, or a ``MeshFileError``."""
    path = Path(name)
    if path.suffix.lower() not in FORMATS:
        raise MeshFileError(
            "E_MESH_FORMAT", f"'{name}': unknown mesh format (expected {', '.join(FORMATS)})"
        )
    if path.is_absolute():
        candidates = [path]
    else:
        if ".." in path.parts:
            raise MeshFileError("E_MESH_NOT_FOUND", f"'{name}': '..' is not allowed in a mesh path")
        candidates = [d / path for d in search_path()]
    for c in candidates:
        if c.is_file():
            return c
    where = ", ".join(str(d) for d in search_path())
    raise MeshFileError("E_MESH_NOT_FOUND", f"mesh file '{name}' not found (searched {where})")


def digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


@lru_cache(maxsize=32)
def _load(path: str, sha: str) -> TriangleMesh:  # sha: a changed file is read again
    del sha
    return parse(Path(path).read_bytes(), Path(path).suffix.lower())


def load(path: Path) -> TriangleMesh:
    return _load(str(path), digest(path))


def parse(data: bytes, suffix: str) -> TriangleMesh:
    """Read STL, OBJ or PLY bytes; equal vertices are merged."""
    readers = {".stl": _stl, ".obj": _obj, ".ply": _ply}
    if suffix not in readers:
        raise MeshFileError("E_MESH_FORMAT", f"unknown mesh format '{suffix}'")
    try:
        soup = readers[suffix](data)
    except (struct.error, ValueError, IndexError, UnicodeDecodeError) as exc:
        raise MeshFileError("E_MESH_INVALID", f"unreadable {suffix} file: {exc}") from None
    mesh = _index(soup)
    if not mesh.triangles:
        raise MeshFileError("E_MESH_INVALID", "the mesh has no triangles")
    if not all(math.isfinite(c) for v in mesh.vertices for c in v):
        raise MeshFileError("E_MESH_INVALID", "the mesh has non-finite coordinates")
    return mesh


def _index(soup: list[tuple[Vertex, Vertex, Vertex]]) -> TriangleMesh:
    index: dict[Vertex, int] = {}
    vertices: list[Vertex] = []
    triangles: list[Triangle] = []
    for tri in soup:
        ids: list[int] = []
        for v in tri:
            key = (round(v[0], 6) + 0.0, round(v[1], 6) + 0.0, round(v[2], 6) + 0.0)
            i = index.get(key)
            if i is None:
                i = index[key] = len(vertices)
                vertices.append(key)
            ids.append(i)
        if len(set(ids)) == 3:  # drop degenerate triangles
            triangles.append((ids[0], ids[1], ids[2]))
    return TriangleMesh(tuple(vertices), tuple(triangles))


def _stl(data: bytes) -> list[tuple[Vertex, Vertex, Vertex]]:
    if len(data) >= 84:
        (count,) = struct.unpack_from("<I", data, 80)
        if len(data) == 84 + 50 * count:
            out = []
            for k in range(count):
                f = struct.unpack_from("<12f", data, 84 + 50 * k)
                out.append(((f[3], f[4], f[5]), (f[6], f[7], f[8]), (f[9], f[10], f[11])))
            return out
    verts: list[Vertex] = []
    for line in data.decode("ascii").splitlines():
        parts = line.split()
        if len(parts) == 4 and parts[0] == "vertex":
            verts.append((float(parts[1]), float(parts[2]), float(parts[3])))
    if len(verts) % 3:
        raise ValueError("ASCII STL with an incomplete facet")
    return [(verts[i], verts[i + 1], verts[i + 2]) for i in range(0, len(verts), 3)]


def _fan(face: list[int]) -> list[tuple[int, int, int]]:
    return [(face[0], face[k], face[k + 1]) for k in range(1, len(face) - 1)]


def _obj(data: bytes) -> list[tuple[Vertex, Vertex, Vertex]]:
    verts: list[Vertex] = []
    out: list[tuple[Vertex, Vertex, Vertex]] = []
    for line in data.decode("utf-8", "replace").splitlines():
        parts = line.split()
        if not parts:
            continue
        if parts[0] == "v":
            verts.append((float(parts[1]), float(parts[2]), float(parts[3])))
        elif parts[0] == "f":
            ids = []
            for p in parts[1:]:
                i = int(p.split("/")[0])
                ids.append(i - 1 if i > 0 else len(verts) + i)
            out.extend((verts[a], verts[b], verts[c]) for a, b, c in _fan(ids))
    return out


_PLY_TYPES = {
    "char": "b", "int8": "b", "uchar": "B", "uint8": "B", "short": "h", "int16": "h",
    "ushort": "H", "uint16": "H", "int": "i", "int32": "i", "uint": "I", "uint32": "I",
    "float": "f", "float32": "f", "double": "d", "float64": "d",
}  # fmt: skip


def _ply(data: bytes) -> list[tuple[Vertex, Vertex, Vertex]]:
    end = data.index(b"end_header")
    header = data[:end].decode("ascii").splitlines()
    body_at = data.index(b"\n", end) + 1
    fmt = "ascii"
    elements: list[tuple[str, int, list[tuple[str, ...]]]] = []
    for line in header:
        parts = line.split()
        if not parts:
            continue
        if parts[0] == "format":
            fmt = parts[1]
        elif parts[0] == "element":
            elements.append((parts[1], int(parts[2]), []))
        elif parts[0] == "property" and elements:
            elements[-1][2].append(tuple(parts[1:]))
    if fmt not in ("ascii", "binary_little_endian"):
        raise ValueError(f"PLY format '{fmt}' is not supported (ascii, binary_little_endian)")
    verts: list[Vertex] = []
    faces: list[list[int]] = []
    if fmt == "ascii":
        tokens = data[body_at:].decode("ascii").split()
        pos = 0
        for name, count, props in elements:
            for _ in range(count):
                row: list[float] = []
                face: list[int] = []
                for p in props:
                    if p[0] == "list":
                        n = int(tokens[pos])
                        face = [int(t) for t in tokens[pos + 1 : pos + 1 + n]]
                        pos += 1 + n
                    else:
                        row.append(float(tokens[pos]))
                        pos += 1
                _keep(name, props, row=row, face=face, verts=verts, faces=faces)
    else:
        pos = body_at
        for name, count, props in elements:
            for _ in range(count):
                row = []
                face = []
                for p in props:
                    if p[0] == "list":
                        cf, vf = _PLY_TYPES[p[1]], _PLY_TYPES[p[2]]
                        (n,) = struct.unpack_from("<" + cf, data, pos)
                        pos += struct.calcsize(cf)
                        face = list(struct.unpack_from(f"<{n}{vf}", data, pos))
                        pos += n * struct.calcsize(vf)
                    else:
                        f = _PLY_TYPES[p[0]]
                        (x,) = struct.unpack_from("<" + f, data, pos)
                        row.append(float(x))
                        pos += struct.calcsize(f)
                _keep(name, props, row=row, face=face, verts=verts, faces=faces)
    return [(verts[a], verts[b], verts[c]) for f in faces for a, b, c in _fan(f)]


def _keep(
    element: str,
    props: list[tuple[str, ...]],
    *,
    row: list[float],
    face: list[int],
    verts: list[Vertex],
    faces: list[list[int]],
) -> None:
    if element == "vertex":
        names = [p[-1] for p in props if p[0] != "list"]
        values = dict(zip(names, row, strict=True))
        verts.append((values["x"], values["y"], values["z"]))
    elif element == "face":
        faces.append(face)


def stl_bytes(mesh: TriangleMesh, name: str = "ptahcad") -> bytes:
    """Binary STL of an indexed mesh (normals from the vertex order)."""
    header = name.encode("ascii", "replace")[:80].ljust(80, b" ")
    out = [header, struct.pack("<I", len(mesh.triangles))]
    v = mesh.vertices
    for a, b, c in mesh.triangles:
        p, q, r = v[a], v[b], v[c]
        u = (q[0] - p[0], q[1] - p[1], q[2] - p[2])
        w = (r[0] - p[0], r[1] - p[1], r[2] - p[2])
        n = (u[1] * w[2] - u[2] * w[1], u[2] * w[0] - u[0] * w[2], u[0] * w[1] - u[1] * w[0])
        length = math.sqrt(n[0] ** 2 + n[1] ** 2 + n[2] ** 2) or 1.0
        out.append(struct.pack("<12fH", *(x / length for x in n), *p, *q, *r, 0))
    return b"".join(out)
