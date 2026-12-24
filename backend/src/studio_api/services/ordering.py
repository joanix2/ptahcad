"""The boards of a program made ready for their house (`ptahcad order`), in the background.

An order draws the tracks, checks the copper, reads the stock and tries the program of the
chip. It takes one to three minutes and starts programs of its own (KiCad, Freerouting), so it
runs in another process: the studio keeps answering, and an order that is stopped stops at once.
``start`` gives the number of the order, that the browser asks about. The files of the last
orders stay on the disk, each in its own folder.
"""

from __future__ import annotations

import atexit
import contextlib
import io
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import uuid
import zipfile
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

PROGRAM, REPORT = "studio.ptah", "report.json"
KEPT = 4  # orders whose files stay
OVER = ("done", "failed", "stopped")
SAID = re.compile(r"^(\w+): (\w+)…$")  # "arm: copper…", as the command says it
COMMAND = (sys.executable, "-m", "ptahcad.cli", "order", PROGRAM, "--lang", "fr", "--json")

_POOL = ThreadPoolExecutor(max_workers=1, thread_name_prefix="order")  # one uses every core
_LOCK = threading.Lock()


@dataclass
class Order:
    id: str
    folder: Path
    board: str | None = None  # the only one asked for
    state: str = "queued"  # queued, running, done, failed, stopped
    said: list[tuple[str, str]] = field(default_factory=list)  # board, step
    report: dict[str, Any] | None = None
    error: str = ""
    began: float = field(default_factory=time.monotonic)
    ended: float | None = None
    process: subprocess.Popen[str] | None = None

    def snapshot(self) -> dict[str, Any]:
        report = self.report or {}
        # Where the files are on this computer is nobody's business: they are asked by name.
        boards = [{k: v for k, v in b.items() if k != "folder"} for b in report.get("boards", [])]
        return {
            "id": self.id,
            "state": self.state,
            "said": [{"board": b, "step": s} for b, s in self.said],
            "seconds": (self.ended or time.monotonic()) - self.began,
            "ok": report.get("ok", False),
            "boards": boards,
            "diagnostics": report.get("diagnostics", []),
            "error": self.error,
        }


_ORDERS: dict[str, Order] = {}


def _run(order: Order) -> None:
    try:
        _make(order)
    except OSError as exc:  # a full disk, a program that is not there any more
        with _LOCK:
            order.state, order.error, order.ended = "failed", str(exc), time.monotonic()


def _make(order: Order) -> None:
    only = ("--board", order.board) if order.board else ()
    with _LOCK:
        if order.state == "stopped":
            return
        with (order.folder / REPORT).open("w", encoding="utf-8") as report:
            process = subprocess.Popen(
                [*COMMAND, *only],
                cwd=order.folder,
                stdout=report,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                env={**os.environ, "PYTHONUTF8": "1"},
                start_new_session=True,  # what it starts (Java, KiCad) stops with it
            )
        order.process, order.state = process, "running"
    told = []
    for line in process.stderr or ():
        if found := SAID.match(line.strip()):
            order.said.append((found[1], found[2]))
        else:
            told.append(line)
    process.wait()
    with _LOCK:
        order.ended = time.monotonic()
        if order.state == "stopped":
            return
        try:
            order.report = json.loads((order.folder / REPORT).read_text(encoding="utf-8"))
            order.state = "done"
        except ValueError:
            order.state = "failed"
            order.error = "".join(told).strip()[-2000:] or f"code {process.returncode}"


def start(source: str, board: str | None = None) -> str:
    """Puts an order in the queue; its number."""
    folder = Path(tempfile.mkdtemp(prefix="ptahcad-order-"))
    (folder / PROGRAM).write_text(source, encoding="utf-8")
    order = Order(uuid.uuid4().hex, folder, board)
    with _LOCK:
        _ORDERS[order.id] = order
        old = [o for o in _ORDERS.values() if o.state in OVER]
        for one in old[: max(len(_ORDERS) - KEPT, 0)]:
            _forget(one)
    _POOL.submit(_run, order)
    return order.id


def _forget(order: Order) -> None:
    _ORDERS.pop(order.id, None)
    shutil.rmtree(order.folder, ignore_errors=True)


def status(order: str) -> dict[str, Any]:
    return _ORDERS[order].snapshot()


def stop(order: str) -> None:
    """Stops an order, with the programs that it has started."""
    with _LOCK:
        one = _ORDERS[order]
        if one.state in OVER:
            return
        one.state = "stopped"
        one.ended = time.monotonic()
        if one.process and one.process.poll() is None:
            with contextlib.suppress(ProcessLookupError):
                os.killpg(one.process.pid, signal.SIGTERM)


def _made(order: str, board: str) -> tuple[Path, dict[str, str]]:
    """The folder of a board and its files, by what they are."""
    one = _ORDERS[order]
    for made in (one.report or {}).get("boards", []):
        if made["board"] == board:
            return one.folder / made["folder"], made["files"]
    raise KeyError(board)


def path(order: str, board: str, kind: str) -> Path:
    """One file of a board: ``gerbers``, ``view``, ``F.Cu``…, as its report names them."""
    folder, files = _made(order, board)
    return folder / files[kind]


def archive(order: str, board: str) -> bytes:
    """The whole folder of a board, without the drafts."""
    folder, files = _made(order, board)
    names = {*files.values(), "report.json"}
    names |= {str(Path(n).with_suffix(".kicad_pro")) for n in names if n.endswith(".kicad_pcb")}
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as made:
        for name in sorted(names):
            if (folder / name).is_file():
                made.write(folder / name, f"{board}/{name}")
    return out.getvalue()


@atexit.register
def _leave() -> None:
    for one in list(_ORDERS.values()):
        with contextlib.suppress(Exception):
            stop(one.id)
        shutil.rmtree(one.folder, ignore_errors=True)
