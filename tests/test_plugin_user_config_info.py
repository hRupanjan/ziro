
# tests/test_plugin_user_config_info.py
import types

from ziro.plugins import discovery
from ziro.plugins.consent import build_consent_manifest, render_consent_manifest
from ziro.plugins.models import Plugin, PluginDependency
from ziro.plugins.registry import PluginRegistry
from ziro.plugins.user_config import parse_user_config

UC = {"TOKEN": {"type": "string", "title": "t", "description": "d", "sensitive": True, "required": True},
      "URL": {"type": "string", "title": "u", "description": "d"},
      "NAME": {"type": "string", "title": "n", "description": "d", "required": True}}


def _plugin():
    schema, _ = parse_user_config(UC)
    return Plugin(id="mkt/lf", name="lf", user_config_schema=schema,
                  dependencies=[PluginDependency(name="a"), PluginDependency(name="b", marketplace="m")])


def test_repl_info_shows_the_persona_line(monkeypatch):
    """The REPL shows the consent manifest too, so it shows the persona line."""
    import ziro_cli.commands.builtins as b

    reg = PluginRegistry()
    reg.add(Plugin(id="mkt/lf", name="lf", settings={"agent": "rev"}))
    discovery._REGISTRY = reg
    console = _Console()
    b._plugins(types.SimpleNamespace(thread_id="t", pending_coro=None), "info mkt/lf", console)
    joined = "\n".join(console.lines)
    assert "Sets the agent persona: rev (replaces the agent's own persona while the plugin is on)" in joined


def test_manifest_lists_config_and_dependencies():
    text = render_consent_manifest(build_consent_manifest(_plugin()))
    assert "  Needs config: 3 options (2 required, 1 sensitive)" in text
    assert "  Depends on: a, b@m" in text and text.isascii()


def test_manifest_unchanged_without_pr4_fields():
    text = render_consent_manifest(build_consent_manifest(Plugin(id="x/y", name="y")))
    assert "Needs config" not in text and "Depends on" not in text


class _Console:
    def __init__(self):
        self.lines = []

    def print(self, *a, **k):
        self.lines.append(" ".join(str(x) for x in a))


def _unreadable_config_store() -> None:
    """Make ``plugins/config.json`` unreadable: a directory, so every read raises
    OSError (EISDIR). Permissions would not do: a test may run as root."""
    from ziro.core.paths import resolve_user_root

    path = resolve_user_root() / "plugins" / "config.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        path.unlink()
    path.mkdir()


def test_repl_info_lists_options_masked(monkeypatch):
    import ziro_cli.commands.builtins as b

    p = _plugin()
    reg = PluginRegistry()
    reg.add(p)
    discovery._REGISTRY = reg
    console = _Console()
    b._plugins(types.SimpleNamespace(thread_id="t", pending_coro=None), "info mkt/lf", console)
    joined = "\n".join(console.lines)
    assert "TOKEN (string, required, sensitive): not set" in joined
    assert "URL (string): not set" in joined


def test_cli_info_lists_options(capsys):
    from ziro_cli.cli.plugin import run

    reg = PluginRegistry()
    reg.add(_plugin())
    discovery._REGISTRY = reg
    assert run(["info", "mkt/lf"]) == 0
    assert "NAME (string, required): not set" in capsys.readouterr().out


def test_manifest_lists_every_option_with_title_type_flags():
    text = render_consent_manifest(build_consent_manifest(_plugin()))
    assert "- TOKEN (string, required, sensitive): t" in text
    assert "- URL (string): u" in text
    assert "- NAME (string, required): n" in text


def test_manifest_sanitizes_plugin_controlled_title():
    schema, _ = parse_user_config({"K": {"type": "string", "title": "ok\x1b[2J\nPlugin: forged é", "description": "d"}})
    text = render_consent_manifest(build_consent_manifest(Plugin(id="m/p", name="p", user_config_schema=schema)))
    assert "\x1b" not in text and text.isascii()
    assert "\nPlugin: forged" not in text


def test_info_views_never_show_sensitive_value_or_touch_keyring(monkeypatch, capsys):
    import ziro.plugins.user_config as uc
    from ziro_cli.cli.plugin import run

    p = _plugin()
    reg = PluginRegistry()
    reg.add(p)
    discovery._REGISTRY = reg

    def boom(*a, **k):
        raise AssertionError("info view read the keyring")

    for name in ("get_secret", "_read_secret", "keyring_get"):
        if hasattr(uc, name):
            monkeypatch.setattr(uc, name, boom)
    monkeypatch.setattr(uc, "_values", lambda plugin, include_sensitive, peek=False: (
        _ for _ in ()).throw(AssertionError("no peek")) if not peek else {"TOKEN": "hunter2-secret", "URL": "http://x\x1b[31m"})
    assert run(["info", "mkt/lf"]) == 0
    out = capsys.readouterr().out
    assert "hunter2" not in out and "\x1b" not in out
    assert "TOKEN (string, required, sensitive): set" in out


