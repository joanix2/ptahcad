"""Draw the tracks of a board, then its copper areas (ADR-033).

1. The rules of the house and one class of nets per width are written in the KiCad project.
2. KiCad adds the ground plane and writes the file of the router (Specctra DSN).
3. Freerouting joins every pad, in several ways at the same time (``ways``). The ground plane
   is never cut by a track. The layer of the supplies only takes supplies in some of the ways;
   the tracks are wide in some and fine in others, which leaves more room to the areas.
4. The nets that carry a current get copper areas and more vias (``pour``).
5. KiCad fills the areas and checks its design rules.

A router is a gambler: a part moved by a tenth of a millimetre may double what the copper
loses. So each way that joins the most pads is drawn to the end and examined, and the best
board is kept, not the first one.

Nothing is hidden: a connection left to draw or a broken rule is in the report, and the
order is refused by the verdict.
"""

from __future__ import annotations

import json
import math
import os
import re
import shutil
import subprocess
from collections.abc import Callable, Mapping
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, field
from importlib.resources import files
from itertools import cycle, pairwise
from pathlib import Path
from typing import Any

from ptahcad.electronics import tools
from ptahcad.electronics.copper import examine
from ptahcad.electronics.job import Job
from ptahcad.electronics.pour import area, cooling, needed_widths, pour
from ptahcad.electronics.rules import Fab, Layers
from ptahcad.pcb.kicad import ORIGIN
from ptahcad.pcb.kicad_run import kicad_python
from ptahcad.pcb.make import BoardModel
from ptahcad.pcb.sexpr import read_session

CLEANINGS = 3  # times the vias that join nothing are taken away
WIDEST = 0.8  # mm: the tracks only join the pads, the copper areas do the rest
FINE = 0.3  # mm, the widest one when the board is too crowded
CLASS_WIDTHS = (0.2, FINE, 0.45, 0.6, WIDEST)
ALONG = ("horizontal", "vertical")
VIA, CHEAP = 50, 30  # what the router pays for a via, usually and when it may make more
CUT = 3.0  # what a track costs on a plane it shares with the ground, 1 anywhere else
WIDENINGS = 2  # times the areas are drawn again, for the nets that lose too many volts
SPARE = 1.3  # how much wider than needed they are drawn then
MOST = 8.0  # times the width first planned


class RouteError(Exception):
    """An outside program is missing or failed."""


@dataclass(frozen=True, slots=True)
class Way:
    """How the tracks are drawn."""

    signals: tuple[str, ...]  # the layers that they may use
    widest: float  # mm
    vias: int = VIA  # what one costs
    first: str = ALONG[0]  # where the tracks of the top go, when those of the bottom cross them
    against: float = 1.0  # what it costs to go the other way


def ways(layers: Layers) -> list[Way]:
    """The ways to try, which must be really different: no one of them is always the best."""
    everywhere = tuple(k for k in layers.copper if k not in layers.ground)
    if layers.shared:  # two layers: no other one to give to the signals
        return [
            Way(everywhere, FINE),
            Way(everywhere, FINE, vias=CHEAP),
            Way(everywhere, FINE, first=ALONG[1], against=1.5),
            Way(everywhere, WIDEST),
        ]
    kinds = dict.fromkeys((layers.signal, everywhere))
    return [Way(signals, widest) for signals in kinds for widest in (WIDEST, FINE)]


@dataclass(slots=True)
class Routed:
    board: Path
    unconnected: int
    rules: dict[str, int]
    details: list[str]
    copper: dict[str, Any]
    tries: list[dict[str, Any]] = field(default_factory=list)

    @property
    def broken(self) -> dict[str, int]:
        """The rules that make a board wrong; the drawing of the legend is not one."""
        soft = ("silk_", "lib_", "text_", "via_dangling", "track_dangling", "isolated_copper")
        return {k: v for k, v in self.rules.items() if not k.startswith(soft)}


