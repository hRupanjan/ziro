"""Task 14 wiring, driven through the real entry points: the runner (`run_turn`, `print_once`),
the `-p` front door (`ziro_cli.main.main`) and the plain REPL (`ziro_cli.main.chat`).

The suite-wide autouse fixture keeps the auto-update thread from ever starting; these tests opt
in with a spy for `schedule_auto_update`. No thread, no network."""
import json
import subprocess
import sys
import types

import pytest
from langchain_core.messages import AIMessage

from tests.plugin_fx import plugin_env  # noqa: F401
from tests.test_runner import _FakeHuman, _FakeProfile, _StubGraph

NOTICE = "Plugin updated: tools. Run /reload-plugins to apply"


@pytest.fixture
def spy(monkeypatch, tmp_path):
    """A fake `schedule_auto_update` that records its calls, and a queued auto-update notice."""
    from ziro.plugins import autoupdate

    monkeypatch.setenv("ZIRO_WORKSPACE", str(tmp_path / "ws"))
    monkeypatch.setenv("ZIRO_HOME", str(tmp_path / "home"))
    (tmp_path / "ws").mkdir()
    calls: list[bool] = []
    monkeypatch.setattr(autoupdate, "schedule_auto_update", lambda *, interactive: calls.append(interactive))
    autoupdate._NOTICES.clear()
    autoupdate._NOTICES.append(NOTICE)
    yield calls
    autoupdate._NOTICES.clear()


def _runner(monkeypatch, *, interactive: bool):
    import ziro.core.agent_profiles as ap
    import ziro.runtime.runner as runner_mod

    prof = _FakeProfile()
    monkeypatch.setattr(ap, "select_profile", lambda agent, interactive: prof)
    monkeypatch.setattr(runner_mod, "select_profile", lambda agent, interactive: prof)

    async def _no_title(*a, **k): return None
    monkeypatch.setattr(runner_mod, "maybe_title_thread", _no_title)
    r = runner_mod.TurnRunner("u", agent=None, thread_id="t", interactive=interactive)
    r.graph = _StubGraph([{"messages": [AIMessage(content="hello")]}])  # type: ignore[assignment]
    return r


async def test_an_interactive_turn_schedules_the_auto_update(monkeypatch, spy):
    r = _runner(monkeypatch, interactive=True)
    await r.run_turn(_FakeHuman("hi"), renderer=lambda req: None)
    assert spy == [True]


async def test_a_headless_turn_never_schedules_the_auto_update(monkeypatch, spy):
    r = _runner(monkeypatch, interactive=False)
    await r.run_turn(_FakeHuman("hi"), renderer=lambda req: None)
    assert spy == []


def _headless_stack(monkeypatch):
    import ziro.runtime.runner as runner_mod

    @runner_mod.asynccontextmanager
    async def fake_session(self):
        self.graph = _StubGraph([{"messages": [AIMessage(content="the reply")]}])
        yield self

    prof = _FakeProfile()
    monkeypatch.setattr(runner_mod.TurnRunner, "session", fake_session)
    monkeypatch.setattr(runner_mod, "select_profile", lambda agent, interactive: prof)
    monkeypatch.setattr(runner_mod.TurnRunner, "make_human",
                        lambda self, raw, attach, *, outside_media=False: (_FakeHuman(raw), []))


@pytest.mark.parametrize("as_json", [True, False])
def test_p_runs_print_only_the_reply_and_never_the_plugin_notices(monkeypatch, spy, capsys, as_json):
    """`ziro -p` / `--json`: stdout is the reply (or its JSON) and nothing else; the
    auto-update is not scheduled; the queued notice stays queued (a headless run drains nothing)."""
    from ziro.plugins import autoupdate
    from ziro_cli import main as cli_main

    _headless_stack(monkeypatch)
    monkeypatch.setenv("OPENROUTER_API_KEY", "k")
    monkeypatch.setattr(sys, "argv", ["ziro", "--user", "u", "-p", "hi", *(["--json"] if as_json else [])])
    cli_main.main()
    out = capsys.readouterr().out
    if as_json:
        assert json.loads(out)["reply"] == "the reply"
    else:
        assert out.strip() == "the reply"
    assert "Plugin updated" not in out
    assert spy == [] and list(autoupdate._NOTICES) == [NOTICE]


# --- the plain REPL ----------------------------------------------------------------------------

class _Cfg(types.SimpleNamespace):
    enabled = False


