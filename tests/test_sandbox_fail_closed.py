"""F53 task 4: sandbox mode fails closed, and the shell/monitor paths agree.

With ``shell.mode: sandbox`` a command never falls back to the host: a backend
that cannot start (``resolve_backend``, ``ready`` or ``wrap``) makes the call
return ``Error: sandbox unavailable (<reason>). The command was not run.`` and
nothing is spawned. The tests fake the backend and the subprocess seam, so no
``srt`` install (nor ``socat``) is needed.

Every spawn path is covered: the bash interpreter, the host shell, a parsed
exec, the persistent session and the Windows job path all go through
``_spawn_shell``, which asks the backend before anything runs.
"""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
from typing import TYPE_CHECKING, cast

import pytest
from langchain_core.messages import ToolMessage

from ziro.sandbox.config import SandboxConfig
from ziro.sandbox.models import Availability, SandboxPolicy, SandboxUnavailable, Wrapped
from ziro.tools import shell as shell_mod
from ziro.tools import shell_audit
from ziro.tools.shell import make_shell_tool
from ziro.tools.shell_models import ShellConfig

if TYPE_CHECKING:
    from ziro.hooks.models import HookContext

_REASON = "srt is not installed; run: npm install -g @anthropic-ai/sandbox-runtime@0.0.83"


def _error(reason: str) -> str:
    return f"Error: sandbox unavailable ({reason}). The command was not run."


class _FakeBackend:
    """A backend whose ``ready``/``wrap`` answer the test dictates."""

    name = "srt"
    applies_policy = True

    def __init__(
        self, availability: Availability, *, wrap_error: str | None = None
    ) -> None:
        self._availability = availability
        self._wrap_error = wrap_error
        self.ready_calls: list[SandboxPolicy] = []
        self.wrap_calls: list[SandboxPolicy] = []

    def available(self) -> Availability:
        return self._availability

    async def ready(
        self, policy: SandboxPolicy, *, root: Path, scratch: str, env: dict[str, str]
    ) -> Availability:
        self.ready_calls.append(policy)
        return self._availability

    def wrap(
        self,
        argv: list[str],
        policy: SandboxPolicy,
        *,
        root: Path,
        cwd: str | None,
        scratch: str,
        env: dict[str, str],
    ) -> Wrapped:
        self.wrap_calls.append(policy)
        if self._wrap_error is not None:
            raise SandboxUnavailable(self._wrap_error)
        return Wrapped(list(argv), dict(env))


