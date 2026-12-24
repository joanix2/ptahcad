"""The program of a board (ADR-035): the text that the board tells it, the file that goes into
the chip, and its trial on the simulated chip that the compiler carries."""

from __future__ import annotations

import struct
import tomllib
from importlib.resources import files
from pathlib import Path

import pytest

pytest.importorskip("wasmtime", reason="the 'pcb' extra is not installed")

from ptahcad.api import check_file, check_source, firmwares
from ptahcad.electronics.guide import Page, guide
from ptahcad.electronics.program import Program, Tried, program_of, sources, uf2
from ptahcad.electronics.words import LANGUAGES, Words
from ptahcad.pcb.make import BoardModel, make_boards

ROOT = Path(__file__).parents[2]
FIRMWARE = ROOT.parent / "firmware"
BOARDS = {
    "demo_board": "examples/demo_board.ptah",
}
SMALL = """
module small
import pcb.layout as pcb
import pcb.chips as chips
import pcb.program as run

let u1 = pcb.put(chips.stm32f072(), "U1", (0mm, 0mm))
let mux = pcb.put(chips.hc4051(), "U2", (-12mm, 0mm))
let plug = pcb.put(chips.servo_pins(), "J1", (12mm, 0mm))

board b {
    outline = pcb.rectangle(40mm, 20mm)
    parts = [u1, mux, plug]
    nets = [pcb.net("HIP", [("U1", "PA2"), ("J1", "PWM")]),
            pcb.net("POWER", [("U1", "PB7"), ("J1", "V")]),
            pcb.net("LEVEL", [("U1", "PA1"), ("U2", "OUT")]),
            pcb.net("A", [("U1", "PA3"), ("U2", "S0")]),
            pcb.net("B", [("U1", "PA4"), ("U2", "S1")]),
            pcb.net("C", [("U1", "PA5"), ("U2", "S2")]),
            pcb.net("VIN", [("U2", "Y5"), ("J1", "GND")]),
            pcb.net("OK", [("U1", "PA6"), ("U2", "OFF")])]
    uses = [("U1", "PA2", "TIM2_CH3"), ("U1", "PA1", "ADC1_IN1")]
    program = run.program(CHIP, [
        run.times(silence = 0.2s), run.mux("LEVEL", "LEVEL", ["A", "B", "C"]),
        run.servo("HIP", "left", run.on("HIP"), highest = 45deg),
        run.measure("VIN", "V", run.behind("LEVEL", "U2", chips.inputs(), "VIN"), 11.5),
        run.enable(["left"], "POWER"), MORE])
}
"""


def small(chip: str = 'run.stm32f072("U1")', more: str = 'run.light("status", "OK")') -> str:
    return SMALL.replace("CHIP", chip).replace("MORE", more)


def told(field: str) -> str:
    """The same board, with another field for its program, or none."""
    return SMALL[: SMALL.index("    program =")] + f"    {field}\n}}\n"


def model_of(text: str) -> BoardModel:
    result = check_source(text)
    assert result.typed is not None, result.render()
    (made,) = make_boards(result.typed)
    assert made.model is not None, made.diagnostics
    return made.model


def made_from(text: str) -> Program:
    program = program_of(model_of(text))
    assert program is not None
    return program


# ---- the text ------------------------------------------------------------------------------


def test_what_a_board_tells() -> None:
    """Pins, functions and their numbers come from the nets, `uses` and the pin tables."""
    program = made_from(small())
    assert program.text.splitlines() == [
        "ptahcad 1 b",
        "times | | 200 10000 50 10",
        "mux LEVEL | LEVEL:PA1:ADC1_IN1:0 A:PA3:GPIO:0 B:PA4:GPIO:0 C:PA5:GPIO:0",
        "pulses HIP left | HIP:PA2:TIM2_CH3:2 | 500 2500 180 20 -90 45 400",
        "measure VIN V LEVEL | | 11.5 0 5",
        "enable left | POWER:PB7:GPIO:0 | 10",
        "light status | OK:PA6:GPIO:0",
        "end",
    ]
    assert (program.name, program.findings) == ("b.bin", ())


def test_a_board_without_a_program() -> None:
    assert program_of(model_of(told(""))) is None


@pytest.mark.parametrize("program", ["3", "{chip = 3}", 'run.program(run.pico("U1"), [{a = 1}])'])
def test_what_is_no_program(program: str) -> None:
    found = check_source(told(f"program = {program}"))
    assert [d.code for d in found.diagnostics] == ["E_PCB_BAD_VALUE"], found.render()


