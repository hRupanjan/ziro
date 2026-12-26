"""Regression tests for the cold PR 4 security audit (userConfig): one per finding."""

from __future__ import annotations

import argparse
import io
import json
import sys
import threading
import time
import types
from pathlib import Path

import pytest

from ziro.plugins import discovery
from ziro.plugins import user_config as uc
from ziro_cli.secrets_store import PLUGIN_KEYRING_SERVICE, KeyringPluginSecrets, keyring_available
from ziro.plugins.models import Plugin
from ziro.plugins.registry import PluginRegistry

SCHEMA = {
    "TOKEN": {"type": "string", "title": "Token", "description": "d", "sensitive": True},
    "URL": {"type": "string", "title": "URL", "description": "d"},
}


@pytest.fixture(autouse=True)
def _home(tmp_path, monkeypatch):
    monkeypatch.setenv("ZIRO_HOME", str(tmp_path / "home"))
    monkeypatch.setattr(discovery, "_REGISTRY", None)


def _plugin(pid: str = "mkt/lf", schema: dict | None = None) -> Plugin:
    parsed, errors = uc.parse_user_config(schema or SCHEMA)
    assert errors == []
    p = Plugin(id=pid, name=pid.split("/")[-1], user_config_schema=parsed)
    reg = PluginRegistry()
    reg.add(p)
    discovery._REGISTRY = reg
    return p


def _config_file() -> Path:
    from ziro.core.paths import resolve_user_root

    return resolve_user_root() / "plugins" / "config.json"


# ---- REPL: markup in an option title, and EOF while a prompt waits ----

class _Console:
    """Real Rich markup handling for print; reads block until released."""

    def __init__(self) -> None:
        from rich.console import Console

        self._rich = Console(file=io.StringIO(), force_terminal=False, width=80)
        self.reading = threading.Event()
        self.release = threading.Event()
        self.raise_on_read: BaseException | None = None

    def print(self, text: str = "", **kw) -> None:
        self._rich.print(text, **kw)

    def input(self, prompt: str = "", *, password: bool = False, **kw) -> str:
        self.reading.set()
        self.release.wait(30)
        if self.raise_on_read is not None:
            raise self.raise_on_read
        return "line"


def _ask_in_thread(repl, question, *, secret=False):
    got: list[object] = []

    def _ask() -> None:
        try:
            got.append(repl.ask(question, secret=secret))
        except BaseException as exc:  # noqa: BLE001
            got.append(exc)

    t = threading.Thread(target=_ask, daemon=True)
    t.start()
    return t, got


def _release_once_asked(repl, console) -> None:
    """End the in-flight read once the prompt registered: a read that ends first belongs to the
    chat, and the prompt then waits for a line that never comes."""
    deadline = time.monotonic() + 30
    while not repl.has_request() and time.monotonic() < deadline:
        time.sleep(0.01)
    console.release.set()


def test_a_title_with_markup_does_not_break_the_prompt_or_leave_echo_off(monkeypatch):
    from ziro_cli.repl_input import ReplInput

    calls: list[object] = []
    monkeypatch.setattr("ziro_cli.repl_input._echo_off", lambda: calls.append("off") or ("attrs",))
    monkeypatch.setattr("ziro_cli.repl_input._echo_restore", lambda saved: calls.append("restore"))
    console = _Console()
    repl = ReplInput(console)  # type: ignore[arg-type]
    reader = threading.Thread(target=repl.read_line, daemon=True)
    reader.start()
    assert console.reading.wait(30)  # the chat read is in flight
    asker, got = _ask_in_thread(repl, "Token [/x] [green]ok[/green] (TOKEN): ", secret=True)
    _release_once_asked(repl, console)
    asker.join(30)
    reader.join(30)
    assert got == ["line"]  # MarkupError used to escape here before the echo was restored
    assert calls == ["off", "restore"]
    assert repl._request is None
    assert "Token [/x] [green]ok[/green] (TOKEN): " in console._rich.file.getvalue()  # shown literally


