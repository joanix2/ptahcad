"""Cables of an assembly: is everything that needs electricity wired, and rightly? (ADR-028)

A purchased component says what it plugs into with ``interface bus = pcb.plug(...)``, and
the assembly says where its cables go::

    cable left_leg = [board.J2, hip.bus, knee.bus, ankle.bus]

The ends are, in the order of the wire, connectors of a board or plugs of instances. Nothing
is left to the eye: a plug on no cable is an error, and so are a plug on two cables, contacts
that do not face each other, a connector that carries less than its cable draws, and a motor
that drives a joint without a plug.
"""

from __future__ import annotations

import difflib
from collections.abc import Callable, Collection, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from fractions import Fraction

from ptahcad import diagnostics as diag
from ptahcad.diagnostics import Diagnostic, Related, SourceSpan
from ptahcad.semantic.typed import (
    TAssembly,
    TBoard,
    TBoardPart,
    TCable,
    TCableEnd,
    TExpr,
    TPart,
    TPlug,
)
from ptahcad.syntax import ast

Report = Callable[[Diagnostic], None]
NOT_USED = "NC"  # pins named NC, NC_...: left free on purpose


def read_cable(item: ast.Cable, report: Report) -> TCable | None:
    """``[board.J2, hip.bus, ...]``: the names only, looked up later by ``check``."""
    nodes = item.value.items if isinstance(item.value, ast.ListExpr) else ()
    ends = [
        TCableEnd(e.base.name, e.name, e.span)
        for e in nodes
        if isinstance(e, ast.Member) and isinstance(e.base, ast.Name)
    ]
    if len(ends) < 2 or len(ends) != len(nodes):
        report(
            diag.error(
                "E_CABLE_BAD_VALUE",
                f"cable '{item.name}' must be a list of two plugs or more, in order",
                item.value.span,
                hint=f"cable {item.name} = [board.J1, instance.plug, ...]",
            )
        )
        return None
    return TCable(item.name, tuple(ends), item.span)


@dataclass(frozen=True, slots=True)
class Socket:
    """One end of a cable once found: a plug of an instance or a connector of a board."""

    end: TCableEnd
    contacts: tuple[str, ...]
    plug: TPlug | None = None
    part: TBoardPart | None = None

    @property
    def name(self) -> str:
        return f"{self.end.base}.{self.end.plug}"


def contacts_of(part: TBoardPart) -> tuple[str, ...]:
    return tuple(name for name, _ in part.pins if name.split("_")[0] != NOT_USED)


def sockets(
    cable: TCable, plugs: Mapping[str, Mapping[str, TPlug]], boards: Mapping[str, TBoard]
) -> Iterator[Socket]:
    """The ends of a cable that exist."""
    for end in cable.ends:
        plug = plugs.get(end.base, {}).get(end.plug)
        if plug is not None:
            yield Socket(end, plug.contacts, plug=plug)
        elif end.base in boards:
            for part in boards[end.base].parts:
                if part.ref == end.plug:
                    yield Socket(end, contacts_of(part), part=part)


def plugs_of(assembly: TAssembly, parts: Mapping[str, TPart]) -> dict[str, dict[str, TPlug]]:
    return {i.name: {p.name: p for p in parts[i.part].plugs} for i in assembly.instances}


def check(
    assembly: TAssembly,
    parts: Mapping[str, TPart],
    boards: Sequence[TBoard],
    board_names: Collection[str],
    *,
    report: Report,
    fold: Callable[[TExpr], object],
) -> None:
    plugs = plugs_of(assembly, parts)
    by_name = {b.symbol.name: b for b in boards}
    used: dict[tuple[str, str], SourceSpan] = {}
    for cable in assembly.cables:
        _known(cable, plugs, by_name, board_names, report)
        ends = list(sockets(cable, plugs, by_name))
        for socket in ends:
            key = (socket.end.base, socket.end.plug)
            if key in used:
                report(
                    diag.error(
                        "E_CABLE_TWICE",
                        f"{socket.name} is already on a cable",
                        socket.end.span,
                        related=(Related("first cable", used[key]),),
                    )
                )
            used.setdefault(key, socket.end.span)
        if len(ends) == len(cable.ends):
            _joined(cable, ends, by_name, report)
            _current(cable, ends, report, fold)
    _motors(assembly, parts, boards, report)
    _complete(assembly, plugs, by_name, used, report)