def kicad_side(action: str, *paths: Path, given: Mapping[str, str] | None = None) -> dict[str, Any]:
    """Run :mod:`ptahcad.electronics.kicad_side` in KiCad's Python and read its report."""
    python = kicad_python()
    if python is None:
        raise RouteError("KiCad is not installed")
    script = str(files("ptahcad.electronics").joinpath("kicad_side.py"))
    done = subprocess.run(
        [python, "-I", script, action, *(str(p) for p in paths)],
        capture_output=True,
        text=True,
        timeout=600,
        check=False,
        env={**os.environ, **(given or {})},
    )
    _, mark, text = done.stdout.partition("\n@@")
    if done.returncode != 0 or not mark:
        lines = done.stderr.strip().splitlines() or ["no report"]
        raise RouteError(f"KiCad failed ({action}): {lines[-1]}")
    report: dict[str, Any] = json.JSONDecoder().raw_decode(text)[0]
    return report


def net_classes(widths: dict[str, float], fab: Fab, ground: str | None) -> dict[str, list[str]]:
    """Nets by class of width: the nets that carry a current, the others left out."""
    classes: dict[str, list[str]] = {}
    for net, width in sorted(widths.items()):
        if net == ground or width <= fab.track:
            continue
        drawn = next((w for w in CLASS_WIDTHS if w >= width), WIDEST)
        classes.setdefault(f"Width{round(drawn * 1000)}", []).append(net)
    if ground is not None:
        classes["Ground"] = [ground]
    return classes


def _class_width(name: str) -> float:
    return CLASS_WIDTHS[1] if name == "Ground" else int(name.removeprefix("Width")) / 1000


def project(fab: Fab, classes: dict[str, list[str]], name: str) -> dict[str, Any]:
    """The KiCad project of the board: rules of the house and classes of nets."""

    def one(title: str, width: float) -> dict[str, Any]:
        return {
            "name": title,
            "clearance": fab.gap,
            "track_width": width,
            "via_diameter": fab.via,
            "via_drill": fab.drill,
            "bus_width": 12,
            "wire_width": 6,
            "line_style": 0,
            "diff_pair_gap": fab.gap,
            "diff_pair_via_gap": 0.25,
            "diff_pair_width": fab.track,
            "microvia_diameter": 0.3,
            "microvia_drill": 0.1,
            "pcb_color": "rgba(0, 0, 0, 0.000)",
            "schematic_color": "rgba(0, 0, 0, 0.000)",
        }

    rules = {
        "min_clearance": fab.least_gap,
        "min_track_width": fab.least_track,
        "min_via_diameter": fab.least_via,
        "min_via_annular_width": fab.ring,
        "min_through_hole_diameter": fab.thinnest_drill,
        "min_copper_edge_clearance": fab.least_rim,
        "min_hole_clearance": fab.hole_copper,
        "min_hole_to_hole": fab.hole_gap,
        "min_resolved_spokes": 1,
        "min_text_height": 0.4,
        "min_text_thickness": 0.05,
        "min_silk_clearance": 0.0,
    }
    return {
        "board": {"design_settings": {"meta": {"version": 2}, "rules": rules}},
        "meta": {"filename": name, "version": 1},
        "net_settings": {
            "classes": [one("Default", fab.track)]
            + [one(c, max(_class_width(c), fab.track)) for c in classes],
            "meta": {"version": 3},
            "net_colors": None,
            "netclass_assignments": None,
            "netclass_patterns": [
                {"netclass": c, "pattern": n} for c, nets in classes.items() for n in nets
            ],
        },
    }


def _keep_off(dsn: str, layers: tuple[str, ...]) -> str:
    """Let the signals (the default class) use these layers only."""
    start = dsn.index("(class kicad_default")
    circuit = dsn.index("(circuit", start) + len("(circuit")
    return dsn[:circuit] + f"\n        (use_layer {' '.join(layers)})" + dsn[circuit:]


def _dearer(dsn: str, layers: Layers, way: Way) -> str:
    """Make a track cost more where it cuts a plane of the ground: it goes there to cross
    another one, not to travel, and the current finds its way back."""
    if not layers.shared:
        return dsn
    rules = []
    turns = cycle(ALONG if way.first == ALONG[0] else reversed(ALONG))
    for name, turn in zip(layers.signal, turns, strict=False):
        cost = CUT if name in layers.shared else 1.0
        rules.append(
            f"(layer_rule {name} (active on) (preferred_direction {turn})"
            f" (preferred_direction_trace_costs {cost})"
            f" (against_preferred_direction_trace_costs {cost * way.against}))"
        )
    at = dsn.index("(rule", dsn.index("(structure"))
    asked = "(autoroute_settings (fanout off) (autoroute on) (postroute on) (vias on)"
    costs = f"(via_costs {way.vias}) (plane_via_costs 5) (start_ripup_costs 100) (start_pass_no 1)"
    return "\n    ".join([dsn[:at] + asked, costs, *rules]) + ")\n    " + dsn[at:]


