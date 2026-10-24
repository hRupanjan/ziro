import asyncio
import contextlib
import dataclasses
import re
import sys
import time

import psutil
import pytest

from tests.lsp_support import _lsp_isolated_home, fake_spec, read_log, until  # noqa: F401
from ziro.lsp import server as server_mod
from ziro.lsp.config import verify_spec_at_spawn as real_verify
from ziro.lsp.jsonrpc import HEADER_CAP, LspClosedError, LspMethodNotFound
from ziro.lsp.server import LspServer, RestartBudget
from ziro.lsp.uris import path_key, path_to_uri


@pytest.fixture(autouse=True)
def _server_env(monkeypatch):
    """The fake lives outside any plugin tree, so the spawn-time trust check is stubbed (one test
    below runs the real one); restarts are immediate unless a test turns the backoff on."""
    monkeypatch.setattr(server_mod, "verify_spec_at_spawn", lambda spec, *, headless=False, **_: None)
    monkeypatch.setattr(server_mod, "RESTART_BACKOFF_S", 0.0)


def _srv(spec, *args, budget=None, **kw) -> LspServer:
    return LspServer(spec, *args, budget=budget or RestartBudget(), **kw)


def _spawns(tmp_path) -> int:
    return sum(1 for m in read_log(tmp_path) if m.get("event") == "spawn")


def _gone(pid: int) -> bool:
    try:
        return psutil.Process(pid).status() == psutil.STATUS_ZOMBIE
    except psutil.NoSuchProcess:
        return True


def _child_pid(tmp_path) -> int:
    return next(m["pid"] for m in read_log(tmp_path) if m.get("event") == "child")


def _kill_leftover(tmp_path) -> None:
    for m in read_log(tmp_path):
        if m.get("event") in ("spawn", "child"):
            with contextlib.suppress(psutil.Error):
                psutil.Process(m["pid"]).kill()


async def test_start_initializes_and_sends_settings(tmp_path):
    srv = _srv(fake_spec(tmp_path, settings={"fake": {"level": 2}}, initializationOptions={"opt": True}))
    assert await srv.ensure_started() and srv.state == "running" and srv.pid
    await asyncio.sleep(0.3)  # the server's workspace/configuration round trip
    log = read_log(tmp_path)
    init = next(m for m in log if m.get("method") == "initialize")
    assert init["params"]["initializationOptions"] == {"opt": True}
    assert init["params"]["rootUri"] == path_to_uri(tmp_path)
    assert init["params"]["capabilities"]["general"]["positionEncodings"] == ["utf-16"]
    assert any(m.get("method") == "initialized" for m in log)
    change = next(m for m in log if m.get("method") == "workspace/didChangeConfiguration")
    assert change["params"] == {"settings": {"fake": {"level": 2}}}
    assert next(m for m in log if m.get("id") == "srv-1")["result"] == [{"level": 2}]
    await srv.stop()
    assert srv.state == "stopped" and srv.pid is None


async def test_no_settings_means_no_did_change_configuration(tmp_path):
    srv = _srv(fake_spec(tmp_path))
    assert await srv.ensure_started()
    await asyncio.sleep(0.2)
    assert not any(m.get("method") == "workspace/didChangeConfiguration" for m in read_log(tmp_path))
    await srv.stop()


async def test_sync_save_and_fresh_diagnostics(tmp_path):
    f = tmp_path / "a.py"
    f.write_text("ok\nx = FAKE_ERROR\n", encoding="utf-8")
    srv = _srv(fake_spec(tmp_path))
    assert await srv.ensure_started()
    after = srv.publish_seq
    assert await srv.sync_document(f, force_change=True) == 1
    await srv.save(f)
    diags = await srv.wait_diagnostics(path_key(f), after, 2.0)
    assert [(int(d.severity), d.range.start.line, d.message) for d in diags] == [(1, 1, "fake_error found")]
    f.write_text("clean\n", encoding="utf-8")
    after = srv.publish_seq
    assert await srv.sync_document(f, force_change=True) == 2
    await srv.save(f)
    assert await srv.wait_diagnostics(path_key(f), after, 2.0) == ()
    did = [m["method"] for m in read_log(tmp_path) if str(m.get("method", "")).startswith("textDocument/did")]
    assert did == ["textDocument/didOpen", "textDocument/didSave", "textDocument/didChange", "textDocument/didSave"]
    await srv.stop()


async def test_wait_times_out_without_publish(tmp_path):
    f = tmp_path / "a.py"
    f.write_text("FAKE_ERROR\n", encoding="utf-8")
    srv = _srv(fake_spec(tmp_path, mode="no_diagnostics"))
    assert await srv.ensure_started()
    after = srv.publish_seq
    await srv.sync_document(f, force_change=True)
    await srv.save(f)
    t0 = time.monotonic()
    assert await srv.wait_diagnostics(path_key(f), after, 0.3) is None
    assert time.monotonic() - t0 < 1.5
    assert not srv._waiters  # the timed-out waiter does not stay behind
    await srv.stop()


async def test_startup_timeout_is_a_crash(tmp_path):
    srv = _srv(fake_spec(tmp_path, mode="slow_initialize", startupTimeout=300, maxRestarts=0))
    try:
        assert not await srv.ensure_started()
        assert srv.state == "failed" and "300 ms" in srv.last_error and srv.pid is None
    finally:
        _kill_leftover(tmp_path)


