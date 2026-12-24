"""Reference objects (servos, boards, motors, bearings) to design around.

Each object is a small ``.ptah`` file in ``compiler/library``: it calls one
function of the ``catalog`` modules of the standard library (shape, mass,
characteristics) and gives an envelope ``let`` (a Solid, usable in ``keep``/
``avoid`` of a ``generate`` block) plus a ``component`` with its mass and
interfaces. Its header says where the dimensions come from. Inserting an object
appends that text to the program, with the import it needs: the program stays
the only source of truth.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from ptahcad import api

from studio_api.agent.tools import EXAMPLES

LIBRARY = EXAMPLES.parent / "library"
_TAG = re.compile(r"^//\s*@(\w+)\s+(.*)$")
_DECL = re.compile(r"^(?:param|let|component|part)\s+(\w+)", re.MULTILINE)
_IMPORT = re.compile(r"^import\s+\S+\n", re.MULTILINE)
_HEADER = re.compile(r"(?://.*\n)*(?:module\s.*\n)?")  # leading comment, module name


def _item(path: Path) -> dict[str, Any]:
    text = path.read_text(encoding="utf-8")
    tags: dict[str, str] = {}
    for line in text.splitlines():
        m = _TAG.match(line)
        if m:
            tags[m.group(1)] = m.group(2).strip()
        elif line.strip() and not line.startswith("//"):
            break
    names = _DECL.findall(text)
    envelope = next((n for n in names if n.endswith("_envelope")), None)
    return {
        "id": path.stem,
        "label": tags.get("label", path.stem),
        "category": tags.get("category", "Divers"),
        "source": tags.get("source", ""),
        "note": tags.get("note", ""),
        "envelope": envelope,
        "names": names,
        "snippet": text,
    }


def items() -> list[dict[str, Any]]:
    return [_item(p) for p in sorted(LIBRARY.glob("*.ptah"))]


def _append(source: str, snippet: str) -> str:
    """The snippet after the program, its missing imports after the program's own."""
    own = list(_IMPORT.finditer(source))
    missing = [i for i in _IMPORT.findall(snippet) if i not in {m.group() for m in own}]
    top, rest = source, ""
    if missing:
        header = _HEADER.match(source)
        at = own[-1].end() if own else header.end() if header else 0
        top, rest = source[:at], source[at:]
        if not own:
            top, rest = top.rstrip() + "\n\n" if top.strip() else "", "\n" + rest.lstrip()
        top += "".join(missing)
    body = _IMPORT.sub("", snippet).strip()
    return f"{(top + rest).rstrip()}\n\n{body}\n"


def insert(source: str, item_id: str) -> dict[str, Any]:
    """Append the object's text; refuse when one of its names is already taken."""
    path = LIBRARY / f"{Path(item_id).stem}.ptah"
    if not path.is_file():
        raise KeyError(item_id)
    item = _item(path)
    taken = set(_DECL.findall(source))
    clash = [n for n in item["names"] if n in taken]
    if clash:
        raise ValueError(
            f"« {item['label']} » est déjà dans le programme (noms pris : {', '.join(clash)})"
        )
    text = _append(source, item["snippet"])
    report = api.check_source(text)
    return {
        "source": text,
        "ok": report.ok,
        "diagnostics": [d.to_json() for d in report.diagnostics],
        "component": item_id,
    }
