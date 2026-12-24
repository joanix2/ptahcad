"""Boards end to end: geometry built by the CAD backend, KiCad and JLCPCB files,
the optional KiCad footprint check, and the demonstration board (ADR-024)."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from ptahcad.api import build, check_file, check_source
from ptahcad.cli import main
from ptahcad.pcb import kicad_run

pytestmark = pytest.mark.integration

EXAMPLES = Path(__file__).resolve().parents[2] / "examples"

BOARD = """
import pcb.layout as pcb
import pcb.parts as pp

let r1 = pcb.put(pp.resistor_0402(value = "10k", lcsc = "C25744"), "R1", (-2mm, 0mm))
let tp1 = pcb.put(pp.pad(), "TP1", (-2mm, 2mm), side = "bottom")
let tp2 = pcb.put(pp.pad(), "TP2", (-2mm, -2mm), side = "bottom")
let parts = [r1, tp1, tp2]
let holes = [(3mm, 0mm, 1mm)]

component b_part {
    geometry = pcb.solid(pcb.rectangle(10mm, 6mm), 1mm, [r1], holes)
}

board b {
    outline = pcb.rectangle(10mm, 6mm)
    thickness = 1mm
    holes = holes
    parts = parts
    nets = [pcb.net("A", [pcb.pin(r1, "p1"), pcb.pin(tp1, "p")]),
            pcb.net("B", [pcb.pin(r1, "p2"), pcb.pin(tp2, "p")])]
}
"""


@pytest.fixture
def no_kicad(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(kicad_run, "kicad_python", lambda: None)


@pytest.mark.usefixtures("no_kicad")
def test_board_is_built_and_exported(tmp_path: Path) -> None:
    built = build(check_source(BOARD, "b.ptah"), tmp_path)
    assert built.ok, built.render()
    (part,) = built.parts
    assert part.solid is not None
    plate = 10 * 6 * 1 - 3.141592653589793 * 1 * 1
    assert part.solid["volume_mm3"] == pytest.approx(plate + 1 * 0.5 * 0.35, rel=1e-6)
    (board,) = built.boards
    assert board["kicad"] == {"kicad": "not found: footprints not checked"}
    names = sorted(Path(e["path"]).name for e in board["exports"])
    assert names == ["b-bom.csv", "b-cpl.csv", "b-pcb.json", "b.kicad_pcb", "b.net"]
    summary = json.loads((tmp_path / "b-pcb.json").read_text())
    assert summary["size_mm"] == [10.0, 6.0]
    assert summary["pads"] == 4
    assert built.report()["boards"][0]["name"] == "b"


@pytest.mark.usefixtures("no_kicad")
def test_pcb_format_can_be_left_out(tmp_path: Path) -> None:
    built = build(check_source(BOARD, "b.ptah"), tmp_path, formats=("stl",))
    assert built.ok
    assert built.boards == ()
    assert not (tmp_path / "b.net").exists()


@pytest.mark.usefixtures("no_kicad")
def test_without_output_directory_nothing_is_written() -> None:
    built = build(check_source(BOARD, "b.ptah"), None)
    assert built.ok
    assert built.boards[0]["exports"] == []


@pytest.mark.usefixtures("no_kicad")
def test_cli_prints_board_files(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    source = tmp_path / "b.ptah"
    source.write_text(BOARD)
    assert main(["build", str(source), "--out", str(tmp_path / "out"), "--format", "pcb"]) == 0
    assert "b: wrote" in capsys.readouterr().out
    assert (tmp_path / "out" / "b.net").exists()


def test_kicad_failure_is_a_warning(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(kicad_run, "kicad_python", lambda: "/bin/false")
    monkeypatch.setattr(kicad_run, "footprint_dir", lambda: str(tmp_path))
    monkeypatch.setattr("shutil.which", lambda _: "/bin/true")
    report, found = kicad_run.fill(tmp_path / "x.kicad_pcb", tmp_path / "x.net", None)
    assert report == {"kicad": "failed"}
    assert [d.code for d in found] == ["W_PCB_KICAD"]


def test_kicad_report_becomes_diagnostics(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    script = tmp_path / "fake.py"
    script.write_text(
        "import json\nprint('noise')\nprint(json.dumps({'missing_footprints': ['U1: a:b'], "
        "'missing_pads': ['R1.3'], 'pads_without_net': [], 'drc': {'courtyards_overlap': 2, "
        "'clearance': 0, 'unconnected_items': 5}}))\nprint('swig noise')\n"
    )
    python = shutil.which("python3")
    assert python is not None
    monkeypatch.setattr(kicad_run, "kicad_python", lambda: python)
    monkeypatch.setattr(kicad_run, "footprint_dir", lambda: str(tmp_path))
    monkeypatch.setattr("shutil.which", lambda _: "/bin/true")
    monkeypatch.setattr(kicad_run, "files", lambda _: tmp_path.joinpath("x").parent / "pkg")
    (tmp_path / "pkg").mkdir()
    (tmp_path / "pkg" / "kicad_fill.py").write_text(script.read_text())
    report, found = kicad_run.fill(tmp_path / "x.kicad_pcb", tmp_path / "x.net", None)
    assert report["kicad"] == "filled"
    assert [d.code for d in found] == [
        "E_PCB_FOOTPRINT_NOT_FOUND",
        "E_PCB_PAD_NOT_IN_FOOTPRINT",
        "W_PCB_KICAD_DRC",
    ]
    assert "2 courtyard overlaps; 5 connections to route" in found[2].message


def test_kicad_is_looked_up(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("KICAD9_FOOTPRINT_DIR", str(tmp_path))
    assert kicad_run.footprint_dir() == str(tmp_path)
    monkeypatch.setenv("PTAHCAD_KICAD_PYTHON", str(tmp_path / "missing"))
    kicad_run.kicad_python()  # whatever the machine has, it does not fail


@pytest.mark.skipif(
    kicad_run.kicad_python() is None or kicad_run.footprint_dir() is None,
    reason="KiCad with its Python and footprint libraries is not installed",
)
def test_kicad_fills_the_board(tmp_path: Path) -> None:  # pragma: no cover - needs KiCad
    built = build(check_source(BOARD, "b.ptah"), tmp_path, formats=("pcb",))
    board = built.boards[0]
    assert board["kicad"]["kicad"] == "filled", built.render()
    assert board["kicad"]["missing_pads"] == []
    assert board["kicad"]["pads_without_net"] == []


def test_the_demo_board_is_well_formed() -> None:
    result = check_file(EXAMPLES / "demo_board.ptah")
    assert result.ok, result.render()
    program = result.typed
    assert program is not None
    (board,) = program.boards
    assert board.symbol.name == "demo_board"
    assert len(board.parts) == 73
    assert len(board.nets) == 60


def test_the_demo_board_is_simulated() -> None:
    """ADR-025: 12 V at 1 ms, the servos allowed at 15 ms, one of them shorted from 25 to 30 ms."""
    from ptahcad.api import circuits  # noqa: PLC0415
    from ptahcad.circuit.spice import ngspice_available  # noqa: PLC0415

    result = circuits(check_file(EXAMPLES / "demo_board.ptah"), board="demo_board")
    assert result.ok, result.render()
    (board,) = result.boards
    times = board["transient"]["times_s"]
    volts = board["transient"]["voltages_V"]

    def at(node: str, t: float) -> float:
        return float(volts[node][max(i for i, s in enumerate(times) if s <= t)])

    assert at("V3V3", 0.010) == pytest.approx(3.3, abs=0.01)
    assert at("VSYS", 0.010) == pytest.approx(5.0, abs=0.01)
    assert at("SERVOS", 0.010) == pytest.approx(0, abs=1e-3)  # not allowed yet
    assert at("SERVOS", 0.020) == pytest.approx(5.0, abs=0.1)
    assert at("SERVOS", 0.027) < 1  # the shorted servo pulls the rail down
    assert at("SERVOS", 0.039) == pytest.approx(5.0, abs=0.1)  # and it comes back
    if ngspice_available():
        assert board["ngspice"]["max_difference_mV"] < 1
