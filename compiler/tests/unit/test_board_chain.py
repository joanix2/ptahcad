"""The chain from a placed board to its files (ADR-033), KiCad and the router played by fakes:
copper areas, voltage lost and heat against hand calculations, verdict, files on the disk."""

from __future__ import annotations

import json
import math
import re
from dataclasses import replace
from itertools import pairwise
from pathlib import Path
from typing import Any

import pytest
from scipy import ndimage

from ptahcad.api import check_source, orders
from ptahcad.electronics import fabfiles, route, stock, tools
from ptahcad.electronics import order as order_module
from ptahcad.electronics.copper import examine
from ptahcad.electronics.job import Job, job_of
from ptahcad.electronics.order import Order, order
from ptahcad.electronics.picture import svg
from ptahcad.electronics.pour import cooling, flows, pour
from ptahcad.electronics.raster import Grid, grid_for
from ptahcad.electronics.route import Routed, RouteError, net_classes, project
from ptahcad.electronics.rules import HOTTER, SIGMA, layers_of, width_for
from ptahcad.electronics.words import Words
from ptahcad.pcb.footprints import Pad
from tests.unit.test_electronics import model, pads_of, part, source

LAYERS = ["F.Cu", "B.Cu"]


def square(x: float, y: float, w: float, h: float) -> list[dict[str, Any]]:
    a, b = w / 2, h / 2
    return [
        {"outline": [[x - a, y - b], [x + a, y - b], [x + a, y + b], [x - a, y + b]], "holes": []}
    ]


def pad(ref: str, number: str, net: str, x: float, y: float, **more: Any) -> dict[str, Any]:
    return {
        "ref": ref,
        "number": number,
        "net": net,
        "x": x,
        "y": y,
        "hole": [0.0, 0.0],
        "plated": True,
        "layers": ["F.Cu"],
        "shape": square(x, y, more.pop("w", 1.0), more.pop("h", 1.0)),
        **more,
    }


def track(net: str, a: tuple[float, float], b: tuple[float, float], width: float) -> dict[str, Any]:
    return {"net": net, "layer": "F.Cu", "width": width, "a": list(a), "b": list(b)}


def copper(tracks: list[dict[str, Any]], **more: Any) -> dict[str, Any]:
    """The board of `source()` in KiCad's frame: its middle at (100, 100), y down."""
    through = {"hole": [1.0, 1.0], "layers": LAYERS, "w": 1.6, "h": 1.6}
    return {
        "layers": LAYERS,
        "pads": [
            pad("J1", "1", "VCC", 93.0, 100.0, **through),
            pad("J1", "2", "GND", 93.0, 102.54, **through),
            pad("U1", "1", "VCC", 102.0, 98.0),
            pad("U1", "2", "GND", 102.0, 100.0),
            pad("C1", "1", "VCC", 103.5, 96.6, w=0.5, h=0.6),
            pad("C1", "2", "GND", 104.5, 96.6, w=0.5, h=0.6),
        ],
        "tracks": tracks,
        "vias": [],
        "areas": [],
        "edge": square(100.0, 100.0, 20.0, 12.0),
        **more,
    }


WIRES = [
    track("VCC", (93.0, 100.0), (102.0, 98.0), 0.3),
    track("VCC", (102.0, 98.0), (103.5, 96.6), 0.3),
    track("GND", (93.0, 102.54), (102.0, 100.0), 0.3),
    track("GND", (102.0, 100.0), (104.5, 96.6), 0.3),
]


PLANE = [{"net": "GND", "layer": "B.Cu", "shape": square(100.0, 100.0, 19.0, 11.0)}]


def job(**changes: str) -> Job:
    return job_of(model(source(**changes)))


# ---- physics ------------------------------------------------------


def test_voltage_lost_in_a_track() -> None:
    """The sheet solver against R = L / (sigma w t), for a straight track of 9 mm x 1 mm."""
    made = copper([track("VCC", (93.0, 100.0), (102.0, 100.0), 1.0)])
    made["pads"] = [
        pad("J1", "1", "VCC", 93.0, 100.0, w=0.4, h=1.0),
        pad("U1", "1", "VCC", 102.0, 100.0, w=0.4, h=1.0),
    ]
    report = examine(job(AMPS="1A"), made)
    vcc = next(n for n in report.nets if n.net == "VCC")
    ohms = HOTTER / SIGMA * 9.0 / (1.0 * 0.035)
    assert vcc.volts == pytest.approx(ohms * 1.0, rel=0.06)
    assert vcc.watts == pytest.approx(ohms * 1.0, rel=0.06)
    assert vcc.density == pytest.approx(1.0, rel=0.3)  # A/mm; the edges are half pixels


