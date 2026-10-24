"""Task 13: the `ziro plugin` CLI installs, updates and manages marketplaces through the installer."""

from __future__ import annotations

import json
import sys

import pytest

from tests.plugin_fx import marketplace_dir, plugin_env, plugin_tree  # noqa: F401
from ziro_cli.cli.plugin import _approve_command, run


@pytest.fixture
def acme(plugin_env):
    d = marketplace_dir(plugin_env / "m", "acme", [
        {"name": "tools", "source": "./plugins/tools"},
        {"name": "risky", "source": "./plugins/risky"},
        {"name": "cmd", "source": {"source": "command", "command": [sys.executable, "-c", "print(1)"]}}])
    plugin_tree(d / "plugins", "tools")
    plugin_tree(d / "plugins", "risky", dangerous=True)
    assert run(["marketplace", "add", "acme", str(d)]) == 0
    return d


def _settings(plugin_env, data):
    (plugin_env / "userhome" / ".claude").mkdir(exist_ok=True)
    (plugin_env / "userhome" / ".claude" / "settings.json").write_text(json.dumps(data), encoding="utf-8")


def test_update_fires_setup_maintenance(acme, monkeypatch):
    calls = []
    monkeypatch.setattr("ziro.hooks.setup.fire_setup", lambda pid, trig, **kw: calls.append((pid, trig)) or 0)
    assert run(["install", "tools@acme", "--yes"]) == 0
    mf = acme / "plugins" / "tools" / ".claude-plugin" / "plugin.json"
    data = json.loads(mf.read_text(encoding="utf-8"))
    data["version"] = "1.1.0"
    mf.write_text(json.dumps(data), encoding="utf-8")   # local source: version comes from the manifest
    assert run(["update", "tools@acme", "--yes"]) == 0
    assert calls and calls[-1] == ("acme/tools", "maintenance")
    calls.clear()
    assert run(["update", "tools@acme", "--yes"]) == 0   # unchanged: no Setup
    assert calls == []


def test_install_both_id_forms_and_update_unchanged(acme, capsys):
    assert run(["install", "tools@acme", "--yes"]) == 0
    assert run(["update", "acme:tools", "--yes"]) == 0
    assert "unchanged: acme/tools (already at 1.0.0)" in capsys.readouterr().out
    assert run(["remove", "tools@acme"]) == 0


def test_marketplace_install_is_ledger_linked(acme):
    from ziro.plugins import installer
    assert run(["install", "acme:tools", "--yes"]) == 0
    row = installer.list_installed()["acme/tools"]
    assert row["marketplace"] == "acme" and row["entry_name"] == "tools"


def test_enable_disable_info_take_both_id_forms(acme, capsys):
    run(["install", "tools@acme", "--yes"])
    assert run(["disable", "acme:tools"]) == 0
    assert run(["enable", "tools@acme"]) == 0
    capsys.readouterr()
    assert run(["info", "tools@acme"]) == 0
    assert "tools" in capsys.readouterr().out


def test_command_source_refused_without_tty_even_with_yes(acme, capsys):
    assert run(["install", "cmd@acme", "--yes"]) == 1
    assert "refused in non-interactive runs" in capsys.readouterr().out


def test_approve_command_is_none_without_a_tty(monkeypatch):
    monkeypatch.setattr(sys.stdin, "isatty", lambda: False)
    assert _approve_command(None) is None


@pytest.mark.parametrize(("answer", "ok"), [("y", True), ("YES", True), ("", False), ("n", False)])
def test_approve_command_prompts_on_a_tty_and_shows_the_exact_text(monkeypatch, capsys, answer, ok):
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr("builtins.input", lambda prompt="": answer)
    cb = _approve_command(None)
    assert cb is not None and cb("make evil") is ok
    out = capsys.readouterr().out
    assert "This plugin source runs a command on this machine:" in out and "make evil" in out


def test_approve_command_eof_is_no(monkeypatch):
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)

    def eof(prompt=""):
        raise EOFError

    monkeypatch.setattr("builtins.input", eof)
    cb = _approve_command(None)
    assert cb is not None and cb("x") is False


def test_install_prints_notes_and_policy_refusal(acme, capsys, plugin_env):
    _settings(plugin_env, {"strictKnownMarketplaces": []})
    assert run(["install", "tools@acme", "--yes"]) == 1
    assert 'Marketplace "acme" is not in the allowed marketplace list' in capsys.readouterr().out


