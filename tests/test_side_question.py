"""F44 Part C: ``/side``, a tool-less side question over the settled checkpoint."""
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
    from ziro.core.embeddings import EmbeddingsProvider

    monkeypatch.setattr(EmbeddingsProvider, "start_warming", lambda self: None)


def _fake_llm(reply: str = "noted"):
    llm = MagicMock()
    llm.bind_tools.return_value = llm
    llm.with_retry.return_value = llm
    llm.invoke.return_value = AIMessage(content=reply)
    return llm


def _runner(llm, saver):
    from ziro.runtime.runner import TurnRunner

    return TurnRunner(
        "alice", agent=None, thread_id=None, interactive=False,
        profile=SpecProfile(AgentSpec(name="echo", system_prompt="You are Echo.")),
        llm=llm, store=InMemoryStore(), checkpointer=saver,
    )


async def _turn(runner, text: str):
    from ziro.graph.interrupts import render_non_interactive

    human, _ = runner.make_human(text, None)
    return await runner.run_turn(human, renderer=render_non_interactive)


async def test_agent_node_uses_render_system_prompt():
    from ziro.graph.nodes import model_input, render_system_prompt
    from ziro.state.snapshot import latest_values

    llm, saver = _fake_llm(), MemorySaver()
    runner = _runner(llm, saver)
    async with runner.session():
        await _turn(runner, "hello there")
        values = await latest_values(saver, runner.thread_id)
        assert values is not None
        sent = llm.invoke.call_args[0][0]
        system = sent[0]
        assert isinstance(system, SystemMessage)
        assert system.content == render_system_prompt(
            runner.profile, runner._registry, runner.config["configurable"], values
        )
        msgs = list(values["messages"])
        assert isinstance(msgs[-1], AIMessage)
        built = model_input(
            msgs[:-1], model=runner.active_model, provider=runner.active_provider, thread_id=runner.thread_id
        )
        assert built.messages == sent[1:]
