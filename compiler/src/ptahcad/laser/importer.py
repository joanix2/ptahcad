"""From the browser box generator's ``parametres.json`` to a ``.ptah`` program.

The generator (``box-generator/index.html``) saves its form as JSON, with short
keys (``L``, ``W``, ``H``, ``meas``, ``t``, ``mode``, ...). ``box_program`` turns
that into a call of the box library (``stdlib/laser/box.ptah``, ADR-022), the
box assembled as a part, a ``laser_cut`` of its plates, and the printed knob
when the lid has a handle hole.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

_LIDS = {"tray": "tray", "living": "living", "metal": "metal", "closed": "closed", "open": "open"}

_KNOB = """
// The knob comes in two printed parts glued together through the lid hole:
// a ball on a flared neck above, a washer with a stem below. Both print flat
// side down without supports. Sketch x is the radius, sketch y the height.

// Top part: flange, cone tangent to the ball, socket for the stem.
sketch ball_profile {
    let socket_radius = hole_diameter / 2 - clearance / 2 + 0.1mm   // glue gap

    point p0 = (0mm, 4mm)
    point p1 = (2mm, 4mm)
    point p2 = (2mm, 0mm)
    point p3 = (7mm, 0mm)
    point p4 = (7mm, 2mm)
    point n1 = (5mm, 2mm)
    point n2 = (9mm, 12mm)
    point c = (0mm, 16mm)
    point top = (0mm, 26mm)

    edge socket_end = line(p0, p1)
    edge socket = line(p1, p2)
    edge base = line(p2, p3)
    edge rim = line(p3, p4)
    edge shoulder = line(p4, n1)
    edge neck = line(n1, n2)
    edge ball = arc(c, n2, top)
    edge axis = line(top, p0)

    constrain p0.x == 0mm
    constrain p2.y == 0mm
    constrain c.x == 0mm
    constrain horizontal(socket_end)
    constrain vertical(socket)
    constrain horizontal(base)
    constrain vertical(rim)
    constrain horizontal(shoulder)
    constrain vertical(axis)
    constrain length(socket_end) == socket_radius
    constrain length(socket) == 4mm
    constrain p3.x == 7mm
    constrain length(rim) == 2mm
    constrain n1.x == 5mm
    constrain tangent(neck, ball)
    constrain radius(ball) == 10mm
    constrain c.y == 16mm
}

// Bottom part, inside the lid: a washer whose stem crosses the plywood and
// stops 0.2 mm short of the bottom of the socket.
sketch washer_profile {
    let stem_radius = hole_diameter / 2 - clearance / 2

    point o = (0mm, 0mm)
    point w1 = (7mm, 0mm)
    point w2 = (7mm, 2.5mm)
    point s1 = (2mm, 2.5mm)
    point s2 = (2mm, 9mm)
    point tip = (0mm, 9mm)

    edge base = line(o, w1)
    edge rim = line(w1, w2)
    edge face = line(w2, s1)
    edge stem = line(s1, s2)
    edge stem_end = line(s2, tip)
    edge axis = line(tip, o)

    constrain o.x == 0mm
    constrain o.y == 0mm
    constrain horizontal(base)
    constrain vertical(rim)
    constrain horizontal(face)
    constrain vertical(stem)
    constrain horizontal(stem_end)
    constrain vertical(axis)
    constrain length(base) == 7mm
    constrain length(rim) == 2.5mm
    constrain length(stem_end) == stem_radius
    constrain length(stem) == plywood + 4mm - 0.2mm
}

part knob {
    material = PLA
    geometry = revolve(ball_profile, 360deg)
}