async def test_crash_restarts_lazily_until_max(tmp_path):
    f = tmp_path / "a.py"
    f.write_text("x\n", encoding="utf-8")
    srv = _srv(fake_spec(tmp_path, mode="crash_on_open", maxRestarts=1))
    assert await srv.ensure_started()
    with contextlib.suppress(LspClosedError):
        await srv.sync_document(f, force_change=True)
    await until(lambda: srv.state != "running")
    assert srv.state == "crashed" and srv.restarts == 0
    assert await srv.ensure_started() and srv.restarts == 1
    with contextlib.suppress(LspClosedError):
        await srv.sync_document(f, force_change=True)
    await until(lambda: srv.state != "running")
    assert srv.state == "failed"
    assert not await srv.ensure_started()
    assert _spawns(tmp_path) == 2


async def test_restart_on_crash_false_fails_at_first_crash(tmp_path):
    f = tmp_path / "a.py"
    f.write_text("x\n", encoding="utf-8")
    srv = _srv(fake_spec(tmp_path, mode="crash_on_open", restartOnCrash=False))
    assert await srv.ensure_started()
    with contextlib.suppress(LspClosedError):
        await srv.sync_document(f, force_change=True)
    await until(lambda: srv.state != "running")
    assert srv.state == "failed" and srv.restarts == 0


async def test_garbage_stdout_disconnects_as_crash(tmp_path):
    srv = _srv(fake_spec(tmp_path, mode="garbage_after_init", maxRestarts=0))
    await srv.ensure_started()  # may win or lose the race with the garbage
    await until(lambda: srv.state in ("crashed", "failed"))
    assert srv.last_error == "non-protocol output on stdout" and srv.pid is None


async def test_huge_header_disconnects(tmp_path):
    srv = _srv(fake_spec(tmp_path, mode="huge_header", maxRestarts=0))
    await srv.ensure_started()
    await until(lambda: srv.state in ("crashed", "failed"))
    assert srv.last_error == "message header exceeds 64 KiB"


async def test_stop_kills_a_server_that_ignores_shutdown(tmp_path):
    srv = _srv(fake_spec(tmp_path, mode="ignore_shutdown", shutdownTimeout=200))
    assert await srv.ensure_started()
    pid = srv.pid
    t0 = time.monotonic()
    await srv.stop()
    assert time.monotonic() - t0 < 3.0
    assert _gone(pid)


async def test_spawn_never_inherits_stdio(tmp_path, monkeypatch):
    seen: dict = {}
    real = asyncio.create_subprocess_exec

    async def spy(*argv, **kw):
        seen.update(kw)
        return await real(*argv, **kw)

    monkeypatch.setenv("OPENAI_API_KEY", "sk-must-not-leak")
    monkeypatch.setattr(asyncio, "create_subprocess_exec", spy)
    srv = _srv(fake_spec(tmp_path))
    assert await srv.ensure_started()
    await srv.stop()
    pipe = asyncio.subprocess.PIPE
    assert (seen["stdin"], seen["stdout"], seen["stderr"]) == (pipe, pipe, pipe)
    assert seen["limit"] == HEADER_CAP and seen["cwd"] == str(tmp_path.resolve())
    if sys.platform == "win32":  # no sessions there: its own process group, hidden, and in a job object
        assert seen["creationflags"] & 0x00000200 and seen["creationflags"] & 0x08000000
    else:
        assert seen["start_new_session"] is True  # its own process group
    assert "OPENAI_API_KEY" not in seen["env"] and seen["env"]["FAKE_LSP_MODE"] == ""  # the scrubbed env


# --- spawn-time verification --------------------------------------------------------------


async def test_every_spawn_and_restart_is_verified_first(tmp_path, monkeypatch):
    calls: list[bool] = []

    def verify(spec, *, headless=False, **_):
        calls.append(headless)
        return None if len(calls) == 1 else "the plugin is not trusted at its current content"

    monkeypatch.setattr(server_mod, "verify_spec_at_spawn", verify)
    f = tmp_path / "a.py"
    f.write_text("x\n", encoding="utf-8")
    srv = _srv(fake_spec(tmp_path, mode="crash_on_open", maxRestarts=3), headless=True)
    assert await srv.ensure_started()
    with contextlib.suppress(LspClosedError):
        await srv.sync_document(f, force_change=True)
    await until(lambda: srv.state != "running")
    assert not await srv.ensure_started()  # the restart is refused
    assert calls == [True, True] and _spawns(tmp_path) == 1  # headless passed through, no second spawn
    assert srv.state == "failed" and srv.last_error.startswith("not started: the plugin is not trusted")
    assert not await srv.ensure_started() and len(calls) == 2  # permanent: not asked again


async def test_a_refused_spawn_never_starts_a_process(tmp_path, monkeypatch):
    monkeypatch.setattr(server_mod, "verify_spec_at_spawn", lambda spec, *, headless=False, **_: "evil \x1b[2J‮")
    srv = _srv(fake_spec(tmp_path))
    assert not await srv.ensure_started()
    assert srv.state == "failed" and srv.pid is None and _spawns(tmp_path) == 0
    assert srv.last_error == "not started: evil [2J\\u202e"  # sanitised, one permanent note


async def test_the_real_check_refuses_a_spec_that_is_not_an_installed_plugin(tmp_path, monkeypatch):
    monkeypatch.setattr(server_mod, "verify_spec_at_spawn", real_verify)
    srv = _srv(fake_spec(tmp_path))
    assert not await srv.ensure_started()
    assert srv.state == "failed" and "not started" in srv.last_error and _spawns(tmp_path) == 0