class _NoSpawn:
    """Records every subprocess spawn; a sandboxed path must never reach one."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.calls: list[tuple[object, ...]] = []

        async def _spawn(*argv: object, **_kwargs: object) -> object:
            self.calls.append(argv)
            raise AssertionError(f"a sandboxed command spawned bare: {argv!r}")

        monkeypatch.setattr(asyncio, "create_subprocess_exec", _spawn)
        monkeypatch.setattr(asyncio, "create_subprocess_shell", _spawn)


def _sandbox_cfg(**overrides: object) -> ShellConfig:
    return ShellConfig.model_validate({
        "enabled": True,
        "mode": "sandbox",
        "sandbox": {"backend": "srt"},
        **overrides,
    })


def _run_shell(
    cfg: ShellConfig, *, command: str = "echo hi", background: bool = False,
    thread_id: str | None = None,
) -> str:
    tool = make_shell_tool(cfg)[0]
    configurable: dict[str, object] = {}
    if thread_id is not None:
        configurable["thread_id"] = thread_id
    result = asyncio.run(
        tool.ainvoke(
            {
                "type": "tool_call",
                "name": "run_shell",
                "id": "t1",
                "args": {"command": command, "background": background},
            },
            config={"configurable": configurable},
        )
    )
    return result.content if hasattr(result, "content") else str(result)


def _user_agent(agent_id: str, body: str) -> Path:
    """An agent folder in the (per-test) user layer, with ``settings.yaml``."""
    root = Path(os.environ["ZIRO_HOME"]) / "agents" / agent_id
    root.mkdir(parents=True, exist_ok=True)
    (root / "settings.yaml").write_text(body, encoding="utf-8")
    return root


# --- the run_shell paths ---------------------------------------------------------


def test_unavailable_returns_error_and_spawns_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    backend = _FakeBackend(Availability(False, _REASON, ()))
    monkeypatch.setattr(shell_mod, "resolve_backend", lambda cfg: backend)
    no_spawn = _NoSpawn(monkeypatch)

    out = _run_shell(_sandbox_cfg())

    assert out == _error(_REASON)
    assert "[error:" not in out and not out.startswith("[blocked:")
    assert no_spawn.calls == []
    assert backend.wrap_calls == []
    assert len(backend.ready_calls) == 1
    policy = backend.ready_calls[0]
    assert policy.write_roots  # the workspace, resolved
    assert all(Path(root).is_absolute() for root in policy.write_roots)
    assert policy.network == "off"


def test_probe_failure_never_runs_command(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A live probe that fails is a refusal on this and every later call."""
    from tests.srt_support import _Toolchain
    from ziro.sandbox import policy as policy_mod
    from ziro.sandbox.backends.srt import SrtBackend

    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("ZIRO_HOME", str(home))
    monkeypatch.setattr(policy_mod, "_swept", True)
    monkeypatch.setattr(shell_mod, "process_scratch", lambda: tmp_path / "proc-scratch")
    toolchain = _Toolchain(
        monkeypatch, probe_rc=1, probe_stderr="Error: Sandbox dependencies not available\n"
    )
    backend = SrtBackend(home)
    monkeypatch.setattr(shell_mod, "resolve_backend", lambda cfg: backend)
    no_spawn = _NoSpawn(monkeypatch)
    cfg = _sandbox_cfg()

    first = _run_shell(cfg)

    assert first.startswith("Error: sandbox unavailable (srt could not start the probe (exit 1)")
    assert "Sandbox dependencies not available" in first
    assert first.endswith(". The command was not run.")
    assert len(toolchain.probes) == 1

    second = _run_shell(cfg)

    assert second == first
    assert len(toolchain.probes) == 2  # a failure is not cached: every later call re-probes
    assert no_spawn.calls == []


def test_background_shell_refuses(monkeypatch: pytest.MonkeyPatch) -> None:
    backend = _FakeBackend(Availability(False, _REASON, ()))
    monkeypatch.setattr(shell_mod, "resolve_backend", lambda cfg: backend)
    no_spawn = _NoSpawn(monkeypatch)

    out = _run_shell(_sandbox_cfg(), background=True, thread_id="sandbox-bg")

    assert out == _error(_REASON)
    assert no_spawn.calls == []
    assert shell_mod._BG.get("sandbox-bg") in (None, {})


@pytest.mark.parametrize(
    "overrides",
    [
        pytest.param({"interpreter": "bash"}, id="bash"),
        pytest.param({"interpreter": "host", "use_shell": True}, id="host-use-shell"),
        pytest.param({"interpreter": "host", "use_shell": False}, id="host-exec"),
        pytest.param({"interpreter": "bash", "session": "persistent"}, id="persistent"),
        pytest.param({"interpreter": "host", "use_shell": True, "confine": True}, id="confine"),
    ],
)
def test_every_spawn_path_goes_through_backend(
    monkeypatch: pytest.MonkeyPatch, overrides: dict[str, object]
) -> None:
    """No path spawns the bare command: ``wrap`` is asked first, and its refusal
    is the exact fail-closed text."""
    reason = "the policy could not be wrapped"
    backend = _FakeBackend(Availability(True, "", ()), wrap_error=reason)
    monkeypatch.setattr(shell_mod, "resolve_backend", lambda cfg: backend)
    no_spawn = _NoSpawn(monkeypatch)

    out = _run_shell(_sandbox_cfg(**overrides))

    assert out == _error(reason)
    assert no_spawn.calls == []
    assert backend.ready_calls and backend.wrap_calls


class _AsWindows:
    """``shell_mod.os`` with ``name == "nt"``, so the job branch runs on any OS."""

    name = "nt"

    def __getattr__(self, attr: str) -> object:
        return getattr(os, attr)