def test_two_layers_share_the_current() -> None:
    tracks = [track("VCC", (93.0, 100.0), (102.0, 98.0), 1.0)]
    one = examine(job(AMPS="1A"), copper(tracks))
    both = [*tracks, {**tracks[0], "layer": "B.Cu"}]
    holes = [
        {"net": "VCC", "x": x, "y": y, "diameter": 0.5, "drill": 0.3}
        for x, y in ((94.5, 99.67), (101.5, 98.11))
    ]
    two = examine(job(AMPS="1A"), copper(both, vias=holes))
    assert "U1.1" not in one.islands
    assert two.nets[0].volts < 0.8 * one.nets[0].volts


def test_temperature_of_a_board() -> None:
    """All the power leaves through both faces: the mean rise is P / (2 h S)."""
    asked = job(AMPS="20mA")  # 0.1 W in U1
    report = examine(asked, copper(WIRES, areas=PLANE))
    mean = 0.1 / (2 * asked.review.air * 20e-3 * 12e-3)
    assert report.temperature is not None
    assert report.grid is not None
    rise = report.temperature - asked.review.ambient
    i0, j0 = report.grid.index(91.0, 95.0)
    i1, j1 = report.grid.index(109.0, 105.0)
    assert rise[i0:i1, j0:j1].mean() == pytest.approx(mean, rel=0.1)
    assert report.hottest > asked.review.ambient + mean
    assert report.parts["U1"] == pytest.approx(report.hottest, abs=1.0)


def test_the_heat_is_that_of_the_lasting_load() -> None:
    """The copper holds the worst case; the board warms up with what it gives for hours."""

    def cases(amps: str) -> str:
        supply = 'e.voltage("J1.V", "J1.GND", 5V)'
        load = 'e.resistor("U1.VDD", "U1.GND", 5V / {})'
        return "\n    ".join(
            f"{name} = [{supply}, {load.format(i)}]"
            for name, i in (("worst", "1A"), ("lasting", amps))
        )

    made = copper(WIRES, areas=PLANE)
    hard, half = (job(AMPS="1uA", USES=cases(amps)) for amps in ("1A", "0.5A"))
    assert half.demand.nets["VCC"] == pytest.approx(hard.demand.nets["VCC"])
    assert half.lasting.nets["VCC"] == pytest.approx(hard.demand.nets["VCC"] / 2, rel=0.01)
    one, two = examine(hard, made), examine(half, made)
    assert two.nets[0].volts == pytest.approx(one.nets[0].volts)
    air = hard.review.ambient
    assert two.hottest - air == pytest.approx((one.hottest - air) / 4, rel=0.05)


def test_a_module_on_its_sockets_does_not_warm_the_board() -> None:
    supply = 'd.supply("VDD", "GND", 3V, 5.5V)'
    text = source(f"concat({supply}, [d.raised()])", AMPS="100mA")
    made = copper(WIRES, areas=PLANE)
    low, high = examine(job(AMPS="100mA"), made), examine(job_of(model(text)), made)
    assert low.hottest > 50 > high.hottest  # its half a watt goes to the air


def test_a_pad_cut_from_its_net_is_said() -> None:
    wires = [track("VCC", (93.0, 100.0), (99.0, 98.0), 0.3), *WIRES[2:]]  # stops before U1
    report = examine(job(), copper(wires))
    assert report.islands == ["U1.1"]
    vcc = next(n for n in report.nets if n.net == "VCC")
    assert vcc.volts < 1.0  # no voltage is made up between two pieces of copper


def test_areas_follow_the_currents() -> None:
    done = pour(job(AMPS="1.5A"), copper(WIRES))
    nets = {(a["net"], a["layer"]) for a in done.areas}
    assert ("VCC", "F.Cu") in nets
    assert ("GND", "F.Cu") in nets
    assert ("GND", "B.Cu") not in nets  # the router had this plane before the tracks
    ranks = {a["net"]: a["rank"] for a in done.areas}
    assert ranks["VCC"] > ranks["GND"]  # the ground takes what is left
    joints = {(p["ref"], p["number"]): p["spoke"] for p in done.pads}
    assert joints[("U1", "1")] is None  # a surface pad is full
    assert joints[("J1", "1")] is None or joints[("J1", "1")] >= 0.5
    assert all(v["drill"] == pytest.approx(0.3) for v in done.vias)
    assert any(v["net"] == "GND" for v in done.vias)