@pytest.mark.parametrize(
    ("change", "said"),
    [
        (
            {"more": 'run.line("dance", ["HIP"], [], [])'},
            "Le programme de la carte ne comprend pas la ligne « dance HIP »",
        ),
        ({"more": 'run.light("alarm", "VIN")'}, "la liaison VIN, qui n'arrive à aucune broche"),
        (
            {"more": 'run.light("status", "A")'},
            "deux rôles à la liaison A : mux LEVEL / light status",
        ),
        (
            {"more": 'run.measure("P", "V", run.behind("LEVEL", "U2", chips.inputs(), "POWER"))'},
            "aucune broche utile de U2",
        ),
        (
            {
                "chip": '{device = "U1", carried = "z80", start = 0, text = 9000, room = 4096,'
                ' file = "bin", family = 0}'
            },
            "Aucun programme n'existe pour la puce « z80 »",
        ),
        (
            {
                "chip": '{device = "U1", carried = "stm32f072", start = 0, text = 59392, room = 99,'
                ' file = "bin", family = 0}'
            },
            "La carte en dit trop à son programme",
        ),
    ],
)
def test_what_does_not_fit_the_board_is_said(change: dict[str, str], said: str) -> None:
    program = made_from(small(**change))
    words = Words("fr")
    assert any(said in f.say(words) for f in program.findings), [
        f.say(words) for f in program.findings
    ]
    assert not program.ok
    assert program.attempt() is program  # nothing to try
    assert program.state(words) == "pas essayé, il ne correspond pas à la carte"


@pytest.mark.parametrize(
    ("change", "code"),
    [
        ({"chip": 'run.stm32f072("U9")'}, "E_PCB_UNKNOWN_REF"),
        ({"chip": "3"}, "E_TYPE_MISMATCH"),
        ({"more": 'run.light("status", "NOWHERE")'}, "E_PCB_UNKNOWN_REF"),
        ({"more": 'run.light("two words", "A")'}, "E_PCB_BAD_VALUE"),
        (
            {"more": 'run.measure("P", "V", run.behind("LEVEL", "U9", ["Y0"], "VIN"))'},
            "E_PCB_UNKNOWN_REF",
        ),
    ],
)
def test_a_line_that_cannot_be_written(change: dict[str, str], code: str) -> None:
    found = check_source(small(**change))
    assert code in [d.code for d in found.diagnostics], found.render()


@pytest.mark.parametrize("name", BOARDS)
def test_the_simulated_chip_is_tested_with_the_boards_of_today(name: str) -> None:
    """The trials of `firmware/sim` read these texts: `ptahcad firmware` must write the same."""
    texts = FIRMWARE / "sim" / "tests"
    if not texts.is_dir():  # pragma: no cover - the compiler alone, without its firmware
        pytest.skip("the sources of the program are not here")
    result = check_file(ROOT / BOARDS[name])
    assert result.typed is not None, result.render()
    (made,) = make_boards(result.typed)
    assert made.model is not None
    program = program_of(made.model)
    assert program is not None
    assert program.fits, program.findings
    assert (texts / f"{name}.txt").read_text(encoding="utf-8") == program.text


# ---- the file ------------------------------------------------------------------------------


def test_the_file_that_a_drive_takes() -> None:
    """Read back as the chip does: each block says where its bytes go."""
    file = uf2([(0x10000000, bytes(range(256)) * 2), (0x101FE000, b"text")], 0xE48BFF56)
    blocks = [file[k : k + 512] for k in range(0, len(file), 512)]
    assert [len(b) for b in blocks] == [512] * 3
    found = []
    for n, block in enumerate(blocks):
        first, second, flags, at, size, number, count, family = struct.unpack("<8I", block[:32])
        assert (first, second) == (0x0A324655, 0x9E5D5157)
        assert (flags, size, number, count, family) == (0x2000, 256, n, 3, 0xE48BFF56)
        assert struct.unpack("<I", block[-4:]) == (0x0AB16F30,)
        found.append((at, block[32 : 32 + size].rstrip(b"\0")))
    assert found[0] == (0x10000000, bytes(range(256)))
    assert found[2] == (0x101FE000, b"text")


@pytest.mark.parametrize(
    ("lines", "told"),
    [
        ("times | | 200 10000 50 10\n", ("mesure. Le début",)),
        (
            "pulses HIP left | HIP:GP2:PWM1_A:4 | 500\ni2c SCREEN | SDA:GP4:I2C0_SDA:3 | 100000\n",
            ("`python3 ptahcad_board.py HIP 30`", "SCREEN : `python3 ptahcad_board.py --scan`"),
        ),
    ],
)
def test_the_guide_says_how_to_talk_to_what_the_board_has(
    lines: str, told: tuple[str, ...]
) -> None:
    program = Program("rp2040", f"ptahcad 1 b\n{lines}end\n", "b.uf2", b"", 0)
    words = Words("fr")
    said = ["board", "verdict", "checks", "gerbers", "bom", "cpl", "kicad", "top"]
    known = Page("nowhere", dict.fromkeys(said, ""), (), (), (), program=program.to_guide(words))
    page = guide(known, words)
    assert all(text in page for text in told), page
    assert "{" not in page