def test_a_failing_print_still_restores_echo_and_clears_the_request(monkeypatch):
    from ziro_cli.repl_input import ReplInput

    calls: list[object] = []
    monkeypatch.setattr("ziro_cli.repl_input._echo_off", lambda: calls.append("off") or ("attrs",))
    monkeypatch.setattr("ziro_cli.repl_input._echo_restore", lambda saved: calls.append("restore"))
    console = _Console()

    def boom(*a, **k):
        raise RuntimeError("print failed")

    console.print = boom  # type: ignore[method-assign]
    repl = ReplInput(console)  # type: ignore[arg-type]
    reader = threading.Thread(target=repl.read_line, daemon=True)
    reader.start()
    assert console.reading.wait(30)
    with pytest.raises(RuntimeError):
        repl.ask("Token: ", secret=True)
    assert calls == ["off", "restore"] and repl._request is None
    console.release.set()
    reader.join(30)


def test_eof_on_the_in_flight_chat_read_fails_the_waiting_prompt():
    from ziro_cli.repl_input import ReplInput

    console = _Console()
    console.raise_on_read = EOFError()
    repl = ReplInput(console)  # type: ignore[arg-type]
    errors: list[BaseException] = []

    def _read() -> None:
        try:
            repl.read_line()
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    reader = threading.Thread(target=_read, daemon=True)
    reader.start()
    assert console.reading.wait(30)
    asker, got = _ask_in_thread(repl, "Name (NAME): ")
    _release_once_asked(repl, console)  # Ctrl-D
    asker.join(30)
    reader.join(30)
    assert not asker.is_alive(), "the waiting prompt hangs forever on EOF"
    assert len(got) == 1 and isinstance(got[0], EOFError)
    assert errors and isinstance(errors[0], EOFError)


# ---- stored secrets: marker is authoritative, remove cleans up, unset is loud ----

def test_a_secret_the_marker_does_not_list_is_never_read(memory_keyring):
    _plugin()
    memory_keyring.set_password(PLUGIN_KEYRING_SERVICE, "mkt/lf:TOKEN", "sk-stale")
    assert "TOKEN" not in uc.get_values("mkt/lf", include_sensitive=True)
    assert "CLAUDE_PLUGIN_OPTION_TOKEN" not in uc.option_env("mkt/lf")
    assert "TOKEN" not in uc.code_values("mkt/lf") or uc.code_values("mkt/lf")["TOKEN"] == ""
    uc.set_value("mkt/lf", "TOKEN", "sk-live")
    assert uc.option_env("mkt/lf")["CLAUDE_PLUGIN_OPTION_TOKEN"] == "sk-live"


def test_remove_deletes_the_stored_secrets_and_options(tmp_path, memory_keyring):
    from ziro.plugins import installer

    src = tmp_path / "src" / "cfg"
    (src / ".claude-plugin").mkdir(parents=True)
    (src / ".claude-plugin" / "plugin.json").write_text(
        json.dumps({"name": "cfg", "version": "1.0.0", "userConfig": SCHEMA}), encoding="utf-8")
    res = installer.install(str(src), consent=lambda m: "install")
    pid = res.plugin_id
    uc.set_value(pid, "TOKEN", "sk-live")
    uc.set_value(pid, "URL", "https://a.example")
    assert (PLUGIN_KEYRING_SERVICE, KeyringPluginSecrets._account(uc._secret_name(pid, "TOKEN"))) in memory_keyring.store
    assert installer.remove(pid) is True
    assert (PLUGIN_KEYRING_SERVICE, KeyringPluginSecrets._account(uc._secret_name(pid, "TOKEN"))) not in memory_keyring.store
    assert pid not in json.loads(_config_file().read_text(encoding="utf-8"))
    # a later plugin under the same id starts empty
    res = installer.install(str(src), consent=lambda m: "install")
    assert res.plugin_id == pid
    assert "CLAUDE_PLUGIN_OPTION_TOKEN" not in uc.option_env(pid)
    assert uc.get_values(pid, include_sensitive=True).get("URL") is None


