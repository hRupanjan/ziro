"""Write scopes and the subagent memory write ceiling (C3).

A top-level agent writes every kind its ``MemoryConfig.write_scopes`` allows
(default: all three). A child runs under a ceiling threaded into its config:
its own ``write_scopes`` intersected with the parent's kinds, plus its own
``agent`` scope. The ceiling mirrors the permission intersection and never
widens a child.
"""

import pytest

from ziro.memory.models import MemoryConfig
from ziro.memory.write_scopes import ALL_KINDS, child_write_kinds, write_kinds


def test_top_level_defaults_to_all_kinds():
    assert write_kinds({"configurable": {}}, MemoryConfig()) == {"user", "project", "agent"}


def test_top_level_narrowed():
    assert write_kinds({"configurable": {}}, MemoryConfig(write_scopes=["agent"])) == {"agent"}


def test_child_without_key_is_agent_only():
    assert write_kinds({"configurable": {"subagent_depth": 1}}, MemoryConfig(write_scopes=["user"])) == {"agent"}


def test_child_default_is_agent_only():
    assert child_write_kinds(MemoryConfig(), frozenset(ALL_KINDS)) == ["agent"]


def test_child_user_allowed_when_parent_allows():
    assert child_write_kinds(MemoryConfig(write_scopes=["user"]), frozenset(ALL_KINDS)) == ["agent", "user"]


def test_child_cannot_exceed_parent():
    assert child_write_kinds(MemoryConfig(write_scopes=["user", "project"]), frozenset({"agent"})) == ["agent"]


@pytest.fixture(autouse=True)
def _stub_subagent_profile(monkeypatch):
    """Resolve any spawned child id to the lightweight test double."""
    from tests.test_subagents import _fake_profile
    from ziro.subagents import orchestrator

    monkeypatch.setattr(orchestrator, "get_subagent_profile", _fake_profile, raising=False)


async def test_run_subagent_threads_memory_write_kinds(monkeypatch):
    from tests.test_subagents import _FakeChildGraph, _config, _policy, _spawn_ctx
    from ziro.subagents import orchestrator

    fake = _FakeChildGraph()
    monkeypatch.setattr(orchestrator, "get_child_graph", lambda *a, **k: fake)

    result = await orchestrator.run_subagent(
        "researcher", "task", state={"subagent_runs": []},
        config=_config(), spawn_ctx=_spawn_ctx(), policy=_policy(),
    )
    assert result.status == "completed"
    assert fake.calls[0][1]["configurable"]["memory_write_kinds"] == ["agent"]


async def test_run_subagent_parent_key_beats_spawn_default(monkeypatch):
    """A child of a child takes its ceiling from the parent config key, not from
    the (wider) SpawnContext default."""
    from tests.test_subagents import _FakeChildGraph, _config, _fake_profile, _policy, _spawn_ctx
    from ziro.subagents import orchestrator

    def _profile(agent_id: str):
        profile = _fake_profile(agent_id)
        profile.load_memory_config = lambda: MemoryConfig(write_scopes=["user", "project"])
        return profile

    fake = _FakeChildGraph()
    monkeypatch.setattr(orchestrator, "get_child_graph", lambda *a, **k: fake)
    monkeypatch.setattr(orchestrator, "get_subagent_profile", _profile, raising=False)

    await orchestrator.run_subagent(
        "researcher", "task", state={"subagent_runs": []},
        config=_config(memory_write_kinds=["user"]), spawn_ctx=_spawn_ctx(), policy=_policy(),
    )
    assert fake.calls[0][1]["configurable"]["memory_write_kinds"] == ["agent", "user"]


def test_empty_write_scopes_means_none_not_all():
    assert write_kinds({"configurable": {}}, MemoryConfig(write_scopes=[])) == frozenset()


def test_profile_empty_write_scopes_means_none_not_all():
    from ziro.memory.write_scopes import profile_write_kinds

    class _Profile:
        def load_memory_config(self):
            return MemoryConfig(write_scopes=[])

    assert profile_write_kinds(_Profile()) == frozenset()


def test_child_empty_write_scopes_is_agent_only():
    assert child_write_kinds(MemoryConfig(write_scopes=[]), frozenset(ALL_KINDS)) == ["agent"]


def test_ceiling_key_alone_marks_a_child_even_without_depth():
    """Fail closed: a threaded ceiling is honoured whatever subagent_depth says."""
    config = {"configurable": {"memory_write_kinds": ["agent"]}}
    assert write_kinds(config, MemoryConfig()) == {"agent"}


def test_depth_zero_present_is_still_a_child():
    config = {"configurable": {"subagent_depth": 0}}
    assert write_kinds(config, MemoryConfig()) == {"agent"}
