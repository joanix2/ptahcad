"""The program of a board: the file that goes into its chip, tried first (ADR-035).

PtahCAD carries one program for each kind of chip, written in Rust (``firmware/`` at the root
of the repository). It is the same for every board: when it starts, it reads a text that says
what is wired to the chip, one line for each thing that the field ``program`` of the board
gives. This module writes that text, puts it with the program in one file, and tries both on
a simulated chip. Programs and simulated chips are one file of WebAssembly: nothing to build
or to install.
"""

from __future__ import annotations

import re
import struct
from collections.abc import Iterable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace
from functools import cache
from importlib import resources
from pathlib import Path
from typing import Any

from wasmtime import Engine, Instance, Module, Store

from ptahcad.electronics.findings import Finding
from ptahcad.electronics.words import Words
from ptahcad.pcb.make import BoardModel, Line, PlacedChip, Running

VERSION = 1  # of the text; the program refuses another one
TOOL = "ptahcad_board.py"  # what a computer needs to talk to any board: given with each one
FREE = 0xFF  # a byte of a memory where nothing was written
SECTOR = 4096  # bytes erased together in the memory of a Pico
UF2_HEAD, UF2_TAIL = (0x0A324655, 0x9E5D5157), 0x0AB16F30
UF2_FAMILY = 0x2000  # the block says for which chip it is
UF2_BLOCK, UF2_DATA = 256, 476  # bytes used in a block, and its room


@dataclass(frozen=True, slots=True)
class Tried:
    """One thing that was tried on the simulated chip."""

    what: str  # the same word for all the boards, on the page "tried" of the words
    on: str  # one of the things of the board; empty, the whole of it
    well: bool
    seen: str

    def say(self, words: Words) -> str:
        return words.say("tried", self.what, {"on": self.on})


@dataclass(frozen=True, slots=True)
class Program:
    """What goes into the chip of a board, and what it did on a simulated one."""

    chip: str
    text: str  # what the board tells it
    name: str  # of the file
    data: bytes
    start: int  # the first address of the memory of the chip
    findings: tuple[Finding, ...] = ()  # what the board says of it
    tried: tuple[Tried, ...] = ()

    @property
    def fits(self) -> bool:
        """The board and the program agree: it can be tried."""
        return all(f.level != "error" for f in self.findings)

    @property
    def ok(self) -> bool:
        return self.fits and all(t.well for t in self.tried)

    def attempt(self) -> Program:
        """The same, once its very bytes have run with this text on a simulated chip."""
        if not self.fits:
            return self
        parts = range(Carried().ask("parts"))
        with ThreadPoolExecutor(len(parts)) as pool:
            jobs = [pool.submit(_call, "attempt", n, self.chip, self.text) for n in parts]
        rows = [row.split("\t") for job in jobs for row in job.result().decode().splitlines()]
        tried = (Tried(what, on, well == "yes", seen) for what, on, well, seen in rows)
        return replace(self, tried=tuple(tried))

    def write(self, out: Path) -> Path:
        """Its file, and next to it what a computer needs to talk to the board."""
        out.mkdir(parents=True, exist_ok=True)
        path = out / self.name
        path.write_bytes(self.data)
        tool = resources.files("ptahcad.electronics").joinpath(TOOL)
        (out / TOOL).write_bytes(tool.read_bytes())
        return path

    def problems(self, words: Words) -> list[Finding]:
        """What does not fit the board, and what was not done as it must on the trial."""
        missed = [t for t in self.tried if not t.well]
        return [
            *self.findings,
            *(
                Finding("trial_failed", "error", (), {"what": t.say(words), "seen": t.seen})
                for t in missed
            ),
        ]

    def state(self, words: Words) -> str:
        """In a few words: tried or not, and how it went."""
        wrong = sum(not t.well for t in self.tried)
        done = "tried" if self.tried else "untried"
        code = "unread" if not self.fits else "failed" if wrong else done
        return words.say("firmware", code, {"count": len(self.tried), "wrong": wrong})

    def to_guide(self, words: Words) -> dict[str, Any]:
        """What the page of the order says of it: the kind of its file tells how it goes in."""
        kind = self.name.rpartition(".")[2]
        servos = re.findall(r"^(?:pulses|servo) (\S+)", self.text, re.M)
        plugs = re.findall(r"^i2c (\S+)", self.text, re.M)
        return {
            "file": self.name,
            "kind": kind,
            "address": self.start,
            "state": self.state(words),
            "tool": TOOL,
            "example": f"{servos[0]} 30" if servos else "",
            "plugs": ", ".join(plugs),
        }

    def to_json(self, words: Words) -> dict[str, Any]:
        return {
            "chip": self.chip,
            "file": self.name,
            "ok": self.ok,
            "state": self.state(words),
            "text": self.text,
            "tried": [
                {"what": t.what, "on": t.on, "ok": t.well, "text": t.say(words), "seen": t.seen}
                for t in self.tried
            ],
        }


