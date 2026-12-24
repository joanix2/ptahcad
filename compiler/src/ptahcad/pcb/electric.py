"""The circuit of a board, as plain numbers, ready for a solver (ADR-025).

A board's circuit is made of the elements of its parts' models, with each pin
name replaced by the net the pin is on, and of the board's own ``circuit``
elements, which name nets directly. A pin on no net becomes a node of its own
(``U1.PA4``), and a node starting with ``~`` stays private to its part
(``BT1~cell``). Values are in SI units.

A node of the board's own elements may also be a pin, ``J2.V``: the net it is on, and
the place where the current of this element enters the board (ADR-033). Each node of
an element therefore remembers its pin, when it has one.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field

from ptahcad.diagnostics import SourceSpan

GROUND_NAMES = ("GND", "0", "VSS")


@dataclass(frozen=True, slots=True)
class Element:
    kind: str  # R, C, L, V, I, D, LDO, CHG, SW, LIM
    nodes: tuple[str, ...]
    values: tuple[float, ...]
    owner: str  # the part (U1) or "board"
    span: SourceSpan | None = field(default=None, compare=False)
    pins: tuple[str | None, ...] = ()  # the pin of each node (U1.PA4), when it is one

    @property
    def name(self) -> str:
        """A readable name: the owner, the kind and the nodes, as U3.SW(VM,MOT_A)."""
        return f"{self.owner}.{self.kind}({','.join(self.nodes)})"


@dataclass(frozen=True, slots=True)
class Circuit:
    name: str
    elements: tuple[Element, ...]
    ground: str | None  # the reference node, or None if no net is a ground
    stop: float | None = None  # transient length, s
    step: float | None = None  # transient step, s

    @property
    def nodes(self) -> tuple[str, ...]:
        seen: dict[str, None] = {}
        for e in self.elements:
            for n in e.nodes:
                seen.setdefault(n, None)
        return tuple(seen)


def part_node(ref: str, pin: str, pin_nets: dict[tuple[str, str], str]) -> str:
    """The node of a pin of part ``ref``: its net, its own node, or a private node."""
    if pin.startswith("~"):
        return f"{ref}{pin}"
    return pin_nets.get((ref, pin), f"{ref}.{pin}")


def board_node(name: str, pin_nets: Mapping[tuple[str, str], str] | None = None) -> str:
    """The node of a board element: a net, the net of a pin (``J2.V``), or a private node."""
    if name.startswith("~"):
        return f"board{name}"
    if pin_nets is not None and (pin := as_pin(name, pin_nets)) is not None:
        return pin_nets[pin]
    return name


def as_pin(name: str, pin_nets: Mapping[tuple[str, str], str]) -> tuple[str, str] | None:
    """``J2.V`` as (J2, V) when it is a connected pin of the board."""
    ref, dot, pin = name.partition(".")
    return (ref, pin) if dot and (ref, pin) in pin_nets else None


def ground_of(nodes: tuple[str, ...]) -> str | None:
    for name in GROUND_NAMES:
        if name in nodes:
            return name
    return None
