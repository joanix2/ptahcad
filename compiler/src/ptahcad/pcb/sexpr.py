"""S-expressions: KiCad footprints, and the Specctra files (DSN, SES) of the router."""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

Tree = list["Tree | str"]
_TOKEN = re.compile(r'"((?:[^"\\]|\\.)*)"|([()])|([^\s()"]+)')
_VIA = re.compile(r"Via\[(\d+)-(\d+)\]_([\d.]+):([\d.]+)_um")


@dataclass(frozen=True, slots=True)
class Track:
    net: str
    layer: str
    width: float  # mm
    points: tuple[tuple[float, float], ...]  # mm, KiCad's frame (y down)


@dataclass(frozen=True, slots=True)
class Via:
    net: str
    x: float
    y: float
    diameter: float
    drill: float


def parse(text: str) -> Tree:
    """The first expression of the text, as nested lists."""
    text = text.replace('(string_quote ")', "")  # the one unbalanced quote of a DSN
    stack: list[Tree] = [[]]
    for quoted, bracket, word in _TOKEN.findall(text):
        if bracket == "(":
            stack.append([])
        elif bracket == ")":
            if len(stack) < 2:
                raise ValueError("unbalanced parenthesis")
            done = stack.pop()
            stack[-1].append(done)
        else:
            stack[-1].append(word or quoted)
    if len(stack) != 1 or not stack[0] or not isinstance(stack[0][0], list):
        raise ValueError("not an s-expression")
    return stack[0][0]


def children(tree: Tree, name: str) -> list[Tree]:
    return [c for c in tree if isinstance(c, list) and c and c[0] == name]


def child(tree: Tree, name: str) -> Tree | None:
    found = children(tree, name)
    return found[0] if found else None


def _numbers(items: Tree) -> list[float]:
    return [float(i) for i in items if isinstance(i, str)]


def session(text: str) -> tuple[list[Track], list[Via]]:
    """The tracks and vias of a routed session (SES), in mm, y down."""
    routes = child(parse(text), "routes")
    if routes is None:
        return [], []
    resolution = child(routes, "resolution")
    scale = 1e-3  # um
    if resolution is not None and len(resolution) > 2:
        unit = {"um": 1e-3, "mm": 1.0, "mil": 0.0254, "inch": 25.4}[str(resolution[1])]
        scale = unit / float(str(resolution[2]))
    tracks: list[Track] = []
    vias: list[Via] = []
    out = child(routes, "network_out") or []
    for net in children(out, "net"):
        name = str(net[1])
        for wire in children(net, "wire"):
            path = child(wire, "path")
            if path is None:
                continue
            values = _numbers(path[2:])
            points = tuple(
                (x * scale, -y * scale) for x, y in zip(values[1::2], values[2::2], strict=True)
            )
            tracks.append(Track(name, str(path[1]), values[0] * scale, points))
        for via in children(net, "via"):
            size = _VIA.search(str(via[1]))
            if size is None:
                raise ValueError(f"unknown via {via[1]}")
            x, y = _numbers(via[2:4])
            vias.append(
                Via(name, x * scale, -y * scale, float(size[3]) * 1e-3, float(size[4]) * 1e-3)
            )
    return tracks, vias


def read_session(path: Path) -> tuple[list[Track], list[Via]]:
    return session(path.read_text(encoding="utf-8"))