def _spared(dsn: str, spots: list[tuple[str, tuple[float, float]]], fab: Fab) -> str:
    """Keep the tracks out of the way of the vias that will cool the chips, on every layer but
    the one of their pad."""
    radius, layers = fab.via / 2 + fab.gap, _drawn(dsn)
    return _kept(dsn, [_disc(k, *at, radius) for own, at in spots for k in layers if k != own])


def _edged(dsn: str, model: BoardModel, fab: Fab) -> str:
    """Keep the tracks out from under the screws, and as far from the edges of the board as the
    house asks: the router only knows the gap between two tracks."""
    layers = _drawn(dsn)
    out = []
    for x, y, hole in model.holes:
        for k, layer in enumerate(layers):
            head = model.heads if k in (0, len(layers) - 1) else 0.0
            radius = max(hole + fab.rim, head) - fab.gap
            out.append(_disc(layer, ORIGIN[0] + x, ORIGIN[1] - y, radius))
    half = fab.rim - fab.gap
    rings = (model.outline, *model.cutouts) if half > 0 else ()
    out += [
        f'(keepout "" (polygon {layer} 0 {_band(a, b, half)}))'
        for ring in rings
        for a, b in pairwise((*ring, ring[0]))
        for layer in layers
    ]
    return _kept(dsn, out)


def _band(a: tuple[float, float], b: tuple[float, float], half: float) -> str:
    """The rectangle that covers a line of the board, ``half`` mm around it, for the router."""
    long = math.dist(a, b) or 1.0
    ux, uy = half * (b[0] - a[0]) / long, half * (b[1] - a[1]) / long
    corners = [
        (a[0] - ux - uy, a[1] - uy + ux),
        (b[0] + ux - uy, b[1] + uy + ux),
        (b[0] + ux + uy, b[1] + uy - ux),
        (a[0] - ux + uy, a[1] - uy - ux),
    ]
    spots = [(ORIGIN[0] + x, y - ORIGIN[1]) for x, y in (*corners, corners[0])]
    return " ".join(f"{x * 1000:g} {y * 1000:g}" for x, y in spots)


def _drawn(dsn: str) -> list[str]:
    """The layers that take tracks, from the top to the bottom."""
    return re.findall(r"\(layer (\S+)\s+\(type signal\)", dsn)


def _disc(layer: str, x: float, y: float, radius: float) -> str:
    return f'(keepout "" (circle {layer} {2000 * radius:g} {x * 1000:g} {-y * 1000:g}))'


def _kept(dsn: str, places: list[str]) -> str:
    """The file of the router with more places that no track may cross."""
    at = dsn.index("(rule", dsn.index("(structure"))
    return dsn[:at] + "".join(f"{place}\n    " for place in places) + dsn[at:]


def _narrowed(dsn: str, most: float) -> str:
    """No track wider than ``most`` mm: they turn more easily, and the areas do the rest."""

    def width(found: re.Match[str]) -> str:
        return f"(width {min(float(found.group(1)), most * 1000):g})"

    return re.sub(r"\(width ([\d.]+)\)", width, dsn)


def freerouting(dsn: Path, session: Path, *, passes: int, seconds: int) -> dict[str, Any]:
    """Run Freerouting without its window, its server or its statistics."""
    java, jar = tools.java(), tools.freerouting()
    if java is None or jar is None:
        raise RouteError("Freerouting or its Java is not installed (see ptahcad doctor)")
    hidden = {"JAVA_TOOL_OPTIONS", "_JAVA_OPTIONS"}
    environment = {k: v for k, v in os.environ.items() if k not in hidden}
    limit = f"{seconds // 3600:02d}:{seconds // 60 % 60:02d}:{seconds % 60:02d}"
    options = {
        "gui.enabled": "false",
        "api_server.enabled": "false",
        "usage_and_diagnostic_data.disable_analytics": "true",
        "router.autorouter.max_passes": str(passes),
        "router.max_threads": "1",  # it does not use more: other ways are tried beside
        "router.optimizer.enabled": "false",  # it moves tracks for minutes and gains nothing
        "router.fanout.enabled": "false",  # it drills a hundred vias before drawing anything
        "router.neck_width_um": "200",
        "router.automatic_neckdown": "true",
        "router.job_timeout": limit,
    }
    done = subprocess.run(
        [java, "-Djava.awt.headless=true", "-jar", jar]
        + [f"--{k}={v}" for k, v in options.items()]
        + ["-de", str(dsn), "-do", str(session)],
        capture_output=True,
        text=True,
        timeout=seconds + 120,
        check=False,
        env=environment,
    )
    log = done.stdout + done.stderr
    if not session.exists():
        raise RouteError("Freerouting wrote no result: " + (log.strip().splitlines() or ["?"])[-1])
    found = re.findall(r"\((\d+) unrouted and (\d+) violations\)", log)
    return {"left": int(found[-1][0]) if found else None, "passes": len(found)}


