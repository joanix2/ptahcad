"""ADR-030: a scanned mesh placed in an assembly, and the space it must keep clear."""

from __future__ import annotations

from pathlib import Path

import pytest

pytest.importorskip("build123d", reason="the 'cad' extra is not installed")

from ptahcad.api import build, check_source
from ptahcad.backends.build123d import realise
from ptahcad.geometry import meshfile
from ptahcad.geometry.lower import lower_part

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

PROGRAM = """
component card {
    geometry = translate(mesh("cube.stl"), (-5mm, -5mm, 0mm))
    keep_clear = translate(box(10mm, 10mm, 10mm), (15mm, 0mm, 5mm))
    interface under = mount(axis = (0, 0, -1))
}
part base {
    geometry = translate(box(60mm, 30mm, 4mm), (0mm, 0mm, -2mm))
    interface top = mount(axis = Z)
    interface side = mount(origin = (WALL_Xmm, 0mm, 0mm), axis = Z)
}
part wall {
    geometry = translate(box(4mm, 20mm, 20mm), (0mm, 0mm, 10mm))
    interface under = mount(axis = (0, 0, -1))
}
assembly a {
    instance b = base
    instance c = card
    instance w = wall
    ground b.top
    joint seat = fixed(b.top, c.under)
    joint stop = fixed(b.side, w.under)
}
"""


@pytest.fixture(autouse=True)
def cube(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    mesh = meshfile.TriangleMesh(tuple((float(a), float(b), float(c)) for a, b, c in V), tuple(F))
    (tmp_path / "cube.stl").write_bytes(meshfile.stl_bytes(mesh))
    monkeypatch.setenv("PTAHCAD_MESH_PATH", str(tmp_path))


def test_a_mesh_is_realised_as_a_closed_solid() -> None:
    result = check_source('part p { geometry = mesh("cube.stl") }', "t.ptah")
    assert result.typed is not None
    lowered = lower_part(result.typed, result.typed.parts[0])
    assert lowered.shape is not None
    solid = realise(lowered.shape).part
    assert solid is not None
    assert solid.is_valid
    assert solid.volume == pytest.approx(1000.0)


@pytest.mark.parametrize(("wall_x", "warned"), [(18, True), (40, False)])
def test_a_body_inside_the_keep_clear_zone_is_reported(wall_x: int, warned: bool) -> None:
    result = check_source(PROGRAM.replace("WALL_X", str(wall_x)), "t.ptah")
    assert result.ok, result.render()
    built = build(result, None)
    codes = [d.code for d in built.diagnostics]
    assert ("W_ASM_KEEP_CLEAR" in codes) is warned, codes
    assert "W_ASM_INTERFERENCE" not in codes
    zone = built.assemblies[0]["keep_clear"]
    inside = {c["body"]: c["inside_mm3"] for c in zone}
    # Wall x 16..20 against zone x 10..20, y -5..5, z 0..10: 4 x 10 x 10 mm.
    assert inside["w"] == (pytest.approx(400.0) if warned else 0.0)
