"""Assembly files in the JLCPCB format: bill of materials and placement (ADR-024).

Test points and wire pads (``TestPoint:`` footprints) are copper only and are
left out of both files.

* BOM: one line per (value, footprint, LCSC number), with every designator.
* CPL: one line per chip, centre in millimetres from the board origin, side and
  rotation. The parts of the house are not all drawn in the same position as
  KiCad's: the ``turns`` of the board's ``fab`` give the angle to add, by
  footprint (ADR-033). Without them the rotation is the one of the program.
  The parts whose pins go through the board are drawn by the house around the
  middle of their body, by KiCad around their first pin.
"""

from __future__ import annotations

import csv
import io
import re
from collections.abc import Collection, Mapping

from ptahcad.pcb.footprints import Pad
from ptahcad.pcb.make import BoardModel, PlacedChip, Table


def _footprint_name(footprint: str) -> str:
    return footprint.split(":", 1)[-1]


def bom_csv(model: BoardModel) -> str:
    groups: dict[tuple[str, str, str], list[str]] = {}
    for c in model.chips:
        if not c.assembled:
            continue
        key = (c.value, _footprint_name(c.footprint), c.lcsc or "")
        groups.setdefault(key, []).append(c.ref)
    out = io.StringIO()
    writer = csv.writer(out, lineterminator="\n")
    writer.writerow(["Comment", "Designator", "Footprint", "LCSC Part #"])
    for (value, footprint, lcsc), refs in sorted(groups.items()):
        writer.writerow([value, ",".join(sorted(refs, key=_natural)), footprint, lcsc])
    return out.getvalue()


def through(pads: Mapping[str, tuple[Pad, ...]]) -> frozenset[str]:
    """The parts whose pins all go through the board."""
    return frozenset(ref for ref, own in pads.items() if own and all(p.through for p in own))


def turn_of(chip: PlacedChip, turns: Table) -> float | None:
    """What to add to the rotation of the part for the house; None when no line names it."""
    name = _footprint_name(chip.footprint)
    return next((angle for pattern, angle in turns if re.search(pattern, name)), None)


def turned(chip: PlacedChip, turns: Table) -> float:
    """The rotation to write for the house, in [0, 360)."""
    angle = chip.rotation + (turn_of(chip, turns) or 0.0)
    # Seen from the top, KiCad mirrors a part of the bottom side; the house does not.
    return round((180.0 - angle if chip.side == "bottom" else angle) % 360.0, 3) % 360.0


def cpl_csv(model: BoardModel, turns: Table | None = None, centred: Collection[str] = ()) -> str:
    """The places. ``centred``: the parts given by the middle of their body."""
    out = io.StringIO()
    writer = csv.writer(out, lineterminator="\n")
    writer.writerow(["Designator", "Mid X", "Mid Y", "Layer", "Rotation"])
    for c in sorted(model.chips, key=lambda c: _natural(c.ref)):
        if not c.assembled:
            continue
        rotation = c.rotation if turns is None else turned(c, turns)
        x, y = c.x, c.y
        if c.ref in centred and c.extent is not None:
            x, y = (c.extent[0] + c.extent[2]) / 2, (c.extent[1] + c.extent[3]) / 2
        writer.writerow(
            [
                c.ref,
                f"{x:.4f}mm",
                f"{y:.4f}mm",
                "Bottom" if c.side == "bottom" else "Top",
                f"{rotation:g}",
            ]
        )
    return out.getvalue()


def _natural(ref: str) -> tuple[str, int, str]:
    head = ref.rstrip("0123456789")
    tail = ref[len(head) :]
    return (head, int(tail) if tail else -1, ref)