def _order(**given: Any) -> str:
    order: dict[str, Any] = {
        "plane_layers": [],
        "mask": 0.0,
        "origin": list(ORIGIN),
        "areas": [],
        "labels": [],
        "tracks": [],
        "vias": [],
        "pads": [],
        "texts": [],
    }
    return json.dumps({**order, **given})


def route(
    job: Job,
    placed: Path,
    out: Path,
    *,
    passes: int = 25,
    seconds: int = 240,
    texts: list[dict[str, Any]] | None = None,
) -> Routed:
    """Route ``placed`` (a KiCad board with its footprints and nets) into ``out``."""
    layers, ground = job.layers, job.ground
    classes = net_classes(needed_widths(job), job.fab, ground)
    work = out.parent / "work"
    work.mkdir(parents=True, exist_ok=True)
    start = work / f"{out.stem}-start.kicad_pcb"
    start.write_text(placed.read_text(encoding="utf-8"), encoding="utf-8")
    sheet = json.dumps(project(job.fab, classes, out.stem + ".kicad_pro"), indent=2)
    start.with_suffix(".kicad_pro").write_text(sheet, encoding="utf-8")
    ready, dsn, order = work / "ready.kicad_pcb", work / "route.dsn", work / "order.json"
    planes = [*layers.ground, *layers.shared] if ground is not None else []
    corners = _corners(job.model, job.fab.rim)
    order.write_text(
        _order(
            plane_layers=list(layers.ground) if ground is not None else [],
            mask=job.fab.mask,
            areas=[area(str(ground), k, [corners], 0, job.fab) for k in planes],
        ),
        encoding="utf-8",
    )
    before = kicad_side("prepare", start, order, ready, dsn)
    if not before["exported"]:
        raise RouteError("KiCad could not write the file of the router")
    ready.with_suffix(".kicad_pro").write_text(sheet, encoding="utf-8")
    spots, asked = cooling(job, before["copper"]["pads"]), dsn.read_text(encoding="utf-8")

    def attempt(k: int, way: Way) -> tuple[Way, Path, int]:
        one, session = work / f"route{k}.dsn", work / f"route{k}.ses"
        session.unlink(missing_ok=True)
        text = _spared(_dearer(asked, layers, way), spots, job.fab)
        text = _narrowed(_edged(text, job.model, job.fab), way.widest)
        one.write_text(_keep_off(text, way.signals), encoding="utf-8")
        left = freerouting(one, session, passes=passes, seconds=seconds)["left"]
        return way, session, 10**6 if left is None else left

    def finish(k: int, session: Path) -> Routed:
        """The board of a way, in a folder of its own: KiCad reads the rules beside it."""
        board = work / f"way{k}" / out.name
        board.parent.mkdir(exist_ok=True)

        def draw(wider: Mapping[str, float]) -> Routed:
            copper = dict(before["copper"])
            return complete(
                job, ready, session, copper, board, sheet=sheet, texts=texts, wider=wider
            )

        return widened(job, draw)

    with ThreadPoolExecutor(max_workers=os.cpu_count() or 1) as pool:
        tries = list(pool.map(attempt, *zip(*enumerate(ways(layers)), strict=True)))
        least = min(left for *_, left in tries)
        kept = [(k, session) for k, (_, session, left) in enumerate(tries) if left == least]
        boards = list(pool.map(finish, *zip(*kept, strict=True)))
    wrongs = [faults(job, done) for done in boards]
    done = boards[wrongs.index(min(wrongs))]
    for made in done.board.parent.iterdir():
        shutil.copyfile(made, out.parent / made.name)
    done.board = out
    judged = dict(zip((k for k, _ in kept), wrongs, strict=True))
    done.tries = [
        {**asdict(way), "left": left, "faults": judged.get(k)}
        for k, (way, _, left) in enumerate(tries)
    ]
    return done


