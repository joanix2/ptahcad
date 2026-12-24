"""A board to talk to from the studio: a virtual one, its very program on a simulated chip, or
the one that is plugged into the computer of the server.

The browser asks about it several times a second. When it stops asking, the page is closed or
the network is cut: the board is left, and its servos with it.
"""

from __future__ import annotations

import threading
import time
import uuid
from dataclasses import asdict, dataclass, field
from typing import Any

from ptahcad import api
from ptahcad.electronics.ptahcad_board import OFTEN, Board, BoardError, often
from ptahcad.electronics.virtual import Virtual

from studio_api.services.program import FILENAME

ALONE = 10.0  # s without a question, and the board is left
MOST = 2  # boards at once: a virtual one takes half a core


class TalkError(Exception):
    """Why there is no board to talk to, for the user."""


def _module(address: int) -> dict[str, Any]:
    """The number of a device on two wires, and what often has it."""
    return {"address": address, "often": often(address, "fr")}


@dataclass
class Talk:
    board: Board
    virtual: Virtual | None
    asked: float = field(default_factory=time.monotonic)
    found: dict[str, list[dict[str, Any]]] = field(default_factory=dict)  # by plug, once sought

    def seek(self, plug: str) -> None:
        """Finds the devices on two wires that answer on a plug."""
        self.found[plug] = [_module(address) for address in self.board.plug(plug).scan()]

    def about(self) -> dict[str, Any]:
        """What is wired to the board, which does not change."""
        a = self.board.about
        return {
            "name": a.name,
            "virtual": self.virtual is not None,
            "servos": [asdict(s) for s in a.servos],
            "groups": list(a.groups),
            "measures": [{"name": n, "unit": u} for n, u in a.measures],
            "inputs": list(a.inputs),
            "faults": list(a.wrongs),
            "limits": {n: asdict(limit) for n, limit in a.limits.items()},
            "switches": list(a.switches),
            "plugs": list(a.plugs),
            "modules": [_module(places[0]) for places in OFTEN] if self.virtual else [],
            "moves": a.moves,
        }

    def now(self) -> dict[str, Any]:
        """What it says of itself and, for a virtual one, what its pins do."""
        s = self.board.state
        return {
            "seconds": s.seconds,
            "wrong": list(s.wrong),
            "now_wrong": list(s.now_wrong),
            "groups": s.groups,
            "switches": s.switches,
            "inputs": s.inputs,
            "measures": s.measures,
            "motion": asdict(s.motion) if s.motion else None,
            "servos": {n: {"on": t.on, "angle": t.angle} for n, t in s.servos.items()},
            "found": self.found,
            "pins": self.virtual.look() if self.virtual else None,
        }


_TALKS: dict[str, Talk] = {}
_LOCK = threading.Lock()


def ports() -> list[str]:
    """Where a real board is plugged in."""
    return Board.ports()


def start(source: str, board: str | None = None, port: str | None = None) -> dict[str, Any]:
    """Switches a virtual board on, or finds the real one at this port."""
    with _LOCK:
        if len(_TALKS) >= MOST:
            raise TalkError("Trop de cartes ouvertes à la fois : fermez-en une.")
    virtual = None
    if port is None:
        virtual, diagnostics = api.virtual_board(api.check_source(source, FILENAME), board)
        if virtual is None:
            raise TalkError(" ".join(d.message for d in diagnostics if d.severity == "error"))
    elif port not in ports():
        raise TalkError(f"Aucune carte PtahCAD sur {port}.")
    try:
        talk = Talk(Board(virtual) if virtual else Board.find(port), virtual)
    except BoardError as exc:
        raise TalkError(str(exc)) from exc
    name = uuid.uuid4().hex
    with _LOCK:
        _TALKS[name] = talk
    threading.Thread(target=_watch, args=(name,), name="talk", daemon=True).start()
    return {"id": name, "about": talk.about(), "now": talk.now()}


def _watch(name: str) -> None:
    """Leaves the board once nobody asks about it any more."""
    while (talk := _TALKS.get(name)) and time.monotonic() - talk.asked < ALONE:
        time.sleep(1)
    stop(name)


def stop(name: str) -> None:
    with _LOCK:
        talk = _TALKS.pop(name, None)
    if talk:
        talk.board.close()


def _asked(name: str) -> Talk:
    talk = _TALKS[name]
    talk.asked = time.monotonic()
    return talk


def now(name: str) -> dict[str, Any]:
    talk = _asked(name)
    try:
        return talk.now()
    except BoardError as exc:
        raise TalkError(str(exc)) from exc


def act(name: str, what: dict[str, Any]) -> dict[str, Any]:
    """Does one thing with the board, then says how it is."""
    talk = _asked(name)
    board, virtual = talk.board, talk.virtual
    try:
        match what:
            case {"aim": dict(goals), **rest}:
                board.aim(goals, float(rest.get("seconds", 0)))
            case {"release": True}:
                board.release()
            case {"clear": True}:
                board.clear()
            case {"switch": str(output), "on": bool(on)}:
                board.switch(output, on)
            case {"seek": str(plug)}:
                talk.seek(plug)
            case {"attach": str(plug), "address": int(address)} if virtual:
                virtual.attach(plug, address)
                talk.seek(plug)
            case {"touch": str(thing), "value": float() | int() as value} if virtual:
                virtual.touch(thing, value)
            case {"feel": [turning, acceleration]} if virtual:
                virtual.feel(tuple(turning), tuple(acceleration))
            case _:
                raise TalkError("Ce n'est pas quelque chose que la carte sait faire.")
        return talk.now()
    except KeyError as exc:
        raise TalkError(f"Rien ne s'appelle {exc} sur cette carte.") from exc
    except ValueError as exc:
        raise TalkError(f"La carte ne comprend pas cette valeur : {exc}.") from exc
    except BoardError as exc:
        raise TalkError(str(exc)) from exc
