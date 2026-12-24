"""The CLI as an external tool (subprocess), as an LLM agent would use it."""

import json
import subprocess
import sys
from pathlib import Path

import pytest

from ptahcad.cli import main
from ptahcad.pcb.kicad_run import footprint_dirs
from tests.unit.test_place import CHOICES, SOURCE

pytestmark = pytest.mark.e2e

EXAMPLES = Path(__file__).resolve().parents[2] / "examples"


def run(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "ptahcad.cli", *args],
        capture_output=True,
        text=True,
        check=False,
    )


def test_check_ok() -> None:
    proc = run("check", str(EXAMPLES / "plate.ptah"))
    assert proc.returncode == 0
    assert proc.stdout.strip().endswith("plate.ptah: ok")


def test_check_errors_human() -> None:
    proc = run("check", str(EXAMPLES / "invalid_units.ptah"))
    assert proc.returncode == 1
    assert "error[E_DIMENSION_MISMATCH]: cannot add Length and Angle" in proc.stderr
    assert "hint: did you mean 'width'?" in proc.stderr


def test_check_json() -> None:
    proc = run("check", "--json", str(EXAMPLES / "invalid_units.ptah"))
    assert proc.returncode == 1
    report = json.loads(proc.stdout)
    assert report["format_version"] == 1
    assert [d["code"] for d in report["diagnostics"]] == [
        "E_EMPTY_DOMAIN",
        "E_DIMENSION_MISMATCH",
        "E_UNDEFINED_NAME",
    ]


def test_ast_and_typed_dumps(tmp_path: Path) -> None:
    proc = run("ast", str(EXAMPLES / "plate.ptah"))
    assert proc.returncode == 0
    assert json.loads(proc.stdout)["program"]["module"] == "examples.plate"
    proc = run("ast", "--spans", str(EXAMPLES / "plate.ptah"))
    assert '"line"' in proc.stdout
    proc = run("typed", str(EXAMPLES / "plate_min_width.ptah"))
    assert proc.returncode == 0
    data = json.loads(proc.stdout)
    assert data["program"]["unknowns"][0]["type"] == "Length"


def test_typed_refuses_invalid_programs() -> None:
    proc = run("typed", str(EXAMPLES / "invalid_units.ptah"))
    assert proc.returncode == 1


def test_syntax_error_in_ast_command(tmp_path: Path) -> None:
    bad = tmp_path / "bad.ptah"
    bad.write_text("let a = ", encoding="utf-8")
    proc = run("ast", str(bad))
    assert proc.returncode == 1
    assert "E_SYNTAX_UNEXPECTED_EOF" in proc.stderr


def test_missing_file() -> None:
    proc = run("check", "does/not/exist.ptah")
    assert proc.returncode == 2
    assert "cannot read" in proc.stderr


def test_codes() -> None:
    proc = run("codes")
    assert proc.returncode == 0
    assert "E_UNSAT_CONSTRAINTS\t" in proc.stdout  # implemented in milestone 3
    assert "E_DIMENSION_MISMATCH\t" in proc.stdout


def test_in_process_entry_point(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["check", str(EXAMPLES / "plate.ptah")]) == 0
    assert main(["check", "--json", str(EXAMPLES / "plate.ptah")]) == 0
    assert json.loads(capsys.readouterr().out.split("\n", 1)[1])["ok"] is True
    assert main(["typed", str(EXAMPLES / "plate.ptah")]) == 0
    assert main(["ast", str(EXAMPLES / "plate.ptah")]) == 0
    assert main(["codes"]) == 0
    assert main(["check", str(EXAMPLES / "invalid_units.ptah")]) == 1
    assert main(["check", "missing.ptah"]) == 2


def test_build_writes_step_and_stl(tmp_path: Path) -> None:
    proc = run("build", str(EXAMPLES / "plate.ptah"), "--out", str(tmp_path), "--json")
    assert proc.returncode == 0, proc.stderr
    report = json.loads(proc.stdout)
    assert report["ok"]
    (part,) = report["parts"]
    assert part["name"] == "plate"
    assert {e["format"] for e in part["exports"]} == {"step", "stl"}
    assert (tmp_path / "plate.step").stat().st_size > 0
    assert (tmp_path / "plate.stl").stat().st_size > 0


def test_build_set_overrides_the_solver(tmp_path: Path) -> None:
    src = str(EXAMPLES / "plate_min_width.ptah")
    assert (
        main(["build", src, "--out", str(tmp_path), "--set", "width=50mm", "--format", "stl"]) == 0
    )
    assert (tmp_path / "plate.stl").exists()
    assert not (tmp_path / "plate.step").exists()
    proc = run("build", src, "--out", str(tmp_path), "--set", "width=50mm", "--json")
    report = json.loads(proc.stdout)
    assert report["solution"] is None
    solid = report["parts"][0]["solid"]
    assert solid["bbox_max_mm"][0] - solid["bbox_min_mm"][0] == pytest.approx(50)


