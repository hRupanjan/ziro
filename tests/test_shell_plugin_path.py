from __future__ import annotations

import asyncio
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
        env_path = "stale"

        def close(self) -> None:
            closed.append(True)

    shell._SESSIONS["t-persist"] = _Old()  # type: ignore[assignment]
    try:
        out = _invoke(ShellConfig(enabled=True, session="persistent"), "echo ok",
                      {"thread_id": "t-persist", "workspace": str(tmp_path), "plugins_headless": False})
    finally:
        shell.close_bash_session("t-persist")
    assert closed == [True] and "ok" in out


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
