"""Every front end installs the language servers' SIGTERM/SIGHUP kill hook once at startup, on the MAIN
thread: the manager is built later on a worker (the TUI's graph thread, a ``to_thread`` prewarm), where a
signal handler cannot be installed."""

import asyncio
import threading
from types import SimpleNamespace

import pytest

from tests.lsp_support import _lsp_isolated_home  # noqa: F401
from ziro.lsp import process


class _Stop(Exception):
    pass


@pytest.fixture
def hook(monkeypatch):
    calls: list[str] = []

    def install() -> None:
        calls.append(threading.current_thread().name)
        raise _Stop

    monkeypatch.setattr(process, "install_process_hooks", install)
    monkeypatch.setenv("OPENROUTER_API_KEY", "k")
    import ziro_cli.main as cli_main

    monkeypatch.setattr(cli_main, "_route_autoupdate_logging", lambda: None)  # global loguru state
    return calls


def test_the_rich_repl_installs_the_hooks_first(hook):
    import ziro_cli.main as cli_main

    with pytest.raises(_Stop):
        asyncio.run(cli_main.chat("u"))
    assert hook == [threading.main_thread().name]


def test_a_print_run_installs_the_hooks_on_the_main_thread(hook, monkeypatch):
    import ziro_cli.main as cli_main

    monkeypatch.setattr("sys.argv", ["ziro", "-p", "hi", "--user", "u"])
    with pytest.raises(_Stop):
        cli_main.main()
    assert hook == [threading.main_thread().name]


def test_the_tui_launcher_installs_the_hooks_on_the_main_thread(hook, monkeypatch):
    import ziro_cli.main as cli_main

    for name in ("_silence_console_logging", "_make_console_encoding_safe"):
        monkeypatch.setattr(cli_main, name, lambda: None)
    args = SimpleNamespace(user=None, agent=None, thread=None, flavour=None, think=None, mode="")
    with pytest.raises(_Stop):
        cli_main._launch_tui(args)
    assert hook == [threading.main_thread().name]


def test_ziro_once_installs_the_hooks_on_the_main_thread(hook, monkeypatch):
    from ziro_cli.cli import chat_once

    monkeypatch.setattr("sys.argv", ["ziro-once", "--user", "u", "--message", "hi"])
    with pytest.raises(_Stop):
        chat_once.main()
    assert hook == [threading.main_thread().name]
