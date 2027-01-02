import contextlib
import asyncio
import builtins
import getpass
import sys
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


class _FakeReplInput:
    """Stands in for the REPL's ONE reader: hands the queued answers to the prompt."""

    private_input = contextlib.nullcontext

    def __init__(self, answers=()):
        self.answers = list(answers)
        self.asked: list[tuple[str, bool]] = []

    def ask(self, question, *, secret=False):
        self.asked.append((question, secret))
        if not self.answers:
            raise EOFError
        return self.answers.pop(0)


class _Noop:
    """An awaitable that does nothing (the hot-load is exercised elsewhere)."""

    def __await__(self):
        return iter(())

    def close(self) -> None:
        return None


@pytest.fixture(autouse=True)
def setup(tmp_path, monkeypatch):
    monkeypatch.setattr(ti, "index_path", lambda: tmp_path / "threads.json")
    schema, _ = parse_user_config(UC)
    reg = PluginRegistry()
    reg.add(Plugin(id="mkt/lf", name="lf", user_config_schema=schema))
    discovery._REGISTRY = reg
    # the hot-load is exercised elsewhere: keep this file about the prompt
    monkeypatch.setattr(b, "_plugin_hotload_coro", lambda session, console: _Noop())


def _repl_session(answers=("sk-1", "n")):
    s = ChatSession.__new__(ChatSession)
    s.thread_id, s.pending_coro, s.plugin_gate = "t1", None, None
    s.commands = s.mcp_manager = s.profile = None
    s.repl_input = _FakeReplInput(answers)
    return s


def _run_pending(session) -> None:
    """The REPL awaits the queued coroutine right after the command returns."""
    coro, session.pending_coro = session.pending_coro, None
    if coro is None:
        return

    async def _run() -> None:
        await coro

    asyncio.run(_run())


def test_repl_config_prompts(monkeypatch):
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    s = _repl_session()
    console = _Console()
    b._plugins(s, "config mkt/lf", console)
    _run_pending(s)
    assert get_values("mkt/lf", include_sensitive=True) == {"TOKEN": "sk-1", "NAME": "n"}
    assert not any("sk-1" in line for line in console.lines)


def test_repl_prompt_never_opens_a_second_stdin_reader(monkeypatch):
    """The REPL's own reader answers the prompt: a second reader on the same stdin
    races the chat reader and the typed answer is sent to the model."""
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr(builtins, "input", lambda *a: pytest.fail("the prompt opened its own stdin reader"))
    monkeypatch.setattr(getpass, "getpass", lambda *a: pytest.fail("the prompt opened its own stdin reader"))
    s = _repl_session()
    b._plugins(s, "config mkt/lf", _Console())
    _run_pending(s)
    assert get_values("mkt/lf", include_sensitive=True) == {"TOKEN": "sk-1", "NAME": "n"}


def test_repl_secret_goes_through_the_masked_read_only(monkeypatch):
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    s = _repl_session()
    b._plugins(s, "config mkt/lf", _Console())
    _run_pending(s)
    asked = s.repl_input.asked
    assert [secret for _q, secret in asked] == [True, False]
    assert any("TOKEN" in q for q, _s in asked)


def test_repl_prompt_without_a_tty_prints_the_hint(monkeypatch):
    monkeypatch.setattr(sys.stdin, "isatty", lambda: False)
    s = _repl_session()
    console = _Console()
    b._plugins(s, "config mkt/lf", console)
    _run_pending(s)
    assert any('run "ziro plugin config mkt/lf" in a terminal' in line for line in console.lines)
    assert get_values("mkt/lf", include_sensitive=True) == {}


def test_repl_prompt_cancel_does_not_raise(monkeypatch):
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    s = _repl_session(answers=())  # the reader raises EOFError
    console = _Console()
    b._plugins(s, "config mkt/lf", console)
    _run_pending(s)
    assert any("cancelled" in line for line in console.lines)


def test_repl_prompt_failure_never_ends_the_session(monkeypatch):
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    s = _repl_session()

    def _boom(question, *, secret=False):
        raise RuntimeError("reader died")

    s.repl_input.ask = _boom
    console = _Console()
    b._plugins(s, "config mkt/lf", console)
    _run_pending(s)  # must not raise
    assert any("config prompt skipped" in line for line in console.lines)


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
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    s = _repl_session()
    b._plugins(s, "enable mkt/lf", _Console())
    _run_pending(s)
    assert get_values("mkt/lf", include_sensitive=False) == {"NAME": "n"}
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