def program_of(model: BoardModel) -> Program | None:
    """The program of a board, or None for a board that gives none."""
    running = model.program
    if running is None:
        return None
    chip: dict[str, Any] = dict(running.chip)
    name, found = str(chip["carried"]), list[Finding]()
    text = _text(model, running, str(chip["device"]), found)
    code = _call("program", name)
    if not code:
        found.append(Finding("program_none", "error", (), {"chip": name}))
    elif wrong := _call("read", text).decode():
        number, why = wrong.split("\t")
        line = text.splitlines()[int(number) - 1].split("|")[0].strip()
        found.append(Finding("program_line", "error", (), {"line": line, "why": why}))
    start, place, room = (int(chip[k]) for k in ("start", "text", "room"))
    if len(text) > room or len(code) > place:
        found.append(Finding("program_large", "error", (), {"size": len(text), "room": room}))
    parts = [(start, code), (start + place, text.encode())]
    if chip["file"] == "uf2":
        data = uf2([(at, _full(part, SECTOR)) for at, part in parts], int(chip["family"]))
    else:
        data = _full(code, place)[:place] + _full(text.encode(), room)
    return Program(name, text, f"{model.name}.{chip['file']}", data, start, tuple(found))


def sources() -> int:
    """The sum of the sources of what is carried: a test compares it with those of today."""
    return Carried().ask("sources") % 2**64


def uf2(parts: Iterable[tuple[int, bytes]], family: int) -> bytes:
    """A file that a chip takes when it shows itself as a drive (github.com/microsoft/uf2):
    blocks of 512 bytes, each with its address."""
    cut = [
        (at + k, part[k : k + UF2_BLOCK])
        for at, part in parts
        for k in range(0, len(part), UF2_BLOCK)
    ]
    blocks = (
        struct.pack("<8I", *UF2_HEAD, UF2_FAMILY, at, UF2_BLOCK, n, len(cut), family)
        + data.ljust(UF2_DATA, b"\0")
        + struct.pack("<I", UF2_TAIL)
        for n, (at, data) in enumerate(cut)
    )
    return b"".join(blocks)


