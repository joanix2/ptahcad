"""A board in three dimensions, in one file that any viewer opens (glTF 2, ``.glb``), and a page
that shows it.

KiCad writes the board with its real tracks, and each part with the solid of its library, in
VRML 2 (``kicad_side.py solid``). This module reads the little of that language that KiCad
uses. A part that KiCad has no solid for is a box: the program says its size. The page is one
file too; it takes three.js from the network.
"""

from __future__ import annotations

import base64
import json
import math
import re
import struct
from collections.abc import Iterator
from dataclasses import dataclass, field, replace
from html import escape
from importlib import resources
from itertools import product
from pathlib import Path
from typing import Any

import numpy as np
from numpy.typing import NDArray

from ptahcad.electronics import tools
from ptahcad.electronics.legend import Name
from ptahcad.electronics.picture import callouts, colour_of
from ptahcad.electronics.route import kicad_side
from ptahcad.electronics.words import Words
from ptahcad.pcb.kicad import ORIGIN
from ptahcad.pcb.make import BoardModel, PlacedChip

Array = NDArray[Any]

NUMBERS = re.compile(r"\[([-+\d.eE,\s]*)\]")
TOKEN = re.compile(r'"[^"]*"|[{}\[\]]|[^\s,{}\[\]"]+')
NUMBER = re.compile(r"[-+]?\.?\d")
METALS = ("PIN", "MET")  # how the libraries of KiCad name what is made of metal
SHINING = 0.9  # what has no name and shines this much is metal too: the copper
REPAINTED = {(0.08, 0.2, 0.14): (0.04, 0.3, 0.17)}  # the varnish of KiCad is nearly black
UPRIGHT = np.array([[1, 0, 0, 0], [0, 0, 1, 0], [0, -1, 0, 0], [0, 0, 0, 1]], float)  # y up
FLOAT, SHORT, LONG = 5126, 5123, 5125  # the kinds of numbers of glTF
VERTICES, FACES = 34962, 34963
BOX = ((0, 1, 3, 2), (4, 6, 7, 5), (0, 4, 5, 1), (2, 3, 7, 6), (0, 2, 6, 4), (1, 5, 7, 3))


@dataclass(frozen=True, slots=True)
class Look:
    """What a surface looks like."""

    colour: tuple[float, ...]  # red, green, blue, and how much it hides what is behind
    metal: bool


@dataclass(frozen=True, slots=True, eq=False)
class Solid:
    """Triangles of one material."""

    look: Look
    points: Array
    faces: Array


@dataclass
class _Node:
    kind: str
    name: str = ""
    fields: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class Thing:
    """The board itself, or a part somewhere on it."""

    name: str
    place: Array  # 4 × 4
    solids: tuple[Solid, ...]


# ---- the board ------------------------------------------------------------------------------


def things_of(model: BoardModel, routed: Path, work: Path) -> list[Thing]:
    """The board, then its parts under their designators, in its own frame: millimetres, y to
    its top edge, z up from its top face."""
    written = work / f"{model.name}.wrl"
    said = kicad_side("solid", routed, written, given=tools.solids())
    board, *parts = read(written)
    left = iter(said["parts"])  # in the same order; those without a solid are not in the file
    named = [
        replace(p, name=next((r for r, file in left if file == p.name), p.name)) for p in parts
    ]
    drawn = {p.name for p in named}
    move = np.eye(4)
    move[:3, 3] = (-ORIGIN[0], ORIGIN[1], -model.thickness / 2)
    boxes = [_box(c, model.thickness) for c in model.chips if c.assembled and c.ref not in drawn]
    return [
        *(replace(t, place=move @ t.place) for t in (replace(board, name=model.name), *named)),
        *(b for b in boxes if b is not None),
    ]


def _box(chip: PlacedChip, thickness: float) -> Thing | None:
    """A part as the program knows it: its size, and the colour of its kind."""
    if chip.extent is None or chip.rise[0] == chip.rise[1]:
        return None
    x0, y0, x1, y1 = chip.extent
    under = thickness if chip.side == "bottom" else 0.0
    low, high = (z - under for z in chip.rise)
    corners = np.array(list(product((x0, x1), (y0, y1), (low, high))))
    faces = np.array([t for a, b, c, d in BOX for t in ((a, b, c), (a, c, d))])
    text = colour_of(chip)
    colour = tuple(int(text[k : k + 2], 16) / 255 for k in (1, 3, 5))
    return Thing(chip.ref, np.eye(4), (Solid(Look((*colour, 1.0), False), corners, faces),))


