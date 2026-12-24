"""The page that tells how to order a board, for somebody who has never done it (ADR-033)."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from ptahcad.electronics.words import Words


@dataclass(frozen=True, slots=True)
class Page:
    house: str
    values: Mapping[str, Any]
    solve: tuple[str, ...]  # what forbids the order
    look: tuple[str, ...]  # what is good to know
    hand: tuple[str, ...]  # parts to solder by hand
    bill: tuple[str, ...] = ()  # lines of the table of the prices
    apart: tuple[str, ...] = ()  # what to buy besides the board
    program: Mapping[str, Any] = field(default_factory=dict)  # its file, its kind, how it did
    view: str = ""  # the page that shows it in three dimensions


def guide(page: Page, words: Words) -> str:
    """The whole page, in Markdown; the steps of the house when the book has them."""

    def bullets(name: str, lines: tuple[str, ...]) -> str:
        if not lines:
            return ""
        return words.say("guide", name, {"lines": "\n".join(f"- {t}" for t in lines)}) + "\n"

    book = words.book["guide"]
    known = page.house in book
    house = words.say_in(book[page.house]["page"], page.values) if known else ""
    hand = words.say("guide", "hand", {"parts": ", ".join(page.hand)}) if page.hand else ""
    cost = words.say("guide", "cost", {"table": "\n".join(page.bill)}) + "\n" if page.bill else ""
    start = words.say_in(book["start"][page.program.get("kind", "none")], page.program)
    if page.program:
        told = {
            name: words.say("guide", name, page.program) if page.program[has] else ""
            for name, has in (("move", "example"), ("scan", "plugs"))
        }
        start += words.say("guide", "talk", {**page.program, **told})
    values = {
        **page.values,
        "solve": bullets("solve", page.solve),
        "look": bullets("look", page.look),
        "apart": bullets("apart", page.apart),
        "house": house,
        "hand": hand,
        "cost": cost,
        "program": words.say("guide", "program", page.program) if page.program else "",
        "start": start,
        "view": words.say("guide", "view", {"view": page.view}) if page.view else "",
    }
    return words.say("guide", "page", values).lstrip()
