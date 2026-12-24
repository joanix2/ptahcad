"""Talk to a PtahCAD board from Python, on a Raspberry Pi, a Jetson or any computer.

    from ptahcad_board import Board

    with Board.find() as board:
        board.move({"SERVO_1": 30, "SERVO_2": -20}, seconds=1)
        print(board.state.measures["SUPPLY"])

This file stands alone: copy it next to your program. It only needs pyserial, which comes with
`sudo apt install python3-serial`. The board says itself what is wired to it: nothing has to be
changed here for another robot. Angles are in degrees, times in seconds.

A thread talks to the board all the time, because the board wants it: a computer that says
nothing for a moment is a computer that has stopped, and the servos then stay where they are,
before they are left free. As a program, this file shows what the board measures, sends servos
to their angles, or looks for what is plugged into its two wires (I2C):

    python3 ptahcad_board.py
    python3 ptahcad_board.py SERVO_1 30 SERVO_2 -20
    python3 ptahcad_board.py --scan

Screens, distance sensors and the like: a program that somebody has already written for one of
them takes `board.plug()` where it wants an `smbus2.SMBus` or a `busio.I2C`.

    sensor = adafruit_vl53l1x.VL53L1X(board.plug())
"""

from __future__ import annotations

import argparse
import contextlib
import errno
import locale
import math
import queue
import struct
import sys
import threading
import time
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Protocol

PROTOCOL = 1  # of the frames; the board says its own
USB = (0x16C0, 0x27DD)  # the numbers of its port, which other makers share
MAKER = "PtahCAD"
PATIENCE = 1.0  # s that an answer may take
TRIES = 3  # times that a question is asked
AGAIN = 4  # times that the goals are said while the board waits for them
LONGEST = 255  # bytes said to a device at once, or heard from it

HELLO, GOALS, STOP, CLEAR, REBOOT, TRIM, RAW, SWITCH, OPEN, TALK = range(1, 11)
S_HELLO, S_LINE, S_STATE, S_RAW, S_DONE, S_HEARD = range(0x81, 0x87)
MODES = ("off", "open", "active", "holding", "fault")
REFUSED = {
    1: "the board does not know this order",
    2: "the board has no such thing",
    3: "something is wrong, or was: clear() once it is mended",
    4: "not while the servos hold",
    5: "the board could not keep it",
    6: "the board still speaks to a device",
}
ENDED = {  # an exchange with a device
    1: (errno.ENXIO, "nobody answers at {0:#04x} on {1}"),
    2: (errno.EIO, "{0:#04x} on {1} did not take all that it was told"),
    3: (errno.ETIMEDOUT, "something holds the wires of {1}"),
}
ABSENT = 31  # the bit that says that a servo of a bus does not answer
HINTS = {
    errno.EACCES: "this user may not: sudo usermod -aG dialout $USER, then log in again",
    errno.EAGAIN: "another program is talking to it",
    errno.EBUSY: "another program is talking to it",
}


class BoardError(Exception):
    """The board cannot do what it is asked."""


class NoBoardError(BoardError):
    """No board is plugged in, or it does not answer."""


class FaultError(BoardError):
    """Something is wrong on the board: its servos have been left free."""


class DeviceError(BoardError, OSError):
    """A device that is plugged into the board does not answer, or not as it should."""


class Port(Protocol):
    """What this file needs of a serial port."""

    def read(self, size: int = 1) -> bytes: ...
    def write(self, data: bytes) -> int | None: ...
    def close(self) -> None: ...


# ---- frames ---------------------------------------------------------------------------------


def crc16(data: bytes) -> int:
    """CRC-16/CCITT-FALSE."""
    crc = 0xFFFF
    for byte in data:
        x = (crc >> 8) ^ byte
        x ^= x >> 4
        crc = ((crc << 8) ^ (x << 12) ^ (x << 5) ^ x) & 0xFFFF
    return crc


def encode(payload: bytes) -> bytes:
    """A frame: the payload and its check, without a zero (COBS), then a zero."""
    out, block = bytearray(), bytearray()
    for byte in payload + struct.pack("<H", crc16(payload)):
        if byte:
            block.append(byte)
        if not byte or len(block) == 254:
            out += bytes([len(block) + 1]) + block
            block.clear()
    return bytes(out + bytes([len(block) + 1]) + block + b"\0")


