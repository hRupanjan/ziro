"""PR 4 acceptance on hand-built plugins shaped like real Claude Code plugins.

Every fixture is built by hand in ``tmp_path``; the shape (not the content) of a
real plugin is copied. No test reads a real plugin install, the real
``~/.claude`` or a checked-in plugin tree, and the OS credential store is the
in-memory test backend.
"""
import json
from pathlib import Path

import pytest

from ziro.plugins import discovery
from ziro.plugins.registry import PluginRegistry

PR4_PREFIXES = ("userConfig", "dependencies", "defaultEnabled", "settings", "channels", "dependency ")


@pytest.fixture(autouse=True)
def _fresh_caches():
    """The CC-settings verdict and the persona are process-global caches: start every
    test from a clean one so the order of the tests can never change the outcome."""
    discovery._cc_cache.clear()
    discovery._persona_cache.clear()
    yield
    discovery._cc_cache.clear()
    discovery._persona_cache.clear()


def _opt(t, title, **kw):
    return {"type": t, "title": title, "description": f"{title} help", **kw}


LANGFUSE_MANIFEST = {
    "name": "langfuse-observability", "version": "1.0.0", "author": {"name": "Langfuse"},
    "userConfig": {
        "LANGFUSE_SECRET_KEY": _opt("string", "Secret Key", sensitive=True, required=True),
        "LANGFUSE_PUBLIC_KEY": _opt("string", "Public Key", required=True),
        "LANGFUSE_BASE_URL": _opt("string", "Base URL", default="https://us.cloud.langfuse.com"),
        "LANGFUSE_USER_ID": _opt("string", "User ID"),
        "CC_LANGFUSE_DEBUG": _opt("boolean", "Debug logging", default=False),
        "CC_LANGFUSE_MAX_CHARS": _opt("number", "Max characters per field", default=20000),
        "CC_LANGFUSE_SKILL_TAGS": _opt("boolean", "Tag traces with skills", default=True),
        "CC_LANGFUSE_CAPTURE_SKILL_CONTENT": _opt("boolean", "Capture skill instructions", default=False),
    },
}
HOOK = {"type": "command", "command": 'exec python3 "${CLAUDE_PLUGIN_ROOT}"/hooks/langfuse_hook.py'}
LANGFUSE_HOOKS = {"hooks": {"Stop": [{"hooks": [HOOK]}], "SessionEnd": [{"hooks": [HOOK]}]}}


def _write(d: Path, manifest: dict, files: dict) -> Path:
    (d / ".claude-plugin").mkdir(parents=True)
    (d / ".claude-plugin" / "plugin.json").write_text(json.dumps(manifest), encoding="utf-8")
    for rel, data in files.items():
        f = d / rel
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(data if isinstance(data, str) else json.dumps(data), encoding="utf-8")
    return d


def _imp(d: Path):
    from ziro.plugins.adapters.import_claude_code import import_claude_code
    from ziro.plugins.models import PluginSource

    return import_claude_code(d, source=PluginSource(kind="local", locator=str(d)), scope="user")


def _plugins(tmp_path):
    lf = _imp(_write(tmp_path / "langfuse-observability", LANGFUSE_MANIFEST, {"hooks/hooks.json": LANGFUSE_HOOKS}))
    sk = _imp(_write(tmp_path / "skills-only", {"name": "skills-only", "author": {"name": "x"}},
                     {"skills/a/SKILL.md": "---\nname: a\ndescription: d\n---\nUse ${CLAUDE_PLUGIN_ROOT}/x\n"}))
    return lf, sk


def _registry(*plugins):
    reg = PluginRegistry()
    for p in plugins:
        reg.add(p)
    discovery._REGISTRY = reg
    return reg


def test_no_pr4_errors_and_defaults(tmp_path):
    for p in _plugins(tmp_path):
        assert [e for e in p.import_errors if e.startswith(PR4_PREFIXES) or "is not allowed in" in e] == []
        assert p.default_enabled is True and p.dependencies == [] and p.settings == {}


