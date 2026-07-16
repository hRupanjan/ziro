"""D8 hermeticity: project-memory tools must honor MemoryConfig.project_memory_enabled.

Regression for the bug where ``make_memory_tools(store)`` was called from
``build_local_registry`` WITHOUT the profile's real memory config, so an
SDK-hermetic agent (SpecProfile forces ``project_memory_enabled=False``) could
still have its model call ``save_memory(scope="project")`` /
``load_project_memory`` and touch ``~/.ziro/projects/<key>/memory`` on disk.
"""

from pathlib import Path

import pytest
from langchain_core.runnables import RunnableConfig

import ziro.graph.nodes as nodes
import ziro.memory.project_memory as pm
from ziro.memory.models import MemoryConfig


@pytest.fixture(autouse=True)
def _home(monkeypatch, tmp_path: Path):
    monkeypatch.setenv("ZIRO_HOME", str(tmp_path / "home"))
    yield


class _FakeStore:
    def __init__(self):
        self.puts = []

    def search(self, ns, query=None, limit=None):
        return []

    def put(self, ns, key, value):
        self.puts.append((ns, key, value))


def _tools(store, mem_cfg=None):
    return {t.name: t for t in nodes.make_memory_tools(store, mem_cfg)}


def test_save_memory_project_scope_disabled_does_not_write(tmp_path: Path):
    store = _FakeStore()
    ws = tmp_path / "proj"
    ws.mkdir()
    cfg = RunnableConfig(configurable={"user_id": "u", "workspace": str(ws)})
    tools = _tools(store, MemoryConfig(project_memory_enabled=False))
    out = tools["save_memory"].invoke(
        {
            "content": "uv sync installs deps",
            "scope": "project",
            "name": "uses-uv",
            "description": "deps via uv",
        },
        config=cfg,
    )
    assert out == "[project memory is disabled for this agent]"
    assert pm.read_facts(ws) == []
    assert not store.puts


def test_load_project_memory_disabled_does_not_read(tmp_path: Path):
    store = _FakeStore()
    ws = tmp_path / "proj"
    ws.mkdir()
    # A fact exists on disk (written with the default-enabled config) — the
    # disabled tool must refuse to read it, not just fail to find it.
    pm.write_fact("n", "d", "the body", workspace=ws)
    cfg = RunnableConfig(configurable={"user_id": "u", "workspace": str(ws)})
    tools = _tools(store, MemoryConfig(project_memory_enabled=False))
    out = tools["load_project_memory"].invoke({"name": "n"}, config=cfg)
    assert out == "[project memory is disabled for this agent]"


def test_save_memory_project_scope_default_enabled_still_writes(tmp_path: Path):
    """Regression guard: the gate must not break the enabled (default) path."""
    store = _FakeStore()
    ws = tmp_path / "proj"
    ws.mkdir()
    cfg = RunnableConfig(configurable={"user_id": "u", "workspace": str(ws)})
    tools = _tools(store, MemoryConfig(project_memory_enabled=True))
    out = tools["save_memory"].invoke(
        {
            "content": "uv sync installs deps",
            "scope": "project",
            "name": "uses-uv",
            "description": "deps via uv",
        },
        config=cfg,
    )
    assert out == "Saved project memory: uses-uv"
    facts = pm.read_facts(ws)
    assert [f.name for f in facts] == ["uses-uv"]
    assert not store.puts


def test_build_local_registry_threads_profile_memory_config(tmp_path: Path):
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
    out = save_memory.invoke(
        {"content": "x", "scope": "project", "name": "n", "description": "d"},
        config=cfg,
    )
    assert out == "[project memory is disabled for this agent]"
    assert pm.read_facts(ws) == []
