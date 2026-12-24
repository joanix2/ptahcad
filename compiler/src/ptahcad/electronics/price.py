"""What an order costs once it is at the door (ADR-033).

This module only adds up: what the house asks is the ``prices`` table of the ``fab`` of the
board, the post, the duties and the taxes are its ``delivery``. A house without a table has no
price, and the order then gives the cost of its parts alone.

``prices``, in dollars: ``boards`` for a batch of bare boards, the name of each finish for
the same batch, ``setup`` and ``stencil`` for an order, ``joint`` for one pad soldered by the
machine, ``loading`` for each kind of part that is not always on it, ``hand`` for an order
with parts soldered by hand and ``hand joint`` for each of their pins, ``confirm`` for the
look that the client takes at the parts before they are soldered.
"""

from __future__ import annotations

import math
import re
from collections.abc import Mapping
from dataclasses import dataclass

from ptahcad.electronics import stock
from ptahcad.electronics.rules import Fab
from ptahcad.pcb.footprints import Pad
from ptahcad.pcb.make import BoardModel, PlacedChip, Settings


@dataclass(frozen=True, slots=True)
class Delivery:
    """What is added between the house and the door, in the ``money`` of the country."""

    country: str
    money: str  # its sign
    rate: float  # dollars for one of it
    carrier: str
    shipping: float  # dollars
    days: float  # at most, once the boards are made
    vat: float  # share, on everything
    duty: float = 0.0  # for each kind of goods
    handling: float = 0.0  # the same
    limit: float = math.inf  # goods worth more pay other duties, that are not known here


@dataclass(frozen=True, slots=True)
class Price:
    """The price of so many boards, their parts on; in dollars but for ``total``."""

    boards: int
    parts: float
    bare: float
    assembly: float
    shipping: float = 0.0
    customs: float = 0.0
    taxes: float = 0.0
    rate: float = 1.0  # dollars for one unit of the money of `total`
    money: str = "$"
    over: bool = False  # the goods are worth too much for the usual duties: not counted

    @property
    def factory(self) -> float:
        return self.parts + self.bare + self.assembly

    @property
    def total(self) -> float:
        return (self.factory + self.shipping + self.customs + self.taxes) / self.rate

    def to_json(self) -> dict[str, float | int | str | bool]:
        names = ("parts", "bare", "assembly", "shipping", "customs", "taxes")
        dollars = {f"{n}_dollars": round(getattr(self, n), 2) for n in names}
        total = {"total": round(self.total, 2), "money": self.money, "customs_missing": self.over}
        return {"boards": self.boards, **dollars, **total}


def delivery_of(settings: Settings) -> Delivery | None:
    """The ``delivery`` of a board, or None when it does not say where it goes."""
    if not settings:
        return None
    texts = {n: v for n, v in settings if isinstance(v, str)}
    numbers = {n: v for n, v in settings if isinstance(v, float)}
    return Delivery(
        country=texts["country"],
        money=texts["money"],
        carrier=texts["carrier"],
        rate=numbers["rate"],
        shipping=numbers["shipping"],
        days=numbers["days"],
        vat=numbers["vat"],
        duty=numbers.get("duty", 0.0),
        handling=numbers.get("handling", 0.0),
        limit=numbers.get("limit", math.inf),
    )


def joints(model: BoardModel, pads: Mapping[str, tuple[Pad, ...]]) -> tuple[int, int]:
    """Pads soldered by the machine, and pins soldered by hand: parts with no other pad."""
    machine = hand = 0
    for c in model.chips:
        own = [p for p in pads.get(c.ref, ()) if p.number]
        if not (c.assembled and c.lcsc):
            continue
        if own and all(p.through for p in own):
            hand += len(own)
        else:
            machine += len(own)
    return machine, hand


def step(chip: PlacedChip) -> float:
    """From one pin to the next, as the name of the footprint says it, mm."""
    found = re.search(r"_P([\d.]+)mm", chip.footprint)
    return float(found.group(1)) if found else math.inf


def finish(model: BoardModel, fab: Fab) -> str:
    """The cheapest finish of the pads that suits the parts with the closest pins."""
    least = min((step(c) for c in model.chips if c.assembled), default=math.inf)
    names = [name for name, most in fab.finishes if least >= most - 1e-9]
    return names[0] if names else (fab.finishes[-1][0] if fab.finishes else "")


def price(
    model: BoardModel,
    pads: Mapping[str, tuple[Pad, ...]],
    fab: Fab,
    known: stock.Stock,
    *,
    boards: int,
    delivery: Delivery | None = None,
) -> Price | None:
    """The price of an order, or None when the house gives none for such a board."""
    fees = dict(fab.prices)
    wanted = stock.wanted(model)
    sides = {c.side for chips in wanted.values() for c in chips}
    if "boards" not in fees or len(sides) > 1:
        return None
    asked = {n: fees.get(n, 0.0) for n in (*_FEES, finish(model, fab))}
    batches = math.ceil(boards / fab.batch)
    bare = batches * (asked["boards"] + asked[finish(model, fab)])
    machine, hand = joints(model, pads)
    loaded = sum(not (part := known.get(n)) or not part.basic for n in wanted)
    assembly = asked["setup"] + asked["stencil"] + asked["confirm"] + loaded * asked["loading"]
    assembly += boards * (machine * asked["joint"] + hand * asked["hand joint"])
    assembly += asked["hand"] if hand else 0.0
    parts = stock.cost(model, known, boards)
    if delivery is None:
        return Price(boards, parts, bare, assembly)
    over = (parts + bare + assembly) / delivery.rate > delivery.limit
    customs = 0.0 if over else (delivery.duty + delivery.handling) * delivery.rate
    before = parts + bare + assembly + delivery.shipping + customs
    return Price(
        boards,
        parts,
        bare,
        assembly,
        delivery.shipping,
        customs,
        delivery.vat * before,
        delivery.rate,
        delivery.money,
        over,
    )


_FEES = ("boards", "setup", "stencil", "confirm", "joint", "loading", "hand", "hand joint")