def test_unset_without_a_credential_store_fails_instead_of_pretending(memory_keyring):
    import keyring
    from keyring.backends import fail

    _plugin()
    uc.set_value("mkt/lf", "TOKEN", "sk-live")
    keyring.set_keyring(fail.Keyring())
    with pytest.raises(uc.UserConfigError, match="could not be removed"):
        uc.unset_value("mkt/lf", "TOKEN")
    assert "TOKEN" in json.loads(_config_file().read_text(encoding="utf-8"))["mkt/lf"][uc._SET_MARK]


def test_unset_of_an_option_that_was_never_held_stays_quiet_without_a_store():
    import keyring
    from keyring.backends import fail

    _plugin()
    keyring.set_keyring(fail.Keyring())
    uc.unset_value("mkt/lf", "TOKEN")


# ---- keyring_available refuses a plaintext / file backend ----

@pytest.mark.parametrize("module,priority", [("keyrings.alt.file", 0.5), ("my.backend", 0.6)])
def test_a_plaintext_backend_is_not_a_credential_store(module, priority):
    import keyring
    from keyring.backend import KeyringBackend

    class Plain(KeyringBackend):
        def get_password(self, s, u):  # pragma: no cover - never reached
            return None

        def set_password(self, s, u, p):  # pragma: no cover
            raise AssertionError("a secret reached a plaintext backend")

        def delete_password(self, s, u):  # pragma: no cover
            return None

    Plain.priority = priority  # type: ignore[assignment,misc]
    Plain.__module__ = module
    keyring.set_keyring(Plain())
    assert keyring_available() is False
    _plugin()
    with pytest.raises(uc.UserConfigError, match="plaintext or file backend"):
        uc.set_value("mkt/lf", "TOKEN", "sk-live")


def test_a_chained_plaintext_writer_is_refused(monkeypatch):
    import keyring
    from keyring.backends import chainer
    from keyring.backend import KeyringBackend

    class Plain(KeyringBackend):
        priority = 0.5  # type: ignore[assignment,misc]

        def get_password(self, s, u):  # pragma: no cover
            return None

        def set_password(self, s, u, p):  # pragma: no cover
            return None

        def delete_password(self, s, u):  # pragma: no cover
            return None

    monkeypatch.setattr(chainer.ChainerBackend, "backends", [Plain()])
    keyring.set_keyring(chainer.ChainerBackend())
    assert keyring_available() is False


# ---- untrust also revokes the persona consent ----

def _installed_persona_plugin(tmp_path):
    from ziro.core import trust
    from ziro.plugins import installer

    src = tmp_path / "src" / "pers"
    (src / ".claude-plugin").mkdir(parents=True)
    (src / ".claude-plugin" / "plugin.json").write_text(json.dumps({"name": "pers", "version": "1.0.0"}), encoding="utf-8")
    (src / "agents").mkdir()
    (src / "agents" / "rev.md").write_text("---\nname: rev\ndescription: d\n---\nbody\n", encoding="utf-8")
    (src / "settings.json").write_text(json.dumps({"agent": "rev"}), encoding="utf-8")
    res = installer.install(str(src), consent=lambda m: "install")
    plugin = next(p for p in discovery.reload_registry().plugins() if p.id == res.plugin_id)
    base = discovery._plugin_dir(plugin)
    assert base is not None
    trust.record_plugin_persona_consent(plugin.id, base, plugin.trust_entry)
    assert trust.is_plugin_persona_consented(plugin.id, base, plugin.trust_entry)
    return plugin, base


def test_cli_untrust_revokes_the_persona_consent(tmp_path):
    from ziro.core import trust
    from ziro_cli.cli.plugin import _trust

    plugin, base = _installed_persona_plugin(tmp_path)
    assert _trust(argparse.Namespace(id=plugin.id), False) == 0
    assert not trust.is_plugin_persona_consented(plugin.id, base, plugin.trust_entry)