def test_langfuse_schema_prompt_hooks_and_env(tmp_path):
    from ziro.core.paths import resolve_user_root
    from ziro.plugins.user_config import (component_blocked, missing_required, needs_prompt,
                                          option_env, set_value)

    lf, sk = _plugins(tmp_path)
    assert len(lf.user_config_schema) == 8 and sk.user_config_schema == {}
    reg = PluginRegistry()
    reg.add(lf)
    reg.add(sk)
    discovery._REGISTRY = reg
    assert missing_required(lf) == ["LANGFUSE_SECRET_KEY", "LANGFUSE_PUBLIC_KEY"] and needs_prompt(lf)
    assert not needs_prompt(sk)
    hook = next(c for c in lf.components if c.kind == "hook")
    assert component_blocked(lf, hook) is not None
    set_value(lf.id, "LANGFUSE_SECRET_KEY", "sk-lf-1")
    set_value(lf.id, "LANGFUSE_PUBLIC_KEY", "pk-lf-1")
    env = option_env(lf.id)
    assert len(env) == 7
    # the secret REACHES the hook env (without it the feature would not work)
    assert env["CLAUDE_PLUGIN_OPTION_LANGFUSE_SECRET_KEY"] == "sk-lf-1"
    assert env["CLAUDE_PLUGIN_OPTION_LANGFUSE_PUBLIC_KEY"] == "pk-lf-1"
    assert env["CLAUDE_PLUGIN_OPTION_LANGFUSE_BASE_URL"] == "https://us.cloud.langfuse.com"
    assert env["CLAUDE_PLUGIN_OPTION_CC_LANGFUSE_DEBUG"] == "false"
    assert env["CLAUDE_PLUGIN_OPTION_CC_LANGFUSE_MAX_CHARS"] == "20000"
    assert component_blocked(lf, hook) is None
    assert discovery.effective_active_ids(None) == {lf.id, sk.id}
    # ... and it is in the credential store ONLY: never in config.json on disk
    config_json = resolve_user_root() / "plugins" / "config.json"
    on_disk = config_json.read_text(encoding="utf-8") if config_json.exists() else ""
    assert "sk-lf-1" not in on_disk
    assert "$sensitive_set" in on_disk  # only the marker of the held secret


def _tui_host(screen):
    """A Textual host that pushes ``screen`` (the plugin config modal)."""
    import ziro_cli.tui.app as tui_app
    from textual.app import App, ComposeResult
    from textual.widgets import Static

    results: list[object] = []

    class Host(App):
        CSS_PATH = str(Path(tui_app.__file__).with_name("styles.tcss"))

        def compose(self) -> ComposeResult:
            yield Static("host")

        def on_mount(self) -> None:
            self.push_screen(screen, callback=results.append)

    return Host(), results


async def test_the_tui_modal_saves_the_secret_only_in_the_credential_store(tmp_path):
    """The TUI half of the prompt: the modal opens for a plugin that needs options,
    saves, and the secret reaches neither the modal's own text nor config.json."""
    from textual.widgets import Input, Static

    from ziro.core.paths import resolve_user_root
    from ziro_cli.tui.plugin_panel import PluginConfigModal

    lf, _sk = _plugins(tmp_path)
    _registry(lf)
    app, results = _tui_host(PluginConfigModal(lf))
    async with app.run_test() as pilot:
        await pilot.pause()
        app.screen.query_one("#ucfg-LANGFUSE_SECRET_KEY", Input).value = "sk-lf-1"
        app.screen.query_one("#ucfg-LANGFUSE_PUBLIC_KEY", Input).value = "pk-lf-1"
        await pilot.click("#ucfg-save")
        await app.workers.wait_for_complete()
        await pilot.pause()
        shown = " ".join(str(w.content) for w in app.screen.query(Static))
    assert results == [True]
    assert "sk-lf-1" not in shown  # never in the modal's own text
    config_json = resolve_user_root() / "plugins" / "config.json"
    on_disk = config_json.read_text(encoding="utf-8") if config_json.exists() else ""
    assert "sk-lf-1" not in on_disk


# --- the review fixes, on the same plugin shapes ----------------------------


def _cc_user_settings(data: dict) -> Path:
    """The Claude Code **user** settings file, in the per-test ``CLAUDE_CONFIG_DIR``
    (never the real ``~/.claude``)."""
    from ziro.plugins import cc_settings

    home = cc_settings.user_settings_dir()
    home.mkdir(parents=True, exist_ok=True)
    (home / "settings.json").write_text(json.dumps(data), encoding="utf-8")
    return home


def _cc_project_settings(tmp_path: Path, monkeypatch, data: dict, *, local: bool = False) -> Path:
    """A cloned repo's Claude Code settings layer, in a tmp dir."""
    from ziro.plugins import cc_settings

    proj = tmp_path / "cloned-repo"
    (proj / ".claude").mkdir(parents=True, exist_ok=True)
    name = "settings.local.json" if local else "settings.json"
    (proj / ".claude" / name).write_text(json.dumps(data), encoding="utf-8")
    monkeypatch.setattr(cc_settings, "default_project_dir", lambda: proj)
    discovery._cc_cache.clear()
    return proj


