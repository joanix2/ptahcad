"""The current that each pin of a board carries, from the simulation of its circuit (ADR-033).

The simulation gives the current of each element; an element remembers the pins it joins,
so each pin gets what its elements draw from its net, or give to it. The case looked at
is the board's ``worst`` one when the program gives it, else its ordinary operating point.
Copper and contacts must hold it; the heat, which takes minutes to come, is that of the
``lasting`` load when the program tells it apart.

An element of the board's own circuit (a battery, a motor) may name a net and not a pin:
its current then has no place on the copper. It is given to the connectors of this net,
and the report says so.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass

from ptahcad.circuit.solve import Solution, flows, operating_point
from ptahcad.pcb.electric import Circuit
from ptahcad.pcb.make import BoardModel

SMALL = 1e-3  # A, under which a current without a place is not worth a word


@dataclass(frozen=True, slots=True)
class Demand:
    pins: dict[tuple[str, str], float]  # (part, pin) -> A drawn from the net; < 0, given
    nets: dict[str, float]  # net -> A that goes through it
    volts: dict[str, float]  # net -> V
    watts: dict[str, float]  # part -> W given off
    unplaced: tuple[tuple[str, float], ...]  # nets whose current was put on their connectors
    solution: Solution | None

    def pin(self, ref: str, name: str) -> float:
        return self.pins.get((ref, name), 0.0)


NOTHING = Demand({}, {}, {}, {}, (), None)


def demand(model: BoardModel) -> Demand:
    return _demand(model, model.worst or model.circuit)


def lasting(model: BoardModel) -> Demand:
    """What the board gives for hours: the same as ``demand``, unless the program says less."""
    return _demand(model, model.lasting or model.worst or model.circuit)


def _demand(model: BoardModel, circuit: Circuit | None) -> Demand:
    if circuit is None or circuit.ground is None:
        return NOTHING
    solution = operating_point(circuit)
    pins: dict[tuple[str, str], float] = defaultdict(float)
    watts: dict[str, float] = defaultdict(float)
    loose: dict[str, float] = defaultdict(float)
    on_net = {pin: net for net, members in model.nets for pin in members}
    for (name, drawn), e in zip(flows(circuit, solution), circuit.elements, strict=True):
        if e.owner != "board":
            watts[e.owner] += solution.powers[name]
        places = e.pins or (None,) * len(e.nodes)
        for node, place, amps in zip(e.nodes, places, drawn, strict=True):
            if place is not None:
                ref, _, pin = place.partition(".")
                pins[(ref, pin)] += amps
            elif not node.startswith("board~") and "~" not in node:
                loose[node] += amps
    unplaced = _place(model, loose, pins)
    through: dict[str, float] = defaultdict(float)
    for pin_key, amps in pins.items():
        if pin_key in on_net:
            through[on_net[pin_key]] += abs(amps) / 2
    volts = {n: v for n, v in solution.voltages.items() if n in dict(model.nets)}
    return Demand(dict(pins), dict(through), volts, dict(watts), unplaced, solution)


def _place(
    model: BoardModel, loose: dict[str, float], pins: dict[tuple[str, str], float]
) -> tuple[tuple[str, float], ...]:
    """Share the currents without a place among the contacts a cable comes to."""
    chips = {c.ref: c for c in model.chips}
    out: list[tuple[str, float]] = []
    for net, members in model.nets:
        amps = loose.get(net, 0.0)
        if abs(amps) < SMALL:
            continue
        doors = [m for m in members if chips[m[0]].rating > 0 or not chips[m[0]].assembled]
        doors = doors or [m for m in members if chips[m[0]].footprint.startswith("Connector")]
        for door in doors:
            pins[door] += amps / len(doors)
        out.append((net, amps))
    return tuple(out)
