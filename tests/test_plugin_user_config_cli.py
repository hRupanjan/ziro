import builtins
import getpass
import sys

import pytest

from ziro.plugins import discovery
from ziro.plugins.models import Plugin
from ziro.plugins.registry import PluginRegistry
from ziro.plugins.user_config import get_values, parse_user_config
from ziro_cli.cli.plugin import prompt_user_config, run

UC = {"TOKEN": {"type": "string", "title": "Token", "description": "d", "sensitive": True, "required": True},
      "MAX": {"type": "number", "title": "Max", "description": "d", "default": 10},
      "NAME": {"type": "string", "title": "Name", "description": "d", "required": True}}


@pytest.fixture
def plugin(monkeypatch):
    schema, _ = parse_user_config(UC)
    p = Plugin(id="mkt/lf", name="lf", user_config_schema=schema)
    reg = PluginRegistry()
    reg.add(p)
    discovery._REGISTRY = reg
    monkeypatch.setattr(discovery, "reload_registry", lambda **kw: reg)
    return p


def _feed(monkeypatch, answers, secrets=()):
    it, sit = iter(answers), iter(secrets)
    monkeypatch.setattr(builtins, "input", lambda prompt="": next(it))
    monkeypatch.setattr(getpass, "getpass", lambda prompt="": next(sit))


def _unreadable_config_store() -> None:
    """Make ``plugins/config.json`` unreadable: a directory, so every read raises
    OSError (EISDIR). Permissions would not do: a test may run as root."""
    from ziro.core.paths import resolve_user_root

    path = resolve_user_root() / "plugins" / "config.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        path.unlink()
    path.mkdir()


def test_set_and_unset(plugin, capsys):
    assert run(["config", "mkt/lf", "--set", "NAME=n", "--set", "MAX=7"]) == 0
    assert get_values("mkt/lf", include_sensitive=False) == {"MAX": "7", "NAME": "n"}
    assert run(["config", "mkt/lf", "--unset", "MAX"]) == 0
    assert get_values("mkt/lf", include_sensitive=False)["MAX"] == "10"


def test_set_refuses_sensitive_and_bad_values(plugin, capsys):
    assert run(["config", "mkt/lf", "--set", "TOKEN=x"]) == 1
    assert "sensitive option TOKEN can only be set from the prompt" in capsys.readouterr().out
    assert get_values("mkt/lf", include_sensitive=True).get("TOKEN") is None
    assert run(["config", "mkt/lf", "--set", "MAX=abc"]) == 1
    assert "MAX: expected a number" in capsys.readouterr().out


def test_set_without_equals_is_rejected(plugin, capsys):
    assert run(["config", "mkt/lf", "--set", "NAME"]) == 1
    assert "--set expects KEY=VALUE" in capsys.readouterr().out


def test_set_without_equals_never_echoes_the_argument(plugin, capsys):
    assert run(["config", "mkt/lf", "--set", "SECRETARGUMENT"]) == 1
    out = capsys.readouterr().out
    assert "SECRETARGUMENT" not in out
    assert "--set expects KEY=VALUE" in out


def test_config_non_tty_lists_without_prompting(plugin, capsys, monkeypatch):
    monkeypatch.setattr(sys.stdin, "isatty", lambda: False)
    monkeypatch.setattr(builtins, "input", lambda *a: pytest.fail("prompted"))
    monkeypatch.setattr(getpass, "getpass", lambda *a: pytest.fail("prompted"))
    assert run(["config", "mkt/lf"]) == 0
    assert "NAME (string, required): not set" in capsys.readouterr().out


def test_config_tty_prompts(plugin, monkeypatch):
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    _feed(monkeypatch, ["", "n"], ["sk-1"])
    assert run(["config", "mkt/lf"]) == 0
    assert get_values("mkt/lf", include_sensitive=True) == {"TOKEN": "sk-1", "MAX": "10", "NAME": "n"}


