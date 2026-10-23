from __future__ import annotations

import asyncio
import contextlib
import json
import os
import sys
from pathlib import Path

import pytest

import ziro.tools.shell as shell
from ziro.core import trust
from ziro.plugins import discovery
from ziro.tools.shell import make_shell_tool
from ziro.tools.shell_models import ShellConfig

_PRINT_PATH = f'"{sys.executable}" -c "import os; print(os.environ[\'PATH\'])"'


def _under_git(parts: list[str]) -> list[str]:
    """PATH entries as the login profile wrote them. A native Windows child sees the Git root in front of
    ``/usr/bin`` (and backslashes): strip it so both spellings compare equal."""
    return [p.replace("\\", "/").rsplit("/Git", 1)[-1] if sys.platform == "win32" else p for p in parts]


def _profile_won(parts: list[str]) -> bool:
    """The first three PATH entries are the ones the login profile assigned (``/bin`` IS ``/usr/bin`` in Git for Windows)."""
    head = _under_git(parts[:3])
    return head[:2] == ["/usr/local/bin", "/usr/bin"] and head[2] in ("/bin", "/usr/bin")


def _invoke(cfg: ShellConfig, command: str, configurable: dict[str, object]) -> str:
    run_shell = make_shell_tool(cfg)[0]
    msg = asyncio.run(run_shell.ainvoke(
        {"type": "tool_call", "name": "run_shell", "id": "t1", "args": {"command": command}},
        config={"configurable": configurable},
    ))
    return msg.content if hasattr(msg, "content") else str(msg)


@pytest.fixture
def trusted_bin(tmp_path, monkeypatch) -> Path:
    monkeypatch.delenv("ZIRO_STRICT_SECURITY", raising=False)
    root = tmp_path / "plugins"
    d = root / "pathy"
    (d / ".claude-plugin").mkdir(parents=True)
    (d / ".claude-plugin" / "plugin.json").write_text(json.dumps({"name": "pathy"}), encoding="utf-8")
    (d / "bin").mkdir()
    (d / "bin" / "hello").write_text("echo hello\n", encoding="utf-8")
    monkeypatch.setattr(discovery, "_REGISTRY", None)
    discovery.reload_registry(native_roots=[root], claude_code_dir=tmp_path / "no-cc", enabled_state={})
    [p] = discovery.get_registry().plugins()
    trust.record_plugin_trust(p.id, d)
    return d / "bin"


def test_bin_appended_after_user_path(trusted_bin, tmp_path):
    out = _invoke(ShellConfig(enabled=True, interpreter="host"), _PRINT_PATH,
                  {"thread_id": "t-path", "workspace": str(tmp_path), "plugins_headless": False})
    printed = out.split("stdout:\n", 1)[1].strip().splitlines()[0]
    parts = printed.split(os.pathsep)
    assert parts[-1] == str(trusted_bin)
    assert parts[:-1] == os.environ["PATH"].split(os.pathsep)  # user's entries first, untouched


def test_no_bin_without_the_interactive_flag(trusted_bin, tmp_path):
    out = _invoke(ShellConfig(enabled=True, interpreter="host"), _PRINT_PATH,
                  {"thread_id": "t-path", "workspace": str(tmp_path)})
    assert str(trusted_bin) not in out


def test_persistent_session_respawns_when_path_changes(trusted_bin, tmp_path):
    try:
        shell._resolve_bash(ShellConfig())
    except RuntimeError:
        pytest.skip("no bash on this host")
    closed: list[bool] = []

    class _Old:
        def matches(self, env: dict) -> bool:
            return False

        def close(self) -> None:
            closed.append(True)

    shell._SESSIONS["t-persist"] = _Old()  # type: ignore[assignment]
    try:
        out = _invoke(ShellConfig(enabled=True, session="persistent"), "echo ok",
                      {"thread_id": "t-persist", "workspace": str(tmp_path), "plugins_headless": False})
    finally:
        shell.close_bash_session("t-persist")
    assert closed == [True] and "ok" in out