class _ReplProfile(_FakeProfile):
    name = "Fake"

    def load_voice_config(self): return _Cfg()
    def load_queue_config(self):
        from ziro.queue.models import QueueConfig  # the repo's own default
        return QueueConfig()


class _ReplSession:
    """The part of `ChatSession` the REPL loop touches, with a stub graph."""

    def __init__(self, **kw):
        self.user_id = kw["user_id"]
        self.profile = kw["profile"]
        self.thread_id = kw["thread_id"]
        self.flavour = None
        self.reasoning_effort = None
        self.active_model = "m"
        self.active_provider = "openai"
        self.mode = "normal"
        self.voice_on = False
        self.voice_session = None
        self.pending_coro = None
        self.pending_macro = None
        self.pending_human = None
        self.current_turn = None
        from ziro.io.attachments import AttachmentConfig
        self.attach_cfg = AttachmentConfig()
        self.config = {"configurable": {}}
        self.graph = _StubGraph([{"messages": [AIMessage(content="hi there")]}])
        self._hook_runner = None
        self.ended = False

    async def rebuild_for_agent(self, agent_id): return None
    async def waits_for(self): return None
    def switch_thread(self, thread_id): return None
    def request_stop(self): return False
    def reset_langfuse(self): return None

    async def end_session(self): self.ended = True
    async def shutdown_lsp(self): return None

    def turn_overrides(self, _o): return _Async()


class _Async:
    async def __aenter__(self): return self
    async def __aexit__(self, *a): return False


def _repl_stack(monkeypatch, lines):
    import contextlib

    import ziro.core.agent_profiles as ap
    import ziro.memory.checkpointer as cp
    import ziro.memory.store as st
    from ziro_cli import main as cli_main
    from ziro_cli import repl_input
    from ziro_cli.commands import session as session_mod

    monkeypatch.setattr(ap, "select_profile", lambda agent, interactive: _ReplProfile())

    @contextlib.asynccontextmanager
    async def _cp():
        yield object()

    monkeypatch.setattr(cp, "get_checkpointer", _cp)
    monkeypatch.setattr(st, "get_store", lambda: contextlib.nullcontext(object()))
    monkeypatch.setattr(session_mod, "ChatSession", _ReplSession)
    feed = iter(lines)

    class _Input:
        def __init__(self, console): pass
        def has_request(self): return False
        def read_chat_line(self):
            try:
                return next(feed)
            except StopIteration:
                raise EOFError from None
        async def aread_chat_line(self):
            import asyncio
            return await asyncio.to_thread(self.read_chat_line)
        def close(self): pass

    monkeypatch.setattr(repl_input, "ReplInput", _Input)
    monkeypatch.setattr(cli_main, "_route_autoupdate_logging", lambda: None)  # global loguru state
    return cli_main


async def test_the_repl_prints_notices_as_plain_text_and_schedules_the_auto_update(monkeypatch, spy, capsys):
    from ziro.plugins import marketplace
    from ziro.plugins.autoupdate import stop_auto_update  # noqa: F401 - the teardown exists
    monkeypatch.setattr(marketplace, "session_start_notices",
                        lambda pd, *, interactive: [f"startup [red]x[/red] interactive={interactive}"])
    cli_main = _repl_stack(monkeypatch, ["hello", "/quit"])
    stopped = []
    from ziro.plugins import autoupdate
    monkeypatch.setattr(autoupdate, "stop_auto_update", lambda: stopped.append(True))
    await cli_main.chat("u")
    out = capsys.readouterr().out
    assert "startup [red]x[/red] interactive=True" in out      # printed, markup off
    assert NOTICE in out and list(autoupdate._NOTICES) == []   # drained after the turn
    assert spy == [True]                                       # scheduled by the interactive session
    assert stopped == [True]                                   # and stopped when the session ends


async def test_the_repl_ends_with_a_message_when_the_input_reader_fails(monkeypatch, capsys):
    """A non-EOF error in the producer used to kill it silently and leave the consumer waiting forever."""
    import asyncio

    from ziro_cli import repl_input

    cli_main = _repl_stack(monkeypatch, [])

    def boom(self):
        raise UnicodeDecodeError("utf-8", b"\xff", 0, 1, "invalid start byte")

    monkeypatch.setattr(repl_input.ReplInput, "read_chat_line", boom)
    await asyncio.wait_for(cli_main.chat("u"), timeout=30)
    assert "input failed, ending the session" in capsys.readouterr().out


# --- the REPL's logging --------------------------------------------------------------------------

