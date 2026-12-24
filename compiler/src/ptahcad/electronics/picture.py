"""A routed board as a drawing (ADR-033): the copper of the layers asked for, or the board as
it comes out of its box, with its parts and its printed names.

Tracks of a layer never cross those of another net on the same layer; seen together the
layers do seem to cross, which is why each one has its own colour and can be drawn alone.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any
from xml.sax.saxutils import escape

from ptahcad.electronics.legend import ADVANCE, Box, Name, named, shortened, words_of
from ptahcad.pcb.kicad import ORIGIN
from ptahcad.pcb.make import PlacedChip

COLOURS = {
    "F.Cu": "#d9534f",
    "In1.Cu": "#7fa650",
    "In2.Cu": "#d9a441",
    "In3.Cu": "#9a6fc4",
    "In4.Cu": "#4fa8a0",
    "B.Cu": "#3f7fd1",
}
GROUND = "#1f3a2c"
BOARD = "#12261c"
PAD = "#e8c46a"
MASK = "#1d5c3f"
LARGE = 1.6  # mm, capitals of the names out of the board
LETTER = 1.0  # width of a letter against its height
EDGE = 3.5  # mm between a part and the edge it belongs to
# The body of a part, by the start of its footprint; the others are black.
BODIES = {
    "Connector_USB": "#b9bec4",
    "Connector": "#23262a",
    "TerminalBlock": "#3d7a4a",
    "Capacitor_SMD:C_": "#b08d62",
    "Capacitor_SMD:CP": "#c9ced3",
    "LED": "#f3f0d8",
    "Button": "#c9ced3",
}


def _path(shapes: Iterable[dict[str, Any]]) -> str:
    out = []
    for s in shapes:
        for ring in (s["outline"], *s["holes"]):
            if len(ring) > 2:
                out.append("M" + "L".join(f"{x:.3f} {y:.3f}" for x, y in ring) + "Z")
    return "".join(out)


def svg(
    copper: dict[str, Any],
    layers: Iterable[str],
    *,
    ground: str | None = None,
    width: int = 1200,
    names: dict[str, str] | None = None,
    margin: float = 1.0,
) -> str:
    """The layers, from the last one drawn first; ``names``: a word next to a part."""
    xs = [x for s in copper["edge"] for x, _ in s["outline"]]
    ys = [y for s in copper["edge"] for _, y in s["outline"]]
    x0, y0 = min(xs) - margin, min(ys) - margin
    w, h = max(xs) - x0 + margin, max(ys) - y0 + margin
    chosen = list(layers)
    out = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{width * h / w:.0f}" '
        f'viewBox="{x0:.3f} {y0:.3f} {w:.3f} {h:.3f}">',
        f'<path d="{_path(copper["edge"])}" fill="{BOARD}" fill-rule="evenodd" '
        'stroke="#5fae86" stroke-width="0.15"/>',
    ]
    for layer in reversed(chosen):
        colour = COLOURS.get(layer, "#bbbbbb")
        opacity = 1.0 if len(chosen) == 1 else 0.85
        out.append(f'<g data-layer="{layer}" fill-rule="evenodd" opacity="{opacity}">')
        for a in copper["areas"]:
            if a["layer"] == layer:
                fill = GROUND if a["net"] == ground else colour
                shade = 1.0 if a["net"] == ground else 0.45
                out.append(f'<path d="{_path(a["shape"])}" fill="{fill}" opacity="{shade}"/>')
        for t in copper["tracks"]:
            if t["layer"] == layer:
                (ax, ay), (bx, by) = t["a"], t["b"]
                out.append(
                    f'<path d="M{ax:.3f} {ay:.3f}L{bx:.3f} {by:.3f}" stroke="{colour}" '
                    f'stroke-width="{t["width"]:.3f}" stroke-linecap="round"/>'
                )
        out.append("</g>")
    for p in copper["pads"]:
        if any(k in p["layers"] for k in chosen):
            shade = 1.0 if chosen[0] in p["layers"] else 0.35
            out.append(f'<path d="{_path(p["shape"])}" fill="{PAD}" opacity="{shade}"/>')
            if p["hole"][0] > 0:
                r = min(p["hole"]) / 2
                out.append(f'<circle cx="{p["x"]:.3f}" cy="{p["y"]:.3f}" r="{r:.3f}" fill="#000"/>')
    for v in copper["vias"]:
        at = f'cx="{v["x"]:.3f}" cy="{v["y"]:.3f}"'
        out.append(f'<circle {at} r="{v["diameter"] / 2:.3f}" fill="#b9c2bd"/>')
        out.append(f'<circle {at} r="{v["drill"] / 2:.3f}" fill="#0b120e"/>')
    middle: dict[str, list[tuple[float, float]]] = {}
    for p in copper["pads"]:
        middle.setdefault(p["ref"], []).append((p["x"], p["y"]))
    for ref, text in (names or {}).items():
        if ref in middle:
            px = sum(x for x, _ in middle[ref]) / len(middle[ref])
            py = sum(y for _, y in middle[ref]) / len(middle[ref])
            out.append(
                f'<text x="{px:.3f}" y="{py:.3f}" font-size="1.5" fill="#ffffff" '
                'font-family="sans-serif" text-anchor="middle" stroke="#000" '
                f'stroke-width="0.25" paint-order="stroke">{escape(text)}</text>'
            )
    out.append("</svg>")
    return "\n".join(out)


def callouts(
    chips: list[PlacedChip], side: str, box: Box, printed: list[Name]
) -> list[tuple[Name, str]]:
    """The names again, large, out of the board in front of the parts of its edges: the plan
    to plug the cables. Each with its anchor; places are in the frame of the program. A part
    that has only its designator ``printed`` next to it has it too. The words that tell how to
    turn a part are said where they are printed."""
    x0, y0, x1, y1 = box
    short, words = shortened(chips, printed), words_of(chips)
    spots = [
        (f"{c.value} ({c.ref})" if c in short else c.value, c.extent)
        for c in chips
        if c.side == side and c.extent and named(c) and not c.footprint.startswith("LED")
    ]
    spots += [(n.text, n.box) for n in printed if n.side == side and n.text in words]
    out = []
    for text, (a0, b0, a1, b1) in spots:
        x, y = (a0 + a1) / 2, (b0 + b1) / 2
        gaps = {"left": a0 - x0, "right": x1 - a1, "below": b0 - y0, "above": y1 - b1}
        edge = min(gaps, key=lambda k: gaps[k])
        if gaps[edge] > EDGE:
            continue
        angle, anchor = 0.0, "middle"
        if edge in ("left", "right"):
            x, anchor = (x0 - 1.0, "end") if edge == "left" else (x1 + 1.0, "start")
        elif _long(text) <= a1 - a0:
            y = y1 + 2.0 if edge == "above" else y0 - 2.0
        else:
            angle = 90.0
            y, anchor = (y1 + 1.0, "start") if edge == "above" else (y0 - 1.0, "end")
        out.append((Name(text, x, y, angle, side, LARGE), anchor))
    return out


def _long(text: str) -> float:
    return len(text) * LETTER * LARGE


def _around(plan: list[tuple[Name, str]], box: Box) -> Box:
    """The board and the names around it."""
    x0, y0, x1, y1 = box
    xs, ys = [x0 - 1.0, x1 + 1.0], [y0 - 1.0, y1 + 1.0]
    for n, anchor in plan:
        far = _long(n.text) * {"start": 1, "middle": 0.5, "end": -1}[anchor]
        ends = (n.x, n.y + far) if n.angle else (n.x + far, n.y)
        xs += [n.x - LARGE, n.x + LARGE, ends[0]]
        ys += [n.y - LARGE, n.y + LARGE, ends[1]]
    return min(xs), min(ys), max(xs), max(ys)


def face(
    copper: dict[str, Any],
    chips: Iterable[PlacedChip],
    names: Iterable[Name],
    side: str = "top",
    *,
    width: int = 1400,
) -> str:
    """One side of the board with its parts, as it is seen: the bottom is turned over."""
    layer, turned = "B.Cu" if side == "bottom" else "F.Cu", side == "bottom"
    chips, names = list(chips), list(names)
    xs = [x - ORIGIN[0] for s in copper["edge"] for x, _ in s["outline"]]
    ys = [ORIGIN[1] - y for s in copper["edge"] for _, y in s["outline"]]
    box = (min(xs), min(ys), max(xs), max(ys))
    plan = callouts(chips, side, box, names)
    x0, y0, x1, y1 = _around(plan, box)
    w, h = x1 - x0, y1 - y0
    left, top = ORIGIN[0] + x0, ORIGIN[1] - y1
    flip = f' transform="translate({2 * left + w:.3f} 0) scale(-1 1)"' if turned else ""
    out = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{width * h / w:.0f}" '
        f'viewBox="{left:.3f} {top:.3f} {w:.3f} {h:.3f}"><g{flip}>',
        f'<path d="{_path(copper["edge"])}" fill="{MASK}" fill-rule="evenodd"/>',
    ]
    for t in copper["tracks"]:
        if t["layer"] == layer:
            (ax, ay), (bx, by) = t["a"], t["b"]
            out.append(
                f'<path d="M{ax:.3f} {ay:.3f}L{bx:.3f} {by:.3f}" stroke="#2a7352" '
                f'stroke-width="{t["width"]:.3f}" stroke-linecap="round"/>'
            )
    first: dict[str, tuple[float, float]] = {}
    for p in copper["pads"]:
        if layer in p["layers"]:
            out.append(f'<path d="{_path(p["shape"])}" fill="{PAD}"/>')
        if p["number"] in {"1", "A1"} and p["ref"] not in first:
            first[p["ref"]] = (p["x"], p["y"])
    for c in chips:
        if c.side == side and c.assembled and c.extent is not None:
            out += _body(c, first.get(c.ref))
    for p in copper["pads"]:
        if p["hole"][0] > 0 and p["ref"]:
            r = min(p["hole"]) / 2
            out.append(f'<circle cx="{p["x"]:.3f}" cy="{p["y"]:.3f}" r="{r:.3f}" fill="{PAD}"/>')
    out += [_text(n, "#ffffff", "middle", len(n.text) * ADVANCE) for n in names if n.side == side]
    out += [_text(n, "#1b1f23", anchor) for n, anchor in plan]
    out.append("</g></svg>")
    return "\n".join(out)


def _text(n: Name, colour: str, anchor: str, letters: float = 0.0) -> str:
    """A name with capitals of its size; ``letters``: its length, in heights of letters."""
    turned = n.side == "bottom"
    if turned and anchor != "middle" and not n.angle:
        anchor = "start" if anchor == "end" else "end"
    back = " scale(-1 1)" if turned else ""
    exact = f' textLength="{letters * n.size:.2f}"' if letters else ""
    return (
        f'<text transform="translate({ORIGIN[0] + n.x:.3f} {ORIGIN[1] - n.y:.3f}){back} '
        f'rotate({-n.angle:g})" y="{n.size / 2:.2f}" font-size="{1.4 * n.size:.2f}" '
        f'fill="{colour}" font-family="sans-serif" text-anchor="{anchor}" '
        f'lengthAdjust="spacingAndGlyphs"{exact}>{escape(n.text)}</text>'
    )


def colour_of(chip: PlacedChip) -> str:
    """The colour of the body of a part."""
    return next((c for k, c in BODIES.items() if chip.footprint.startswith(k)), "#17191c")


def _body(chip: PlacedChip, first: tuple[float, float] | None) -> list[str]:
    """The block of a part, with a dot next to its pin 1 when it has more than two."""
    assert chip.extent is not None
    x0, y0, x1, y1 = chip.extent
    out = [
        f'<rect x="{ORIGIN[0] + x0:.3f}" y="{ORIGIN[1] - y1:.3f}" width="{x1 - x0:.3f}" '
        f'height="{y1 - y0:.3f}" rx="0.15" fill="{colour_of(chip)}" opacity="0.92"/>'
    ]
    if first is not None and len(chip.pins) > 2 and not chip.footprint.startswith("Connector"):
        r = min(x1 - x0, y1 - y0) * 0.07 + 0.08
        cx = min(max(first[0], ORIGIN[0] + x0 + 2.2 * r), ORIGIN[0] + x1 - 2.2 * r)
        cy = min(max(first[1], ORIGIN[1] - y1 + 2.2 * r), ORIGIN[1] - y0 - 2.2 * r)
        out.append(f'<circle cx="{cx:.3f}" cy="{cy:.3f}" r="{r:.3f}" fill="#ffffff"/>')
    return out
