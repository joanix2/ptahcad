"""Automatic placement of the components of a board (ADR-026, ADR-033, ADR-036).

Placement is an optimisation, like the topology of a part: the variables are the
position and the quarter turn of each movable component, the hard constraints are the
outline, the holes and cut-outs and a clearance between parts on the same side. The
objective adds what makes a board hard to route:

* the length of the connections, each net being the shortest tree between its pads;
* the connections that cross: each one costs a via and a change of layer;
* the copper of the nets that carry a current (``flows``): their length times their width;
* the distance of each bypass capacitor to the supply pin that asks for it, much more
  beyond what the datasheet accepts;
* the room around each part, where its tracks and vias leave: a chip of 32 pins needs
  more of it than a resistor.

The pins of a microcontroller are variables too: a net named in the ``choices`` of the
board takes, among the pins that can do its work, the one that crosses least. A device may
be made of several parts, a module on two sockets or three registers in a chain: the net
then chooses among the pins of all of them.

The solver is simulated annealing (:mod:`ptahcad.pcb.search`): several runs at the same
time, the best one is kept.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

from ptahcad.pcb.footprints import Pad, Spacing
from ptahcad.pcb.make import BoardModel
from ptahcad.pcb.problem import Flow, Kept, Problem, Rect, Score, is_fixed
from ptahcad.pcb.ratsnest import Link
from ptahcad.pcb.search import COPPER_WEIGHT, CROSSING_WEIGHT, apply, search

CLEARANCE = 0.25  # mm between parts on one side, and to the board edge
TRIES_PER_PART = 50_000  # changes tried by a run, for each part to place
TRIES_PER_CHOICE = 10_000  # and for each net whose pin is free
STARTS = 4  # runs, on as many processors; the best one is kept
MISPLACED = 1e3  # mm of wire that a part without a place is worth


@dataclass(frozen=True, slots=True)
class Move:
    ref: str
    side: str
    fixed: bool
    before: tuple[float, float, float]  # x, y in mm, rotation in degrees
    after: tuple[float, float, float]
    before_rect: Rect | None
    after_rect: Rect | None


@dataclass(frozen=True, slots=True)
class PinChoice:
    """The pin given to a net, among those of a chip that can do its work."""

    net: str
    ref: str
    before: str
    after: str
    function: str

    def to_json(self) -> dict[str, str]:
        return {
            "net": self.net,
            "ref": self.ref,
            "before": self.before,
            "after": self.after,
            "function": self.function,
        }


@dataclass(frozen=True, slots=True)
class Placement:
    board: str
    moves: tuple[Move, ...]
    before: Score
    after: Score
    nets: tuple[tuple[str, tuple[str, ...]], ...]  # net, refs on it
    links_before: tuple[Link, ...] = ()  # the connections drawn, pad to pad
    links_after: tuple[Link, ...] = ()
    pins: tuple[PinChoice, ...] = ()

    @property
    def legal(self) -> bool:
        return self.after.overlaps == 0 and self.after.outside == 0

    @property
    def better(self) -> bool:
        """Whether the search has found better than the positions of the program."""
        return _cost(self.after) < _cost(self.before)


def place(
    model: BoardModel,
    *,
    clearance: float = CLEARANCE,
    tries: int | None = None,
    seed: int = 1,
    pads: Mapping[str, tuple[Pad, ...]] | None = None,
    kept: Kept = (),
    flows: tuple[Flow, ...] = (),
    spacing: Spacing = (),
    starts: int = STARTS,
    heat: float = 1.0,
    effort: float = 1.0,
) -> Placement:
    """Place the movable components of a board: short connections that cross as little as
    possible, no overlap. ``pads``: the placed pads of the parts, by designator; ``kept``:
    places to leave free on a side, for what is printed there; ``flows``: the nets that carry
    a current; ``spacing``: what the machines of the house ask between two kinds of parts, when
    it is more than the ``clearance``. The result depends on the seed only: ``starts`` runs, the
    best one. Another seed makes other runs. ``heat``: 1 forgets the positions of the program,
    0.1 improves them without leaving their arrangement; ``effort``: how many times the usual
    number of tries, 0 to judge the board as it is."""
    known = dict(pads or {})

    def board() -> Problem:
        return Problem(
            model, clearance, known, farads(model), kept=kept, flows=flows, spacing=spacing
        )

    first = board()
    if effort <= 0:
        return _placement(first, first, first.score())
    if tries is None:
        movable = sum(1 for c in model.chips if not is_fixed(c))
        usual = TRIES_PER_PART * movable + TRIES_PER_CHOICE * len(first.options)
        tries = round(usual * effort)
    seeds = range((seed - 1) * starts + 1, seed * starts + 1)
    found = []
    for answer in search(first, tries, seeds, heat):
        problem = board()
        apply(problem, answer)
        found.append((problem, problem.score()))
    best, after = min(found, key=lambda run: _cost(run[1]))
    return _placement(first, best, after)


def _cost(s: Score) -> float:
    wires = s.wire_mm + CROSSING_WEIGHT * s.crossings + COPPER_WEIGHT * s.copper_mm2
    return wires + MISPLACED * (s.overlaps + s.outside)


def _placement(first: Problem, best: Problem, after: Score) -> Placement:
    """What changed between the board of the program and the best one."""
    model = first.model
    old = {p.ref: p for p in first.parts}
    new = {p.ref: p for p in best.parts}
    moves = []
    for c in model.chips:
        here = (c.x, c.y, c.rotation)
        if c.ref not in new:
            moves.append(Move(c.ref, c.side, True, here, here, None, None))
            continue
        p = new[c.ref]
        x, y, r = p.origin()
        there = (round(x, 4), round(y, 4), round(r, 4))
        moves.append(Move(c.ref, c.side, p.fixed, here, there, old[c.ref].rect(), p.rect()))
    return Placement(
        model.name,
        tuple(moves),
        first.score(),
        after,
        tuple((name, tuple(sorted({ref for ref, _ in pins}))) for name, pins in model.nets),
        tuple(first.links()),
        tuple(best.links()),
        tuple(
            PinChoice(best.names[n], best.parts[o.part].ref, best.first[n].pin, o.pin, o.function)
            for n, o in best.given.items()
        ),
    )


def farads(model: BoardModel) -> dict[str, float]:
    """The capacitance of each capacitor whose model says it."""
    circuit = model.circuit or model.worst
    out: dict[str, float] = {}
    for e in circuit.elements if circuit is not None else ():
        if e.kind == "C":
            out[e.owner] = out.get(e.owner, 0.0) + e.values[0]
    return out
