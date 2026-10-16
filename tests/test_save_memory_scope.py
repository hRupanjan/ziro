from pathlib import Path

import pytest
from langchain_core.runnables import RunnableConfig

import ziro.memory.project_memory as pm
from ziro.memory.models import MemoryConfig
from ziro.memory.tools import make_memory_tools
from ziro.memory.ziro_provider import ZiroMemoryProvider


@pytest.fixture(autouse=True)
def _home(monkeypatch, tmp_path: Path):
    monkeypatch.setenv("ZIRO_HOME", str(tmp_path / "home"))
    yield


class _FakeStore:  # a default (agent-scope) save must still reach the store
    def __init__(self):
        self.puts = []

    def search(self, ns, query=None, limit=None, offset=0):
        return []

    def put(self, ns, key, value):
        self.puts.append((ns, key, value))


def _tools(store):
    return {t.name: t for t in make_memory_tools(ZiroMemoryProvider(store, MemoryConfig()))}


async def test_agent_scope_hits_store(tmp_path: Path):
    store = _FakeStore()
    ws = tmp_path / "proj"
    ws.mkdir()
    cfg = RunnableConfig(configurable={"user_id": "u", "workspace": str(ws)})
    await _tools(store)["save_memory"].ainvoke(
        {"content": "I like terse replies"},
        cfg,
    )
    assert store.puts  # went to the store, not a file
    from ziro.core.paths import workspace_key

    assert store.puts[0][0] == ("memory", "u", "_ws", workspace_key(ws), "default")
    assert pm.read_facts(ws) == []


async def test_project_scope_writes_file(tmp_path: Path):
    store = _FakeStore()
    ws = tmp_path / "proj"
    ws.mkdir()
    cfg = RunnableConfig(configurable={"user_id": "u", "workspace": str(ws)})
    out = await _tools(store)["save_memory"].ainvoke(
        {
            "content": "uv sync installs deps",
            "scope": "project",
            "name": "uses-uv",
            "description": "deps via uv",
        },
        cfg,
    )
    assert out == "saved: project:uses-uv"
    facts = pm.read_facts(ws)
    assert [f.name for f in facts] == ["uses-uv"]
    assert not store.puts  # did NOT touch the store


async def test_load_project_memory_tool(tmp_path: Path):
    store = _FakeStore()
    ws = tmp_path / "proj"
    ws.mkdir()
    pm.write_fact("n", "d", "the body", workspace=ws)
    cfg = RunnableConfig(configurable={"user_id": "u", "workspace": str(ws)})
    out = await _tools(store)["load_project_memory"].ainvoke(
        {"name": "n"},
        cfg,
    )
    assert "the body" in out
