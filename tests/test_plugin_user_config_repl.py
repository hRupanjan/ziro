import builtins
import getpass
import types

import pytest

import ziro.state.threads_index as ti
import ziro_cli.commands.builtins as b
from ziro.plugins import discovery
from ziro.plugins.models import Plugin
from ziro.plugins.registry import PluginRegistry
from ziro.plugins.user_config import get_values, parse_user_config
from ziro_cli.commands.session import ChatSession

UC = {"TOKEN": {"type": "string", "title": "Token", "description": "d", "sensitive": True, "required": True},
      "NAME": {"type": "string", "title": "Name", "description": "d", "required": True}}


class _Console:
    def __init__(self):
        self.lines = []

    def print(self, *a, **k):
        self.lines.append(" ".join(str(x) for x in a))


@pytest.fixture(autouse=True)
def setup(tmp_path, monkeypatch):
    monkeypatch.setattr(ti, "index_path", lambda: tmp_path / "threads.json")
    schema, _ = parse_user_config(UC)
    reg = PluginRegistry()
    reg.add(Plugin(id="mkt/lf", name="lf", user_config_schema=schema))
    discovery._REGISTRY = reg


def _repl_session():
    s = ChatSession.__new__(ChatSession)
    s.thread_id, s.pending_coro, s.plugin_gate = "t1", None, None
    s.commands = s.mcp_manager = s.profile = None
    return s


def test_repl_config_prompts(monkeypatch):
    answers = iter(["n"])
    monkeypatch.setattr(builtins, "input", lambda p="": next(answers))
    monkeypatch.setattr(getpass, "getpass", lambda p="": "sk-1")
    s = _repl_session()
    console = _Console()
    b._plugins(s, "config mkt/lf", console)
    assert get_values("mkt/lf", include_sensitive=True) == {"TOKEN": "sk-1", "NAME": "n"}
    assert s.pending_coro is not None
    assert not any("sk-1" in line for line in console.lines)
    s.pending_coro.close()


def test_repl_secret_never_goes_through_input(monkeypatch):
    seen = []
    monkeypatch.setattr(builtins, "input", lambda p="": seen.append(p) or "n")
    monkeypatch.setattr(getpass, "getpass", lambda p="": "sk-1")
    s = _repl_session()
    b._plugins(s, "config mkt/lf", _Console())
    assert not any("TOKEN" in p for p in seen)
    s.pending_coro.close()


def test_repl_prompt_cancel_does_not_raise(monkeypatch):
    def _eof(p=""):
        raise EOFError

    monkeypatch.setattr(builtins, "input", _eof)
    monkeypatch.setattr(getpass, "getpass", _eof)
    s = _repl_session()
    console = _Console()
    b._plugins(s, "config mkt/lf", console)
    assert any("cancelled" in line for line in console.lines)
    s.pending_coro.close()


def test_unknown_and_optionless_plugin():
    console = _Console()
    s = _repl_session()
    b._plugins(s, "config nope/x", console)
    assert any("No such plugin: nope/x" in line for line in console.lines)
    reg = discovery.get_registry()
    reg.add(Plugin(id="mkt/plain", name="plain"))
    b._plugins(s, "config mkt/plain", console)
    assert any("declares no options" in line for line in console.lines)
    assert s.pending_coro is None


def test_tui_session_defers_to_modal(monkeypatch):
    monkeypatch.setattr(builtins, "input", lambda *a: pytest.fail("prompted"))
    monkeypatch.setattr(getpass, "getpass", lambda *a: pytest.fail("prompted"))
    s = types.SimpleNamespace(thread_id="t1", pending_coro=None, pending_plugin_config=None)
    b._plugins(s, "config mkt/lf", _Console())
    assert s.pending_plugin_config == "mkt/lf"


def test_inline_set_refuses_sensitive():
    console = _Console()
    s = types.SimpleNamespace(thread_id="t1", pending_coro=None, pending_plugin_config=None)
    b._plugins(s, "config mkt/lf TOKEN=x", console)
    assert any("sensitive option TOKEN can only be set from the prompt" in line for line in console.lines)
    assert not any(line.strip() == "x" for line in console.lines)
    assert get_values("mkt/lf", include_sensitive=True) == {}
    assert s.pending_coro is None
    b._plugins(s, "config mkt/lf NAME=n", console)
    assert get_values("mkt/lf", include_sensitive=False) == {"NAME": "n"}
    assert s.pending_coro is not None
    s.pending_coro.close()


def test_enable_prompts_on_repl_and_defers_on_tui(monkeypatch):
    answers = iter(["n"])
    monkeypatch.setattr(builtins, "input", lambda p="": next(answers))
    monkeypatch.setattr(getpass, "getpass", lambda p="": "sk-1")
    s = _repl_session()
    b._plugins(s, "enable mkt/lf", _Console())
    assert get_values("mkt/lf", include_sensitive=False) == {"NAME": "n"}
    s.pending_coro.close()
    t = types.SimpleNamespace(thread_id="t2", pending_coro=None, pending_plugin_config=None, plugin_gate=None)
    from ziro.plugins.user_config import unset_value

    unset_value("mkt/lf", "NAME")
    b._plugins(t, "enable mkt/lf", _Console())
    assert t.pending_plugin_config == "mkt/lf"
    t.pending_coro.close()


def test_disable_never_prompts(monkeypatch):
    monkeypatch.setattr(builtins, "input", lambda *a: pytest.fail("prompted"))
    s = _repl_session()
    b._plugins(s, "disable mkt/lf", _Console())
    s.pending_coro.close()


def test_runner_has_pending_plugin_config_attr():
    import inspect

    from ziro.runtime.runner import TurnRunner

    assert "pending_plugin_config" in inspect.getsource(TurnRunner.__init__)
