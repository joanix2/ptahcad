"""The design agent: a LangGraph loop between a chat model and the compiler tools.

    START -> agent --(tool calls?)--> tools -> agent ... -> END

The agent follows an explicit epistemic loop: state the intent and the
assumptions, write a declarative program, *test* it with the compiler, revise
on each diagnostic, and say plainly what it could not express.
"""

from __future__ import annotations

import os
import re
from typing import Any

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, SystemMessage
from langchain_core.tools import BaseTool
from langgraph.graph import START, MessagesState, StateGraph
from langgraph.prebuilt import ToolNode, tools_condition

from studio_api.agent import boards, xtool
from studio_api.agent.tools import TOOLS
from studio_api.services import program as prog

DEFAULT_MODEL = "claude-opus-5-5"

SYSTEM_PROMPT = """\
Tu es l'assistant de conception de PtahCAD Studio. Tu écris et modifies des \
programmes dans le DSL déclaratif PtahCAD (fichiers .ptah) : paramètres, \
inconnues et contraintes, pièces, esquisses contraintes résolues par SolveSpace, \
assemblages articulés, boîtes à découpe laser.

Méthode, à chaque demande :
1. Reformule l'intention en une phrase et note les hypothèses que tu fais \
(dimensions supposées, matériaux, tolérances).
2. Décris la pièce par ses propriétés et ses contraintes plutôt que par des \
coordonnées : nomme les paramètres, exprime les relations.
3. Avant de répondre, vérifie le programme avec check_program, puis \
build_program (ou solve_sketch pour une esquisse). Corrige chaque diagnostic \
et revérifie. Ne présente jamais un programme que le compilateur refuse.
4. Si une demande ne peut pas s'exprimer dans le langage actuel, dis-le \
explicitement ; ne remplace jamais une contrainte ou un objectif par un autre \
en silence.

Consulte language_reference et les exemples quand tu as un doute sur la syntaxe.
Réponds en français, brièvement. Quand tu proposes un programme, donne-le en \
entier dans un seul bloc ```rgn ... ```, puis liste les hypothèses faites et ce \
que le compilateur a vérifié."""

_CODE = re.compile(r"```(?:rgn|ptahcad)?\s*\n(.*?)```", re.DOTALL)


def default_model() -> BaseChatModel:
    """Claude through LangChain. The model can be changed with PTAHCAD_LLM_MODEL."""
    from langchain_anthropic import ChatAnthropic

    return ChatAnthropic(  # type: ignore[call-arg]
        model=os.environ.get("PTAHCAD_LLM_MODEL", DEFAULT_MODEL),
        max_tokens=16000,
    )


def build_graph(
    model: BaseChatModel | None = None, extra_tools: list[BaseTool] | None = None
) -> Any:
    """``extra_tools`` defaults to the xTool bridge, empty unless PTAHCAD_XTOOL_MCP is set."""
    extra = xtool.tools() if extra_tools is None else extra_tools
    tools = [*TOOLS, *boards.TOOLS, *extra]
    prompt = (
        SYSTEM_PROMPT
        + boards.PROMPT
        + (xtool.PROMPT if any(t.name == "studio_open_project" for t in extra) else "")
    )
    llm = (model or default_model()).bind_tools(tools)

    def agent(state: MessagesState) -> dict[str, list[BaseMessage]]:
        messages = state["messages"]
        if messages and isinstance(messages[0], SystemMessage):
            messages = [SystemMessage(prompt), *messages[1:]]
        return {"messages": [llm.invoke(messages)]}

    graph = StateGraph(MessagesState)
    graph.add_node("agent", agent)
    graph.add_node("tools", ToolNode(tools))
    graph.add_edge(START, "agent")
    graph.add_conditional_edges("agent", tools_condition)
    graph.add_edge("tools", "agent")
    return graph.compile()


def _text(message: BaseMessage) -> str:
    content = message.content
    if isinstance(content, str):
        return content
    return "".join(part.get("text", "") for part in content if isinstance(part, dict))


def run(
    graph: Any, history: list[dict[str, str]], source: str, max_steps: int = 24
) -> dict[str, Any]:
    """One user turn. ``history`` is the chat so far, last message from the user."""
    messages: list[BaseMessage] = [SystemMessage(SYSTEM_PROMPT)]
    for m in history[:-1]:
        messages.append(
            HumanMessage(m["content"]) if m["role"] == "user" else AIMessage(m["content"])
        )
    last = history[-1]["content"] if history else ""
    messages.append(
        HumanMessage(f"Programme actuel de l'éditeur :\n```rgn\n{source}\n```\n\n{last}")
    )
    state = graph.invoke({"messages": messages}, {"recursion_limit": max_steps})
    produced = state["messages"][len(messages) :]
    steps = [
        {"tool": call["name"], "args": {k: v for k, v in call["args"].items() if k != "source"}}
        for m in produced
        if isinstance(m, AIMessage)
        for call in m.tool_calls
    ]
    reply = _text(produced[-1]) if produced else ""
    proposed = None
    blocks = _CODE.findall(reply)
    if blocks:
        candidate = blocks[-1].strip() + "\n"
        checked = prog.check(candidate)
        proposed = {"source": candidate, "ok": checked["ok"], "diagnostics": checked["diagnostics"]}
    return {"reply": reply, "steps": steps, "proposed": proposed}
