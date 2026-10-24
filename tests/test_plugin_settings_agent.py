import json

import pytest

from ziro.plugins import discovery
from ziro.plugins.registry import PluginRegistry

PERSONA = "You are the reviewer at ${CLAUDE_PLUGIN_ROOT}."


@pytest.fixture(autouse=True)
def _restore_registry(monkeypatch):
    from ziro.core import trust

    monkeypatch.setattr(discovery, "_REGISTRY", discovery._REGISTRY)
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
        f"---\nname: rev\ndescription: d\n---\n{PERSONA}\n", encoding="utf-8")
    (d / "settings.json").write_text(json.dumps(settings), encoding="utf-8")
    p = import_claude_code(d, source=PluginSource(kind="local", locator=str(d)), scope="user")
    reg = PluginRegistry()
    reg.add(p)
    discovery._REGISTRY = reg
    return p


def _consent(p) -> None:
    """Record the user's consent to this plugin's persona (what the installer does)."""
    from ziro.core import trust

    base = discovery._plugin_dir(p)
    assert base is not None
    trust.record_plugin_persona_consent(p.id, base, p.trust_entry)


def test_override_from_active_plugin(tmp_path):
    p = _setup(tmp_path, {"agent": "rev"})
    _consent(p)
    out = discovery.plugin_persona_override(_cfg(p))
    assert out is not None and out.startswith("You are the reviewer at ")
    assert "${CLAUDE_PLUGIN_ROOT}" not in out
    assert discovery.plugin_persona_override({"plugin_active_ids": []}) is None


def test_namespaced_value_accepted(tmp_path):
    p = _setup(tmp_path, {"agent": "p:rev"})
    _consent(p)
    assert discovery.plugin_persona_override(_cfg(p))


def test_no_settings_no_override(tmp_path):
    p = _setup(tmp_path, {})
    _consent(p)
    assert discovery.plugin_persona_override(_cfg(p)) is None


def test_dropped_agent_component_is_tolerated(tmp_path):
    p = _setup(tmp_path, {"agent": "rev"})
    _consent(p)
    p.components = [c for c in p.components if c.kind != "agent"]  # Task 6 clears settings.agent; a stale one must not apply
    assert discovery.plugin_persona_override(_cfg(p)) is None


def test_blocked_agent_component_gives_no_override(tmp_path):
    uc = {"TOKEN": {"type": "string", "title": "t", "description": "d", "required": True}}
    p = _setup(tmp_path, {"agent": "rev"}, user_config=uc)
    _consent(p)
    for c in p.components:
        if c.kind == "agent":
            c.payload["user_config_refs"] = ["TOKEN"]
    assert discovery.plugin_persona_override(_cfg(p)) is None


def test_agent_file_escaping_the_plugin_root_is_ignored(tmp_path):
    p = _setup(tmp_path, {"agent": "rev"})
    _consent(p)
    (tmp_path / "outside.md").write_text("---\nname: x\n---\nESCAPED\n", encoding="utf-8")
    for c in p.components:
        if c.kind == "agent":
            c.path = "../outside.md"
    assert discovery.plugin_persona_override(_cfg(p)) is None


def test_the_persona_body_never_carries_a_secret(tmp_path):
    """The persona body is Markdown: it gets the MASKED view, so a secret never
    replaces the agent's soul."""
    uc = {"TOKEN": {"type": "string", "title": "t", "description": "d", "sensitive": True}}
    p = _setup(tmp_path, {"agent": "rev"}, user_config=uc)
    _consent(p)
    from ziro.plugins.user_config import set_value

    set_value(p.id, "TOKEN", "sk-1")
    (tmp_path / "p" / "agents" / "rev.md").write_text(
        "---\nname: rev\ndescription: d\n---\nYou are ${user_config.TOKEN}\n", encoding="utf-8")
    _consent(p)  # after the edit: the consent is hash-bound
    out = discovery.plugin_persona_override(_cfg(p))
    assert out is not None
    assert "<sensitive:TOKEN>" in out and "sk-1" not in out