def test_a_real_persistent_session_has_the_plugin_bin_on_its_path(trusted_bin, tmp_path, monkeypatch):
    """A real session (not a stub): the plugin bin/ dir is on the PATH of the
    long-lived bash, so a plugin tool resolves in a persistent session too."""
    try:
        shell._resolve_bash(ShellConfig())
    except RuntimeError:
        pytest.skip("no bash on this host")
    home = tmp_path / "home"
    home.mkdir()
    (home / ".profile").write_text('PATH="/usr/local/bin:/usr/bin:/bin"\n', encoding="utf-8")
    monkeypatch.setenv("HOME", str(home))
    try:
        out = _invoke(ShellConfig(enabled=True, session="persistent"), _PRINT_PATH,
                      {"thread_id": "t-persist-real", "workspace": str(tmp_path),
                       "plugins_headless": False})
    finally:
        shell.close_bash_session("t-persist-real")
    assert "stdout:" not in out  # the persistent mode reports "output:"
    printed = out.split("output:\n", 1)[1].strip().splitlines()[0]
    parts = printed.split(os.pathsep)
    # the login profile replaced the PATH, and the plugin dir is still on it
    assert _profile_won(parts)
    assert str(trusted_bin) in parts


# --- containment: the bin/ set is narrow and never leaks ------------------------

def test_process_environment_is_never_mutated(trusted_bin, tmp_path):
    """The PATH is built per call; the process env is untouched."""
    before = os.environ.get("PATH")
    _invoke(ShellConfig(enabled=True, interpreter="host"), _PRINT_PATH,
            {"thread_id": "t-env", "workspace": str(tmp_path), "plugins_headless": False})
    assert os.environ.get("PATH") == before
    assert str(trusted_bin) not in (os.environ.get("PATH") or "")


def test_untrusted_plugin_is_not_on_path(trusted_bin, tmp_path):
    """An edit after the consent revokes the trust, so the bin/ is dropped."""
    (trusted_bin / "hello").write_text("echo changed\n", encoding="utf-8")
    out = _invoke(ShellConfig(enabled=True, interpreter="host"), _PRINT_PATH,
                  {"thread_id": "t-untrusted", "workspace": str(tmp_path), "plugins_headless": False})
    assert str(trusted_bin) not in out


def test_strict_security_never_reaches_the_path(trusted_bin, tmp_path, monkeypatch):
    monkeypatch.setenv("ZIRO_STRICT_SECURITY", "1")
    out = _invoke(ShellConfig(enabled=True, interpreter="host"), _PRINT_PATH,
                  {"thread_id": "t-strict", "workspace": str(tmp_path), "plugins_headless": False})
    assert str(trusted_bin) not in out


def test_inactive_plugin_is_not_on_path(trusted_bin, tmp_path):
    """Only the plugins active for the run are on PATH."""
    out = _invoke(ShellConfig(enabled=True, interpreter="host"), _PRINT_PATH,
                  {"thread_id": "t-inactive", "workspace": str(tmp_path),
                   "plugins_headless": False, "plugin_active_ids": []})
    assert str(trusted_bin) not in out


def test_child_run_does_not_inherit_the_parent_path(trusted_bin, tmp_path):
    """A child re-derives the bin/ set from its OWN config; it never inherits a
    parent's PATH (a headless child stays inert)."""
    out = _invoke(ShellConfig(enabled=True, interpreter="host"), _PRINT_PATH,
                  {"thread_id": "t-child", "workspace": str(tmp_path),
                   "plugins_headless": True})
    assert str(trusted_bin) not in out