def drawn(areas: list[dict[str, Any]], grid: Grid, net: str, layer: str) -> Any:
    """The pixels of the areas of a net on a layer."""
    mask = grid.empty()
    for a in areas:
        if (a["net"], a["layer"]) == (net, layer):
            grid.shapes(mask, [{"outline": line, "holes": []} for line in a["outlines"]])
    return mask


def test_an_area_never_cuts_a_pad_of_the_ground_from_its_plane() -> None:
    """A strong net turns around a hole of the ground, on the face where the plane is: its
    area leaves a way out."""
    ring = [(105.0, 99.3), (99.0, 97.0), (99.0, 103.0), (105.0, 103.0), (105.0, 100.7)]
    around = [{**track("VCC", a, b, 0.3), "layer": "B.Cu"} for a, b in pairwise(ring)]
    made = copper([*WIRES, *around])
    hole = {"hole": [1.0, 1.0], "layers": LAYERS, "w": 1.6, "h": 1.6}
    made["pads"].append(pad("J1", "2", "GND", 102.0, 100.0, **hole))
    done = pour(job(AMPS="3A"), made)
    grid = grid_for(made["edge"], 0.1)
    area = drawn(done.areas, grid, "VCC", "B.Cu")
    assert area.sum() > 1000
    for t in around:
        grid.track(area, t["a"], t["b"], t["width"])
    pieces, _ = ndimage.label(~area)
    assert pieces[grid.index(102.0, 100.0)] == pieces[grid.index(92.0, 105.0)] > 0


def test_only_the_ground_goes_under_a_screw() -> None:
    grid = grid_for(copper([])["edge"], 0.1)
    head = grid.empty()
    grid.disc(head, 97.0, 96.0, 1.8)
    for heads, there in (("0mm", True), ("2mm", False)):
        asked = job(AMPS="3A", USES=f"holes = [(-3mm, 4mm, 0.5mm)]\n    heads = {heads}")
        done = pour(asked, copper(WIRES))
        area = drawn(done.areas, grid, "VCC", "F.Cu")
        assert bool((area & head).any()) is there
        near = [v["net"] for v in done.vias if math.dist((v["x"], v["y"]), (97, 96)) < 1.8]
        assert there or "VCC" not in near
        dsn = route._edged(DSN, asked.model, asked.fab)
        assert dsn.count("(circle ") == 2  # as far from the hole as from the edge of the board
        radius = max(0.5 + asked.fab.rim, 0.0 if there else 2.0) - asked.fab.gap
        assert f"(circle F.Cu {2000 * radius:g} 97000 -96000)" in dsn
        assert dsn.count("(polygon B.Cu ") == 4  # one band on each side of the board
        half = 1000 * (asked.fab.rim - asked.fab.gap)
        assert f" {90000 - half:g} {-106000 - half:g} " in dsn


# ---- what the router is told ------------------------------------------------------


def test_classes_and_project() -> None:
    fab = job().fab
    classes = net_classes({"GND": 5.0, "VCC": 0.42, "BIG": 9.0, "SIGNAL": 0.02}, fab, "GND")
    assert classes == {"Width800": ["BIG"], "Width450": ["VCC"], "Ground": ["GND"]}
    sheet = project(fab, classes, "b.kicad_pro")
    widths = {c["name"]: c["track_width"] for c in sheet["net_settings"]["classes"]}
    assert widths == {"Default": 0.15, "Width800": 0.8, "Width450": 0.45, "Ground": 0.3}
    assert sheet["board"]["design_settings"]["rules"]["min_track_width"] == pytest.approx(0.1)


def test_dsn_is_narrowed_and_kept_off_a_layer() -> None:
    text = "(network (class kicad_default (circuit (use_via V)) (rule (width 800))))"
    narrow = route._narrowed(text, 0.3)
    assert "(width 300)" in narrow
    assert "(use_layer F.Cu)" in route._keep_off(narrow, ("F.Cu",))


