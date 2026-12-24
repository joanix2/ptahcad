"""The LangGraph loop with a scripted model: tools really run on the compiler."""

from typing import Any

from fastapi.testclient import TestClient
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult

from studio_api.agent.graph import build_graph
from studio_api.main import create_app

PROGRAM = "part cube {\n    geometry = box(10mm, 10mm, 10mm)\n}\n"


class Scripted(BaseChatModel):
    """Calls check_program on its first turn, then answers with the program."""

    @property
    def _llm_type(self) -> str:
        return "scripted"

    def bind_tools(self, tools: Any, **kwargs: Any) -> "Scripted":
        return self

    def _generate(self, messages: Any, stop: Any = None, **kwargs: Any) -> ChatResult:
        tool_results = [m for m in messages if isinstance(m, ToolMessage)]
        if not tool_results:
            msg = AIMessage(
                "",
                tool_calls=[{"name": "check_program", "args": {"source": PROGRAM}, "id": "c1"}],
            )
        else:
            assert '"ok": true' in tool_results[-1].content
            msg = AIMessage(f"Voici le cube :\n```rgn\n{PROGRAM}```\nHypothèse : PLA.")
        return ChatResult(generations=[ChatGeneration(message=msg)])


def test_agent_checks_before_answering():
    client = TestClient(create_app(agent_graph=build_graph(Scripted())))
    r = client.post(
        "/api/agent/chat",
        json={"source": "", "messages": [{"role": "user", "content": "Un cube de 10 mm"}]},
    ).json()
    assert r["steps"] == [{"tool": "check_program", "args": {}}]
    assert r["proposed"]["ok"] and r["proposed"]["source"] == PROGRAM


def test_agent_without_key_is_unavailable(monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    client = TestClient(create_app())
    r = client.post("/api/agent/chat", json={"source": "", "messages": []})
    assert r.status_code == 503
