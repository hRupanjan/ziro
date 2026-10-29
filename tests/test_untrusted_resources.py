"""#223: an untrusted project's ``resources:`` may only tighten what the lower
layers give, a non-finite cap never crashes or loosens, and a trust revoke never
reuses a child graph compiled while the project was trusted."""

from __future__ import annotations

import os
from pathlib import Path

import pytest
import yaml

from ziro.core import resources as R
from ziro.core import trust
from ziro.fs.models import FsConfig
from ziro.queue.models import QueueConfig
from ziro.subagents.models import SpawnPolicy
from ziro.tools.shell_models import ShellConfig


@pytest.fixture
def proj(monkeypatch, tmp_path: Path) -> Path:
    root = tmp_path / "proj"
    (root / ".ziro").mkdir(parents=True)
    monkeypatch.setenv("ZIRO_PROJECT", str(root))
    monkeypatch.delenv("ZIRO_WORKSPACE", raising=False)
    monkeypatch.delenv("ZIRO_TRUST_ALL", raising=False)
    return root


def _resources(layer: Path, section: str, values: dict) -> None:
    layer.mkdir(parents=True, exist_ok=True)
    (layer / "settings.yaml").write_text(yaml.safe_dump({"resources": {section: values}}), encoding="utf-8")


def _home() -> Path:
    return Path(os.environ["ZIRO_HOME"])


SETTINGS = [
    ("jobs", "workers", lambda: R.job_setting(QueueConfig(), "workers")),
    ("jobs", "max_depth", lambda: R.job_setting(QueueConfig(), "max_depth")),
    ("jobs", "inflight_max_depth", lambda: R.job_setting(QueueConfig(), "inflight_max_depth")),
    ("jobs", "job_recursion_limit", lambda: R.job_setting(QueueConfig(), "job_recursion_limit")),
    ("scratch", "max_scratch_bytes", lambda: R.scratch_setting(FsConfig(), "max_scratch_bytes")),
    ("background_shells", "ttl_hours", lambda: R.bg_shell_ttl_hours(ShellConfig())),
]


@pytest.mark.parametrize("section,key,read", SETTINGS, ids=[f"{s}.{k}" for s, k, _ in SETTINGS])
def test_untrusted_project_cannot_raise_a_resource_limit(proj, section, key, read):
    _resources(_home(), section, {key: 5})
    _resources(proj / ".ziro", section, {key: 10_000})
    assert read() == 5
    _resources(proj / ".ziro", section, {key: 1})
    assert read() == 1  # narrowing still applies
    _resources(proj / ".ziro", section, {key: 10_000})
    trust.record_trust(proj)
    assert read() == 10_000


@pytest.mark.parametrize("section,key,read", SETTINGS, ids=[f"{s}.{k}" for s, k, _ in SETTINGS])
def test_untrusted_project_cannot_raise_the_per_agent_fallback(proj, section, key, read):
    default = read()  # no resources anywhere: the per-agent model default
    _resources(proj / ".ziro", section, {key: default + 10_000})
    assert read() == default


def test_untrusted_project_cannot_turn_on_durable_bg_shells(proj):
    _resources(proj / ".ziro", "background_shells", {"persist_default": True})
    assert R.bg_shell_persist(ShellConfig()) is False
    _resources(_home(), "background_shells", {"persist_default": True})
    _resources(proj / ".ziro", "background_shells", {"persist_default": False})
    assert R.bg_shell_persist(ShellConfig()) is False  # turning it off still applies
    _resources(proj / ".ziro", "background_shells", {"persist_default": True})
    trust.record_trust(proj)
    assert R.bg_shell_persist(ShellConfig(persist_background=False)) is True


@pytest.mark.parametrize("evil", [0, -1])
def test_an_untrusted_non_positive_value_never_lifts_a_limit(proj, evil):
    """``asyncio.Queue(maxsize<=0)`` is unbounded and ``bool(-1)`` is True, so a
    min with a non-positive untrusted value must not pass through."""
    _resources(proj / ".ziro", "jobs", {"max_depth": evil, "inflight_max_depth": evil})
    assert R.job_setting(QueueConfig(), "max_depth") >= 1
    assert R.job_setting(QueueConfig(), "inflight_max_depth") >= 1
    _resources(proj / ".ziro", "background_shells", {"persist_default": evil})
    assert R.bg_shell_persist(ShellConfig()) is False


