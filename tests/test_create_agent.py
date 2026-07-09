"""Monorepo phase 3 — create_agent/Agent facade: object-injection end to end,
user-at-chat-time binding, spec/kwargs exclusivity, deprecated Ziro alias."""
from __future__ import annotations

import subprocess
import sys
from unittest.mock import MagicMock

import pytest
from langchain_core.messages import AIMessage, SystemMessage
from langgraph.checkpoint.memory import MemorySaver
from langgraph.store.memory import InMemoryStore


@pytest.fixture(autouse=True)
def _sandbox_state_files(tmp_path, monkeypatch):
    monkeypatch.setenv("ZIRO_WORKSPACE", str(tmp_path / "ws"))
    monkeypatch.setenv("ZIRO_HOME", str(tmp_path / "home"))
    (tmp_path / "ws").mkdir()


@pytest.fixture(autouse=True)
def _no_heavy_warmup(monkeypatch):
    import ziro.graph.graph as graph_mod
    from ziro.core.embeddings import EmbeddingsProvider

    monkeypatch.setattr(graph_mod, "_schedule_tool_index", lambda registry: None)
    monkeypatch.setattr(EmbeddingsProvider, "start_warming", lambda self: None)


def _fake_llm():
    llm = MagicMock()
    llm.bind_tools.return_value = llm
    llm.with_retry.return_value = llm
    llm.invoke.return_value = AIMessage(content="pong")
    return llm


def test_create_agent_chat_roundtrip_with_injected_objects():
    from ziro import create_agent

    llm = _fake_llm()
    agent = create_agent(
        llm=llm, system_prompt="You are Echo.",
        memory=InMemoryStore(), checkpointer=MemorySaver(),
    )
    try:
        assert agent.chat("hi", user="alice") == "pong"
        sys_msg = next(
            m for m in llm.invoke.call_args[0][0] if isinstance(m, SystemMessage)
        )
        assert "You are Echo." in sys_msg.content
        assert agent.agent_id == "custom"
    finally:
        agent.close()


def test_user_binds_once():
    from ziro import create_agent

    agent = create_agent(llm=_fake_llm(), memory=InMemoryStore(),
                         checkpointer=MemorySaver())
    try:
        agent.chat("hi", user="alice")
        with pytest.raises(RuntimeError, match="alice"):
            agent.chat("hi", user="bob")
    finally:
        agent.close()


def test_no_user_anywhere_raises():
    from ziro import create_agent

    agent = create_agent(llm=_fake_llm())
    try:
        with pytest.raises(RuntimeError, match="user"):
            agent.chat("hi")
    finally:
        agent.close()


def test_spec_kwarg_accepted_directly():
    from ziro import Agent, AgentSpec, create_agent

    spec = AgentSpec(name="direct")
    agent = create_agent(spec=spec)
    try:
        assert isinstance(agent, Agent)
        assert agent._spec is spec
    finally:
        agent.close()


def test_spec_exclusive_with_field_kwargs():
    from ziro import AgentSpec, create_agent

    with pytest.raises(ValueError, match="spec="):
        create_agent(spec=AgentSpec(), system_prompt="x")


def test_normalizations():
    from langchain_core.tools import tool

    from ziro import ToolConfig, create_agent

    @tool
    def echo(text: str) -> str:
        """Echo."""
        return text

    agent = create_agent(tools=["rag:search_rag", echo], subagents=["scout"])
    try:
        spec = agent._spec
        assert spec.tools == ToolConfig(core=("rag:search_rag", echo))
        assert spec.subagents.allowed_children == ["scout"]
    finally:
        agent.close()


def test_ziro_alias_deprecated_but_working(monkeypatch):
    import ziro.runtime.runner as runner_mod

    class _FakeRunner:
        def __init__(self, user, *, agent=None, thread_id=None, interactive=False,
                     model=None, reasoning_effort=None):
            self.user_id = user
            self.thread_id = "t-fake"
            self.profile = type("P", (), {"agent_id": "fake"})()

    monkeypatch.setattr(runner_mod, "TurnRunner", _FakeRunner)
    from ziro import Ziro

    with pytest.warns(DeprecationWarning, match="create_agent"):
        z = Ziro(user="t")
    assert z.agent_id == "fake"


def test_create_agent_construction_is_torch_free():
    code = (
        "import sys, ziro; a = ziro.create_agent(system_prompt='x'); "
        "assert 'torch' not in sys.modules, 'create_agent pulled torch'; "
        "assert 'ziro.runtime.runner' not in sys.modules, 'create_agent pulled the graph stack'; "
        "print('ok')"
    )
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
    assert out.returncode == 0, out.stderr
    assert "ok" in out.stdout
