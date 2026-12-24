"""Tools the design agent calls. Each one goes through the compiler: the agent
never guesses whether a program is valid, it asks."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import ptahcad
from langchain_core.tools import tool

from studio_api.services import program as prog
from studio_api.services import sketch as sk

_ROOT = Path(ptahcad.__file__).resolve().parents[2]
EXAMPLES = _ROOT / "examples"
LANGUAGE = _ROOT / "docs" / "architecture" / "LANGUAGE.md"


def _brief(diagnostics: list[dict[str, Any]]) -> list[str]:
    out = []
    for d in diagnostics:
        where = f"line {d['span']['line']}: " if d.get("span") else ""
        hint = f" (hint: {d['hint']})" if d.get("hint") else ""
        out.append(f"{d['severity']} {d['code']} {where}{d['message']}{hint}")
    return out


@tool
def language_reference() -> str:
    """Return the reference of the PtahCAD DSL (syntax, types, built-in functions,
    sketches, assemblies, laser boxes). Read it before writing a program."""
    try:
        return LANGUAGE.read_text(encoding="utf-8")
    except OSError:
        return "The language reference is not available in this installation."


@tool
def list_examples() -> list[str]:
    """List the example programs shipped with the compiler."""
    return sorted(p.stem for p in EXAMPLES.glob("*.ptah"))


@tool
def read_example(name: str) -> str:
    """Return the source of one example program (a name from list_examples)."""
    path = EXAMPLES / f"{Path(name).stem}.ptah"
    if not path.is_file():
        return f"No example named '{name}'."
    return path.read_text(encoding="utf-8")


@tool
def check_program(source: str) -> str:
    """Parse and type-check a PtahCAD program. Returns ok, the declared parts,
    sketches and assemblies, and every diagnostic with its line."""
    r = prog.check(source)
    return json.dumps(
        {"ok": r["ok"], "summary": r["summary"], "diagnostics": _brief(r["diagnostics"])},
        ensure_ascii=False,
    )


@tool
def solve_program(source: str) -> str:
    """Solve the program's unknowns under its require/prefer/minimize constraints.
    Returns the status (optimal, infeasible, ...), the values and why."""
    r = prog.solve(source)
    r["diagnostics"] = _brief(r["diagnostics"])
    return json.dumps(r, ensure_ascii=False, default=str)


@tool
def build_program(source: str) -> str:
    """Build every part with the CAD kernel and report, per part, whether the
    solid is valid, its volume and bounding box; plus assemblies and laser sheets."""
    r = prog.scene(source)
    parts = [
        {
            "name": p["name"],
            "triangles": len(p["mesh"]["indices"]) // 3 if p["mesh"] else 0,
            "bbox_mm": p["mesh"]["bbox_mm"] if p["mesh"] else None,
            "solid": p["solid"],
        }
        for p in r["parts"]
    ]
    return json.dumps(
        {
            "ok": r["ok"],
            "parts": parts,
            "assemblies": [
                {"name": a["name"], "instances": [i["id"] for i in a["instances"]]}
                for a in r["assemblies"]
            ],
            "laser_sheets": [s["name"] for s in r["laser_sheets"]],
            "diagnostics": _brief(r["diagnostics"]),
        },
        ensure_ascii=False,
        default=str,
    )


@tool
def solve_sketch(source: str, name: str) -> str:
    """Solve one sketch of the program with SolveSpace. Returns the solved point
    positions (mm), the remaining degrees of freedom and whether the profile closes."""
    try:
        r = sk.extract(source, name)
    except KeyError as exc:
        return str(exc)
    return json.dumps(
        {
            "ok": r["ok"],
            "dof": r["dof"],
            "closed": r["closed"],
            "points": r["points"],
            "diagnostics": _brief(r["diagnostics"]),
        },
        ensure_ascii=False,
    )


TOOLS = [
    language_reference,
    list_examples,
    read_example,
    check_program,
    solve_program,
    build_program,
    solve_sketch,
]
