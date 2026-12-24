"""What a check of the electronics chain has to say (ADR-033)."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any

from ptahcad.electronics.words import Words

LEVELS = ("error", "warning", "note")


@dataclass(frozen=True, slots=True)
class Finding:
    """``error`` forbids the order, ``warning`` deserves a look, ``note`` is said once."""

    code: str  # key of its sentence, in words/<language>.toml
    level: str
    parts: tuple[str, ...] = ()
    values: dict[str, Any] = field(default_factory=dict)

    def say(self, words: Words) -> str:
        named = {"part": ", ".join(self.parts[:6]) + (" …" if len(self.parts) > 6 else "")}
        return words.say("finding", self.code, {**named, **self.values})

    def to_json(self, words: Words) -> dict[str, Any]:
        return {
            "code": self.code,
            "level": self.level,
            "parts": list(self.parts),
            "text": self.say(words),
        }


def gravest_first(found: Iterable[Finding]) -> list[Finding]:
    return sorted(found, key=lambda f: LEVELS.index(f.level))
