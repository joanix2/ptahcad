"""SVG sheets for xTool Creative Space and LightBurn: red cuts, blue engraving."""

from __future__ import annotations

from xml.sax.saxutils import escape

from ptahcad.laser.nest import Placed

CUT = "#FF0000"
ENGRAVE = "#0000FF"


def _n(v: float) -> str:
    out = f"{v:.3f}".rstrip("0").rstrip(".")
    return "0" if out in {"-0", ""} else out


def _path(points: list[tuple[float, float]]) -> str:
    return "M" + "L".join(f"{_n(x)} {_n(y)}" for x, y in points) + "Z"


def placed_path(p: Placed) -> str:
    """Outline, cut-outs and holes of one placed panel, as one SVG path."""
    d = _path([p.to_sheet(q) for q in p.item.poly])
    for cut in p.item.cuts:
        d += _path([p.to_sheet(q) for q in cut])
    for x0, y0, x1, y1 in p.item.slits:  # living hinge: open cuts, no kerf offset
        a, b = p.to_sheet((x0, y0)), p.to_sheet((x1, y1))
        d += f"M{_n(a[0])} {_n(a[1])}L{_n(b[0])} {_n(b[1])}"
    for h in p.item.holes:
        cx, cy = p.to_sheet((h.x, h.y))
        r = _n(h.r)
        d += (
            f"M{_n(cx - h.r)} {_n(cy)}a{r} {r} 0 1 0 {_n(2 * h.r)} 0"
            f"a{r} {r} 0 1 0 {_n(-2 * h.r)} 0Z"
        )
    return d


def sheet_svg(placed: list[Placed], sheet: tuple[float, float], *, labels: bool) -> str:
    """One sheet: engraved areas first (filled), then the cuts."""
    width, height = sheet
    body = []
    for p in placed:
        if p.item.marks:
            d = "".join(_path([p.to_sheet(q) for q in mark]) for mark in p.item.marks)
            body.append(f'<path d="{d}" fill="{ENGRAVE}" fill-rule="evenodd" stroke="none"/>')
    for p in placed:
        body.append(f'<path d="{placed_path(p)}" fill="none" stroke="{CUT}" stroke-width="0.1"/>')
        if labels:
            x0, y0, x1, y1 = p.item.bounds
            cx, cy = p.to_sheet(((x0 + x1) / 2, (y0 + y1) / 2))
            body.append(
                f'<text x="{_n(cx)}" y="{_n(cy)}" font-family="Arial" font-size="5" '
                f'text-anchor="middle" fill="{ENGRAVE}">{escape(p.item.panel.name)}</text>'
            )
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{_n(width)}mm" '
        f'height="{_n(height)}mm" viewBox="0 0 {_n(width)} {_n(height)}">'
        + "".join(body)
        + "</svg>\n"
    )
