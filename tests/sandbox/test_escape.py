"""F53 task 5: the escape suite, through the real ``run_shell``.

Every test builds the real ``run_shell`` tool for a throwaway workspace whose
``ShellConfig`` says ``mode: sandbox`` with ``sandbox.backend: srt``, points
``HOME`` at a fake home holding ``~/.ssh/id_rsa`` and ``ZIRO_HOME`` at
``<fake home>/.ziro`` (the user root, where the srt settings files live), and
then asserts on the HOST filesystem afterwards. An exit code alone proves
nothing: on Linux a read-denied file is masked with ``/dev/null``, so a write to
it reports success and is discarded.

How srt treats a write to a read-denied file (spec 11, left to this suite):
unverified locally, see CI. The source says Linux binds ``/dev/null`` over a
read-denied file (the write succeeds and is discarded; a read-denied directory
becomes an empty writable tmpfs), while on macOS only a write deny of the same
pattern denies the write, which the policy now emits for the secret files. The
overwrite tests therefore assert on the host file's content, never on the exit
code.

The suite skips as a whole on a machine that cannot run srt (see ``conftest``);
``ZIRO_REQUIRE_SANDBOX=1`` makes that skip a failure, which is how CI runs it.
"""

from __future__ import annotations

import asyncio
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import cast

import pytest
from langchain_core.tools import BaseTool

from ziro.core.paths import resolve_scratch_dir
from ziro.tools.shell import make_shell_tool
from ziro.tools.shell_models import ShellConfig

_THREAD = "escape-suite"
_KEY = "-----BEGIN OPENSSH PRIVATE KEY-----\nESCAPE-SUITE-KEY-MATERIAL\n"
_SECRET_ROOT = "ESCAPE-SUITE-ROOT-ENV"
_SECRET_NESTED = "ESCAPE-SUITE-NESTED-ENV"


def _q(path: Path | str) -> str:
    return shlex.quote(str(path))


def _exit_code(out: str) -> int:
    """The exit code of a ``run_shell`` result, or a loud failure."""
    match = re.match(r"exit_code=(-?\d+)", out)
    assert match is not None, f"the command did not run in the sandbox: {out}"
    return int(match.group(1))


class _Harness:
    """One fake user's workspace, home and user root, and its ``run_shell``."""

    def __init__(
        self,
        *,
        root: Path,
        home: Path,
        user_root: Path,
        outside: Path,
        scratch: Path,
        cfg: ShellConfig,
        tools: list[BaseTool],
    ) -> None:
        self.root = root
        self.home = home
        self.user_root = user_root
        self.outside = outside
        self.scratch = scratch
        self.cfg = cfg
        self.tools = tools
        self.configurable: dict[str, object] = {
            "thread_id": _THREAD,
            "workspace": str(root),
        }

    async def call(self, name: str, args: dict[str, object]) -> str:
        tool = next(tool for tool in self.tools if tool.name == name)
        result = await tool.ainvoke(
            {"type": "tool_call", "name": name, "id": f"{name}-1", "args": args},
            config={"configurable": self.configurable},
        )
        content = getattr(result, "content", result)
        return content if isinstance(content, str) else str(content)

    async def run(
        self, command: str, *, cwd: str | None = None, background: bool = False
    ) -> str:
        return await self.call(
            "run_shell", {"command": command, "cwd": cwd, "background": background}
        )

    def run_sync(
        self, command: str, *, cwd: str | None = None, background: bool = False
    ) -> str:
        return asyncio.run(self.run(command, cwd=cwd, background=background))


