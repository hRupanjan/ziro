import json

import pytest

from ziro.plugins import discovery
from ziro.plugins.registry import PluginRegistry


@pytest.fixture(autouse=True)
def _restore_registry(monkeypatch):
    from ziro.core import trust

    monkeypatch.setattr(discovery, "_REGISTRY", discovery._REGISTRY)
    monkeypatch.setattr(trust, "plugin_dangerous_allowed", lambda *a, **k: True)
    discovery._persona_cache.clear()


def _cfg(p, **extra):
    return {"plugin_active_ids": [p.id], "plugins_headless": False, **extra}


def _setup(tmp_path, settings, *, user_config=None):
    from ziro.plugins.adapters.import_claude_code import import_claude_code
    from ziro.plugins.models import PluginSource

    d = tmp_path / "p"
    (d / ".claude-plugin").mkdir(parents=True)
    manifest = {"name": "p"}
    if user_config:
        manifest["userConfig"] = user_config
    (d / ".claude-plugin" / "plugin.json").write_text(json.dumps(manifest), encoding="utf-8")
    (d / "agents").mkdir()
    (d / "agents" / "rev.md").write_text(
        "---\nname: rev\ndescription: d\n---\nYou are the reviewer at ${CLAUDE_PLUGIN_ROOT}.\n", encoding="utf-8")
    (d / "settings.json").write_text(json.dumps(settings), encoding="utf-8")
    p = import_claude_code(d, source=PluginSource(kind="local", locator=str(d)), scope="user")
    reg = PluginRegistry()
    reg.add(p)
    discovery._REGISTRY = reg
    return p


def test_override_from_active_plugin(tmp_path):
    p = _setup(tmp_path, {"agent": "rev"})
    out = discovery.plugin_persona_override(_cfg(p))
    assert out is not None and out.startswith("You are the reviewer at ")
    assert "${CLAUDE_PLUGIN_ROOT}" not in out
    assert discovery.plugin_persona_override({"plugin_active_ids": []}) is None


def test_namespaced_value_accepted(tmp_path):
    p = _setup(tmp_path, {"agent": "p:rev"})
    assert discovery.plugin_persona_override(_cfg(p))


def test_no_settings_no_override(tmp_path):
    p = _setup(tmp_path, {})
    assert discovery.plugin_persona_override(_cfg(p)) is None


def test_dropped_agent_component_is_tolerated(tmp_path):
    p = _setup(tmp_path, {"agent": "rev"})
    p.components = [c for c in p.components if c.kind != "agent"]  # Task 6 clears settings.agent; a stale one must not apply
    assert discovery.plugin_persona_override(_cfg(p)) is None


def test_blocked_agent_component_gives_no_override(tmp_path):
    uc = {"TOKEN": {"type": "string", "title": "t", "description": "d", "required": True}}
    p = _setup(tmp_path, {"agent": "rev"}, user_config=uc)
    for c in p.components:
        if c.kind == "agent":
            c.payload["user_config_refs"] = ["TOKEN"]
    assert discovery.plugin_persona_override(_cfg(p)) is None


def test_agent_file_escaping_the_plugin_root_is_ignored(tmp_path):
    p = _setup(tmp_path, {"agent": "rev"})
    (tmp_path / "outside.md").write_text("---\nname: x\n---\nESCAPED\n", encoding="utf-8")
    for c in p.components:
        if c.kind == "agent":
            c.path = "../outside.md"
    assert discovery.plugin_persona_override(_cfg(p)) is None


def test_node_helper_top_level_only(monkeypatch):
    from ziro.graph import nodes

    monkeypatch.setattr(discovery, "plugin_persona_override", lambda cfg: "X")
    assert nodes._plugin_persona({}) == "X"
    assert nodes._plugin_persona({"subagent_depth": 1}) is None

    def boom(cfg):
        raise RuntimeError("x")

    monkeypatch.setattr(discovery, "plugin_persona_override", boom)
    assert nodes._plugin_persona({}) is None


def test_untrusted_plugin_gets_no_override(tmp_path, monkeypatch):
    from ziro.core import trust

    p = _setup(tmp_path, {"agent": "rev"})
    assert discovery.plugin_persona_override(_cfg(p))
    discovery._persona_cache.clear()
    monkeypatch.setattr(trust, "plugin_dangerous_allowed", lambda *a, **k: False)
    assert discovery.plugin_persona_override(_cfg(p)) is None


def test_headless_run_gets_no_override(tmp_path):
    p = _setup(tmp_path, {"agent": "rev"})
    assert discovery.plugin_persona_override({"plugin_active_ids": [p.id]}) is None  # default is headless
    assert discovery.plugin_persona_override(_cfg(p, plugins_headless=True)) is None


def test_trust_gate_is_asked_with_the_plugin_entry_and_headless_flag(tmp_path, monkeypatch):
    from ziro.core import trust

    p = _setup(tmp_path, {"agent": "rev"})
    seen = []
    monkeypatch.setattr(trust, "plugin_dangerous_allowed", lambda *a, **k: seen.append((a[0], k)) or True)
    discovery.plugin_persona_override(_cfg(p))
    assert seen and seen[0][0] == p.id and seen[0][1]["headless"] is False and seen[0][1]["entry"] is p.trust_entry


def test_oversized_body_is_capped_with_a_note(tmp_path):
    p = _setup(tmp_path, {"agent": "rev"})
    big = "x" * 50_000
    (tmp_path / "p" / "agents" / "rev.md").write_text(f"---\nname: rev\ndescription: d\n---\n{big}\n", encoding="utf-8")
    out = discovery.plugin_persona_override(_cfg(p))
    assert out is not None and len(out) < 21_000 and "truncated" in out


def test_no_disk_work_when_no_plugin_declares_an_agent(tmp_path, monkeypatch):
    p = _setup(tmp_path, {})
    monkeypatch.setattr(discovery, "active_ids_from_configurable",
                        lambda c: (_ for _ in ()).throw(AssertionError("resolved the active set")))
    assert discovery.plugin_persona_override(_cfg(p)) is None


def test_result_is_cached_per_thread_briefly(tmp_path, monkeypatch):
    p = _setup(tmp_path, {"agent": "rev"})
    calls = []
    real = discovery.active_ids_from_configurable
    monkeypatch.setattr(discovery, "active_ids_from_configurable", lambda c: calls.append(1) or real(c))
    cfg = _cfg(p, thread_id="t1")
    assert discovery.plugin_persona_override(cfg) == discovery.plugin_persona_override(cfg)
    assert len(calls) == 1


def test_users_own_soul_wins_over_the_plugin_persona(monkeypatch):
    from ziro.graph import nodes

    monkeypatch.setattr(discovery, "plugin_persona_override", lambda cfg: "PLUGIN")
    assert nodes._soul_with_plugin("", {}) == "PLUGIN"
    assert nodes._soul_with_plugin("  ", {}) == "PLUGIN"
    assert nodes._soul_with_plugin("mine", {}) == "mine"