def test_the_auto_update_thread_never_writes_stderr_in_the_repl(tmp_path):
    """loguru's default sink would print the thread's INFO lines mid-prompt: only that thread's
    records go to a file; every other record still reaches stderr. A subprocess keeps the
    global sink state out of this process."""
    code = (
        "import threading\n"
        "from loguru import logger\n"
        "from ziro_cli.main import _route_autoupdate_logging\n"
        "from ziro.plugins.autoupdate import THREAD_NAME\n"
        "_route_autoupdate_logging()\n"
        "t = threading.Thread(target=lambda: logger.info('from the update thread'), name=THREAD_NAME)\n"
        "t.start(); t.join()\n"
        "logger.warning('from anywhere else')\n"
    )
    import os
    env = {**os.environ, "ZIRO_WORKSPACE": str(tmp_path / "ws"), "ZIRO_HOME": str(tmp_path / "home")}
    (tmp_path / "ws").mkdir()
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, env=env, timeout=120)
    assert done.returncode == 0, done.stderr
    assert "from the update thread" not in done.stderr and done.stdout == ""
    assert "from anywhere else" in done.stderr
    log = next((tmp_path / "home" / "projects").rglob("plugin-autoupdate.log"))
    assert "from the update thread" in log.read_text(encoding="utf-8")


def test_the_lsp_thread_never_writes_stderr_in_the_repl(tmp_path):
    """The LSP loop thread logs through loguru too: its records go to lsp.log, never the console."""
    code = (
        "import threading\n"
        "from loguru import logger\n"
        "from ziro_cli.main import _route_autoupdate_logging\n"
        "from ziro.lsp import LSP_THREAD_NAME\n"
        "_route_autoupdate_logging()\n"
        "t = threading.Thread(target=lambda: logger.warning('from the lsp thread'), name=LSP_THREAD_NAME)\n"
        "t.start(); t.join()\n"
        "logger.warning('from anywhere else')\n"
    )
    import os
    env = {**os.environ, "ZIRO_WORKSPACE": str(tmp_path / "ws"), "ZIRO_HOME": str(tmp_path / "home")}
    (tmp_path / "ws").mkdir()
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, env=env, timeout=120)
    assert done.returncode == 0, done.stderr
    assert "from the lsp thread" not in done.stderr and done.stdout == ""
    assert "from anywhere else" in done.stderr
    assert "from the lsp thread" in next((tmp_path / "home" / "projects").rglob("lsp.log")).read_text(encoding="utf-8")


def test_the_lease_keeper_thread_never_writes_stderr_in_the_repl(tmp_path):
    """A failed lease renewal is logged from the keeper's own thread: to a file, never the console (F45 6.2)."""
    code = (
        "import threading\n"
        "from loguru import logger\n"
        "from ziro_cli.main import _route_autoupdate_logging\n"
        "from ziro.subagents.leases import LEASE_THREAD_NAME\n"
        "_route_autoupdate_logging()\n"
        "t = threading.Thread(target=lambda: logger.warning('lease renewal failed'), name=LEASE_THREAD_NAME)\n"
        "t.start(); t.join()\n"
        "logger.warning('from anywhere else')\n"
    )
    import os
    env = {**os.environ, "ZIRO_WORKSPACE": str(tmp_path / "ws"), "ZIRO_HOME": str(tmp_path / "home")}
    (tmp_path / "ws").mkdir()
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, env=env, timeout=120)
    assert done.returncode == 0, done.stderr
    assert "lease renewal failed" not in done.stderr and "from anywhere else" in done.stderr
    assert "lease renewal failed" in next((tmp_path / "home" / "projects").rglob("leases.log")).read_text(encoding="utf-8")


def test_an_lsp_module_never_writes_stderr_from_any_worker_thread_in_the_repl(tmp_path):
    """The manager also logs from `asyncio.to_thread` workers (`asyncio_N`): filtered by module, not thread name."""
    code = (
        "import threading\n"
        "from loguru import logger\n"
        "from ziro_cli.main import _route_autoupdate_logging\n"
        "_route_autoupdate_logging()\n"
        "lsp = logger.patch(lambda r: r.update(name='ziro.lsp.config'))\n"
        "t = threading.Thread(target=lambda: lsp.warning('from a lsp worker'), name='asyncio_0')\n"
        "t.start(); t.join()\n"
        "logger.warning('from anywhere else')\n"
    )
    import os
    env = {**os.environ, "ZIRO_WORKSPACE": str(tmp_path / "ws"), "ZIRO_HOME": str(tmp_path / "home")}
    (tmp_path / "ws").mkdir()
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, env=env, timeout=120)
    assert done.returncode == 0, done.stderr
    assert "from a lsp worker" not in done.stderr and "from anywhere else" in done.stderr
    assert "from a lsp worker" in next((tmp_path / "home" / "projects").rglob("lsp.log")).read_text(encoding="utf-8")


