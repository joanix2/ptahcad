"""Optional bridge from the design agent to an xTool laser, through xTool Studio.

The bridge talks to the community MCP server ``xtool-studio-mcp``
(https://github.com/will-17173/xtool-studio-mcp, MIT, not affiliated with
xTool). That server runs on the computer where xTool Studio is installed: it
turns our SVG sheets into ``.xcs`` projects for a given machine (M2 included),
opens them in Studio and shows Studio's processing preview. It has no command
that starts a job: the operator checks the project in Studio and presses Start.

Set ``PTAHCAD_XTOOL_MCP`` to the command line that starts the server, for
example ``node /path/to/xtool-studio-mcp/packages/stdio/dist/index.js``.
Without it the agent has no xTool tool and nothing else changes.

Only the tools in ``ALLOWED`` reach the agent. The server's tools that close
Studio tabs (and can discard unsaved work) or edit the open project through
the accessibility interface stay out; file revisions go to new files instead.
"""

from __future__ import annotations

import asyncio
import logging
import os
import re
import shlex
import tempfile
import threading
from collections.abc import Coroutine
from datetime import datetime
from pathlib import Path
from typing import Any

from langchain_core.tools import BaseTool, StructuredTool, tool
from ptahcad.laser.svg import ENGRAVE

from studio_api.services import program as prog

ENV = "PTAHCAD_XTOOL_MCP"
OUTPUT_ENV = "PTAHCAD_LASER_DIR"

ALLOWED = frozenset(
    {
        # Catalogue and knowledge: read only.
        "list_machines",
        "get_machine_specs",
        "recommend_settings",
        "search_knowledge",
        "troubleshoot",
        "validate_xcs",
        # Local project files: each one writes a new file, never overwrites.
        "studio_convert_svg_file",
        "studio_convert_dxf_file",
        "studio_create_m2_print_cut_project",
        "studio_inspect_project",
        "studio_update_project_settings",
        # Studio itself: read its state, open a project, open the preview.
        "studio_status",
        "studio_device_status",
        "studio_list_editors",
        "studio_open_project",
        "studio_open_preview",
    }
)

PROMPT = """\

Découpeuse xTool : tu as accès à xTool Studio sur l'ordinateur de l'utilisateur. \
Pour préparer une découpe : build_program, puis export_laser_sheets pour écrire \
les planches SVG, puis studio_convert_svg_file pour chaque fichier, avec \
l'opération cut pour une découpe et engrave pour une gravure (machine \
donnée par list_machines, réglages de départ de recommend_settings, que tu \
annonces comme à tester sur une chute), puis studio_open_project et \
studio_open_preview. Tu ne lances jamais la découpe : dis à l'utilisateur de \
vérifier le projet dans xTool Studio et d'appuyer lui-même sur Démarrer."""

_TEXT = re.compile(r"<text\b[^>]*>.*?</text>", re.DOTALL)
_ENGRAVED = re.compile(rf'<path\b[^>]*\bfill="{ENGRAVE}"[^>]*/>')
_BODY = re.compile(r"(<svg\b[^>]*>).*(</svg>)", re.DOTALL)

log = logging.getLogger(__name__)


def _run[T](coro: Coroutine[Any, Any, T]) -> T:
    """Run a coroutine to completion from sync code, even inside an event loop
    (FastAPI builds the graph from an async endpoint)."""
    box: dict[str, Any] = {}

    def target() -> None:
        try:
            box["value"] = asyncio.run(coro)
        except BaseException as exc:  # re-raised in the caller's thread
            box["error"] = exc

    thread = threading.Thread(target=target, name="xtool-mcp")
    thread.start()
    thread.join()
    if "error" in box:
        raise box["error"]
    return box["value"]  # type: ignore[no-any-return]