def test_node_helper_top_level_only(monkeypatch):
    from ziro.graph import nodes

    monkeypatch.setattr(discovery, "plugin_persona_override", lambda cfg: "X")
    assert nodes._plugin_persona({}) == "X"
    assert nodes._plugin_persona({"subagent_depth": 1}) is None

    def boom(cfg):
        raise RuntimeError("x")

    monkeypatch.setattr(discovery, "plugin_persona_override", boom)
    assert nodes._plugin_persona({}) is None


def test_the_persona_replaces_the_composed_soul(monkeypatch):
    """S1: the plugin persona SETS the active persona while the plugin is on."""
    from ziro.graph import nodes

    monkeypatch.setattr(discovery, "plugin_persona_override", lambda cfg: "PLUGIN")
    assert nodes._soul_with_plugin("mine", {}) == "PLUGIN"
    assert nodes._soul_with_plugin("", {}) == "PLUGIN"
    monkeypatch.setattr(discovery, "plugin_persona_override", lambda cfg: None)
    assert nodes._soul_with_plugin("mine", {}) == "mine"


def test_a_plugin_without_a_consent_record_gets_no_persona(tmp_path):
    """The persona consent is its own record: a plugin the user never approved
    (and never installed) never sets the persona."""
    p = _setup(tmp_path, {"agent": "rev"})
    assert discovery.plugin_persona_override(_cfg(p)) is None


def test_an_explicit_trust_also_allows_the_persona(tmp_path):
    from ziro.core import trust

    p = _setup(tmp_path, {"agent": "rev"})
    base = discovery._plugin_dir(p)
    assert base is not None
    trust.record_plugin_trust(p.id, base, p.trust_entry)
    assert discovery.plugin_persona_override(_cfg(p))


def test_untrusting_the_plugin_removes_the_persona_at_once(tmp_path):
    """The persona cache must not keep a revoked persona alive for its TTL."""
    from ziro.core import trust

    p = _setup(tmp_path, {"agent": "rev"})
    _consent(p)
    assert discovery.plugin_persona_override(_cfg(p))
    trust.revoke_plugin_persona_consent(p.id)
    assert discovery.plugin_persona_override(_cfg(p)) is None


def test_disabling_the_plugin_removes_the_persona_at_once(tmp_path, monkeypatch):
    """The same for an enable/disable: the active set changes, so the persona flips
    at once and not after the cache TTL."""
    import ziro.state.threads_index as ti

    monkeypatch.setattr(ti, "index_path", lambda: tmp_path / "threads.json")
    from ziro.state.threads_index import set_thread_plugin

    p = _setup(tmp_path, {"agent": "rev"})
    _consent(p)
    cfg = {"thread_id": "t1", "plugins_headless": False}
    assert discovery.plugin_persona_override(cfg)
    set_thread_plugin("t1", p.id, False)
    assert discovery.plugin_persona_override(cfg) is None


def test_strict_security_never_applies_a_persona(tmp_path, monkeypatch):
    from ziro.core import trust

    p = _setup(tmp_path, {"agent": "rev"})
    _consent(p)
    monkeypatch.setenv("ZIRO_STRICT_SECURITY", "1")
    assert trust.strict_security() is True
    assert discovery.plugin_persona_override(_cfg(p)) is None


def test_headless_run_gets_no_override(tmp_path):
    p = _setup(tmp_path, {"agent": "rev"})
    _consent(p)
    assert discovery.plugin_persona_override({"plugin_active_ids": [p.id]}) is None  # default is headless
    assert discovery.plugin_persona_override(_cfg(p, plugins_headless=True)) is None


def test_the_persona_is_capped_in_utf8_bytes(tmp_path):
    p = _setup(tmp_path, {"agent": "rev"})
    # 3 bytes per character: 20_000 bytes is ~6_666 characters
    big = "é" * 30_000
    (tmp_path / "p" / "agents" / "rev.md").write_text(
        f"---\nname: rev\ndescription: d\n---\n{big}\n", encoding="utf-8")
    _consent(p)  # after the edit: the consent is hash-bound
    out = discovery.plugin_persona_override(_cfg(p))
    assert out is not None
    assert len(out.encode("utf-8")) <= 20_000 + len("\n[persona truncated]")
    assert "truncated" in out


