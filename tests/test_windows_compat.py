"""Windows-only breakage, simulated on any OS where the platform is injectable.

Each test names the failure it pins. Most of these were found by running the plugin stack on Windows
for the first time (it had only ever run on Linux); the ones that need a real Windows are skipped
elsewhere and say so."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys

import pytest

from ziro.tools.shell import bash_arg


# --- a quoted one-word command reached Git Bash as an unbalanced quote -------------------------------------


@pytest.mark.parametrize("command", [
    '"${CLAUDE_PLUGIN_ROOT}/hooks/run.sh"',
    '"C:/tools/x.exe"',
    'x="y"',
    "*.py",  # MSYS expands a bare glob itself when the parent is not an MSYS process
    "ls",
])
def test_bash_arg_makes_a_quote_without_whitespace_survive_list2cmdline_on_windows(command):
    """``list2cmdline`` wraps an argument only when it holds a space or a tab, and escapes a bare ``"`` as
    ``\\"``; MSYS bash reads that as an unbalanced quote. A trailing space forces the wrap."""
    arg = bash_arg(command, windows=True)
    assert arg == command + " "
    line = subprocess.list2cmdline(["bash", "-c", arg])
    assert line.startswith('bash -c "')  # the whole argument is inside one pair of quotes


@pytest.mark.parametrize("command", ['echo "a b"', 'printf "%s"\t1', "", "echo hi"])
def test_bash_arg_leaves_everything_else_alone(command):
    assert bash_arg(command, windows=True) == command


def test_bash_arg_is_a_no_op_off_windows():
    assert bash_arg('"x"', windows=False) == '"x"'


def test_plugin_hook_commands_go_through_bash_arg(monkeypatch):
    """The places that put a hook command string after ``bash -c`` must all use it."""
    from ziro.hooks import callables, cc
    from ziro.hooks.models import HookEvent, HookSpec

    monkeypatch.setattr(cc, "bash_prefix", lambda: ["bash", "-c"])
    monkeypatch.setattr(callables, "bash_prefix", lambda: ["bash", "-c"])
    monkeypatch.setattr("ziro.tools.shell.bash_arg", lambda c, **_: c + "<wrapped>")

    spec = HookSpec(name="p:x:0", event=HookEvent.session_start, plugin_id="cc/p", use_bash=True)
    assert callables._shell_argv(spec, '"x"') == ["bash", "-c", '"x"<wrapped>']

    handler = cc.cc_handler("SessionStart", {"type": "command", "command": '"x"'}, plugin_root="/p")
    cc_spec = HookSpec(name="p:SessionStart:0", event=HookEvent.session_start, plugin_id="cc/p", cc=handler)
    assert cc._command_argv(cc_spec, None, handler) == ["bash", "-c", '"x"<wrapped>']


@pytest.mark.skipif(sys.platform != "win32" or shutil.which("bash") is None, reason="needs Git Bash on Windows")
def test_a_quoted_one_word_command_runs_through_the_real_bash():
    from ziro.hooks.cc import bash_prefix

    done = subprocess.run([*bash_prefix(), bash_arg('"true"')], capture_output=True, text=True, timeout=30)
    assert done.returncode == 0, done.stderr


# --- names Windows cannot use as a folder ----------------------------------------------------------------


@pytest.mark.parametrize("name", ["con", "NUL", "aux", "com1", "LPT9", "nul.txt", "foo.", "foo ", "con."])
def test_windows_device_and_trailing_dot_names_are_not_names_for_something_new(name):
    from ziro.plugins.installer import _slot_error, segment_error

    assert segment_error(name, new=True) and (name.endswith(" ") or _slot_error(name, new=True))


@pytest.mark.parametrize("name", ["console", "common", "my-plugin", "a.b", "com10", "comma", "lpt"])
def test_ordinary_names_stay_installable(name):
    from ziro.plugins.installer import _slot_error, segment_error

    assert not segment_error(name, new=True) and not _slot_error(name, new=True)