def test_config_tty_never_prints_the_secret(plugin, monkeypatch, capsys):
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    _feed(monkeypatch, ["", "n"], ["sk-topsecret"])
    assert run(["config", "mkt/lf"]) == 0
    out = capsys.readouterr()
    assert "sk-topsecret" not in out.out + out.err
    assert "TOKEN (string, required, sensitive): set" in out.out


def test_config_tty_ctrl_c_cancels_cleanly(plugin, monkeypatch, capsys):
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr(getpass, "getpass", lambda prompt="": (_ for _ in ()).throw(KeyboardInterrupt()))
    assert run(["config", "mkt/lf"]) == 1
    assert "cancelled" in capsys.readouterr().out


def test_prompt_required_retries_then_gives_up(plugin):
    said = []
    answers = iter(["", "", "", ""])
    ok = prompt_user_config(plugin, ask=lambda p: next(answers), ask_secret=lambda p: "sk-1", say=said.append)
    assert ok is False
    assert said.count("NAME is required") == 2 and "NAME was not set" in said


def test_prompt_shows_set_for_sensitive_and_never_the_value(plugin):
    from ziro.plugins.user_config import set_value

    set_value("mkt/lf", "TOKEN", "sk-held")
    shown = []
    answers = iter(["", "n"])

    def secret(prompt):
        shown.append(prompt)
        return ""

    prompt_user_config(plugin, ask=lambda p: shown.append(p) or next(answers), ask_secret=secret, say=shown.append)
    assert any("Token (TOKEN) [set]" in s for s in shown)
    assert any("Max (MAX) [10]" in s for s in shown)
    assert not any("sk-held" in s for s in shown)


def test_prompt_sanitizes_plugin_controlled_title():
    schema, _ = parse_user_config({"K": {"type": "string", "title": "Ti\x1b[31mtle‮", "description": "d"}})
    p = Plugin(id="mkt/lf", name="lf", user_config_schema=schema)
    reg = PluginRegistry()
    reg.add(p)
    discovery._REGISTRY = reg
    seen = []
    prompt_user_config(p, ask=lambda s: seen.append(s) or "", ask_secret=lambda s: "", say=lambda s: None)
    assert seen and "\x1b" not in seen[0] and "‮" not in seen[0]


def test_prompt_reports_missing_keyring_and_continues(plugin):
    import keyring
    from keyring.backends import fail

    keyring.set_keyring(fail.Keyring())
    said = []
    answers = iter(["", "n"])
    prompt_user_config(plugin, ask=lambda p: next(answers), ask_secret=lambda p: "sk-1", say=said.append)
    assert sum("No OS credential store is available" in s for s in said) == 1
    assert get_values("mkt/lf", include_sensitive=False)["NAME"] == "n"


def test_prompt_bad_value_asks_again(plugin):
    said = []
    answers = iter(["abc", "5", "n"])
    prompt_user_config(plugin, ask=lambda p: next(answers), ask_secret=lambda p: "sk-1", say=said.append)
    assert "MAX: expected a number" in said
    assert get_values("mkt/lf", include_sensitive=False)["MAX"] == "5"


def test_enable_tty_prompts_and_non_tty_prints_hint(plugin, monkeypatch, capsys):
    from ziro.plugins import installer

    installer._save_ledger({"mkt/lf": {"source": "x", "ref": None, "scope": "user", "path": "x", "trusted": False}})
    monkeypatch.setattr(sys.stdin, "isatty", lambda: False)
    assert run(["enable", "mkt/lf"]) == 0
    assert 'mkt/lf needs configuration: run "ziro plugin config mkt/lf" in a terminal.' in capsys.readouterr().out
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    _feed(monkeypatch, ["", "n"], ["sk-1"])
    assert run(["enable", "mkt/lf"]) == 0
    assert get_values("mkt/lf", include_sensitive=False)["NAME"] == "n"