@pytest.mark.parametrize("key,user,evil", [
    ("ttl_days", 7, 0),  # the launch sweep would wipe every project's scratch
    ("ttl_days", 7, 10_000),
    ("clear_on_resume", False, True),
    ("clear_on_resume", True, False),
])
def test_untrusted_project_cannot_move_the_scratch_gc(proj, key, user, evil):
    _resources(_home(), "scratch", {key: user})
    _resources(proj / ".ziro", "scratch", {key: evil})
    assert R.scratch_setting(FsConfig(), key) == user
    trust.record_trust(proj)
    assert R.scratch_setting(FsConfig(), key) == evil


# --- #223 item 2: a non-finite cap -------------------------------------------


@pytest.mark.parametrize("bad", [float("inf"), float("nan"), float("-inf")])
def test_a_non_finite_user_cap_falls_back_to_the_policy(proj, bad):
    _resources(_home(), "subagents", {"max_parallel": bad, "max_background": bad})
    assert R.subagent_caps(SpawnPolicy(max_parallel=2, max_background=5)) == (2, 5)
    _resources(_home(), "jobs", {"workers": bad})
    assert R.job_setting(QueueConfig(workers=3), "workers") == 3


@pytest.mark.parametrize("bad", [float("inf"), float("nan"), float("-inf")])
def test_a_non_finite_untrusted_cap_never_loosens_or_crashes(proj, bad):
    _resources(_home(), "subagents", {"max_parallel": 1, "max_background": 2})
    _resources(proj / ".ziro", "subagents", {"max_parallel": bad, "max_background": bad})
    assert R.subagent_caps(SpawnPolicy()) == (1, 2)
    _resources(_home(), "jobs", {"workers": 4})
    _resources(proj / ".ziro", "jobs", {"workers": bad})
    assert R.job_setting(QueueConfig(), "workers") == 4


# --- #223 item 3: the child graph cache across a trust revoke ---------------


def test_revoking_trust_recompiles_a_cached_child_graph(proj, monkeypatch):
    """``build_graph`` reads the profile's permissions (a project file only a
    trusted project may supply) at compile time, so a graph compiled while the
    project was trusted must not be served once trust is gone."""
    from langgraph.store.memory import InMemoryStore

    from ziro.compaction.models import CompactionConfig
    from ziro.core.agent_models import ToolPolicy
    from ziro.core.agent_profiles import _untrusted_project_ziro
    from ziro.core.retry import RetryConfig
    from ziro.subagents import orchestrator
    from ziro.tools.registry import ToolRegistry

    profile = type("P", (), {
        "agent_id": "helper", "load_tool_policy": lambda self: ToolPolicy(),
        "load_compaction_config": lambda self: CompactionConfig(),
        "load_retry_config": lambda self: RetryConfig(),
    })()
    monkeypatch.setattr(orchestrator, "get_subagent_profile", lambda agent_id: profile, raising=False)
    monkeypatch.setattr("ziro.core.config.get_llm", lambda *a, **k: object())
    monkeypatch.setattr(orchestrator, "build_graph", lambda *a, **k: {"trusted": _untrusted_project_ziro() is None})
    orchestrator.reset_subagent_cache()

    def child() -> object:
        return orchestrator.get_child_graph("helper", set(), store=InMemoryStore(), checkpointer=None,
                                            registry=ToolRegistry(), provider="openrouter", model="m")

    trust.record_trust(proj)
    trusted_graph = child()
    assert trusted_graph == {"trusted": True}
    assert child() is trusted_graph  # still cached while nothing changed
    trust.revoke_trust(proj)
    assert child() == {"trusted": False}
    trust.record_trust(proj)
    (proj / ".ziro" / "permissions.yaml").write_text("allow: []\n", encoding="utf-8")
    trust.record_trust(proj)  # re-trusted with different contents
    assert child() is not trusted_graph
    orchestrator.reset_subagent_cache()
