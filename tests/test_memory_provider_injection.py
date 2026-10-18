"""``create_agent(memory=<MemoryProvider>)``: a host memory provider (C3).

A bare ``MemoryProvider`` enables memory with that provider and nothing touches
the ziro store: the tools serve index/search/read/save/forget straight from the
host, drafts validated by ziro first. A ``BaseStore`` keeps its old meaning
(inject the long-term store for the default provider).
"""

from __future__ import annotations

from contextlib import contextmanager
from unittest.mock import MagicMock

import pytest
from langchain_core.messages import AIMessage
from langgraph.checkpoint.memory import MemorySaver
from langgraph.store.memory import InMemoryStore

from ziro.memory.provider import Accepted, MemoryIndex


@pytest.fixture(autouse=True)
def _sandbox_state_files(tmp_path, monkeypatch):
    """Keep runner state files off the dev checkout."""
    monkeypatch.setenv("ZIRO_WORKSPACE", str(tmp_path / "ws"))
    monkeypatch.setenv("ZIRO_HOME", str(tmp_path / "home"))
    (tmp_path / "ws").mkdir()


@pytest.fixture(autouse=True)
def _no_heavy_warmup(monkeypatch):
    """Keep the embeddings model + tool index off the test path."""
    from ziro.core.embeddings import EmbeddingsProvider

    monkeypatch.setattr(EmbeddingsProvider, "start_warming", lambda self: None)


def _fake_llm():
    llm = MagicMock()
    llm.bind_tools.return_value = llm
    llm.with_retry.return_value = llm
    llm.invoke.return_value = AIMessage(content="pong")
    return llm


class RecordingMemory:
    """Host-provider double: canned results, every call recorded."""

    def __init__(self):
        self.calls: list[tuple] = []

    async def index(self, scopes, budget_tokens):
        self.calls.append(("index", scopes, budget_tokens))
        return MemoryIndex([], "v")

    async def search(self, scopes, query, k):
        self.calls.append(("search", scopes, query, k))
        return []

    async def get(self, scope, id):
        self.calls.append(("get", scope, id))
        return None

    async def save(self, scope, draft, *, origin):
        self.calls.append(("save", scope, draft, origin))
        return Accepted("agent:host-1")

    async def forget(self, scope, id):
        self.calls.append(("forget", scope, id))
        return False


async def test_host_provider_serves_tools_without_ziro_store(monkeypatch):
    from ziro.agent import create_agent
    from ziro.runtime import runner as runner_mod

    provider = RecordingMemory()
    shared = InMemoryStore()

    @contextmanager
    def fake_get_store():
        yield shared

    monkeypatch.setattr(runner_mod, "get_store", fake_get_store)
    agent = create_agent(
        llm=_fake_llm(), memory=provider, checkpointer=MemorySaver(), user="alice"
    )
    async with agent:
        registry = agent._ensure_runner().tool_registry
        assert registry is not None
        (search_tool,) = registry.get(["memory:search_memory"])
        (save_tool,) = registry.get(["memory:save_memory"])
        config = {"configurable": {"user_id": "alice"}}
        await search_tool.ainvoke({"query": "uv"}, config)
        out = await save_tool.ainvoke({"content": "prefers uv"}, config)

    assert [call[0] for call in provider.calls] == ["search", "save"]
    assert out == "saved: agent:host-1"
    assert shared.list_namespaces(prefix=("memory",)) == []


def test_bare_provider_enables_memory():
    from ziro.memory.ziro_provider import memory_provider_for
    from ziro.profiles.spec_profile import SpecProfile
    from ziro.spec import AgentSpec

    provider = RecordingMemory()
    profile = SpecProfile(AgentSpec(name="host", memory=provider))
    assert profile.load_memory_config().enabled is True
    assert memory_provider_for(profile, InMemoryStore()) is provider


def test_basestore_still_injects_store():
    from ziro.agent import create_agent

    store = InMemoryStore()
    agent = create_agent(llm=_fake_llm(), memory=store, checkpointer=MemorySaver(), user="alice")
    runner = agent._ensure_runner()
    assert runner._injected_store is store


def test_bundled_agents_bind_new_memory_tools():
    from ziro.core.agent_profiles import get_agent_profile

    for agent_id in ("default", "analyst", "architect", "coder", "product_manager"):
        core = get_agent_profile(agent_id).load_tool_policy().core_tools
        for name in ("memory:search_memory", "memory:read_memory", "memory:forget_memory"):
            assert name in core, f"{agent_id} misses {name}"