def test_disable_does_not_prompt(plugin, monkeypatch, capsys):
    from ziro.plugins import installer

    installer._save_ledger({"mkt/lf": {"source": "x", "ref": None, "scope": "user", "path": "x", "trusted": False}})
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr(builtins, "input", lambda *a: pytest.fail("prompted"))
    assert run(["disable", "mkt/lf"]) == 0
    assert "needs configuration" not in capsys.readouterr().out


def test_no_options_and_unknown_plugin(plugin, capsys):
    assert run(["config", "x/y"]) == 1
    assert "no such plugin: x/y" in capsys.readouterr().out
    reg = PluginRegistry()
    reg.add(Plugin(id="mkt/plain", name="plain"))
    discovery._REGISTRY = reg
    assert run(["config", "mkt/plain"]) == 0
    assert "mkt/plain declares no options." in capsys.readouterr().out


def test_enable_with_an_unreadable_config_store_does_not_raise(plugin, monkeypatch, capsys):
    from ziro.plugins import installer

    installer._save_ledger({"mkt/lf": {"source": "x", "ref": None, "scope": "user", "path": "x", "trusted": False}})
    _unreadable_config_store()
    monkeypatch.setattr(sys.stdin, "isatty", lambda: False)
    assert run(["enable", "mkt/lf"]) == 0
    out = capsys.readouterr().out
    assert "plugin options could not be read" in out
    assert "Traceback" not in out


def test_config_with_an_unreadable_config_store_reports_it(plugin, monkeypatch, capsys):
    monkeypatch.setattr(sys.stdin, "isatty", lambda: False)
    _unreadable_config_store()
    assert run(["config", "mkt/lf"]) == 1
    out = capsys.readouterr().out
    assert "plugin options could not be read" in out
    assert "Traceback" not in out


def test_config_tty_with_an_unreadable_config_store_reports_it(plugin, monkeypatch, capsys):
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr(builtins, "input", lambda prompt="": "")
    _unreadable_config_store()
    assert run(["config", "mkt/lf"]) == 1
    out = capsys.readouterr().out
    assert "plugin options could not be read" in out
    assert "Traceback" not in out


def test_prompt_refuses_a_secret_the_terminal_cannot_hide(plugin, monkeypatch):
    import warnings

    def fake_getpass(prompt=""):
        # what getpass does when the terminal cannot turn echo off
        warnings.warn("Can not control echo on the terminal.", getpass.GetPassWarning, stacklevel=2)
        return "sk-echoed"

    said = []
    answers = iter(["", "n"])
    ok = prompt_user_config(plugin, ask=lambda p: next(answers), ask_secret=fake_getpass, say=said.append)
    assert ok is False
    assert any("without echoing" in s for s in said)
    assert "sk-echoed" not in "".join(said)
    assert get_values("mkt/lf", include_sensitive=True).get("TOKEN") is None


def test_config_tty_refuses_a_secret_the_terminal_cannot_hide(plugin, monkeypatch, capsys):
    import warnings

    def fake_getpass(prompt=""):
        warnings.warn("Can not control echo on the terminal.", getpass.GetPassWarning, stacklevel=2)
        return "sk-echoed"

    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr(builtins, "input", lambda prompt="": "")
    monkeypatch.setattr(getpass, "getpass", fake_getpass)
    assert run(["config", "mkt/lf"]) == 0
    out = capsys.readouterr()
    assert "sk-echoed" not in out.out + out.err
    assert "without echoing" in out.out


def test_sensitive_option_with_only_a_default_is_not_shown_as_set():
    schema, _ = parse_user_config({"SEC": {"type": "string", "title": "Sec", "description": "d",
                                            "sensitive": True, "default": "default-value"}})
    p = Plugin(id="mkt/lf", name="lf", user_config_schema=schema)
    reg = PluginRegistry()
    reg.add(p)
    discovery._REGISTRY = reg
    shown = []
    prompt_user_config(p, ask=lambda s: shown.append(s) or "", ask_secret=lambda s: shown.append(s) or "",
                       say=shown.append)
    assert any("[default]" in s for s in shown)
    assert not any("[set]" in s for s in shown)
