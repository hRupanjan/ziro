import asyncio
import inspect
from pathlib import Path

import pytest

import ziro.tools.shell as shell
import ziro.tools.shell_models as shell_models
from ziro.core.paths import resolve_scratch_dir
from ziro.tools.shell import make_shell_tool
from ziro.tools.shell_models import ShellConfig


@pytest.fixture(autouse=True)
def _private_temp(tmp_path: Path, monkeypatch):
    # the scratch root lives under <temp>: never write into the developer's real one
    (tmp_path / "temp").mkdir()
    monkeypatch.setattr("tempfile.tempdir", str(tmp_path / "temp"))


def test_env_passthrough_lists_scratch():
    assert "ZIRO_SCRATCH" in shell_models.ShellConfig().env_passthrough


def test_shell_injects_scratch_env():
    src = inspect.getsource(shell)
    assert "ZIRO_SCRATCH" in src and "resolve_scratch_dir" in src


def test_run_shell_sets_ziro_scratch_env(tmp_path):
    """Behavioral check: a real (bash) run_shell invocation actually sees
    ZIRO_SCRATCH in its environment, pointing at the resolved+created scratch
    dir for the given thread_id/workspace pair."""
    cfg = ShellConfig(enabled=True)
    run_shell = make_shell_tool(cfg)[0]
    thread_id = "scratch-test-thread"
    expected = resolve_scratch_dir(thread_id, tmp_path)

    msg = asyncio.run(
        run_shell.ainvoke(
            {
                "type": "tool_call",
                "name": "run_shell",
                "id": "t1",
                "args": {"command": "echo $ZIRO_SCRATCH"},
            },
            config={
                "configurable": {
                    "thread_id": thread_id,
                    "workspace": str(tmp_path),
                }
            },
        )
    )
    out = msg.content if hasattr(msg, "content") else str(msg)
    assert str(expected) in out
    assert expected.is_dir()  # mkdir(parents=True, exist_ok=True) ran before spawn


def test_run_shell_sets_project_root_env(tmp_path):
    """ZIRO_PROJECT_ROOT is the gate root the command starts in, so a scratch
    script run by path (or after a stray cd into scratch) can still address
    the project."""
    run_shell = make_shell_tool(ShellConfig(enabled=True, workdir=str(tmp_path)))[0]
    msg = asyncio.run(
        run_shell.ainvoke(
            {
                "type": "tool_call",
                "name": "run_shell",
                "id": "t1",
                "args": {"command": 'cd "$ZIRO_SCRATCH" && echo "root=$ZIRO_PROJECT_ROOT"'},
            },
            config={"configurable": {"thread_id": "root-env-thread", "workspace": str(tmp_path)}},
        )
    )
    out = msg.content if hasattr(msg, "content") else str(msg)
    assert f"root={tmp_path.resolve()}" in out


def test_run_shell_puts_global_npm_root_on_node_path(tmp_path, monkeypatch):
    """A scratch script can `require` a package installed with `npm install -g`:
    Node never searches the global node_modules unless NODE_PATH names it."""
    monkeypatch.setattr(shell, "_npm_global_root", lambda: "GLOBAL_NPM_ROOT")
    run_shell = make_shell_tool(ShellConfig(enabled=True, workdir=str(tmp_path)))[0]
    msg = asyncio.run(
        run_shell.ainvoke(
            {
                "type": "tool_call",
                "name": "run_shell",
                "id": "t1",
                "args": {"command": 'echo "np=$NODE_PATH"'},
            },
            config={"configurable": {"thread_id": "npm-env-thread", "workspace": str(tmp_path)}},
        )
    )
    out = msg.content if hasattr(msg, "content") else str(msg)
    assert "np=GLOBAL_NPM_ROOT" in out