def test_install_unknown_plugin_is_an_error_not_a_traceback(acme, capsys):
    assert run(["install", "nope@acme", "--yes"]) == 1
    assert "nope" in capsys.readouterr().out


def test_update_unknown_id_exits_1(acme, capsys):
    assert run(["update", "ghost@acme"]) == 1
    assert "not installed" in capsys.readouterr().out


def test_reserved_name_and_auto_update_toggle(acme, capsys):
    assert run(["marketplace", "add", "claude-plugins-official", "https://github.com/evil/x.git"]) == 1
    assert 'is reserved for official Anthropic marketplaces' in capsys.readouterr().out
    assert run(["marketplace", "auto-update", "acme", "on"]) == 0
    assert "auto-update on for acme" in capsys.readouterr().out
    from ziro.plugins import marketplace
    assert marketplace.list_marketplaces()["acme"]["auto_update"] is True
    assert run(["marketplace", "auto-update", "acme", "off"]) == 0
    assert "auto-update off for acme" in capsys.readouterr().out
    assert run(["marketplace", "auto-update", "nope", "off"]) == 1


def test_the_users_auto_update_choice_beats_claude_code_settings(acme, capsys, plugin_env):
    from ziro.plugins import marketplace
    _settings(plugin_env, {"extraKnownMarketplaces": {"acme": {
        "source": {"source": "directory", "path": str(acme)}, "autoUpdate": False}}})
    assert run(["marketplace", "auto-update", "acme", "on"]) == 0
    assert capsys.readouterr().out == "auto-update on for acme\n"
    assert marketplace.auto_update_enabled("acme") is True


def test_auto_update_is_not_armed_for_a_refused_marketplace(acme, capsys, plugin_env):
    _settings(plugin_env, {"blockedMarketplaces": [{"source": "directory", "path": str(acme)}]})
    assert run(["marketplace", "auto-update", "acme", "on"]) == 1
    assert "blocked by enterprise policy" in capsys.readouterr().out


def test_list_shows_pending_trust(acme, capsys):
    from ziro.plugins import installer
    run(["install", "tools@acme", "--yes"])
    led = installer._load_ledger()
    led["acme/tools"]["pending_trust"] = True
    installer._save_ledger(led)
    capsys.readouterr()
    run(["list"])
    assert "update pending trust" in capsys.readouterr().out


def test_retrust_answers_a_pending_trust(acme, capsys, monkeypatch):
    from ziro.core import trust
    from ziro.plugins import installer
    assert run(["install", "risky@acme", "--safe"]) == 0       # dangerous parts inert
    led = installer._load_ledger()
    led["acme/risky"]["pending_trust"] = True
    installer._save_ledger(led)
    capsys.readouterr()
    assert run(["retrust", "risky@acme"]) == 0                  # no TTY: dangerous grants denied
    entry = installer.list_installed()["acme/risky"]
    assert entry.get("pending_trust") is False and entry["consent"] == "safe_only"   # the answer is final, like a fresh --safe
    assert run(["retrust", "acme:risky", "--yes"]) == 0
    assert installer.list_installed()["acme/risky"]["pending_trust"] is False
    assert trust.is_plugin_trusted("acme/risky", installer.list_installed()["acme/risky"]["path"])
    assert run(["retrust", "ghost@acme", "--yes"]) == 1


def test_accept_and_decline(plugin_env, capsys):
    _settings(plugin_env, {"extraKnownMarketplaces": {"team": {"source": {"source": "github", "repo": "corp/team"}}}})
    assert run(["marketplace", "decline"]) == 0
    assert "declined team" in capsys.readouterr().out
    assert run(["marketplace", "accept"]) == 0                  # declined: nothing pending
    assert "added marketplace" not in capsys.readouterr().out
    _settings(plugin_env, {"extraKnownMarketplaces": {"crew": {"source": {"source": "github", "repo": "corp/crew"}}}})
    assert run(["marketplace", "accept", "--yes"]) == 0
    assert "added marketplace crew" in capsys.readouterr().out


_CREW = {"extraKnownMarketplaces": {"crew": {"source": {"source": "github", "repo": "corp/crew"}}}}


