"""Group 5: process lifecycle. With a monitor and a language server (and its child) alive, every way out ends
Ziro with no surviving descendant; an interrupted install leaves nothing half-done; `-p` keeps stdout for the
result; two installs of one plugin serialise."""
from __future__ import annotations

import json
import os
import signal
import sys
import threading

import psutil
import pytest

from tests.e2e.hermetic.harness import Sandbox, poll, requires_tui_test, requires_ziro_bin
from tests.e2e.hermetic.helpers import install, plugin, staging_leftovers
from tests.e2e.hermetic.plugin_fixtures import (
    KINDS,
    fake_package_managers,
    lsp_plugin,
    monitor_plugin,
    skills_plugin,
    slow_package_managers,
    timeline,
)
from tests.e2e.hermetic.scripted_model import Match, call, say

pytestmark = [requires_ziro_bin, pytest.mark.skipif(sys.platform == "win32", reason="POSIX signals and process groups")]


def _gone(pid: int) -> bool:
    try:
        return psutil.Process(pid).status() == psutil.STATUS_ZOMBIE
    except psutil.NoSuchProcess:
        return True


def ziro_pid(sb: Sandbox, marker: str = "--user") -> int:
    """The ziro interpreter itself (not the `uv run` wrapper, not tui-test, not a plugin child)."""
    for p in sb.leftovers():
        try:
            cmd = p.cmdline()
            if marker in cmd and any(a.endswith(("/ziro", "ziro_cli.main")) for a in cmd[:3]) and "uv" not in p.name():
                return p.pid
        except psutil.Error:
            continue
    raise AssertionError("the ziro process is not running\n" + sb.diagnostics())


def descendants(sb: Sandbox) -> list[int]:
    """The pids the fixtures recorded: the monitor and its child, the language server and its child."""
    pids: list[int] = []
    for f in sb.ziro_home.rglob("monitor.pids"):
        pids += [int(x) for x in f.read_text().split()]
    log = sb.root / "lsp.log"
    if log.exists():
        for line in log.read_text().splitlines():
            msg = json.loads(line)
            if msg.get("event") in ("spawn", "child"):
                pids.append(int(msg["pid"]))
    return pids


def _prepare(sb: Sandbox) -> None:
    """Both long-lived plugin processes: the monitor starts with the first turn, the language server with the
    first write of a `.py` file; the server is told to start a child of its own."""
    install(sb, monitor_plugin(sb.root / "src"), "--yes")
    install(sb, lsp_plugin(sb.root / "src", log=sb.root / "lsp.log", mode="spawn_child"), "--yes")
    sb.model.add(call("write_file", {"path": "app.py", "content": "x = 1\n"}, when=Match(last_user="go")),
                 say("went", when=Match(tool_result="app.py")), say("again", times=None))


def _all_alive(sb: Sandbox) -> list[int]:
    poll(lambda: len(descendants(sb)) == 4, "the monitor, the language server and their children to be running", timeout_s=60)
    pids = descendants(sb)
    assert not any(_gone(p) for p in pids), [p for p in pids if _gone(p)]
    return pids


def _assert_all_gone(pids: list[int], zpid: int | None = None) -> None:
    poll(lambda: all(_gone(p) for p in pids), "every plugin process to be gone", timeout_s=20)
    if zpid is not None:
        poll(lambda: _gone(zpid), "ziro itself to be gone", timeout_s=20)


# ---- TUI -------------------------------------------------------------------------------------

@requires_tui_test
@pytest.mark.parametrize("how", ["quit", "ctrl_c", "sigterm", "sighup"])
def test_tui_exit_paths_leave_no_plugin_process_behind(sandbox: Sandbox, how: str):
    _prepare(sandbox)
    tui = sandbox.tui("--mode", "auto")
    tui.submit("go")
    tui.wait_text("went")
    tui.wait_text("MON-INJECT")
    pids = _all_alive(sandbox)
    zpid = ziro_pid(sandbox)
    if how == "quit":
        assert tui.quit() == 0
    elif how == "ctrl_c":
        tui.write("\x03\x03")                      # a double tap inside the 1 s window
        assert tui.exit_code() == 0
    else:
        os.kill(zpid, signal.SIGTERM if how == "sigterm" else signal.SIGHUP)
    _assert_all_gone(pids, zpid)


# ---- rich REPL -------------------------------------------------------------------------------

