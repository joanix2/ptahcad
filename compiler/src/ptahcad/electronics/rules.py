"""The rules a board follows: those of its house, and how strict its review is (ADR-033).

Both are records of the program (``fab = fab.jlcpcb(4)``, ``review = review.careful()``),
so nothing about a house or a taste is written here. The defaults are neutral: a review
that uses the whole of each limit, no board house.
"""

from __future__ import annotations

import math
from dataclasses import MISSING, dataclass, field, fields

from ptahcad.pcb.footprints import Spacing
from ptahcad.pcb.make import BoardModel, Settings, Table

MM = 1000.0
MIL2 = (0.0254) ** 2  # mm² in a square mil
SIGMA = 5.8e4  # S/mm, copper at 20 °C
HOTTER = 1.2  # copper resists 20 % more at 70 °C


class RuleError(Exception):
    """The program does not give a rule that the chain needs."""


@dataclass(frozen=True, slots=True)
class Fab:
    """What the house can make, lengths in mm."""

    house: str
    track: float
    gap: float
    via: float
    drill: float
    rim: float
    outer: float
    inner: float
    wall: float
    least_track: float
    least_gap: float
    least_via: float
    thinnest_drill: float
    ring: float
    least_rim: float
    hole_gap: float
    hole_copper: float
    smallest: float
    largest: float
    mask: float
    one_side: float  # smallest board assembled on one side
    two_sides: float  # the same on both sides
    thinnest: float  # board assembled by the ordinary service
    thickest: float
    turns: Table = ()  # turn of its drawing of a footprint against KiCad's, degrees
    # What follows never changes the drawing of a board: out of `repr`, by which a drawing
    # knows that it is still the one of its demand.
    spacing: Spacing = field(default=(), repr=False)  # what its machines ask between two parts
    finishes: Table = field(default=(), repr=False)  # cheapest first: least step of pins, mm
    prices: Table = field(default=(), repr=False)  # dollars: see ptahcad.electronics.price
    batch: float = field(default=1.0, repr=False)  # bare boards made at least
    fewest: float = field(default=1.0, repr=False)  # boards assembled at least
    usual_drill: float = field(default=0.0, repr=False)  # a thinner hole costs more
    usual_holes: float = field(default=math.inf, repr=False)  # per m²: more of them cost more


@dataclass(frozen=True, slots=True)
class Review:
    """Margins and limits of the review; temperatures in °C."""

    volts: float = 1.0
    amps: float = 1.0
    watts: float = 1.0
    ambient: float = 25.0
    warm: float = 105.0
    hot: float = 105.0
    rise: float = 20.0
    drop: float = float("inf")  # share of the voltage of a net
    air: float = 8.0  # W/(m² K)


def fab_of(model: BoardModel) -> Fab:
    given = dict(model.fab)
    wanted = [f.name for f in fields(Fab) if f.default is MISSING]
    lacking = [n for n in wanted if n not in given]
    if lacking:
        raise RuleError(
            f"board '{model.name}' does not say what its house can make: "
            + ("fab = fab.jlcpcb(4)" if not given else "missing " + ", ".join(lacking))
        )
    numbers = {n: _number(given[n]) * MM for n in wanted if n != "house"}
    counts = {n: _number(given[n]) for n in ("batch", "fewest", "usual_holes") if n in given}
    return Fab(
        house=str(given["house"]),
        **numbers,
        turns=tuple((k, math.degrees(v)) for k, v in _table(given, "turns")),
        spacing=tuple(_two(k, v * MM) for k, v in _table(given, "spacing")),
        finishes=tuple((k, v * MM) for k, v in _table(given, "finishes")),
        prices=_table(given, "prices"),
        usual_drill=_number(given.get("usual_drill", 0.0)) * MM,
        **counts,
    )


def _two(names: str, room: float) -> tuple[str, str, float]:
    one, between, other = names.partition(" & ")
    if not between:
        raise RuleError(f"a line of spacing names two parts, 'one & other', not {names!r}")
    return one, other, room


def _table(given: dict[str, float | str | Table], name: str) -> Table:
    value = given.get(name, ())
    return value if isinstance(value, tuple) else ()


def _number(value: float | str | Table) -> float:
    if isinstance(value, str | tuple):
        raise RuleError(f"a rule must be a quantity, not {value!r}")
    return value


def review_of(settings: Settings) -> Review:
    known = {f.name for f in fields(Review)}
    given = {n: _number(v) for n, v in settings if n in known}
    return Review(**given)


def width_for(current: float, copper: float, rise: float, inside: bool = False) -> float:
    """Track width in mm that carries a steady current (A) with a given heating (IPC-2221).

    ``copper`` is the thickness in mm. The formula gives the section in square mils."""
    if current <= 0:
        return 0.0
    k = 0.024 if inside else 0.048
    section = (current / (k * rise**0.44)) ** (1 / 0.725) * MIL2
    return float(section / copper)


def width_for_drop(current: float, length: float, copper: float, drop: float) -> float:
    """Track width in mm that loses ``drop`` volts over ``length`` mm at this current (A)."""
    if current <= 0 or not math.isfinite(drop) or drop <= 0:
        return 0.0
    return HOTTER / SIGMA * length * current / (copper * drop)


def current_for(width: float, copper: float, rise: float, inside: bool = False) -> float:
    """The steady current (A) that a track of this width carries: the same formula."""
    k = 0.024 if inside else 0.048
    return float(k * rise**0.44 * (max(width, 0.0) * copper / MIL2) ** 0.725)


def via_current(drill: float, wall: float, rise: float) -> float:
    """What one via carries: its barrel is a track as wide as its circumference."""
    return current_for(3.14159265 * (drill + wall), wall, rise)


@dataclass(frozen=True, slots=True)
class Layers:
    """What each copper layer is for."""

    copper: tuple[str, ...]  # every copper layer, from the top
    ground: tuple[str, ...]  # full planes of the ground, no track on them
    power: tuple[str, ...]  # inside layers kept for the supplies
    shared: tuple[str, ...] = ()  # planes of the ground that a track may cut when it must

    @property
    def signal(self) -> tuple[str, ...]:
        return tuple(n for n in self.copper if n not in self.ground and n not in self.power)


def layers_of(count: int) -> Layers:
    """The usual stack: the ground just under the parts, the supplies next to it. A board of
    two layers gives its back to the ground, and tracks go there only to cross another."""
    inner = tuple(f"In{i}.Cu" for i in range(1, count - 1))
    copper = ("F.Cu", *inner, *(("B.Cu",) if count > 1 else ()))
    if count == 4:
        return Layers(copper, ("In1.Cu",), ("In2.Cu",))
    if count >= 6:
        return Layers(copper, ("In1.Cu", inner[-1]), (inner[1],))
    return Layers(copper, (), (), copper[1:])