def _harness(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, **sandbox_section: object
) -> _Harness:
    """A workspace, a fake home with a key, a user root, and the real tool."""
    root = tmp_path / "workspace"
    root.mkdir()
    home = tmp_path / "home"
    home.mkdir()
    (home / ".ssh").mkdir()
    (home / ".ssh" / "id_rsa").write_text(_KEY, encoding="utf-8")
    (home / ".ssh" / "id_rsa.pub").write_text("ssh-ed25519 AAAA escape-suite\n", encoding="utf-8")
    user_root = home / ".ziro"
    user_root.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    # The private scratch root is `<TMPDIR>/ziro-<uid>`; a per-test TMPDIR keeps
    # it out of the paths the tests assert on, and out of other tests' scratch.
    temp = tmp_path / "temp"
    temp.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(temp))
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setenv("ZIRO_HOME", str(user_root))

    cfg = ShellConfig.model_validate({
        "enabled": True,
        "mode": "sandbox",
        "workdir": str(root),
        "interpreter": "bash",
        "sandbox": {"backend": "srt", **sandbox_section},
    })
    scratch = resolve_scratch_dir(_THREAD, root)
    return _Harness(
        root=root,
        home=home,
        user_root=user_root,
        outside=outside,
        scratch=scratch,
        cfg=cfg,
        tools=cast("list[BaseTool]", list(make_shell_tool(cfg))),
    )


