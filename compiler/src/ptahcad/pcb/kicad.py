"""KiCad files written from a board model, without KiCad (ADR-024).

* ``<board>.net``: KiCad netlist (s-expression, version E). Every pad of every
  pin is a node of its net; references, values, footprints and LCSC numbers
  come from the program. Import it in the PCB editor with *File > Import >
  Netlist* to assign the nets to the pads.
* ``<board>.kicad_pcb`` (KiCad 7 format, read by KiCad 7 to 9): the outline
  (Edge.Cuts, cut-outs included), the stack-up (copper layers, thickness), the
  nets and each footprint at its place, rotation and side. Footprints are
  written as references to the KiCad libraries, without pads: *Tools >
  Update Footprints from Library* fills them in, keeping the placement; then
  importing the netlist connects the pads.

Coordinates: the program places parts in the board frame with Y up; KiCad's Y
points down. The board origin is put at (100, 100) mm on the sheet.
"""

from __future__ import annotations

import uuid

from ptahcad.pcb.make import BoardModel, PlacedChip

ORIGIN = (100.0, 100.0)
_NAMESPACE = uuid.UUID("6f1b8c39-5d1e-4c55-9a0b-2b6f0c7e5a11")


def _q(text: str) -> str:
    return '"' + text.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _n(v: float) -> str:
    text = f"{v:.6f}".rstrip("0").rstrip(".")
    return "0" if text in ("-0", "") else text


def _kx(x: float) -> float:
    return ORIGIN[0] + x


def _ky(y: float) -> float:
    return ORIGIN[1] - y


def _uuid(*parts: str) -> str:
    return str(uuid.uuid5(_NAMESPACE, "/".join(parts)))


# ---- netlist ---------------------------------------------------------------------


def netlist(model: BoardModel, source: str = "") -> str:
    lines = ['(export (version "E")']
    lines.append(f'  (design (source {_q(source)}) (tool "PtahCAD"))')
    lines.append("  (components")
    for c in model.chips:
        lines.append(f"    (comp (ref {_q(c.ref)})")
        lines.append(f"      (value {_q(c.value)})")
        lines.append(f"      (footprint {_q(c.footprint)})")
        if c.description:
            lines.append(f"      (description {_q(c.description)})")
        if c.lcsc:
            lines.append(f'      (fields (field (name "LCSC") {_q(c.lcsc)}))')
        part = c.mpn or c.footprint.split(":")[-1]
        lines.append(f'      (libsource (lib "ptahcad") (part {_q(part)}) (description ""))')
        lines.append('      (sheetpath (names "/") (tstamps "/"))')
        lines.append(f"      (tstamps {_q(_uuid(model.name, c.ref))}))")
    lines.append("  )")
    lines.append("  (nets")
    pads = {c.ref: dict(c.pins) for c in model.chips}
    for code, (name, members) in enumerate(model.nets, start=1):
        lines.append(f"    (net (code {_q(str(code))}) (name {_q(name)})")
        for ref, pin in members:
            for pad in pads[ref][pin]:
                lines.append(
                    f"      (node (ref {_q(ref)}) (pin {_q(pad)}) (pinfunction {_q(pin)}))"
                )
        lines.append("    )")
    lines.append("  )")
    lines.append(")")
    return "\n".join(lines) + "\n"


# ---- board -------------------------------------------------------------------------


def _layers(count: int) -> list[str]:
    copper = ['(0 "F.Cu" signal)']
    copper += [f'({i} "In{i}.Cu" signal)' for i in range(1, count - 1)]
    if count > 1:
        copper.append('(31 "B.Cu" signal)')
    technical = [
        '(34 "B.Paste" user)',
        '(35 "F.Paste" user)',
        '(36 "B.SilkS" user "B.Silkscreen")',
        '(37 "F.SilkS" user "F.Silkscreen")',
        '(38 "B.Mask" user)',
        '(39 "F.Mask" user)',
        '(44 "Edge.Cuts" user)',
        '(46 "B.CrtYd" user "B.Courtyard")',
        '(47 "F.CrtYd" user "F.Courtyard")',
        '(48 "B.Fab" user)',
        '(49 "F.Fab" user)',
    ]
    return copper + technical


def outline_segments(model: BoardModel) -> list[tuple[float, float, float, float]]:
    """Edges of the outline and of each cut-out, in board mm."""
    out: list[tuple[float, float, float, float]] = []
    for poly in (model.outline, *model.cutouts):
        for a, b in zip(poly, poly[1:] + poly[:1], strict=True):
            if abs(a[0] - b[0]) > 1e-9 or abs(a[1] - b[1]) > 1e-9:
                out.append((a[0], a[1], b[0], b[1]))
    return out


def _footprint(c: PlacedChip) -> list[str]:
    bottom = c.side == "bottom"
    layer = "B.Cu" if bottom else "F.Cu"
    silk = "B.SilkS" if bottom else "F.SilkS"
    fab = "B.Fab" if bottom else "F.Fab"
    mirror = " (justify mirror)" if bottom else ""
    effects = f"(effects (font (size 0.4 0.4) (thickness 0.08)){mirror})"
    rotation = f" {_n(c.rotation)}" if c.rotation else ""
    out = [
        f"  (footprint {_q(c.footprint)} (layer {_q(layer)})",
        f"    (tstamp {_q(_uuid('fp', c.ref))})",
        f"    (at {_n(_kx(c.x))} {_n(_ky(c.y))}{rotation})",
    ]
    if c.lcsc:
        out.append(f'    (property "LCSC" {_q(c.lcsc)})')
    out += [
        f"    (path {_q('/' + _uuid(c.ref))})",
        f"    (fp_text reference {_q(c.ref)} (at 0 -1.2{rotation}) (layer {_q(silk)}) {effects}"
        f" (tstamp {_q(_uuid('ref', c.ref))}))",
        f"    (fp_text value {_q(c.value)} (at 0 1.2{rotation}) (layer {_q(fab)}) {effects}"
        f" (tstamp {_q(_uuid('value', c.ref))}))",
        "  )",
    ]
    return out


def kicad_pcb(model: BoardModel) -> str:
    nets = {name: i for i, (name, _) in enumerate(model.nets, start=1)}
    lines = [
        '(kicad_pcb (version 20221018) (generator "ptahcad")',
        f"  (general (thickness {_n(model.thickness)}))",
        '  (paper "A4")',
        "  (layers",
        *(f"    {layer}" for layer in _layers(model.layers)),
        "  )",
        "  (setup (pad_to_mask_clearance 0))",
        '  (net 0 "")',
        *(f"  (net {i} {_q(name)})" for name, i in nets.items()),
    ]
    for c in model.chips:
        lines.extend(_footprint(c))
    stroke = '(stroke (width 0.05) (type default)) (layer "Edge.Cuts")'
    for k, (x0, y0, x1, y1) in enumerate(outline_segments(model)):
        lines.append(
            f"  (gr_line (start {_n(_kx(x0))} {_n(_ky(y0))}) (end {_n(_kx(x1))} {_n(_ky(y1))}) "
            f"{stroke} (tstamp {_q(_uuid(model.name, 'edge', str(k)))}))"
        )
    for k, (cx, cy, r) in enumerate(model.holes):
        lines.append(
            f"  (gr_circle (center {_n(_kx(cx))} {_n(_ky(cy))}) "
            f"(end {_n(_kx(cx + r))} {_n(_ky(cy))}) {stroke} (fill none) "
            f"(tstamp {_q(_uuid(model.name, 'hole', str(k)))}))"
        )
    lines.append(")")
    return "\n".join(lines) + "\n"