def test_stop_auto_update_ends_the_wait_without_blocking(monkeypatch):
    from ziro.plugins import autoupdate
    autoupdate._reset_for_tests()
    monkeypatch.setattr(autoupdate, "_SCHEDULED", False)
    monkeypatch.setattr(autoupdate, "_DELAY_MAX_S", 3600.0)
    autoupdate.schedule_auto_update(interactive=True)
    thread = autoupdate._THREAD
    assert thread is not None and thread.name == autoupdate.THREAD_NAME
    autoupdate.stop_auto_update()
    thread.join(timeout=30)
    assert not thread.is_alive()
    autoupdate._reset_for_tests()
    monkeypatch.setattr(autoupdate, "_SCHEDULED", True)


def test_the_repairs_wait_for_the_start_up_delay(monkeypatch):
    """The orphan cleanup and the Node repair shell out to a package manager: they run after
    the random wait that spreads the start-up load, never before it."""
    from ziro.plugins import autoupdate, installer, node_deps
    ran: list[str] = []
    monkeypatch.setattr(installer, "cleanup_orphans", lambda *a, **k: ran.append("cleanup") or [])
    monkeypatch.setattr(node_deps, "ensure_enabled_node_deps", lambda stop=None: ran.append("node") or [])
    monkeypatch.setattr(autoupdate, "run_auto_update_once", lambda **k: [])
    monkeypatch.setattr(autoupdate._STOP, "wait", lambda timeout=None: ran.append("wait") or False)
    autoupdate._worker()
    assert ran == ["wait", "cleanup", "node"]
    ran.clear()
    monkeypatch.setattr(autoupdate._STOP, "wait", lambda timeout=None: ran.append("wait") or True)
    autoupdate._worker()                       # stopped while waiting: nothing runs
    assert ran == ["wait"]


async def test_the_repl_survives_a_command_that_raises(monkeypatch, spy, capsys):
    """A plugin command that raises (a registry that cannot be written) prints an error and the
    session goes on with the next line."""
    from ziro_cli.commands.registry import CommandRegistry

    real = CommandRegistry.dispatch

    def dispatch(self, text, session, console):
        if text.startswith("/boom"):
            raise OSError("registry is a directory")
        return real(self, text, session, console)

    monkeypatch.setattr(CommandRegistry, "dispatch", dispatch)
    cli_main = _repl_stack(monkeypatch, ["/boom now", "hello", "/quit"])
    await cli_main.chat("u")
    out = capsys.readouterr().out
    assert "/boom failed" in out and "registry is a directory" in out
    assert "hi there" in out                       # the next line still ran a turn


def test_a_language_servers_log_lines_never_reach_the_stderr_of_a_print_run(tmp_path):
    """`-p` keeps stderr for its own error contract: an `ziro.lsp*` record (a server floods `window/logMessage`,
    each one a log line) goes to lsp.log, every other record still reaches stderr."""
    code = (
        "import sys\n"
        "sys.argv = ['ziro', '-p', 'hi', '--user', 'u']\n"
        "import ziro_cli.main as m\n"
        "import ziro.runtime.runner as r\n"
        "async def fake(**kw):\n"
        "    from loguru import logger\n"
        "    lsp = logger.patch(lambda rec: rec.update(name='ziro.lsp.server'))\n"
        "    for _ in range(3):\n"
        "        lsp.warning('from lsp server')\n"
        "    logger.warning('from anywhere else')\n"
        "    return {'reply': 'ok', 'display_reply': 'ok'}\n"
        "r.print_once = fake\n"
        "m.main()\n"
    )
    import os

    env = {**os.environ, "ZIRO_WORKSPACE": str(tmp_path / "ws"), "ZIRO_HOME": str(tmp_path / "home"),
           "OPENROUTER_API_KEY": "k"}
    (tmp_path / "ws").mkdir()
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, env=env, timeout=120)
    assert done.returncode == 0, done.stderr
    assert "from lsp server" not in done.stderr and "ok" in done.stdout
    assert "from anywhere else" in done.stderr
    assert "from lsp server" in next((tmp_path / "home" / "projects").rglob("lsp.log")).read_text(encoding="utf-8")