part knob_washer {
    material = PLA
    geometry = revolve(washer_profile, 360deg)
}
"""


def _g(value: Any) -> str:
    """A number as the generator prints it: no trailing zeros."""
    out = f"{float(value):.4f}".rstrip("0").rstrip(".")
    return "0" if out in {"", "-0"} else out


def _mm(value: Any) -> str:
    return _g(value) + "mm"


def _name(text: str) -> str:
    cleaned = re.sub(r"[^a-z0-9_]", "_", text.lower()).strip("_") or "boite"
    return cleaned if cleaned[0].isalpha() else "boite_" + cleaned


def _shown(name: str, mode: str) -> list[str]:
    """The box to look at: a case and a hinged lid when the lid opens, else one part."""
    if mode not in {"tray", "metal"}:
        return [
            "// The box closed, to look at; its plates, nested on sheets.",
            f"part {name}_assembled {{ geometry = {name}.assembled }}",
        ]
    return [
        "// The case and its lid, joined on the hinge line; its plates, nested on sheets.",
        f"part {name}_body {{",
        f"    geometry = {name}.body",
        "    interface foot = mount(axis = (0, 0, -1))",
        f"    interface hinge = shaft(origin = {name}.hinge, axis = (-1, 0, 0), xaxis = (0, 0, 1))",
        "}",
        "",
        f"part {name}_lid {{",
        f"    geometry = {name}.lid",
        f"    interface hinge = bore(origin = {name}.hinge, axis = (1, 0, 0), xaxis = (0, 0, 1))",
        "}",
        "",
        f"assembly {name}_assembled {{",
        f"    instance body = {name}_body",
        f"    instance lid = {name}_lid",
        "    ground body.foot",
        "    joint opening = revolute(body.hinge, lid.hinge, (0deg, 110deg))",
        "}",
    ]


def box_program(params: Mapping[str, Any], name: str = "coffret") -> str:
    """The ``.ptah`` source of the box described by the generator's JSON."""
    p = dict(params)
    name = _name(name)
    mode = _LIDS.get(str(p.get("mode", "tray")), "tray")
    grip = str(p.get("grip", "notch" if p.get("notch") else "none"))
    if grip not in {"hole", "notch", "none"}:
        grip = "none"
    size = ", ".join(_mm(p.get(k, 100)) for k in ("L", "W", "H"))
    inside = "false" if p.get("meas") == "ext" else "true"
    args = [f"({size})", "t = plywood", f"inside = {inside}", f"finger = {_mm(p.get('fw', 10))}"]
    if mode == "tray":
        args.append(f"lid_height = {_mm(p.get('lh', 30))}")
    if mode in {"tray", "metal"}:
        args += [
            f"hinges = {round(float(p.get('hn', 2)))}",
            f"hinge_hole = {_mm(p.get('hd', 2.2))}",
            f"hinge_spacing = {_mm(p.get('hs', 10))}",
            f"hinge_offset = {_mm(p.get('he', 4))}",
        ]
    if mode == "living":
        args += [
            f"bend_radius = {_mm(p.get('R', 12))}",
            f"slit_pitch = {_mm(p.get('pitch', 1.6))}",
            f"slit_length = {_mm(p.get('cut', 20))}",
            f"slit_bridge = {_mm(p.get('bridge', 3))}",
        ]
    if p.get("win") and mode in {"tray", "metal", "closed"}:
        args += [
            f"window_margin = {_mm(p.get('wm', 30))}",
            f"window_radius = {_mm(p.get('wr', 8))}",
            f"plexi_overlap = {_mm(p.get('wo', 10))}",
        ]
    hole = grip == "hole" and mode != "open"
    if hole:
        args.append("handle_hole = hole_diameter")
        if round(float(p.get("ghn", 1))) != 1:
            args += [
                f"handle_holes = {round(float(p.get('ghn', 1)))}",
                f"handle_spacing = {_mm(p.get('ghs', 32))}",
            ]
    if grip == "notch" and mode in {"tray", "metal", "living"}:
        args += ["notch = true", f"notch_width = {_mm(p.get('nw', 30))}"]
    cut = [
        f"    parts = {name}.plates",
        "    thickness = plywood",
        f"    kerf = {_mm(p.get('kerf', 0.1))}",
        f"    sheet = ({_mm(p.get('sw', 420))}, {_mm(p.get('sh', 297))})",
        f"    gap = {_mm(p.get('gap', 3))}",
    ]
    if p.get("labels"):
        cut.append("    labels = true")
    measured = "outside" if p.get("meas") == "ext" else "inside"
    head = [
        "// Laser-cut box imported from the browser generator (parametres.json).",
        "// The box is drawn by the library laser.box, written in the language.",
        f"//   ptahcad build {name}.ptah --out build/{name}",
        f"module {name}",
        "",
        "import laser.box",
        "",
        f"param plywood: Length = {_mm(p.get('t', 3))}",
    ]
    if hole:
        head += [
            f"param hole_diameter: Length = {_mm(p.get('ghd', 4))}",
            "param clearance: Length = 0.2mm",
        ]
    call = (",\n" + " " * 8).join(args)
    body = [
        "",
        f"// Sizes are {measured} dimensions.",
        f"let {name} = box.{mode}(",
        f"        {call})",
        "",
        *_shown(name, mode),
        "",
        f"laser_cut {name}_cut {{",
        *cut,
        "}",
    ]
    text = "\n".join(head + body) + "\n"
    return text + _KNOB if hole else text