def decode(frame: bytes) -> bytes | None:
    """The payload of a frame, its zero left out; None when it came broken."""
    out, at = bytearray(), 0
    while at < len(frame):
        code = frame[at]
        out += frame[at + 1 : at + code]
        if code == 0 or at + code > len(frame):
            return None
        at += code
        if code < 255 and at < len(frame):
            out.append(0)
    payload, check = bytes(out[:-2]), bytes(out[-2:])
    return payload if len(out) > 2 and struct.pack("<H", crc16(payload)) == check else None


# ---- what the board is ----------------------------------------------------------------------


@dataclass(frozen=True)
class Servo:
    """One servo, with what the board never lets it exceed."""

    name: str
    group: str  # the servos that stop together
    lowest: float
    highest: float
    fastest: float  # degrees in a second
    answers: bool  # on a bus: it says where it is


@dataclass(frozen=True)
class Limit:
    """What a measure must stay between: out of it, servos are freed."""

    measure: str
    lowest: float
    highest: float


@dataclass(frozen=True)
class Description:
    """What is wired to the board, from its own words."""

    name: str
    servos: tuple[Servo, ...] = ()
    groups: tuple[str, ...] = ()
    measures: tuple[tuple[str, str], ...] = ()  # name, unit
    inputs: tuple[str, ...] = ()
    wrongs: tuple[str, ...] = ()  # what can be wrong, in the order of its bits
    limits: Mapping[str, Limit] = field(default_factory=dict)  # of those that watch a measure
    switches: tuple[str, ...] = ()
    plugs: tuple[str, ...] = ()  # for devices on two wires
    moves: bool = False  # it has a motion sensor
    silence: float = 0.2  # s without goals, and the servos stay where they are

    @classmethod
    def read(cls, lines: list[str]) -> Description:
        servos: list[Servo] = []
        measures: list[tuple[str, str]] = []
        limits: dict[str, Limit] = {}
        kinds = ("input", "fault", "guard", "switch", "i2c")
        found: dict[str, list[str]] = {kind: [] for kind in kinds}
        groups: dict[str, None] = {}  # in the order in which they are named
        moves, silence = False, cls.silence
        for line in lines[1:]:
            parts = [part.split() for part in line.split("|")]
            words, numbers = parts[0], [float(v) for v in (parts[2] if len(parts) > 2 else [])]
            kind = words[0] if words else ""
            if kind in ("pulses", "servo"):
                lowest, highest, fastest = numbers[4:7] if kind == "pulses" else numbers[3:6]
                answers = kind == "servo"
                servos.append(Servo(words[1], words[2], lowest, highest, fastest, answers))
                groups.setdefault(words[2])
            elif kind == "measure":
                measures.append((words[1], words[2]))
            elif kind == "enable":
                groups.update(dict.fromkeys(words[1:]))
            elif kind == "imu":
                moves = True
            elif kind == "times":
                silence = numbers[0] / 1000
            elif kind in found:
                found[kind].append(words[1])
                if kind in ("fault", "guard") and words[2] not in ("all", "nobody"):
                    groups.setdefault(words[2])
                if kind == "guard":
                    limits[words[1]] = Limit(words[3], numbers[0], numbers[1])
        return cls(
            lines[0].split()[2],
            tuple(servos),
            tuple(groups),
            tuple(measures),
            tuple(found["input"]),
            (*found["fault"], *found["guard"]),
            limits,
            tuple(found["switch"]),
            tuple(found["i2c"]),
            moves,
            silence,
        )


@dataclass(frozen=True)
class Told:
    """A servo now: where it is told to be and, on a bus, what it says of itself."""

    on: bool  # it holds
    angle: float
    here: float | None = None  # where it is
    speed: float = 0.0
    amps: float = 0.0
    volts: float = 0.0
    celsius: int = 0


@dataclass(frozen=True)
class Motion:
    """What the motion sensor feels, in the frame of the robot: front, left, up."""

    ready: bool
    turning: tuple[float, float, float]  # rad/s
    down: tuple[float, float, float]  # where down is, a direction
    acceleration: tuple[float, float, float]  # m/s², gravity included


