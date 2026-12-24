"""What a computer uses to talk to a board (``ptahcad_board.py``), against a board that runs in
this one: the very program of the chip, on a simulated chip (ADR-035)."""

from __future__ import annotations

import os
import re
import subprocess
import sys
import time
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

pytest.importorskip("wasmtime", reason="the 'pcb' extra is not installed")

from ptahcad.cli import main
from ptahcad.electronics import ptahcad_board
from ptahcad.electronics.program import Program
from ptahcad.electronics.ptahcad_board import (
    OFTEN,
    WORDS,
    Board,
    BoardError,
    DeviceError,
    FaultError,
    Limit,
    NoBoardError,
    often,
    shown,
)
from ptahcad.electronics.virtual import Virtual, lent

ROOT = Path(__file__).parents[2]
TEXT = """ptahcad 1 bench
times | | 200 400 20 10
pulses HIP left | HIP:PA2:TIM2_CH3:2 | 500 2500 180 20 -90 60 400
pulses KNEE left | KNEE:PA3:TIM15_CH2:0 | 500 2500 180 20 -90 90 400
pulses NECK right | NECK:PA9:TIM1_CH2:2 | 500 2500 180 20 -90 90 400
measure AMPS A | AMPS:PA1:ADC1_IN1:0 | 4 0
measure SUPPLY V | SUPPLY:PA7:ADC1_IN7:0 | 6.1 0
input FOOT | FOOT:PA0:GPIO:0 | 1
fault STOP left | STOP:PB6:GPIO:0 | 1 20
guard SUPPLY_WRONG all SUPPLY | | 4.5 5.7 20 -1
enable left | LEFT_ON:PB7:GPIO:0 | 10
enable right | RIGHT_ON:PB8:GPIO:0 | 10
switch LAMP | LAMP:PB0:GPIO:0 | 0
light status | STATUS:PB2:GPIO:0
imu | S:PB12:GPIO:0 C:PB13:SPI2_SCK:0 O:PB14:SPI2_MISO:0 I:PB15:SPI2_MOSI:0 | 0 1 0 -1 0 0 0 0 1
end
"""


PLUG = """ptahcad 1 plug
times | | 200 400 20 10
i2c QWIIC | SDA:GP22:I2C1_SDA:3 SCL:GP15:I2C1_SCL:3 | 400000
end
"""


def virtual(text: str = TEXT) -> Virtual:
    return Virtual(Program("stm32f072", text, "bench.bin", b"", 0))


def with_devices() -> Virtual:
    """A sensor and a screen on the two wires of a Pico."""
    bench = Virtual(Program("rp2040", PLUG, "plug.uf2", b"", 0))
    bench.attach("QWIIC", 0x29, bytes(range(256)))
    bench.attach("QWIIC", 0x3C)
    return bench


@pytest.fixture
def bench() -> Virtual:
    return virtual()


@pytest.fixture
def board(bench: Virtual) -> Iterator[Board]:
    with Board(bench) as board:
        yield board


def until(said: Callable[[], object], seconds: float = 5.0) -> None:
    """Waits for something that the board does by itself."""
    end = time.monotonic() + seconds
    while not said():
        assert time.monotonic() < end, "it did not come"
        time.sleep(0.01)


def lives(bench: Virtual, ms: int) -> None:
    """Lets the board run for this long by its own clock: it is late on a busy computer."""
    end = bench._ran + ms
    until(lambda: bench._ran >= end)


def pulse(bench: Virtual, servo: str) -> float:
    """The pulse that a servo hears now, µs."""
    lives(bench, 60)  # two of them
    return bench.look()["servo"][servo]


