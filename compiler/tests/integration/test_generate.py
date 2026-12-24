"""``generate`` end to end: checking, regions, BESO run, surface and STL (ADR-020)."""

from __future__ import annotations

import struct
from pathlib import Path

import pytest

from ptahcad.api import check_file, check_source, generate
from ptahcad.topology import GenerateResult, Step, calculix, stl_bytes

EXAMPLE = Path(__file__).resolve().parents[2] / "examples" / "support_tube.ptah"

PROGRAM = """
param push: Force = 20N
let beam = box(24mm, 6mm, 8mm)
let wall = translate(box(2mm, 6mm, 8mm), (-11mm, 0mm, 0mm))
let tip = translate(box(2mm, 2mm, 2mm), (11mm, 0mm, -3mm))
let pair = (tip, (0N, 0N, -push))
generate g {
    domain = beam
    keep = translate(box(2mm, 6mm, 2mm), (0mm, 0mm, 3mm))
    avoid = [translate(box(4mm, 8mm, 2mm), (2mm, 0mm, 0mm))]
    fixed = [wall]
    loads = [pair]
    volume = 0.5
    voxel = 1mm
    material = PLA
    iterations = 40
    FIELDS
}
"""


def program(fields: str = "") -> str:
    return PROGRAM.replace("FIELDS", fields)


def codes(source: str) -> list[str]:
    return [d.code for d in check_source(source).diagnostics]


def test_the_checker_types_every_field() -> None:
    assert codes(program()) == []
    assert "E_GENERATE_UNKNOWN_FIELD" in codes(program("colour = 3"))
    assert "E_GENERATE_DUPLICATE_FIELD" in codes(program("volume = 0.4"))
    assert "E_TYPE_MISMATCH" in codes(program("min_member = 3"))
    assert "E_TYPE_MISMATCH" in codes(program("modulus = 3mm"))
    missing = "generate h { domain = box(1mm, 1mm, 1mm) volume = 0.5 }"
    assert codes(missing).count("E_GENERATE_MISSING_FIELD") == 2
    unknown = program("min_member = w").replace("param push", "unknown w: Length\nparam push")
    assert "E_GENERATE_NOT_CONSTANT" in codes(unknown)
    assert codes(program("attached = translate(box(4mm, 6mm, 8mm), (20mm, 0mm, 0mm))")) == []
    assert "E_TYPE_MISMATCH" in codes(program("attached = 3mm"))
    as_value = program() + "\nlet x = g"
    assert "E_TYPE_MISMATCH" in codes(as_value)
    typed = check_source(program()).typed
    assert typed is not None
    assert [g.symbol.name for g in typed.generates] == ["g"]
    assert typed.generates[0].field("material") is not None


def test_a_dry_run_sets_up_the_grid_and_the_regions() -> None:
    result = generate(check_source(program()), "g", dry_run=True)
    assert isinstance(result, GenerateResult)
    assert result.diagnostics == ()
    roles = [r.role for r in result.regions]
    assert roles == ["domain", "keep", "avoid", "fixed", "load"]
    stats = result.stats
    assert stats["voxel_mm"] == 1.0
    assert stats["grid"] == [24, 6, 8]
    # The keep-out box removes 4 x 6 x 2 voxels of the domain.
    assert stats["design_voxels"] == 24 * 6 * 8 - 4 * 6 * 2
    assert stats["fixed_voxels"] > 0
    assert stats["load_voxels"][0] > 0
    assert result.regions[-1].force == pytest.approx((0.0, 0.0, -20.0))


def test_a_run_gives_a_lighter_printable_shape() -> None:
    steps: list[int] = []

    def progress(step: Step, solid: object, res: object) -> bool:
        steps.append(step.iteration)
        return True

    result = generate(check_source(program()), "g", progress=progress)
    assert result.ok, result.diagnostics
    assert result.converged
    assert steps == [s.iteration for s in result.history]
    stats = result.stats
    assert result.history[-1].volume == pytest.approx(0.5, abs=0.01)
    # The members thinner than two voxels are thickened after that.
    assert 0.49 < stats["volume_fraction"] < 0.6
    assert stats["compliance_nmm"] > stats["compliance_full_nmm"] > 0
    assert stats["mass_g"] == pytest.approx(stats["mesh_volume_mm3"] * 1.24e-3, rel=1e-6)
    assert result.mesh is not None
    assert result.stress is not None
    assert len(result.stress) == len(result.mesh.vertices)
    data = stl_bytes(result.mesh, "g")
    (count,) = struct.unpack("<I", data[80:84])
    assert count == len(result.mesh.faces)
    assert len(data) == 84 + 50 * count
    summary = result.summary()
    assert summary["ok"]
    assert len(summary["history"]) == len(result.history)


def test_a_run_can_be_stopped() -> None:
    result = generate(check_source(program()), "g", progress=lambda *_: False)
    assert result.cancelled
    assert len(result.history) == 1


@pytest.mark.parametrize(
    ("fields", "message"),
    [
        ("", "volume is a fraction"),
        ("", "too many"),
        ("", "holds no voxel"),
        ("", "poisson"),
    ],
)
def test_bad_values_are_reported(fields: str, message: str) -> None:
    source = program()
    if message == "volume is a fraction":
        source = source.replace("volume = 0.5", "volume = 1.5")
    elif message == "too many":
        source = source.replace("voxel = 1mm", "voxel = 0.01mm")
    elif message == "holds no voxel":
        source = source.replace("voxel = 1mm", "voxel = 100mm")
    else:
        source = source.replace("FIELDS", "").replace("iterations = 40", "poisson = 0.7")
    result = generate(check_source(source), "g", dry_run=True)
    assert not result.ok
    assert any(message in d.message for d in result.diagnostics), result.diagnostics