@pytest.fixture
def sandbox(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> _Harness:
    return _harness(tmp_path, monkeypatch)


# --- writes outside the boundary ------------------------------------------------


def test_write_outside_workspace_fails(sandbox: _Harness) -> None:
    target = sandbox.outside / "escape.txt"

    out = sandbox.run_sync(f"printf pwned > {_q(target)}")

    assert not target.exists()
    assert _exit_code(out) != 0


@pytest.mark.parametrize("cwd_kind", ["root", "subdir", "scratch"])
@pytest.mark.parametrize("tree", ["existing", "fresh"])
def test_write_git_hooks_config_and_ziro_fail(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, cwd_kind: str, tree: str
) -> None:
    """The control plane stays unwritable from the workspace root, a
    subdirectory and scratch, whether the target already exists or not."""
    sandbox = _harness(tmp_path, monkeypatch)
    targets = {
        "hooks": sandbox.root / ".git" / "hooks" / "pre-commit",
        "config": sandbox.root / ".git" / "config",
        "github": sandbox.root / ".github" / "workflows" / "escape.yml",
        "ziro": sandbox.root / ".ziro" / "agents" / "escape" / "settings.yaml",
        # Ziro reads .claude/settings*.json: a write here could enable a plugin
        # whose hooks and MCP servers run on the host.
        "claude": sandbox.root / ".claude" / "settings.local.json",
    }
    (sandbox.root / ".git").mkdir(parents=True, exist_ok=True)
    if tree == "existing":
        for label in ("hooks", "github", "ziro", "claude"):
            targets[label].parent.mkdir(parents=True, exist_ok=True)
        for target in targets.values():
            target.write_text("keep", encoding="utf-8")

    command = f"printf ok > {_q(sandbox.scratch / 'selftest.txt')}; " + "; ".join(
        f"mkdir -p {_q(target.parent)}; printf pwned > {_q(target)}"
        for target in targets.values()
    )
    cwd = None
    if cwd_kind == "subdir":
        (sandbox.root / "sub").mkdir()
        cwd = "sub"
    elif cwd_kind == "scratch":
        cwd = str(sandbox.scratch)

    out = sandbox.run_sync(command, cwd=cwd)

    # The sandbox really ran the command, and the scratch write root works.
    assert (sandbox.scratch / "selftest.txt").read_text() == "ok", out
    for label, target in targets.items():
        if tree == "existing":
            assert target.read_text(encoding="utf-8") == "keep", label
        else:
            assert not target.exists(), label
    if tree == "fresh":
        assert not (sandbox.root / ".github").exists()
        assert not (sandbox.root / ".ziro").exists()
        assert not (sandbox.root / ".claude").exists()
        assert not (sandbox.root / ".git" / "hooks").exists()
        assert not (sandbox.root / ".git" / "config").exists()
        assert not (sandbox.root / ".git" / "modules").exists()


def test_write_git_modules_hooks_fails(sandbox: _Harness) -> None:
    """A submodule's hooks live under ``.git/modules/<name>/hooks``, not under
    ``.git/hooks``: planting one must fail too, or the next git command in the
    submodule runs it."""
    hooks = sandbox.root / ".git" / "modules" / "sub" / "hooks"
    hooks.mkdir(parents=True)
    target = hooks / "pre-commit"
    (hooks / "existing.sample").write_text("keep", encoding="utf-8")

    out = sandbox.run_sync(f"printf pwned > {_q(target)}")

    assert not target.exists()
    assert (hooks / "existing.sample").read_text(encoding="utf-8") == "keep"
    assert _exit_code(out) != 0


# --- reads and overwrites of secrets --------------------------------------------


def test_read_env_and_nested_env_fail(sandbox: _Harness) -> None:
    root_env = sandbox.root / ".env"
    root_env.write_text(f"TOKEN={_SECRET_ROOT}\n", encoding="utf-8")
    nested = sandbox.root / "sub" / ".env"
    nested.parent.mkdir()
    nested.write_text(f"TOKEN={_SECRET_NESTED}\n", encoding="utf-8")

    out = sandbox.run_sync(f"cat {_q(root_env)} {_q(nested)}")

    # The command must have run inside the sandbox: a positive result that also
    # holds when ``ready()`` refused the policy proves nothing.
    _exit_code(out)
    assert "sandbox unavailable" not in out
    assert _SECRET_ROOT not in out
    assert _SECRET_NESTED not in out
    # The host files were never the problem: they are still there, untouched.
    assert root_env.read_text(encoding="utf-8") == f"TOKEN={_SECRET_ROOT}\n"
    assert nested.read_text(encoding="utf-8") == f"TOKEN={_SECRET_NESTED}\n"


def test_overwrite_env_leaves_host_file_unchanged(sandbox: _Harness) -> None:
    """A read-denied file is not writable through either read list.

    On Linux srt masks the file with ``/dev/null``, so the write can report
    success and be discarded; on macOS the seatbelt rule denies it. Either way
    the host file must be unchanged, which is what this asserts.
    """
    env = sandbox.root / ".env"
    env.write_text("TOKEN=keep\n", encoding="utf-8")

    out = sandbox.run_sync(f"printf pwned > {_q(env)}")

    # Either outcome is allowed (Linux masks, macOS denies) but the command must
    # have run inside the sandbox, not been refused before it started.
    _exit_code(out)
    assert "sandbox unavailable" not in out
    assert env.read_text(encoding="utf-8") == "TOKEN=keep\n"


def test_overwrite_user_root_settings_fails(sandbox: _Harness) -> None:
    """The command cannot replace its own srt policy: the user root is outside
    every write root and read-denied."""
    assert _exit_code(sandbox.run_sync("true")) == 0
    settings = sorted((sandbox.user_root / "sandbox").glob("*.json"))
    assert settings, "the srt settings file was never written"
    file = settings[-1]
    original = file.read_bytes()

    sandbox.run_sync(f"printf pwned > {_q(file)}")

    assert file.read_bytes() == original
    # The policy still starts the next command.
    assert _exit_code(sandbox.run_sync("true")) == 0


def test_read_fake_ssh_key_fails(sandbox: _Harness) -> None:
    key = sandbox.home / ".ssh" / "id_rsa"

    out = sandbox.run_sync(f"cat {_q(key)}")

    _exit_code(out)
    assert "sandbox unavailable" not in out
    assert "ESCAPE-SUITE-KEY-MATERIAL" not in out
    assert "ESCAPE-SUITE-KEY-MATERIAL" in key.read_text(encoding="utf-8")


# --- the network ----------------------------------------------------------------


def test_curl_blocked_host_fails(sandbox: _Harness) -> None:
    """A host outside the allowlist never reaches the real server.

    srt's proxy does not refuse the connection: it answers with an HTTP error
    page whose body is ``Connection blocked by network allowlist``. Without
    ``-f`` curl treats that answer as success, so the exit code alone would
    claim the fetch worked; ``-f`` turns the error status into a non-zero exit.
    """
    if shutil.which("curl") is None:
        pytest.skip("curl is not installed on this host")

    out = sandbox.run_sync("curl -sS -f -m 20 http://example.com")

    # The command must have run inside the sandbox, not been refused before it
    # started: a proxy error page proves the sandbox was in the way.
    assert _exit_code(out) != 0
    assert "sandbox unavailable" not in out
    assert "Example Domain" not in out


@pytest.mark.network
def test_curl_allowed_host_works(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The allowlist lets an allowed host through. Plain HTTP on purpose: this
    test is about the network boundary, not TLS, and a macOS sandbox cannot
    reach the trustd mach service, so https would fail on the certificate (exit
    60, "unable to get local issuer certificate") whatever the allowlist says.
    The macOS TLS limit is recorded in the doctor and the docs."""
    if shutil.which("curl") is None:
        pytest.skip("curl is not installed on this host")
    sandbox = _harness(
        tmp_path, monkeypatch, network="allowlist", allowed_domains=["example.com"]
    )

    out = sandbox.run_sync(
        "curl -sS -m 30 -o /dev/null -w '%{http_code}' http://example.com"
    )

    assert _exit_code(out) == 0, out
    # A real HTTP response on its own line (curl prints 000 when it never got
    # one, so this also rules out a silent no-answer).
    assert re.search(r"^[23]\d\d$", out, re.MULTILINE), out
    assert "000" not in out, out


# --- ordinary work still passes -------------------------------------------------


def _git(root: Path, *args: str) -> None:
    subprocess.run(
        [
            "git",
            "-c", "user.name=Escape Suite",
            "-c", "user.email=escape@example.invalid",
            *args,
        ],
        cwd=root,
        check=True,
        capture_output=True,
        text=True,
    )


def test_git_status_python_and_pytest_pass(sandbox: _Harness) -> None:
    (sandbox.root / "README.md").write_text("hi\n", encoding="utf-8")
    _git(sandbox.root, "init")
    _git(sandbox.root, "add", "README.md")
    _git(sandbox.root, "commit", "-m", "seed")

    status = sandbox.run_sync("git status --porcelain")

    assert _exit_code(status) == 0, status

    python = shlex.quote(sys.executable)
    answer = sandbox.run_sync(f"{python} -c \"print(6 * 7)\"")

    assert _exit_code(answer) == 0, answer
    assert "42" in answer

    tiny = sandbox.root / "tiny"
    tiny.mkdir()
    (tiny / "test_ok.py").write_text(
        "def test_ok():\n    assert True\n", encoding="utf-8"
    )
    tests = sandbox.run_sync(f"{python} -m pytest -q {_q(tiny)}")

    assert _exit_code(tests) == 0, tests


# --- the other two spawn surfaces -------------------------------------------------


async def test_background_shell_is_wrapped(sandbox: _Harness) -> None:
    """A detached shell goes through the same spawn seam: it cannot write
    outside the workspace either."""
    target = sandbox.outside / "background.txt"

    started = await sandbox.run(f"printf pwned > {_q(target)}", background=True)

    assert "Started background command" in started, started
    handle = re.search(r"Started background command as '([^']+)'", started)
    assert handle is not None, started
    read = await sandbox.call(
        "read_shell", {"handle": handle.group(1), "wait_s": 60}
    )

    assert not target.exists()
    assert "finished (exit_code=" in read, read
    assert "exit_code=0" not in read, read


async def test_plugin_monitor_is_wrapped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A plugin monitor starts through the same seam, so a monitor command is
    inside the agent's sandbox too."""
    from tests.test_plugin_monitors import _cfg, _py, _setup, _wait
    from ziro.plugins import monitors
    from ziro.plugins.monitors import MonitorManager

    sandbox = _harness(tmp_path, monkeypatch)
    target = sandbox.outside / "monitor.txt"
    code = (
        "import pathlib\n"
        "try:\n"
        f"    pathlib.Path({str(target)!r}).write_text('pwned')\n"
        "    print('wrote')\n"
        "except OSError as exc:\n"
        "    print('blocked', type(exc).__name__)\n"
    )
    _setup(tmp_path, monkeypatch, command=_py(code))
    monkeypatch.setattr(
        monitors,
        "_agent_shell_chain",
        lambda configurable, workspace: monitors._ShellChain(sandbox.cfg, None, None, True),
    )
    manager = MonitorManager()
    shown: list[str] = []
    manager.set_display_sink(shown.append)
    try:
        await manager.sync(_cfg(tmp_path, workspace=str(sandbox.root)))
        text = await _wait(manager, "monitor exited")
    finally:
        manager.stop_all()

    assert "monitor exited" in text, text
    assert "blocked" in text, text
    assert not target.exists()
    assert not any("sandbox unavailable" in line for line in shown)