def test_it_says_what_it_is(board: Board) -> None:
    about = board.about
    assert (about.name, about.groups, about.moves) == ("bench", ("left", "right"), True)
    assert [(s.name, s.group, s.lowest, s.highest) for s in board.servos] == [
        ("HIP", "left", -90, 60),
        ("KNEE", "left", -90, 90),
        ("NECK", "right", -90, 90),
    ]
    assert about.measures == (("AMPS", "A"), ("SUPPLY", "V"))
    assert (about.inputs, about.switches, about.silence) == (("FOOT",), ("LAMP",), 0.2)
    assert about.wrongs == ("STOP", "SUPPLY_WRONG")  # in the order of its bits
    assert about.limits == {"SUPPLY_WRONG": Limit("SUPPLY", 4.5, 5.7)}
    assert board.state.wrong == ()
    assert board.state.groups == {"left": "off", "right": "off"}


def test_servos_go_where_they_are_sent(board: Board, bench: Virtual) -> None:
    board.move({"HIP": 30, "NECK": -20})
    assert pulse(bench, "HIP") == pytest.approx(1500 + 30 * 2000 / 180, abs=1)
    assert bench.look()["servo"]["NECK"] == pytest.approx(1500 - 20 * 2000 / 180, abs=1)
    assert bench.look()["servo"]["KNEE"] == 0  # nobody sent it anywhere
    began = time.monotonic()
    board.aim({"HIP": -10}, seconds=0.4)
    until(lambda: -5 < board.state.servos["HIP"].angle < 25)  # on its way, straight
    board.move({"HIP": -10}, seconds=0.4)
    assert time.monotonic() - began > 0.35
    board.move({"HIP": 80}, seconds=0)
    assert board.state.servos["HIP"].angle == 60  # its limit
    lives(bench, 300)  # longer than its patience: the goals are said again all the time
    assert board.state.groups == {"left": "active", "right": "active"}


def test_what_it_measures(board: Board, bench: Virtual) -> None:
    bench.touch("AMPS", 1.5)
    until(lambda: board.state.measures["AMPS"] == pytest.approx(1.5, abs=0.05))
    assert board.state.inputs == {"FOOT": True}
    bench.touch("FOOT", 0)
    until(lambda: board.state.inputs == {"FOOT": False})
    bench.feel(turning=(0.5, -1, 2), acceleration=(1, 2, 9))
    turning = pytest.approx((0.5, -1, 2), abs=0.01)
    until(lambda: (now := board.state.motion) is not None and now.turning == turning)
    motion = board.state.motion
    assert motion is not None
    assert motion.ready
    assert motion.acceleration == pytest.approx((1, 2, 9), abs=0.02)
    with pytest.raises(KeyError):
        bench.touch("NOTHING", 1)


def test_a_fault_frees_its_servos(board: Board, bench: Virtual) -> None:
    board.move({"HIP": 10, "NECK": 10})
    bench.touch("STOP", 1)
    until(lambda: board.state.wrong == ("STOP",))
    assert board.state.groups["left"] == "fault"
    assert bench.look()["group"] == {"left": 0, "right": 1}
    with pytest.raises(FaultError, match="STOP"):
        board.aim({"NECK": 0})
    bench.touch("STOP", 0)
    until(lambda: not board.state.now_wrong)
    with pytest.raises(FaultError, match="STOP"):  # until somebody has said that it is seen
        board.aim({"NECK": 0})
    board.clear()
    board.move({"HIP": 0})
    assert bench.look()["group"]["left"] == 1


def test_why_it_has_stopped(board: Board, bench: Virtual) -> None:
    """A name is not enough: the measure, what it is worth and what it may be."""
    board.move({"HIP": 10})
    bench.touch("STOP", 1)
    until(lambda: board.state.wrong == ("STOP",))  # only looked at while they have power
    bench.touch("SUPPLY", 7)
    until(lambda: "SUPPLY_WRONG" in board.state.now_wrong)
    until(lambda: board.state.measures["SUPPLY"] == pytest.approx(7, abs=0.004))
    assert shown(board, board.state, WORDS["en"]).splitlines()[:3] == [
        "bench: wrong",
        "  STOP",
        "  SUPPLY_WRONG   SUPPLY: 7.00 V, must stay from 4.5 to 5.7",
    ]


