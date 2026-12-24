"""The words of the reports, in the language of the reader (ADR-033).

A finding is a code and numbers; its sentence is in ``words/<language>.toml``, written for
somebody who does not know electronics. A place such as ``{volts:V}`` gives a number with
its unit, at a readable scale and with the decimal sign of the language.
"""

from __future__ import annotations

import math
import string
import tomllib
from collections.abc import Mapping
from functools import lru_cache
from importlib.resources import files
from typing import Any

LANGUAGES = ("en", "fr")
_SCALES = ((1e9, "G"), (1e6, "M"), (1e3, "k"), (1.0, ""), (1e-3, "m"), (1e-6, "µ"), (1e-9, "n"))
_SCALED = {"V": "V", "A": "A", "W": "W", "ohm": "Ω", "F": "F", "Hz": "Hz", "s": "s"}
_PLAIN = {"C": ("°C", 0), "mm": ("mm", 2), "%": ("%", 0), "g": ("g", 0), "eur": ("€", 2)}


def number(value: float, unit: str, comma: str = ".") -> str:
    """A number with its unit: 0.0086 V is written 8.6 mV."""
    if unit in _PLAIN:
        symbol, digits = _PLAIN[unit]
        shown = f"{value * (100 if unit == '%' else 1):.{digits}f}"
        if digits and "." in shown:
            shown = shown.rstrip("0").rstrip(".")
        return f"{shown} {symbol}".replace(".", comma)
    if not math.isfinite(value):
        return "?"
    size = abs(value)
    scale, prefix = next(((s, p) for s, p in _SCALES if size >= s * 0.9995), _SCALES[-1])
    if size == 0:
        scale, prefix = 1.0, ""
    shown = f"{value / scale:.3g}"
    if "e" in shown:
        shown = f"{value / scale:.0f}"
    return f"{shown} {prefix}{_SCALED[unit]}".replace(".", comma)


class _Writer(string.Formatter):
    def __init__(self, comma: str) -> None:
        self.comma = comma

    def format_field(self, value: Any, format_spec: str) -> str:
        if format_spec in _SCALED or format_spec in _PLAIN:
            return number(float(value), format_spec, self.comma)
        return str(format(value, format_spec))


@lru_cache(maxsize=4)
def _book(language: str) -> dict[str, Any]:
    text = files("ptahcad.electronics").joinpath("words", f"{language}.toml").read_text("utf-8")
    return tomllib.loads(text)


class Words:
    """The sentences of one language."""

    def __init__(self, language: str = "en") -> None:
        if language not in LANGUAGES:
            raise ValueError(f"no words in {language!r}: {', '.join(LANGUAGES)}")
        self.language = language
        self.book = _book(language)
        self._writer = _Writer("," if language == "fr" else ".")

    def money(self, amount: float, sign: str) -> str:
        """An amount and the sign of its money: 104.6 is written 104,60 €."""
        return f"{amount:.2f} {sign}".replace(".", self._writer.comma)

    def say(self, page: str, code: str, values: Mapping[str, Any] | None = None) -> str:
        """The sentence ``code`` of a page of the book, with its numbers."""
        return self.say_in(self.book[page][code], values or {})

    def say_in(self, sentence: str, values: Mapping[str, Any]) -> str:
        """A sentence of the book, with its numbers."""
        return self._writer.vformat(sentence, (), dict(values))
