"""PR 5 fix batch 13: the findings of the batch-11b verification that were still open.

1. A corrupt archive leaves a ``FetchError`` and nothing else (a ``.tar.xz`` whose
   payload is corrupt raises ``lzma.LZMAError``).
2. ``/plugins confirm`` commits OFF the UI thread (the Node install can take 60 s).
3. An entry-declared dependency that is missing keeps the plugin off (the plan's
   rule), says so where the user looks, and the plugin comes back when the
   dependency is installed.

Plus the minors: the REPL keeps the session when a queued command fails, the
auto-update of the next session is not silenced by a slow previous pass, the
installed-dependencies docstring, the id normalizer and the TUI's
"session switch" announcement for a plugin install.

Fully offline: every marketplace is a local directory, no network is touched.
"""

from __future__ import annotations

import asyncio
import io
import json
import os
import tarfile
import threading
import types
import zipfile
from pathlib import Path
from typing import Any, cast

import pytest

from tests.plugin_fx import marketplace_dir, plugin_env, plugin_tree  # noqa: F401


# --- 1. a corrupt archive only leaves a FetchError ---------------------------------


def _tar_bytes(mode: str, *, payload: bytes = b"") -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode=cast(Any, mode)) as t:
        # incompressible bytes: a flipped byte in the compressed stream is caught by
        # the decoder (a compressible payload can decode to different bytes instead)
        data = payload or os.urandom(200_000)
        info = tarfile.TarInfo("top/a.bin")
        info.size = len(data)
        t.addfile(info, io.BytesIO(data))
    return buf.getvalue()


def _zip_bytes() -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("top/a.bin", os.urandom(200_000))
    return buf.getvalue()