def test_a_fault_during_a_move(board: Board, bench: Virtual) -> None:
    board.move({"HIP": 0})
    board.aim({"HIP": 50}, seconds=5)
    bench.touch("SUPPLY", 4)
    with pytest.raises(FaultError, match="SUPPLY_WRONG"):
        board.move({"HIP": 50}, seconds=5)


def test_servos_left_free(board: Board, bench: Virtual) -> None:
    for _ in range(20):  # the goals that the other thread was saying do not come after
        board.aim({"HIP": 10})
        board.release()
        assert board.state.groups == {"left": "off", "right": "off"}
    lives(bench, 100)
    assert board.state.groups["left"] == "off"
    board.by_hand("left")
    assert board.state.groups["left"] == "open"
    assert (bench.look()["group"]["left"], pulse(bench, "HIP")) == (1, 0)


def test_an_output(board: Board, bench: Virtual) -> None:
    board.switch("LAMP", True)
    until(lambda: board.state.switches == {"LAMP": True})
    assert bench.look()["switch"] == {"LAMP": 1}


def test_a_trim_stays(board: Board, bench: Virtual) -> None:
    board.trim("HIP", 4.5)
    board.restart()
    until(lambda: not alive(board))
    with pytest.raises(NoBoardError, match="started again"):
        board.move({"HIP": 0})
    bench.plug()
    with Board(bench) as again:
        again.move({"HIP": 0})
        assert pulse(bench, "HIP") == pytest.approx(1500 + 4.5 * 2000 / 180, abs=1)
        with pytest.raises(BoardError, match="hold"):
            again.trim("HIP", 0)  # it would stop for a while to write it
        again.trim("HIP", 0, keep=False)
        assert pulse(bench, "HIP") == pytest.approx(1500, abs=1)


# ---- what is plugged into its two wires ---------------------------------------------------------


def test_devices_on_two_wires() -> None:
    bench = with_devices()
    with Board(bench) as board:
        assert board.about.plugs == ("QWIIC",)
        plug = board.plug()
        assert plug.scan() == [0x29, 0x3C]
        assert plug.talk(0x29, b"\x10", 4) == bytes([16, 17, 18, 19])
        # Longer than what the board takes at once: the device hears one message all the same.
        picture = bytes([0x40, *(k % 251 for k in range(1024))])
        plug.talk(0x3C, picture)
        assert bench.told("QWIIC", 0x3C) == picture
        assert plug.talk(0x29, b"\0", 600) == bytes(k % 256 for k in range(600))
        with pytest.raises(DeviceError, match="nobody answers at 0x2a on QWIIC") as seen:
            plug.talk(0x2A, b"\0", 1)
        assert isinstance(seen.value, OSError)  # what the programs of the devices expect
        with pytest.raises(ValueError, match="0x129"):
            plug.talk(0x129)


def test_what_a_virtual_device_holds() -> None:
    bench = with_devices()
    with Board(bench) as board:
        plug = board.plug()
        # With more than 256 places, the place is said in two bytes, as many sensors want it.
        bench.attach("QWIIC", 0x52, b"\xea\xcc\x10", place=0x10F)
        assert plug.talk(0x52, b"\x01\x0f", 3) == b"\xea\xcc\x10"
        plug.talk(0x52, b"\x00\x96\x04\xd2")
        bench.attach("QWIIC", 0x52, b"\x09", place=0x89)  # it measures, and holds the rest
        assert plug.talk(0x52, b"\x00\x89", 1) == b"\x09"
        assert plug.talk(0x52, b"\x00\x96", 2) == b"\x04\xd2"
    with pytest.raises(ValueError, match="no such place"):
        bench.attach("QWIIC", 0x52, b"\0\0", place=0xFFFF)
    with pytest.raises(ValueError, match="0x80"):
        bench.attach("QWIIC", 0x80)
    with pytest.raises(KeyError, match="NOWHERE"):
        bench.attach("NOWHERE", 0x52)