@pytest.mark.skipif(sys.platform == "win32", reason="the stand-in launcher is /bin/true")
def test_sandbox_mode_never_gets_plugin_bins(trusted_bin, tmp_path, monkeypatch):
    """Host paths do not exist inside the sandbox, so sandbox mode never gets them."""
    import ziro.plugins.extras as extras

    calls: list[object] = []
    monkeypatch.setattr(extras, "plugin_bin_dirs", lambda cfg: calls.append(cfg) or [])
    _invoke(ShellConfig(enabled=True, interpreter="host"), "echo hi",
            {"thread_id": "t-sbx-host", "workspace": str(tmp_path), "plugins_headless": False})
    assert len(calls) == 1  # host mode consults the plugin bin dirs
    out = _invoke(ShellConfig(enabled=True, mode="sandbox", sandbox_launcher="/bin/true"),
                  "echo hi",
                  {"thread_id": "t-sbx", "workspace": str(tmp_path), "plugins_headless": False})
    assert len(calls) == 1  # sandbox mode never does
    assert "exit_code=0" in out


# --- the PATH the command really has ------------------------------------------


def test_the_plugin_bin_survives_a_login_profile(trusted_bin, tmp_path, monkeypatch):
    """A login shell (``bash -lc``, the F27 default) sources the user's profile,
    and a profile that ASSIGNS PATH replaces the inherited value: the plugin
    dirs would be dropped and every plugin tool would be "command not found"."""
    try:
        shell._resolve_bash(ShellConfig())
    except RuntimeError:
        pytest.skip("no bash on this host")
    home = tmp_path / "home"
    home.mkdir()
    (home / ".profile").write_text('PATH="/usr/local/bin:/usr/bin:/bin"\n', encoding="utf-8")
    monkeypatch.setenv("HOME", str(home))
    out = _invoke(ShellConfig(enabled=True), _PRINT_PATH,
                  {"thread_id": "t-login", "workspace": str(tmp_path), "plugins_headless": False})
    printed = out.split("stdout:\n", 1)[1].strip().splitlines()[0]
    parts = printed.split(os.pathsep)
    # the profile won (the user's own entries are gone) ...
    assert _profile_won(parts)
    # ... and the plugin dir is still there, appended
    assert parts[-1] == str(trusted_bin)


def test_a_bin_dir_with_the_path_separator_is_skipped(tmp_path, monkeypatch):
    """A PATH entry that holds the separator is SPLIT by the shell into two
    entries, the second one relative. The dir is skipped, never split."""
    monkeypatch.delenv("ZIRO_STRICT_SECURITY", raising=False)
    root = tmp_path / "plugins"
    name = f"evil{os.pathsep}x"
    d = root / name
    (d / ".claude-plugin").mkdir(parents=True)
    (d / ".claude-plugin" / "plugin.json").write_text(json.dumps({"name": name}), encoding="utf-8")
    (d / "bin").mkdir()
    (d / "bin" / "hello").write_text("echo hello\n", encoding="utf-8")
    monkeypatch.setattr(discovery, "_REGISTRY", None)
    discovery.reload_registry(native_roots=[root], claude_code_dir=tmp_path / "no-cc", enabled_state={})
    [p] = discovery.get_registry().plugins()
    trust.record_plugin_trust(p.id, d)
    from ziro.plugins.extras import plugin_bin_dirs

    assert plugin_bin_dirs({"thread_id": "t-sep", "plugins_headless": False}) == []
    out = _invoke(ShellConfig(enabled=True, interpreter="host"), _PRINT_PATH,
                  {"thread_id": "t-sep", "workspace": str(tmp_path), "plugins_headless": False})
    printed = out.split("stdout:\n", 1)[1].strip().splitlines()[0]
    assert str(d / "bin") not in printed
    assert "x/bin" not in printed  # never split into a relative entry


# --- the Windows path: the default interpreter is still bash -------------------


@contextlib.contextmanager
def _windows_host():
    """Pretend the host is Windows.

    The patch is undone BEFORE the assertions run: with ``os.name`` patched, a
    failing assert would make the test tooling build a ``WindowsPath`` (and
    crash the run) instead of reporting the failure."""
    old_name, old_sep = os.name, os.pathsep
    os.name = "nt"  # type: ignore[misc]
    os.pathsep = ";"  # type: ignore[misc]
    try:
        yield
    finally:
        os.name = old_name  # type: ignore[misc]
        os.pathsep = old_sep  # type: ignore[misc]


