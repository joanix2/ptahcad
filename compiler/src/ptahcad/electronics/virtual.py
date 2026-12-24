"""A board that runs in this computer (ADR-035): its very program, on a simulated chip.

It is a serial port for whoever talks to it, such as ``ptahcad_board.Board``: the software of
a robot can be written and tried before the board exists. What happens on its pins can be
looked at, and what comes to them changed, by the names that the board gives.
"""

from __future__ import annotations

import contextlib
import os
import threading
import time
from collections.abc import Iterator

from ptahcad.electronics.program import Carried, Program

TURN = 50  # ms that it runs at once, at most, to catch up with the clock
G = 9.80665  # m/s²

Vector = tuple[float, float, float]


class Virtual:
    """The port of a board that runs, its cable plugged in; as fast as a real one."""

    def __init__(self, program: Program) -> None:
        self._board = Carried()
        self._lock = threading.Lock()  # one thread talks to the board, another looks at it
        self._said = b""
        self._told = b""
        self._ran = 0  # ms
        self._began = time.monotonic()
        if why := self._board.call("switch_on", program.chip, program.text).decode():
            raise OSError(why)

    @property
    def in_waiting(self) -> int:
        """The bytes that it has said and that nobody has read."""
        return len(self._said)

    def read(self, size: int = 1) -> bytes:
        """What it has said; when it has said nothing yet, lets it run for a moment first."""
        if not self._said:
            late = (time.monotonic() - self._began) * 1000 - self._ran
            if late > TURN:  # this computer is slow, or did something else: time waits for it
                self._began += (late - TURN) / 1000
            self.run(min(max(int(late), 1), TURN))
            time.sleep(max(self._ran / 1000 - (time.monotonic() - self._began), 0))
        out, self._said = self._said[:size], self._said[size:]
        return out

    def write(self, data: bytes) -> int:
        """Bytes for the board, which takes them as it runs."""
        self._told += bytes(data)
        return len(data)

    def close(self) -> None:
        """Nothing to give back: the board goes with this object."""

    def run(self, ms: int) -> None:
        """Lets it run for this long, whatever the clock says."""
        with self._lock:
            told, self._told = self._told, b""
            answer = self._board.call("exchange", ms, told)
            self._ran += ms
        if answer[0] == 0:
            raise OSError(answer[1:].decode())
        self._said += answer[1:]

    def plug(self) -> None:
        """Plugs the cable in again, once the board has started again."""
        with self._lock:
            self._said = self._told = b""
            why = self._board.call("plug").decode()
        if why:
            raise OSError(why)

    def look(self) -> dict[str, dict[str, float]]:
        """What its pins do, by kind and by name: the pulse of each ``servo`` in µs, 0 without
        any; whether each ``group``, ``switch`` and ``light`` is on."""
        with self._lock:
            lines = self._board.call("look").decode().splitlines()
        out: dict[str, dict[str, float]] = {}
        for kind, name, value in (line.split("\t") for line in lines):
            out.setdefault(kind, {})[name] = float(value)
        return out

    def touch(self, name: str, value: float) -> None:
        """Puts a measure at a value, a sensor at 1 or 0, a fault at 1 (wrong) or 0."""
        with self._lock:
            known = self._board.ask("touch", name, float(value))
        if not known:
            raise KeyError(name)

    def feel(self, turning: Vector = (0, 0, 0), acceleration: Vector = (0, 0, G)) -> None:
        """What its motion sensor feels, along the axes of the robot (forward, left, up): how
        it turns, rad/s, and its acceleration, gravity included, m/s²."""
        with self._lock:
            known = self._board.ask("feel", *map(float, (*turning, *acceleration)))
        if not known:
            raise KeyError("no motion sensor")

    def attach(self, plug: str, address: int, holds: bytes = b"", place: int = 0) -> None:
        """Plugs a device into two wires (I2C), as most sensors are: 256 places of a byte, or
        more, which hold these bytes from a place on. The first byte that it is told, or the
        first two when one is not enough, is the place of the next ones. When it is there
        already, only these places change."""
        if not 0 <= address < 0x80:
            raise ValueError(f"not the number of a device: {address:#x}")
        if not 0 <= place <= 0x10000 - len(holds):
            raise ValueError(f"a device has no such place: {place}")
        with self._lock:
            known = self._board.ask("attach", plug, address, place, holds)
        if not known:
            raise KeyError(plug)

    def told(self, plug: str, address: int) -> bytes:
        """All that this device was told the last time."""
        with self._lock:
            return self._board.call("told", plug, address)


@contextlib.contextmanager
def lent(board: Virtual) -> Iterator[str]:
    """A serial port of this computer, the board at its other end: for the programs that open
    a port, in any language. Linux and Mac."""
    import pty  # noqa: PLC0415 - not on Windows
    import tty  # noqa: PLC0415

    ours, theirs = pty.openpty()
    tty.setraw(theirs)
    os.set_blocking(ours, False)
    over = threading.Event()

    def serve() -> None:
        while not over.is_set():
            with contextlib.suppress(BlockingIOError):
                board.write(os.read(ours, 4096))
            try:
                said = board.read(4096)
            except OSError:  # it has started again
                try:
                    board.plug()
                except OSError:  # it waits for a new program: nobody answers any more
                    return
                continue
            with contextlib.suppress(BlockingIOError):  # nobody reads: it is lost, as on a cable
                os.write(ours, said)

    thread = threading.Thread(target=serve, name="lent", daemon=True)
    thread.start()
    try:
        yield os.ttyname(theirs)
    finally:
        over.set()
        thread.join()
        os.close(ours)
        os.close(theirs)
