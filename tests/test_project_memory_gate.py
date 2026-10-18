"""D8 hermeticity: project-memory tools must honor MemoryConfig.project_memory_enabled.

Regression for the bug where ``make_memory_tools`` was called from
``build_local_registry`` WITHOUT the profile's real memory config, so an
SDK-hermetic agent (SpecProfile forces ``project_memory_enabled=False``) could
still have its model call ``save_memory(scope="project")`` /
``load_project_memory`` and touch ``~/.ziro/projects/<key>/memory`` on disk.
With the C3 surface the disabled config resolves no ``project`` scope at all,
so both calls are refused and nothing is read or written.
"""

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


class _FakeStore:
    def __init__(self):
        self.puts = []

    def search(self, ns, query=None, limit=None, offset=0):
        return []

    def put(self, ns, key, value):
        self.puts.append((ns, key, value))


def _tools(store, mem_cfg=None):
    cfg = mem_cfg or MemoryConfig()
    return {t.name: t for t in make_memory_tools(ZiroMemoryProvider(store, cfg), cfg)}


async def test_save_memory_project_scope_disabled_does_not_write(tmp_path: Path):
    store = _FakeStore()
    ws = tmp_path / "proj"
    ws.mkdir()
    cfg = RunnableConfig(configurable={"user_id": "u", "workspace": str(ws)})
    tools = _tools(store, MemoryConfig(project_memory_enabled=False))
    out = await tools["save_memory"].ainvoke(
        {
            "content": "uv sync installs deps",
            "scope": "project",
            "name": "uses-uv",
            "description": "deps via uv",
        },
        cfg,
    )
    assert out == "rejected: scope 'project' is not writable here"
    assert pm.read_facts(ws) == []
    assert not store.puts


async def test_load_project_memory_disabled_does_not_read(tmp_path: Path):
    store = _FakeStore()
    ws = tmp_path / "proj"
    ws.mkdir()
    # A fact exists on disk (written with the default-enabled config) — the
    # disabled tool must refuse to read it, not just fail to find it.
    pm.write_fact("n", "d", "the body", workspace=ws)
    cfg = RunnableConfig(configurable={"user_id": "u", "workspace": str(ws)})
    tools = _tools(store, MemoryConfig(project_memory_enabled=False))
    out = await tools["load_project_memory"].ainvoke({"name": "n"}, cfg)
    assert out == "not found: project:n"


async def test_save_memory_project_scope_default_enabled_still_writes(tmp_path: Path):
    """Regression guard: the gate must not break the enabled (default) path."""
    store = _FakeStore()
    ws = tmp_path / "proj"
    ws.mkdir()
    cfg = RunnableConfig(configurable={"user_id": "u", "workspace": str(ws)})
    tools = _tools(store, MemoryConfig(project_memory_enabled=True))
    out = await tools["save_memory"].ainvoke(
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
    assert not store.puts


async def test_build_local_registry_threads_profile_memory_config(tmp_path: Path):
    """End-to-end: build_local_registry(store, profile) must pass the
    PROFILE's real MemoryConfig into make_memory_tools, not a bare default.

    A SpecProfile (SDK path) forces project_memory_enabled=False (D8); before
    this fix, build_local_registry called ``make_memory_tools(store)`` with no
    config, so the tool closure always saw the library default
    (project_memory_enabled=True) regardless of the profile.
    """
    from langgraph.store.memory import InMemoryStore

    from ziro.profiles.spec_profile import SpecProfile
    from ziro.spec import AgentSpec
    from ziro.tools.bootstrap import build_local_registry

    profile = SpecProfile(AgentSpec(name="T"))
    assert profile.load_memory_config().project_memory_enabled is False

    reg = build_local_registry(InMemoryStore(), profile=profile)
    (save_memory,) = reg.get(["memory:save_memory"])

    ws = tmp_path / "proj"
    ws.mkdir()
    cfg = RunnableConfig(configurable={"user_id": "u", "workspace": str(ws)})
    out = await save_memory.ainvoke(
        {"content": "x", "scope": "project", "name": "n", "description": "d"},
        cfg,
    )
    assert out == "rejected: scope 'project' is not writable here"
    assert pm.read_facts(ws) == []