def test_the_file_of_a_pico_erases_whole_sectors() -> None:
    result = check_file(ROOT / BOARDS["demo_board"])
    assert result.typed is not None
    (made,) = make_boards(result.typed)
    assert made.model is not None
    program = program_of(made.model)
    assert program is not None
    blocks = [program.data[k : k + 512] for k in range(0, len(program.data), 512)]
    places = [struct.unpack("<I", b[12:16])[0] for b in blocks]
    sectors = {at // 4096 for at in places}
    assert len(places) == 16 * len(sectors)  # 16 blocks of 256 bytes, each sector complete
    text = b"".join(
        b[32:288] for at, b in zip(places, blocks, strict=True) if at >= 0x10000000 + 2088960
    )
    assert text.rstrip(b"\xff").decode() == program.text


def test_the_file_of_an_stm32_holds_the_text_at_its_place() -> None:
    program = made_from(small())
    assert len(program.data) == 59392 + 4096
    assert program.data[59392:].rstrip(b"\xff").decode() == program.text


def test_the_binary_is_built_from_the_sources() -> None:
    """After a change in firmware/, `make build` there hands the new binary to the compiler."""
    if not FIRMWARE.is_dir():  # pragma: no cover - the compiler alone, without its firmware
        pytest.skip("the sources of the program are not here")
    crates = ("board", "carried", "core", "sim")
    found = [f for crate in crates for f in (FIRMWARE / crate).rglob("*") if f.is_file()]
    found.sort(key=lambda f: f.relative_to(FIRMWARE).parts)
    total = 0xCBF29CE484222325
    for byte in b"".join(f.read_bytes() for f in [FIRMWARE / "Cargo.toml", *found]):
        total = (total ^ byte) * 0x100000001B3 % 2**64
    assert sources() == total


# ---- the trial -----------------------------------------------------------------------------


def test_the_trial_of_a_board(tmp_path: Path) -> None:
    """The very bytes of the program, on the simulated chip, with what this board says."""
    made = firmwares(check_source(small()), tmp_path, language="fr")
    (board,) = made.boards
    assert made.ok, board["findings"]
    assert (tmp_path / "b.bin").read_bytes() == made_from(small()).data
    done = {(t["what"], t["on"]) for t in board["tried"]}
    assert {("moves", "HIP"), ("measures", "VIN"), ("hangs", ""), ("loader", "")} <= done
    assert board["state"] == f"essayé sur une puce simulée, {len(board['tried'])} contrôles réussis"
    assert "amener HIP à l'angle demandé" in [t["text"] for t in board["tried"]]


def test_the_trial_of_a_board_that_cannot_cut_the_power() -> None:
    lines = '[run.servo("HIP", "all", run.on("HIP")), run.fault("HOT", "all", "A")]'
    program = made_from(told(f'program = run.program(run.stm32f072("U1"), {lines})')).attempt()
    assert program.ok, program.problems(Words("en"))
    seen = {t.what: t.seen for t in program.tried}
    assert seen["stops"] == "no more pulses; nothing cuts the power"


def test_what_is_missed_is_an_error() -> None:
    missed = Tried("moves", "HIP", False, "1500 us for 45.0°")
    program = Program("rp2040", "", "b.uf2", b"", 0, (), (missed,))
    words = Words("en")
    (found,) = program.problems(words)
    assert found.level == "error"
    assert found.say(words) == (
        "The program must bring HIP to the angle that is asked, and the trial on the simulated"
        " chip shows something else: 1500 us for 45.0°."
    )
    assert program.state(words) == "tried on a simulated chip, 1 check(s) missed out of 1"
    assert not program.ok


def test_all_that_is_tried_has_a_name() -> None:
    if not FIRMWARE.is_dir():  # pragma: no cover - the compiler alone, without its firmware
        pytest.skip("the sources of the program are not here")
    text = (FIRMWARE / "sim" / "src" / "trial.rs").read_text(encoding="utf-8")
    for language in LANGUAGES:
        book = files("ptahcad.electronics").joinpath("words", f"{language}.toml")
        named = tomllib.loads(book.read_text(encoding="utf-8"))["tried"]
        found = {name for name in named if f'"{name}"' in text}
        assert found == set(named)
