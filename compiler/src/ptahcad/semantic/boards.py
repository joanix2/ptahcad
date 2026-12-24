"""Reading the ``board`` block: outline, parts and nets as plain data (ADR-024).

The parts and nets of a board are ordinary values built by the functions of
``stdlib/pcb``: a part is a record made by ``pcb.put`` and a net a record
made by ``pcb.net``. This module reads those values back, once they are typed
and expanded, and checks what the type system cannot: designators used once,
nets naming existing parts and pins, no pin on two nets.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping

from ptahcad import diagnostics as diag
from ptahcad.diagnostics import Diagnostic, Related, SourceSpan
from ptahcad.semantic.typed import (
    Symbol,
    TBinary,
    TBoard,
    TBoardNet,
    TBoardPart,
    TElement,
    TExpr,
    TLet,
    TLine,
    TPlace,
    TRecord,
    TRef,
    TRunning,
    TText,
)
from ptahcad.semantic.types import (
    ANY_LENGTH,
    BOOL,
    TEXT,
    ListType,
    QuantityType,
    TupleType,
    Type,
    is_error,
)
from ptahcad.syntax import ast
from ptahcad.units import ANGLE, DIMENSIONLESS, LENGTH, TIME

_L = QuantityType(LENGTH)
_POINT = TupleType((_L, _L))
_PIN = TupleType((TEXT, TEXT))
_CIRCLE = TupleType((_L, _L, _L))

# Fields of a placed part, as ``pcb.put`` builds them.
PART_FIELDS = (
    "ref",
    "footprint",
    "value",
    "lcsc",
    "mpn",
    "description",
    "pins",
    "at",
    "rotation",
    "side",
    "body",
)
SIDES = ("top", "bottom")
# Elements of a circuit model (ADR-025): kind, node count and value count range.
ELEMENTS: dict[str, tuple[int, int, int]] = {
    "R": (2, 1, 1),
    "C": (2, 1, 1),
    "L": (2, 1, 1),
    "V": (2, 5, 6),
    "I": (2, 1, 1),
    "D": (2, 3, 3),
    "LDO": (3, 3, 6),
    "CHG": (3, 3, 3),
    "SW": (4, 3, 3),
    "LIM": (4, 3, 3),
    "G": (4, 1, 1),
}
_SCALAR = QuantityType(DIMENSIONLESS)
# What a datasheet asks of a part (ADR-033), with the same shape: pins, then values.
FACTS: dict[str, tuple[int, int, int]] = {
    "volts": (2, 2, 3),  # pin, reference; lowest and highest voltage; share used without a word
    "amps": (1, 1, 1),  # pin; highest steady current
    "watts": (0, 1, 1),  # highest dissipation of the part
    "heat": (0, 2, 2),  # K/W from the junction to the board, highest temperature
    "bypass": (2, 2, 2),  # pin, reference; least capacitance, farthest distance
    "near": (1, 1, 1),  # pin; farthest distance of what it is joined to
    "level": (1, 0, 0),  # pin that must not float
    "pull": (2, 2, 2),  # pin, reference; least and most resistance between them
    "can": (2, 0, 1),  # pin, a function it can take (USART2_TX); the number that selects it
    "mark": (2, 0, 0),  # pin, the sign printed next to it (+)
    "swing": (2, 0, 0),  # the pins used by a program go from the net of one to that of the other
    "listens": (2, 0, 0),  # nothing holds the pin low at the start; the supply that pulls it up
    "piece": (1, 0, 0),  # the device it is a piece of, such as a module on two sockets
    "raised": (0, 0, 0),  # it stands above the board: its heat goes to the air
}


# What a word of a line of the program cannot hold: the signs that cut the line.
_CUTS = re.compile(r"[\s:|]")


def devices_of(parts: tuple[TBoardPart, ...]) -> dict[str, tuple[TBoardPart, ...]]:
    """The devices made of several parts: their name, and their pieces."""
    out: dict[str, tuple[TBoardPart, ...]] = {}
    for p in parts:
        if p.device is not None:
            out[p.device] = (*out.get(p.device, ()), p)
    return out


def _pins(parts: tuple[TBoardPart, ...]) -> dict[tuple[str, str], str]:
    """The part that has each pin, by the name of a part or of a device, and of the pin."""
    pins = {(p.ref, name): p.ref for p in parts for name, _ in p.pins}
    for device, pieces in devices_of(parts).items():
        for p in reversed(pieces):
            pins.update(((device, name), p.ref) for name, _ in p.pins)
    return pins


class Reader:
    """Reads a board from its typed fields, reporting through ``report``."""

    def __init__(
        self,
        report: Callable[[Diagnostic], None],
        fields: Callable[[TExpr], TRecord | None],
        items: Callable[[TExpr], tuple[TExpr, ...] | None],
        definitions: Mapping[str, object],
    ) -> None:
        self.definitions = definitions
        self.report = report
        self.fields = fields
        self.items = items

    def board(self, symbol: Symbol, node: ast.Board, values: Mapping[str, TExpr]) -> TBoard | None:
        name = node.name
        outline = values.get("outline")
        if outline is None:
            self.report(
                diag.error(
                    "E_PCB_MISSING_FIELD",
                    f"board '{name}' needs a field 'outline'",
                    node.name_span,
                    hint="outline = pcb.rect(20mm, 30mm), or a list of (x, y) points",
                )
            )
            return None
        ok = self._typed(outline, ListType(_POINT, ANY_LENGTH), "outline", name)
        if ok and len(self.items(outline) or ()) < 3:
            self.report(
                diag.error("E_PCB_BAD_VALUE", "an outline needs at least 3 points", outline.span)
            )
            ok = False
        for field_name, expected in (
            ("thickness", _L),
            ("layers", QuantityType(DIMENSIONLESS)),
            ("holes", ListType(_CIRCLE, ANY_LENGTH)),
            ("heads", _L),
        ):
            value = values.get(field_name)
            if value is not None:
                ok = self._typed(value, expected, field_name, name) and ok
        cutouts: list[TExpr] = []
        if (value := values.get("cutouts")) is not None:
            for cutout in self._list(value, "cutouts", name):
                if self._typed(cutout, ListType(_POINT, ANY_LENGTH), "a cut-out", name):
                    cutouts.append(cutout)
                else:
                    ok = False
        parts = self._parts(values.get("parts"), name)
        self._devices(parts, name)
        nets = self._nets(values.get("nets"), parts, name)
        circuit = self._elements(values.get("circuit"), f"circuit of board '{name}'")
        worst = self._elements(values.get("worst"), f"worst case of board '{name}'")
        lasting = self._elements(values.get("lasting"), f"lasting load of board '{name}'")
        fab = self._settings(values.get("fab"), "fab", name)
        review = self._settings(values.get("review"), "review", name)
        delivery = self._settings(values.get("delivery"), "delivery", name)
        uses = self._uses(values.get("uses"), parts, name)
        choices = self._choices(values.get("choices"), nets, name)
        apart = [self._text(v, "'apart'") for v in self._list(values.get("apart"), "apart", name)]
        near = self._near(values.get("near"), parts, name)
        program = self._program(values.get("program"), parts, nets, name)
        simulate = None
        if (value := values.get("simulate")) is not None:
            simulate = self._simulate(value, name)
            ok = simulate is not None and ok
        if not ok:
            return None
        return TBoard(
            symbol,
            outline,
            values.get("thickness"),
            values.get("layers"),
            values.get("holes"),
            tuple(cutouts),
            parts,
            nets,
            node.span,
            circuit,
            simulate,
            worst,
            fab,
            review,
            uses,
            choices,
            delivery,
            lasting,
            tuple(t for t in apart if t is not None),
            near,
            values.get("heads"),
            program,
        )

    # ---- values -------------------------------------------------------------

    def _typed(self, value: TExpr, expected: Type, what: str, board: str) -> bool:
        if is_error(value.type):
            return False
        if not _fits(value.type, expected):
            self.report(
                diag.error(
                    "E_TYPE_MISMATCH",
                    f"{what} of board '{board}' must be {_show(expected)}, got {value.type}",
                    value.span,
                )
            )
            return False
        if value.unknowns:
            self.report(
                diag.error(
                    "E_PCB_NOT_CONSTANT",
                    f"{what} of board '{board}' must not depend on unknowns: "
                    + ", ".join(sorted(value.unknowns)),
                    value.span,
                    hint="give it a value with 'param' or 'let'",
                )
            )
            return False
        return True

    def _list(self, value: TExpr | None, what: str, board: str) -> tuple[TExpr, ...]:
        if value is None or is_error(value.type):
            return ()
        found = self.items(value) if isinstance(value.type, ListType) else None
        if found is None:
            self.report(
                diag.error(
                    "E_TYPE_MISMATCH",
                    f"'{what}' of board '{board}' must be a list, got {value.type}",
                    value.span,
                )
            )
            return ()
        return found

    def texts(self, value: TExpr, what: str) -> tuple[str, ...] | None:
        """A list of texts known at compile time, or None once reported."""
        found = [self._text(v, what) for v in self._list(value, what, "")]
        known = tuple(t for t in found if t is not None)
        return known if known and len(known) == len(found) else None

    def _text(self, value: TExpr, what: str) -> str | None:
        if isinstance(value, TText):
            return value.value
        if isinstance(value, TRef) and value.type == TEXT:
            definition = self.definitions.get(value.symbol.qualified)
            if isinstance(definition, TLet):
                return self._text(definition.value, what)
        if isinstance(value, TBinary) and value.type == TEXT:
            parts = [self._text(side, what) for side in (value.left, value.right)]
            return None if None in parts else "".join(p for p in parts if p is not None)
        if not is_error(value.type):
            self.report(
                diag.error(
                    "E_PCB_BAD_VALUE",
                    f"{what} must be a text known at compile time, got {value.type}",
                    value.span,
                )
            )
        return None

    # ---- parts ---------------------------------------------------------------

    def _parts(self, value: TExpr | None, board: str) -> tuple[TBoardPart, ...]:
        parts: list[TBoardPart] = []
        first: dict[str, SourceSpan] = {}
        for item in self._list(value, "parts", board):
            part = self._part(item)
            if part is None:
                continue
            if part.ref in first:
                self.report(
                    diag.error(
                        "E_PCB_DUPLICATE",
                        f"two parts of board '{board}' are named '{part.ref}'",
                        item.span,
                        related=(Related("first placed here", first[part.ref]),),
                    )
                )
                continue
            first[part.ref] = item.span
            parts.append(part)
        return tuple(parts)

    def _devices(self, parts: tuple[TBoardPart, ...], board: str) -> None:
        """A net names a part or a device: the same name cannot be both."""
        refs = {p.ref for p in parts}
        for device, pieces in devices_of(parts).items():
            if device in refs:
                self.report(
                    diag.error(
                        "E_PCB_DUPLICATE",
                        f"'{device}' is a part of board '{board}' and the device that "
                        f"{pieces[0].ref} is a piece of",
                        pieces[0].span,
                        hint="give the device a name that no part has",
                    )
                )

    def _part(self, item: TExpr) -> TBoardPart | None:
        record = self.fields(item)
        if record is None:
            if not is_error(item.type):
                self.report(
                    diag.error(
                        "E_PCB_BAD_VALUE",
                        f"a part of a board must be a record made by pcb.put, got {item.type}",
                        item.span,
                    )
                )
            return None
        found = dict(zip(record.names, record.items, strict=True))
        missing = [n for n in PART_FIELDS if n not in found]
        if missing:
            self.report(
                diag.error(
                    "E_PCB_MISSING_FIELD",
                    "a placed part needs the field(s) " + ", ".join(missing),
                    item.span,
                    hint="build it with pcb.put(chip, ref, at)",
                )
            )
            return None
        texts = {
            n: self._text(found[n], f"'{n}' of a placed part")
            for n in ("ref", "footprint", "value", "lcsc", "mpn", "description", "side")
        }
        ref, footprint, side = texts["ref"], texts["footprint"], texts["side"]
        pins = self._pins(found["pins"], ref or "?")
        at = found["at"]
        rotation = found["rotation"]
        body = found["body"]
        ok = ref is not None and footprint is not None and side is not None and pins is not None
        ok = self._typed(at, _POINT, f"'at' of {ref}", "") and ok
        ok = self._typed(rotation, QuantityType(ANGLE), f"'rotation' of {ref}", "") and ok
        if side is not None and side not in SIDES:
            self.report(
                diag.error(
                    "E_PCB_BAD_VALUE",
                    f'side of {ref} must be "top" or "bottom", not "{side}"',
                    found["side"].span,
                )
            )
            ok = False
        if not ok or ref is None or footprint is None or side is None or pins is None:
            return None
        at_items = self.items(at)
        if at_items is None:  # pragma: no cover - a typed pair always has items
            return None
        return TBoardPart(
            ref,
            footprint,
            texts["value"] or "",
            texts["lcsc"] or None,
            texts["mpn"] or None,
            texts["description"] or None,
            pins,
            at_items[0],
            at_items[1],
            rotation,
            side,
            body if not is_error(body.type) else None,
            item.span,
            self._elements(found.get("model"), f"model of {ref}"),
            found.get("fixed"),
            found.get("rating"),
            self._elements(found.get("facts"), f"facts of {ref}", FACTS),
        )

    def _pins(self, value: TExpr, ref: str) -> tuple[tuple[str, tuple[str, ...]], ...] | None:
        pins: list[tuple[str, tuple[str, ...]]] = []
        seen: set[str] = set()
        for pin in self._list(value, f"pins of {ref}", ""):
            pair = self.items(pin) if isinstance(pin.type, TupleType) else None
            if pair is None or len(pair) != 2:
                self.report(
                    diag.error(
                        "E_PCB_BAD_VALUE",
                        'a pin is ("NAME", "pads"), such as ("GND", "2,9")',
                        pin.span,
                    )
                )
                return None
            name = self._text(pair[0], "a pin name")
            pads = self._text(pair[1], "the pads of a pin")
            if name is None or pads is None:
                return None
            if name in seen:
                self.report(
                    diag.error("E_PCB_DUPLICATE", f"{ref} has two pins named '{name}'", pin.span)
                )
                return None
            seen.add(name)
            pins.append((name, tuple(p.strip() for p in pads.split(",") if p.strip())))
        return tuple(pins)

    # ---- circuit models (ADR-025) -----------------------------------------------

    def _elements(
        self, value: TExpr | None, what: str, kinds: Mapping[str, tuple[int, int, int]] = ELEMENTS
    ) -> tuple[TElement, ...]:
        """The elements of a model or of a board's circuit: a list of element records,
        or of lists of them (a composite model such as ``bridge`` is a list)."""
        found: list[TElement] = []
        for item in self._list(value, what, ""):
            if isinstance(item.type, ListType):
                found.extend(self._elements(item, what, kinds))
                continue
            element = self._element(item, what, kinds)
            if element is not None:
                found.append(element)
        return tuple(found)

    def _element(
        self, item: TExpr, what: str, kinds: Mapping[str, tuple[int, int, int]]
    ) -> TElement | None:
        record = self.fields(item)
        fields = dict(zip(record.names, record.items, strict=True)) if record else {}
        if not {"kind", "nodes", "values"} <= set(fields):
            if not is_error(item.type):
                self.report(
                    diag.error(
                        "E_CIRCUIT_BAD_ELEMENT",
                        f"an element of the {what} must be a record {{kind, nodes, values}}, "
                        "made by the functions of pcb.circuit",
                        item.span,
                    )
                )
            return None
        kind = self._text(fields["kind"], "the kind of an element")
        nodes = [
            self._text(n, "a node of an element") for n in self._list(fields["nodes"], what, "")
        ]
        values = self._list(fields["values"], what, "")
        if kind is None or any(n is None for n in nodes):
            return None
        shape = kinds.get(kind)
        if shape is None or len(nodes) != shape[0] or not shape[1] <= len(values) <= shape[2]:
            self.report(
                diag.error(
                    "E_CIRCUIT_BAD_ELEMENT",
                    f"element '{kind}' of the {what} has {len(nodes)} node(s) and "
                    f"{len(values)} value(s)",
                    item.span,
                    hint="kinds: " + ", ".join(kinds),
                )
            )
            return None
        for v in values:
            if not self._typed(v, _SCALAR, f"a value of element '{kind}'", ""):
                return None
        return TElement(kind, tuple(n for n in nodes if n is not None), values, item.span)

    def _uses(
        self, value: TExpr | None, parts: tuple[TBoardPart, ...], board: str
    ) -> tuple[tuple[str, str, str], ...]:
        """What each pin of a microcontroller does: (designator, pin, function) texts."""
        pins = _pins(parts)
        out: list[tuple[str, str, str]] = []
        for item in self._list(value, "uses", board):
            triple = self.items(item) if isinstance(item.type, TupleType) else None
            texts = [self._text(t, "a use of a pin") for t in triple] if triple else []
            if len(texts) != 3:
                if triple is None and not is_error(item.type):
                    self.report(
                        diag.error(
                            "E_PCB_BAD_VALUE",
                            'a use is (designator, pin, function): ("U7", "PC1", "LPUART1_TX")',
                            item.span,
                        )
                    )
                continue
            ref, pin, function = texts
            if ref is None or pin is None or function is None:
                continue
            if (ref, pin) not in pins:
                self.report(
                    diag.error(
                        "E_PCB_UNKNOWN_PIN",
                        f"'uses' of board '{board}' names {ref}.{pin}, which is not on the board",
                        item.span,
                    )
                )
                continue
            out.append((pins[(ref, pin)], pin, function))
        return tuple(out)

    def _choices(
        self, value: TExpr | None, nets: tuple[TBoardNet, ...], board: str
    ) -> tuple[tuple[tuple[str, ...], str], ...]:
        """Nets whose pin on a microcontroller is free, with the function it must have, as a
        pattern: ``(["LEFT_KNEE", "RIGHT_KNEE"], "TIM[0-9]+_CH[1-4]")``."""
        known = {n.name for n in nets}
        out: list[tuple[tuple[str, ...], str]] = []
        for item in self._list(value, "choices", board):
            pair = self.items(item) if isinstance(item.type, TupleType) else None
            if pair is None or len(pair) != 2:
                if not is_error(item.type):
                    text = 'a choice is (nets, function): (["LEFT", "RIGHT"], "TIM[0-9]+_CH[1-4]")'
                    self.report(diag.error("E_PCB_BAD_VALUE", text, item.span))
                continue
            names = self.texts(pair[0], "a net of 'choices'")
            pattern = self._text(pair[1], "the function of a choice")
            if names is None or pattern is None:
                continue
            wrong = [n for n in names if n not in known]
            if wrong:
                text = f"'choices' of board '{board}' names no net of the board: {', '.join(wrong)}"
                self.report(diag.error("E_PCB_BAD_VALUE", text, item.span))
                continue
            try:
                re.compile(pattern)
            except re.error as exc:
                text = f'"{pattern}" is not a pattern: {exc}'
                self.report(diag.error("E_PCB_BAD_VALUE", text, pair[1].span))
                continue
            out.append((names, pattern))
        return tuple(out)

    def _near(
        self, value: TExpr | None, parts: tuple[TBoardPart, ...], board: str
    ) -> tuple[tuple[tuple[str, str], tuple[str, str], TExpr], ...]:
        """Two pins to keep near each other, and how far they may be:
        ``(pcb.pin(coil, "p2"), pcb.pin(capacitor, "p1"), 6mm)``."""
        pins = _pins(parts)
        out: list[tuple[tuple[str, str], tuple[str, str], TExpr]] = []
        for item in self._list(value, "near", board):
            if not self._typed(item, TupleType((_PIN, _PIN, _L)), "a line of 'near'", board):
                continue
            *ends, most = self.items(item) or ()
            a, b = (self._pin(end, pins, f"'near' of board '{board}'") for end in ends)
            if a is not None and b is not None:
                out.append((a, b, most))
        return tuple(out)

    def _program(
        self,
        value: TExpr | None,
        parts: tuple[TBoardPart, ...],
        nets: tuple[TBoardNet, ...],
        board: str,
    ) -> TRunning | None:
        """What the board tells the program of its chip (ADR-035)."""
        if value is None or is_error(value.type):
            return None
        fields = self._record(value, ("chip", "lines"), f"'program' of board '{board}'")
        if fields is None:
            return None
        places = {p.ref for p in parts} | set(devices_of(parts))
        chip = self._settings(fields["chip"], "program", board)
        if not chip:  # said already
            return None
        device = next((self._text(v, "'device'") for n, v in chip if n == "device"), None)
        if device not in places:
            text = f"the program of board '{board}' is for '{device}', which is not on the board"
            self.report(diag.error("E_PCB_UNKNOWN_REF", text, value.span))
            return None
        known = {n.name for n in nets}
        lines = [
            self._line(item, places, known, board)
            for item in self._list(fields["lines"], "program", board)
        ]
        return TRunning(chip, tuple(n for n in lines if n is not None), value.span)

    def _line(self, item: TExpr, places: set[str], nets: set[str], board: str) -> TLine | None:
        what = f"a line of the program of board '{board}'"
        fields = self._record(item, ("kind", "words", "nets", "values", "at", "hears"), what)
        place = self._record(fields["at"], ("net", "piece", "order"), what) if fields else None
        if fields is None or place is None:
            return None

        def texts(value: TExpr) -> list[str | None]:
            return [self._text(v, what) for v in self._list(value, "program", board)]

        kind, net, part = (
            self._text(v, what) for v in (fields["kind"], place["net"], place["piece"])
        )
        words, used, order = texts(fields["words"]), texts(fields["nets"]), texts(place["order"])
        values = self._list(fields["values"], "program", board)
        if kind is None or net is None or part is None or None in (*words, *used, *order):
            return None
        if not all(self._typed(v, _SCALAR, f"a value of '{kind}'", board) for v in values):
            return None
        if not self._typed(fields["hears"], BOOL, f"'hears' of '{kind}'", board):
            return None
        said = [t for t in words if t is not None]
        met = [t for t in (*used, net) if t]
        problem = ""
        if cut := next((t for t in (kind, *said) if not t or _CUTS.search(t)), None):
            problem = f"'{cut}' is no word: no space, ':' nor '|'"
        elif lost := [n for n in met if n not in nets]:
            problem = f"no net is named {', '.join(lost)}"
        elif part and part not in places:
            problem = f"no part is named {part}"
        if problem:
            code = "E_PCB_UNKNOWN_REF" if problem.startswith("no ") else "E_PCB_BAD_VALUE"
            self.report(diag.error(code, f"{what}, '{kind}': {problem}", item.span))
            return None
        at = TPlace(net, part, tuple(t for t in order if t is not None)) if net else None
        nets_of = tuple(t for t in used if t)
        return TLine(kind, tuple(said), nets_of, values, at, fields["hears"], item.span)

    def _record(self, value: TExpr, names: tuple[str, ...], what: str) -> dict[str, TExpr] | None:
        """The fields of a record that has at least these, or None once reported."""
        record = self.fields(value)
        found = dict(zip(record.names, record.items, strict=True)) if record else {}
        if set(names) <= set(found):
            return found
        if not is_error(value.type):
            text = f"{what} must be a record {{{', '.join(names)}}}, made by pcb.program"
            self.report(diag.error("E_PCB_BAD_VALUE", text, value.span))
        return None

    def _pin(
        self, value: TExpr, pins: Mapping[tuple[str, str], str], what: str
    ) -> tuple[str, str] | None:
        """A pin by the part that has it, or None once reported."""
        match [self._text(t, f"a pin of {what}") for t in self.items(value) or ()]:
            case [str(name), str(pin)] if (name, pin) in pins:
                return pins[(name, pin)], pin
            case [str(name), str(pin)]:
                text = f"{what} names {name}.{pin}, which is not on the board"
                self.report(diag.error("E_PCB_UNKNOWN_PIN", text, value.span))
        return None

    def _settings(
        self, value: TExpr | None, what: str, board: str
    ) -> tuple[tuple[str, TExpr], ...]:
        """A record of quantities, texts and tables of (text, quantity), such as the rules
        of a board house."""
        if value is None or is_error(value.type):
            return ()
        record = self.fields(value)
        if record is None:
            self.report(
                diag.error(
                    "E_TYPE_MISMATCH",
                    f"'{what}' of board '{board}' must be a record, got {value.type}",
                    value.span,
                )
            )
            return ()
        found: list[tuple[str, TExpr]] = []
        for name, item in zip(record.names, record.items, strict=True):
            if item.type == TEXT:
                known = self._text(item, f"'{name}' of {what}") is not None
            elif isinstance(item.type, ListType):
                known = self._table(item, f"'{name}' of {what}")
            else:
                known = isinstance(item.type, QuantityType) and not item.unknowns
                if not known and not is_error(item.type):
                    self.report(
                        diag.error(
                            "E_PCB_BAD_VALUE",
                            f"'{name}' of {what} must be a quantity or a text, got {item.type}",
                            item.span,
                        )
                    )
            if known:
                found.append((name, item))
        return tuple(found)

    def _table(self, value: TExpr, what: str) -> bool:
        """A list of (text, quantity) pairs, such as angles by footprint."""
        for item in self._list(value, what, ""):
            pair = self.items(item) if isinstance(item.type, TupleType) else None
            good = (
                pair is not None
                and len(pair) == 2
                and self._text(pair[0], what) is not None
                and isinstance(pair[1].type, QuantityType)
            )
            if not good:
                self.report(
                    diag.error(
                        "E_PCB_BAD_VALUE", f"{what} is a list of (text, quantity) pairs", item.span
                    )
                )
                return False
        return True

    def _simulate(self, value: TExpr, board: str) -> tuple[TExpr, TExpr] | None:
        record = self.fields(value)
        fields = dict(zip(record.names, record.items, strict=True)) if record else {}
        if set(fields) != {"stop", "step"}:
            if not is_error(value.type):
                self.report(
                    diag.error(
                        "E_CIRCUIT_BAD_ELEMENT",
                        f"'simulate' of board '{board}' must be a record {{stop, step}}",
                        value.span,
                        hint="simulate = circuit.transient(stop = 20ms, step = 10us)",
                    )
                )
            return None
        if not all(
            self._typed(fields[n], QuantityType(TIME), f"'{n}' of simulate", board)
            for n in ("stop", "step")
        ):
            return None
        return fields["stop"], fields["step"]

    # ---- nets ----------------------------------------------------------------

    def _nets(
        self, value: TExpr | None, parts: tuple[TBoardPart, ...], board: str
    ) -> tuple[TBoardNet, ...]:
        by_ref: dict[str, dict[str, tuple[str, ...]]] = {}  # part or device -> pin -> parts
        for p in parts:
            by_ref[p.ref] = {name: (p.ref,) for name, _ in p.pins}
        for device, pieces in devices_of(parts).items():
            shared = by_ref.setdefault(device, {})
            for p in pieces:
                for pin, _ in p.pins:
                    shared[pin] = (*shared.get(pin, ()), p.ref)
        nets: list[TBoardNet] = []
        used: dict[tuple[str, str], str] = {}
        names: set[str] = set()
        for item in self._list(value, "nets", board):
            record = self.fields(item)
            found = dict(zip(record.names, record.items, strict=True)) if record else {}
            if "name" not in found or "pins" not in found:
                if not is_error(item.type):
                    self.report(
                        diag.error(
                            "E_PCB_BAD_VALUE",
                            "a net is a record {name, pins}, made by pcb.net",
                            item.span,
                        )
                    )
                continue
            name = self._text(found["name"], "a net name")
            if name is None:
                continue
            if name in names:
                self.report(
                    diag.error("E_PCB_DUPLICATE", f"two nets are named '{name}'", item.span)
                )
                continue
            names.add(name)
            pins = self._net_pins(found["pins"], name, by_ref, used)
            if len(pins) == 1:
                self.report(
                    diag.warning(
                        "W_PCB_SINGLE_PIN_NET",
                        f"net '{name}' connects a single pin ({pins[0][0]}.{pins[0][1]})",
                        item.span,
                    )
                )
            nets.append(TBoardNet(name, tuple(pins), item.span))
        return tuple(nets)

    def _net_pins(
        self,
        value: TExpr,
        net: str,
        by_ref: Mapping[str, Mapping[str, tuple[str, ...]]],
        used: dict[tuple[str, str], str],
    ) -> list[tuple[str, str]]:
        pins: list[tuple[str, str]] = []
        for pin in self._list(value, f"pins of net {net}", ""):
            pair = self.items(pin) if isinstance(pin.type, TupleType) else None
            texts = [self._text(p, "a pin of a net") for p in pair] if pair else []
            if len(texts) != 2:
                if pair is None:
                    self.report(
                        diag.error(
                            "E_PCB_BAD_VALUE",
                            'a pin of a net is (designator, pin name): pcb.pin(u1, "VDD")',
                            pin.span,
                        )
                    )
                continue
            ref, name = texts
            if ref is None or name is None:
                continue
            if ref not in by_ref:
                self.report(
                    diag.error(
                        "E_PCB_UNKNOWN_REF",
                        f"net '{net}' names '{ref}', which is not placed on the board",
                        pin.span,
                        hint="add it to the board's parts",
                    )
                )
                continue
            if name not in by_ref[ref]:
                self.report(
                    diag.error(
                        "E_PCB_UNKNOWN_PIN",
                        f"{ref} has no pin '{name}'",
                        pin.span,
                        hint="pins: " + ", ".join(sorted(by_ref[ref])),
                    )
                )
                continue
            for part in by_ref[ref][name]:  # one, or each piece of a device that has this pin
                other = used.get((part, name))
                if other is not None and other != net:
                    self.report(
                        diag.error(
                            "E_PCB_PIN_IN_TWO_NETS",
                            f"{part}.{name} is on net '{other}' and on net '{net}'",
                            pin.span,
                        )
                    )
                    continue
                used[(part, name)] = net
                if (part, name) not in pins:
                    pins.append((part, name))
        return pins


def _fits(actual: Type, expected: Type) -> bool:
    if actual == expected:
        return True
    if isinstance(actual, ListType) and isinstance(expected, ListType):
        return actual.element is None or (
            expected.element is not None and _fits(actual.element, expected.element)
        )
    return False


def _show(t: Type) -> str:
    if isinstance(t, ListType):
        return f"a list of {t.element}"
    return f"a {t}"