def _motors(
    assembly: TAssembly, parts: Mapping[str, TPart], boards: Sequence[TBoard], report: Report
) -> None:
    """Whatever turns a joint needs electricity: a component with an ``output`` and no plug is
    a motor that the checks below cannot see."""
    outputs = {
        (i.name, f.name) for i in assembly.instances for f in parts[i.part].interfaces
        if f.kind == "output"
    }  # fmt: skip
    turning = {
        r.instance: j.name
        for j in assembly.joints
        for r in (j.parent, j.child)
        if j.kind != "fixed" and (r.instance, r.interface) in outputs
    }
    silent = [i for i in assembly.instances if i.name in turning and not parts[i.part].plugs]
    if not silent:
        return
    count = f"{len(silent)} of the {len(turning)} motors of assembly '{assembly.symbol.name}'"
    names = ", ".join(f"{i.name} ({turning[i.name]})" for i in silent)
    hint = 'interface bus = pcb.plug(["GND", "V", "DATA"], chained = true) in their component'
    if assembly.cables:
        report(
            diag.error(
                "E_PLUG_MISSING", f"{count} have no plug: {names}", silent[0].span, hint=hint
            )
        )
    elif boards:
        report(
            diag.warning(
                "W_WIRING_MISSING",
                f"{count} are not wired to a board, and nothing checks it: {names}",
                silent[0].span,
                hint=hint + ", then a cable in the assembly",
            )
        )


def _known(
    cable: TCable,
    plugs: Mapping[str, Mapping[str, TPlug]],
    boards: Mapping[str, TBoard],
    board_names: Collection[str],
    report: Report,
) -> None:
    for end in cable.ends:
        if end.base in plugs:
            names: Iterable[str] = plugs[end.base]
            what = f"'{end.base}' has no plug '{end.plug}'"
        elif end.base in boards:
            names = [p.ref for p in boards[end.base].parts]
            what = f"board '{end.base}' has no part '{end.plug}'"
        elif end.base in board_names:
            continue  # the board itself has errors, already reported
        else:
            report(
                diag.error(
                    "E_CABLE_UNKNOWN_END",
                    f"cable '{cable.name}' names '{end.base}', neither an instance nor a board",
                    end.span,
                    hint=_near(end.base, [*plugs, *boards]),
                )
            )
            continue
        if end.plug not in names:
            report(diag.error("E_CABLE_UNKNOWN_END", what, end.span, hint=_near(end.plug, names)))


def _near(name: str, names: Iterable[str]) -> str | None:
    close = difflib.get_close_matches(name, sorted(names), n=3, cutoff=0.6)
    return f"did you mean {' or '.join(repr(c) for c in close)}?" if close else None


def _joined(
    cable: TCable, ends: Sequence[Socket], boards: Mapping[str, TBoard], report: Report
) -> None:
    """The same contacts all along the wire, in the same order, all of them in use."""
    devices = [s for s in ends if s.plug is not None]
    model = devices[0] if devices else ends[0]
    for socket in ends:
        missing = [c for c in model.contacts if c not in socket.contacts]
        crossed = len(socket.contacts) == len(model.contacts) and socket.contacts != model.contacts
        if missing or crossed:
            report(
                diag.error(
                    "E_CABLE_CONTACTS",
                    f"cable '{cable.name}': {socket.name} has the contacts "
                    f"{', '.join(socket.contacts)}, and {model.name} "
                    f"{', '.join(model.contacts)}" + ("" if missing else ": the wires would cross"),
                    socket.end.span,
                )
            )
            continue
        if socket.part is not None:
            wired = {
                pin
                for net in boards[socket.end.base].nets
                for ref, pin in net.pins
                if ref == socket.part.ref
            }
            idle = [c for c in model.contacts if c not in wired]
            if idle:
                report(
                    diag.error(
                        "E_CABLE_NO_NET",
                        f"cable '{cable.name}': {', '.join(idle)} of {socket.name} "
                        "is connected to nothing on the board",
                        socket.end.span,
                    )
                )
    if len(ends) > 2:
        single = [s for s in devices if s.plug is not None and not s.plug.chained]
        if single:
            report(
                diag.error(
                    "E_CABLE_CHAIN",
                    f"cable '{cable.name}' goes through plugs that do not pass the wires on: "
                    + ", ".join(s.name for s in single),
                    single[0].end.span,
                    hint="give each of them a cable and a connector of its own",
                )
            )