def test_a_plug_as_the_bus_of_a_raspberry_pi() -> None:
    """What programs written for smbus2 call."""

    class Message:  # as smbus2.i2c_msg
        def __init__(self, addr: int, flags: int, data: bytes) -> None:
            self.addr, self.flags, self.len, self.buf = addr, flags, len(data), bytearray(data)

        def __bytes__(self) -> bytes:
            return bytes(self.buf)

    bench = with_devices()
    with Board(bench) as board, board.plug("QWIIC") as bus:
        bus.write_byte_data(0x29, 0x80, 7)
        bus.write_word_data(0x29, 0x81, 0x1234)
        bus.write_i2c_block_data(0x29, 0x83, [1, 2])
        assert bus.read_byte_data(0x29, 0x80) == 7
        assert bus.read_word_data(0x29, 0x81) == 0x1234
        assert bus.read_i2c_block_data(0x29, 0x80, 5) == [7, 0x34, 0x12, 1, 2]
        bus.write_byte(0x29, 0x20)
        assert [bus.read_byte(0x29), bus.read_byte(0x29)] == [0x20, 0x21]
        bus.write_quick(0x29)
        heard = [Message(0x29, 1, bytes(2)), Message(0x29, 1, bytes(3))]
        bus.i2c_rdwr(Message(0x29, 0, b"\x05"), heard[0], heard[1], Message(0x3C, 0, b"\0\xaf"))
        assert [bytes(m) for m in heard] == [b"\5\6", b"\7\x08\x09"]
        assert bench.told("QWIIC", 0x3C) == b"\0\xaf"


def test_a_plug_as_the_bus_of_circuitpython() -> None:
    """What the programs of Adafruit call."""
    with Board(with_devices()) as board:
        i2c = board.plug()
        assert i2c.try_lock()
        i2c.writeto(0x29, b"")  # is it there?
        with pytest.raises(OSError, match="nobody"):
            i2c.writeto(0x2A, b"")
        i2c.writeto(0x29, bytearray([9, 0x30, 8]), start=1, end=2)
        buffer = bytearray(4)
        i2c.readfrom_into(0x29, buffer, start=1, end=3)
        assert buffer == bytes([0, 0x30, 0x31, 0])
        i2c.writeto_then_readfrom(0x29, b"\0\x40", buffer, out_start=1, in_end=2)
        assert buffer == bytes([0x40, 0x41, 0x31, 0])
        i2c.unlock()


def test_a_board_without_a_plug(board: Board) -> None:
    with pytest.raises(BoardError, match="no plug '' on this board: none"):
        board.plug()


def alive(board: Board) -> bool:
    try:
        return bool(board.state)
    except NoBoardError:
        return False


def test_what_makes_no_sense(board: Board) -> None:
    with pytest.raises(BoardError, match="no servo 'HEAD' on this board: HIP, KNEE, NECK"):
        board.move({"HEAD": 0})
    with pytest.raises(BoardError, match="not an angle"):
        board.aim({"HIP": float("nan")})
    with pytest.raises(BoardError, match="no output"):
        board.switch("HIP", True)
    with pytest.raises(BoardError, match="no such thing"):
        board.raw(0, b"")  # it has no bus of servos
    assert board.state.groups["left"] == "off"


def test_a_board_that_goes_silent() -> None:
    class Mute(Virtual):
        mute = False

        def read(self, size: int = 1) -> bytes:
            said = super().read(size)
            return b"" if self.mute else said

    bench = Mute(Program("stm32f072", TEXT, "bench.bin", b"", 0))
    with Board(bench) as board:
        bench.mute = True
        until(lambda: not alive(board))
        with pytest.raises(NoBoardError, match="says nothing any more"):
            board.move({"HIP": 0})
    with pytest.raises(NoBoardError, match="left"):
        _ = board.state


def test_something_else_answers() -> None:
    class Other:
        def read(self, size: int = 1) -> bytes:
            time.sleep(0.005)
            return b"OK\r\n\0\0"

        def write(self, data: bytes) -> int:
            return len(data)

        def close(self) -> None:
            pass

    with pytest.raises(NoBoardError, match="nothing answers as a PtahCAD board"):
        Board(Other())