def _connection(command: str) -> dict[str, Any]:
    argv = shlex.split(command)
    # The MCP SDK passes only a minimal environment to the server; keep PATH
    # (node, python) and the server's own XTOOL_* settings.
    env = {k: v for k, v in os.environ.items() if k.startswith("XTOOL_")}
    for key in ("PATH", "HOME", "USER", "LANG"):
        if key in os.environ:
            env[key] = os.environ[key]
    return {"transport": "stdio", "command": argv[0], "args": argv[1:], "env": env}


def _sync(remote: BaseTool) -> BaseTool:
    """The graph runs synchronously; MCP tools are async only."""
    call = remote.coroutine  # type: ignore[attr-defined]

    def func(**kwargs: Any) -> Any:
        return _run(call(**kwargs))

    return StructuredTool(
        name=remote.name,
        description=remote.description,
        args_schema=remote.args_schema or {},
        func=func,
        coroutine=call,
        response_format=remote.response_format,
    )


def mcp_tools(command: str | None = None) -> list[BaseTool]:
    """The allowed tools of the xTool Studio MCP server, or none when it is not
    configured or does not start (the rest of the agent keeps working)."""
    command = command or os.environ.get(ENV)
    if not command:
        return []
    from langchain_mcp_adapters.client import MultiServerMCPClient

    client = MultiServerMCPClient({"xtool": _connection(command)})  # type: ignore[dict-item]
    try:
        remote = _run(client.get_tools())
    except Exception:
        log.exception("xTool Studio MCP server did not start (%s=%r)", ENV, command)
        return []
    return [_sync(t) for t in remote if t.name in ALLOWED]


def _output_dir() -> Path:
    root = os.environ.get(OUTPUT_ENV)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    if root:
        out = Path(root).expanduser() / stamp
        out.mkdir(parents=True, exist_ok=True)
        return out.resolve()
    return Path(tempfile.mkdtemp(prefix=f"ptahcad-laser-{stamp}-")).resolve()


def split_sheet(svg: str) -> tuple[str, str | None, int]:
    """One sheet as (cut SVG, engraving SVG or None, number of text labels dropped).

    The converter gives every shape of a file the same operation, so cuts and
    engraved areas go to two files on the same canvas. Text labels are dropped:
    the converter accepts paths and basic shapes only."""
    svg, labels = _TEXT.subn("", svg)
    marks = _ENGRAVED.findall(svg)
    cut = _ENGRAVED.sub("", svg)
    if not marks:
        return cut, None, labels
    engrave = _BODY.sub(lambda m: m.group(1) + "".join(marks) + m.group(2), svg)
    return cut, engrave, labels


@tool
def export_laser_sheets(source: str) -> str:
    """Build the program and write each laser sheet as SVG files in millimetres,
    ready for studio_convert_svg_file: one file of cuts per sheet (operation
    cut), and one file of engraved areas (operation engrave) when the sheet has
    any, on the same canvas. Returns their absolute paths. Engrave before you
    cut, without moving the material. Panel name labels are left out."""
    r = prog.scene(source)
    if not r["laser_sheets"]:
        return "Aucune planche laser : le programme n'a pas de laser_cut ou ne compile pas."
    out = _output_dir()
    lines = []
    for sheet in r["laser_sheets"]:
        cut, engrave, labels = split_sheet(sheet["svg"])
        stem = Path(sheet["name"]).stem
        path = out / f"{stem}-decoupe.svg"
        path.write_text(cut, encoding="utf-8")
        dropped = f" ({labels} étiquettes de texte retirées)" if labels else ""
        lines.append(f"{sheet['box']} découpe : {path}{dropped}")
        if engrave is not None:
            path = out / f"{stem}-gravure.svg"
            path.write_text(engrave, encoding="utf-8")
            lines.append(f"{sheet['box']} gravure : {path}")
    return "\n".join(lines)


def tools(command: str | None = None) -> list[BaseTool]:
    """Every xTool tool for the agent: empty when the bridge is not configured."""
    remote = mcp_tools(command)
    return [export_laser_sheets, *remote] if remote else []