@pytest.mark.parametrize(
    ("item", "fragment"),
    [
        ("depth=3mm", "no unknown named 'depth'"),
        ("width=3deg", "is Length, got Angle"),
        ("width=abc", "not a quantity"),
    ],
)
def test_build_set_errors(
    item: str, fragment: str, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code = main(
        ["build", str(EXAMPLES / "plate_min_width.ptah"), "--out", str(tmp_path), "--set", item]
    )
    assert code == 1
    assert fragment in capsys.readouterr().err


def test_solve_explains_case_2() -> None:
    proc = run("solve", str(EXAMPLES / "plate_min_width.ptah"))
    assert proc.returncode == 0, proc.stderr
    assert "width = 41 mm" in proc.stdout
    assert "active: require minimum_margin (line 16)" in proc.stdout


def test_solve_json_and_errors(tmp_path: Path) -> None:
    proc = run("solve", "--json", str(EXAMPLES / "plate_min_width.ptah"))
    assert json.loads(proc.stdout)["values_si"] == {"width": "41/1000"}
    bad = tmp_path / "bad.ptah"
    bad.write_text("unknown x: Length in [0mm, 1mm]\nrequire x >= 2mm\n")
    proc = run("solve", str(bad))
    assert proc.returncode == 1
    assert "E_UNSAT_CONSTRAINTS" in proc.stderr
    assert main(["solve", str(EXAMPLES / "plate.ptah")]) == 0


def test_build_solves_case_2_end_to_end(tmp_path: Path) -> None:
    proc = run("build", str(EXAMPLES / "plate_min_width.ptah"), "--out", str(tmp_path), "--json")
    assert proc.returncode == 0, proc.stderr
    report = json.loads(proc.stdout)
    assert report["solution"]["values_si"] == {"width": "41/1000"}
    solid = report["parts"][0]["solid"]
    assert solid["bbox_max_mm"][0] - solid["bbox_min_mm"][0] == pytest.approx(41)
    assert (tmp_path / "plate.stl").exists()


def test_kinematics_cli() -> None:
    proc = run("kinematics", str(EXAMPLES / "two_servo_arm.ptah"), "--pose", "shoulder=90deg")
    assert proc.returncode == 0, proc.stderr
    assert "assembly arm: 2 degree(s) of freedom" in proc.stdout
    assert "body body:l1: l1, elbow" in proc.stdout
    assert "instance:elbow drives joint:elbow" in proc.stdout
    proc = run("kinematics", "--json", str(EXAMPLES / "hinge.ptah"))
    report = json.loads(proc.stdout)
    assert report["assemblies"][0]["graph"]["dof"] == 1
    proc = run("kinematics", str(EXAMPLES / "hinge.ptah"), "--pose", "pivot=100deg")
    assert proc.returncode == 1
    assert "E_IR_POSE_OUT_OF_LIMITS" in proc.stderr


def test_sim_cli(tmp_path: Path) -> None:
    pytest.importorskip("mujoco", reason="the 'sim' extra is not installed")
    proc = run("sim", str(EXAMPLES / "two_servo_arm.ptah"), "--out", str(tmp_path))
    assert proc.returncode == 0, proc.stderr
    assert f"assembly arm: wrote {tmp_path / 'arm.xml'}" in proc.stdout
    assert "mass 24.324 g (MuJoCo 24.324 g)" in proc.stdout
    assert "5 poses match the System IR" in proc.stdout
    assert "2000 steps (2 s) holding 0: stable" in proc.stdout
    assert (tmp_path / "meshes" / "sg90.stl").exists()
    hinge = str(EXAMPLES / "hinge.ptah")
    proc = run("sim", "--json", "--steps", "10", "--kp", "2", hinge, "--out", str(tmp_path))
    report = json.loads(proc.stdout)
    assert report["ok"]
    assert report["assemblies"][0]["checks"]["dynamics"]["steps"] == 10
    assert 'kp="2"' in (tmp_path / "hinge.xml").read_text()
    assert main(["sim", str(EXAMPLES / "plate.ptah"), "--out", str(tmp_path)]) == 1


def test_place_cli(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    pytest.importorskip("scipy", reason="the 'topo' extra is not installed")
    if not footprint_dirs():  # without pads, every pin sits at its body's centre
        pytest.skip("KiCad's footprint libraries are not installed")
    file = tmp_path / "board.ptah"
    file.write_text(CHOICES, encoding="utf-8")
    assert main(["place", str(file)]) == 0
    said = capsys.readouterr().out
    assert "before     3 crossings" in said
    assert "after      0 crossings" in said
    assert "LEFT: U1.P4 -> " in said
    assert file.read_text(encoding="utf-8") == CHOICES  # nothing written without --write
    assert main(["place", str(file), "--write", "--json", "--seed", "3"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["boards"][0]["after"]["crossings"] == 0
    assert file.read_text(encoding="utf-8") == report["source"] != CHOICES
    assert main(["place", str(file), "--board", "nope"]) == 1


def test_place_says_when_the_program_does_better(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    pytest.importorskip("scipy", reason="the 'topo' extra is not installed")
    file = tmp_path / "board.ptah"
    file.write_text(SOURCE, encoding="utf-8")
    assert main(["place", str(file), "--write"]) == 0
    settled = file.read_text(encoding="utf-8")
    assert settled != SOURCE
    for effort, better in (("0", True), ("0.01", False)):  # as it is; too few tries
        assert main(["place", str(file), "--write", "--effort", effort]) == 0
        assert ("own positions are better" not in capsys.readouterr().err) is better
        assert file.read_text(encoding="utf-8") == settled  # never written for the worse