def test_a_track_goes_to_the_plane_only_to_cross() -> None:
    dsn = route._dearer(DSN, layers_of(2), route.ways(layers_of(2))[0])
    assert "(fanout off)" in dsn
    costs = dict(re.findall(r"layer_rule (\S+) .*?trace_costs ([\d.]+)", dsn))
    assert float(costs["B.Cu"]) > float(costs["F.Cu"]) == 1.0
    assert dsn.index("autoroute_settings") < dsn.index("(rule (width 150) (clearance 150))")
    # Planes of their own: nothing to spare.
    assert route._dearer(DSN, layers_of(4), route.ways(layers_of(4))[0]) == DSN


def cooled(size: float) -> dict[str, Any]:
    """The board with a ground pad of this size under U1, which has more than two pins."""
    made = copper(WIRES)
    made["pads"][3] = pad("U1", "2", "GND", 102.0, 100.0, w=size, h=size)
    return made


def test_a_chip_is_cooled_through_its_ground_pad() -> None:
    asked = job()
    spots = cooling(asked, cooled(2.0)["pads"])
    assert {layer for layer, _ in spots} == {"F.Cu"}
    assert len(spots) == 4
    assert all(abs(x - 102) < 1 and abs(y - 100) < 1 for _, (x, y) in spots)
    assert cooling(asked, cooled(0.6)["pads"]) == []  # no via fits in a small pad
    # The router keeps its tracks out of their way, on the other side only.
    dsn = route._spared(DSN, spots, asked.fab)
    assert dsn.count("(keepout") == 4
    assert "(circle B.Cu" in dsn
    assert "(circle F.Cu" not in dsn
    drilled = pour(asked, cooled(2.0)).vias
    here = [v for v in drilled if abs(v["x"] - 102) < 0.8 and abs(v["y"] - 100) < 0.8]
    assert len(here) == 4


def test_the_placer_is_told_which_nets_carry_a_current() -> None:
    (one,) = flows(job(AMPS="1.5A"))
    assert one.net == "VCC"
    assert one.width == pytest.approx(width_for(1.5 / 0.8, 0.035, 20), rel=0.5)
    assert set(one.pins) == {("J1", "V"), ("U1", "VDD")}  # not the capacitor
    assert flows(job(AMPS="20mA")) == ()


# ---- the whole order, with fakes ------------------------------------------------------

DSN = (
    "(pcb b (structure (layer F.Cu (type signal)) (layer B.Cu (type signal)) (via V)"
    " (rule (width 150) (clearance 150)))"
    " (network (class kicad_default (circuit (use_via V)) (rule (width 150)))))"
)


def session(tracks: list[dict[str, Any]]) -> str:
    out = ["(session b (routes (resolution um 10) (network_out"]
    for t in tracks:
        ends = " ".join(f"{round(x * 1e4)} {round(-y * 1e4)}" for x, y in (t["a"], t["b"]))
        path = f"(path {t['layer']} {round(t['width'] * 1e4)} {ends})"
        out.append(f"(net {t['net']} (wire {path}))")
    return " ".join([*out, ")))"])


class FakeKicad:
    """Gives back the copper it is asked to draw, and draws Gerber files that agree with it."""

    def __init__(self, rules: dict[str, int] | None = None, details: list[str] | None = None):
        self.rules = rules or {}
        self.details = details or []
        self.unconnected = 0
        self.copper = copper([])
        self.asked: list[str] = []

    def solid(self, _: str, *paths: Path, **__: Any) -> dict[str, Any]:
        paths[1].write_text("#VRML V2.0 utf8\n", encoding="utf-8")
        return {"done": True, "parts": []}

    def side(self, action: str, *paths: Path) -> dict[str, Any]:
        self.asked.append(action)
        if action == "prepare":
            paths[2].write_text("ready", encoding="utf-8")
            paths[3].write_text(DSN, encoding="utf-8")
            return {"exported": True, "copper": copper([])}
        if action == "finish":
            told = json.loads(paths[1].read_text(encoding="utf-8"))
            self.copper = copper(told["tracks"], vias=told["vias"], areas=PLANE)
            paths[2].write_text("board", encoding="utf-8")
        return {
            "unconnected": self.unconnected,
            "rules": self.rules,
            "details": self.details,
            "copper": self.copper,
        }

    def route(self, _: Path, out: Path, **__: Any) -> dict[str, Any]:
        out.write_text(session(WIRES), encoding="utf-8")
        return {"left": 0, "passes": 1}

    def export(self, arguments: list[str]) -> None:
        folder = Path(arguments[arguments.index("--output") + 1])
        head = "%FSLAX46Y46*%\n%MOMM*%\n"
        if arguments[0] == "gerbers":
            for layer in LAYERS:
                pads = sum(layer in p["layers"] for p in self.copper["pads"])
                dots = "X0Y0D03*\n" * (pads + len(self.copper["vias"]))
                (folder / f"b-{layer.replace('.', '_')}.gbr").write_text(head + dots)
            edge = "X-10000000Y-6000000D02*\nX10000000Y6000000D01*\n"
            (folder / "b-Edge_Cuts.gbr").write_text(head + edge)
        else:
            plated = sum(p["hole"][0] > 0 for p in self.copper["pads"]) + len(self.copper["vias"])
            (folder / "b-PTH.drl").write_text("M48\n%\n" + "X1.0Y1.0\n" * plated)
            (folder / "b-NPTH.drl").write_text("M48\n%\n")


