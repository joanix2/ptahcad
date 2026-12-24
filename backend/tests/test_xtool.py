"""The xTool bridge, against a stand-in MCP server that speaks real MCP over stdio."""

import shlex
import sys
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, SystemMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult

from studio_api.agent import xtool
from studio_api.agent.graph import build_graph
from studio_api.main import create_app

FAKE = Path(__file__).parent / "fixtures" / "fake_xtool_mcp.py"
COMMAND = f"{shlex.quote(sys.executable)} {shlex.quote(str(FAKE))}"
EXAMPLES = Path(xtool.prog.__file__).resolve().parents[4] / "compiler" / "examples"


def _laser_example() -> str:
    """The coffret, with its panel names engraved as text labels."""
    text = (EXAMPLES / "coffret.ptah").read_text(encoding="utf-8")
    return text.replace("    gap = 3mm\n", "    gap = 3mm\n    labels = true\n", 1)


def test_without_command_the_agent_has_no_xtool_tool(monkeypatch):
    monkeypatch.delenv(xtool.ENV, raising=False)
    assert xtool.tools() == []


def test_a_server_that_does_not_start_leaves_the_agent_working():
    assert xtool.tools("/nonexistent/xtool-mcp") == []


def test_only_allowed_tools_reach_the_agent():
    names = {t.name for t in xtool.tools(COMMAND)}
    assert names == {"export_laser_sheets", "list_machines", "studio_convert_svg_file"}


def test_export_writes_millimetre_sheets_without_text(tmp_path, monkeypatch):
    monkeypatch.setenv(xtool.OUTPUT_ENV, str(tmp_path))
    out = xtool.export_laser_sheets.invoke({"source": _laser_example()})
    paths = [Path(line.split(" : ", 1)[1].split(" (")[0]) for line in out.splitlines()]
    assert paths and all(p.is_file() and p.is_relative_to(tmp_path) for p in paths)
    for p in paths:
        svg = p.read_text(encoding="utf-8")
        assert "<text" not in svg and 'width="' in svg and "mm" in svg


def test_cuts_and_engraving_go_to_separate_files():
    header = (
        '<svg xmlns="http://www.w3.org/2000/svg" width="10mm" height="10mm" viewBox="0 0 10 10">'
    )
    mark = '<path d="M1 1L2 1L2 2Z" fill="#0000FF" fill-rule="evenodd" stroke="none"/>'
    cut_path = '<path d="M0 0L9 0L9 9Z" fill="none" stroke="#FF0000" stroke-width="0.1"/>'
    label = '<text x="5" y="5" fill="#0000FF">a</text>'
    cut, engrave, labels = xtool.split_sheet(header + mark + cut_path + label + "</svg>")
    assert cut == header + cut_path + "</svg>"
    assert engrave == header + mark + "</svg>"
    assert labels == 1
    assert xtool.split_sheet(header + cut_path + "</svg>")[1] is None


class Scripted(BaseChatModel):
    """Exports the sheets, converts the first one for the M2, then answers."""

    source: str = ""
    seen_prompt: str = ""

    @property
    def _llm_type(self) -> str:
        return "scripted"

    def bind_tools(self, tools: Any, **kwargs: Any) -> "Scripted":
        return self

    def _generate(self, messages: Any, stop: Any = None, **kwargs: Any) -> ChatResult:
        if isinstance(messages[0], SystemMessage):
            self.seen_prompt = str(messages[0].content)
        results = [m for m in messages if isinstance(m, ToolMessage)]
        if not results:
            call = {"name": "export_laser_sheets", "args": {"source": self.source}, "id": "e"}
        elif len(results) == 1:
            svg = results[0].content.splitlines()[0].split(" : ", 1)[1].split(" (")[0]
            args = {"svgPath": svg, "projectPath": svg + ".xcs", "machine": "xTool M2"}
            call = {"name": "studio_convert_svg_file", "args": args, "id": "c"}
        else:
            msg = AIMessage(f"Projet prêt : {results[-1].content}")
            return ChatResult(generations=[ChatGeneration(message=msg)])
        return ChatResult(generations=[ChatGeneration(message=AIMessage("", tool_calls=[call]))])


def test_the_agent_prepares_an_xtool_project_from_an_async_endpoint(tmp_path, monkeypatch):
    monkeypatch.setenv(xtool.OUTPUT_ENV, str(tmp_path))
    model = Scripted(source=_laser_example())
    graph = build_graph(model, extra_tools=xtool.tools(COMMAND))
    client = TestClient(create_app(agent_graph=graph))
    r = client.post(
        "/api/agent/chat",
        json={"source": "", "messages": [{"role": "user", "content": "Découpe-la sur la M2"}]},
    ).json()
    assert [s["tool"] for s in r["steps"]] == ["export_laser_sheets", "studio_convert_svg_file"]
    assert "xTool M2:" in r["reply"] and "text=False" in r["reply"]
    assert "Tu ne lances jamais la découpe" not in model.seen_prompt  # no studio_open_project