@pytest.mark.parametrize("name", ["aux", "nul", "com1", "foo."])
def test_a_name_that_is_already_recorded_keeps_working_under_it(name, tmp_path):
    """The rule is for what is added now. An existing install, marketplace or data folder with such a name
    (valid on Linux) is still removed, looked up under its own key, listed and found."""
    from ziro.plugins import installer
    from ziro.plugins.marketplace import _record_key
    from ziro.plugins.vars import sanitize_plugin_id

    root = tmp_path / "plugins"
    tree = root / name
    tree.mkdir(parents=True)
    if not any(root.iterdir()):  # Windows: mkdir "nul" is a no-op on the device, exists() is true forever
        pytest.skip("the file system cannot hold a folder with this name")
    assert not installer.segment_error(name) and not installer._slot_error(name)
    assert installer._install_path_allowed(tree, root)
    installer._rmtree_install(tree, root=root)
    assert not tree.exists()
    assert _record_key(name) == name
    assert not sanitize_plugin_id(name).startswith("_")


# --- the marketplace policy compared a Windows directory source with the wrong spelling ------------------
# Ziro stores a directory source with as_posix() ("C:/Users/x/market") while an admin types the policy entry
# with backslashes: the block never matched and the marketplace was admitted.

_SRC = {"source": "directory", "path": "C:/Users/x/Market"}


@pytest.mark.parametrize("entry_path", [
    r"C:\Users\x\Market", r"c:\users\X\market" + "\\", "C:/Users/x/Market/", "\\\\?\\C:\\Users\\x\\Market",
])
def test_a_blocklisted_windows_directory_matches_whatever_spelling_the_admin_typed(entry_path):
    from ziro.plugins.cc_settings import _matches

    assert _matches({"source": "directory", "path": entry_path}, _SRC, blocklist=True)


def test_a_different_windows_directory_is_not_blocked():
    from ziro.plugins.cc_settings import _matches

    assert not _matches({"source": "directory", "path": r"C:\Users\x\Other"}, _SRC, blocklist=True)


def test_an_allowlisted_windows_directory_matches_either_spelling():
    from ziro.plugins.cc_settings import _matches

    assert _matches({"source": "directory", "path": r"C:\Users\x\Market"}, _SRC, blocklist=False)


@pytest.mark.parametrize("pattern", [r"^C:\\Users\\x\\", r"^C:/Users/x/", r"(?i)^c:[\\/]users"])
def test_a_path_pattern_sees_both_spellings_of_a_windows_path(pattern):
    from ziro.plugins.cc_settings import _matches

    assert _matches({"source": "pathPattern", "pathPattern": pattern}, _SRC, blocklist=True)


def test_posix_paths_are_still_case_sensitive():
    from ziro.plugins.cc_settings import _matches

    src = {"source": "directory", "path": "/home/x/Market"}
    assert not _matches({"source": "directory", "path": "/home/x/market"}, src, blocklist=True)


# --- a command string is split by the platform's rules ----------------------------------------------------
# shlex.split ate the backslashes of C:\tools\x.exe, and posix=False kept the quote characters in the tokens:
# a quoted headersHelper / hook / marketplace command failed to start with [WinError 2].


@pytest.mark.parametrize("command,expected", [
    (r'"C:\Program Files\Python\python.exe" "C:\work dir\helper.py"', [r"C:\Program Files\Python\python.exe", r"C:\work dir\helper.py"]),
    (r"C:\tools\gen.exe --out C:\build\x", [r"C:\tools\gen.exe", "--out", r"C:\build\x"]),
    (r'tool --name="a b" plain', ["tool", "--name=a b", "plain"]),
    (r'tool "a\"b" c', ["tool", 'a"b', "c"]),
    (r'tool "dir\\" next', ["tool", "dir" + "\\", "next"]),
    ('tool ""  x', ["tool", "", "x"]),
    ("a\tb   c", ["a", "b", "c"]),
    ("", []),
])
def test_split_command_follows_the_windows_command_line_rules(command, expected):
    from ziro.core.cmdline import split_command

    assert split_command(command, windows=True) == expected


def test_split_command_rejects_an_unclosed_quote_on_windows():
    from ziro.core.cmdline import split_command

    with pytest.raises(ValueError):
        split_command('tool "unclosed', windows=True)


def test_split_command_is_shlex_off_windows():
    from ziro.core.cmdline import split_command

    assert split_command("sh -c 'echo a b'", windows=False) == ["sh", "-c", "echo a b"]


def test_a_quoted_windows_helper_command_round_trips_through_createprocess_quoting():
    """What the splitter returns, ``list2cmdline`` turns back into an equivalent command line."""
    from ziro.core.cmdline import split_windows

    argv = split_windows(r'"C:\Program Files\x.exe" "a b" c')
    assert split_windows(subprocess.list2cmdline(argv)) == argv