@dataclass(frozen=True)
class State:
    """What the board said last."""

    seconds: float  # since the board was switched on
    wrong: tuple[str, ...]  # what has stopped servos, until clear()
    now_wrong: tuple[str, ...]  # what is wrong now
    lost: int  # frames that came to it broken
    groups: dict[str, str]  # off, open, active, holding or fault
    switches: dict[str, bool]
    inputs: dict[str, bool]
    measures: dict[str, float]
    motion: Motion | None
    servos: dict[str, Told]

    @classmethod
    def read(cls, board: Description, body: bytes) -> State:
        at = 0

        def take(form: str) -> tuple[Any, ...]:
            nonlocal at
            found = struct.unpack_from("<" + form, body, at)
            at += struct.calcsize("<" + form)
            return found

        def flags(names: tuple[str, ...]) -> dict[str, bool]:
            return dict(zip(names, take(f"{len(names)}?")))

        def named(bits: int) -> tuple[str, ...]:
            names = [name for k, name in enumerate(board.wrongs) if bits >> k & 1]
            return (*names, *(["a servo does not answer"] if bits >> ABSENT & 1 else []))

        ms, wrong, now_wrong, lost = take("IIIH")
        modes = (MODES[code] for code in take(f"{len(board.groups)}B"))
        groups = dict(zip(board.groups, modes))
        switches, inputs = flags(board.switches), flags(board.inputs)
        names = [name for name, _ in board.measures]
        measures = dict(zip(names, take(f"{len(names)}f")))
        motion = None
        if board.moves:
            ready, *v = take("?9h")
            scaled = [x / (1000 if k < 3 else 10000 if k < 6 else 200) for k, x in enumerate(v)]
            x, y, z = (tuple(scaled[k : k + 3]) for k in (0, 3, 6))
            motion = Motion(ready, x, y, z)
        servos = {}
        for servo in board.servos:
            on, angle = take("?h")
            said: tuple[Any, ...] = ()
            if servo.answers:
                known, here, speed, amps, volts, celsius = take("?4hB")
                here = here / 100 if known else None
                said = (here, speed / 10, amps / 1000, volts / 1000, celsius)
            servos[servo.name] = Told(on, angle / 100, *said)
        whole = (ms / 1000, named(wrong), named(now_wrong), lost)
        return cls(*whole, groups, switches, inputs, measures, motion, servos)


# ---- what is plugged in ---------------------------------------------------------------------