def test_no_disk_work_when_no_plugin_declares_an_agent(tmp_path, monkeypatch):
    p = _setup(tmp_path, {})
    monkeypatch.setattr(discovery, "active_ids_from_configurable",
                        lambda c: (_ for _ in ()).throw(AssertionError("resolved the active set")))
    assert discovery.plugin_persona_override(_cfg(p)) is None


def test_result_is_cached_per_thread_briefly(tmp_path, monkeypatch):
    p = _setup(tmp_path, {"agent": "rev"})
    _consent(p)
    calls = []
    real = discovery.active_ids_from_configurable
    monkeypatch.setattr(discovery, "active_ids_from_configurable", lambda c: calls.append(1) or real(c))
    cfg = _cfg(p, thread_id="t1")
    assert discovery.plugin_persona_override(cfg) == discovery.plugin_persona_override(cfg)
    assert len(calls) == 1


def test_the_active_persona_plugin_id_is_reported(tmp_path):
    p = _setup(tmp_path, {"agent": "rev"})
    _consent(p)
    assert discovery.active_persona_plugin_id(_cfg(p)) == p.id
    assert discovery.active_persona_plugin_id({"plugin_active_ids": []}) is None


# --------------------------------------------------------------------------- #
# the persona reaches the built system prompt (end to end through the node)
# --------------------------------------------------------------------------- #

def _build_agent_node(monkeypatch, tmp_path, configurable):
    """Build the agent node with the BUNDLED default agent and return the system prompt."""
    from unittest.mock import MagicMock

    from langchain_core.messages import HumanMessage, SystemMessage
    from langgraph.store.memory import InMemoryStore

    from ziro.core.agent_profiles import get_agent_profile
    from ziro.graph import nodes as nodes_mod
    from ziro.tools.registry import ToolRegistry

    store = InMemoryStore()
    fake_llm = MagicMock()
    fake_llm.bind_tools.return_value = fake_llm
    fake_llm.with_retry.return_value = fake_llm
    fake_llm.invoke.return_value = MagicMock(content="ok")
    node = nodes_mod.make_agent_node(
        fake_llm, ToolRegistry(), [], [], store, profile=get_agent_profile("default"))
    state = {"messages": [HumanMessage(content="hello")], "active_tools": []}
    node(state, {"configurable": dict(configurable)})
    call_args = fake_llm.invoke.call_args[0][0]
    return next(m for m in call_args if isinstance(m, SystemMessage)).content


def test_the_persona_reaches_the_system_prompt(tmp_path, monkeypatch):
    """The end-to-end gap the review named: with a bundled agent the persona was
    never injected, because every bundled agent ships a non-empty soul."""
    monkeypatch.chdir(tmp_path)
    p = _setup(tmp_path, {"agent": "rev"})
    _consent(p)
    prompt = _build_agent_node(monkeypatch, tmp_path, _cfg(p))
    assert "You are the reviewer at " in prompt
    # the plugin persona REPLACES the agent's own soul
    assert "general-purpose autonomous agent" not in prompt


def test_the_persona_does_not_reach_the_system_prompt_under_strict_security(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("ZIRO_STRICT_SECURITY", "1")
    p = _setup(tmp_path, {"agent": "rev"})
    _consent(p)
    prompt = _build_agent_node(monkeypatch, tmp_path, _cfg(p))
    assert "You are the reviewer at " not in prompt
    assert "general-purpose autonomous agent" in prompt


def test_the_persona_does_not_reach_the_system_prompt_when_the_plugin_is_inactive(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    p = _setup(tmp_path, {"agent": "rev"})
    _consent(p)
    prompt = _build_agent_node(monkeypatch, tmp_path, {
        "plugin_active_ids": [], "plugins_headless": False})
    assert "You are the reviewer at " not in prompt
    assert "general-purpose autonomous agent" in prompt