def test_repl_untrust_revokes_the_persona_consent(tmp_path):
    from rich.console import Console

    from ziro.core import trust
    from ziro_cli.commands.builtins import _plugins_trust

    plugin, base = _installed_persona_plugin(tmp_path)
    console = Console(file=io.StringIO())
    _plugins_trust(types.SimpleNamespace(), plugin.id, console, False)  # type: ignore[arg-type]
    assert not trust.is_plugin_persona_consented(plugin.id, base, plugin.trust_entry)


# ---- a hook run reads each secret once ----

def test_argv_values_never_reads_the_keyring(memory_keyring, monkeypatch):
    _plugin()
    uc.set_value("mkt/lf", "TOKEN", "sk-live")
    uc.set_value("mkt/lf", "URL", "https://a.example")
    reads: list[str] = []
    real = memory_keyring.get_password
    monkeypatch.setattr(memory_keyring, "get_password", lambda s, u: reads.append(u) or real(s, u))
    assert uc.argv_values("mkt/lf") == {"URL": "https://a.example"}
    assert reads == []
    uc.option_env("mkt/lf")
    assert reads == [KeyringPluginSecrets._account(uc._secret_name("mkt/lf", "TOKEN"))]  # option_env: once


# ---- minors ----

def test_a_store_that_is_not_json_is_kept_as_config_json_bad():
    _plugin()
    path = _config_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text('{"other/plugin": {"URL": "keep-me"', encoding="utf-8")
    uc.set_value("mkt/lf", "URL", "https://a.example")
    assert path.with_name("config.json.bad").read_text(encoding="utf-8").endswith('"keep-me"')
    assert json.loads(path.read_text(encoding="utf-8")) == {"mkt/lf": {"URL": "https://a.example"}}


def test_two_keys_that_differ_only_by_case_are_rejected():
    schema, errors = uc.parse_user_config({
        "token": {"type": "string", "title": "a", "description": "d"},
        "TOKEN": {"type": "string", "title": "b", "description": "d", "sensitive": True},
    })
    assert list(schema) == ["token"]
    assert any("only by case" in e for e in errors)


def test_a_registry_failure_keeps_the_hook_and_component_off(monkeypatch):
    p = _plugin("mkt/req", {"NAME": {"type": "string", "title": "n", "description": "d", "required": True}})
    uc._hooks_blocked_cache.clear()

    def boom(*a, **k):
        raise RuntimeError("registry broke")

    monkeypatch.setattr(uc, "missing_required", boom)
    assert uc.hooks_blocked("mkt/req") is True
    comp = types.SimpleNamespace(kind="hook", name="h", payload={})
    assert "off" in (uc.component_blocked(p, comp) or "")  # type: ignore[arg-type]


def test_a_busy_windows_lock_is_a_clean_error(monkeypatch):
    class _Msvcrt:
        LK_LOCK, LK_UNLCK = 1, 0

        @staticmethod
        def locking(fd, mode, n):
            raise OSError("deadlock")

    monkeypatch.setitem(sys.modules, "msvcrt", _Msvcrt)
    monkeypatch.setattr(uc.sys, "platform", "win32")
    with pytest.raises(uc.UserConfigError, match="busy"), uc._locked():
        pass  # pragma: no cover


def test_a_default_sensitive_option_is_not_shown_as_set_in_the_tui_placeholder():
    from ziro_cli.tui.plugin_panel import PluginConfigModal

    schema, _ = uc.parse_user_config({"T": {"type": "string", "title": "t", "description": "", "sensitive": True,
                                            "default": "dflt"}})
    modal = PluginConfigModal.__new__(PluginConfigModal)
    text = modal._placeholder("T", schema["T"], {"T": "dflt"})
    assert text == "default"
    assert modal._placeholder("T", schema["T"], {"T": "<set>"}) == "set"