class Plug:
    """The devices on two wires (I2C) that are plugged into the board: screens, distance
    sensors... It has the methods of `smbus2.SMBus` and of `busio.I2C`: a program written for a
    device on a Raspberry Pi takes it instead."""

    def __init__(self, board: Board, name: str) -> None:
        self.name = name
        self._board = board
        self._place = board.about.plugs.index(name)

    def talk(self, address: int, say: bytes = b"", hear: int = 0) -> bytes:
        """Says these bytes to a device, then hears so many from it, in one go, however long.
        With nothing to say nor to hear, only asks whether somebody is there."""
        if not say and not hear:
            self.talk(address, hear=1)
            return b""
        told = [bytes(say[k : k + LONGEST]) for k in range(0, len(say), LONGEST)] or [b""]
        counts = [min(hear - k, LONGEST) for k in range(0, hear, LONGEST)] or [0]
        parts = [
            *((t, 0) for t in told[:-1]),
            (told[-1], counts[0]),
            *((b"", n) for n in counts[1:]),
        ]
        heard = b""
        with self._board.speaking:
            for left, (words, count) in zip(range(len(parts) - 1, -1, -1), parts):
                heard += self._part(address, words, count, left > 0)
        return heard

    def _part(self, address: int, say: bytes, hear: int, more: bool) -> bytes:
        if not 0 <= address < 0x80:
            raise ValueError(f"not the number of a device: {address:#x}")
        body = struct.pack("<BB?B", self._place, address, more, hear) + say
        ended, *heard = self._board._ask(TALK, body, tries=1)
        if ended:
            code, why = ENDED.get(ended, (errno.EIO, "{0:#04x} on {1} does not answer well"))
            raise DeviceError(code, why.format(address, self.name))
        return bytes(heard)

    def scan(self) -> list[int]:
        """The numbers of the devices that answer."""
        found = []
        for address in range(0x08, 0x78):  # the others are no devices
            try:
                self.talk(address)
            except DeviceError as exc:
                if exc.errno != errno.ENXIO:
                    raise
            else:
                found.append(address)
        return found

    def close(self) -> None:
        """Nothing to give back."""

    def __enter__(self) -> Plug:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    # ---- as smbus2.SMBus ----------------------------------------------------------------------

    def write_quick(self, i2c_addr: int, force: Any = None) -> None:
        self.talk(i2c_addr)

    def read_byte(self, i2c_addr: int, force: Any = None) -> int:
        return self.talk(i2c_addr, hear=1)[0]

    def write_byte(self, i2c_addr: int, value: int, force: Any = None) -> None:
        self.talk(i2c_addr, bytes([value]))

    def read_byte_data(self, i2c_addr: int, register: int, force: Any = None) -> int:
        return self.talk(i2c_addr, bytes([register]), 1)[0]

    def write_byte_data(self, i2c_addr: int, register: int, value: int, force: Any = None) -> None:
        self.talk(i2c_addr, bytes([register, value]))

    def read_word_data(self, i2c_addr: int, register: int, force: Any = None) -> int:
        return int.from_bytes(self.talk(i2c_addr, bytes([register]), 2), "little")

    def write_word_data(self, i2c_addr: int, register: int, value: int, force: Any = None) -> None:
        self.talk(i2c_addr, struct.pack("<BH", register, value))

    def read_i2c_block_data(
        self, i2c_addr: int, register: int, length: int, force: Any = None
    ) -> list[int]:
        return list(self.talk(i2c_addr, bytes([register]), length))

    def write_i2c_block_data(
        self, i2c_addr: int, register: int, data: Sequence[int], force: Any = None
    ) -> None:
        self.talk(i2c_addr, bytes([register, *data]))

    def i2c_rdwr(self, *i2c_msgs: Any) -> None:
        """The messages of smbus2, one after the other; what is said to a device and the answer
        that follows go together."""
        left = list(i2c_msgs)
        while left:
            msg = left.pop(0)
            if msg.flags & 1:  # to be heard
                self._fill(msg, b"")
            elif left and left[0].flags & 1 and left[0].addr == msg.addr:
                self._fill(left.pop(0), bytes(msg))
            else:
                self.talk(msg.addr, bytes(msg))

    def _fill(self, msg: Any, say: bytes) -> None:
        for k, byte in enumerate(self.talk(msg.addr, say, msg.len)):
            msg.buf[k] = byte

    # ---- as busio.I2C -------------------------------------------------------------------------

    def try_lock(self) -> bool:
        return self._board.speaking.acquire(blocking=False)

    def unlock(self) -> None:
        self._board.speaking.release()

    def writeto(self, address: int, buffer: Any, *, start: int = 0, end: int | None = None) -> None:
        self.talk(address, bytes(buffer[start:end]))

    def readfrom_into(
        self, address: int, buffer: Any, *, start: int = 0, end: int | None = None
    ) -> None:
        self.writeto_then_readfrom(address, b"", buffer, in_start=start, in_end=end)

    def writeto_then_readfrom(
        self,
        address: int,
        buffer_out: Any,
        buffer_in: Any,
        *,
        out_start: int = 0,
        out_end: int | None = None,
        in_start: int = 0,
        in_end: int | None = None,
    ) -> None:
        count = len(buffer_in[in_start:in_end])
        heard = self.talk(address, bytes(buffer_out[out_start:out_end]), count)
        buffer_in[in_start : in_start + count] = heard


# ---- the board ------------------------------------------------------------------------------