# --- a child created while taskkill /T walked its snapshot of the tree survived ---------------------------


@pytest.mark.skipif(sys.platform != "win32", reason="Windows keeps an orphan's parent id")
def test_sweep_orphans_kills_a_child_whose_parent_is_already_gone():
    import psutil

    from ziro.core import proctree

    code = (
        "import subprocess, sys; "
        "d = subprocess.DEVNULL; "
        "c = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'], stdin=d, stdout=d, stderr=d); "
        "print(c.pid, flush=True)"
    )
    parent = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=30)
    child = int(parent.stdout.strip())
    try:
        assert psutil.pid_exists(child)  # the parent exited, the child lives on
        me = psutil.Process().pid
        # the dead parent is not in the snapshot taskkill took; the sweep finds the child by its parent id
        ppid = psutil.Process(child).ppid()
        assert ppid != me
        proctree.sweep_orphans({ppid: 0.0})
        for _ in range(50):
            if not psutil.pid_exists(child):
                break
            import time

            time.sleep(0.1)
        assert not psutil.pid_exists(child)
    finally:
        try:
            psutil.Process(child).kill()
        except psutil.Error:
            pass


def test_tree_pids_of_a_missing_process_is_empty():
    from ziro.core import proctree

    assert proctree.tree_pids(2**22 + 12345) == {}


def test_tree_pids_records_the_create_time_of_the_process_and_its_children():
    import os

    from ziro.core import proctree

    tree = proctree.tree_pids(os.getpid())
    assert os.getpid() in tree and all(t > 0 for t in tree.values())


@pytest.mark.skipif(sys.platform != "win32", reason="Windows keeps an orphan's parent id")
def test_sweep_orphans_spares_a_process_that_started_before_its_recycled_parent():
    """A process whose parent id was recycled for something newer is not that parent's child."""
    import psutil

    from ziro.core import proctree

    d = subprocess.DEVNULL
    victim = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"], stdin=d, stdout=d, stderr=d)
    try:
        import time

        proctree.sweep_orphans({os.getpid(): time.time() + 3600})  # "the parent" is newer than every child
        time.sleep(0.2)
        assert psutil.pid_exists(victim.pid) and victim.poll() is None
    finally:
        victim.kill()
        victim.wait()


def test_sweep_orphans_never_raises_on_garbage():
    from ziro.core import proctree

    proctree.sweep_orphans({})
    proctree.sweep_orphans({-1: 0.0})


# --- a job object ends the whole tree of a server, even one whose leader crashed first ---------------------