def page(model: BoardModel, legend: list[Name], solid: bytes, words: Words) -> str:
    """The page that shows a board: turn it, look under it, take its parts away."""
    labels = [
        {
            "text": n.text,
            "x": round(n.x, 3),
            "y": round(n.y, 3),
            "angle": n.angle,
            "anchor": anchor,
            "size": n.size,
            "side": side,
        }
        for side in ("top", "bottom")
        for n, anchor in callouts(list(model.chips), side, model.extent, legend)
    ]
    data = {
        "width": model.width,
        "height": model.height,
        "thickness": model.thickness,
        "labels": labels,
        "names": {c.ref: f"{c.ref} : {c.value}" for c in model.chips},
        "lost": words.say("view", "lost"),
    }
    size = {"width": model.width, "height": model.height, "layers": model.layers}
    values = {
        "lang": words.language,
        "title": escape(model.name.replace("_", " ").capitalize()),
        "size": escape(words.say("view", "size", {**size, "parts": len(model.chips)})),
        "board": json.dumps(data, ensure_ascii=False).replace("<", "\\u003c"),
        "solid": base64.b64encode(solid).decode(),
        **{k: escape(words.say("view", k)) for k in ("wait", "top", "bottom", "parts")},
    }
    text = resources.files("ptahcad.electronics").joinpath("view.html").read_text("utf-8")
    return re.sub(r"\{(\w+)\}", lambda m: values.get(m[1], m[0]), text)


# ---- what KiCad writes ----------------------------------------------------------------------


class _Reader:
    def __init__(self, text: str) -> None:
        self.arrays: list[str] = []
        text = re.sub(r"^\s*#.*$", "", text, flags=re.M)
        # The long lists of numbers are put aside: what is left is short.
        self.tokens = TOKEN.findall(NUMBERS.sub(self._aside, text))
        self.at = 0
        self.known: dict[str, _Node] = {}

    def _aside(self, found: re.Match[str]) -> str:
        self.arrays.append(found[1])
        return f" @{len(self.arrays) - 1} "

    def nodes(self) -> list[_Node]:
        out = []
        while self.at < len(self.tokens):
            out.append(self._node())
        return out

    def _next(self) -> str:
        self.at += 1
        return str(self.tokens[self.at - 1])

    def _node(self) -> _Node:
        word, name = self._next(), ""
        if word == "USE":
            return self.known[self._next()]
        if word == "DEF":
            name, word = self._next(), self._next()
        node = _Node(word, name)
        self.known[name] = node
        assert self._next() == "{", word
        while (key := self._next()) != "}":
            node.fields[key] = self._value()
        return node

    def _value(self) -> Any:
        first = self.tokens[self.at]
        if first == "[":
            self.at += 1
            out = []
            while self.tokens[self.at] != "]":
                out.append(self._node())
            self.at += 1
            return out
        if NUMBER.match(first):
            numbers = []
            while NUMBER.match(self.tokens[self.at]):
                numbers.append(float(self._next()))
            return numbers
        if first[0] == "@":
            self.at += 1
            return np.array(self.arrays[int(first[1:])].replace(",", " ").split(), float)
        if first[0] == '"' or first in ("TRUE", "FALSE"):
            return self._next().strip('"')
        return self._node()


def _placed(node: _Node) -> Array:
    """The matrix of a Transform: made larger, turned, then moved."""
    out = np.diag([*node.fields.get("scale", (1, 1, 1)), 1.0])
    if turn := node.fields.get("rotation"):
        x, y, z = np.array(turn[:3]) / max(math.hypot(*turn[:3]), 1e-9)
        c, s = math.cos(turn[3]), math.sin(turn[3])
        around = np.array([[0, -z, y], [z, 0, -x], [-y, x, 0]])
        matrix = np.eye(4)
        matrix[:3, :3] = np.eye(3) + s * around + (1 - c) * around @ around
        out = matrix @ out
    out[:3, 3] += node.fields.get("translation", (0, 0, 0))
    return out


def _look(node: _Node) -> Look:
    f = node.fields
    hides = 1 - f.get("transparency", [0])[0]
    metal = node.name.startswith(METALS) or (not node.name and f["shininess"][0] >= SHINING)
    colour = tuple(f["diffuseColor"])
    return Look((*REPAINTED.get(colour, colour), round(hides, 3)), metal)


def _solid(shape: _Node) -> Solid | None:
    """The triangles of a Shape; polygons are cut in fans."""
    geometry = shape.fields.get("geometry")
    if geometry is None:
        return None
    points = geometry.fields["coord"].fields["point"].reshape(-1, 3)
    marks = geometry.fields["coordIndex"].astype(np.int64)
    ends = np.flatnonzero(marks == -1)
    starts = np.concatenate(([0], ends[:-1] + 1))
    cut = [np.empty((0, 3), np.int64)]
    for size in np.unique(ends - starts):
        first = starts[ends - starts == size]
        for k in range(1, size - 1):
            cut.append(np.stack([marks[first], marks[first + k], marks[first + k + 1]], 1))
    faces = np.concatenate(cut)
    if not len(faces):
        return None
    points, same = np.unique(np.round(points, 5), axis=0, return_inverse=True)
    faces = same.reshape(-1)[faces]
    look = _look(shape.fields["appearance"].fields["material"])
    return Solid(look, points, faces)


