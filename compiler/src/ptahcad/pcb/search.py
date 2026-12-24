"""The search for the best placement of a board (ADR-036).

It is simulated annealing, written in Rust (``placer/`` at the root of the repository)
because it takes millions of small changes to order a crowded board. It runs here as
WebAssembly: the same result on every computer, and nothing to build at home. A board goes
in as a list of numbers, the places of its parts and the pins of its nets come out.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Iterable, Sequence
from concurrent.futures import ThreadPoolExecutor
from functools import cache
from importlib import resources
from typing import Any

import numpy as np
from wasmtime import Engine, Instance, Module, Store

from ptahcad.pcb.problem import BOTH, GRID, Array, Option, Problem

OVERLAP_WEIGHT = 40.0  # per mm² of overlap at the start; much more by the end
OUTSIDE_WEIGHT = 80.0  # per mm outside the outline, more and more too
CROSSING_WEIGHT = 4.0  # mm of wire that one crossing is worth: two vias and their detour
NEAR_WEIGHT = 3.0  # per mm between a supply pin and its capacitor
FAR_WEIGHT = 100.0  # per mm beyond the distance that is accepted between two pins
COPPER_WEIGHT = 3.0  # mm of wire that 1 mm² of copper under a current is worth
ROOM_WEIGHT = 6.0  # per mm² of room taken from the tracks and vias that leave a part
PLANE_WEIGHT = 0.1  # per mm of a supply or ground
EXCHANGES = 0.1  # part of the tries that change a pin, when the board leaves some free
MATCHES = 500  # tries between two times that all the free pins are given again at once
SWAPS, GROUPS, TURNS, JUMPS = 0.2, 0.05, 0.15, 0.1  # kinds of tries, the others are small moves
HOT, COLD = 50.0, 0.4  # temperatures of the annealing, mm: any arrangement, then none but one
FAR, NEAR = 0.3, 0.01  # small moves at the start and at the end, over the size of the board
SIDES = {"top": 0.0, "bottom": 1.0, BOTH: 2.0}
NONE, KEPT = -1, -1  # no work with a name of its own; the pin of the program stays
ANYWHERE = 1e9  # mm, for a capacitor that no datasheet asks for


def search(problem: Problem, tries: int, seeds: Sequence[int], heat: float = 1.0) -> list[Array]:
    """One run for each seed, at the same time: the answers for :func:`apply`."""
    runs = [numbers(problem, tries, seed, heat) for seed in seeds]
    with ThreadPoolExecutor(len(runs)) as pool:
        return list(pool.map(lambda run: _call("run_place", run), runs))


def apply(problem: Problem, answer: Array) -> None:
    """Put the parts where a run left them, and give the pins it chose."""
    places = answer[: 3 * len(problem.parts)].reshape(-1, 3).tolist()
    for part, (x, y, turns) in zip(problem.parts, places, strict=True):
        part.cx, part.cy, part.turns = x, y, int(turns)
    chosen = answer[3 * len(problem.parts) :].astype(int).tolist()
    for (n, options), k in zip(problem.options.items(), chosen, strict=True):
        if k != KEPT:
            problem.give(n, options[k])


def terms(problem: Problem) -> tuple[float, float, float, float]:
    """What the board costs as it is: mm of connections, crossings, mm² of copper under the
    currents, and all that its parts cost by themselves."""
    wire, crossings, copper, bodies = _call("run_cost", numbers(problem, 0, 1)).tolist()
    return wire, crossings, copper, bodies


@cache
def _module() -> tuple[Engine, Module]:
    engine = Engine()
    binary = resources.files("ptahcad.pcb").joinpath("placer.wasm").read_bytes()
    return engine, Module(engine, binary)


def _call(job: str, data: Array) -> Array:
    """Run a function of the module on these numbers, in a memory of its own."""
    engine, module = _module()
    store = Store(engine)
    found: Any = Instance(store, module, []).exports(store)
    at = found["room"](store, len(data))
    memory = found["memory"]
    memory.write(store, data.tobytes(), at)
    out = found[job](store, at, len(data))
    count = int(np.frombuffer(memory.read(store, out, out + 8))[0])
    return np.frombuffer(memory.read(store, out + 8, out + 8 + 8 * count)).copy()


def numbers(problem: Problem, tries: int, seed: int, heat: float = 1.0) -> Array:
    """A board as the module reads it: the rules, then lists, each after its length."""
    p = problem
    out: list[float] = [p.clearance]
    out += [OVERLAP_WEIGHT, OUTSIDE_WEIGHT, CROSSING_WEIGHT, NEAR_WEIGHT, FAR_WEIGHT]
    out += [COPPER_WEIGHT, ROOM_WEIGHT, PLANE_WEIGHT, GRID, EXCHANGES, MATCHES]
    out += [SWAPS, GROUPS, TURNS, JUMPS]
    out += [COLD * (HOT / COLD) ** heat, COLD, FAR * heat, NEAR, tries, seed]

    def several[T](items: Iterable[T], row: Callable[[T], Iterable[float]]) -> list[float]:
        rows = [row(item) for item in items]
        return [len(rows), *(v for r in rows for v in r)]

    def pair(p: tuple[float, float]) -> Iterable[float]:
        return p

    out += several(p.gaps, lambda row: several(row, lambda gap: (gap,)))
    out += several(p.model.outline, pair)
    out += several(
        p.parts,
        lambda q: [
            *(q.fixed, SIDES[q.side], q.kind, q.cx, q.cy, q.turns, q.w, q.h, q.ox, q.oy, q.room),
            *(q.drilled is not None, *(q.drilled or ())),
            *several(q.pads, pair),
        ],
    )
    out += several(p.obstacles, lambda o: (SIDES[o[0]], o[1], *o[2]))
    out += several(p.terminals, lambda net: several(net, pair))
    out += several(p.planes, lambda parts: several(parts, lambda i: (i,)))

    works: dict[tuple[int, str], int] = {}

    def work(o: Option) -> int:
        named = p.work(o)
        return NONE if named is None else works.setdefault(named, len(works))

    choices = several(
        p.options.items(),
        lambda choice: [
            *(choice[0], p.given[choice[0]].part, p.given[choice[0]].pad),
            work(p.given[choice[0]]),
            *several(choice[1], lambda o: (o.part, o.pad, work(o))),
        ],
    )
    out += several(works, lambda named: (p.taken[named],))
    out += choices
    out += several((pad for pad, net in p.holder.items() if net < 0), pair)
    out += several(
        p.pairs,
        lambda k: (k.part, k.pad, k.other, k.end, k.most if k.most < math.inf else ANYWHERE),
    )
    out += several(p.flows, lambda flow: [flow[0], *several(flow[1], pair)])
    return np.array(out, dtype=np.float64)
