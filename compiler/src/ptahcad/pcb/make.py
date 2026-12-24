"""From a typed ``board`` to a board model in millimetres, with its checks (ADR-024).

The model is what the KiCad and JLCPCB writers need: the outline and cut-outs as
polygons, the round holes, each part with its position, rotation, side, pads and
body extent, and the nets. Checks done here, all reported as diagnostics:

* a part body outside the outline (error), a cut-out not inside the outline
  (error), two part bodies overlapping on the same side (warning), a part
  without an LCSC number (warning), pins on no net (warning, one per board,
  listed in the report).
"""

from __future__ import annotations

import math
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from fractions import Fraction
from typing import Any

from ptahcad import diagnostics as diag
from ptahcad.diagnostics import Diagnostic, SourceSpan
from ptahcad.geometry.ir import bounding_box
from ptahcad.geometry.lower import lower_solid
from ptahcad.pcb.electric import Circuit, Element, as_pin, board_node, ground_of, part_node
from ptahcad.semantic import evaluate as ev
from ptahcad.semantic.boards import devices_of
from ptahcad.semantic.typed import TBoard, TBoardPart, TElement, TExpr, TypedProgram

MM = 1000.0
NOT_ASSEMBLED = ("TestPoint:",)
EPS = 1e-6  # mm
LAYERS = (1, 2, 4, 6)

Point = tuple[float, float]


@dataclass(frozen=True, slots=True)
class Fact:
    """One requirement of a datasheet: ``volts(VDD, GND, 1.7, 3.6)`` (ADR-033)."""

    kind: str
    pins: tuple[str, ...]
    values: tuple[float, ...]


Table = tuple[tuple[str, float], ...]  # (text, SI value) pairs, the first match counts
Settings = tuple[tuple[str, float | str | Table], ...]  # name; SI value, text or table


@dataclass(frozen=True, slots=True)
class PlacedChip:
    ref: str  # designator, such as U1
    footprint: str
    lcsc: str | None
    value: str
    description: str | None
    x: float  # mm, board frame (Y up)
    y: float
    rotation: float  # degrees, counter-clockwise seen from the top
    side: str
    pins: tuple[tuple[str, tuple[str, ...]], ...]
    extent: tuple[float, float, float, float] | None  # body x0, y0, x1, y1 on the board, mm
    mpn: str | None = None
    fixed: bool = False  # kept where it is by automatic placement (ADR-026)
    rating: float = 0.0  # A, steady current of one contact; 0, not stated (ADR-028)
    facts: tuple[Fact, ...] = ()  # what its datasheet asks (ADR-033)
    rise: tuple[float, float] = (0.0, 0.0)  # its body, from and to: mm above the top of the board

    @property
    def device(self) -> str:
        """What its pins belong to: itself, or the device it is a piece of."""
        return next((f.pins[0] for f in self.facts if f.kind == "piece"), self.ref)

    @property
    def assembled(self) -> bool:
        """Test points and wire pads are copper only: nothing to buy or to place."""
        return not self.footprint.startswith(NOT_ASSEMBLED)


@dataclass(frozen=True, slots=True)
class Near:
    """Two pins to keep near each other."""

    a: tuple[str, str]  # part, pin
    b: tuple[str, str]
    most: float  # mm


@dataclass(frozen=True, slots=True)
class Line:
    """One thing that a board tells the program of its chip (ADR-035)."""

    kind: str
    words: tuple[str, ...]
    nets: tuple[str, ...]  # their pins, on the chip
    values: tuple[float, ...]
    net: str = ""  # where it is met, when it is not in ``nets``
    part: str = ""  # on this part; empty, on the chip
    order: tuple[str, ...] = ()  # its pins, from the first place on
    hears: bool = False  # it only listens to its nets, which other lines may use too
    span: SourceSpan | None = None


@dataclass(frozen=True, slots=True)
class Running:
    """The program of a board: the chip that runs it, and what the board tells it."""

    chip: Settings
    lines: tuple[Line, ...]