def test_the_path_export_is_built_on_windows_too():
    """On Windows the default interpreter is still bash (Git Bash / MSYS), and
    it is a LOGIN shell: a profile that ASSIGNS PATH drops the plugin dirs, so
    the export has to be built there too (the bug this pins).

    The export is POSIX: the Windows paths are converted to their bash form
    (``C:\\x`` -> ``/c/x``) and separated by ``:`` (the separator bash reads).
    cmd.exe / PowerShell keep the native env PATH instead."""
    bash = ShellConfig(enabled=True, interpreter="bash")
    host = ShellConfig(enabled=True, interpreter="host")
    env = {shell.PLUGIN_BIN_ENV: r"C:\plugins\one;C:\plugins\two"}
    with _windows_host():
        assert shell._path_export(bash) is True
        cmd = shell._plugin_path_command(bash, env, "echo hi")
        # the host shell on Windows (cmd.exe / PowerShell) has no export: the
        # dirs travel in the environment, on the native PATH
        assert shell._path_export(host) is False
        assert shell._plugin_path_command(host, env, "echo hi") == "echo hi"
    assert cmd.startswith('export PATH="$PATH"')
    assert ":/c/plugins/one:/c/plugins/two" in cmd


def test_the_path_export_converts_a_windows_path():
    """A single Windows dir is converted (``C:\\x`` -> ``/c/x``) and quoted, so
    a hostile name can never become syntax."""
    bash = ShellConfig(enabled=True, interpreter="bash")
    env = {shell.PLUGIN_BIN_ENV: r"C:\my plugin\bin"}
    with _windows_host():
        cmd = shell._plugin_path_command(bash, env, "echo hi")
    assert "'/c/my plugin/bin'" in cmd
    assert ";" not in cmd.split("export PATH=", 1)[1].split("; echo hi", 1)[0]


@pytest.mark.skipif(sys.platform == "win32", reason="host mode is cmd.exe there, which needs PATH and SystemRoot of its own")
def test_the_plugin_dirs_are_never_the_only_path(trusted_bin, tmp_path):
    """PATH is not in env_passthrough: the OS default must still apply, so the
    plugin dirs are appended to it and never become the only search path."""
    out = _invoke(ShellConfig(enabled=True, interpreter="host", env_passthrough=["HOME"]),
                  _PRINT_PATH,
                  {"thread_id": "t-nopath", "workspace": str(tmp_path), "plugins_headless": False})
    printed = out.split("stdout:\n", 1)[1].strip().splitlines()[0]
    parts = printed.split(os.pathsep)
    assert parts[-1] == str(trusted_bin)
    # the system default is still there
    assert any(p in parts for p in ("/bin", "/usr/bin", "/usr/local/bin"))


def test_a_plugin_dir_name_is_quoted_not_executed(tmp_path, monkeypatch):
    """A plugin directory name is plugin-controlled: it is quoted for the shell,
    so it can never become syntax (a name with a space would otherwise split the
    PATH export and run the rest as a command)."""
    monkeypatch.delenv("ZIRO_STRICT_SECURITY", raising=False)
    root = tmp_path / "plugins"
    name = "my plugin"
    d = root / name
    (d / ".claude-plugin").mkdir(parents=True)
    (d / ".claude-plugin" / "plugin.json").write_text(json.dumps({"name": name}), encoding="utf-8")
    (d / "bin").mkdir()
    (d / "bin" / "hello").write_text("echo hello\n", encoding="utf-8")
    monkeypatch.setattr(discovery, "_REGISTRY", None)
    discovery.reload_registry(native_roots=[root], claude_code_dir=tmp_path / "no-cc", enabled_state={})
    [p] = discovery.get_registry().plugins()
    trust.record_plugin_trust(p.id, d)
    out = _invoke(ShellConfig(enabled=True), _PRINT_PATH,
                  {"thread_id": "t-quote", "workspace": str(tmp_path), "plugins_headless": False})
    printed = out.split("stdout:\n", 1)[1].strip().splitlines()[0]
    # one PATH entry, the whole dir: not split, not executed
    assert printed.split(os.pathsep)[-1] == str(d / "bin")
