"""Tests for F07 Human Handoff — the request_handoff core tool, handoff state,
and the integration with the shared F02 HITL interrupt mechanism (kind=handoff).

The tool path is the MVP: the LLM calls ``request_handoff(reason)``; the tool
raises the shared interrupt (``kind="handoff"``); the driver collects a human
reply and resumes; the human's text is returned as the ToolMessage.
"""

from __future__ import annotations

import asyncio
import os
import tempfile
from typing import Annotated, TypedDict

from langchain_core.messages import AnyMessage
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import END, START, StateGraph
from langgraph.graph.message import add_messages
from langgraph.types import Command

from ziro.graph.interrupts import (
    InterruptKind,
    InterruptRequest,
    InterruptResponse,
    render_non_interactive,
)
from ziro.handoff.models import HandoffConfig
from ziro.handoff.tools import make_handoff_tools


# --------------------------------------------------------------------------- #
# HandoffConfig
# --------------------------------------------------------------------------- #
def test_handoff_config_defaults():
    cfg = HandoffConfig()
    assert cfg.enabled is True
    assert cfg.fallback_message  # non-empty
    assert "{reason}" in cfg.operator_prompt


def test_handoff_config_override():
    cfg = HandoffConfig(enabled=False, fallback_message="bye")
    assert cfg.enabled is False
    assert cfg.fallback_message == "bye"


# --------------------------------------------------------------------------- #
# load_handoff_config — per-file fallback (mirrors load_compaction_config)
# --------------------------------------------------------------------------- #
def test_load_handoff_config_missing_file_yields_defaults():
    from ziro.core.config import load_handoff_config

    cfg = load_handoff_config("definitely_missing_handoff_policy.yaml")
    assert isinstance(cfg, HandoffConfig)
    assert cfg.enabled is True


def test_load_handoff_config_reads_file():
    from ziro.core.config import load_handoff_config

    with tempfile.NamedTemporaryFile(
        "w", suffix=".yaml", delete=False, encoding="utf-8"
    ) as f:
        f.write("enabled: false\nfallback_message: custom\n")
        path = f.name
    try:
        cfg = load_handoff_config(path)
        assert cfg.enabled is False
        assert cfg.fallback_message == "custom"
    finally:
        os.unlink(path)


def test_profile_load_handoff_config():
    from ziro.core.agent_profiles import get_agent_profile

    profile = get_agent_profile("researcher")
    cfg = profile.load_handoff_config()
    assert isinstance(cfg, HandoffConfig)


# --------------------------------------------------------------------------- #
# request_handoff tool — unit (stubbed interrupt)
# --------------------------------------------------------------------------- #
def _get_tool():
    tools = make_handoff_tools(HandoffConfig())
    assert len(tools) == 1
    tool = tools[0]
    assert tool.name == "request_handoff"
    return tool


def test_request_handoff_tool_raises_handoff_interrupt(monkeypatch):
    captured = {}

    def fake_interrupt(payload):
        captured.update(payload)
        return {"action": "Here is your human answer.", "source": "human"}

    monkeypatch.setattr("ziro.graph.interrupts.interrupt", fake_interrupt)
    tool = _get_tool()
    # The InjectedToolArg RunnableConfig is delivered via invoke(config=...), the
    # same way the DynamicToolNode passes the runtime config.
    result = tool.invoke(
        {"reason": "user needs account help"},
        config={"configurable": {"thread_id": "t-xyz"}},
    )
    assert captured["kind"] == "handoff"
    assert captured["reason"] == "user needs account help"
    assert captured["payload"]["thread_id"] == "t-xyz"
    assert captured["payload"]["category"] == "agent_request"
    # On resume the tool returns the human-authored text.
    assert result == "Here is your human answer."


def test_request_handoff_tool_falls_back_on_blank_reply(monkeypatch):
    cfg = HandoffConfig(fallback_message="FALLBACK")
    monkeypatch.setattr(
        "ziro.graph.interrupts.interrupt",
        lambda payload: {"action": "", "source": "human"},
    )
    tool = make_handoff_tools(cfg)[0]
    out = tool.invoke({"reason": "r", "config": {"configurable": {}}})
    assert out == "FALLBACK"


def test_request_handoff_tool_queue_returns_fallback(monkeypatch):
    """Non-interactive auto-resolve (__queue__) must not hang and must surface a
    usable reply (the fallback) rather than the bare sentinel."""
    cfg = HandoffConfig(fallback_message="A team member will follow up.")
    monkeypatch.setattr(
        "ziro.graph.interrupts.interrupt",
        lambda payload: {"action": "__queue__", "source": "auto_deny"},
    )
    tool = make_handoff_tools(cfg)[0]
    out = tool.invoke({"reason": "r", "config": {"configurable": {}}})
    assert out == "A team member will follow up."