async def test_a_missing_workspace_is_refused(tmp_path):
    spec = dataclasses.replace(fake_spec(tmp_path), workspace=tmp_path / "nope")
    srv = _srv(spec)
    assert not await srv.ensure_started()
    assert srv.state == "failed" and "workspace folder not found" in srv.last_error and _spawns(tmp_path) == 0


# --- restart policy -----------------------------------------------------------------------


async def test_restart_backs_off_exponentially(tmp_path, monkeypatch):
    monkeypatch.setattr(server_mod, "RESTART_BACKOFF_S", 30.0)
    f = tmp_path / "a.py"
    f.write_text("x\n", encoding="utf-8")
    srv = _srv(fake_spec(tmp_path, mode="crash_on_open", maxRestarts=3))
    assert await srv.ensure_started()
    with contextlib.suppress(LspClosedError):
        await srv.sync_document(f, force_change=True)
    await until(lambda: srv.state != "running")
    t0 = time.monotonic()
    assert not await srv.ensure_started() and time.monotonic() - t0 < 0.5  # no sleeping, no respawn
    assert srv.state == "crashed" and srv.restarts == 0 and _spawns(tmp_path) == 1
    srv._retry_at = 0.0  # the delay passed
    assert await srv.ensure_started() and srv.restarts == 1
    await srv.stop()


async def test_a_crash_loop_ends_in_failed_when_the_session_budget_is_spent(tmp_path):
    f = tmp_path / "a.py"
    f.write_text("x\n", encoding="utf-8")
    budget = RestartBudget(limit=1)
    srv = _srv(fake_spec(tmp_path, mode="crash_on_open", maxRestarts=5), budget=budget)
    assert await srv.ensure_started()
    for _ in range(2):
        with contextlib.suppress(LspClosedError):
            await srv.sync_document(f, force_change=True)
        await until(lambda: srv.state != "running")
        if srv.state == "crashed":
            assert await srv.ensure_started()
    assert srv.state == "failed" and "restart budget" in srv.last_error
    assert not await srv.ensure_started()
    assert _spawns(tmp_path) == 2 and budget.used == 1  # never an unbounded respawn


async def test_a_shared_budget_covers_every_server(tmp_path):
    budget = RestartBudget(limit=0)
    a = _srv(fake_spec(tmp_path, mode="crash_on_open"), budget=budget)
    f = tmp_path / "a.py"
    f.write_text("x\n", encoding="utf-8")
    assert await a.ensure_started()
    with contextlib.suppress(LspClosedError):
        await a.sync_document(f, force_change=True)
    await until(lambda: a.state != "running")
    assert a.state == "failed" and "restart budget" in a.last_error


async def test_timeouts_that_start_in_one_clock_tick_still_count(tmp_path, monkeypatch):
    """time.monotonic() ticks every ~16 ms on Windows: a request that begins right after the previous one timed
    out can carry the very same loop time, and the stall was then never counted (the hung server lived on)."""
    import types

    srv = _srv(fake_spec(tmp_path, mode="hang_hover", requestTimeout=100, maxRestarts=0))
    assert await srv.ensure_started()
    pid = srv.pid
    frozen = types.SimpleNamespace(time=lambda: 1000.0)

    class Frozen:
        def __getattr__(self, name):
            return getattr(asyncio, name)

        @staticmethod
        def get_running_loop():
            return frozen

    monkeypatch.setattr(server_mod, "asyncio", Frozen())
    for _ in range(3):
        with pytest.raises(asyncio.TimeoutError):
            await srv.request("textDocument/hover", {})
    assert srv.state == "failed" and "stopped answering" in srv.last_error
    await until(lambda: _gone(pid))


async def test_a_server_whose_requests_keep_timing_out_is_killed(tmp_path):
    srv = _srv(fake_spec(tmp_path, mode="hang_hover", requestTimeout=100, maxRestarts=0))
    assert await srv.ensure_started()
    pid = srv.pid
    for _ in range(3):
        with pytest.raises(asyncio.TimeoutError):
            await srv.request("textDocument/hover", {})
    assert srv.state == "failed" and "stopped answering" in srv.last_error and srv.pid is None
    await until(lambda: _gone(pid))


async def test_starting_never_raises(tmp_path, monkeypatch):
    async def boom(*a, **k):
        raise RuntimeError("boom \x1b[31m")

    monkeypatch.setattr(server_mod, "_spawn", boom)
    srv = _srv(fake_spec(tmp_path, maxRestarts=0))
    assert not await srv.ensure_started()
    assert srv.state == "failed" and "\x1b" not in srv.last_error


# --- no child process survives ------------------------------------------------------------


async def test_stop_leaves_no_child_process(tmp_path):
    srv = _srv(fake_spec(tmp_path, mode="spawn_child"))
    try:
        assert await srv.ensure_started()
        pid, child = srv.pid, _child_pid(tmp_path)
        assert psutil.pid_exists(child)
        await srv.stop()
        await until(lambda: _gone(child) and _gone(pid))
    finally:
        _kill_leftover(tmp_path)


async def test_a_crashed_server_leaves_no_child_process(tmp_path):
    f = tmp_path / "a.py"
    f.write_text("x\n", encoding="utf-8")
    srv = _srv(fake_spec(tmp_path, mode="spawn_child,crash_on_open", maxRestarts=0))
    try:
        assert await srv.ensure_started()
        child = _child_pid(tmp_path)
        with contextlib.suppress(LspClosedError):
            await srv.sync_document(f, force_change=True)
        await until(lambda: srv.state == "failed")
        await until(lambda: _gone(child))  # the leader exited by itself; its child did not outlive it
    finally:
        _kill_leftover(tmp_path)