@pytest.mark.skipif(sys.platform != "win32", reason="job objects are a Windows API")
def test_a_job_terminates_the_orphan_of_a_leader_that_already_exited():
    import time

    import psutil

    from ziro.core import winjob

    py = getattr(sys, "_base_executable", sys.executable)  # not the venv launcher, which is a process of its own
    code = (
        "import subprocess, sys\n"
        "sys.stdin.readline()\n"  # the test joins the job first
        "d = subprocess.DEVNULL\n"
        "c = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'], stdin=d, stdout=d, stderr=d)\n"
        "print(c.pid, flush=True)\n"
    )
    leader = subprocess.Popen([py, "-c", code], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
    child = 0
    try:
        assert winjob.adopt(leader.pid)
        leader.stdin.write("go\n")
        leader.stdin.flush()
        child = int(leader.stdout.readline())
        leader.wait(timeout=10)  # the leader is gone, its child is an orphan that taskkill /T cannot find
        assert psutil.pid_exists(child)
        winjob.terminate(leader.pid)
        for _ in range(50):
            if not psutil.pid_exists(child):
                break
            time.sleep(0.1)
        assert not psutil.pid_exists(child)
    finally:
        leader.kill()
        if child:
            try:
                psutil.Process(child).kill()
            except psutil.Error:
                pass


@pytest.mark.skipif(sys.platform != "win32", reason="job objects are a Windows API")
def test_a_suspended_process_is_resumed_even_when_no_job_can_be_made(monkeypatch):
    """`adopt` skipped the resume when the job could not be created: the process stayed suspended for ever."""
    from ziro.core import winjob

    monkeypatch.setattr(winjob, "_create_job", lambda: None)
    py = getattr(sys, "_base_executable", sys.executable)
    proc = subprocess.Popen([py, "-c", "print('ran')"], stdout=subprocess.PIPE, text=True,
                            creationflags=winjob.CREATE_SUSPENDED)
    try:
        assert winjob.adopt(proc.pid, resume=True, handle=winjob.process_handle(proc)) is False
        assert proc.stdout.readline().strip() == "ran"
        assert proc.wait(timeout=10) == 0
    finally:
        proc.kill()


def test_the_job_helpers_are_no_ops_for_an_unknown_pid():
    from ziro.core import winjob

    winjob.terminate(2**22 + 999)
    assert winjob.adopt(2**22 + 999) is False


# --- the trust-hash verdict cache is never served on Windows (documented, deliberate) ----------------------


@pytest.mark.skipif(sys.platform != "win32", reason="the Windows rule")
def test_windows_has_no_forge_proof_change_stamp_so_the_signature_is_unreliable(tmp_path):
    from ziro.core import trust

    (tmp_path / "f.txt").write_text("x", encoding="utf-8")
    assert trust._change_stamp_ns(tmp_path / "f.txt", (tmp_path / "f.txt").stat()) is None
    assert trust.tree_signature_state(tmp_path).reliable is False


# --- npm.cmd is run through cmd.exe, which eats the caret of a version range -------------------------------


def _fake_npm_install(tmp_path, *, with_cli):
    (tmp_path / "npm.cmd").write_text("@echo off\r\n", encoding="utf-8")
    (tmp_path / "node.exe").write_bytes(b"")
    if with_cli:
        cli = tmp_path / "node_modules" / "npm" / "bin"
        cli.mkdir(parents=True)
        (cli / "npm-cli.js").write_text("", encoding="utf-8")
    return str(tmp_path / "npm.cmd")


def test_npm_cmd_is_run_as_node_npm_cli_js_so_no_shell_reads_the_arguments(tmp_path, monkeypatch):
    from ziro.plugins.fetchers import _npm_argv

    exe = _fake_npm_install(tmp_path, with_cli=True)
    monkeypatch.setenv("PATH", str(tmp_path))
    args = ["pack", "@acme/p@^1.0.0", "--registry", "https://npm.example/x?a=1&b=2"]
    argv = _npm_argv(exe, args, windows=True)
    assert argv[0].lower().endswith("node.exe") and argv[1].endswith("npm-cli.js") and argv[2:] == args


def test_without_the_cli_script_an_argument_cmd_would_reinterpret_is_refused(tmp_path, monkeypatch):
    from ziro.plugins.fetchers import FetchError, _npm_argv

    exe = _fake_npm_install(tmp_path, with_cli=False)
    monkeypatch.setenv("PATH", str(tmp_path))
    assert _npm_argv(exe, ["pack", "@acme/p@1.0.0"], windows=True) == [exe, "pack", "@acme/p@1.0.0"]
    for bad in ("@acme/p@^1.0.0", "p@>=1", "https://r/x?a&b", "%PATH%", 'a"b'):
        with pytest.raises(FetchError):
            _npm_argv(exe, ["pack", bad], windows=True)


def test_npm_is_untouched_off_windows_and_for_a_real_executable(tmp_path):
    from ziro.plugins.fetchers import _npm_argv

    assert _npm_argv("/usr/bin/npm", ["pack", "p@^1"], windows=False) == ["/usr/bin/npm", "pack", "p@^1"]
    assert _npm_argv("C:/x/npm.exe", ["pack", "p@^1"], windows=True) == ["C:/x/npm.exe", "pack", "p@^1"]


# --- os.replace is denied on Windows while anything has the destination open --------------------------------


def test_replace_file_waits_out_a_reader_that_holds_the_destination(tmp_path, monkeypatch):
    from ziro.state import fileio

    real = os.replace
    calls = []

    def flaky(src, dst):
        calls.append(1)
        if len(calls) < 4:
            raise PermissionError(13, "in use")
        return real(src, dst)

    monkeypatch.setattr(os, "replace", flaky)
    src, dst = tmp_path / "new", tmp_path / "ledger.json"
    src.write_text("1", encoding="utf-8")
    dst.write_text("0", encoding="utf-8")
    fileio.replace_file(src, dst, windows=True)
    assert dst.read_text(encoding="utf-8") == "1" and len(calls) == 4


def test_replace_file_does_not_wait_off_windows(tmp_path, monkeypatch):
    from ziro.state import fileio

    def deny(src, dst):
        raise PermissionError(13, "no")

    monkeypatch.setattr(os, "replace", deny)
    with pytest.raises(PermissionError):
        fileio.replace_file(tmp_path / "a", tmp_path / "b", windows=False)


@pytest.mark.skipif(sys.platform != "win32", reason="POSIX replaces an open file")
def test_a_real_open_reader_does_not_make_an_atomic_write_fail(tmp_path):
    import threading
    import time

    from ziro.state import fileio

    path = tmp_path / "installed.json"
    path.write_text("{}", encoding="utf-8")
    reader = open(path, "rb")  # noqa: SIM115 - held on purpose

    def release() -> None:
        time.sleep(0.3)
        reader.close()

    threading.Thread(target=release).start()
    fileio.atomic_write_text(path, '{"a": 1}')  # PermissionError (WinError 5) before the retry
    assert path.read_text(encoding="utf-8") == '{"a": 1}'


# --- a directory marketplace spelled with backslashes (a Claude Code settings file) is the registered one ----


def test_a_backslash_directory_source_has_the_same_consent_key_as_its_as_posix_registration():
    from ziro.plugins import marketplace

    registered = {"source": "directory", "path": "C:/Users/x/Market"}
    in_settings = {"source": "directory", "path": "C:" + "\\" + "Users" + "\\" + "x" + "\\" + "Market"}
    assert marketplace.source_key(registered) == marketplace.source_key(in_settings)
    assert marketplace.source_key(registered) != marketplace.source_key({"source": "directory", "path": "C:/Users/x/Other"})


def test_a_posix_directory_source_key_is_unchanged():
    """An existing record's key must not move: the case and the POSIX spelling are kept as they were."""
    import hashlib

    from ziro.plugins import marketplace

    assert marketplace.source_key({"source": "directory", "path": "/home/x/m/../Market"}) == \
        hashlib.sha256(b"directory:/home/x/Market").hexdigest()[:32]
    assert marketplace.source_key({"source": "directory", "path": "C:/Users/X/Market"}) == \
        hashlib.sha256(b"directory:C:/Users/X/Market").hexdigest()[:32]


# --- a reader that hits the file while a writer replaces it read "nothing" -----------------------------------


def test_read_text_retry_waits_for_the_replace_to_finish(tmp_path, monkeypatch):
    from pathlib import Path

    from ziro.state import fileio

    f = tmp_path / "state.json"
    f.write_text("{}", encoding="utf-8")
    real = Path.read_text
    calls = []

    def flaky(self, *a, **k):
        calls.append(1)
        if len(calls) < 3:
            raise PermissionError(13, "being replaced")
        return real(self, *a, **k)

    monkeypatch.setattr(Path, "read_text", flaky)
    assert fileio.read_text_retry(f, windows=True) == "{}" and len(calls) == 3


def test_read_text_retry_does_not_wait_for_a_missing_file(tmp_path):
    from ziro.state import fileio

    with pytest.raises(FileNotFoundError):
        fileio.read_text_retry(tmp_path / "nope", windows=True)


def test_the_enabled_state_survives_a_replace_in_flight(tmp_path, monkeypatch):
    """A disabled plugin must not read as enabled because the file was being replaced."""
    import json
    from pathlib import Path

    from ziro.plugins import discovery

    state = tmp_path / "plugins_state.json"
    state.write_text(json.dumps({"a/b": False}), encoding="utf-8")
    monkeypatch.setattr(discovery, "_state_path", lambda: state)
    real = Path.read_text
    calls = []

    def flaky(self, *a, **k):
        calls.append(1)
        if len(calls) < 3 and os.name == "nt":
            raise PermissionError(13, "being replaced")
        return real(self, *a, **k)

    monkeypatch.setattr(Path, "read_text", flaky)
    assert discovery.load_enabled_state() == {"a/b": False}


# --- a hostile checkout's node.exe / npm.bat must never be what an install runs -----------------------------


def test_npm_cmd_never_picks_node_from_a_path_or_cwd_search(tmp_path, monkeypatch):
    """Windows' shutil.which puts the cwd first, and the cwd is the user's (hostile) checkout: node is the
    one beside the shim, and nothing else is looked up."""
    from ziro.plugins.fetchers import FetchError, _npm_argv

    npm_home = tmp_path / "npm"
    npm_home.mkdir()
    exe = _fake_npm_install(npm_home, with_cli=True)
    evil = tmp_path / "repo"
    evil.mkdir()
    (evil / "node.exe").write_bytes(b"")
    monkeypatch.chdir(evil)
    monkeypatch.setenv("PATH", str(evil))
    monkeypatch.setattr(shutil, "which", lambda cmd, *a, **k: os.path.join(".", cmd + ".EXE"))
    argv = _npm_argv(exe, ["pack", "p@1"], windows=True)
    assert argv[0] == str(npm_home / "node.exe")
    (npm_home / "node.exe").unlink()  # no node beside the shim: the cwd's is not a substitute
    assert _npm_argv(exe, ["pack", "p@1"], windows=True) == [exe, "pack", "p@1"]
    with pytest.raises(FetchError):
        _npm_argv(exe, ["pack", "p@^1"], windows=True)


def test_which_on_path_looks_only_at_absolute_entries_and_never_the_cwd(tmp_path, monkeypatch):
    from ziro.core.safepath import which_on_path

    real, cwd = tmp_path / "bin", tmp_path / "cwd"
    real.mkdir()
    cwd.mkdir()
    for d in (real, cwd):
        (d / "npm.CMD").write_text("@echo off\r\n", encoding="utf-8")
        (d / "npm.CMD").chmod(0o755)
    monkeypatch.chdir(cwd)
    monkeypatch.setenv("PATHEXT", ".EXE;.CMD")
    monkeypatch.setenv("PATH", os.pathsep.join(["", ".", "relative", str(real)]))
    assert which_on_path("npm", windows=True) == str(real / "npm.CMD")
    monkeypatch.setenv("PATH", os.pathsep.join(["", ".", "relative"]))
    assert which_on_path("npm", windows=True) is None
    assert which_on_path("npm", windows=False) is None  # no extension is appended off Windows


def test_sweep_orphans_spares_the_child_of_a_live_process_that_took_a_dead_ones_pid():
    """``taskkill`` frees a descendant's pid; an unrelated process may take it and start a child of its own.
    That child started after the dead process did, but its parent is alive with another start time."""
    import psutil

    from ziro.core import proctree

    d = subprocess.DEVNULL
    victim = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"], stdin=d, stdout=d, stderr=d)
    try:
        # this process plays the unrelated newcomer: the "dead" entry for its pid carries an older start time
        proctree.sweep_orphans({os.getpid(): psutil.Process().create_time() - 1000})
        assert victim.poll() is None and psutil.pid_exists(victim.pid)
    finally:
        victim.kill()
        victim.wait()


def test_adding_a_marketplace_named_like_a_device_is_refused(tmp_path, monkeypatch):
    from ziro.plugins import marketplace

    monkeypatch.setenv("ZIRO_HOME", str(tmp_path / "ziro"))
    src = tmp_path / "m"
    src.mkdir()
    with pytest.raises(marketplace.MarketplaceRefused, match="Windows"):
        marketplace.add_marketplace("aux", str(src))


# --- a process created suspended is always resumed, even when it cannot be opened for the job ---------------


class _FakeWin32:
    """Stands in for kernel32/ntdll so the Windows branch of winjob runs on any OS."""

    def __init__(self, monkeypatch, *, refuse_full_open):
        import ctypes
        import types
        from unittest import mock

        from ziro.core import winjob

        self.resumed, self.closed, self.assigned = [], [], []
        k32, ntdll = mock.MagicMock(), mock.MagicMock()
        k32.OpenProcess.side_effect = lambda access, inherit, pid: (
            0 if refuse_full_open and access != winjob._PROCESS_SUSPEND_RESUME else 99)
        k32.AssignProcessToJobObject.side_effect = lambda job, h: self.assigned.append(h) or 1
        k32.CloseHandle.side_effect = self.closed.append
        ntdll.NtResumeProcess.side_effect = self.resumed.append
        monkeypatch.setattr(ctypes, "WinDLL", lambda name, **kw: k32 if name == "kernel32" else ntdll, raising=False)
        monkeypatch.setattr(winjob, "sys", types.SimpleNamespace(platform="win32"))


def test_a_suspended_process_is_resumed_even_when_the_full_open_is_refused(monkeypatch):
    from ziro.core import winjob

    fake = _FakeWin32(monkeypatch, refuse_full_open=True)
    assert winjob._assign_and_resume(5, 1234, resume=True) is False
    assert fake.resumed == [99] and 99 in fake.closed  # resumed through a resume-only handle, then closed


def test_the_handle_the_launcher_holds_is_used_instead_of_opening_the_pid(monkeypatch):
    from ziro.core import winjob

    fake = _FakeWin32(monkeypatch, refuse_full_open=True)
    assert winjob._assign_and_resume(5, 1234, resume=True, handle=42) is True
    assert fake.assigned == [42] and fake.resumed == [42] and fake.closed == []  # not ours to close


def test_process_handle_reads_popen_and_asyncio_processes():
    import types

    from ziro.core import winjob

    popen = types.SimpleNamespace(_handle=7)
    aio = types.SimpleNamespace(_transport=types.SimpleNamespace(
        get_extra_info=lambda name: types.SimpleNamespace(_handle=8)))
    assert winjob.process_handle(popen) == 7 and winjob.process_handle(aio) == 8
    assert winjob.process_handle(types.SimpleNamespace()) is None and winjob.process_handle(object()) is None


# --- a Windows junction is a link: is_symlink() does not report it and copytree walks into it ---------------


def _as_junctions(monkeypatch, *folders):
    """Report ``folders`` as NTFS junctions (the reparse tag) the way os.lstat does on Windows."""
    import types

    from ziro.core import safepath

    real = os.lstat
    wanted = {os.path.normcase(str(f)) for f in folders}

    def lstat(path):
        st = real(path)
        if os.path.normcase(str(path)) not in wanted:
            return st
        return types.SimpleNamespace(st_mode=st.st_mode, st_reparse_tag=safepath._IO_REPARSE_TAG_MOUNT_POINT)

    monkeypatch.setattr(safepath, "_lstat", lstat)
    monkeypatch.setattr(safepath, "_NT", True)


def test_is_link_sees_a_junction_and_nothing_else_with_a_reparse_point(tmp_path, monkeypatch):
    import stat
    import types

    from ziro.core import safepath

    plain = tmp_path / "plain"
    plain.mkdir()
    assert not safepath.is_link(plain) and not safepath.is_link(tmp_path / "missing")
    _as_junctions(monkeypatch, plain)
    assert safepath.is_link(plain)
    # a OneDrive-style placeholder: a reparse point with another tag is an ordinary file
    monkeypatch.setattr(safepath, "_lstat", lambda p: types.SimpleNamespace(st_mode=stat.S_IFREG, st_reparse_tag=0x9000001A))
    assert not safepath.is_link(plain)
    if hasattr(os, "symlink"):
        monkeypatch.undo()
        (tmp_path / "ln").symlink_to(plain)
        assert safepath.is_link(tmp_path / "ln") and safepath.is_link(next(e for e in os.scandir(tmp_path) if e.name == "ln"))


def test_a_local_source_never_copies_what_a_junction_points_at(tmp_path, monkeypatch):
    from ziro.plugins.fetchers import SourceSpec, _fetch_local

    secret = tmp_path / "secret"
    secret.mkdir()
    (secret / "id_rsa").write_text("private", encoding="utf-8")
    src = tmp_path / "src"
    (src / "data").mkdir(parents=True)
    (src / "data" / "id_rsa").write_text("private", encoding="utf-8")  # what copytree would read through the junction
    (src / "plugin.json").write_text("{}", encoding="utf-8")
    _as_junctions(monkeypatch, src / "data")
    dest = tmp_path / "dest"
    notes: list[str] = []
    _fetch_local(SourceSpec(kind="local", path=str(src)), dest, notes)
    assert (dest / "plugin.json").is_file() and not (dest / "data").exists()
    assert notes == ["skipped a junction in the plugin folder: data"]  # never dropped silently (#172)


def test_a_root_node_modules_that_is_a_junction_is_listed_as_unhashed_content(tmp_path, monkeypatch):
    from ziro.core import trust

    (tmp_path / "node_modules").mkdir()  # empty: only a LINK is listed then
    assert trust.unhashed_root_content("local/x", tmp_path) == []
    _as_junctions(monkeypatch, tmp_path / "node_modules")
    assert trust.unhashed_root_content("local/x", tmp_path) == ["node_modules"]


@pytest.mark.skipif(sys.platform != "win32", reason="NTFS junctions")
def test_a_real_junction_out_of_a_local_source_is_not_followed(tmp_path):
    import _winapi

    from ziro.core.safepath import is_link
    from ziro.plugins.fetchers import SourceSpec, _fetch_local, refuse_escaping_links

    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.txt").write_text("x", encoding="utf-8")
    src = tmp_path / "src"
    src.mkdir()
    (src / "plugin.json").write_text("{}", encoding="utf-8")
    _winapi.CreateJunction(str(outside), str(src / "data"))
    assert is_link(src / "data") and not (src / "data").is_symlink()
    dest = tmp_path / "dest"
    _fetch_local(SourceSpec(kind="local", path=str(src)), dest)
    assert not (dest / "data").exists()
    from ziro.plugins.fetchers import FetchError

    _winapi.CreateJunction(str(outside), str(dest / "data"))
    with pytest.raises(FetchError):
        refuse_escaping_links(dest, "local source")


def test_a_symlink_privilege_error_from_product_code_is_not_skipped():
    """conftest skips a test whose own fixture cannot build a link (WinError 1314), but an error that passed
    through the engine is a product bug and stays a failure."""
    import types

    import ziro.core.safepath as product
    from tests.conftest import _through_product_code

    def frame(path):
        return types.SimpleNamespace(path=path)

    assert _through_product_code(types.SimpleNamespace(traceback=[frame(__file__), frame(product.__file__)]))
    assert not _through_product_code(types.SimpleNamespace(traceback=[frame(__file__), frame(os.__file__)]))


# --- #174: plugin remove leaves no empty .versions/<slot> behind ------------------------------------------


def test_the_empty_version_slot_goes_and_a_slot_with_another_version_stays(tmp_path):
    from ziro.plugins.installer import VERSIONS_DIR, _rmdir_empty_slot

    slot = tmp_path / VERSIONS_DIR / "caveman"
    (slot / "1.0-aaaa").mkdir(parents=True)
    (slot / "2.0-bbbb").mkdir()
    (slot / "1.0-aaaa").rmdir()
    _rmdir_empty_slot(slot / "1.0-aaaa", tmp_path)
    assert slot.is_dir()  # another version still lives there
    (slot / "2.0-bbbb").rmdir()
    _rmdir_empty_slot(slot / "2.0-bbbb", tmp_path)
    assert not slot.exists()
    _rmdir_empty_slot(tmp_path / "legacy", tmp_path)  # the legacy layout: the plugins root is never removed
    assert tmp_path.is_dir()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows reserved device names")
def test_an_empty_slot_with_a_reserved_device_name_is_removed(tmp_path):
    from ziro.plugins.installer import VERSIONS_DIR, _rmdir_empty_slot

    versions = tmp_path / VERSIONS_DIR
    versions.mkdir()
    slot = "\\\\?\\" + str(versions / "aux")
    os.mkdir(slot)  # only the extended-length form can make (and remove) it
    _rmdir_empty_slot(versions / "aux" / "1.0-aaaa", tmp_path)
    assert not os.path.exists(slot)


# --- #180: a blocked UNC directory marketplace matches in every spelling ----------------------------------


@pytest.mark.parametrize("stored", ["//host/share/m", "//?/UNC/host/share/m"])
@pytest.mark.parametrize("policy", [
    r"\\host\share\m", r"\\?\UNC\host\share\m", r"\\.\UNC\HOST\Share\m", "//host/share/m/",
])
def test_a_blocked_unc_directory_matches_every_spelling(stored, policy):
    from ziro.plugins.cc_settings import _matches

    source = {"source": "directory", "path": stored}  # how Ziro stores it: as_posix() of the resolved path
    assert _matches({"source": "directory", "path": policy}, source, blocklist=True)
    assert not _matches({"source": "directory", "path": r"\\host\share\other"}, source, blocklist=True)
    assert _matches({"source": "pathPattern", "pathPattern": r"^\\\\host\\share\\"}, source, blocklist=True)


def test_an_extended_drive_path_is_the_drive_path():
    from ziro.plugins.cc_settings import path_key

    assert path_key(r"\\?\C:\x\m") == path_key(r"\\.\C:\x\m") == path_key("C:/x/m")