@dataclass(frozen=True, slots=True)
class BoardModel:
    name: str
    outline: tuple[Point, ...]  # mm, counter-clockwise or not
    cutouts: tuple[tuple[Point, ...], ...]
    holes: tuple[tuple[float, float, float], ...]  # x, y, radius in mm
    thickness: float
    layers: int
    chips: tuple[PlacedChip, ...]
    nets: tuple[tuple[str, tuple[tuple[str, str], ...]], ...]  # net, (ref, pin)
    unconnected: tuple[str, ...]  # "U1.PA4"
    circuit: Circuit | None = None  # its electrical models, if any (ADR-025)
    worst: Circuit | None = None  # the same board in its hardest steady case (ADR-033)
    fab: Settings = ()  # rules of the board house, SI units
    review: Settings = ()  # margins and limits of the review, SI units
    uses: tuple[tuple[str, str, str], ...] = ()  # part, pin, function given to the pin
    choices: tuple[tuple[tuple[str, ...], str], ...] = ()  # nets, what their pin must do
    delivery: Settings = ()  # where it is sent: post, duties, taxes
    lasting: Circuit | None = None  # the same board under the load it bears for hours
    apart: tuple[str, ...] = ()  # what to buy besides the board, in words
    near: tuple[Near, ...] = ()  # what must stay close, by the datasheets and by the board
    heads: float = 0.0  # mm, radius that a screw takes on the board, at each hole
    program: Running | None = None  # what the board tells the program of its chip (ADR-035)

    @property
    def extent(self) -> tuple[float, float, float, float]:
        xs = [p[0] for p in self.outline]
        ys = [p[1] for p in self.outline]
        return (min(xs), min(ys), max(xs), max(ys))

    @property
    def width(self) -> float:
        x0, _, x1, _ = self.extent
        return x1 - x0

    @property
    def height(self) -> float:
        _, y0, _, y1 = self.extent
        return y1 - y0

    def chip(self, ref: str) -> PlacedChip:
        return next(c for c in self.chips if c.ref == ref)


@dataclass(frozen=True, slots=True)
class BoardResult:
    name: str
    model: BoardModel | None
    diagnostics: tuple[Diagnostic, ...] = field(default_factory=tuple)
    span: SourceSpan | None = None

    @property
    def ok(self) -> bool:
        return self.model is not None and not diag.has_errors(self.diagnostics)

    def summary(self) -> dict[str, Any]:
        m = self.model
        if m is None:
            return {"name": self.name}
        return {
            "name": m.name,
            "size_mm": [round(m.width, 4), round(m.height, 4)],
            "thickness_mm": round(m.thickness, 4),
            "layers": m.layers,
            "chips": len(m.chips),
            "nets": len(m.nets),
            "pads": sum(len(pads) for c in m.chips for _, pads in c.pins),
            "unconnected_pins": list(m.unconnected),
            "missing_lcsc": sorted(c.ref for c in m.chips if c.assembled and not c.lcsc),
        }


class _BoardError(Exception):
    def __init__(self, diagnostic: Diagnostic) -> None:
        self.diagnostic = diagnostic


def _value(expr: TExpr, lookup: Callable[[str], ev.Value | None]) -> ev.Value | None:
    try:
        return ev.evaluate_with(expr, lookup)
    except ev.EvalError as exc:
        raise _BoardError(diag.error(exc.code, exc.message, exc.span)) from None


def _number(expr: TExpr, lookup: Callable[[str], ev.Value | None], what: str) -> float:
    value = _value(expr, lookup)
    if not isinstance(value, Fraction | float) or isinstance(value, bool):
        raise _BoardError(
            diag.error("E_PCB_NOT_CONSTANT", f"{what} has no numeric value", expr.span)
        )
    return float(value)


def _numbers(expr: TExpr, lookup: Callable[[str], ev.Value | None], what: str) -> list[Any]:
    """A list of tuples of lengths, such as an outline, in mm."""
    value = _value(expr, lookup)
    if not isinstance(value, tuple):
        raise _BoardError(
            diag.error("E_PCB_NOT_CONSTANT", f"{what} has no numeric value", expr.span)
        )
    return [tuple(float(v) * MM for v in item) for item in value]  # type: ignore[union-attr, arg-type]