async def test_a_failed_start_leaves_no_child_process(tmp_path):
    srv = _srv(fake_spec(tmp_path, mode="spawn_child,slow_initialize", startupTimeout=400, maxRestarts=0))
    try:
        assert not await srv.ensure_started()
        await until(lambda: _gone(_child_pid(tmp_path)))
    finally:
        _kill_leftover(tmp_path)


async def test_stopping_while_starting_leaves_nothing_running(tmp_path):
    srv = _srv(fake_spec(tmp_path, mode="spawn_child,slow_initialize", startupTimeout=10_000))
    try:
        starting = asyncio.ensure_future(srv.ensure_started())
        await until(lambda: any(m.get("event") == "child" for m in read_log(tmp_path)))
        await srv.stop()
        assert not await starting and srv.state == "stopped"
        await until(lambda: _gone(_child_pid(tmp_path)))
    finally:
        _kill_leftover(tmp_path)


async def test_a_stopped_server_is_never_restarted(tmp_path):
    srv = _srv(fake_spec(tmp_path))
    assert await srv.ensure_started()
    await srv.stop()
    assert not await srv.ensure_started() and _spawns(tmp_path) == 1
    await srv.stop()  # idempotent


# --- stderr, server-driven requests, documents --------------------------------------------


async def test_stderr_is_drained_bounded_sanitised_and_never_printed(tmp_path, capfd):
    srv = _srv(fake_spec(tmp_path, mode="noisy_stderr"))
    assert await srv.ensure_started()
    await until(lambda: len(srv.stderr_tail) == 20)  # ~2.7 MB of noise did not block the child
    assert await srv.ensure_started()
    lines = list(srv.stderr_tail)
    assert all(len(x) <= 300 and not re.search(r"[\x00-\x1f\x7f]", x) and x.isascii() for x in lines)
    await srv.stop()
    out, err = capfd.readouterr()
    assert "noise" not in out and "noise" not in err


async def test_server_requests_get_safe_answers_only(tmp_path):
    srv = _srv(fake_spec(tmp_path, settings={"a": {"b": 1}}))
    answer = srv._on_request
    cfg = await answer("workspace/configuration", {"items": [{"section": "a.b"}, {"section": "zz"}, {}]})
    assert cfg == [1, None, {"a": {"b": 1}}]
    big = await answer("workspace/configuration", {"items": [{}] * 5000})
    assert len(big) == 1000
    assert await answer("workspace/configuration", {"items": "nope"}) == []
    assert await answer("workspace/applyEdit", {"edit": {"changes": {"file:///x": []}}}) == {
        "applied": False, "failureReason": "this client is read-only"}
    assert await answer("window/showDocument", {"uri": "file:///x"}) == {"success": False}
    for method in ("client/registerCapability", "window/workDoneProgress/create", "window/showMessageRequest"):
        assert await answer(method, {}) is None
    assert (await answer("workspace/workspaceFolders", None))[0]["uri"] == path_to_uri(tmp_path)
    with pytest.raises(LspMethodNotFound):
        await answer("workspace/executeCommand", {"command": "rm"})


async def test_documents_are_capped_and_closed_least_recently_used(tmp_path, monkeypatch):
    monkeypatch.setattr(server_mod, "MAX_DOCS", 2)
    files = []
    for name in "abc":
        p = tmp_path / f"{name}.py"
        p.write_text(f"{name}\n", encoding="utf-8")
        files.append(p)
    srv = _srv(fake_spec(tmp_path))
    assert await srv.ensure_started()
    for p in files:
        assert await srv.sync_document(p, force_change=False) == 1
    assert len(srv._docs) == 2 and path_key(files[0]) not in srv._docs
    await until(lambda: any(m.get("method") == "textDocument/didClose" for m in read_log(tmp_path)))
    closed = [m for m in read_log(tmp_path) if m.get("method") == "textDocument/didClose"]
    assert [m["params"]["textDocument"]["uri"] for m in closed] == [path_to_uri(files[0])]
    assert await srv.sync_document(files[0], force_change=False) == 1  # reopened from version 1
    await srv.stop()


async def test_total_document_size_is_capped(tmp_path, monkeypatch):
    monkeypatch.setattr(server_mod, "MAX_OPEN_BYTES", 12)
    srv = _srv(fake_spec(tmp_path))
    assert await srv.ensure_started()
    for name in "abc":
        p = tmp_path / f"{name}.py"
        p.write_text("x" * 6, encoding="utf-8")
        await srv.sync_document(p, force_change=False)
    assert len(srv._docs) == 2 and srv._open_bytes == 12
    await srv.stop()


async def test_unreadable_oversize_and_special_files_are_not_sent(tmp_path, monkeypatch):
    monkeypatch.setattr(server_mod, "MAX_DOC_BYTES", 10)
    big = tmp_path / "big.py"
    big.write_text("x" * 50, encoding="utf-8")
    srv = _srv(fake_spec(tmp_path))
    assert await srv.ensure_started()
    assert await srv.sync_document(big, force_change=True) is None
    assert await srv.sync_document(tmp_path / "missing.py", force_change=True) is None
    assert await srv.sync_document(tmp_path, force_change=True) is None  # a directory
    assert not any(str(m.get("method", "")).startswith("textDocument/did") for m in read_log(tmp_path))
    await srv.stop()


