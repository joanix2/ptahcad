"""Tools of the design agent for the boards: simulate one, place it, make it ready for its
house. The user may know nothing of electronics, so every verdict comes from the compiler."""

from __future__ import annotations

import json
import time
from typing import Any

from langchain_core.tools import BaseTool, tool

from studio_api.services import ordering
from studio_api.services import program as prog

PATIENCE = 900.0  # s that an order may take, the ones before it included

PROMPT = """

Pour une carte électronique (bloc `board`) : la personne ne connaît peut-être rien à \
l'électronique. Choisis à sa place, avec les puces de `pcb.chips` (elles portent les limites \
de leur fiche technique), en partant de l'exemple demo_board. Vérifie avec simulate_board, \
place les composants avec place_board, puis termine par order_board, qui trace les pistes et \
relit tout. Corrige chaque `error` ; explique chaque `warning` en mots simples, avec ce qu'il \
change pour la personne. Ne dis jamais qu'une carte peut être commandée si order_board ne \
l'a pas dit, et rappelle que commander et payer reste son geste."""


def _said(report: dict[str, Any]) -> list[str]:
    return [
        f"{d['severity']} {d['code']}: {d['message']}"
        for d in report["diagnostics"]
        if d["severity"] != "note"
    ]


@tool
def simulate_board(source: str) -> str:
    """Simulate the circuit of each board of a program: the voltages at rest, the currents of
    the supplies, and what the scenario of the board shows. Returns the report as JSON."""
    report = prog.circuit(source)
    boards = [
        {k: v for k, v in b.items() if k not in ("transient", "netlist", "spice")}
        for b in report["boards"]
    ]
    return json.dumps({"boards": boards, "diagnostics": _said(report)}, ensure_ascii=False)


@tool
def place_board(source: str, board: str | None = None) -> str:
    """Place the components of a board automatically: short connections that cross as little
    as possible. Takes one to two minutes for a big board. Returns the score before and after,
    whether it is `better` than the positions of the program (if not, keep those), and
    `source`, the same program with the new positions written in."""
    report = prog.place(source, board)
    told_of = ("name", "legal", "better", "before", "after")
    boards = [{k: b[k] for k in told_of} for b in report["boards"]]
    told = {"boards": boards, "source": report["source"], "diagnostics": _said(report)}
    return json.dumps(told, ensure_ascii=False)


@tool
def order_board(source: str, board: str | None = None) -> str:
    """Make a board ready for its house: draw the tracks, check the copper, the datasheets, the
    parts and their stock, try its program on a simulated chip. Takes one to three minutes.
    Returns the verdict, the steps, the findings (error, warning, note) and the prices. It
    orders nothing and pays nothing."""
    job = ordering.start(source, board)
    until = time.monotonic() + PATIENCE
    while (order := ordering.status(job))["state"] not in ordering.OVER:
        if time.monotonic() > until:
            ordering.stop(job)
        time.sleep(0.5)
    if order["state"] != "done":
        return json.dumps({"error": order["error"] or "it took too long and was stopped"})
    boards = [
        {
            "board": b["board"],
            "verdict": b["verdict"],
            "steps": [s["text"] for s in b["steps"]],
            "findings": [f"{f['level']}: {f['text']}" for f in b["findings"]],
            "prices": [{k: p[k] for k in ("boards", "total", "money")} for p in b["prices"]],
        }
        for b in order["boards"]
    ]
    return json.dumps({"boards": boards, "diagnostics": _said(order)}, ensure_ascii=False)


TOOLS: list[BaseTool] = [simulate_board, place_board, order_board]