class Board:
    """A board, and the thread that talks to it. Close it, or use it in a `with`: its servos
    are left free."""

    def __init__(self, port: Port) -> None:
        self._port = port
        self._news = threading.Condition()  # held to say something, and to look at what came
        self._out: queue.SimpleQueue[bytes] = queue.SimpleQueue()
        self._number = 0  # of the last thing said
        self._goals: dict[int, tuple[float, float]] = {}  # servo: angle, when it must be there
        self._said = 0.0  # when the goals were said
        self._hello: tuple[int, int, int, str] | None = None
        self._lines: list[str] = []
        self._answers: dict[int, tuple[int, bytes]] = {}  # number: why not, or 0; the bytes
        self._state: State | None = None
        self._count, self._heard = 0, 0.0  # of the states, and when the last one came
        self._lost: Exception | None = None
        self._closed = False
        self.speaking = threading.RLock()  # held for as long as a device is spoken to
        self.about = Description("")
        self._thread = threading.Thread(target=self._talk, name="board", daemon=True)
        self._thread.start()
        try:
            self._meet()
        except BaseException:
            self.close()
            raise

    @staticmethod
    def ports() -> list[str]:
        """The serial ports where a board may be."""
        from serial.tools import list_ports  # noqa: PLC0415 - not needed with another port

        found = [p for p in list_ports.comports() if (p.vid, p.pid) == USB]
        ours = [p.device for p in found if p.manufacturer == MAKER]
        return ours or [p.device for p in found]  # Windows does not say who made it

    @classmethod
    def find(cls, port: str | None = None) -> Board:
        """The board that is plugged in, or the one on this port."""
        try:
            import serial  # noqa: PLC0415 - not needed with another port
        except ImportError:
            raise NoBoardError("pyserial is missing: sudo apt install python3-serial") from None
        ports = [port] if port else cls.ports()
        if not ports:
            raise NoBoardError("no board is plugged into this computer")
        how: dict[str, Any] = {"timeout": 0.005, "write_timeout": PATIENCE, "exclusive": True}
        problems = []
        for name in ports:
            try:
                return cls(serial.Serial(name, 115200, **how))
            except (OSError, BoardError) as exc:
                hint = HINTS.get(getattr(exc, "errno", None) or 0)
                problems.append(f"{name}: {hint or exc}")
        raise NoBoardError("; ".join(problems))

    def __enter__(self) -> Board:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def close(self) -> None:
        """Leaves the servos free and the port to others."""
        if self._closed:
            return
        if self.about.name:
            with contextlib.suppress(BoardError):  # lost, it leaves them free by itself
                self.release()
        self._closed = True
        self._thread.join(PATIENCE)
        self._port.close()

    # ---- what it says -------------------------------------------------------------------------

    @property
    def name(self) -> str:
        return self.about.name

    @property
    def servos(self) -> tuple[Servo, ...]:
        return self.about.servos

    @property
    def state(self) -> State:
        """What the board said last, a hundredth of a second ago."""
        self._alive()
        assert self._state is not None  # it came with the first words
        return self._state

    def states(self) -> Iterator[State]:
        """Everything that it says, as it comes."""
        while True:
            self._next()
            yield self.state

    # ---- what it is asked ---------------------------------------------------------------------

    def aim(self, goals: Mapping[str, float], seconds: float = 0.0) -> None:
        """Sends servos to these angles, straight, in this time; does not wait for them. The
        others stay where they were sent."""
        when = time.monotonic() + seconds
        told = {self._servo(name): (float(angle), when) for name, angle in goals.items()}
        if not all(math.isfinite(angle) for angle, _ in told.values()):
            raise BoardError(f"not an angle: {dict(goals)}")
        with self._news:
            if wrong := self.state.wrong:
                raise FaultError(f"{', '.join(wrong)}: clear() once it is mended")
            self._goals.update(told)
            self._say_goals()

    def move(self, goals: Mapping[str, float], seconds: float = 1.0) -> None:
        """The same, and waits until they are told to be there. A servo that would have to go
        faster than it may takes longer; the first time, a servo on pulses goes at once,
        because it does not say where it is."""
        self.aim(goals, seconds)
        limits = {s.name: s for s in self.servos if s.name in goals}
        there = {n: min(max(goals[n], s.lowest), s.highest) for n, s in limits.items()}
        longest = max(((s.highest - s.lowest) / s.fastest for s in limits.values()), default=0)
        deadline = time.monotonic() + max(seconds, longest) + 0.1 * len(self.servos) + PATIENCE
        for state in self.states():
            if state.wrong:
                raise FaultError(", ".join(state.wrong))
            told = state.servos
            if all(told[n].on and abs(told[n].angle - a) < 0.02 for n, a in there.items()):
                return
            if time.monotonic() > deadline:
                raise BoardError(f"the servos did not start: {state.groups}")

    def release(self) -> None:
        """Leaves every servo free, without power."""
        self._ask(STOP)

    def clear(self) -> None:
        """Forgets what was wrong. The servos stay free until they are asked to move."""
        self._ask(CLEAR)

    def trim(self, servo: str, degrees: float, keep: bool = True) -> None:
        """Where the zero of a servo is: added to each of its angles. `keep`: in the memory of
        the board, even without power; the servos must be free."""
        self._ask(TRIM, struct.pack("<Bh?", self._servo(servo), round(degrees * 100), keep))

    def switch(self, name: str, on: bool, seconds: float = 0.0) -> None:
        """Turns an output of the board on or off, now or later."""
        place = self._place(name, self.about.switches, "output")
        self._ask(SWITCH, struct.pack("<B?H", place, on, round(seconds)))

    def by_hand(self, group: str) -> None:
        """Gives its power to a group and leaves its servos free: those of a bus say where they
        are while they are turned by hand. For ten seconds, unless it is asked again."""
        self._ask(OPEN, bytes([self._place(group, self.about.groups, "group")]))

    def raw(self, bus: int, packet: bytes) -> bytes:
        """Gives a whole packet to a bus of servos, as it is, and gives back the answer: empty
        when nothing answered."""
        return self._ask(RAW, bytes([bus]) + packet, tries=1)

    def plug(self, name: str = "") -> Plug:
        """What is plugged into its two wires (I2C): the first plug, unless it is named."""
        plugs = self.about.plugs
        return Plug(self, plugs[self._place(name, plugs, "plug") if name or not plugs else 0])

    def restart(self, loader: bool = False) -> None:
        """Starts the board again, or its loader, which waits for a new program. It is lost."""
        self._send(REBOOT, bytes([loader]))

    # ---- inside -------------------------------------------------------------------------------

    def _alive(self) -> None:
        if self._lost:
            raise NoBoardError(f"the board is no longer there: {self._lost}") from self._lost
        if self._closed:
            raise NoBoardError("the board was left")
        if self._state and time.monotonic() - self._heard > PATIENCE:
            raise NoBoardError("the board says nothing any more")

    def _place(self, name: str, names: tuple[str, ...], what: str) -> int:
        if name not in names:
            raise BoardError(f"no {what} '{name}' on this board: {', '.join(names) or 'none'}")
        return names.index(name)

    def _servo(self, name: str) -> int:
        return self._place(name, tuple(s.name for s in self.servos), "servo")

    def _next(self) -> None:
        """Waits until the board says something new of itself."""
        with self._news:
            count = self._count
            self._news.wait_for(lambda: self._count > count or self._lost, PATIENCE)

    def _send(self, kind: int, body: bytes = b"") -> int:
        with self._news:
            self._number = self._number % 255 + 1
            self._out.put(encode(bytes([kind, self._number]) + body))
            if wake := getattr(self._port, "cancel_read", None):
                wake()  # the thread waits for the board: it has something to say now
            return self._number

    def _ask(self, kind: int, body: bytes = b"", tries: int = TRIES) -> bytes:
        """Says it until the board has done it, or has said why not; what it answered."""
        for _ in range(tries):
            if answer := self._answer(kind, body, PATIENCE / tries):
                code, said = answer
                if code:
                    raise BoardError(REFUSED.get(code, f"refused, {code}"))
                return said
        raise NoBoardError("the board does not answer")

    def _answer(self, kind: int, body: bytes, seconds: float) -> tuple[int, bytes] | None:
        """Says it once; the state is then newer than the answer."""
        with self._news:
            self._alive()
            if kind in (STOP, CLEAR):
                self._goals.clear()
            number = self._send(kind, body)
            self._answers.pop(number, None)
            self._news.wait_for(lambda: number in self._answers or self._lost, seconds)
            answer = self._answers.pop(number, None)
            if answer and kind != TALK:  # what a device says is not in the state
                self._next()
            self._alive()
            return answer

    def _meet(self) -> None:
        """Asks the board who it is, until it has said everything."""
        for _ in range(TRIES):
            with self._news:
                self._hello, self._lines = None, []
                self._send(HELLO)
                said = self._news.wait_for(self._met, PATIENCE)
            self._alive()
            if said:
                protocol, _, line, why = said
                if protocol != PROTOCOL:
                    raise NoBoardError(f"the board speaks another way ({protocol}, not {PROTOCOL})")
                if why:
                    raise NoBoardError(f"line {line} of what the board was told: {why}")
                self.about = Description.read(self._lines)
                with self._news:
                    self._news.wait_for(lambda: self._state or self._lost, PATIENCE)
                self._alive()
                if self._state:
                    return
        raise NoBoardError("nothing answers as a PtahCAD board")

    def _met(self) -> tuple[int, int, int, str] | None:
        """What it said to HELLO, once all its lines have come."""
        hello = self._hello
        return hello if hello and len(self._lines) >= hello[1] else None

    def _say_goals(self) -> None:
        """Those that go together are said together: one word for each time of arrival."""
        with self._news:
            self._said = now = time.monotonic()
            times: dict[int, bytes] = {}
            for servo, (angle, when) in self._goals.items():
                over = min(max(round((when - now) * 1000), 20), 0xFFFF)
                low, high = self.servos[servo].lowest, self.servos[servo].highest
                told = round(min(max(angle, low), high) * 100)
                times[over] = times.get(over, b"") + struct.pack("<Bh", servo, told)
            for over, body in times.items():
                self._send(GOALS, struct.pack("<H", over) + body)

    def _talk(self) -> None:
        """The thread: reads, writes, and says the goals again."""
        waiting = b""
        try:
            while not self._closed:
                waiting += self._port.read(max(1, getattr(self._port, "in_waiting", 1)))
                *frames, waiting = waiting.split(b"\0")
                for frame in frames:
                    payload = decode(frame)
                    if payload and len(payload) > 1:
                        self._hear(payload[0], payload[1], payload[2:])
                if self._goals and time.monotonic() - self._said > self.about.silence / AGAIN:
                    self._say_goals()
                while not self._out.empty():
                    self._port.write(self._out.get())
        except Exception as exc:  # whatever the port says, the board is lost
            self._lost = exc
        with self._news:
            self._news.notify_all()

    def _hear(self, kind: int, number: int, body: bytes) -> None:
        with self._news:
            if kind == S_HELLO:
                protocol, lines, line = struct.unpack_from("<BHB", body)
                self._hello = (protocol, lines, line, body[4:].decode("utf-8", "replace"))
            elif kind == S_LINE:
                self._lines.append(body.decode("utf-8", "replace"))
            elif kind == S_STATE and self.about.name:
                self._state = State.read(self.about, body)
                self._count, self._heard = self._count + 1, time.monotonic()
                if self._state.wrong:
                    self._goals.clear()  # it has stopped: nothing moves again by itself
            elif kind in (S_RAW, S_HEARD):
                self._answers[number] = (0, body[1:])
            elif kind == S_DONE:
                self._answers[number] = (body[0], b"")
            self._news.notify_all()