def _current(
    cable: TCable,
    ends: Sequence[Socket],
    report: Report,
    fold: Callable[[TExpr], object],
) -> None:
    total = sum(s.plug.current for s in ends if s.plug is not None)
    for socket in ends:
        rating = fold(socket.part.rating) if socket.part and socket.part.rating else None
        if isinstance(rating, Fraction | float) and 0 < rating < total:
            report(
                diag.error(
                    "E_CABLE_CURRENT",
                    f"cable '{cable.name}' draws {total:.3g} A all the time, "
                    f"and {socket.name} carries {float(rating):.3g} A",
                    socket.end.span,
                    hint="share the load between two cables, or take a bigger connector",
                )
            )


def _complete(
    assembly: TAssembly,
    plugs: Mapping[str, Mapping[str, TPlug]],
    boards: Mapping[str, TBoard],
    used: Mapping[tuple[str, str], SourceSpan],
    report: Report,
) -> None:
    every = [(i, name) for i in assembly.instances for name in plugs[i.name]]
    missing = [(i, name) for i, name in every if (i.name, name) not in used]
    wanted = {p.contacts for found in plugs.values() for p in found.values()}
    seen = {base for base, _ in used if base in boards} or set(boards)
    free = [
        f"{name}.{part.ref} ({part.value})"
        for name in sorted(seen)
        for part in boards[name].parts
        if contacts_of(part) in wanted and (name, part.ref) not in used
    ]
    if missing:
        names = [f"{i.name}.{name}" for i, name in missing]
        report(
            diag.error(
                "E_PLUG_UNCONNECTED",
                f"{len(missing)} of the {len(every)} plugs of assembly "
                f"'{assembly.symbol.name}' are on no cable: {', '.join(names)}",
                missing[0][0].span,
                hint="add them to a cable of the assembly"
                + (f"; free connectors: {', '.join(free)}" if free else ""),
            )
        )
        return
    for name in free:
        report(
            diag.warning(
                "W_CONNECTOR_FREE",
                f"{name} has no cable in assembly '{assembly.symbol.name}'",
                assembly.span,
            )
        )


@dataclass(frozen=True, slots=True)
class Place:
    """Where a plug is on its cable. ``number``: its rank among the chained devices, which is
    the address to give it on a bus."""

    instance: str
    plug: str
    number: int | None


@dataclass(frozen=True, slots=True)
class CableRun:
    name: str
    connector: str | None  # "board.J2", if the cable starts from a board
    label: str  # what is printed on the connector
    places: tuple[Place, ...]
    current: float  # A, drawn all the time


def table(
    assembly: TAssembly, parts: Mapping[str, TPart], boards: Sequence[TBoard]
) -> tuple[CableRun, ...]:
    """The wiring list: which connector feeds what, and the address of each chained device."""
    plugs = plugs_of(assembly, parts)
    by_name = {b.symbol.name: b for b in boards}
    out = []
    for cable in assembly.cables:
        ends = list(sockets(cable, plugs, by_name))
        board = next((s for s in ends if s.part is not None), None)
        places: list[Place] = []
        rank = 0
        for s in ends:
            if s.plug is not None:
                rank += s.plug.chained
                places.append(Place(s.end.base, s.end.plug, rank if s.plug.chained else None))
        out.append(
            CableRun(
                cable.name,
                board.name if board else None,
                board.part.value if board and board.part else "",
                tuple(places),
                sum(s.plug.current for s in ends if s.plug is not None),
            )
        )
    return tuple(out)