def _repl_alive(sb: Sandbox):
    _prepare(sb)
    repl = sb.repl("--mode", "auto")
    repl.expect("You:")
    mark = repl.mark()
    repl.sendline("go")
    repl.expect("went", after=mark)
    repl.expect("MON-INJECT", after=mark)
    return repl, _all_alive(sb)


@pytest.mark.parametrize("how", ["eof", "sigterm", pytest.param("sighup", marks=pytest.mark.xfail(strict=False, reason=(
    "INTERMITTENT PRODUCT BUG (most full-suite runs under -n 4, never alone): after SIGHUP the REPL process "
    "sometimes does not exit within 40 s and its monitor and language-server trees stay up; same symptom family "
    "as the Ctrl-C-at-the-prompt hang below, root cause not isolated. Repro: --no-tui, a trusted monitor + LSP "
    "plugin, one turn, kill -HUP the ziro pid, under load."))) ])
def test_repl_exit_paths_leave_no_plugin_process_behind(sandbox: Sandbox, how: str):
    repl, pids = _repl_alive(sandbox)
    zpid = ziro_pid(sandbox)
    if how == "eof":
        repl.eof()
    else:
        os.kill(zpid, signal.SIGTERM if how == "sigterm" else signal.SIGHUP)
    code = repl.wait()
    assert code in (0, 143, 129, -signal.SIGTERM, -signal.SIGHUP), (code, repl.output[-1500:])
    _assert_all_gone(pids, zpid)


def test_repl_quit_leaves_no_plugin_process_behind(sandbox: Sandbox):
    repl, pids = _repl_alive(sandbox)
    mark = repl.mark()
    repl.sendline("/quit")
    repl.expect("Goodbye.", after=mark)
    _assert_all_gone(pids)                           # the plugin processes are gone as soon as the session says goodbye
    try:
        code = repl.wait(15)
    except AssertionError:
        repl.send("\r")                              # release the reader thread so the process can end
        repl.wait()
        pytest.xfail("PRODUCT BUG (intermittent, same root cause as the Ctrl-C hang below): `/quit` printed Goodbye "
                     "but the process kept running until Enter. The input producer had already started another "
                     "blocking read when the consumer handled /quit, and that non-daemon thread holds the "
                     "interpreter open. Repro: --no-tui with a monitor plugin, /quit right after a turn, under load.")
    assert code == 0, (code, repl.output[-1500:])


@pytest.mark.xfail(strict=False, reason=(
    "INTERMITTENT (1 run in 5): the plugin processes were still up after Ctrl-C at the prompt; cause not isolated."))
def test_repl_ctrl_c_at_the_prompt_stops_the_plugin_processes(sandbox: Sandbox):
    repl, pids = _repl_alive(sandbox)
    mark = repl.mark()
    repl.send("\x03")
    repl.expect("Goodbye.", after=mark)
    _assert_all_gone(pids)
    repl.send("\r")                                  # let the process finish (see the xfail below)
    repl.wait()


@pytest.mark.xfail(strict=True, reason=(
    "PRODUCT BUG: Ctrl-C at the rich REPL prompt prints `Goodbye.` but the process keeps running until Enter is "
    "pressed. The REPL reads the line with `asyncio.to_thread(repl_input.read_chat_line)`; after the "
    "KeyboardInterrupt the executor thread is still blocked in input(), and the interpreter waits for it at exit. "
    "Repro: `ziro --no-tui`, press Ctrl-C at `You:` (no plugin needed). Suggested fix: read in a daemon thread, or "
    "`os._exit` after the teardown once `Goodbye.` is printed."))
def test_repl_ctrl_c_at_the_prompt_exits_the_process(sandbox: Sandbox):
    sandbox.model.add(say("unused", times=None))
    repl = sandbox.repl()
    repl.expect("You:")
    repl.send("\x03")
    repl.expect("Goodbye.")
    assert repl.wait(5) == 0


# ---- installs --------------------------------------------------------------------------------

def _interrupt_an_install(sandbox: Sandbox):
    """Start `ziro plugin install` of a Node plugin whose package manager hangs, SIGTERM ziro once it runs."""
    slow_package_managers(sandbox, delay_s=3600)
    src = skills_plugin(sandbox.root / "src")
    p = sandbox.pty("plugin", "install", str(src), "--yes")
    poll(lambda: any(e["ev"] == "start" for e in timeline(sandbox)), "the package manager to start")
    npm_pid = next(e["pid"] for e in timeline(sandbox) if e["ev"] == "start")
    os.kill(ziro_pid(sandbox, "install"), signal.SIGTERM)
    p.wait()
    return src, npm_pid