# ---- as a program ---------------------------------------------------------------------------

WORDS = {
    "en": {
        "off": "free",
        "open": "free, with power",
        "active": "holding",
        "holding": "holding, the computer is silent",
        "fault": "stopped",
        "wrong": "wrong",
        "limits": "must stay from {:g} to {:g}",
        "well": "all is well",
        "yes": "yes",
        "no": "no",
        "none": "nothing answers",
        "often": "often {}",
        "stop": "Ctrl+C stops, and leaves the servos free.",
    },
    "fr": {
        "off": "libre",
        "open": "libre, avec du courant",
        "active": "tient",
        "holding": "tient, l'ordinateur se tait",
        "fault": "arrêté",
        "wrong": "problème",
        "limits": "doit rester entre {:g} et {:g}",
        "well": "tout va bien",
        "yes": "oui",
        "no": "non",
        "none": "rien ne répond",
        "often": "souvent {}",
        "stop": "Ctrl+C arrête, et relâche les servos.",
    },
}


# What often has a number on two wires, for whoever has just plugged something in. Many other
# devices have the same ones: https://learn.adafruit.com/i2c-addresses/the-list
OFTEN = {
    (0x20, 0x21, 0x22, 0x23): {
        "en": "more pins (MCP23017)",
        "fr": "des broches en plus (MCP23017)",
    },
    (0x27,): {
        "en": "a screen of letters (PCF8574) or more pins (MCP23017)",
        "fr": "un écran à lettres (PCF8574) ou des broches en plus (MCP23017)",
    },
    (0x29,): {
        "en": "a distance sensor (VL53L0X, VL53L1X) or a colour sensor (TCS34725)",
        "fr": "un capteur de distance (VL53L0X, VL53L1X) ou de couleur (TCS34725)",
    },
    (0x38, 0x44, 0x45): {
        "en": "a temperature and humidity sensor (AHT20, SHT31, SHT40)",
        "fr": "un capteur de température et d'humidité (AHT20, SHT31, SHT40)",
    },
    (0x39,): {"en": "a gesture sensor (APDS-9960)", "fr": "un capteur de gestes (APDS-9960)"},
    (0x3C, 0x3D): {"en": "a screen (SSD1306, SH1106)", "fr": "un écran (SSD1306, SH1106)"},
    (0x40, 0x41): {
        "en": "a current sensor (INA219) or a servo driver (PCA9685)",
        "fr": "un capteur de courant (INA219) ou une carte pour servos (PCA9685)",
    },
    (0x48, 0x49): {
        "en": "a voltage converter (ADS1115) or a thermometer (TMP102)",
        "fr": "un convertisseur de tensions (ADS1115) ou un thermomètre (TMP102)",
    },
    (0x5A,): {
        "en": "a touch sensor (MPR121) or an infrared thermometer (MLX90614)",
        "fr": "un capteur tactile (MPR121) ou un thermomètre infrarouge (MLX90614)",
    },
    (0x68, 0x69): {
        "en": "a motion sensor (MPU-6050) or a clock (DS3231)",
        "fr": "un capteur de mouvement (MPU-6050) ou une horloge (DS3231)",
    },
    (0x6A, 0x6B): {"en": "a motion sensor (LSM6DS)", "fr": "un capteur de mouvement (LSM6DS)"},
    (0x70,): {
        "en": "a switch for several devices (TCA9548A) or a matrix of lights (HT16K33)",
        "fr": "un aiguillage pour plusieurs modules (TCA9548A) ou une matrice de LED (HT16K33)",
    },
    (0x76, 0x77): {
        "en": "a pressure and temperature sensor (BME280, BMP280)",
        "fr": "un capteur de pression et de température (BME280, BMP280)",
    },
}


