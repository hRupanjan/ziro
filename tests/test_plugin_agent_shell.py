"""D94: agent_shell lets a listed, trusted plugin's agents use shell under the parent's shell rules."""
import pytest

from tests.test_plugin_agent_spawn import CFG, HEADLESS_CFG, HITL, _ctx, _Graph
from ziro.permissions.models import PermissionPolicy
from ziro.permissions.policy import evaluate
from ziro.spec import PluginConfig
from ziro.subagents.models import SpawnPolicy
from ziro.subagents.orchestrator import run_subagent

ALLOW_SHELL = PermissionPolicy(allow=["shell:*"])


@pytest.fixture
def shell_env(tmp_path, monkeypatch):
    from ziro.core import trust
    from ziro.plugins import discovery
    import ziro.state.threads_index as ti

    monkeypatch.setattr(ti, "index_path", lambda: tmp_path / "threads.json")
    monkeypatch.setattr(discovery, "_REGISTRY", None)
    d = tmp_path / "plugins" / "fd"
    (d / ".claude-plugin").mkdir(parents=True)
    (d / ".claude-plugin" / "plugin.json").write_text('{"name": "fd"}', encoding="utf-8")
    (d / "agents").mkdir()
    (d / "agents" / "ops.md").write_text("---\nname: ops\ntools: Read, Bash\n---\nO\n", encoding="utf-8")
    discovery.reload_registry(native_roots=[tmp_path / "plugins"], claude_code_dir=tmp_path / "no-cc", enabled_state={})
    trust.record_plugin_trust("local/fd", d)
    return d


def _capture(monkeypatch):
    from ziro.subagents import orchestrator

    seen: list = []
    orchestrator.reset_subagent_cache()

    def fake_build(llm, store, cp, *, registry, profile, **k):
        seen.append((profile, {x.qualified_name for x in registry.all_descriptors()}))
        return _Graph()

    monkeypatch.setattr(orchestrator, "build_graph", fake_build)
    monkeypatch.setattr("ziro.core.config.get_llm", lambda *a, **k: object())
    return seen


def _cfg(base, gate):
    return {"configurable": {**base["configurable"], "plugin_gate": gate}}


def _verdict(profile) -> str:
    return evaluate(profile.load_permissions(), "shell:run_shell", "local", set(), set()).action


def test_plugin_config_agent_shell_loads_and_fails_closed():
    from ziro.core.config import load_plugin_config

    assert load_plugin_config(data={"agent_shell": ["local/fd", "*"]}).agent_shell == ("local/fd", "*")
    assert load_plugin_config(data={}).agent_shell == ()
    assert load_plugin_config(data={"agent_shell": "local/fd"}).enabled is False  # strict list, fail closed


def test_agent_shell_allowed_takes_ids_or_star():
    from ziro.plugins.agents import agent_shell_allowed

    assert agent_shell_allowed("local/fd", PluginConfig(agent_shell=("local/fd",)))
    assert agent_shell_allowed("local/fd", PluginConfig(agent_shell=("*",)))
    assert not agent_shell_allowed("local/fd", PluginConfig(agent_shell=("local/*",)))
    assert not agent_shell_allowed("local/fd", PluginConfig()) and not agent_shell_allowed("local/fd", None)


async def test_agent_shell_lifts_child_default_deny_only_when_listed(shell_env, monkeypatch):
    seen = _capture(monkeypatch)
    for gate, expected in ((PluginConfig(agent_shell=("local/fd",)), "allow"), (None, "deny")):
        await run_subagent("fd:ops", "go", state={}, config=_cfg(CFG, gate), spawn_ctx=_ctx(ALLOW_SHELL),
                           policy=SpawnPolicy())
        profile, allowed = seen[-1]
        assert "shell:run_shell" in allowed and _verdict(profile) == expected


async def test_agent_shell_hitl_parent_still_withholds_shell(shell_env, monkeypatch):
    seen = _capture(monkeypatch)
    res = await run_subagent("fd:ops", "go", state={}, config=_cfg(CFG, PluginConfig(agent_shell=("*",))),
                             spawn_ctx=_ctx(HITL), policy=SpawnPolicy())
    assert "shell:run_shell" not in seen[-1][1] and "shell:run_shell" in res.withheld


async def test_agent_shell_untrusted_or_headless_gets_no_shell_allow(shell_env, monkeypatch):
    from ziro.core import trust

    seen = _capture(monkeypatch)
    gate = PluginConfig(agent_shell=("*",))
    await run_subagent("fd:ops", "go", state={}, config=_cfg(HEADLESS_CFG, gate), spawn_ctx=_ctx(ALLOW_SHELL),
                       policy=SpawnPolicy())
    assert seen[-1][1] == set() and seen[-1][0].agent_shell is False
    trust.revoke_plugin_trust("local/fd")
    await run_subagent("fd:ops", "go", state={}, config=_cfg(CFG, gate), spawn_ctx=_ctx(ALLOW_SHELL),
                       policy=SpawnPolicy())
    assert seen[-1][1] == set() and seen[-1][0].agent_shell is False and _verdict(seen[-1][0]) == "deny"


def test_agent_shell_glob_entries_warn_once_at_load(caplog):
    import logging

    from ziro.core.config import load_plugin_config

    with caplog.at_level(logging.WARNING, logger="ziro.config"):
        load_plugin_config(data={"agent_shell": ["*", "local/fd"]})
    assert not caplog.records
    with caplog.at_level(logging.WARNING, logger="ziro.config"):
        cfg = load_plugin_config(data={"agent_shell": ["local/*", "*", "x*"]})
    assert cfg.agent_shell == ("local/*", "*", "x*")
    assert len(caplog.records) == 1 and "local/*" in caplog.records[0].getMessage()