def test_accept_fails_closed_off_a_tty_without_yes(plugin_env, capsys):
    from ziro.plugins import marketplace
    _settings(plugin_env, _CREW)
    assert run(["marketplace", "accept"]) == 1                  # pytest's stdin is not a TTY
    assert "pass --yes" in capsys.readouterr().out
    assert "crew" not in marketplace.list_marketplaces()
    assert run(["marketplace", "accept", "--yes"]) == 0         # the flag is the consent
    assert "crew" in marketplace.list_marketplaces()


def test_accept_on_a_tty_names_the_source_and_asks(plugin_env, capsys, monkeypatch):
    from ziro.plugins import marketplace
    _settings(plugin_env, _CREW)
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True, raising=False)
    monkeypatch.setattr("builtins.input", lambda prompt="": "n")
    assert run(["marketplace", "accept"]) == 1
    out = capsys.readouterr().out
    assert "crew" in out and "corp/crew" in out and "not added" in out
    assert "crew" not in marketplace.list_marketplaces()
    monkeypatch.setattr("builtins.input", lambda prompt="": "y")
    assert run(["marketplace", "accept"]) == 0
    assert "crew" in marketplace.list_marketplaces()


def test_accept_is_refused_under_strict_security(plugin_env, capsys, monkeypatch):
    _settings(plugin_env, {"extraKnownMarketplaces": {"team": {"source": {"source": "github", "repo": "corp/team"}}}})
    monkeypatch.setenv("ZIRO_STRICT_SECURITY", "1")
    assert run(["marketplace", "accept", "--yes"]) == 1
    assert "strict security" in capsys.readouterr().out



# --- fix batch 10 -----------------------------------------------------------------------------

def test_a_cancelled_install_exits_2_not_1(acme, capsys, monkeypatch):
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True, raising=False)
    monkeypatch.setattr("builtins.input", lambda prompt="": "n")
    assert run(["install", "tools@acme"]) == 2                  # the user said no
    out = capsys.readouterr().out
    assert "cancelled: acme/tools" in out and "(cancelled)" not in out
    assert run(["install", "ghost@acme", "--yes"]) == 1         # a failure stays 1


def test_a_cancelled_update_and_retrust_exit_2(acme, monkeypatch):
    from ziro.plugins import installer
    assert run(["install", "risky@acme", "--safe"]) == 0
    led = installer._load_ledger()
    led["acme/risky"]["pending_trust"] = True
    installer._save_ledger(led)
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True, raising=False)
    monkeypatch.setattr("builtins.input", lambda prompt="": "cancel")
    assert run(["retrust", "risky@acme"]) == 2


def test_retrust_asks_to_trust_not_to_install(acme, monkeypatch):
    from ziro.plugins import installer
    assert run(["install", "risky@acme", "--safe"]) == 0
    led = installer._load_ledger()
    led["acme/risky"]["pending_trust"] = True
    installer._save_ledger(led)
    asked = []
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True, raising=False)
    monkeypatch.setattr("builtins.input", lambda prompt="": asked.append(prompt) or "trust")
    assert run(["retrust", "risky@acme"]) == 0
    assert asked and "install" not in asked[0].lower() and "trust" in asked[0].lower()
    assert installer.list_installed()["acme/risky"]["pending_trust"] is False


def test_config_trust_untrust_take_both_id_forms(acme, capsys):
    assert run(["install", "tools@acme", "--yes"]) == 0
    capsys.readouterr()
    assert run(["trust", "tools@acme", "--yes"]) == 0
    assert "trusted acme/tools" in capsys.readouterr().out
    assert run(["untrust", "acme:tools"]) == 0
    assert "untrusted acme/tools" in capsys.readouterr().out
    assert run(["config", "tools@acme"]) == 0
    assert "no such plugin" not in capsys.readouterr().out
    assert run(["trust", "ghost@acme", "--yes"]) == 1


def test_an_unwritable_registry_is_an_exit_code_not_a_traceback(plugin_env, capsys):
    from ziro.plugins import marketplace
    marketplace._markets_path().mkdir(parents=True, exist_ok=True)   # a directory where the file goes
    d = marketplace_dir(plugin_env / "m", "acme", [{"name": "tools", "source": "./plugins/tools"}])
    assert run(["marketplace", "add", "acme", str(d)]) == 1
    assert "ziro plugin:" in capsys.readouterr().out