@pytest.fixture
def kicad(monkeypatch: pytest.MonkeyPatch) -> FakeKicad:
    fake = FakeKicad()
    monkeypatch.setattr(route, "kicad_side", fake.side)
    monkeypatch.setattr("ptahcad.electronics.order.kicad_side", fake.side)
    monkeypatch.setattr("ptahcad.electronics.solid.kicad_side", fake.solid)
    monkeypatch.setattr(route, "freerouting", fake.route)
    monkeypatch.setattr(fabfiles, "_kicad", fake.export)
    return fake


@pytest.fixture
def one_way(monkeypatch: pytest.MonkeyPatch) -> None:
    """The tracks drawn in a single way, for the tests that follow each step."""
    monkeypatch.setattr(route, "ways", lambda _: [route.Way(tuple(LAYERS), 0.8)])


KNOWN = stock.Stock(
    {
        "C1": part("C1", package="P=2.54mm"),
        "C2": part("C2"),
        "C3": part("C3", package="0402"),
    }
)


def ordered(tmp_path: Path, known: stock.Stock = KNOWN, **changes: str) -> Order:
    made = model(source(**{"AMPS": "20mA", **changes}))
    placed = tmp_path / "placed.kicad_pcb"
    placed.write_text("placed", encoding="utf-8")
    return order(
        job_of(made), placed, pads_of(made), tmp_path / "b", known=known, words=Words("fr")
    )


def test_a_good_board_may_be_ordered(tmp_path: Path, kicad: FakeKicad) -> None:
    done = ordered(tmp_path)
    assert done.ok, [f.say(Words("en")) for f in done.findings]
    assert all(s.ok for s in done.steps)
    folder = tmp_path / "b"
    for name in ("COMMANDER.md", "report.json", "b-gerbers.zip", "b-bom.csv", "b-cpl.csv"):
        assert (folder / name).is_file()
    report = json.loads((folder / "report.json").read_text(encoding="utf-8"))
    assert report["ok"] is True
    assert report["verdict"] == "La carte b est commandable."
    assert report["house"] == "JLCPCB"
    page = (folder / "COMMANDER.md").read_text(encoding="utf-8")
    assert "commandable" in page
    assert "| **Total, à l'usine** |" in page  # the board does not say where it goes
    assert [p["boards"] for p in report["prices"]] == [2, 5]
    assert report["prices"][1]["total"] > report["prices"][0]["total"] > 0
    # The same board again: the tracks are not drawn twice.
    kicad.asked.clear()
    assert ordered(tmp_path).ok
    assert kicad.asked == ["measure"]


@pytest.mark.parametrize("line", ["run.times()", 'run.line("dance", [], [], [])'])
def test_the_program_comes_with_the_board(tmp_path: Path, kicad: FakeKicad, line: str) -> None:
    """Written, tried on a simulated chip, and told how to put it in the real one."""
    field = f'program = run.program(run.stm32f072("U1"), [{line}])'
    done = ordered(tmp_path, LETS="import pcb.program as run\n", USES=field)
    known = line == "run.times()"
    assert done.ok is known, [f.say(Words("en")) for f in done.findings]
    assert done.program is not None
    assert (tmp_path / "b" / "b.bin").read_bytes() == done.program.data
    assert (tmp_path / "b" / "ptahcad_board.py").is_file()  # what talks to it
    report = json.loads((tmp_path / "b" / "report.json").read_text(encoding="utf-8"))
    assert report["files"]["program"] == "b.bin"
    assert report["program"]["ok"] is known
    assert all(t["ok"] for t in report["program"]["tried"])
    (step,) = (s for s in report["steps"] if s["name"] == "firmware")
    page = (tmp_path / "b" / "COMMANDER.md").read_text(encoding="utf-8")
    assert "dfu-util -a 0 -s 0x08000000:leave -D b.bin" in page
    assert "`python3 ptahcad_board.py`, qui montre ce que la carte mesure. Le début" in page
    if known:
        count = len(report["program"]["tried"])
        said = f"essayé sur une puce simulée, {count} contrôles réussis"
        assert step["text"] == f"Programme du microcontrôleur : {said}"
        assert f"- `b.bin` : le programme de la carte, {said}." in page
    else:
        assert "Le programme de la carte ne comprend pas la ligne « dance »" in page