def test_the_windows_job_path_also_asks_the_backend(monkeypatch: pytest.MonkeyPatch) -> None:
    """``spawn_with_config(own_job=True)`` (the monitor path) goes through the
    same ``_spawn_shell``: a refusal raises before any process starts."""
    reason = "the policy could not be wrapped"
    backend = _FakeBackend(Availability(True, "", ()), wrap_error=reason)
    monkeypatch.setattr(shell_mod, "resolve_backend", lambda cfg: backend)
    no_spawn = _NoSpawn(monkeypatch)
    # Take the ``os.name == "nt"`` branch of spawn_with_config on any OS.
    monkeypatch.setattr(shell_mod, "os", _AsWindows())

    async def _spawn() -> SandboxUnavailable:
        with pytest.raises(SandboxUnavailable) as caught:
            await shell_mod.spawn_with_config(
                _sandbox_cfg(),
                "echo hi",
                root=Path(shell_mod.WORKSPACE_ROOT),
                cwd=None,
                argv=[],
                env={"PATH": "/usr/bin"},
                own_job=True,
            )
        return caught.value

    error = asyncio.run(_spawn())

    assert error.reason == reason
    assert no_spawn.calls == []
    assert backend.ready_calls and backend.wrap_calls


# --- monitors --------------------------------------------------------------------


def _monitor_chain(monkeypatch: pytest.MonkeyPatch, cfg: ShellConfig) -> None:
    from ziro.plugins import monitors

    monkeypatch.setattr(
        monitors, "_agent_shell_chain",
        lambda configurable, workspace: monitors._ShellChain(cfg, None, None, True),
    )