def often(address: int, language: str = "en") -> str:
    """What often has this number, or nothing: a hint, not an answer."""
    names = next((names for places, names in OFTEN.items() if address in places), {"en": ""})
    return names.get(language, names["en"])


def shown(board: Board, state: State, words: Mapping[str, str]) -> str:
    """The board now, a line for each kind of thing."""
    units = dict(board.about.measures)
    wrong = tuple(dict.fromkeys((*state.wrong, *state.now_wrong)))
    lines = [f"{board.name}: {words['wrong' if wrong else 'well']}"]
    for name in wrong:
        lines.append(f"  {name}")
        if limit := board.about.limits.get(name):
            value = f"{state.measures[limit.measure]:.2f} {units[limit.measure]}"
            told = words["limits"].format(limit.lowest, limit.highest)
            lines[-1] = f"  {name:14s} {limit.measure}: {value}, {told}"
    lines += [f"  {name:14s} {words[mode]}" for name, mode in state.groups.items()]
    lines += [f"  {name:14s} {v:8.2f} {units[name]}" for name, v in state.measures.items()]
    lines += [f"  {name:14s} {words['yes' if v else 'no']}" for name, v in state.inputs.items()]
    if state.motion:
        x, y, z = state.motion.down
        lines.append(f"  {'down':14s} {x:+.2f} {y:+.2f} {z:+.2f}")
    lines += [f"  {name:14s} {t.angle:+7.1f}°" for name, t in state.servos.items() if t.on]
    return "\n".join(lines)