def _full(data: bytes, step: int) -> bytes:
    """Up to a whole number of steps: a Pico takes whole sectors (its erratum RP2040-E14)."""
    return data.ljust(-(-len(data) // step) * step, bytes([FREE]))


# ---- the text ------------------------------------------------------------------------------


def _text(model: BoardModel, running: Running, device: str, found: list[Finding]) -> str:
    """The lines that the program reads (``firmware/core/src/program.rs``)."""
    wires = _Wires(model, device, found)
    lines = [f"ptahcad {VERSION} {model.name}"]
    lines += [wires.line(n) for n in running.lines]
    wires.roles(running.lines)
    return "\n".join([*lines, "end"]) + "\n"


class _Wires:
    """What each net reaches, on the chip and on the parts that stand between."""

    def __init__(self, model: BoardModel, device: str, found: list[Finding]) -> None:
        self.device, self.found = device, found
        self.chips = {c.ref: c for c in model.chips}
        self.nets = dict(model.nets)
        self.uses = {(ref, pin): function for ref, pin, function in model.uses}

    def roles(self, lines: Iterable[Line]) -> None:
        """What two lines drive at once, and what the board brings to the chip for nothing."""
        used: dict[str, list[Line]] = {}
        for n in lines:
            for net in dict.fromkeys(_nets(n)):
                used.setdefault(net, []).append(n)
        for net, users in used.items():
            if len(users) > 1 and not all(n.hears for n in users):
                names = " / ".join(" ".join((n.kind, *n.words)) for n in users)
                self.found.append(Finding("program_twice", "error", (), {"net": net, "for": names}))
        asked = {(ref, pin) for ref, pin in self.uses if self._is(ref, self.device)}
        idle = [n for n, pins in self.nets.items() if n not in used and asked & set(pins)]
        if idle:
            values = {"count": len(idle), "nets": ", ".join(idle)}
            self.found.append(Finding("program_idle", "note", (), values))

    def line(self, n: Line) -> str:
        values = [*n.values, self._rank(n)] if n.part else n.values
        pins = [self._pin(net) for net in _nets(n)]
        cut = [n.kind, *n.words, "|", *pins, "|", *(_shown(v) for v in values)]
        return " ".join(cut).rstrip(" |")

    def _reached(self, net: str, device: str) -> tuple[PlacedChip, str] | None:
        """The part and the pin of a device on a net."""
        pins = ((self.chips[ref], pin) for ref, pin in self.nets[net] if self._is(ref, device))
        return next(pins, None)

    def _is(self, ref: str, device: str) -> bool:
        return device in (ref, self.chips[ref].device)

    def _pin(self, net: str) -> str:
        """``net:pin:function:number that selects the function``."""
        reached = self._reached(net, self.device)
        if reached is None:
            self.found.append(Finding("program_far", "error", (self.device,), {"net": net}))
            return f"{net}:?:?:0"
        chip, pin = reached
        function = self.uses.get((chip.ref, pin), "GPIO")
        can = (f for f in chip.facts if f.kind == "can" and f.pins == (pin, function))
        number = next((f.values[0] for f in can if f.values), 0.0)
        return f"{net}:{pin}:{function}:{number:.0f}"

    def _rank(self, n: Line) -> int:
        """The place of the net among the pins of the part between."""
        reached = self._reached(n.net, n.part)
        if reached is None or reached[1] not in n.order:
            self.found.append(Finding("program_far", "error", (n.part,), {"net": n.net}))
            return 0
        return n.order.index(reached[1])


def _nets(n: Line) -> tuple[str, ...]:
    """The nets of a line that reach the chip itself."""
    return (n.net, *n.nets) if n.net and not n.part else n.nets


def _shown(value: float) -> str:
    """A number as the program reads it: 6.1, -90, never 1e6."""
    return re.sub(r"\.?0+$", "", f"{value:.6f}")


# ---- what is carried -----------------------------------------------------------------------


@cache
def _module() -> tuple[Engine, Module]:
    engine = Engine()
    binary = resources.files("ptahcad.electronics").joinpath("programs.wasm").read_bytes()
    return engine, Module(engine, binary)


class Carried:
    """The module, in a memory of its own: texts, bytes and numbers go in and come out."""

    def __init__(self) -> None:
        engine, module = _module()
        self._store = Store(engine)
        self._exports: Any = Instance(self._store, module, []).exports(self._store)

    def ask(self, job: str, *arguments: float | str | bytes) -> int:
        """Call a function that answers with a number."""
        memory, given, rooms = self._exports["memory"], list[float](), list[tuple[int, int]]()
        for argument in arguments:
            if isinstance(argument, int | float):
                given.append(argument)
                continue
            data = argument.encode() if isinstance(argument, str) else argument
            at = self._exports["room"](self._store, len(data))
            memory.write(self._store, data, at)
            given += [at, len(data)]
            if isinstance(argument, bytes):  # the module may keep a text
                rooms.append((at, len(data)))
        out = int(self._exports[job](self._store, *given))
        for room in rooms:
            self._exports["give_back"](self._store, *room)
        return out

    def call(self, job: str, *arguments: float | str | bytes) -> bytes:
        """Call a function that answers with bytes: their count, then the bytes."""
        at, memory = self.ask(job, *arguments), self._exports["memory"]
        count = int.from_bytes(memory.read(self._store, at, at + 4), "little")
        out = bytes(memory.read(self._store, at + 4, at + 4 + count))
        self._exports["give_back"](self._store, at, count + 4)
        return out


def _call(job: str, *arguments: int | str) -> bytes:
    return Carried().call(job, *arguments)