def make_board(
    program: TypedProgram, board: TBoard, assignment: Mapping[str, ev.Value] | None = None
) -> BoardResult:
    name = board.symbol.name
    lookup = ev.program_lookup(program.definitions, assignment or {})
    problems: list[Diagnostic] = []
    try:
        outline = tuple(_numbers(board.outline, lookup, "outline"))
        cutouts = tuple(tuple(_numbers(c, lookup, "cut-out")) for c in board.cutouts)
        holes = tuple(_numbers(board.holes, lookup, "holes")) if board.holes else ()
        heads = _number(board.heads, lookup, "heads") * MM if board.heads else 0.0
        thickness = _number(board.thickness, lookup, "thickness") * MM if board.thickness else 1.6
        layers = _number(board.layers, lookup, "layers") if board.layers else 2.0
        chips = [
            _place(program, p, lookup, assignment=assignment, problems=problems)
            for p in board.parts
        ]
        circuit = _circuit(board, board.circuit, lookup)
        worst = _circuit(board, board.worst, lookup) if board.worst else None
        lasting = _circuit(board, board.lasting, lookup) if board.lasting else None
        fab = _settings(board.fab, lookup, "fab")
        review = _settings(board.review, lookup, "review")
        delivery = _settings(board.delivery, lookup, "delivery")
        near = [
            Near(a, b, _number(most, lookup, "a distance of 'near'") * MM)
            for a, b, most in board.near
        ]
        running = _running(board, lookup)
    except _BoardError as exc:
        return BoardResult(name, None, (exc.diagnostic,))
    if layers not in LAYERS or thickness <= 0 or abs(_area(outline)) < EPS:
        return BoardResult(
            name,
            None,
            (
                diag.error(
                    "E_PCB_BAD_VALUE",
                    f"board '{name}': the outline needs an area, the thickness must be "
                    "positive and layers 1, 2, 4 or 6",
                    board.span,
                ),
            ),
        )
    _check_cutouts(board, outline, cutouts, holes, problems)
    _check_outline(board, chips, outline, problems)
    _check_overlaps(board, chips, problems)
    _check_lcsc(board, chips, problems)
    connected = {(ref, pin) for net in board.nets for ref, pin in net.pins}
    unconnected = tuple(
        f"{c.ref}.{pin}"
        for c in chips
        for pin, _ in c.pins
        if (c.ref, pin) not in connected and not pin.upper().startswith("NC")
    )
    if unconnected:
        problems.append(
            diag.warning(
                "W_PCB_UNCONNECTED",
                f"board '{name}': {len(unconnected)} pin(s) on no net: "
                + ", ".join(unconnected[:12])
                + (" ..." if len(unconnected) > 12 else ""),
                board.symbol.span,
                hint="connect them, or name the pin NC... if it is meant to stay free",
            )
        )
    nets = tuple((net.name, net.pins) for net in board.nets)
    model = BoardModel(
        name,
        outline,
        cutouts,
        holes,
        thickness,
        int(layers),
        tuple(chips),
        nets,
        unconnected,
        circuit,
        worst,
        fab,
        review,
        board.uses,
        board.choices,
        delivery,
        lasting,
        board.apart,
        (*_asked(chips, nets), *near),
        heads,
        running,
    )
    return BoardResult(name, model, tuple(problems), board.symbol.span)


def _asked(
    chips: list[PlacedChip], nets: tuple[tuple[str, tuple[tuple[str, str], ...]], ...]
) -> list[Near]:
    """What the datasheets want near a pin: all that is joined to it."""
    on = {pin: pins for _, pins in nets for pin in pins}
    return [
        Near(pin, other, f.values[0] * MM)
        for c in chips
        for f in c.facts
        if f.kind == "near"
        for pin in [(c.ref, f.pins[0])]
        for other in on.get(pin, ())
        if other[0] != c.ref
    ]


def _running(board: TBoard, lookup: Callable[[str], ev.Value | None]) -> Running | None:
    if board.program is None:
        return None
    lines = []
    for n in board.program.lines:
        values = tuple(_number(v, lookup, f"a value of '{n.kind}'") for v in n.values)
        place = (n.at.net, n.at.part, n.at.order) if n.at else ("", "", ())
        hears = _value(n.hears, lookup) is True
        lines.append(Line(n.kind, n.words, n.nets, values, *place, hears, n.span))
    return Running(_settings(board.program.chip, lookup, "program"), tuple(lines))


def _settings(
    fields: tuple[tuple[str, TExpr], ...], lookup: Callable[[str], ev.Value | None], what: str
) -> Settings:
    out: list[tuple[str, float | str | Table]] = []
    for name, expr in fields:
        value = _value(expr, lookup)
        if isinstance(value, str):
            out.append((name, value))
        elif isinstance(value, tuple):
            pairs: list[Any] = list(value)
            out.append((name, tuple((str(k), float(v)) for k, v in pairs)))
        else:
            out.append((name, _number(expr, lookup, f"'{name}' of {what}")))
    return tuple(out)