def main(argv: Sequence[str] | None = None, name: str | None = None) -> int:
    language = (locale.getlocale()[0] or "en")[:2].lower()  # "fr_FR", or "French_France"
    words = WORDS.get(language, WORDS["en"])
    about = "Show what a PtahCAD board measures, or move its servos."
    p = argparse.ArgumentParser(prog=name, description=about)
    p.add_argument("goals", nargs="*", metavar="SERVO ANGLE", help="servos and their angles")
    p.add_argument("--port", help="its serial port (default: the board that is plugged in)")
    p.add_argument("--seconds", type=float, default=1.0, help="how long the move takes")
    p.add_argument("--once", action="store_true", help="show it once, then leave")
    p.add_argument("--scan", action="store_true", help="find what is plugged into its two wires")
    p.add_argument("--loader", action="store_true", help="wait for a new program, as its button")
    args = p.parse_args(argv)
    if len(args.goals) % 2:
        p.error("a servo, then its angle")
    goals = {n: float(v) for n, v in zip(args.goals[::2], args.goals[1::2])}
    try:
        with Board.find(args.port) as board:
            if args.loader:
                board.restart(loader=True)
                return 0
            if args.scan:
                for plug in map(board.plug, board.about.plugs):
                    found = plug.scan()
                    print(f"{plug.name}:" if found else f"{plug.name}: {words['none']}")
                    for address in found:
                        hint = often(address, language)
                        hint = f"  {words['often'].format(hint)}" if hint else ""
                        print(f"  {address:#04x}{hint}")
                return 0
            if goals:
                board.move(goals, args.seconds)
            if args.once:
                print(shown(board, board.state, words))
                return 0
            print(words["stop"])
            while True:
                text = shown(board, board.state, words)
                print(text, end="", flush=True)
                time.sleep(0.2)
                print("\r" + "\033[F" * text.count("\n") + "\033[J", end="")
    except KeyboardInterrupt:
        print()
        return 0
    except BoardError as exc:
        print(exc, file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
