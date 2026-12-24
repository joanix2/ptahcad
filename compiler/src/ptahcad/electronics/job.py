"""A board to make: its model, the rules of its house, its review, what its circuit asks."""

from __future__ import annotations

import math
from dataclasses import dataclass

from ptahcad.electronics.demand import Demand, demand, lasting
from ptahcad.electronics.rules import Fab, Layers, Review, fab_of, layers_of, review_of
from ptahcad.pcb.electric import ground_of
from ptahcad.pcb.make import BoardModel

SUPPLY = 1.0  # V, under which a net is not a supply
CARRIES = 10e-3  # A, under which it feeds nothing: a light, a divider


@dataclass(frozen=True, slots=True)
class Job:
    model: BoardModel
    fab: Fab
    review: Review
    demand: Demand  # in the hardest steady case: copper, contacts, limits of the parts
    lasting: Demand  # under the load it bears for hours: its heat

    @property
    def layers(self) -> Layers:
        return layers_of(self.model.layers)

    def drop(self, net: str) -> float:
        """The voltage (V) that the copper of a net may lose: a share of its own, and for the
        ground, or any net near it, of the weakest supply of the board."""
        volts, amps = self.demand.volts, self.demand.nets
        supplies = [v for n, v in volts.items() if v > SUPPLY and amps.get(n, 0.0) > CARRIES]
        own = abs(volts.get(net, 0.0))
        return self.review.drop * (own if own > SUPPLY else min(supplies, default=math.inf))

    @property
    def ground(self) -> str | None:
        return ground_of(tuple(n for n, _ in self.model.nets))


def job_of(model: BoardModel) -> Job:
    """Everything the chain needs about a board; raises RuleError when a rule lacks."""
    hard = demand(model)
    long = lasting(model) if model.lasting else hard
    return Job(model, fab_of(model), review_of(model.review), hard, long)
