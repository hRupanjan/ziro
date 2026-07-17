import asyncio
import inspect

import ziro.tools.shell as shell
import ziro.tools.shell_models as shell_models
from ziro.core.paths import resolve_scratch_dir
from ziro.tools.shell import make_shell_tool
from ziro.tools.shell_models import ShellConfig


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
    (run_shell,) = make_shell_tool(cfg)
    thread_id = "scratch-test-thread"
    expected = resolve_scratch_dir(thread_id, tmp_path)
    assert not expected.exists()  # not created until the tool runs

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