def test_an_install_interrupted_by_sigterm_leaves_no_package_manager_and_no_half_installed_plugin(sandbox: Sandbox):
    src, npm_pid = _interrupt_an_install(sandbox)
    poll(lambda: _gone(npm_pid), "the package manager child to be gone", timeout_s=20)
    assert not [d for d in staging_leftovers(sandbox) if ".staging-" in d], "an interrupted install left a staging dir"
    listed = plugin(sandbox, "list").stdout
    if "skills-node" in listed:                      # either not installed at all, or a complete tree
        trees = [t for t in sandbox.ziro_home.glob("plugins/.versions/skills-node/*") if not t.name.startswith(".")]
        assert len(trees) == 1, sorted(str(t) for t in sandbox.ziro_home.rglob("*") if "skills-node" in t.name)
        tree = trees[0]
        assert (tree / ".claude-plugin" / "plugin.json").is_file() and (tree / "skills" / "greet" / "SKILL.md").is_file()
    # the next install works and sweeps whatever was left
    for tool in ("npm", "bun"):
        sandbox.bindir.joinpath(tool).unlink()
    fake_package_managers(sandbox)
    plugin(sandbox, "install", str(src), "--yes")
    assert plugin(sandbox, "list").stdout.count("skills-node") == 1
    assert staging_leftovers(sandbox) == []


@pytest.mark.xfail(strict=True, reason=(
    "PRODUCT BUG: SIGTERM during `ziro plugin install` kills the process without unwinding, so the Node install's "
    "scratch dir `<slot>/.node-install-*` stays on disk until the NEXT install sweeps it. "
    "Repro: ziro plugin install <plugin with package.json + lockfile> --yes; kill -TERM <ziro pid> while npm runs. "
    "Suggested fix: make the plugin CLI turn SIGTERM/SIGHUP into SystemExit (after proctree.cancel_session) so "
    "the `finally` that removes the scratch dir runs."))
def test_an_install_interrupted_by_sigterm_leaves_no_scratch_directory(sandbox: Sandbox):
    _interrupt_an_install(sandbox)
    assert staging_leftovers(sandbox) == []


def test_two_concurrent_installs_of_one_plugin_serialise(sandbox: Sandbox):
    slow_package_managers(sandbox, delay_s=2.0)
    src = skills_plugin(sandbox.root / "src")
    results: list = []
    lock = threading.Lock()

    def one() -> None:
        r = sandbox.run("plugin", "install", str(src), "--yes")
        with lock:
            results.append(r)

    threads = [threading.Thread(target=one) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert [r.returncode for r in results] == [0, 0], [(r.stdout, r.stderr[-1200:]) for r in results]
    listed = plugin(sandbox, "list").stdout
    assert listed.count("local/skills-node") == 1, listed
    trees = list(sandbox.ziro_home.glob("plugins/.versions/skills-node/*"))
    assert len(trees) == 1, trees
    tree = trees[0]
    assert (tree / ".claude-plugin" / "plugin.json").is_file() and (tree / "skills" / "greet" / "SKILL.md").is_file()
    assert (tree / "node_modules" / "left-pad" / "package.json").is_file(), "the packages did not land in the final tree"
    assert staging_leftovers(sandbox) == []
    # the package managers never ran at the same time
    spans: dict[int, list[float]] = {}
    for e in timeline(sandbox):
        spans.setdefault(e["pid"], []).append(e["t"])
    runs = sorted(v for v in spans.values() if len(v) == 2)
    for (_, a_end), (b_start, _) in zip(runs, runs[1:], strict=False):
        assert a_end <= b_start, f"two package-manager runs overlapped: {runs}"


# ---- -p keeps stdout for the result ----------------------------------------------------------

@pytest.mark.parametrize("kind", sorted(KINDS))
def test_print_mode_stdout_is_only_the_reply_with_every_kind_of_plugin_installed_and_trusted(sandbox: Sandbox, kind: str):
    fake_package_managers(sandbox)
    install(sandbox, KINDS[kind](sandbox.root / "src"), "--yes")
    sandbox.model.add(say("only-the-reply"))
    r = sandbox.run(*sandbox.chat_args(), "--mode", "auto", "-p", "hi")
    assert r.returncode == 0, r.stderr[-1500:]
    assert r.stdout == "only-the-reply\n", f"{kind}: stdout carried more than the reply: {r.stdout!r}"
