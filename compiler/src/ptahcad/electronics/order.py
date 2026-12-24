"""From a placed board to a folder that can be sent to its house, with a verdict (ADR-033).

The chain runs every step and hides nothing: tracks, copper, review of the schematic,
stock of the parts, files read back. The verdict is yes when no finding is an error. The
folder then holds what the house asks for, what a person needs to order it without knowing
electronics, and the KiCad board for whoever wants to look closer.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Callable, Mapping
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from ptahcad.electronics import fabfiles, stock
from ptahcad.electronics.copper import CopperReport, examine
from ptahcad.electronics.findings import LEVELS, Finding, gravest_first
from ptahcad.electronics.guide import Page, guide
from ptahcad.electronics.job import Job
from ptahcad.electronics.legend import Name, gap_between, names, shortened, unsaid
from ptahcad.electronics.picture import face, svg
from ptahcad.electronics.price import Price, delivery_of, finish, price
from ptahcad.electronics.program import TOOL, Program, program_of
from ptahcad.electronics.review import review
from ptahcad.electronics.route import Routed, RouteError, kicad_side, route
from ptahcad.electronics.solid import glb, page, things_of
from ptahcad.electronics.words import Words
from ptahcad.pcb.footprints import Pad, room_between, taken
from ptahcad.pcb.jlcpcb import bom_csv, cpl_csv, through, turn_of, turned
from ptahcad.pcb.problem import count_crossings

SOFT = ("starved_thermal",)  # rules of KiCad that deserve a look and forbid nothing
TOUCH = 1e-3  # mm, under which two parts only touch, such as the plugs of a row


@dataclass(frozen=True, slots=True)
class Step:
    name: str
    ok: bool
    values: dict[str, Any]


@dataclass(slots=True)
class Order:
    job: Job
    routed: Routed
    copper: CopperReport
    steps: list[Step]
    findings: list[Finding]
    files: dict[str, str] = field(default_factory=dict)
    prices: tuple[Price, ...] = ()  # of the smallest orders, the parts laid
    cost: float = 0.0  # dollars, the parts alone, for the boards of one batch
    program: Program | None = None  # what goes into its chip

    @property
    def errors(self) -> list[Finding]:
        return [f for f in self.findings if f.level == "error"]

    @property
    def ok(self) -> bool:
        return not self.errors

    def verdict(self, words: Words) -> str:
        values = {"board": self.job.model.name, "count": len(self.errors)}
        return words.say("verdict", "yes" if self.ok else "no", values)

    def to_json(self, words: Words) -> dict[str, Any]:
        model = self.job.model
        return {
            "board": model.name,
            "ok": self.ok,
            "verdict": self.verdict(words),
            "size_mm": [round(model.width, 3), round(model.height, 3)],
            "layers": model.layers,
            "house": self.job.fab.house,
            "steps": [
                {"name": s.name, "ok": s.ok, "text": words.say("step", s.name, s.values)}
                for s in self.steps
            ],
            "findings": [f.to_json(words) for f in self.findings],
            "nets": [
                {"net": n.net, "amps": round(n.amps, 3), "volts": round(n.volts, 5)}
                for n in self.copper.nets
            ],
            "hottest": round(self.copper.hottest, 1),
            "parts_dollars": round(self.cost, 2),
            "prices": [p.to_json() for p in self.prices],
            "program": self.program and self.program.to_json(words),
            "files": self.files,
        }


def order(
    job: Job,
    placed: Path,
    pads: Mapping[str, tuple[Pad, ...]],
    out: Path,
    *,
    known: stock.Stock,
    words: Words,
    title: str = "",
    seconds: int = 240,
    say: Callable[[str], None] = lambda _: None,
) -> Order:
    """Run the chain on ``placed``, the KiCad board with its footprints and its nets."""
    model = job.model
    found: list[Finding] = []
    legend = _legend(job, pads, title or model.name, found)
    board = out / "kicad" / f"{model.name}.kicad_pcb"
    board.parent.mkdir(parents=True, exist_ok=True)
    say("tracks")
    texts = [n.to_order() for n in legend]
    program = program_of(model)
    with ThreadPoolExecutor(1) as aside:  # the trial of the program, while the tracks are drawn
        trial = aside.submit(program.attempt) if program else None
        routed = _routed(job, placed, board, texts=texts, seconds=seconds)
        program = trial.result() if trial else None
    found += _drawing(job, routed)
    say("copper")
    copper = examine(job, routed.copper)
    say("review")
    read = review(job, dict(pads), copper)
    found += read.findings
    found += _assembly(job) + _crowded(job, pads) + _unknown_turns(job, pads)
    batch = int(job.fab.batch)
    found += stock.findings(model, known, job.fab.house, boards=batch)
    say("files")
    files, problems = _files(job, pads, routed, out, legend=legend, words=words)
    found += problems
    if program:
        program.write(out)
        files["program"], files["tool"] = program.name, TOOL
        found += program.problems(words)
    parts = stock.wanted(model)
    here = sum(number in known for number in parts)
    hot, volts = copper.hottest, max((n.volts for n in copper.nets), default=0.0)
    left, crossed = routed.unconnected, count_crossings(model, dict(pads))
    bad = {f.code for f in found if f.level == "error"}
    size = {"parts": len(model.chips), "nets": len(model.nets)}
    steps = [
        Step("circuit", not bad & _REVIEWED, {**size, "checks": read.checks}),
        Step("placement", "overlap" not in bad, {"crossings": crossed}),
        Step("routing", not bad & {"unrouted", "broken_rule"}, _tracks(routed, left)),
        Step("copper", not bad & {"board_hot", "junction_hot"}, {"volts": volts, "heat": hot}),
        Step("parts", not bad & _BOUGHT, {"found": here, "wanted": len(parts)}),
        Step("files", "files_wrong" not in bad, {}),
    ]
    if program:
        steps.append(Step("firmware", program.ok, {"state": program.state(words)}))
    prices = _prices(job, dict(pads), known)
    if prices:
        steps.append(Step("price", True, _totals(job, prices, words)))
        found += _holes(job, routed)
    done = Order(job, routed, copper, steps, gravest_first(found), files, prices)
    done.program = program
    done.cost = stock.cost(model, known, batch)
    _write(done, out, words)
    return done


_REVIEWED = {
    "volts_high",
    "volts_low",
    "amps",
    "contact",
    "watts",
    "bypass_missing",
    "floating",
    "pull_missing",
    "pull_value",
    "use_unconnected",
    "use_impossible",
    "use_twice",
}
_BOUGHT = {"no_number", "stock_none", "stock_low", "stock_package", "stock_unread"}


def _prices(job: Job, pads: Mapping[str, tuple[Pad, ...]], known: stock.Stock) -> tuple[Price, ...]:
    """The smallest order of assembled boards, and the one that uses the whole batch."""
    sent = delivery_of(job.model.delivery)
    lots = sorted({int(job.fab.fewest), int(job.fab.batch)})
    found = (price(job.model, pads, job.fab, known, boards=n, delivery=sent) for n in lots)
    return tuple(p for p in found if p)


def _totals(job: Job, prices: tuple[Price, ...], words: Words) -> dict[str, Any]:
    lots = [
        words.say("price", "lot", {"total": f"{p.total:.0f} {p.money}", "boards": p.boards})
        for p in prices
    ]
    sent = delivery_of(job.model.delivery)
    where = {"country": sent.country} if sent else {}
    return {"lots": ", ".join(lots), "what": words.say("price", "sent" if sent else "there", where)}


def _holes(job: Job, routed: Routed) -> list[Finding]:
    """The holes that the usual price does not cover."""
    fab, model = job.fab, job.model
    holes = [v["drill"] for v in routed.copper["vias"]]
    holes += [min(p["hole"]) for p in routed.copper["pads"] if p["hole"][0] > 0]
    out: list[Finding] = []
    if thin := [d for d in holes if d < fab.usual_drill - 1e-6]:
        values = {"count": len(thin), "least": fab.usual_drill, "house": fab.house}
        out.append(Finding("holes_thin", "note", (), values))
    if len(holes) > (most := fab.usual_holes * model.width * model.height / 1e6):
        values = {"count": len(holes), "most": int(most), "house": fab.house}
        out.append(Finding("holes_many", "note", (), values))
    return out


def _tracks(routed: Routed, left: int) -> dict[str, Any]:
    return {"left": left, "vias": len(routed.copper["vias"])}


def _routed(
    job: Job, placed: Path, board: Path, *, texts: list[dict[str, Any]], seconds: int
) -> Routed:
    """Route the board, or measure the one drawn before for the same demand."""
    asked = json.dumps(
        [
            placed.read_text(encoding="utf-8"),
            repr(job.fab),
            repr(job.review),
            texts,
            sorted(job.demand.nets.items()),
        ]
    )
    key = hashlib.sha256(asked.encode("utf-8")).hexdigest()
    mark = board.with_suffix(".drawn")
    if board.is_file() and mark.is_file() and mark.read_text(encoding="utf-8") == key:
        done = kicad_side("measure", board)
        return Routed(board, done["unconnected"], done["rules"], done["details"], done["copper"])
    mark.unlink(missing_ok=True)
    routed = route(job, placed, board, texts=texts, seconds=seconds)
    if routed.unconnected == 0:
        mark.write_text(key, encoding="utf-8")
    return routed


def _drawing(job: Job, routed: Routed) -> list[Finding]:
    """What KiCad says of the drawn board."""
    out: list[Finding] = []
    if routed.unconnected:
        out.append(Finding("unrouted", "error", (), {"count": routed.unconnected}))
    boxes = {c.ref: c.extent for c in job.model.chips if c.assembled and c.extent}
    for kind, count in routed.broken.items():
        if kind == "unconnected_items":
            continue
        details = [d for d in routed.details if d.startswith(f"[{kind}]")]
        if kind == "courtyards_overlap":
            out += _neighbours(details, boxes, bool(job.fab.spacing))
            continue
        level = "warning" if kind in SOFT else "error"
        values = {"count": count, "rule": kind, "detail": (details or [""])[0][:200]}
        out.append(Finding("broken_rule", level, (), values))
    return out


def _neighbours(details: list[str], boxes: Mapping[str, Any], told: bool = False) -> list[Finding]:
    """Parts nearer than the usual room between them: said when a machine lays both, and
    when the house has not ``told`` the room that its own machines ask."""
    out: list[Finding] = []
    close: list[tuple[float, str]] = []
    for text in details:
        pair = tuple(dict.fromkeys(re.findall(r"Footprint (\S+)", text)))
        if len(pair) != 2 or not all(p in boxes for p in pair):
            continue
        a, b = boxes[pair[0]], boxes[pair[1]]
        gap = max(a[0] - b[2], b[0] - a[2], a[1] - b[3], b[1] - a[3])
        if gap < -TOUCH:
            out.append(Finding("overlap", "error", (pair[0],), {"other": pair[1]}))
        else:
            close.append((max(gap, 0.0), " / ".join(sorted(pair))))
    if close and not told:
        values = {"gap": min(close)[0], "pairs": ", ".join(text for _, text in sorted(close))}
        out.append(Finding("courtyard", "note", (), values))
    return out


def _crowded(job: Job, pads: Mapping[str, tuple[Pad, ...]]) -> list[Finding]:
    """Parts nearer to each other than what the machines of the house ask."""
    laid = [(c, taken(c, pads.get(c.ref, ()))) for c in job.model.chips if c.assembled]
    most = max((room for _, _, room in job.fab.spacing), default=0.0)
    out: list[Finding] = []
    for k, (a, one) in enumerate(laid):
        for b, other in laid[k + 1 :]:
            gap = gap_between(one, other)
            if a.side != b.side or gap >= most:
                continue
            least = room_between(a.footprint, b.footprint, job.fab.spacing)
            if gap < least - TOUCH:
                values = {"other": b.ref, "gap": gap, "least": least, "house": job.fab.house}
                out.append(Finding("too_close", "warning", (a.ref,), values))
    return out


def _unknown_turns(job: Job, pads: Mapping[str, tuple[Pad, ...]]) -> list[Finding]:
    """Parts laid by a machine, when nobody has said how the house draws them."""
    turns, hand = job.fab.turns, through(pads)
    laid = [c for c in job.model.chips if c.assembled and c.lcsc and c.ref not in hand]
    unknown = [c.ref for c in laid if turn_of(c, turns) is None]
    if not turns or not unknown:
        return []
    values = {"house": job.fab.house, "parts": ", ".join(unknown)}
    return [Finding("turn_unknown", "note", (), values)]


def _assembly(job: Job) -> list[Finding]:
    """What the house needs to make the board and to put the parts on it."""
    model, fab = job.model, job.fab
    out: list[Finding] = []
    size = {"width": model.width, "height": model.height, "house": fab.house}
    short, long = sorted((model.width, model.height))
    if short < fab.smallest:
        out.append(Finding("small", "error", (), {**size, "least": fab.smallest}))
    if long > fab.largest:
        out.append(Finding("large", "error", (), {**size, "most": fab.largest}))
    laid = [c for c in model.chips if c.assembled]
    sides = {c.side for c in laid if c.lcsc}
    least = fab.two_sides if len(sides) > 1 else fab.one_side
    if laid and short < least:
        out.append(Finding("small_assembly", "warning", (), {**size, "least": least}))
    if laid and not fab.thinnest - 1e-6 <= model.thickness <= fab.thickest + 1e-6:
        values = {"house": fab.house, "thinnest": fab.thinnest, "thickest": fab.thickest}
        thick = {**values, "thick": model.thickness}
        out.append(Finding("thickness", "warning", (), thick))
    if len(sides) > 1:
        out.append(Finding("two_sides", "note", (), {"house": fab.house}))
    below = [c.ref for c in laid if c.side == "bottom" and len(c.pins) > 2]
    if below:
        out.append(Finding("bottom_turns", "note", (), {"parts": ", ".join(below)}))
    for c in laid:
        if not c.lcsc:
            values = {"value": c.value, "house": fab.house}
            out.append(Finding("no_number", "error", (c.ref,), values))
    hand = [c.ref for c in model.chips if not c.assembled and "THT" in c.footprint]
    if hand:
        out.append(Finding("hand_work", "note", (), {"parts": ", ".join(hand)}))
    if model.unconnected:
        values = {"count": len(model.unconnected), "pins": ", ".join(model.unconnected[:12])}
        out.append(Finding("pin_forgotten", "note", (), values))
    return out


def _legend(
    job: Job, pads: Mapping[str, tuple[Pad, ...]], title: str, found: list[Finding]
) -> list[Name]:
    """What is printed on the board; what a person could not read there is ``found``."""
    chips = job.model.chips
    legend, lost = names(job.model, pads, title=title, rim=job.fab.rim)
    found += [Finding("name_lost", "note", (ref,)) for ref in lost]
    if turned := unsaid(job.model, pads, legend):
        found.append(Finding("way_lost", "warning", tuple(turned)))
    if short := ", ".join(f"{c.ref} = {c.value}" for c in shortened(chips, legend)):
        found.append(Finding("name_short", "note", (), {"pairs": short}))
    return legend


def _files(
    job: Job,
    pads: Mapping[str, tuple[Pad, ...]],
    routed: Routed,
    out: Path,
    *,
    legend: list[Name],
    words: Words,
) -> tuple[dict[str, str], list[Finding]]:
    """Everything for the house, checked, and the pictures of the board."""
    name = job.model.name
    gerbers = fabfiles.export(job, routed.board, out / "work" / "gerbers")
    wrong = fabfiles.verify(job, routed.copper, gerbers)
    archive = fabfiles.pack(gerbers, out / f"{name}-gerbers.zip")
    bom, cpl = out / f"{name}-bom.csv", out / f"{name}-cpl.csv"
    bom.write_text(bom_csv(job.model), encoding="utf-8")
    cpl.write_text(cpl_csv(job.model, job.fab.turns, through(pads)), encoding="utf-8")
    pictures = out / "images"
    pictures.mkdir(exist_ok=True)
    files = {"gerbers": archive, "bom": bom, "cpl": cpl, "kicad": routed.board}
    for layer in routed.copper["layers"]:
        path = pictures / f"{name}-{layer.replace('.', '-')}.svg"
        path.write_text(svg(routed.copper, [layer], ground=job.ground), encoding="utf-8")
        files[layer] = path
    for side in ("top", "bottom"):
        path = pictures / f"{name}-{side}.svg"
        path.write_text(face(routed.copper, job.model.chips, legend, side), encoding="utf-8")
        files[side] = path
    found = [Finding("files_wrong", "error", (), {"detail": w}) for w in wrong]
    try:
        files |= _solid(job, routed, out, legend, words)
    except RouteError as exc:
        found.append(Finding("solid_none", "note", (), {"why": str(exc)}))
    return {k: str(v.relative_to(out)) for k, v in files.items()}, found


def _solid(
    job: Job, routed: Routed, out: Path, legend: list[Name], words: Words
) -> dict[str, Path]:
    """The board in three dimensions: for a modeller or a headset, and as a page to look at."""
    name, shape = job.model.name, glb(things_of(job.model, routed.board, out / "work"))
    solid, view = out / "images" / f"{name}.glb", out / f"{name}-3d.html"
    solid.write_bytes(shape)
    view.write_text(page(job.model, legend, shape, words), encoding="utf-8")
    return {"solid": solid, "view": view}


def _page(done: Order, words: Words) -> Page:
    """What the guide says of the order."""
    model, fab = done.job.model, done.job.fab
    lines = {level: [f.say(words) for f in done.findings if f.level == level] for level in LEVELS}
    marks = [f"- {'✓' if s.ok else '✗'} {words.say('step', s.name, s.values)}" for s in done.steps]
    sides = {c.side for c in model.chips if c.assembled and c.lcsc}
    values = {
        "board": model.name,
        "verdict": done.verdict(words),
        "checks": "\n".join(marks),
        "width": model.width,
        "height": model.height,
        "layers": model.layers,
        "thickness": model.thickness,
        "via": f"{fab.drill:g}mm/({fab.via:g}mm)",
        "finish": finish(model, fab),
        "service": "Standard" if len(sides) > 1 else "Economic",
        "side": "Both Sides" if len(sides) > 1 else f"{next(iter(sides), 'top').title()} Side",
        "parts": words.money(done.cost, "$"),
        "boards": int(fab.batch),
        "fewest": int(fab.fewest),
        **{k: done.files[k] for k in ("gerbers", "bom", "cpl", "kicad", "top")},
    }
    hand = [c.ref for c in model.chips if not c.assembled and "THT" in c.footprint]
    told = lines["warning"] + lines["note"]
    bill = _bill(done, words)
    problems = tuple(lines["error"])
    return Page(
        fab.house,
        values,
        problems,
        tuple(told),
        tuple(hand),
        bill,
        model.apart,
        done.program.to_guide(words) if done.program else {},
        done.files.get("view", ""),
    )


def _bill(done: Order, words: Words) -> tuple[str, ...]:
    """The lines of a table: what each size of order costs, in the money of its reader."""
    if not done.prices:
        return ()
    model, sent = done.job.model, delivery_of(done.job.model.delivery)
    values = {"finish": finish(model, done.job.fab)}
    if sent:
        values |= {"carrier": sent.carrier, "days": f"{sent.days:.0f}", "country": sent.country}
    names = ("parts", "bare", "assembly", *(("shipping", "customs", "taxes") if sent else ()))

    def row(name: str, amounts: list[str]) -> str:
        return f"| {words.say('price', name, values)} | " + " | ".join(amounts) + " |"

    def paid(amounts: list[float]) -> list[str]:
        return [words.money(a, p.money) for a, p in zip(amounts, done.prices, strict=True)]

    boards = [words.say("price", "boards", {"boards": p.boards}) for p in done.prices]
    return (
        f"| | {' | '.join(boards)} |",
        "|---" * (len(boards) + 1) + "|",
        *(row(n, paid([getattr(p, n) / p.rate for p in done.prices])) for n in names),
        row("total_sent" if sent else "total", paid([p.total for p in done.prices])),
        row("each", paid([p.total / p.boards for p in done.prices])),
        *([words.say("price", "over", values)] if any(p.over for p in done.prices) else []),
    )


def _write(done: Order, out: Path, words: Words) -> None:
    path = out / words.say("guide", "file")
    path.write_text(guide(_page(done, words), words), encoding="utf-8")
    done.files["guide"] = path.name
    report = done.to_json(words)
    report["date"] = datetime.now().date().isoformat()
    report["turns"] = {
        c.ref: turned(c, done.job.fab.turns) for c in done.job.model.chips if c.assembled
    }
    text = json.dumps(report, indent=1, ensure_ascii=False) + "\n"
    (out / "report.json").write_text(text, encoding="utf-8")
    done.files["report"] = "report.json"