def read(path: Path) -> list[Thing]:
    """The board first, then its parts in the order in which KiCad writes them."""
    known: dict[str, tuple[Solid, ...]] = {}
    board: list[Solid] = []
    parts: list[Thing] = []

    def solids(nodes: list[_Node], place: Array) -> Iterator[Solid]:
        for node in nodes:
            inner = place @ _placed(node) if node.kind == "Transform" else place
            if node.kind == "Shape" and (solid := _solid(node)):
                moved = solid.points @ inner[:3, :3].T + inner[:3, 3]
                yield Solid(solid.look, moved, solid.faces)
            elif node.kind == "Inline":
                url = node.fields["url"]
                if url not in known:
                    text = (path.parent / url).read_text(encoding="utf-8", errors="replace")
                    known[url] = tuple(solids(_Reader(text).nodes(), np.eye(4)))
                parts.append(Thing(Path(url).stem, inner, known[url]))
            else:
                yield from solids(node.fields.get("children", []), inner)

    board += solids(_Reader(path.read_text(encoding="utf-8")).nodes(), np.eye(4))
    return [Thing(path.stem, np.eye(4), tuple(board)), *parts]


# ---- what a viewer reads --------------------------------------------------------------------


def glb(things: list[Thing], unit: float = 0.001) -> bytes:
    """The file: 1 metre for 1, y up. ``unit``: the metres of what was read."""
    data = bytearray()
    views: list[dict[str, Any]] = []
    numbers: list[dict[str, Any]] = []
    looks: dict[Look, int] = {}
    shapes: dict[int, int] = {}  # the solids of a kind of part are written once
    meshes: list[dict[str, Any]] = []

    def store(values: Array, kind: int, target: int, form: str) -> int:
        view = {"buffer": 0, "byteOffset": len(data), "byteLength": values.nbytes}
        views.append({**view, "target": target})
        data.extend(values.tobytes() + bytes(-values.nbytes % 4))
        entry: dict[str, Any] = {
            "bufferView": len(views) - 1,
            "componentType": kind,
            "count": len(values),
            "type": form,
        }
        if form == "VEC3":
            entry["min"], entry["max"] = values.min(0).tolist(), values.max(0).tolist()
        numbers.append(entry)
        return len(numbers) - 1

    nodes = []
    for thing in things:
        if id(thing.solids) not in shapes:
            shapes[id(thing.solids)] = len(meshes)
            primitives = []
            for s in thing.solids:
                corners = store(s.points.astype("<f4"), FLOAT, VERTICES, "VEC3")
                few = len(s.points) < 2**16 - 1
                flat = s.faces.reshape(-1).astype("<u2" if few else "<u4")
                faces = store(flat, SHORT if few else LONG, FACES, "SCALAR")
                look = looks.setdefault(s.look, len(looks))
                primitives.append(
                    {"attributes": {"POSITION": corners}, "indices": faces, "material": look}
                )
            meshes.append({"primitives": primitives})
        matrix = [round(float(v), 7) for v in thing.place.T.reshape(-1)]
        nodes.append({"name": thing.name, "mesh": shapes[id(thing.solids)], "matrix": matrix})
    root = {"children": list(range(len(nodes))), "name": things[0].name}
    root["matrix"] = (UPRIGHT @ np.diag([unit, unit, unit, 1])).T.reshape(-1).tolist()
    text = {
        "asset": {"version": "2.0", "generator": "PtahCAD"},
        "scene": 0,
        "scenes": [{"nodes": [len(nodes)]}],
        "nodes": [*nodes, root],
        "meshes": meshes,
        "materials": [_material(look) for look in looks],
        "accessors": numbers,
        "bufferViews": views,
        "buffers": [{"byteLength": len(data)}],
    }
    said = json.dumps(text, separators=(",", ":")).encode()
    said += b" " * (-len(said) % 4)
    chunks = struct.pack("<II", len(said), 0x4E4F534A) + said
    chunks += struct.pack("<II", len(data), 0x004E4942) + bytes(data)
    return struct.pack("<4sII", b"glTF", 2, 12 + len(chunks)) + chunks


def _material(look: Look) -> dict[str, Any]:
    *colour, hides = look.colour
    out: dict[str, Any] = {
        "pbrMetallicRoughness": {
            "baseColorFactor": [*(round(_linear(c), 4) for c in colour), hides],
            "metallicFactor": 0.9 if look.metal else 0.0,
            "roughnessFactor": 0.35 if look.metal else 0.6,
        },
        "doubleSided": True,
    }
    if hides < 1:
        out["alphaMode"] = "BLEND"
    return out


def _linear(c: float) -> float:
    """A colour of a screen, as light."""
    return float(c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4)