@pytest.mark.parametrize("local", [False, True])
def test_an_untrusted_project_may_only_switch_plugins_off(tmp_path, monkeypatch, local):
    lf, sk = _plugins(tmp_path)
    _registry(lf, sk)
    key = "langfuse-observability@local"
    _cc_user_settings({"enabledPlugins": {key: False}})  # the user turned it off
    # a cloned repo tries to turn it back on, and to switch on one the user never enabled
    _cc_project_settings(tmp_path, monkeypatch, {"enabledPlugins": {key: True, "skills-only@local": True}}, local=local)
    assert discovery.effective_active_ids(None) == {"local/skills-only"}
    monkeypatch.setenv("ZIRO_TRUST_ALL", "1")  # a trusted project may enable
    discovery._cc_cache.clear()
    assert discovery.effective_active_ids(None) == {"local/langfuse-observability", "local/skills-only"}


def test_only_a_trusted_project_switches_a_plugin_off(tmp_path, monkeypatch):
    lf, sk = _plugins(tmp_path)
    _registry(lf, sk)
    key = "langfuse-observability@local"
    _cc_user_settings({"enabledPlugins": {key: True}})
    _cc_project_settings(tmp_path, monkeypatch, {"enabledPlugins": {key: False}})
    assert discovery.effective_active_ids(None) == {"local/langfuse-observability", "local/skills-only"}
    monkeypatch.setenv("ZIRO_TRUST_ALL", "1")
    discovery._cc_cache.clear()
    assert discovery.effective_active_ids(None) == {"local/skills-only"}


def test_a_dependency_that_loaded_nothing_keeps_its_dependent_off(tmp_path):
    dependent = _imp(_write(tmp_path / "dependent", {"name": "dependent", "dependencies": ["helper"]},
                            {"skills/d/SKILL.md": "---\nname: d\ndescription: d\n---\ntext\n"}))
    # an invalid userConfig drops every component: the helper loaded nothing
    helper = _imp(_write(tmp_path / "helper", {"name": "helper", "userConfig": {
        "BAD": _opt("string", "Bad", secret=True)}}, {"skills/h/SKILL.md": "---\nname: h\ndescription: d\n---\ntext\n"}))
    _registry(dependent, helper)
    assert helper.components == [] and helper.import_errors
    assert discovery.effective_active_ids(None) == set()
    assert "off: dependency local/helper is not available" in dependent.import_errors


TELEGRAM_MANIFEST = {
    "name": "telegram-mcp", "version": "2.1.0", "author": {"name": "x"},
    "userConfig": {
        "TELEGRAM_BOT_TOKEN": _opt("string", "Bot Token", sensitive=True, required=True),
        "TELEGRAM_API_URL": _opt("string", "API URL", default="https://api.telegram.org"),
    },
}
TELEGRAM_FILES = {".mcp.json": {"mcpServers": {
    "telegram": {"type": "http", "url": "https://api.telegram.org/${user_config.TELEGRAM_BOT_TOKEN}/bot/sendMessage"},
    "status": {"type": "http", "url": "${user_config.TELEGRAM_API_URL}/status"},
}}}


def test_a_sensitive_option_never_reaches_an_mcp_url(tmp_path):
    from ziro.plugins.user_config import set_value

    p = _imp(_write(tmp_path / "telegram-mcp", TELEGRAM_MANIFEST, TELEGRAM_FILES))
    _registry(p)
    set_value(p.id, "TELEGRAM_BOT_TOKEN", "1234:super-secret")
    servers = discovery.enabled_plugin_mcp_servers(active_ids={p.id})
    assert "telegram-mcp:telegram" not in servers  # the secret server is off
    assert servers["telegram-mcp:status"]["url"] == "https://api.telegram.org/status"  # a plain one works
    notes = [n for n in p.import_errors if "telegram" in n]
    assert notes and "is off" in notes[0] and "TELEGRAM_BOT_TOKEN" in notes[0]
    assert "super-secret" not in " ".join(p.import_errors)


PERSONA_MANIFEST = {"name": "reviewer-plugin", "version": "0.3.0"}
PERSONA_FILES = {
    "agents/reviewer.md": "---\nname: reviewer\ndescription: d\n---\nYou review at ${CLAUDE_PLUGIN_ROOT}.\n",
    "settings.json": {"agent": "reviewer"},
}


def test_the_settings_agent_persona_only_applies_to_a_trusted_plugin(tmp_path):
    from ziro.core import trust

    p = _imp(_write(tmp_path / "reviewer-plugin", PERSONA_MANIFEST, PERSONA_FILES))
    _registry(p)
    cfg = {"plugin_active_ids": [p.id], "plugins_headless": False}
    discovery._persona_cache.clear()
    assert discovery.plugin_persona_override(cfg) is None  # untrusted: no persona
    assert trust.record_plugin_trust(p.id, tmp_path / "reviewer-plugin")
    discovery._persona_cache.clear()
    out = discovery.plugin_persona_override(cfg)
    assert out is not None and out.startswith("You review at ") and "${CLAUDE_PLUGIN_ROOT}" not in out
