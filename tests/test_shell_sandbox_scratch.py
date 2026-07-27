import asyncio
import inspect

import ziro.tools.shell as shell
from ziro.core.paths import resolve_scratch_dir
from ziro.tools.shell import ShellGate, make_shell_tool
from ziro.tools.shell_models import ShellConfig


def test_launcher_interpolates_scratch():
    src = inspect.getsource(shell)
    assert "{scratch}" in src or "scratch=" in src, (
        "sandbox launcher must interpolate {scratch}"
    )


def test_sandbox_launcher_gets_real_scratch_path(tmp_path, monkeypatch):
    """Behavioral check: a sandbox_launcher template containing {scratch} is
    filled with the REAL, thread-resolved scratch dir at spawn time (not left
    as a literal "{scratch}" token, and not empty)."""
    captured: dict = {}

    class _FakeStream:
        """Minimal stand-in for a subprocess PIPE stream: one read returns the
        fixed body, the next returns b"" (EOF), as ``BackgroundShell._drain``
        expects."""

        def __init__(self, body: bytes = b""):
            self._body = body

        async def read(self, _n: int) -> bytes:
            body, self._body = self._body, b""
            return body

    class _FakeProc:
        pid = 4242
        returncode = 0
        stdout = _FakeStream()
        stderr = _FakeStream()

        async def wait(self):
            return self.returncode

        async def communicate(self):
            return b"", b""

    async def _fake_exec(*args, **kwargs):
        captured["argv"] = args
        return _FakeProc()

    monkeypatch.setattr(asyncio, "create_subprocess_exec", _fake_exec)

    cfg = ShellConfig(
        enabled=True,
        mode="sandbox",
        confine=False,
        sandbox_launcher=(
            "docker run --rm --network none -v {workdir}:/work "
            "-v {scratch}:/scratch -w /work {image}"
        ),
        sandbox_image="ziro-pdf:latest",
    )
    run_shell = make_shell_tool(cfg)[0]
    thread_id = "sandbox-scratch-thread"
    expected = resolve_scratch_dir(thread_id, tmp_path)

    asyncio.run(
        run_shell.ainvoke(
            {
                "type": "tool_call",
                "name": "run_shell",
                "id": "t1",
                "args": {"command": "echo hi"},
            },
            config={
                "configurable": {
                    "thread_id": thread_id,
                    "workspace": str(tmp_path),
                }
            },
        )
    )

    argv = captured["argv"]
    assert any(str(expected) in part for part in argv), argv
    assert not any("{scratch}" in part for part in argv), argv


def test_sandbox_launcher_scratch_empty_without_thread_id(monkeypatch):
    """A sandbox_launcher with {scratch} must not KeyError/crash when no
    thread_id is available (headless one-off call) — it degrades to ""."""
    captured: dict = {}

    class _FakeStream:
        """Minimal stand-in for a subprocess PIPE stream: one read returns the
        fixed body, the next returns b"" (EOF), as ``BackgroundShell._drain``
        expects."""

        def __init__(self, body: bytes = b""):
            self._body = body

        async def read(self, _n: int) -> bytes:
            body, self._body = self._body, b""
            return body

    class _FakeProc:
        pid = 4242
        returncode = 0
        stdout = _FakeStream()
        stderr = _FakeStream()

        async def wait(self):
            return self.returncode

        async def communicate(self):
            return b"", b""

    async def _fake_exec(*args, **kwargs):
        captured["argv"] = args
        return _FakeProc()

    monkeypatch.setattr(asyncio, "create_subprocess_exec", _fake_exec)

    cfg = ShellConfig(
        enabled=True,
        mode="sandbox",
        confine=False,
        sandbox_launcher=(
            "docker run --rm --network none -v {workdir}:/work "
            "-v {scratch}:/scratch -w /work {image}"
        ),
        sandbox_image="ziro-pdf:latest",
    )
    run_shell = make_shell_tool(cfg)[0]

    result = asyncio.run(
        run_shell.ainvoke(
            {
                "type": "tool_call",
                "name": "run_shell",
                "id": "t1",
                "args": {"command": "echo hi"},
            },
            config={"configurable": {}},
        )
    )

    assert "argv" in captured
    msg = result.content if hasattr(result, "content") else str(result)
    assert "error" not in msg.lower()


def test_gate_confine_accepts_cwd_under_scratch(tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    cfg = ShellConfig(enabled=True, workdir=str(workspace), confine=True)
    gate = ShellGate(cfg)

    decision = gate.check("echo hi", str(scratch), scratch_root=scratch)
    assert decision.allow, decision.reason


def test_gate_confine_still_rejects_outside_workspace_and_scratch(tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    cfg = ShellConfig(enabled=True, workdir=str(workspace), confine=True)
    gate = ShellGate(cfg)

    decision = gate.check("echo hi", str(outside), scratch_root=scratch)
    assert not decision.allow