def _corrupt(raw: bytes) -> bytes:
    """A payload that is broken but whose header still parses (the LZMA stream
    decoder fails while the members are read)."""
    out = bytearray(raw)
    out[len(out) // 2] ^= 0xFF
    return bytes(out)


def test_a_corrupt_xz_archive_only_leaves_a_fetch_error(tmp_path):
    """A ``.tar.xz`` whose compressed payload is corrupt raises ``lzma.LZMAError``
    deep inside the reader: it must become a ``FetchError`` like every other
    archive error (the contract PR 6 and PR 7 are written against)."""
    from ziro.plugins.fetchers import FetchError, safe_extract

    archive = tmp_path / "a.tar.xz"
    archive.write_bytes(_corrupt(_tar_bytes("w:xz")))
    with pytest.raises(FetchError):
        safe_extract(archive, tmp_path / "out")
    assert not (tmp_path / "out").exists()


def test_a_corrupt_xz_archive_leaves_the_fetch_with_a_fetch_error(tmp_path, monkeypatch):
    """The same through ``fetch``: the contract is "a FetchError and nothing else"."""
    from ziro.plugins import fetchers

    raw = _corrupt(_tar_bytes("w:xz"))
    monkeypatch.setattr(fetchers, "download", lambda url, **kw: raw)
    dest = tmp_path / "tree"
    with pytest.raises(fetchers.FetchError):
        fetchers.fetch(
            fetchers.SourceSpec("archive", url="https://good.example/a.tar.xz"), dest)
    assert not dest.exists()


@pytest.mark.parametrize("kind,mode", [
    ("tar.xz", "w:xz"), ("tar.bz2", "w:bz2"), ("tar.gz", "w:gz"),
])
def test_a_truncated_tarball_only_leaves_a_fetch_error(tmp_path, kind, mode):
    from ziro.plugins.fetchers import FetchError, safe_extract

    raw = _tar_bytes(mode)
    archive = tmp_path / f"a.{kind}"
    archive.write_bytes(raw[: len(raw) // 2])
    with pytest.raises(FetchError):
        safe_extract(archive, tmp_path / "out")
    assert not (tmp_path / "out").exists()


def test_a_truncated_zip_only_leaves_a_fetch_error(tmp_path):
    from ziro.plugins.fetchers import FetchError, safe_extract

    raw = _zip_bytes()
    archive = tmp_path / "a.zip"
    archive.write_bytes(raw[: len(raw) // 2])
    with pytest.raises(FetchError):
        safe_extract(archive, tmp_path / "out")
    assert not (tmp_path / "out").exists()


# --- 2. /plugins confirm commits off the UI thread ---------------------------------


class _Console:
    def __init__(self):
        self.lines: list[str] = []

    def print(self, *a, **k):
        self.lines.append(" ".join(str(x) for x in a))

    def text(self):
        return "\n".join(self.lines)


def _session(**kw):
    return types.SimpleNamespace(thread_id="t1", pending_coro=None, pending_plugin_install=None,
                                 pending_plugin_command=None, pending_plugin_retrust=None,
                                 interactive=True, plugin_gate=None, **kw)


def test_the_confirm_commit_runs_in_a_worker_thread(plugin_env, monkeypatch):
    """The commit is the heavy half of an install (it runs ``npm ci``): it must
    never run on the TUI's UI thread."""
    from ziro.plugins import installer
    from ziro_cli.commands import builtins as b

    seen: list[int] = []

    def fake_commit(staged, decision):
        seen.append(threading.get_ident())
        return installer.InstallResult("installed", "acme/app", None, "", None)

    async def _noop():
        return None

    monkeypatch.setattr(installer, "commit", fake_commit)
    monkeypatch.setattr(b, "_plugin_hotload_coro", lambda session, console: _noop())
    s, c = _session(), _Console()
    s.pending_plugin_install = object()
    b._plugins(s, "confirm", c)
    assert seen == [] and s.pending_coro is not None       # nothing ran on the calling thread
    asyncio.run(s.pending_coro)
    assert seen and seen[0] != threading.get_ident()
    assert "installed" in c.text()


def test_the_confirm_retrust_runs_in_a_worker_thread(plugin_env, monkeypatch):
    """The re-consent re-runs the Node install: it is a worker-thread job too."""
    from ziro.plugins import installer
    from ziro_cli.commands import builtins as b

    seen: list[int] = []

    def fake_retrust(plugin_id, consent=None, **kw):
        seen.append(threading.get_ident())
        return installer.InstallResult("installed", plugin_id, None, "", None)

    async def _noop():
        return None

    monkeypatch.setattr(installer, "retrust", fake_retrust)
    monkeypatch.setattr(b, "_plugin_hotload_coro", lambda session, console: _noop())
    s, c = _session(), _Console()
    s.pending_plugin_retrust = ("acme/app", "h")
    b._plugins(s, "confirm", c)
    assert seen == [] and s.pending_coro is not None
    asyncio.run(s.pending_coro)
    assert seen and seen[0] != threading.get_ident()


def test_a_failed_commit_is_a_message_not_a_crash(plugin_env, monkeypatch):
    from ziro.plugins import installer
    from ziro_cli.commands import builtins as b

    def boom(staged, decision):
        raise RuntimeError("the disk is full")

    monkeypatch.setattr(installer, "commit", boom)
    s, c = _session(), _Console()
    staged = object()
    s.pending_plugin_install = staged
    b._plugins(s, "confirm", c)
    asyncio.run(s.pending_coro)
    assert "the disk is full" in c.text()
    assert s.pending_plugin_install is staged      # the user can retry


# --- 3. an entry-declared dependency -----------------------------------------------


@pytest.fixture
def entry_dep(plugin_env):
    """A marketplace whose ENTRY declares a dependency another marketplace offers.

    The install chain refuses it (the "acme" marketplace does not allow
    cross-marketplace dependencies), so the plugin stays off until the dependency
    is installed by hand."""
    from ziro.plugins import marketplace

    other = marketplace_dir(plugin_env / "mo", "other",
                            [{"name": "ghost", "source": "./plugins/ghost"}])
    plugin_tree(other / "plugins", "ghost")
    d = marketplace_dir(plugin_env / "mk", "acme", [
        {"name": "app", "source": "./plugins/app",
         "dependencies": [{"name": "ghost", "marketplace": "other"}]}])
    plugin_tree(d / "plugins", "app")
    marketplace.add_marketplace("acme", str(d))
    marketplace.add_marketplace("other", str(other))
    return d


def _install_app():
    from ziro.plugins import discovery, installer

    res = installer.install_from_arg("app@acme", consent=lambda m: "install")
    discovery.reload_registry()
    return res


def test_the_list_says_why_a_plugin_is_off_and_how_to_fix_it(entry_dep, capsys):
    """A plugin whose dependency is missing stays off (the plan's rule), so the
    listing must say what is missing and what to do about it."""
    from ziro_cli.cli.plugin import _list

    res = _install_app()
    assert res.status == "installed"
    assert _list() == 0
    out = capsys.readouterr().out
    assert "dependency other/ghost is not installed" in out
    assert "ziro plugin install ghost@other" in out


def test_the_session_list_says_why_a_plugin_is_off(entry_dep):
    """The same in the session's ``/plugins`` list."""
    from ziro_cli.commands import builtins as b

    _install_app()
    c = _Console()
    b._render_plugin_list(c)
    assert "dependency other/ghost is not installed" in c.text()


def test_the_info_says_why_a_plugin_is_off(entry_dep, capsys):
    """``ziro plugin info`` shows the reason and the fix too."""
    from ziro_cli.cli.plugin import _info

    _install_app()
    assert _info(types.SimpleNamespace(id="acme/app")) == 0
    out = capsys.readouterr().out
    assert "dependency other/ghost is not installed" in out
    assert "ziro plugin install ghost@other" in out


def test_the_fix_says_when_the_marketplace_cannot_offer_the_dependency(entry_dep, capsys):
    """A dependency no marketplace offers cannot be installed: the line says so
    instead of pointing at a command that could never work."""
    from ziro.plugins import discovery, marketplace
    from ziro_cli.cli.plugin import _list

    _install_app()
    # the "other" marketplace drops the plugin
    other = entry_dep.parent.parent / "mo" / "other"
    mj = other / ".claude-plugin" / "marketplace.json"
    mj.write_text(json.dumps({"name": "other", "plugins": []}), encoding="utf-8")
    marketplace.refresh("other")
    discovery.reload_registry()
    assert _list() == 0
    out = capsys.readouterr().out
    assert 'does not offer "ghost"' in out


def test_the_plugin_comes_back_when_the_dependency_is_installed(entry_dep):
    """The dependency is installed later: the plugin comes back on its own, with
    no reinstall of the plugin itself."""
    from ziro.plugins import discovery, installer

    _install_app()
    assert "acme/app" not in discovery.effective_active_ids(None)

    res = installer.install_from_arg("ghost@other", consent=lambda m: "install")
    assert res.status == "installed"
    discovery.reload_registry()
    assert "acme/app" in discovery.effective_active_ids(None)


# --- the minors ---------------------------------------------------------------------


async def test_the_repl_keeps_the_session_when_a_queued_command_fails(monkeypatch, capsys):
    """A command that queues an awaitable which raises must not end the REPL: the
    error is printed and the next line still runs a turn."""
    from ziro_cli.commands.registry import CommandRegistry, CommandResult
    from tests.test_plugins_runner_wiring import _repl_stack

    real = CommandRegistry.dispatch

    def dispatch(self, text, session, console):
        if text.startswith("/boom"):
            async def _boom():
                raise RuntimeError("the plugin command exploded")

            session.pending_coro = _boom()
            return CommandResult(handled=True)
        return real(self, text, session, console)

    monkeypatch.setattr(CommandRegistry, "dispatch", dispatch)
    cli_main = _repl_stack(monkeypatch, ["/boom now", "hello", "/quit"])
    await cli_main.chat("u")
    out = capsys.readouterr().out
    assert "the plugin command exploded" in out
    assert "hi there" in out                    # the next line still ran a turn


def test_the_next_session_auto_updates_even_when_the_old_pass_is_alive(plugin_env, monkeypatch):
    """A slow pass of the previous session must not silence the next one: the
    next session gets its own stop event and its own worker."""
    from ziro.plugins import autoupdate

    autoupdate._reset_for_tests()
    monkeypatch.setattr(autoupdate, "_DELAY_MAX_S", 0.0)
    started: list[int] = []
    release = threading.Event()

    def _slow_worker():
        started.append(1)
        release.wait(10)

    monkeypatch.setattr(autoupdate, "_worker", _slow_worker)
    try:
        autoupdate.schedule_auto_update(interactive=True)
        first = autoupdate._THREAD
        assert first is not None
        first.join(timeout=5)
        autoupdate.stop_auto_update()          # the session ends while the pass is alive
        autoupdate.schedule_auto_update(interactive=True)   # the next session
        second = autoupdate._THREAD
        assert second is not None and second is not first
        second.join(timeout=5)
        assert len(started) == 2
    finally:
        release.set()
        autoupdate._reset_for_tests()


def test_the_installed_dependencies_docstring_says_the_entry_fills_the_gap():
    """The docstring must not claim the entry carries no dependencies."""
    from ziro.plugins.installer import _installed_dependencies

    doc = (_installed_dependencies.__doc__ or "").lower()
    assert "manifest" in doc and "entry" in doc
    assert "does not carry" not in doc


def test_the_id_normalizer_reads_the_ledger_once(plugin_env, monkeypatch):
    """One read: the two branches must not disagree about the ledger."""
    from ziro.plugins import installer

    calls: list[int] = []
    real = installer._load_ledger

    def _counting():
        calls.append(1)
        return real()

    monkeypatch.setattr(installer, "_load_ledger", _counting)
    installer.normalize_plugin_id("nothing@nowhere")
    assert len(calls) == 1


def test_the_id_normalizer_keeps_the_vendor_and_segment_checks(plugin_env, monkeypatch):
    """The fallback (an unregistered marketplace) applies the same rules: a
    hand-edited ledger cannot smuggle a reserved name in."""
    from ziro.plugins import installer

    ledger = {"acme/tools": {"source": "x", "path": ""}, "acme/.hidden": {"source": "x"}}
    monkeypatch.setattr(installer, "_load_ledger", lambda: ledger)
    # a reserved install name and a name that is not one safe segment
    assert installer.normalize_plugin_id("tools@acme") == "acme/tools"
    assert installer.normalize_plugin_id("data@acme") == "data@acme"
    assert installer.normalize_plugin_id(".hidden@acme") == ".hidden@acme"


def test_a_plugin_install_is_not_announced_as_a_session_switch(plugin_env):
    """A plugin install is a utility op, not a session switch: the TUI must not
    say "Switching ..." nor write the command into the transcript as one."""
    import ziro_cli.tui.app as app_mod
    from ziro_cli.commands.registry import Command, CommandResult
    from ziro_cli.tui.widgets import TranscriptLog, WorkingIndicator

    class _Log:
        def __init__(self):
            self.writes: list[str] = []

        def write(self, *a, **k):
            self.writes.append(" ".join(str(x) for x in a))

        def clear(self, *a, **k):
            pass

        def add_user(self, *a, **k):
            pass

    class _Indicator:
        def __init__(self):
            self.texts: list[str] = []

        def start(self, text=""):
            self.texts.append(text)

        def stop(self):
            pass

    log, indicator = _Log(), _Indicator()
    tui = object.__new__(app_mod.ZiroTUI)
    tui.runner = types.SimpleNamespace(pending_coro=None, pending_human=None, thread_id="t1")
    tui.commands = None
    tui._busy = False
    tui._deferred_actions = []
    tui._refresh_footer = lambda: None
    tui._refresh_plugin_sidebar = lambda: None
    tui._refresh_usage = lambda: _anext()
    tui._open_pending_plugin_config = lambda: None
    tui._refresh_plugin_commands = lambda: None
    tui._build_ready = False  # nothing is queued behind the command
    widgets = {TranscriptLog: log, WorkingIndicator: indicator}
    tui.query_one = lambda cls: widgets[cls]
    workers: list[object] = []
    tui.run_worker = lambda coro, **kw: workers.append(coro)

    async def _submit(coro):
        return await coro

    tui._submit = _submit

    async def _queued():
        return None

    def _handler(session, arg, console):
        session.pending_coro = _queued()
        return CommandResult()

    cmd = Command("plugins", "List plugins.", _handler, aliases=("plugin",))
    tui._run_registry_command(cmd, "install somewhere", log)
    assert workers, "the queued work must still run"
    asyncio.run(workers[0])
    assert not any("Switching" in t for t in indicator.texts)
    assert not any("Switching" in w for w in log.writes)


async def _anext():
    return None