def _circuit(
    board: TBoard, around: tuple[TElement, ...], lookup: Callable[[str], ev.Value | None]
) -> Circuit | None:
    """The board's circuit: its parts' models on their nets, and the elements around it."""
    if not around and not any(p.model for p in board.parts):
        return None
    pin_nets = {pin: net.name for net in board.nets for pin in net.pins}
    pieces = {  # MODULE.GP5 -> J3.GP5, the piece of the device that has this pin
        f"{device}.{pin}": f"{p.ref}.{pin}"
        for device, parts in devices_of(board.parts).items()
        for p in reversed(parts)
        for pin, _ in p.pins
    }

    def numbers(e: TElement, owner: str) -> tuple[float, ...]:
        return tuple(_number(v, lookup, f"a value of {owner}.{e.kind}") for v in e.values)

    def around_nodes(e: TElement) -> tuple[str, ...]:
        return tuple(pieces.get(n, n) for n in e.nodes)

    elements = [
        Element(
            e.kind,
            tuple(part_node(p.ref, n, pin_nets) for n in e.nodes),
            numbers(e, p.ref),
            p.ref,
            e.span,
            tuple(f"{p.ref}.{n}" if (p.ref, n) in pin_nets else None for n in e.nodes),
        )
        for p in board.parts
        for e in p.model
    ]
    elements += [
        Element(
            e.kind,
            tuple(board_node(n, pin_nets) for n in around_nodes(e)),
            numbers(e, "board"),
            "board",
            e.span,
            tuple(n if as_pin(n, pin_nets) else None for n in around_nodes(e)),
        )
        for e in around
    ]
    stop = step = None
    if board.simulate is not None:
        stop = _number(board.simulate[0], lookup, "the stop time")
        step = _number(board.simulate[1], lookup, "the time step")
    nodes = tuple(dict.fromkeys(n for e in elements for n in e.nodes))
    return Circuit(board.symbol.name, tuple(elements), ground_of(nodes), stop, step)


def _place(
    program: TypedProgram,
    p: TBoardPart,
    lookup: Callable[[str], ev.Value | None],
    *,
    assignment: Mapping[str, ev.Value] | None,
    problems: list[Diagnostic],
) -> PlacedChip:
    x = _number(p.x, lookup, f"x of {p.ref}") * MM
    y = _number(p.y, lookup, f"y of {p.ref}") * MM
    rotation = math.degrees(_number(p.rotation, lookup, f"rotation of {p.ref}"))
    extent, rise = None, (0.0, 0.0)
    if p.body is not None:
        lowered = lower_solid(program, p.body, f"{p.ref}.body", assignment)
        problems.extend(lowered.diagnostics)
        if lowered.shape is not None:
            box = bounding_box(lowered.shape)
            extent = (
                box.low[0] * MM,
                box.low[1] * MM,
                box.high[0] * MM,
                box.high[1] * MM,
            )
            rise = (_round(box.low[2] * MM), _round(box.high[2] * MM))
    return PlacedChip(
        p.ref,
        p.footprint,
        p.lcsc,
        p.value or p.ref,
        p.description,
        _round(x),
        _round(y),
        _round(rotation % 360.0),
        p.side,
        p.pins,
        extent,
        p.mpn,
        p.fixed is not None and _value(p.fixed, lookup) is True,
        _number(p.rating, lookup, f"rating of {p.ref}") if p.rating is not None else 0.0,
        tuple(
            Fact(
                f.kind,
                f.nodes,
                tuple(_number(v, lookup, f"a fact of {p.ref}") for v in f.values),
            )
            for f in p.facts
        ),
        rise,
    )


def _round(v: float) -> float:
    r = round(v, 6)
    return 0.0 if r == 0 else r


def _area(poly: tuple[Point, ...]) -> float:
    return 0.5 * sum(
        a[0] * b[1] - b[0] * a[1] for a, b in zip(poly, poly[1:] + poly[:1], strict=True)
    )


