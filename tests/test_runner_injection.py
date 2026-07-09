"""Monorepo phase 3 — TurnRunner object injection: a spec-driven runner uses the
injected profile/llm/store/checkpointer, end to end through a real session."""
from __future__ import annotations

from unittest.mock import MagicMock

import pytest
from langchain_core.messages import AIMessage, SystemMessage
from langgraph.checkpoint.memory import MemorySaver
from langgraph.store.memory import InMemoryStore

from ziro.profiles.spec_profile import SpecProfile
from ziro.spec import AgentSpec


@pytest.fixture(autouse=True)
def _sandbox_state_files(tmp_path, monkeypatch):
    """run_turn records into the threads index; keep it off the dev checkout."""
    monkeypatch.setenv("ZIRO_WORKSPACE", str(tmp_path / "ws"))
    monkeypatch.setenv("ZIRO_HOME", str(tmp_path / "home"))
    (tmp_path / "ws").mkdir()


@pytest.fixture(autouse=True)
def _no_heavy_warmup(monkeypatch):
    """Keep the embeddings model + tool index off the test path."""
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


async def test_injected_objects_drive_a_real_turn():
    from ziro.graph.interrupts import render_non_interactive
    from ziro.runtime.runner import TurnRunner

    llm = _fake_llm()
    store = InMemoryStore()
    saver = MemorySaver()
    profile = SpecProfile(AgentSpec(name="inject", system_prompt="You are Echo."))
    runner = TurnRunner(
        "alice", agent=None, thread_id=None, interactive=False,
        profile=profile, llm=llm, store=store, checkpointer=saver,
    )
    assert runner.profile is profile

    async with runner.session():
        assert runner._store is store
        assert runner._checkpointer is saver
        human, _ = runner.make_human("hi", None)
        result = await runner.run_turn(human, renderer=render_non_interactive)

    assert result.reply == "pong"
    assert result.agent_id == "inject"
    sys_msg = next(m for m in llm.invoke.call_args[0][0] if isinstance(m, SystemMessage))
    assert "You are Echo." in sys_msg.content


async def test_profile_and_agent_are_mutually_exclusive():
    from ziro.runtime.runner import TurnRunner

    profile = SpecProfile(AgentSpec(name="x"))
    with pytest.raises(ValueError, match="agent=.*profile="):
        TurnRunner("alice", agent="researcher", thread_id=None, interactive=False,
                   profile=profile)


def test_yaml_path_signature_unchanged():
    """The YAML path must not require the new kwargs (back-compat with every
    existing caller and the _FakeRunner test doubles)."""
    import inspect

    from ziro.runtime.runner import TurnRunner

    sig = inspect.signature(TurnRunner.__init__)
    for name in ("profile", "llm", "store", "checkpointer"):
        assert sig.parameters[name].default is None