def faults(job: Job, done: Routed) -> tuple[float, ...]:
    """What is wrong with a drawn board, the worst first: the pads that nothing joins, the
    broken rules, how much too many volts its nets lose, then its heat."""
    copper = examine(job, done.copper)
    lost = sum(max(n.volts / job.drop(n.net) - 1, 0) for n in copper.nets)
    broken = sum(done.broken.values())
    return done.unconnected + len(copper.islands), broken, round(lost, 2), round(copper.hottest, 1)


def widened(job: Job, draw: Callable[[Mapping[str, float]], Routed]) -> Routed:
    """Draw the areas, then once or twice again, wider for the nets that lose more volts than
    the review accepts: a track goes a longer way than the areas were planned for."""
    done = draw({})
    lost = _losses(job, done)
    wider: dict[str, float] = {}
    for _ in range(WIDENINGS):
        if not lost:
            break
        kept = done.board.read_bytes()
        wider |= {n: min(wider.get(n, 1.0) * k * SPARE, MOST) for n, k in lost.items()}
        again = draw(wider)
        left = _losses(job, again)
        if again.unconnected > done.unconnected or sum(left.values()) >= sum(lost.values()):
            done.board.write_bytes(kept)
            break
        done, lost = again, left
    return done


def _losses(job: Job, done: Routed) -> dict[str, float]:
    """The nets that lose too many volts, and how many times too many."""
    found = {n.net: n.volts / job.drop(n.net) for n in examine(job, done.copper).nets}
    return {n: k for n, k in found.items() if k > 1}


def complete(
    job: Job,
    ready: Path,
    session: Path,
    copper: dict[str, Any],
    out: Path,
    *,
    sheet: str,
    texts: list[dict[str, Any]] | None = None,
    wider: Mapping[str, float] | None = None,
) -> Routed:
    """The tracks of a session, then the copper areas and their vias, filled and checked."""
    drawn, holes = read_session(session)
    copper["tracks"] = [
        {"net": t.net, "layer": t.layer, "width": t.width, "a": list(a), "b": list(b)}
        for t in drawn
        for a, b in pairwise(t.points)
    ]
    copper["vias"] = [
        {"net": v.net, "x": v.x, "y": v.y, "diameter": v.diameter, "drill": v.drill} for v in holes
    ]
    more = pour(job, copper, wider)
    order = out.with_suffix(".json")
    out.with_suffix(".kicad_pro").write_text(sheet, encoding="utf-8")
    vias = more.vias
    for _ in range(CLEANINGS):
        order.write_text(
            _order(
                tracks=copper["tracks"],
                vias=[*copper["vias"], *vias],
                areas=more.areas,
                pads=more.pads,
                texts=texts or [],
            ),
            encoding="utf-8",
        )
        done = kicad_side("finish", ready, order, out)
        loose = _dangling(done["details"])
        kept = [v for v in vias if (v["x"], v["y"]) not in loose]
        if len(kept) == len(vias):
            break
        vias = kept
    return Routed(out, done["unconnected"], done["rules"], done["details"], done["copper"])


def _dangling(details: list[str]) -> set[tuple[float, float]]:
    """Where KiCad saw a via that joins nothing: the areas left less copper than expected."""
    found = set()
    for text in details:
        if text.startswith("[via_dangling]"):
            found |= {(float(x), float(y)) for x, y in re.findall(r"@\((\S+) mm, (\S+) mm\)", text)}
    return found


def _corners(model: BoardModel, edge: float) -> list[list[float]]:
    """The box of the board in KiCad's frame, ``edge`` mm inside its rim."""
    left, bottom, right, top = model.extent
    x0, y0, x1, y1 = ORIGIN[0] + left, ORIGIN[1] - top, ORIGIN[0] + right, ORIGIN[1] - bottom
    return [
        [x0 + edge, y0 + edge],
        [x1 - edge, y0 + edge],
        [x1 - edge, y1 - edge],
        [x0 + edge, y1 - edge],
    ]