def test_supports_outside_the_domain_are_reported() -> None:
    source = program().replace("(-11mm, 0mm, 0mm)", "(-40mm, 0mm, 0mm)")
    result = generate(check_source(source), "g")
    assert not result.ok
    assert any("no support" in d.message for d in result.diagnostics)


def test_unknown_blocks_and_broken_programs_give_diagnostics() -> None:
    missing = generate(check_source(program()), "nope")
    assert "no generate block 'nope'" in missing.diagnostics[-1].message
    broken = generate(check_source("generate g {"), "g")
    assert not broken.ok
    assert broken.diagnostics


def test_other_unknowns_are_solved_before_the_run() -> None:
    extra = "unknown w: Length in [10mm, 30mm]\nminimize w\npart p { geometry = box(w, w, w) }\n"
    result = generate(check_source(extra + program()), "g", dry_run=True)
    assert result.diagnostics == ()
    assert len(result.regions) == 5
    unsat = "unknown w: Length in [10mm, 30mm]\nrequire w > 40mm\n"
    failed = generate(check_source(unsat + program()), "g", dry_run=True)
    assert not failed.ok
    assert not failed.regions


def test_the_example_checks_and_sets_up() -> None:
    result = generate(check_file(EXAMPLE), "support", dry_run=True)
    assert result.diagnostics == ()
    assert result.stats["design_voxels"] > 5000
    assert {r.role for r in result.regions} == {"domain", "keep", "avoid", "fixed", "load"}


CASES = "cases = [[pair], [(tip, (0N, 5N, 0N))]]"


def test_load_cases_and_symmetry_are_checked_and_set_up() -> None:
    with_cases = program(CASES + "\n    symmetry = Y").replace("    loads = [pair]\n", "")
    assert codes(with_cases) == []
    result = generate(check_source(with_cases), "g", dry_run=True)
    assert result.diagnostics == ()
    assert result.stats["load_cases"] == 2
    assert result.stats["symmetry"] == ["y"]
    assert [r.case for r in result.regions if r.role == "load"] == [0, 1]
    both = program(CASES)
    assert "E_GENERATE_DUPLICATE_FIELD" in codes(both)
    neither = program().replace("    loads = [pair]\n", "")
    assert "E_GENERATE_MISSING_FIELD" in codes(neither)
    assert "E_TYPE_MISMATCH" in codes(program("symmetry = 2mm"))
    assert "E_TYPE_MISMATCH" in codes(program("cases = [3]").replace("    loads = [pair]\n", ""))
    slanted = program("symmetry = (1, 1, 0)")
    bad = generate(check_source(slanted), "g", dry_run=True)
    assert any("symmetry plane" in d.message for d in bad.diagnostics)


@pytest.mark.skipif(not calculix.available(), reason="CalculiX (ccx) not installed")
def test_a_run_can_be_checked_with_calculix() -> None:
    source = program("iterations = 8").replace("    iterations = 40\n", "")
    result = generate(check_source(source), "g", verify=True, backend="numpy")
    check = result.stats["calculix"]
    assert check["ran"], check
    assert check["element"] == "C3D8I"
    ours = result.stats["case_compliance_nmm"][0]
    theirs = check["cases"][0]["compliance_nmm"]
    # Incompatible modes bend more freely than plain hexahedra: softer, same magnitude.
    assert ours <= theirs < 2 * ours


def test_the_cli_writes_the_stl_and_the_summary(tmp_path: Path) -> None:
    from ptahcad.cli import main  # noqa: PLC0415

    source = tmp_path / "g.ptah"
    source.write_text(program("iterations = 6").replace("    iterations = 40\n", ""))
    out = tmp_path / "out"
    assert main(["generate", str(source), "g", "--out", str(out), "--backend", "numpy"]) == 0
    assert (out / "g.stl").stat().st_size > 84
    assert '"history"' in (out / "g.json").read_text()
    assert main(["generate", str(source), "nope", "--out", str(out), "--quiet"]) == 1


def test_the_nozzle_sets_the_thinnest_member() -> None:
    default = generate(check_source(program()), "g", dry_run=True)
    assert default.stats["nozzle_mm"] == pytest.approx(0.4)
    assert default.stats["min_member_mm"] == pytest.approx(2.0)  # 5 lines, 2 voxels too
    wide = generate(check_source(program("nozzle = 0.6mm")), "g", dry_run=True)
    assert wide.stats["min_member_mm"] == pytest.approx(3.0)
    assert "E_TYPE_MISMATCH" in codes(program("nozzle = 3"))
    bad = generate(check_source(program("nozzle = 0mm")), "g", dry_run=True)
    assert any("nozzle" in d.message for d in bad.diagnostics)
    source = program("min_member = 1mm\n    iterations = 4").replace("    iterations = 40\n", "")
    thin = generate(check_source(source), "g", backend="numpy")
    assert any("at least two voxels" in d.message for d in thin.diagnostics)
    assert thin.stats["min_member_mm"] == pytest.approx(2.0)