def test_holes_that_cost_more_are_said(tmp_path: Path, kicad: FakeKicad) -> None:
    usual = {f.code for f in ordered(tmp_path).findings}
    assert not usual & {"holes_thin", "holes_many"}
    fab = "fab = fab.jlcpcb(2, fine = true)\n    delivery = delivery.france()"
    more = {"LETS": "import pcb.delivery as delivery\n"}
    text = source(**{"AMPS": "20mA", **more}).replace("fab = fab.jlcpcb(2)", fab)
    made = model(text)
    placed = tmp_path / "placed.kicad_pcb"
    asked = job_of(made)
    asked = replace(asked, fab=replace(asked.fab, usual_holes=1000.0))
    done = order(asked, placed, pads_of(made), tmp_path / "c", known=KNOWN, words=Words("en"))
    assert {"holes_thin", "holes_many"} <= {f.code for f in done.findings}
    assert done.ok
    page = (tmp_path / "c" / "ORDER.md").read_text(encoding="utf-8")
    assert "**Total, brought to France**" in page


def test_what_forbids_the_order(tmp_path: Path, kicad: FakeKicad) -> None:
    kicad.unconnected = 2
    kicad.rules = {"clearance": 1, "silk_overlap": 3, "starved_thermal": 1, "courtyards_overlap": 1}
    kicad.details = [
        "[clearance]: too near",
        "[courtyards_overlap]: near @(1 mm, 1 mm): Footprint J1 @(2 mm, 2 mm): Footprint U1",
    ]
    done = ordered(tmp_path, stock.Stock({"C2": part("C2", stock=1)}), VOLTS="6V")
    codes = {f.code: f.level for f in done.findings}
    assert codes["unrouted"] == "error"
    assert codes["broken_rule"] in {"error", "warning"}
    assert codes["volts_high"] == "error"
    assert codes["stock_low"] == "error"
    assert codes["stock_unread"] == "error"
    assert "courtyard" not in codes  # the house says itself how near two parts may be
    assert not done.ok
    assert {s.name for s in done.steps if not s.ok} == {"circuit", "routing", "parts"}
    assert "n'est pas encore commandable" in done.verdict(Words("fr"))


def test_two_parts_that_touch_are_not_one_on_the_other() -> None:
    """The plugs of a row are side by side: their places are only rounded."""
    boxes = {"J1": (0.0, 0.0, 2.54, 7.6), "J2": (2.5399999, 0.0, 5.08, 7.6)}
    text = "[courtyards_overlap]: near @(1 mm, 1 mm): Footprint J1 @(2 mm, 2 mm): Footprint J2"
    (side,) = order_module._neighbours([text], boxes)
    assert (side.code, side.level, side.values["gap"]) == ("courtyard", "note", 0.0)
    (over,) = order_module._neighbours([text], {**boxes, "J2": (2.5, 0.0, 5.0, 7.6)})
    assert (over.code, over.level) == ("overlap", "error")
    # The house says what its machines ask: that is what counts, and one on the other still does.
    assert not order_module._neighbours([text], boxes, told=True)
    assert order_module._neighbours([text], {**boxes, "J2": (2.5, 0.0, 5.0, 7.6)}, told=True)


def test_two_parts_too_near_for_the_machines() -> None:
    job = job_of(model(source()))
    chip, small = (next(c for c in job.model.chips if c.ref == ref) for ref in ("U1", "C1"))
    assert chip.extent is not None
    edge = chip.extent[2] + 0.3
    parts = (
        replace(chip, footprint="Package_SO:SOIC-8_3.9x4.9mm_P1.27mm"),
        replace(small, footprint="Capacitor_SMD:C_0402", extent=(edge, chip.y, edge + 1, chip.y)),
    )

    def close(least: float) -> list[Any]:
        fab = replace(job.fab, spacing=(("SOIC", "_0402", least), (".", ".", 9.0)))
        return order_module._crowded(
            replace(job, model=replace(job.model, chips=parts), fab=fab), {}
        )

    (found,) = close(0.4)
    assert (found.code, found.level) == ("too_close", "warning")
    assert found.say(Words("en")) == (
        "U1 and C1 are 0.3 mm apart; the machines of JLCPCB ask for 0.4 mm."
    )
    assert not close(0.3)