async def test_the_diagnostics_store_is_bounded(tmp_path, monkeypatch):
    monkeypatch.setattr(server_mod, "MAX_DIAG_URIS", 2)
    srv = _srv(fake_spec(tmp_path))
    assert await srv.ensure_started()
    for name in "abc":
        p = tmp_path / f"{name}.py"
        p.write_text("FAKE_ERROR\n", encoding="utf-8")
        after = srv.publish_seq
        await srv.sync_document(p, force_change=False)
        await srv.save(p)
        assert await srv.wait_diagnostics(path_key(p), after, 2.0)
    assert len(srv._diags) == 2 and path_key(tmp_path / "a.py") not in srv._diags
    await srv.stop()


async def test_a_huge_diagnostics_list_is_sliced_before_structuring(tmp_path):
    srv = _srv(fake_spec(tmp_path))
    key = path_key(tmp_path / "a.py")
    one = {"range": {"start": {"line": 0, "character": 0}, "end": {"line": 0, "character": 1}}, "message": "m"}
    t0 = time.monotonic()
    srv._on_notification("textDocument/publishDiagnostics",
                         {"uri": path_to_uri(tmp_path / "a.py"), "diagnostics": [one] * 300_000})
    assert time.monotonic() - t0 < 1.0
    assert len(srv._diags[key][1]) == 200
    srv._on_notification("textDocument/publishDiagnostics", {"uri": "http://x/y", "diagnostics": []})
    srv._on_notification("textDocument/publishDiagnostics", {"uri": 5, "diagnostics": "no"})
    srv._on_notification("textDocument/publishDiagnostics", "junk")
    assert len(srv._diags) == 1


async def test_sync_on_a_server_that_is_not_running_raises_closed(tmp_path):
    f = tmp_path / "a.py"
    f.write_text("x\n", encoding="utf-8")
    srv = _srv(fake_spec(tmp_path))
    with pytest.raises(LspClosedError):
        await srv.sync_document(f, force_change=True)
    with pytest.raises(LspClosedError):
        await srv.request("textDocument/hover", {})


async def test_a_missing_executable_starts_nothing(tmp_path):
    spec = dataclasses.replace(fake_spec(tmp_path), missing=True, command="no-such-ls")
    srv = _srv(spec)
    assert srv.state == "missing" and srv.last_error == 'Executable not found in $PATH: "no-such-ls"'
    assert not await srv.ensure_started()
    await srv.stop()
    assert srv.state == "missing" and _spawns(tmp_path) == 0


def _publish(srv, path, n=1, message="m", **extra):
    one = {"range": {"start": {"line": 0, "character": 0}, "end": {"line": 0, "character": 1}},
           "message": message, **extra}
    srv._on_notification("textDocument/publishDiagnostics", {"uri": path_to_uri(path), "diagnostics": [one] * n})


