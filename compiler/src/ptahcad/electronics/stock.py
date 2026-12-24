"""What the house has in stock for the parts of a board (ADR-033).

The numbers come from jlcsearch.tscircuit.com, an open index of the parts JLCPCB puts on
boards; only LCSC part numbers are sent to it. What was read is kept with its date: the
file shipped with the compiler, then the reader's own cache, which ``ptahcad parts``
refreshes. An answer older than ``OLD`` days is still used, and the report says so.
"""

from __future__ import annotations

import json
import re
import urllib.error
import urllib.request
from collections.abc import Iterable, Mapping
from dataclasses import asdict, dataclass
from datetime import date, datetime
from importlib.resources import files
from pathlib import Path
from typing import Any

from ptahcad.electronics import tools
from ptahcad.electronics.findings import Finding
from ptahcad.pcb.make import BoardModel, PlacedChip

URL = "https://jlcsearch.tscircuit.com/api/search?q={number}&limit=3&full=true"
OLD = 14  # days
SPARE = 1.2  # the machine loses a few parts: ask for a little more than needed


@dataclass(frozen=True, slots=True)
class Part:
    number: str  # C25105
    model: str
    package: str
    stock: int
    price: float  # US dollars, one part
    basic: bool  # always on the machine: no fee to load it
    read: str  # day of the reading, 2026-12-23
    description: str = ""


class Stock:
    def __init__(self, parts: Mapping[str, Part] | None = None) -> None:
        self.parts = dict(parts or {})

    def __contains__(self, number: str) -> bool:
        return number in self.parts

    def get(self, number: str) -> Part | None:
        return self.parts.get(number)

    def to_json(self) -> str:
        rows = {n: asdict(p) for n, p in sorted(self.parts.items(), key=lambda i: int(i[0][1:]))}
        return json.dumps(rows, indent=1, ensure_ascii=False) + "\n"


def _read(text: str) -> dict[str, Part]:
    return {n: Part(**row) for n, row in json.loads(text).items()}


def cache_file() -> Path:
    return tools.DATA_DIR / "stock.json"


def load() -> Stock:
    """The stock known here: shipped with the compiler, then what this machine read since."""
    known = _read(files("ptahcad.electronics").joinpath("stock.json").read_text("utf-8"))
    cache = cache_file()
    if cache.is_file():
        for number, part in _read(cache.read_text(encoding="utf-8")).items():
            if number not in known or part.read >= known[number].read:
                known[number] = part
    return Stock(known)


def answer(number: str, text: str) -> Part | None:
    """The part in an answer of the index, or None when it does not know it."""
    for row in json.loads(text).get("components", []):
        if f"C{row['lcsc']}" == number:
            checked = str(row.get("stock_checked_at") or datetime.now().date())[:10]
            return Part(
                number=number,
                model=str(row.get("mfr", "")),
                package=str(row.get("package", "")),
                stock=int(row.get("stock") or 0),
                price=float(row.get("price") or 0.0),
                basic=bool(row.get("is_basic") or row.get("is_preferred")),
                read=checked,
                description=str(row.get("description", ""))[:160],
            )
    return None


def refresh(numbers: Iterable[str], stock: Stock) -> list[str]:
    """Ask the index for each number and keep the answers; the numbers it did not give."""
    lost: list[str] = []
    for number in sorted(set(numbers)):
        request = urllib.request.Request(
            URL.format(number=number), headers={"User-Agent": "ptahcad"}
        )
        try:
            with urllib.request.urlopen(request, timeout=20) as reply:
                found = answer(number, reply.read().decode("utf-8"))
        except (urllib.error.URLError, TimeoutError, ValueError, KeyError):
            found = None
        if found is None:
            lost.append(number)
        else:
            stock.parts[number] = found
    cache = cache_file()
    cache.parent.mkdir(parents=True, exist_ok=True)
    cache.write_text(stock.to_json(), encoding="utf-8")
    return lost


def is_old(part: Part | None, today: date | None = None) -> bool:
    """Never read, or read too long ago to order from it."""
    if part is None:
        return True
    return ((today or datetime.now().date()) - date.fromisoformat(part.read)).days > OLD


def wanted(model: BoardModel) -> dict[str, list[PlacedChip]]:
    """The parts the house puts on the board, by part number."""
    out: dict[str, list[PlacedChip]] = {}
    for c in model.chips:
        if c.assembled and c.lcsc:
            out.setdefault(c.lcsc, []).append(c)
    return out


def _pins(name: str) -> int | None:
    """The number of pins in the name of a package: LQFP-64(10x10), SOT-23-6, SOIC-8."""
    sot = re.search(r"SOT-?(\d+)(?:-(\d+))?", name)
    if sot:
        family, count = sot.groups()
        if count:
            return int(count)
        # SOT-26 has 6 pins and SOT-363 too; a SOT-223 has 3 and its tab.
        return 4 if family == "223" else int(family[1])
    found = re.search(r"(?:^|[A-Z])-?(\d+)L?(?=$|[-_(,\s])", name)
    return int(found.group(1)) if found else None


def fits(part: Part, chip: PlacedChip) -> bool | None:
    """Does the package of the house look like the footprint? None when it cannot be told."""
    name = chip.footprint.split(":", 1)[-1]
    if size := re.search(r"(?<!\d)(\d{4})_\d{4}Metric", name):  # R_0603_1608Metric
        return size.group(1) in part.package
    series = [w for w in name.split("_") if re.search(r"[A-Z]{2}.*\d{2}", w)]
    if any(part.model.upper().startswith(w.upper()) for w in series):  # L_Sunlord_MWSA0603S
        return True
    sold, drawn = _pins(part.package.upper()), _pins(name.upper())
    return None if sold is None or drawn is None else sold == drawn


def findings(
    model: BoardModel, stock: Stock, house: str, *, boards: int = 5, today: date | None = None
) -> list[Finding]:
    """The parts that lack, or whose stock is short, for a number of boards."""
    out: list[Finding] = []
    unread: list[str] = []
    oldest: str | None = None
    for number, chips in wanted(model).items():
        refs = tuple(c.ref for c in chips)
        values: dict[str, Any] = {"number": number, "house": house}
        part = stock.get(number)
        if part is None:
            unread.append(number)
            continue
        oldest = min(oldest or part.read, part.read)
        need = len(chips) * boards
        if part.stock < need:
            code = "stock_low" if part.stock else "stock_none"
            out.append(Finding(code, "error", refs, {**values, "stock": part.stock}))
        elif part.stock < need * SPARE + 20:
            out.append(Finding("stock_low", "warning", refs, {**values, "stock": part.stock}))
        if fits(part, chips[0]) is False:
            due = chips[0].footprint.split(":", 1)[-1]
            packs = {**values, "found": part.package, "due": due}
            out.append(Finding("stock_package", "error", refs, packs))
    if unread:
        values = {"count": len(unread), "numbers": ", ".join(unread), "house": house}
        out.append(Finding("stock_unread", "error", (), values))
    age = ((today or datetime.now().date()) - date.fromisoformat(oldest)).days if oldest else 0
    if age > OLD:
        out.append(Finding("stock_old", "note", (), {"date": oldest}))
    return out


def cost(model: BoardModel, stock: Stock, boards: int) -> float:
    """What the parts of so many boards cost, in US dollars, without the fees of the house."""
    total = 0.0
    for number, chips in wanted(model).items():
        part = stock.get(number)
        total += part.price * len(chips) * boards if part else 0.0
    return total