def test_parts_whose_turn_nobody_knows_are_named() -> None:
    job = job_of(model(source()))
    names = {"U1": "Package_LGA:LGA-14_3x2.5mm_P0.5mm", "C1": "Capacitor_SMD:C_0402_1005Metric"}

    def said(names: dict[str, str], pads: dict[str, tuple[Pad, ...]]) -> list[str]:
        chips = tuple(replace(c, footprint=names[c.ref]) for c in job.model.chips if c.ref in names)
        drawn = replace(job, model=replace(job.model, chips=chips))
        return [f.say(Words("en")) for f in order_module._unknown_turns(drawn, pads)]

    (line,) = said(names, {})
    assert "how U1 are turned" in line
    assert not said({**names, "U1": "Package_SO:SOIC-8_3.9x4.9mm_P1.27mm"}, {})
    # What is put by hand follows the drawing on the board, whatever its picture shows.
    assert not said(names, {"U1": (Pad("1", 0.0, 0.0, 1.0, 1.0, 0.0, True),)})


def test_files_that_disagree_are_seen(
    tmp_path: Path, kicad: FakeKicad, monkeypatch: pytest.MonkeyPatch
) -> None:
    def short(arguments: list[str]) -> None:
        kicad.export(arguments)
        folder = Path(arguments[arguments.index("--output") + 1])
        for name in ("b-F_Cu.gbr", "b-PTH.drl"):
            if (folder / name).exists():
                (folder / name).write_text("%FSLAX46Y46*%\n%MOMM*%\nX0Y0D03*\n")
        (folder / "b-Edge_Cuts.gbr").unlink(missing_ok=True)

    monkeypatch.setattr(fabfiles, "_kicad", short)
    done = ordered(tmp_path)
    wrong = [f.values["detail"] for f in done.findings if f.code == "files_wrong"]
    assert len(wrong) == 3
    assert any("F_Cu" in w for w in wrong)
    assert any("outline" in w for w in wrong)
    assert any("holes" in w for w in wrong)


@pytest.mark.usefixtures("one_way")
def test_vias_that_join_nothing_are_taken_away(tmp_path: Path, kicad: FakeKicad) -> None:
    real, seen = kicad.side, []

    def picky(action: str, *paths: Path, **_: Any) -> dict[str, Any]:
        done = real(action, *paths)
        if action == "finish":
            vias = done["copper"]["vias"]
            seen.append(len(vias))
            if len(seen) == 1:
                v = vias[0]
                loose = f"[via_dangling]: x @({v['x']:.4f} mm, {v['y']:.4f} mm): Via [GND]"
                return {**done, "details": [loose]}
        return done

    route.kicad_side = picky  # restored by the fixture
    done = ordered(tmp_path)
    assert isinstance(done.routed, Routed)
    assert seen == [seen[0], seen[0] - 1]


@pytest.mark.usefixtures("one_way")
def test_a_net_that_loses_too_much_is_drawn_wider(tmp_path: Path, kicad: FakeKicad) -> None:
    """The areas are drawn again for it, and kept when it loses less."""
    real, asked, plain = kicad.side, [], pour

    def measured(j: Job, routed: dict[str, Any], wider: Any = None) -> Any:
        asked.append(dict(wider or {}))
        return plain(j, routed, wider)

    def side(action: str, *paths: Path) -> dict[str, Any]:
        done = real(action, *paths)
        if action == "finish":
            wide = 0.2 * asked[-1].get("VCC", 1.0)
            done["copper"]["tracks"] = [{**t, "width": wide} for t in WIRES[:2]] + WIRES[2:]
            paths[2].write_text(f"drawn {len(asked)}", encoding="utf-8")
        return done

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(route, "kicad_side", side)
        patch.setattr(route, "pour", measured)
        done = ordered(tmp_path, AMPS="3A")
    assert asked[0] == {}
    assert asked[1]["VCC"] > 1.3
    assert "drop" not in {f.code for f in done.findings if "VCC" in str(f.values)}
    # What makes nothing better is forgotten, with its file.
    losses = iter([{"VCC": 1.5}, {"VCC": 1.5}])
    drawn = tmp_path / "x.kicad_pcb"

    def again(wider: Any) -> Routed:
        drawn.write_text(f"{dict(wider)}", encoding="utf-8")
        return Routed(drawn, 0, {}, [], {})

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(route, "_losses", lambda *_: next(losses))
        route.widened(job(), again)
    assert drawn.read_text(encoding="utf-8") == "{}"