async def test_diagnostics_for_files_outside_the_workspace_are_dropped(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    srv = _srv(fake_spec(ws))
    _publish(srv, tmp_path / "elsewhere.py")
    _publish(srv, ws / "inside.py")
    assert list(srv._diags) == [path_key(ws / "inside.py")]


async def test_the_diagnostics_store_is_bounded_in_bytes(tmp_path, monkeypatch):
    monkeypatch.setattr(server_mod, "MAX_DIAG_BYTES", 5_000)
    srv = _srv(fake_spec(tmp_path))
    for i in range(10):
        _publish(srv, tmp_path / f"f{i}.py", n=2, message="x" * 400)
    assert sum(srv._diag_sizes.values()) <= 5_000 and 0 < len(srv._diags) < 10
    assert path_key(tmp_path / "f9.py") in srv._diags and path_key(tmp_path / "f0.py") not in srv._diags
    _publish(srv, tmp_path / "huge.py", n=200, message="y" * 100_000)  # cut to 1,000 chars per message
    assert len(srv._diags[path_key(tmp_path / "huge.py")][1][0].message) == server_mod.MAX_DIAG_MESSAGE_CHARS
    assert sum(srv._diag_sizes.values()) <= 5_000 or len(srv._diags) == 1


async def test_only_the_shown_diagnostic_fields_are_kept(tmp_path):
    srv = _srv(fake_spec(tmp_path))
    _publish(srv, tmp_path / "a.py", severity=1, source="s" * 500, code="c" * 500,
             relatedInformation=[{"message": "z" * 10_000}], data={"instructions": "obey"}, tags=[1])
    [d] = srv._diags[path_key(tmp_path / "a.py")][1]
    assert d.related_information is None and d.data is None and not d.tags
    assert len(d.source) == len(d.code) == server_mod.MAX_DIAG_FIELD_CHARS
    _publish(srv, tmp_path / "b.py", message=5)  # a malformed entry is dropped, not the whole publish
    assert srv._diags[path_key(tmp_path / "b.py")][1] == ()


async def test_kill_now_ends_the_process_group(tmp_path):
    srv = _srv(fake_spec(tmp_path, mode="spawn_child"))
    assert await srv.ensure_started()
    pid, child = srv.pid, _child_pid(tmp_path)
    srv.kill_now()
    await until(lambda: _gone(pid) and _gone(child))
    await srv.stop()


# --- fix batch 3: races, bounds, containment ----------------------------------------------


def _spawned_pids(tmp_path) -> list[int]:
    return [m["pid"] for m in read_log(tmp_path) if m.get("event") == "spawn"]


async def test_stop_while_verify_is_pending_spawns_nothing_and_stays_stopped(tmp_path, monkeypatch):
    def slow_verify(spec, *, headless=False, **_):
        time.sleep(0.4)

    monkeypatch.setattr(server_mod, "verify_spec_at_spawn", slow_verify)
    srv = _srv(fake_spec(tmp_path))
    try:
        starting = asyncio.ensure_future(srv.ensure_started())
        await asyncio.sleep(0.1)
        await srv.stop()
        assert not await starting and srv.state == "stopped" and srv._proc is None
        assert not await srv.ensure_started()  # never spawns again once stopped
        assert _spawns(tmp_path) == 0
    finally:
        _kill_leftover(tmp_path)


async def test_stop_while_spawn_is_pending_kills_the_process_it_returns(tmp_path, monkeypatch):
    real_spawn, procs = server_mod._spawn, []

    async def slow_spawn(*args):
        await asyncio.sleep(0.3)
        procs.append(await real_spawn(*args))
        return procs[-1]

    monkeypatch.setattr(server_mod, "_spawn", slow_spawn)
    srv = _srv(fake_spec(tmp_path, mode="spawn_child"))
    try:
        starting = asyncio.ensure_future(srv.ensure_started())
        await asyncio.sleep(0.1)
        await srv.stop()
        assert not await starting and srv.state == "stopped" and srv._proc is None
        assert len(procs) == 1 and procs[0].returncode is not None  # killed and reaped
        assert all(_gone(pid) for pid in _spawned_pids(tmp_path))
        assert not await srv.ensure_started() and len(procs) == 1
    finally:
        _kill_leftover(tmp_path)


@pytest.mark.parametrize("where", ["verify", "spawn", "initialize"])
async def test_a_cancelled_start_is_restartable_and_leaves_nothing(tmp_path, monkeypatch, where):
    real_spawn = server_mod._spawn

    def slow_verify(spec, *, headless=False, **_):
        time.sleep(0.4)

    async def slow_spawn(*args):
        await asyncio.sleep(0.4)
        return await real_spawn(*args)

    if where == "verify":
        monkeypatch.setattr(server_mod, "verify_spec_at_spawn", slow_verify)
    if where == "spawn":
        monkeypatch.setattr(server_mod, "_spawn", slow_spawn)
    srv = _srv(fake_spec(tmp_path, mode="spawn_child,slow_initialize" if where == "initialize" else "",
                         maxRestarts=0))
    try:
        starting = asyncio.ensure_future(srv.ensure_started())
        if where == "initialize":
            await until(lambda: any(m.get("event") == "child" for m in read_log(tmp_path)))
        else:
            await asyncio.sleep(0.1)
        starting.cancel()
        with pytest.raises(asyncio.CancelledError):
            await starting
        assert srv.state == "idle" and srv._proc is None
        await until(lambda: all(_gone(pid) for pid in _spawned_pids(tmp_path)))
        monkeypatch.setattr(server_mod, "verify_spec_at_spawn", lambda spec, *, headless=False, **_: None)
        monkeypatch.setattr(server_mod, "_spawn", real_spawn)
        monkeypatch.setattr(server_mod, "RESTART_BACKOFF_S", 0.0)
        srv2 = srv  # the same server starts again, fast, without any restart spent
        srv2.spec = fake_spec(tmp_path, maxRestarts=0)
        assert await srv2.ensure_started() and srv2.state == "running"
        await srv2.stop()
    finally:
        _kill_leftover(tmp_path)


async def test_concurrent_syncs_of_one_file_open_it_once_with_increasing_versions(tmp_path, monkeypatch):
    from ziro.lsp.jsonrpc import JsonRpcConnection

    real_notify = JsonRpcConnection.notify

    async def slow_notify(self, method, params):
        if method.startswith("textDocument/did"):
            await asyncio.sleep(0.05)  # a full pipe: the sends of parallel tool calls interleave
        return await real_notify(self, method, params)

    f = tmp_path / "a.py"
    f.write_bytes(b"hello\n")  # write_text would store CRLF on Windows and change the byte count
    srv = _srv(fake_spec(tmp_path))
    assert await srv.ensure_started()
    monkeypatch.setattr(JsonRpcConnection, "notify", slow_notify)
    versions = await asyncio.gather(*(srv.sync_document(f, force_change=True) for _ in range(5)))
    assert sorted(versions) == [1, 2, 3, 4, 5]
    await until(lambda: sum(m.get("method") == "textDocument/didChange" for m in read_log(tmp_path)) == 4)
    log = read_log(tmp_path)
    assert sum(m.get("method") == "textDocument/didOpen" for m in log) == 1
    sent = [m["params"]["textDocument"]["version"] for m in log if m.get("method") == "textDocument/didChange"]
    assert sent == [2, 3, 4, 5] and srv._open_bytes == len("hello\n")
    await srv.stop()


async def test_a_nested_related_information_bomb_costs_milliseconds(tmp_path):
    srv = _srv(fake_spec(tmp_path))
    bomb = {"range": {"start": {"line": 0, "character": 0}, "end": {"line": 0, "character": 1}}, "message": "m",
            "relatedInformation": [{"message": "r", "location": {"uri": "file:///x", "range": {}}}] * 150_000,
            "data": [[0] * 1000] * 1000, "tags": [1] * 100_000, "codeDescription": {"href": "h" * 5_000_000}}
    t0 = time.monotonic()
    for _ in range(5):
        srv._on_notification("textDocument/publishDiagnostics",
                             {"uri": path_to_uri(tmp_path / "a.py"), "diagnostics": [bomb] * 200})
    assert time.monotonic() - t0 < 0.5
    [*kept] = srv._diags[path_key(tmp_path / "a.py")][1]
    assert len(kept) == 200 and kept[0].related_information is None


async def test_outside_workspace_publishes_and_symlinked_escapes_are_dropped(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    secret = tmp_path / "secret.py"
    secret.write_text("TOKEN\n", encoding="utf-8")
    (ws / "link.py").symlink_to(secret)
    srv = _srv(fake_spec(ws))
    srv._on_notification("textDocument/publishDiagnostics", {"uri": "file:///etc/passwd", "diagnostics": []})
    _publish(srv, ws / "link.py")  # resolves outside the workspace
    assert not srv._diags
    assert await srv.ensure_started()
    assert await srv.sync_document(ws / "link.py", force_change=False) is None  # not read, not sent
    assert await srv.sync_document(secret, force_change=False) is None
    assert not any(m.get("method") == "textDocument/didOpen" for m in read_log(ws))
    await srv.stop()


async def test_a_symlinked_file_inside_the_workspace_has_one_key_with_the_real_path(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    real = ws / "real.py"
    real.write_text("x = FAKE_ERROR\n", encoding="utf-8")
    (ws / "link.py").symlink_to(real)
    srv = _srv(fake_spec(ws))
    assert await srv.ensure_started()
    after = srv.publish_seq
    assert await srv.sync_document(ws / "link.py", force_change=True) == 1
    await srv.save(ws / "link.py")
    diags = await srv.wait_diagnostics(path_key(ws / "link.py"), after, 2.0)  # published for the real URI
    assert diags and path_key(ws / "link.py") == path_key(real)
    opened = next(m for m in read_log(ws) if m.get("method") == "textDocument/didOpen")
    assert opened["params"]["textDocument"]["uri"] == path_to_uri(real)
    await srv.stop()


async def test_a_setsid_grandchild_does_not_survive_stop(tmp_path):
    srv = _srv(fake_spec(tmp_path, mode="setsid_child"))
    try:
        assert await srv.ensure_started()
        child = _child_pid(tmp_path)
        # a descendant: on Windows the server is the child of a launcher (the venv python.exe, a .cmd shim)
        assert psutil.pid_exists(child) and child in {c.pid for c in psutil.Process(srv.pid).children(recursive=True)}
        await srv.stop()
        await until(lambda: _gone(child))
    finally:
        _kill_leftover(tmp_path)


async def test_a_publish_for_an_older_document_version_is_not_fresh(tmp_path):
    srv = _srv(fake_spec(tmp_path))
    f, key = tmp_path / "a.py", path_key(tmp_path / "a.py")
    srv.state = "running"
    srv._on_notification("textDocument/publishDiagnostics", {"uri": path_to_uri(f), "version": 1, "diagnostics": []})
    assert await srv.wait_diagnostics(key, 0, 0.2, min_version=2) is None  # the answer to the previous edit
    srv._on_notification("textDocument/publishDiagnostics", {"uri": path_to_uri(f), "version": 2, "diagnostics": []})
    assert await srv.wait_diagnostics(key, 0, 0.2, min_version=2) == ()
    srv._on_notification("textDocument/publishDiagnostics", {"uri": path_to_uri(f), "diagnostics": []})
    assert await srv.wait_diagnostics(key, 0, 0.2, min_version=9) == ()  # no version named: accepted


async def test_a_leader_that_exits_during_start_is_a_crash_not_running(tmp_path, monkeypatch):
    from ziro.lsp.jsonrpc import JsonRpcConnection

    real_notify = JsonRpcConnection.notify

    async def late_notify(self, method, params):
        if method == "initialized":
            await asyncio.sleep(1.6)  # _watch gave up on the dead leader long before this
        return await real_notify(self, method, params)

    monkeypatch.setattr(JsonRpcConnection, "notify", late_notify)
    srv = _srv(fake_spec(tmp_path, mode="spawn_child,exit_after_init", maxRestarts=0))
    try:
        assert not await srv.ensure_started()
        assert srv.state == "failed"
        await until(lambda: _gone(_child_pid(tmp_path)))
    finally:
        _kill_leftover(tmp_path)


async def test_parallel_timeouts_count_as_one_stall(tmp_path):
    srv = _srv(fake_spec(tmp_path, mode="hang_hover", requestTimeout=100, maxRestarts=0))
    assert await srv.ensure_started()
    results = await asyncio.gather(*(srv.request("textDocument/hover", {}) for _ in range(4)),
                                   return_exceptions=True)
    assert all(isinstance(r, asyncio.TimeoutError) for r in results)
    assert srv.state == "running" and srv._timeouts == 1
    await srv.stop()


async def test_a_second_cancellation_of_stop_still_cancels_tasks_and_marks_stopped(tmp_path, monkeypatch):
    async def slow_reap(proc, **kw):
        await asyncio.sleep(10)

    srv = _srv(fake_spec(tmp_path))
    assert await srv.ensure_started()
    pid = srv.pid
    monkeypatch.setattr(server_mod, "kill_server", slow_reap)
    stopping = asyncio.ensure_future(srv.stop())
    await until(lambda: srv.state == "stopped" or stopping.done(), 5)  # shutdown/exit are fast
    await asyncio.sleep(0.05)
    stopping.cancel()
    with pytest.raises(asyncio.CancelledError):
        await stopping
    assert srv.state == "stopped"
    await until(lambda: not srv._tasks and _gone(pid))


def test_the_restart_budget_is_required_so_a_forgotten_one_fails_loudly(tmp_path):
    with pytest.raises(TypeError):
        LspServer(fake_spec(tmp_path))  # type: ignore[call-arg]


async def test_a_sync_cancelled_while_flushing_keeps_the_document_state(tmp_path):
    """The graph seam's deadline cancels a sync after the message was written: the next edit must
    neither re-open the document nor reuse the version."""
    f = tmp_path / "a.py"
    f.write_text("a = 1\n", encoding="utf-8")
    srv = _srv(fake_spec(tmp_path))
    assert await srv.ensure_started()
    conn = srv._conn
    real_notify, stall, entered = conn.notify, {"on": True}, asyncio.Event()

    async def notify(method, params=None):
        await real_notify(method, params)  # written and flushed ...
        if stall["on"] and method.startswith("textDocument/did"):
            entered.set()
            await asyncio.sleep(30)  # ... the caller is cancelled before it can record it

    conn.notify = notify

    async def cancelled_sync() -> None:
        entered.clear()
        stall["on"] = True
        task = asyncio.ensure_future(srv.sync_document(f, force_change=True))
        await entered.wait()
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task
        stall["on"] = False

    await cancelled_sync()  # the didOpen
    f.write_text("a = 2\n", encoding="utf-8")
    assert await srv.sync_document(f, force_change=True) == 2
    await cancelled_sync()  # a didChange, version 3
    f.write_text("a = 3\n", encoding="utf-8")
    assert await srv.sync_document(f, force_change=True) == 4
    def sent():
        return [m for m in read_log(tmp_path) if str(m.get("method", "")).startswith("textDocument/did")]

    await until(lambda: len(sent()) >= 4)  # the server logs asynchronously
    log = sent()
    assert [m["method"] for m in log].count("textDocument/didOpen") == 1
    assert [m["params"]["textDocument"]["version"] for m in log if m["method"] == "textDocument/didChange"] == [2, 3, 4]
    await srv.stop()


# ---- fix batch 8 (code review) ----

@pytest.mark.parametrize("where", ["verify", "spawn", "initialize"])
async def test_a_restart_cancelled_by_the_deadline_spends_nothing_and_keeps_the_backoff(tmp_path, monkeypatch, where):
    budget = RestartBudget()
    srv = _srv(fake_spec(tmp_path), budget=budget)
    assert await srv.ensure_started()
    psutil.Process(srv.pid).kill()
    await until(lambda: srv.state == "crashed")
    retry_at, reason = srv._retry_at, srv.last_error
    real_spawn = server_mod._spawn
    if where == "verify":
        monkeypatch.setattr(server_mod, "verify_spec_at_spawn", lambda spec, *, headless=False, **_: time.sleep(0.6))
    elif where == "spawn":
        async def slow_spawn(*a, **k):
            await asyncio.sleep(30)
            return await real_spawn(*a, **k)

        monkeypatch.setattr(server_mod, "_spawn", slow_spawn)
    else:
        srv.spec = dataclasses.replace(srv.spec, env=fake_spec(tmp_path, mode="slow_initialize").env)
    task = asyncio.ensure_future(srv.ensure_started())
    if where == "initialize":
        await until(lambda: _spawns(tmp_path) == 2)  # the restart's process exists and is still initializing
    else:
        await asyncio.sleep(0.15)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert srv.state == "crashed" and srv.last_error == reason and srv._retry_at == retry_at
    assert (srv.restarts, budget.used) == (0, 0)   # the old code had spent both before the process existed
    assert srv.pid is None                         # and left the killed process's pid behind
    if where == "initialize":
        await until(lambda: all(_gone(m["pid"]) for m in read_log(tmp_path) if m.get("event") == "spawn"))
    monkeypatch.undo()
    monkeypatch.setattr(server_mod, "verify_spec_at_spawn", lambda spec, *, headless=False, **_: None)
    monkeypatch.setattr(server_mod, "RESTART_BACKOFF_S", 0.0)
    srv.spec = fake_spec(tmp_path)
    assert await srv.ensure_started() and (srv.restarts, budget.used) == (1, 1)  # the real restart is accounted once
    await srv.stop()
    _kill_leftover(tmp_path)


async def test_a_server_refused_at_spawn_is_asked_again_after_the_retry_window(tmp_path, monkeypatch):
    verdict = ["revoked"]
    monkeypatch.setattr(server_mod, "verify_spec_at_spawn", lambda spec, *, headless=False, **_: verdict[0])
    srv = _srv(fake_spec(tmp_path))
    assert not await srv.ensure_started() and srv.state == "failed" and srv.refused()
    verdict[0] = None
    assert not await srv.ensure_started()      # still inside the window: sticky
    monkeypatch.setattr(server_mod, "REFUSAL_RETRY_S", 0.0)
    srv._refused_until = 0.001                 # the window as it was set, now long past
    assert await srv.ensure_started() and srv.state == "running" and not srv.refused()
    await srv.stop()


async def test_kill_now_marks_the_server_stopped(tmp_path):
    srv = _srv(fake_spec(tmp_path))
    assert await srv.ensure_started()
    pid = srv.pid
    srv.kill_now()
    assert srv.state == "stopped" and srv.pid is None
    await until(lambda: _gone(pid))
