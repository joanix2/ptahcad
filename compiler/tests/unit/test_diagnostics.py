import json
import re
from pathlib import Path

from ptahcad import diagnostics as diag
from ptahcad.diagnostics import Related, SourceSpan

SRC = Path(__file__).resolve().parents[2] / "src" / "ptahcad"


def test_every_emitted_code_is_catalogued() -> None:
    emitted: set[str] = set()
    for path in SRC.rglob("*.py"):
        emitted |= set(re.findall(r'"([EW]_[A-Z_]+)"', path.read_text(encoding="utf-8")))
    emitted -= set(diag.CODES)  # codes only appearing in the catalogue itself
    assert emitted == set(), f"uncatalogued codes: {sorted(emitted)}"


def test_codes_are_well_formed() -> None:
    for code in diag.CODES:
        assert re.fullmatch(r"[EW]_[A-Z_]+", code)


def test_json_shape_is_stable() -> None:
    span = SourceSpan("f.ptah", 4, 8, 1, 5, 1, 9)
    d = diag.error(
        "E_DIMENSION_MISMATCH", "bad", span, hint="fix", related=(Related("here", span),)
    )
    data = d.to_json()
    assert list(data) == ["code", "severity", "message", "span", "hint", "related"]
    assert data["span"] == {
        "file": "f.ptah",
        "start": 4,
        "end": 8,
        "line": 1,
        "column": 5,
        "end_line": 1,
        "end_column": 9,
    }
    json.dumps(data)


def test_render_with_caret() -> None:
    span = SourceSpan("f.ptah", 8, 12, 1, 9, 1, 13)
    d = diag.warning("W_UNUSED_UNKNOWN", "unused", span, hint="remove it")
    text = d.render("let a = abcd")
    assert text.splitlines() == [
        "f.ptah:1:9: warning[W_UNUSED_UNKNOWN]: unused",
        "  | let a = abcd",
        "  |         ^^^^",
        "  hint: remove it",
    ]


def test_render_without_span() -> None:
    assert diag.error("E_CYCLE", "loop").render() == "error[E_CYCLE]: loop"


def test_has_errors() -> None:
    assert not diag.has_errors([diag.warning("W_UNUSED_UNKNOWN", "x")])
    assert diag.has_errors([diag.error("E_CYCLE", "x")])