def inside(poly: tuple[Point, ...], x: float, y: float) -> bool:
    """Whether (x, y) is inside the polygon or on its edge (within EPS)."""
    n = len(poly)
    for i in range(n):
        (ax, ay), (bx, by) = poly[i], poly[(i + 1) % n]
        cross = (bx - ax) * (y - ay) - (by - ay) * (x - ax)
        if abs(cross) <= EPS * max(1.0, math.hypot(bx - ax, by - ay)) and (
            min(ax, bx) - EPS <= x <= max(ax, bx) + EPS
            and min(ay, by) - EPS <= y <= max(ay, by) + EPS
        ):
            return True
    result = False
    for i in range(n):
        (ax, ay), (bx, by) = poly[i], poly[(i + 1) % n]
        if (ay > y) != (by > y) and x < ax + (y - ay) * (bx - ax) / (by - ay):
            result = not result
    return result


def _check_cutouts(
    board: TBoard,
    outline: tuple[Point, ...],
    cutouts: tuple[tuple[Point, ...], ...],
    holes: tuple[tuple[float, float, float], ...],
    problems: list[Diagnostic],
) -> None:
    for poly, expr in zip(cutouts, board.cutouts, strict=True):
        if len(poly) < 3 or not all(inside(outline, x, y) for x, y in poly):
            problems.append(
                diag.error(
                    "E_PCB_BAD_VALUE",
                    "a cut-out must lie inside the outline",
                    expr.span,
                    hint="draw a notch on the edge as part of the outline",
                )
            )
    for x, y, r in holes:
        if r <= 0 or not all(
            inside(outline, x + dx, y + dy) for dx, dy in ((r, 0), (-r, 0), (0, r), (0, -r))
        ):
            problems.append(
                diag.error(
                    "E_PCB_BAD_VALUE",
                    f"the hole at ({x:g}, {y:g}) mm, radius {r:g} mm, is not inside the outline",
                    board.holes.span if board.holes else board.span,
                )
            )


def _check_outline(
    board: TBoard, chips: list[PlacedChip], outline: tuple[Point, ...], problems: list[Diagnostic]
) -> None:
    for c, p in zip(chips, board.parts, strict=True):
        if c.extent is None:
            continue
        x0, y0, x1, y1 = c.extent
        if not all(inside(outline, x, y) for x in (x0, x1) for y in (y0, y1)):
            problems.append(
                diag.error(
                    "E_PCB_OUTSIDE_OUTLINE",
                    f"{c.ref} spans x {x0:.2f}..{x1:.2f} mm, y {y0:.2f}..{y1:.2f} mm: "
                    "outside the outline",
                    p.span,
                )
            )


def _check_overlaps(board: TBoard, chips: list[PlacedChip], problems: list[Diagnostic]) -> None:
    for i, a in enumerate(chips):
        for b, part in zip(chips[i + 1 :], board.parts[i + 1 :], strict=True):
            if a.side != b.side or a.extent is None or b.extent is None:
                continue
            dx = min(a.extent[2], b.extent[2]) - max(a.extent[0], b.extent[0])
            dy = min(a.extent[3], b.extent[3]) - max(a.extent[1], b.extent[1])
            if dx > EPS and dy > EPS:
                problems.append(
                    diag.warning(
                        "W_PCB_OVERLAP",
                        f"{a.ref} and {b.ref} overlap on the {a.side} side "
                        f"({dx:.2f} x {dy:.2f} mm)",
                        part.span,
                    )
                )


def _check_lcsc(board: TBoard, chips: list[PlacedChip], problems: list[Diagnostic]) -> None:
    """One warning per footprint and value without an LCSC number."""
    missing: dict[tuple[str, str], list[int]] = {}
    for i, c in enumerate(chips):
        if c.assembled and not c.lcsc:
            missing.setdefault((c.footprint, c.value), []).append(i)
    for (footprint, value), indices in missing.items():
        problems.append(
            diag.warning(
                "W_PCB_NO_LCSC",
                f"{value} ({footprint.split(':')[-1]}) has no LCSC number: JLCPCB will not "
                "assemble " + ", ".join(chips[i].ref for i in indices),
                board.parts[indices[0]].span,
                hint='give the chip lcsc = "C...", from the JLCPCB parts library',
            )
        )


def make_boards(
    program: TypedProgram, assignment: Mapping[str, ev.Value] | None = None
) -> tuple[BoardResult, ...]:
    return tuple(make_board(program, b, assignment) for b in program.boards)