def test_monitor_refuses(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from tests.monitor_support import _bash_or_skip, _cfg, _setup
    from ziro.plugins import monitors

    _bash_or_skip()
    reason = "the policy could not be wrapped"
    backend = _FakeBackend(Availability(True, "", ()), wrap_error=reason)
    monkeypatch.setattr(shell_mod, "resolve_backend", lambda cfg: backend)
    no_spawn = _NoSpawn(monkeypatch)
    _monitor_chain(monkeypatch, _sandbox_cfg())
    _setup(tmp_path, monkeypatch, command="echo hi")
    mgr = monitors.MonitorManager()
    shown: list[str] = []
    mgr.set_display_sink(shown.append)
    try:
        asyncio.run(mgr.sync(_cfg(tmp_path)))
    finally:
        mgr.stop_all()

    assert no_spawn.calls == []
    assert mgr._running == []
    assert shown == [_error(reason)]  # the same text run_shell returns
    assert backend.wrap_calls


def test_monitor_bad_config_refuses(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A shell/sandbox section that fails to load is a refusal, never the
    permissive ``ShellConfig(enabled=True)`` fallback."""
    from tests.monitor_support import _cfg, _setup
    from ziro.plugins import monitors

    agent = "sandbox-broken"
    _user_agent(agent, (
        "shell:\n  enabled: true\n  mode: sandbox\n"
        "sandbox:\n  backend: srt\n  extra_write_roots:\n  - relative/path\n"
    ))
    chain = monitors._agent_shell_chain({"agent_id": agent}, tmp_path)

    assert chain.shell_cfg.enabled is False
    assert chain.refusal == "the agent's shell config could not be loaded"
    decision, _action = monitors._shell_gate_verdict("echo hi", tmp_path, chain=chain)
    assert decision.allow is False
    assert decision.reason == "the agent's shell config could not be loaded"

    no_spawn = _NoSpawn(monkeypatch)
    _setup(tmp_path, monkeypatch, command="echo hi")
    monkeypatch.setattr(monitors, "_agent_shell_chain", lambda configurable, workspace: chain)
    mgr = monitors.MonitorManager()
    shown: list[str] = []
    mgr.set_display_sink(shown.append)
    try:
        asyncio.run(mgr.sync(_cfg(tmp_path)))
    finally:
        mgr.stop_all()

    assert no_spawn.calls == []
    assert mgr._running == []
    assert shown and "shell config could not be loaded" in shown[0]


# --- the audit log ---------------------------------------------------------------


class _Ctx:
    def __init__(
        self, *, tool_result: str | ToolMessage, config: dict[str, object] | None = None
    ) -> None:
        self.tool_name = "run_shell"
        self.tool_args = {"command": "echo hi", "cwd": None}
        self.tool_result = tool_result
        self.config = config or {}


def _hook_ctx(ctx: _Ctx) -> "HookContext":
    """The audit hooks only read attributes, so a stand-in is enough."""
    return cast("HookContext", ctx)


def _audit_file(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    path = tmp_path / "shell-audit.jsonl"
    monkeypatch.setattr(shell_audit, "_AUDIT_DIR", tmp_path)
    monkeypatch.setattr(shell_audit, "_AUDIT_FILE", path)
    return path


def test_audit_outcome_sandbox_unavailable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = _audit_file(monkeypatch, tmp_path)

    shell_audit.log_outcome(_hook_ctx(_Ctx(tool_result=_error(_REASON))))

    record = json.loads(path.read_text(encoding="utf-8").strip())
    assert record["outcome"] == "sandbox_unavailable"
    assert record["exit_code"] is None


def test_audit_records_sandbox_name(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    home = Path(os.environ["ZIRO_HOME"])
    _user_agent("audit-srt", "shell:\n  enabled: true\n  mode: sandbox\nsandbox:\n  backend: srt\n")
    _user_agent("audit-template", (
        "shell:\n  enabled: true\n  mode: sandbox\n  sandbox_launcher: wsl -e bash -lc\n"
    ))
    _user_agent("audit-host", "shell:\n  enabled: true\n  mode: host\n")
    assert home.is_dir()

    path = _audit_file(monkeypatch, tmp_path)
    shell_audit.log_intent(_hook_ctx(_Ctx(tool_result="", config={"agent_id": "audit-srt"})))
    intent = json.loads(path.read_text(encoding="utf-8").strip())
    assert intent["sandbox"] == "srt"

    shell_audit.log_outcome(_hook_ctx(_Ctx(
        tool_result=ToolMessage(content="exit_code=0", tool_call_id="x"),
        config={"agent_id": "audit-template"},
    )))
    outcome = json.loads(path.read_text(encoding="utf-8").splitlines()[-1])
    assert outcome["sandbox"] == "template"

    shell_audit.log_intent(_hook_ctx(_Ctx(tool_result="", config={"agent_id": "audit-host"})))
    assert json.loads(path.read_text(encoding="utf-8").splitlines()[-1])["sandbox"] is None

    shell_audit.log_intent(_hook_ctx(_Ctx(tool_result="", config={"agent_id": "no-such-agent-xyz"})))
    assert json.loads(path.read_text(encoding="utf-8").splitlines()[-1])["sandbox"] is None


def test_an_oserror_building_the_policy_is_the_sandbox_message(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """process_scratch/build_policy touch the disk; a failure there still fails
    closed with the exact sandbox text, not a generic ``[error: ...]``."""
    backend = _FakeBackend(Availability(True, "", ()))
    monkeypatch.setattr(shell_mod, "resolve_backend", lambda cfg: backend)

    def boom() -> Path:
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(shell_mod, "process_scratch", boom)
    no_spawn = _NoSpawn(monkeypatch)

    out = _run_shell(_sandbox_cfg())

    assert out.startswith("Error: sandbox unavailable (") and "No space left" in out
    assert out.endswith(". The command was not run.")
    assert no_spawn.calls == [] and backend.ready_calls == []


def test_a_symlink_loop_building_the_policy_is_the_sandbox_message(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Python < 3.13 raises RuntimeError (not OSError) for a symlink loop in
    Path.resolve(); it still gets the sandbox text and spawns nothing."""
    backend = _FakeBackend(Availability(True, "", ()))
    monkeypatch.setattr(shell_mod, "resolve_backend", lambda cfg: backend)

    def loop(*_a: object, **_k: object) -> object:
        raise RuntimeError("Symlink loop from '/w/loop'")

    monkeypatch.setattr(shell_mod, "build_policy", loop)
    no_spawn = _NoSpawn(monkeypatch)

    out = _run_shell(_sandbox_cfg())

    assert out.startswith("Error: sandbox unavailable (") and "Symlink loop" in out
    assert no_spawn.calls == [] and backend.ready_calls == []


def test_a_refused_background_shell_leaves_no_output_files(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    backend = _FakeBackend(Availability(False, _REASON, ()))
    monkeypatch.setattr(shell_mod, "resolve_backend", lambda cfg: backend)
    _NoSpawn(monkeypatch)

    out = _run_shell(
        _sandbox_cfg(persist_background=True), background=True, thread_id="sandbox-bg-files"
    )

    assert out == _error(_REASON)
    scratch = shell_mod.resolve_scratch_dir("sandbox-bg-files", None)
    assert list((scratch / "bg").glob("*")) == []