def test_the_ways_to_draw_the_tracks() -> None:
    two, four = route.ways(layers_of(2)), route.ways(layers_of(4))
    assert {w.signals for w in two} == {("F.Cu", "B.Cu")}
    assert [w.widest for w in two] == [0.3, 0.3, 0.3, 0.8]
    # Four layers: the supplies have their own, which the signals only take in some of the ways.
    assert [(w.signals, w.widest) for w in four] == [
        (("F.Cu", "B.Cu"), 0.8),
        (("F.Cu", "B.Cu"), 0.3),
        (("F.Cu", "In2.Cu", "B.Cu"), 0.8),
        (("F.Cu", "In2.Cu", "B.Cu"), 0.3),
    ]
    # No two of them ask the router for the same thing: it would give the same tracks twice.
    wide = DSN[:-2] + " (class Width800 VCC (rule (width 800)))))"
    for layers in (layers_of(2), layers_of(4)):
        asked = set()
        for way in route.ways(layers):
            dearer = route._dearer(wide, layers, way)
            asked.add(route._keep_off(route._narrowed(dearer, way.widest), way.signals))
        assert len(asked) == 4
    turned = next(w for w in two if w.first == "vertical")
    text = route._dearer(DSN, layers_of(2), turned)
    assert "(layer_rule F.Cu (active on) (preferred_direction vertical)" in text
    assert "(layer_rule B.Cu (active on) (preferred_direction horizontal)" in text
    assert "(against_preferred_direction_trace_costs 1.5)" in text


def test_the_best_board_is_kept(
    tmp_path: Path, kicad: FakeKicad, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Every way that joins the most pads is drawn to the end: the first one is not the best."""
    widths = {"way1": 0.2, "way2": 0.6, "way3": 0.3}

    def side(action: str, *paths: Path) -> dict[str, Any]:
        done = kicad.side(action, *paths)
        if action == "finish":
            name = paths[2].parent.name
            tracks = [{**t, "width": widths[name]} for t in WIRES[:2]] + WIRES[2:]
            paths[2].write_text(name, encoding="utf-8")
            return {**done, "copper": {**done["copper"], "tracks": tracks}}
        return done

    def router(dsn: Path, out: Path, **given: Any) -> dict[str, Any]:
        return {**kicad.route(dsn, out, **given), "left": 1 if dsn.stem == "route0" else 0}

    monkeypatch.setattr(route, "kicad_side", side)
    monkeypatch.setattr(route, "freerouting", router)
    done = ordered(tmp_path, AMPS="3A")
    assert done.routed is not None
    assert done.routed.board == tmp_path / "b" / "kicad" / "b.kicad_pcb"
    assert done.routed.board.read_text(encoding="utf-8") == "way2"
    first, *others = done.routed.tries
    assert (first["left"], first["faults"]) == (1, None)
    assert min(others, key=lambda t: t["faults"]) is others[1]


def test_missing_tools_are_named(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(tools, "java", lambda: None)
    with pytest.raises(RouteError, match="Freerouting"):
        route.freerouting(tmp_path / "a.dsn", tmp_path / "a.ses", passes=1, seconds=1)
    monkeypatch.setattr(route, "kicad_python", lambda: None)
    with pytest.raises(RouteError, match="KiCad is not installed"):
        route.kicad_side("measure", tmp_path / "x")
    monkeypatch.setattr(tools, "kicad_cli", lambda: None)
    with pytest.raises(RouteError, match="kicad-cli"):
        fabfiles._kicad(["gerbers"])


def test_a_program_without_a_board_says_so(tmp_path: Path) -> None:
    made = orders(check_source("param width: Length = 40mm"), tmp_path)
    assert [d.code for d in made.diagnostics] == ["E_UNKNOWN_BOARD"]
    assert not made.ok


def test_picture_of_a_layer() -> None:
    text = svg(copper(WIRES), ["F.Cu"], ground="GND")
    assert text.startswith("<svg")
    assert "nan" not in text
    assert math.isfinite(len(text))