def test_a_board_that_does_not_understand_its_text() -> None:
    with pytest.raises(NoBoardError, match=r"line 14 .* does not know this kind"):
        Board(virtual(TEXT.replace("light status", "smoke status")))


# ---- through a real port ---------------------------------------------------------------------


@pytest.mark.skipif(os.name != "posix", reason="a port in memory: Linux and Mac")
def test_through_a_port(capsys: pytest.CaptureFixture[str]) -> None:
    pytest.importorskip("serial")
    with lent(virtual()) as port:
        assert main(["talk", "--port", port, "--once", "--seconds", "0", "HIP", "30"]) == 0
        said = capsys.readouterr().out
        assert "bench: " in said
        assert "HIP              +30.0°" in said
        with Board.find(port) as board:
            assert board.name == "bench"
            with pytest.raises(NoBoardError, match="another program"):
                Board.find(port)
        assert main(["talk", "--port", port, "--loader"]) == 0
        assert main(["talk", "--port", port, "--once"]) == 1  # it waits for a new program


@pytest.mark.skipif(os.name != "posix", reason="a port in memory: Linux and Mac")
def test_what_is_plugged_in(capsys: pytest.CaptureFixture[str]) -> None:
    pytest.importorskip("serial")
    bench = with_devices()
    bench.attach("QWIIC", 0x13)
    with lent(bench) as port:
        assert main(["talk", "--port", port, "--scan"]) == 0
    assert capsys.readouterr().out.splitlines() == [
        "QWIIC:",
        "  0x13",
        "  0x29  often a distance sensor (VL53L0X, VL53L1X) or a colour sensor (TCS34725)",
        "  0x3c  often a screen (SSD1306, SH1106)",
    ]
    with lent(Virtual(Program("rp2040", PLUG, "plug.uf2", b"", 0))) as port:
        assert main(["talk", "--port", port, "--scan"]) == 0
    assert capsys.readouterr().out == "QWIIC: nothing answers\n"


def test_a_hint_in_the_language_of_the_computer() -> None:
    assert often(0x3D, "fr") == "un écran (SSD1306, SH1106)"
    assert often(0x3D, "de") == often(0x3D) == "a screen (SSD1306, SH1106)"
    assert often(0x13, "fr") == ""
    every = [names for names in OFTEN.values() if set(names) != {"en", "fr"}]
    assert every == []


def test_no_board(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    pytest.importorskip("serial")
    assert main(["talk", "--port", "/dev/nothing"]) == 1
    assert "/dev/nothing" in capsys.readouterr().err
    monkeypatch.setattr(Board, "ports", staticmethod(list))
    with pytest.raises(NoBoardError, match="no board is plugged"):
        Board.find()


@pytest.mark.skipif(os.name != "posix", reason="a port in memory: Linux and Mac")
def test_a_board_from_its_file(capsys: pytest.CaptureFixture[str]) -> None:
    file = str(ROOT / "examples" / "demo_board.ptah")
    assert main(["virtual", file, "--seconds", "0.3"]) == 0
    said = capsys.readouterr().out
    assert "ptahcad talk --port /dev/" in said
    assert re.search(r"^power: none \| lit: (status)?$", said, re.M)  # its light blinks
    assert main(["virtual", str(ROOT / "examples" / "plate.ptah")]) == 1


def test_it_stands_alone(tmp_path: Path) -> None:
    """Copied next to a program, without PtahCAD nor anything else installed."""
    Program("rp2040", TEXT, "bench.uf2", b"", 0).write(tmp_path)
    tool = tmp_path / Path(ptahcad_board.__file__).name
    asked = [sys.executable, "-I", "-S", str(tool), "--help"]
    done = subprocess.run(asked, capture_output=True, text=True, check=True, cwd=tmp_path)
    assert "SERVO ANGLE" in done.stdout