# --------------------------------------------------------------------------- #
# Integration — the tool raises a real interrupt in a graph; resume injects text
# --------------------------------------------------------------------------- #
class _S(TypedDict):
    messages: Annotated[list[AnyMessage], add_messages]
    reply: str


def _handoff_node(state: _S) -> dict:
    tool = _get_tool()
    out = tool.invoke({"reason": "needs human", "config": {"configurable": {"thread_id": "ti"}}})
    return {"reply": out}


def _handoff_graph(checkpointer):
    g = StateGraph(_S)
    g.add_node("ask", _handoff_node)
    g.add_edge(START, "ask")
    g.add_edge("ask", END)
    return g.compile(checkpointer=checkpointer)


def test_tool_interrupt_then_resume_injects_human_reply():
    graph = _handoff_graph(InMemorySaver())
    config = {"configurable": {"thread_id": "h1"}}

    result = graph.invoke({"messages": []}, config=config)
    interrupts = result.get("__interrupt__")
    assert interrupts, "tool call must surface a handoff interrupt"

    intr = interrupts[0]
    req = InterruptRequest(**intr.value)
    assert req.kind == InterruptKind.HANDOFF
    assert req.reason == "needs human"

    # Resume with the same config (same thread) → human text injected.
    resp = InterruptResponse(action="Hello from a human operator.", source="human")
    final = graph.invoke(Command(resume={intr.id: resp.model_dump()}), config=config)
    assert "__interrupt__" not in final
    assert final["reply"] == "Hello from a human operator."


def test_non_interactive_queue_does_not_hang():
    """The __queue__ auto-resolve path resolves to the fallback and the graph
    reaches a normal end — automation never hangs."""
    graph = _handoff_graph(InMemorySaver())
    config = {"configurable": {"thread_id": "h-queue"}}

    result = graph.invoke({"messages": []}, config=config)
    intr = result["__interrupt__"][0]
    resp = render_non_interactive(InterruptRequest(**intr.value))
    assert resp.action == "__queue__"  # F02 handoff default
    final = graph.invoke(Command(resume={intr.id: resp.model_dump()}), config=config)
    assert "__interrupt__" not in final
    # Fallback (not the bare sentinel) is surfaced.
    assert final["reply"] == HandoffConfig().fallback_message


def test_resume_after_restart_sqlite():
    """Prod-parity: a separate process (fresh graph + checkpointer on the same
    db/thread) resumes the pending handoff with the same HITLResponse payload."""
    from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver

    tmp = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
    tmp.close()
    db_path = tmp.name
    config = {"configurable": {"thread_id": "restart-handoff"}}

    async def pause():
        async with AsyncSqliteSaver.from_conn_string(db_path) as cp1:
            graph1 = _handoff_graph(cp1)
            result = await graph1.ainvoke({"messages": []}, config=config)
            interrupts = result.get("__interrupt__")
            assert interrupts
            return interrupts[0].id

    async def resume(intr_id):
        async with AsyncSqliteSaver.from_conn_string(db_path) as cp2:
            graph2 = _handoff_graph(cp2)
            resp = InterruptResponse(action="Operator reply post-restart.", source="human")
            return await graph2.ainvoke(
                Command(resume={intr_id: resp.model_dump()}), config=config
            )

    try:
        intr_id = asyncio.run(pause())
        final = asyncio.run(resume(intr_id))
        assert "__interrupt__" not in final
        assert final["reply"] == "Operator reply post-restart."
    finally:
        os.unlink(db_path)


# --------------------------------------------------------------------------- #
# AgentState handoff fields
# --------------------------------------------------------------------------- #
def test_agent_state_has_handoff_fields():
    from ziro.graph.state import AgentState

    annotations = AgentState.__annotations__
    assert "handoff_active" in annotations
    assert "handoff_reason" in annotations


# --------------------------------------------------------------------------- #
# bootstrap registration — gated by enabled
# --------------------------------------------------------------------------- #
def test_bootstrap_registers_handoff_tool():
    from langgraph.store.memory import InMemoryStore

    from ziro.tools.bootstrap import build_local_registry

    registry = build_local_registry(InMemoryStore())
    names = [d.qualified_name for d in registry.all_descriptors()]
    assert "handoff:request_handoff" in names


def test_bootstrap_skips_handoff_tool_when_disabled(monkeypatch):
    from langgraph.store.memory import InMemoryStore

    from ziro.tools import bootstrap

    monkeypatch.setattr(
        bootstrap, "load_handoff_config", lambda: HandoffConfig(enabled=False)
    )
    registry = bootstrap.build_local_registry(InMemoryStore())
    names = [d.qualified_name for d in registry.all_descriptors()]
    assert "handoff:request_handoff" not in names