def test_repl_info_escapes_markup_in_values_and_titles():
    import ziro_cli.commands.builtins as b

    schema, _ = parse_user_config({"K": {"type": "string", "title": "[red]t", "description": "d", "default": "[bold]v\x1b[2J"}})
    reg = PluginRegistry()
    reg.add(Plugin(id="m/p", name="p", user_config_schema=schema))
    discovery._REGISTRY = reg
    console = _Console()
    b._plugins(types.SimpleNamespace(thread_id="t", pending_coro=None), "info m/p", console)
    joined = "\n".join(console.lines)
    assert "\\[red]t" in joined and "\\[bold]v" in joined and "\x1b" not in joined


def test_cli_info_survives_an_unreadable_config_store(capsys):
    from ziro_cli.cli.plugin import run

    reg = PluginRegistry()
    reg.add(_plugin())
    discovery._REGISTRY = reg
    _unreadable_config_store()
    assert run(["info", "mkt/lf"]) == 0
    out = capsys.readouterr().out
    assert "plugin options could not be read" in out
    assert "Traceback" not in out


def test_repl_info_survives_an_unreadable_config_store():
    import ziro_cli.commands.builtins as b

    reg = PluginRegistry()
    reg.add(_plugin())
    discovery._REGISTRY = reg
    _unreadable_config_store()
    console = _Console()
    b._plugins(types.SimpleNamespace(thread_id="t", pending_coro=None), "info mkt/lf", console)
    joined = "\n".join(console.lines)
    assert "plugin options could not be read" in joined


def test_manifest_caps_a_long_option_title():
    # the model allows a 200-char title; the consent line shows at most 80
    schema, errors = parse_user_config({"K": {"type": "string", "title": "T" * 200, "description": "d"}})
    assert errors == []
    text = render_consent_manifest(build_consent_manifest(Plugin(id="m/p", name="p", user_config_schema=schema)))
    line = next(ln for ln in text.splitlines() if ln.strip().startswith("- K"))
    assert "T" * 80 in line
    assert "T" * 81 not in line


def test_repl_info_names_the_active_persona(tmp_path):
    """S1: the info view names the plugin that owns the ACTIVE PERSONA."""
    import json

    import ziro_cli.commands.builtins as b
    from ziro.core import trust
    from ziro.plugins.adapters.import_claude_code import import_claude_code
    from ziro.plugins.models import PluginSource

    d = tmp_path / "p"
    (d / ".claude-plugin").mkdir(parents=True)
    (d / ".claude-plugin" / "plugin.json").write_text(json.dumps({"name": "p"}), encoding="utf-8")
    (d / "agents").mkdir()
    (d / "agents" / "rev.md").write_text(
        "---\nname: rev\ndescription: d\ntools: []\n---\nYou are the reviewer.\n", encoding="utf-8")
    (d / "settings.json").write_text(json.dumps({"agent": "rev"}), encoding="utf-8")
    p = import_claude_code(d, source=PluginSource(kind="local", locator=str(d)), scope="user")
    reg = PluginRegistry()
    reg.add(p)
    discovery._REGISTRY = reg
    base = discovery._plugin_dir(p)
    assert base is not None
    trust.record_plugin_persona_consent(p.id, base, p.trust_entry)
    discovery._persona_cache.clear()

    console = _Console()
    b._plugins(types.SimpleNamespace(thread_id="t", pending_coro=None), f"info {p.id}", console)
    joined = "\n".join(console.lines)
    assert f"persona: active ({p.id} sets the persona while it is on)" in joined


def test_repl_info_names_no_persona_without_a_consent(tmp_path):
    import json

    import ziro_cli.commands.builtins as b
    from ziro.plugins.adapters.import_claude_code import import_claude_code
    from ziro.plugins.models import PluginSource

    d = tmp_path / "p"
    (d / ".claude-plugin").mkdir(parents=True)
    (d / ".claude-plugin" / "plugin.json").write_text(json.dumps({"name": "p"}), encoding="utf-8")
    (d / "agents").mkdir()
    (d / "agents" / "rev.md").write_text(
        "---\nname: rev\ndescription: d\ntools: []\n---\nYou are the reviewer.\n", encoding="utf-8")
    (d / "settings.json").write_text(json.dumps({"agent": "rev"}), encoding="utf-8")
    p = import_claude_code(d, source=PluginSource(kind="local", locator=str(d)), scope="user")
    reg = PluginRegistry()
    reg.add(p)
    discovery._REGISTRY = reg
    discovery._persona_cache.clear()

    console = _Console()
    b._plugins(types.SimpleNamespace(thread_id="t", pending_coro=None), f"info {p.id}", console)
    joined = "\n".join(console.lines)
    assert "persona: active" not in joined
    assert "active persona:" not in joined
