"""Tests for F10 Shell Execution.

Phase 1 — pure, offline (no process spawned): ShellGate verdicts, the
ShellConfig validator, the source-level output cap, env scrubbing, and per-file
config fallback. Later phases add tool-body, registration, and sandbox tests.
"""

from __future__ import annotations

import asyncio
import os
import sys
import tempfile

import pytest

from ziro.tools.shell import ShellGate, _cap_shell_output, _scrub_env, make_shell_tool
from ziro.sandbox.config import SandboxConfig
from ziro.tools.shell_models import GateDecision, ShellConfig


# --------------------------------------------------------------------------- #
# ShellConfig
# --------------------------------------------------------------------------- #
def test_shell_config_defaults_off():
    cfg = ShellConfig()
    assert cfg.enabled is False
    assert cfg.mode == "host"
    assert cfg.use_shell is True
    assert cfg.timeout_s > 0
    # Shipped hardened denylist is present in the effective set by default.
    assert cfg.deny == []  # field holds only per-agent EXTENSIONS
    assert any("sudo" in p for p in cfg.effective_deny)
    assert any("rm" in p for p in cfg.effective_deny)


def test_shell_config_sandbox_without_launcher_is_valid():
    # F53: the launcher is the template backend's requirement; without one the
    # config resolves to the srt backend, so staging it needs no launcher.
    cfg = ShellConfig(enabled=True, mode="sandbox")  # no sandbox_launcher
    assert cfg.mode == "sandbox" and cfg.sandbox.backend is None


def test_shell_config_sandbox_disabled_does_not_validate_launcher():
    # Off → no launcher requirement (you can stage a sandbox config before enabling).
    cfg = ShellConfig(enabled=False, mode="sandbox")
    assert cfg.mode == "sandbox"


def test_shell_config_sandbox_with_launcher_ok():
    cfg = ShellConfig(
        enabled=True, mode="sandbox", sandbox_launcher="wsl -e bash -lc"
    )
    assert cfg.sandbox_launcher == "wsl -e bash -lc"


# --------------------------------------------------------------------------- #
# load_shell_config — per-file fallback (mirrors load_webfetch_config)
# --------------------------------------------------------------------------- #
def test_load_shell_config_missing_file_yields_disabled():
    from ziro.core.config import load_shell_config

    cfg = load_shell_config("definitely_missing_shell_policy.yaml")
    assert isinstance(cfg, ShellConfig)
    assert cfg.enabled is False


def test_load_shell_config_reads_file():
    from ziro.core.config import load_shell_config

    with tempfile.NamedTemporaryFile(
        "w", suffix=".yaml", delete=False, encoding="utf-8"
    ) as f:
        f.write("enabled: true\ntimeout_s: 7\n")
        path = f.name
    try:
        cfg = load_shell_config(path)
        assert cfg.enabled is True
        assert cfg.timeout_s == 7
    finally:
        os.unlink(path)


def test_profile_load_shell_config_default_on():
    from ziro.core.agent_profiles import get_agent_profile

    cfg = get_agent_profile("default").load_shell_config()
    assert isinstance(cfg, ShellConfig)
    assert cfg.enabled is True


# --------------------------------------------------------------------------- #
# ShellGate.check — pure verdicts, no process spawned
# --------------------------------------------------------------------------- #
def _gate(**kw) -> ShellGate:
    return ShellGate(ShellConfig(enabled=True, **kw))


def test_gate_disabled_always_denies():
    d = ShellGate(ShellConfig(enabled=False)).check("echo hi", None)
    assert d.allow is False
    assert "disabled" in d.reason


def test_gate_empty_command_denied():
    d = _gate().check("   ", None)
    assert d.allow is False
    assert "empty" in d.reason


def test_gate_allow_all_when_empty_allowlist():
    d = _gate().check("echo hello", None)
    assert d.allow is True
    assert d.resolved_cwd  # resolves to project root


def test_gate_denylist_wins_over_allow_all():
    d = _gate().check("sudo rm -rf /", None)
    assert d.allow is False
    assert "deny pattern" in d.reason


def test_gate_nonempty_allowlist_requires_match():
    g = _gate(allow=[r"^git\b"])
    assert g.check("git status", None).allow is True
    assert g.check("echo nope", None).allow is False


def test_gate_per_agent_deny_adds_to_defaults():
    # A user deny is additive; the shipped defaults still apply.
    g = _gate(deny=[r"\bcurl\b"])
    assert g.check("curl http://x", None).allow is False  # user pattern
    assert g.check("sudo ls", None).allow is False  # shipped default still there


def test_gate_confine_denies_cwd_escape():
    g = _gate(confine=True)
    d = g.check("echo hi", cwd="../../..")
    assert d.allow is False
    assert "escapes confinement" in d.reason


def test_gate_no_confine_allows_outside_cwd_if_exists():
    # Without confine, an existing parent dir is permitted.
    g = _gate(confine=False)
    d = g.check("echo hi", cwd="..")
    assert d.allow is True


def test_gate_nonexistent_cwd_denied():
    g = _gate()
    d = g.check("echo hi", cwd="no_such_dir_zzz")
    assert d.allow is False
    assert "does not exist" in d.reason


def test_gate_parses_argv_for_exec_path():
    # F27: argv is parsed only on the host EXEC path (interpreter=host, use_shell=False).
    g = ShellGate(ShellConfig(enabled=True, interpreter="host", use_shell=False))
    d = g.check("echo hello world", None)
    assert d.allow is True
    assert d.argv == ["echo", "hello", "world"]


def test_gate_unparseable_command_denied_on_exec_path():
    g = ShellGate(ShellConfig(enabled=True, interpreter="host", use_shell=False))
    d = g.check('echo "unterminated', None)
    assert d.allow is False
    assert "unparseable" in d.reason


def test_gate_bash_interpreter_skips_argv_parse():
    # F27: interpreter=bash hands the raw command to bash; the gate does not pre-parse
    # argv, so an "unparseable" (for shlex) command is NOT denied at the gate.
    g = ShellGate(ShellConfig(enabled=True, interpreter="bash"))
    d = g.check("cat <<'PY' > f.py\nx = 'a'\nPY", None)
    assert d.allow is True
    assert d.argv == []


# --------------------------------------------------------------------------- #
# _cap_shell_output — byte-bounded, marker on truncation
# --------------------------------------------------------------------------- #
def test_cap_under_limit_unchanged():
    text, truncated = _cap_shell_output("short", 100)
    assert text == "short"
    assert truncated is False


def test_cap_over_limit_truncates_with_marker():
    big = "x" * 1000
    text, truncated = _cap_shell_output(big, 100)
    assert truncated is True
    assert "truncated" in text
    assert len(text.encode("utf-8")) < len(big) + 200  # head + marker only


def test_the_tail_read_is_bounded_at_the_source(tmp_path):
    """The READ is bounded, not only the returned text.

    A flooding producer never moves its whole output into the heap: at most
    ``max_bytes`` are read from the offset and the offset advances by what was
    actually read, so the rest of the delta is left for the next read."""
    from ziro.tools.shell import _tail_file

    f = tmp_path / "out.txt"
    f.write_text("x" * 1000, encoding="utf-8")
    text, offset = _tail_file(f, 0, 100)
    assert text == "x" * 100 and offset == 100
    # the rest of the delta is left for the next read (nothing is lost)
    text2, offset2 = _tail_file(f, offset, 100)
    assert text2 == "x" * 100 and offset2 == 200
    # an unbounded read still reads everything (read_all)
    text3, offset3 = _tail_file(f, 0)
    assert len(text3) == 1000 and offset3 == 1000


# --------------------------------------------------------------------------- #
# _scrub_env — only passthrough vars reach the child
# --------------------------------------------------------------------------- #
def test_scrub_env_excludes_secret():
    os.environ["SHELL_TEST_SECRET"] = "topsecret"
    os.environ["PATH"] = os.environ.get("PATH", "/usr/bin")
    try:
        env = _scrub_env(["PATH"])
        assert "PATH" in env
        assert "SHELL_TEST_SECRET" not in env
    finally:
        del os.environ["SHELL_TEST_SECRET"]


# --------------------------------------------------------------------------- #
# Bootstrap registration gate (Phase 2)
# --------------------------------------------------------------------------- #
class _NullStore:
    """Minimal stand-in; build_local_registry only needs it for memory tools."""

    def __getattr__(self, _name):  # pragma: no cover - never called in this path
        raise AttributeError


def _registry_with_shell(enabled: bool):
    from ziro.tools.bootstrap import build_local_registry

    class _Profile:
        agent_id = "test"

        def load_fs_config(self):
            from ziro.fs.models import FsConfig

            return FsConfig()

        def load_memory_config(self):
            from ziro.memory.models import MemoryConfig

            return MemoryConfig()

        def load_attachment_config(self):
            from ziro.io.attachments import AttachmentConfig

            return AttachmentConfig()

        def load_shell_config(self):
            return ShellConfig(enabled=enabled)

        def load_handoff_config(self):
            from ziro.handoff.models import HandoffConfig

            return HandoffConfig(enabled=False)

        def load_webfetch_config(self):
            from ziro.webfetch.models import WebFetchConfig

            return WebFetchConfig(enabled=False)

        def load_websearch_config(self):
            from ziro.websearch.models import WebSearchConfig

            return WebSearchConfig(enabled=False)

        def load_clarify_config(self):
            from ziro.clarify.models import ClarifyConfig

            return ClarifyConfig(enabled=False)

        def load_system_info_config(self):
            from ziro.tools.system_info_models import SystemInfoConfig

            return SystemInfoConfig(enabled=False)

        def load_modes_config(self):
            from ziro.modes.models import ModesConfig

            return ModesConfig(enabled=False)

    from langgraph.store.memory import InMemoryStore

    return build_local_registry(InMemoryStore(), profile=_Profile())


def test_shell_not_registered_when_disabled():
    reg = _registry_with_shell(enabled=False)
    names = [d.qualified_name for d in reg.all_descriptors()]
    assert "shell:run_shell" not in names


def test_shell_registered_when_enabled():
    reg = _registry_with_shell(enabled=True)
    names = [d.qualified_name for d in reg.all_descriptors()]
    assert "shell:run_shell" in names


# --------------------------------------------------------------------------- #
# Tool body — real (host) execution (Phase 2)
# --------------------------------------------------------------------------- #
def _run_shell_tool(cfg: ShellConfig, command: str, cwd: str | None = None) -> str:
    run_shell = make_shell_tool(cfg)[0]
    # InjectedToolArg config is supplied via ainvoke's full tool-call envelope;
    # the tool_call form yields a ToolMessage, so return its string content.
    msg = asyncio.run(
        run_shell.ainvoke(
            {
                "type": "tool_call",
                "name": "run_shell",
                "id": "t1",
                "args": {"command": command, "config": {"configurable": {}}},
            }
        )
    )
    return msg.content if hasattr(msg, "content") else str(msg)


def test_tool_body_captures_exit_code_and_stdout():
    # Use the running interpreter — portable across Windows/POSIX.
    cmd = f'"{sys.executable}" -c "print(\'hello-shell\')"'
    out = _run_shell_tool(ShellConfig(enabled=True), cmd)
    assert "exit_code=0" in out
    assert "hello-shell" in out


def test_tool_body_blocked_returns_marker_no_spawn():
    out = _run_shell_tool(ShellConfig(enabled=True), "sudo rm -rf /")
    assert out.startswith("[blocked:")
    assert "deny pattern" in out


def test_tool_body_disabled_blocks():
    out = _run_shell_tool(ShellConfig(enabled=False), "echo hi")
    assert out.startswith("[blocked:")
    assert "disabled" in out


def test_tool_body_timeout_kills_and_marks():
    cmd = f'"{sys.executable}" -c "import time; time.sleep(5)"'
    out = _run_shell_tool(ShellConfig(enabled=True, timeout_s=0.5), cmd)
    assert out.startswith("[timeout:")


def test_tool_body_nonzero_exit_captured():
    cmd = f'"{sys.executable}" -c "import sys; sys.exit(3)"'
    out = _run_shell_tool(ShellConfig(enabled=True), cmd)
    assert "exit_code=3" in out


# --------------------------------------------------------------------------- #
# Audit hooks (Phase 3)
# --------------------------------------------------------------------------- #
class _Ctx:
    """Minimal HookContext stand-in (the real one is a pydantic model)."""

    def __init__(self, tool_name, tool_args=None, tool_result=None, config=None):
        self.tool_name = tool_name
        self.tool_args = tool_args
        self.tool_result = tool_result
        self.config = config or {}


def _read_audit_lines(monkeypatch, tmp_path):
    import ziro.tools.shell_audit as audit

    f = tmp_path / "shell-audit.jsonl"
    monkeypatch.setattr(audit, "_AUDIT_DIR", tmp_path)
    monkeypatch.setattr(audit, "_AUDIT_FILE", f)
    return audit, f


def test_audit_log_intent_writes_record(monkeypatch, tmp_path):
    import json as _json

    audit, f = _read_audit_lines(monkeypatch, tmp_path)
    ctx = _Ctx(
        "run_shell",
        tool_args={"command": "echo hi", "cwd": None},
        config={"user_id": "u", "agent_id": "researcher", "thread_id": "t"},
    )
    assert audit.log_intent(ctx) is None  # never gates
    rec = _json.loads(f.read_text(encoding="utf-8").strip())
    assert rec["phase"] == "intent"
    assert rec["command"] == "echo hi"
    assert rec["agent_id"] == "researcher"


def test_audit_log_outcome_classifies_and_parses_exit(monkeypatch, tmp_path):
    import json as _json

    from langchain_core.messages import ToolMessage

    audit, f = _read_audit_lines(monkeypatch, tmp_path)
    result = ToolMessage(content="exit_code=0\nstdout:\nhi", tool_call_id="x")
    ctx = _Ctx("run_shell", tool_args={"command": "echo hi"}, tool_result=result)
    audit.log_outcome(ctx)
    rec = _json.loads(f.read_text(encoding="utf-8").strip())
    assert rec["phase"] == "outcome"
    assert rec["outcome"] == "ran"
    assert rec["exit_code"] == 0


def test_audit_log_outcome_records_blocked(monkeypatch, tmp_path):
    import json as _json

    audit, f = _read_audit_lines(monkeypatch, tmp_path)
    ctx = _Ctx("run_shell", tool_result="[blocked: matched deny pattern: ...]")
    audit.log_outcome(ctx)
    rec = _json.loads(f.read_text(encoding="utf-8").strip())
    assert rec["outcome"] == "blocked"
    assert rec["exit_code"] is None


# --------------------------------------------------------------------------- #
# Sandbox executor — stub launcher (Phase 4)
# --------------------------------------------------------------------------- #
def test_sandbox_validator_blocks_template_without_launcher():
    with pytest.raises(ValueError):
        ShellConfig(enabled=True, mode="sandbox", sandbox=SandboxConfig(backend="template"))


def test_sandbox_executor_wraps_command_in_bash(tmp_path):
    # F27: the sandbox executor runs `launcher + bash -lc <command>` so a real shell
    # inside the container interprets the command (pipes/redirects/heredocs). The stub
    # launcher echoes the argv it received; it should be ["bash", "-lc", <command>].
    script = tmp_path / "stub_launcher.py"
    script.write_text(
        "import sys; print('LAUNCHED', '|'.join(sys.argv[1:]))", encoding="utf-8"
    )
    # Unquoted tokens: nonposix shlex.split preserves quote chars literally, so the
    # real sandbox templates (and this stub) use bare, space-delimited tokens.
    stub = f"{sys.executable} {script}"
    cfg = ShellConfig(enabled=True, mode="sandbox", sandbox_launcher=stub)
    out = _run_shell_tool(cfg, "echo hello world")
    assert "exit_code=0" in out
    assert "LAUNCHED" in out
    # command handed verbatim to bash -lc after the launcher prefix
    assert "bash|-lc|echo hello world" in out


# --------------------------------------------------------------------------- #
# F27 — bash-parity interpreter
# --------------------------------------------------------------------------- #
import shutil  # noqa: E402

from ziro.tools.shell import _resolve_bash  # noqa: E402

_HAS_BASH = shutil.which("bash") is not None


def test_resolve_bash_uses_bash_path_override():
    assert _resolve_bash(ShellConfig(interpreter="bash", bash_path="/opt/bash")) == [
        "/opt/bash",
        "-lc",
    ]


def test_resolve_bash_posix_default():
    if os.name == "nt":
        pytest.skip("POSIX-only assertion")
    prefix = _resolve_bash(ShellConfig(interpreter="bash"))
    assert prefix[-1] == "-lc" and prefix[0].endswith("bash")


@pytest.mark.skipif(not _HAS_BASH, reason="bash not on PATH")
def test_bash_interpreter_roundtrips_nested_quotes(tmp_path):
    """The test-92 reproduction: a heredoc writing a file whose contents contain
    nested single/double quotes round-trips byte-for-byte through bash -lc — the
    exact thing that failed under cmd.exe."""
    # Run inside tmp_path (workdir) and redirect to a RELATIVE name — a Windows
    # absolute path (backslashes) would be mangled by bash's escape handling, which
    # is exactly why the model must reason in one POSIX contract.
    target = tmp_path / "build_pdf.py"
    body = "x = 'hello'\nprint(f\"{x}\")\n"
    heredoc = f"cat > build_pdf.py <<'PY'\n{body}PY\n"
    out = _run_shell_tool(
        ShellConfig(enabled=True, interpreter="bash", workdir=str(tmp_path)), heredoc
    )
    assert "exit_code=0" in out
    assert target.read_text() == body


@pytest.mark.skipif(not _HAS_BASH, reason="bash not on PATH")
def test_bash_interpreter_strips_crlf(tmp_path):
    out = _run_shell_tool(
        ShellConfig(enabled=True, interpreter="bash"), r"printf 'a\r\nb\r\n'"
    )
    assert "exit_code=0" in out
    assert "\r" not in out
    assert "a\nb" in out


# --------------------------------------------------------------------------- #
# F27 Phase 4 — persistent bash session
# --------------------------------------------------------------------------- #
from ziro.tools.shell import (  # noqa: E402
    _to_bash_path,
    close_all_bash_sessions,
    close_bash_session,
)


def test_to_bash_path_converts_windows_drive():
    if os.name == "nt":
        assert _to_bash_path(r"C:\Users\me\proj") == "/c/Users/me/proj"
    else:
        assert _to_bash_path("/home/me/proj") == "/home/me/proj"


async def _drive_persistent(
    cfg: ShellConfig, commands: list[str], thread_id: str, close_between: int = -1
) -> list[str]:
    """Drive a sequence of run_shell calls in ONE event loop (a persistent bash
    process is bound to the loop it was spawned in — exactly the turn's single loop
    in production). Optionally close the session after index ``close_between`` to
    exercise teardown. Cleans up inside the loop to avoid GC-after-loop noise."""
    run_shell = make_shell_tool(cfg)[0]
    outs: list[str] = []
    for i, command in enumerate(commands):
        # thread_id rides the AMBIENT RunnableConfig (2nd ainvoke arg) — a config-typed
        # tool param is injected from there, not from the tool-call args. This mirrors
        # how DynamicToolNode invokes the tool in production.
        msg = await run_shell.ainvoke(
            {
                "type": "tool_call",
                "name": "run_shell",
                "id": f"t{i}",
                "args": {"command": command},
            },
            config={"configurable": {"thread_id": thread_id}},
        )
        outs.append(msg.content if hasattr(msg, "content") else str(msg))
        if i == close_between:
            close_bash_session(thread_id)
    close_bash_session(thread_id)
    return outs


@pytest.mark.skipif(not _HAS_BASH, reason="bash not on PATH")
def test_persistent_session_keeps_state_across_calls(tmp_path):
    """cd + exported vars persist across two separate run_shell calls on the same
    thread — the Claude-Code 'the shell remembers' behavior."""
    cfg = ShellConfig(
        enabled=True, interpreter="bash", session="persistent", workdir=str(tmp_path)
    )
    out1, out2 = asyncio.run(
        _drive_persistent(
            cfg,
            ["export DA_MARKER=42; cd /", "echo cwd=$(pwd); echo marker=$DA_MARKER"],
            "persist-test-1",
        )
    )
    assert "exit_code=0" in out1
    # Second call: the var + cwd survive because it's the same bash process.
    assert "exit_code=0" in out2
    assert "marker=42" in out2
    assert "cwd=/" in out2


@pytest.mark.skipif(not _HAS_BASH, reason="bash not on PATH")
def test_persistent_session_reports_exit_code(tmp_path):
    cfg = ShellConfig(
        enabled=True, interpreter="bash", session="persistent", workdir=str(tmp_path)
    )
    (out,) = asyncio.run(_drive_persistent(cfg, ["false"], "persist-test-2"))
    assert "exit_code=1" in out


@pytest.mark.skipif(not _HAS_BASH, reason="bash not on PATH")
def test_persistent_session_teardown_resets_state(tmp_path):
    """After close_bash_session, a fresh session does NOT see the old var."""
    cfg = ShellConfig(
        enabled=True, interpreter="bash", session="persistent", workdir=str(tmp_path)
    )
    _, out2 = asyncio.run(
        _drive_persistent(
            cfg,
            ["export DA_GONE=1", "echo val=[${DA_GONE:-unset}]"],
            "persist-test-3",
            close_between=0,  # kill the session after the first call
        )
    )
    assert "val=[unset]" in out2


@pytest.mark.skipif(not _HAS_BASH, reason="bash not on PATH")
def test_persistent_session_survives_stop_midcommand(tmp_path):
    """A /stop that cancels a turn mid-run_shell must not poison the persistent
    session. Repro of "stop stopped working": the cancel worked, but the orphaned
    bash child kept running and the NEXT turn read the interrupted command's output
    (session desynced) — so the "stopped" command's output kept bleeding through.
    After the fix, the interrupted session is torn down and the next call is clean."""
    cfg = ShellConfig(
        enabled=True, interpreter="bash", session="persistent", workdir=str(tmp_path)
    )
    run_shell = make_shell_tool(cfg)[0]
    tid = "persist-stop-1"

    async def _go() -> str:
        # Turn 1: a long command, cancelled mid-flight (exactly what /stop does — the
        # tool node lets CancelledError propagate out of run_shell.ainvoke).
        task = asyncio.ensure_future(
            run_shell.ainvoke(
                {"type": "tool_call", "name": "run_shell", "id": "t0",
                 "args": {"command": "sleep 5; echo FIRST"}},
                config={"configurable": {"thread_id": tid}},
            )
        )
        await asyncio.sleep(1.0)  # let it get into the bash read
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        # Turn 2: the next user turn reuses the SAME session (same thread_id).
        msg = await run_shell.ainvoke(
            {"type": "tool_call", "name": "run_shell", "id": "t1",
             "args": {"command": "echo SECOND"}},
            config={"configurable": {"thread_id": tid}},
        )
        return msg.content if hasattr(msg, "content") else str(msg)

    try:
        out = asyncio.run(_go())
    finally:
        close_bash_session(tid)
    assert "SECOND" in out       # turn 2 got its OWN output …
    assert "FIRST" not in out    # … not the interrupted command's stale output


def test_close_all_bash_sessions_is_safe_when_empty():
    close_all_bash_sessions()  # no sessions → no error


# --------------------------------------------------------------------------- #
# Background shell — run_shell(background=True) / read_shell / kill_shell
# --------------------------------------------------------------------------- #
def _bg_tools(cfg: ShellConfig):
    tools = {t.name: t for t in make_shell_tool(cfg)}
    return tools["run_shell"], tools["read_shell"], tools["kill_shell"]


async def _invoke(tool, args, tid, interactive=True):
    """``interactive`` defaults True, matching ``TurnRunner``'s own default
    (``getattr(self, "interactive", True)``) so these tests exercise the
    normal (TUI) session unless a test explicitly asks for headless."""
    msg = await tool.ainvoke(
        {"type": "tool_call", "name": tool.name, "id": "x", "args": args},
        config={"configurable": {"thread_id": tid, "interactive": interactive}},
    )
    return msg.content if hasattr(msg, "content") else str(msg)


@pytest.mark.skipif(not _HAS_BASH, reason="bash not on PATH")
def test_background_shell_runs_and_reports_output_and_exit(tmp_path):
    """run_shell(background=True) returns a handle immediately; read_shell follows
    the output live and reports the exit code once the command finishes."""
    cfg = ShellConfig(enabled=True, interpreter="bash", workdir=str(tmp_path))
    run_bg, read_bg, kill_bg = _bg_tools(cfg)
    tid = "bg-test-1"

    async def _go():
        started = await _invoke(
            run_bg,
            {"command": "echo LINE1; sleep 1; echo LINE2", "background": True},
            tid,
        )
        handle = started.split("'")[1]  # 'bg_1'
        # First read right after spawn: the sleep keeps it alive, so status is
        # 'running' (buffer may not yet hold LINE1 — the drain task fills it live).
        first = await _invoke(read_bg, {"handle": handle}, tid)
        # Reads are INCREMENTAL, so accumulate across polls until finished.
        acc, latest = first, first
        for _ in range(60):
            latest = await _invoke(read_bg, {"handle": handle}, tid)
            acc += "\n" + latest
            if "finished" in latest:
                break
            await asyncio.sleep(0.1)
        close_bash_session(tid)  # inside the loop → no GC-after-close warning
        return handle, first, acc

    handle, first, acc = asyncio.run(_go())
    assert handle == "bg_1"
    assert "running" in first  # still running on the first read (sleep in flight)
    # Both lines surfaced across the incremental reads, and it finished cleanly.
    assert "LINE1" in acc and "LINE2" in acc
    assert "finished (exit_code=0)" in acc


@pytest.mark.skipif(not _HAS_BASH, reason="bash not on PATH")
def test_background_shell_kill_stops_it(tmp_path):
    cfg = ShellConfig(enabled=True, interpreter="bash", workdir=str(tmp_path))
    run_bg, read_bg, kill_bg = _bg_tools(cfg)
    tid = "bg-test-2"

    async def _go():
        started = await _invoke(
            run_bg, {"command": "sleep 30", "background": True}, tid
        )
        handle = started.split("'")[1]
        killed = await _invoke(kill_bg, {"handle": handle}, tid)
        # handle is gone after kill
        gone = await _invoke(read_bg, {"handle": handle}, tid)
        return killed, gone

    killed, gone = asyncio.run(_go())
    assert "Killed" in killed
    assert "no such shell" in gone


def test_read_unknown_bg_handle_is_graceful():
    cfg = ShellConfig(enabled=True, interpreter="bash")
    _, read_bg, _ = _bg_tools(cfg)
    out = asyncio.run(_invoke(read_bg, {"handle": "bg_999"}, "bg-test-3"))
    assert "no such shell" in out


@pytest.mark.skipif(not _HAS_BASH, reason="bash not on PATH")
def test_background_shell_persists_output_to_file(tmp_path):
    """persist_background ⇒ bg output lands in <scratch>/bg/<handle>.out so a
    restarted process can tail it. (Durable bg shells, Phase 1.)"""
    from ziro.core.paths import resolve_scratch_dir

    cfg = ShellConfig(
        enabled=True, interpreter="bash", workdir=str(tmp_path), persist_background=True
    )
    run_bg, read_bg, _ = _bg_tools(cfg)
    tid = "bg-persist-1"

    async def _go():
        started = await _invoke(
            run_bg, {"command": "echo HELLO", "background": True}, tid
        )
        handle = started.split("'")[1]
        for _ in range(60):
            out = await _invoke(read_bg, {"handle": handle}, tid)
            if "finished" in out:
                break
            await asyncio.sleep(0.05)
        close_bash_session(tid)
        return handle

    handle = asyncio.run(_go())
    out_file = resolve_scratch_dir(tid, None) / "bg" / f"{handle}.out"
    assert out_file.exists()
    assert "HELLO" in out_file.read_text(encoding="utf-8")


def test_background_shell_no_file_when_persist_off(tmp_path):
    """persist_background off ⇒ no bg/ dir written (in-memory only, unchanged)."""
    from ziro.core.paths import resolve_scratch_dir

    cfg = ShellConfig(enabled=True, interpreter="bash", persist_background=False)
    run_bg, read_bg, _ = _bg_tools(cfg)
    tid = "bg-nopersist-1"
    if not _HAS_BASH:
        pytest.skip("bash not on PATH")

    async def _go():
        started = await _invoke(
            run_bg, {"command": "echo HI", "background": True}, tid
        )
        handle = started.split("'")[1]
        for _ in range(40):
            if "finished" in await _invoke(read_bg, {"handle": handle}, tid):
                break
            await asyncio.sleep(0.05)
        close_bash_session(tid)

    asyncio.run(_go())
    assert not (resolve_scratch_dir(tid, None) / "bg").exists()


# --------------------------------------------------------------------------- #
# BackgroundShell inline surface (spec 2026-07-27)
# --------------------------------------------------------------------------- #
async def _raw_bg(script: str):
    """Build a BackgroundShell straight from a subprocess, with no tool layer.
    Keeps these unit tests independent of the tool collapse in the next task.
    PIPE mode: stdout/stderr buffered in-memory."""
    import sys

    from ziro.tools.shell import BackgroundShell

    proc = await asyncio.create_subprocess_exec(
        sys.executable, "-c", script,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    return BackgroundShell(proc, "script", cap=16_000)


async def _raw_bg_file(script: str, tmp_path):
    """Build a FILE-mode BackgroundShell with output persisted to disk.
    Mimics the _spawn path in run_shell(background=True)."""
    import sys
    from pathlib import Path

    from ziro.tools.shell import BackgroundShell

    bg_dir = tmp_path / "bg"
    bg_dir.mkdir(parents=True, exist_ok=True)
    out_file = bg_dir / "test.out"
    err_file = bg_dir / "test.err"

    # Open files and redirect child's stdout/stderr straight to them
    out_fh = open(out_file, "ab")
    err_fh = open(err_file, "ab")
    try:
        proc = await asyncio.create_subprocess_exec(
            sys.executable, "-c", script,
            stdout=out_fh,
            stderr=err_fh,
        )
    finally:
        # Child has inherited its own fds; drop our copies
        out_fh.close()
        err_fh.close()

    # Create FILE-mode shell with meta so persist=True and _file_mode=True
    meta = {"handle": "test", "pid": proc.pid}
    return BackgroundShell(
        proc, "script", cap=16_000,
        out_file=out_file, err_file=err_file, meta=meta, bg_dir=bg_dir,
    )


def test_background_shell_wait_returns_exit_code_and_full_output():
    """wait() resolves only after the drains finish, so read_all() sees every
    byte the command wrote. This is what the inline path depends on."""

    async def _go():
        bg = await _raw_bg(
            "import sys; print('A'); print('B', file=sys.stderr); sys.exit(3)"
        )
        assert bg.detached is False, "a fresh shell is not detached until told"
        code = await bg.wait()
        out, err = await bg.read_all(16_000)
        return code, out, err, bg.exit_code

    code, out, err, prop = asyncio.run(_go())
    assert code == 3 and prop == 3
    assert "A" in out
    assert "B" in err


def test_background_shell_wait_survives_caller_timeout():
    """A wait_for() timeout around wait() must NOT kill the run. This is the
    escalation path: the caller stops waiting, the process keeps going."""

    async def _go():
        bg = await _raw_bg("import time; time.sleep(2); print('DONE')")
        with pytest.raises(asyncio.TimeoutError):
            await asyncio.wait_for(bg.wait(), 0.2)
        still_running = bg.running
        code = await bg.wait()
        out, _ = await bg.read_all(16_000)
        return still_running, code, out

    still_running, code, out = asyncio.run(_go())
    assert still_running is True
    assert code == 0
    assert "DONE" in out


def test_background_shell_read_all_ignores_incremental_offsets():
    """read_new() advances the offsets; read_all() must still return everything,
    because the inline path returns one complete block."""

    async def _go():
        bg = await _raw_bg("print('ONCE')")
        await bg.wait()
        first, _, _, _ = await bg.read_new(16_000)
        again, _ = await bg.read_all(16_000)
        return first, again

    first, again = asyncio.run(_go())
    assert "ONCE" in first
    assert "ONCE" in again, "read_all must not be consumed by a prior read_new"


def test_background_shell_file_mode_wait_and_read_all(tmp_path):
    """FILE-mode BackgroundShell must also support wait() and read_all().
    Output persisted to disk; both methods read from files, not pipes."""

    async def _go():
        bg = await _raw_bg_file(
            "import sys; print('X'); print('Y', file=sys.stderr); sys.exit(5)",
            tmp_path,
        )
        assert bg.detached is False
        code = await bg.wait()
        out, err = await bg.read_all(16_000)
        return code, out, err, bg.exit_code

    code, out, err, prop = asyncio.run(_go())
    assert code == 5 and prop == 5
    assert "X" in out
    assert "Y" in err


# --------------------------------------------------------------------------- #
# Collapsed shell tool surface (spec 2026-07-27)
# --------------------------------------------------------------------------- #
def test_shell_tool_surface_is_three_tools():
    from ziro.tools.shell import make_shell_tool
    from ziro.tools.shell_models import ShellConfig

    names = {t.name for t in make_shell_tool(ShellConfig(enabled=True))}
    assert names == {"run_shell", "read_shell", "kill_shell"}


@pytest.mark.skipif(not _HAS_BASH, reason="bash not on PATH")
def test_inline_run_returns_output_and_deregisters(tmp_path):
    from ziro.tools.shell import _BG, make_shell_tool
    from ziro.tools.shell_models import ShellConfig

    cfg = ShellConfig(enabled=True, interpreter="bash", workdir=str(tmp_path))
    tools = {t.name: t for t in make_shell_tool(cfg)}

    async def _go():
        out = await _invoke(tools["run_shell"], {"command": "echo HELLO"}, "inline-1")
        leftover = dict(_BG.get("inline-1", {}))
        return out, leftover

    out, leftover = asyncio.run(_go())
    assert "exit_code=0" in out
    assert "HELLO" in out
    assert leftover == {}, "an inline run must not linger in the registry"


@pytest.mark.skipif(not _HAS_BASH, reason="bash not on PATH")
def test_auto_escalates_to_handle_and_leaves_process_alive(tmp_path):
    from ziro.tools.shell import _BG, make_shell_tool
    from ziro.tools.shell_models import ShellConfig

    cfg = ShellConfig(
        enabled=True, interpreter="bash", workdir=str(tmp_path),
        background="auto", timeout_s=0.3,
    )
    tools = {t.name: t for t in make_shell_tool(cfg)}

    async def _go():
        out = await _invoke(
            tools["run_shell"], {"command": "sleep 2; echo LATE"}, "esc-1"
        )
        handle = out.split("'")[1]
        bg = _BG["esc-1"][handle]
        alive, detached = bg.running, bg.detached
        killed = await _invoke(tools["kill_shell"], {"handle": handle}, "esc-1")
        return out, alive, detached, killed

    out, alive, detached, killed = asyncio.run(_go())
    assert "still running" in out
    assert alive is True and detached is True
    assert "Killed" in killed


@pytest.mark.skipif(not _HAS_BASH, reason="bash not on PATH")
def test_never_kills_on_timeout(tmp_path):
    from ziro.tools.shell import _BG, make_shell_tool
    from ziro.tools.shell_models import ShellConfig

    cfg = ShellConfig(
        enabled=True, interpreter="bash", workdir=str(tmp_path),
        background="never", timeout_s=0.3,
    )
    tools = {t.name: t for t in make_shell_tool(cfg)}

    async def _go():
        out = await _invoke(tools["run_shell"], {"command": "sleep 5"}, "never-1")
        return out, dict(_BG.get("never-1", {}))

    out, leftover = asyncio.run(_go())
    assert "was killed" in out
    assert leftover == {}


@pytest.mark.skipif(not _HAS_BASH, reason="bash not on PATH")
def test_headless_foreground_timeout_kills_not_escalates(tmp_path):
    """Review finding: run_shell had no headless gate (unlike the subagent
    twin's `interactive and resolve_background(...)`), so a headless command
    over timeout_s under `background: auto` would silently escalate and keep
    running instead of being killed, as it was before this tool collapsed.
    Headless has no event loop after turn end to poll a handle with, so this
    must kill and leave no registry entry, exactly like `background: never`."""
    from ziro.tools.shell import _BG, make_shell_tool
    from ziro.tools.shell_models import ShellConfig

    cfg = ShellConfig(
        enabled=True, interpreter="bash", workdir=str(tmp_path),
        background="auto", timeout_s=0.3,
    )
    tools = {t.name: t for t in make_shell_tool(cfg)}

    async def _go():
        out = await _invoke(
            tools["run_shell"], {"command": "sleep 5"}, "headless-esc-1",
            interactive=False,
        )
        return out, dict(_BG.get("headless-esc-1", {}))

    out, leftover = asyncio.run(_go())
    assert "was killed" in out
    assert leftover == {}, "a killed headless timeout must leave no registry entry"


@pytest.mark.skipif(not _HAS_BASH, reason="bash not on PATH")
def test_never_timeout_purges_persisted_files(tmp_path):
    """Review finding: _drop_and_kill dropped the registry entry and closed
    the process, which cancels the persist waiter so the META RECORD gets
    deleted, but the .out/.err files were only unlinked on the success path.
    Under persist_background, a foreground run killed by a `never` timeout
    must leave no orphan files either, invisible to the record-driven TTL GC."""
    from ziro.core.paths import resolve_scratch_dir
    from ziro.tools.shell import make_shell_tool
    from ziro.tools.shell_models import ShellConfig

    cfg = ShellConfig(
        enabled=True, interpreter="bash", workdir=str(tmp_path),
        background="never", timeout_s=0.3, persist_background=True,
    )
    tools = {t.name: t for t in make_shell_tool(cfg)}
    tid = "never-persist-1"

    async def _go():
        return await _invoke(tools["run_shell"], {"command": "sleep 5"}, tid)

    out = asyncio.run(_go())
    assert "was killed" in out
    bg_dir = resolve_scratch_dir(tid, None) / "bg"
    assert list(bg_dir.glob("*")) == [], "a killed `never` timeout must leave no orphan files"


@pytest.mark.skipif(not _HAS_BASH, reason="bash not on PATH")
def test_cancelled_inline_run_kills_process_and_reclaims_registry(tmp_path):
    """REQUIRED fix: a turn cancelled mid-await while run_shell awaits inline must
    not strand the _BG entry with detached=False forever (the structural twin of
    the subagent leak: see test_background_subagents.py)."""
    from ziro.tools.shell import _BG, make_shell_tool
    from ziro.tools.shell_models import ShellConfig

    cfg = ShellConfig(
        enabled=True, interpreter="bash", workdir=str(tmp_path), timeout_s=30
    )
    tools = {t.name: t for t in make_shell_tool(cfg)}

    async def _go():
        task = asyncio.ensure_future(
            _invoke(tools["run_shell"], {"command": "sleep 30"}, "cancel-1")
        )
        await asyncio.sleep(0.3)  # let it spawn, register, and start the inline wait
        bucket = _BG.get("cancel-1", {})
        assert bucket, "run must be registered before cancellation"
        bg = next(iter(bucket.values()))
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        await asyncio.sleep(0.2)  # let the kill + waiter cancellation land
        return dict(_BG.get("cancel-1", {})), bg.running

    leftover, running = asyncio.run(_go())
    assert leftover == {}, "a cancelled inline run must not strand a registry entry"
    assert running is False, "the process must actually be killed, not just forgotten"


@pytest.mark.skipif(not _HAS_BASH, reason="bash not on PATH")
def test_kill_shell_stops_a_blocking_run(tmp_path):
    """The shell twin of test_kill_subagent_stops_a_blocking_child: a run
    registered inline (background=False, still being awaited by its own
    run_shell call) is reachable and killable via read_shell/kill_shell,
    exactly the case that was impossible before every run registered at birth.

    Pinning the behavior that actually exists rather than changing it: killing
    an inline run cancels the process the awaiting run_shell call is shielded
    on. ``bg.wait()``'s ``asyncio.shield`` only protects the waiter from the
    CALLER being cancelled; it does not protect the waiter task itself from
    being cancelled directly by ``close()``. So the awaiting run_shell call
    surfaces that as CancelledError, same as a caller-initiated cancel."""
    from ziro.tools.shell import _BG, make_shell_tool
    from ziro.tools.shell_models import ShellConfig

    cfg = ShellConfig(
        enabled=True, interpreter="bash", workdir=str(tmp_path), timeout_s=30
    )
    tools = {t.name: t for t in make_shell_tool(cfg)}
    tid = "kill-inline-1"

    async def _go():
        task = asyncio.ensure_future(
            _invoke(tools["run_shell"], {"command": "sleep 30"}, tid)
        )
        await asyncio.sleep(0.3)  # let it spawn, register, and start the inline wait
        bucket = _BG.get(tid, {})
        assert bucket, "an inline run must be registered before it can be killed"
        handle = next(iter(bucket))
        read_before = await _invoke(tools["read_shell"], {"handle": handle}, tid)
        killed = await _invoke(tools["kill_shell"], {"handle": handle}, tid)
        with pytest.raises(asyncio.CancelledError):
            await task
        return read_before, killed, dict(_BG.get(tid, {}))

    read_before, killed, leftover = asyncio.run(_go())
    assert "status: running" in read_before
    assert "Killed" in killed
    assert leftover == {}, "kill_shell must drop the handle it just killed"


@pytest.mark.skipif(not _HAS_BASH, reason="bash not on PATH")
def test_never_ignores_the_background_param(tmp_path):
    from ziro.tools.shell import make_shell_tool
    from ziro.tools.shell_models import ShellConfig

    cfg = ShellConfig(
        enabled=True, interpreter="bash", workdir=str(tmp_path), background="never"
    )
    tools = {t.name: t for t in make_shell_tool(cfg)}

    async def _go():
        return await _invoke(
            tools["run_shell"], {"command": "echo X", "background": True}, "never-2"
        )

    out = asyncio.run(_go())
    assert "exit_code=0" in out, "background param must carry no authority under never"


@pytest.mark.skipif(not _HAS_BASH, reason="bash not on PATH")
def test_detached_spawn_refused_when_cap_full(tmp_path):
    from ziro.tools.shell import close_bash_session, make_shell_tool
    from ziro.tools.shell_models import ShellConfig

    cfg = ShellConfig(
        enabled=True, interpreter="bash", workdir=str(tmp_path), max_background=1
    )
    tools = {t.name: t for t in make_shell_tool(cfg)}

    async def _go():
        first = await _invoke(
            tools["run_shell"], {"command": "sleep 5", "background": True}, "cap-1"
        )
        second = await _invoke(
            tools["run_shell"], {"command": "sleep 5", "background": True}, "cap-1"
        )
        close_bash_session("cap-1")
        return first, second

    first, second = asyncio.run(_go())
    assert "Started background command" in first
    assert "background cap reached" in second


@pytest.mark.skipif(not _HAS_BASH, reason="bash not on PATH")
def test_inline_run_does_not_consume_the_background_budget(tmp_path):
    """The whole point of counting detached runs only: a short inline command
    must succeed while the background budget is full."""
    from ziro.tools.shell import close_bash_session, make_shell_tool
    from ziro.tools.shell_models import ShellConfig

    cfg = ShellConfig(
        enabled=True, interpreter="bash", workdir=str(tmp_path), max_background=1
    )
    tools = {t.name: t for t in make_shell_tool(cfg)}

    async def _go():
        await _invoke(
            tools["run_shell"], {"command": "sleep 5", "background": True}, "budget-1"
        )
        inline = await _invoke(tools["run_shell"], {"command": "echo OK"}, "budget-1")
        close_bash_session("budget-1")
        return inline

    inline = asyncio.run(_go())
    assert "OK" in inline and "exit_code=0" in inline


@pytest.mark.skipif(not _HAS_BASH, reason="bash not on PATH")
def test_escalation_killed_when_cap_full(tmp_path):
    from ziro.tools.shell import close_bash_session, make_shell_tool
    from ziro.tools.shell_models import ShellConfig

    cfg = ShellConfig(
        enabled=True, interpreter="bash", workdir=str(tmp_path),
        max_background=1, timeout_s=0.3,
    )
    tools = {t.name: t for t in make_shell_tool(cfg)}

    async def _go():
        await _invoke(
            tools["run_shell"], {"command": "sleep 5", "background": True}, "capesc-1"
        )
        escalated = await _invoke(
            tools["run_shell"], {"command": "sleep 5"}, "capesc-1"
        )
        close_bash_session("capesc-1")
        return escalated

    escalated = asyncio.run(_go())
    assert "background is full" in escalated
    assert "was killed" in escalated


@pytest.mark.skipif(not _HAS_BASH, reason="bash not on PATH")
def test_persistent_session_kills_on_timeout_and_never_escalates(tmp_path):
    """A persistent bash is shared per thread, so there is no individual process
    to hand off. It cannot register-at-birth and must never escalate."""
    from ziro.tools.shell import _BG, close_bash_session, make_shell_tool
    from ziro.tools.shell_models import ShellConfig

    cfg = ShellConfig(
        enabled=True, interpreter="bash", mode="host", session="persistent",
        workdir=str(tmp_path), background="auto", timeout_s=0.3,
    )
    tools = {t.name: t for t in make_shell_tool(cfg)}

    async def _go():
        out = await _invoke(tools["run_shell"], {"command": "sleep 5"}, "persist-1")
        close_bash_session("persist-1")
        return out, dict(_BG.get("persist-1", {}))

    out, registry = asyncio.run(_go())
    assert "was killed" in out
    assert "still running" not in out
    assert registry == {}, "the persistent path must never register a run"


@pytest.mark.skipif(not _HAS_BASH, reason="bash not on PATH")
def test_persistent_session_bypassed_for_a_detached_run(tmp_path):
    """background=True falls through to the oneshot path, which CAN detach."""
    from ziro.tools.shell import close_bash_session, make_shell_tool
    from ziro.tools.shell_models import ShellConfig

    cfg = ShellConfig(
        enabled=True, interpreter="bash", mode="host", session="persistent",
        workdir=str(tmp_path), background="auto",
    )
    tools = {t.name: t for t in make_shell_tool(cfg)}

    async def _go():
        out = await _invoke(
            tools["run_shell"], {"command": "sleep 5", "background": True}, "persist-2"
        )
        close_bash_session("persist-2")
        return out

    assert "Started background command" in asyncio.run(_go())


async def test_a_closed_background_shell_is_not_running_before_the_loop_turns():
    """`close()` kills the process, so `running` is False at once: it must not wait for the cancelled
    waiter task to finish on the next loop turn (a caller that checks right after the kill saw True)."""
    bg = await _raw_bg("import time; time.sleep(60)")
    assert bg.running
    bg.close()
    assert not bg.running                      # no await between close() and the check


@pytest.mark.skipif(not _HAS_BASH, reason="bash not on PATH")
def test_read_shell_wait_s_returns_when_the_command_finishes(tmp_path):
    """read_shell(wait_s=...) blocks until the command exits (not the full wait), so a
    model waits with one call instead of a sleep-and-poll loop; a short wait on a
    still-running command returns 'running' and leaves it alive."""
    cfg = ShellConfig(enabled=True, interpreter="bash", workdir=str(tmp_path))
    run_bg, read_bg, kill_bg = _bg_tools(cfg)
    tid = "bg-wait-1"

    async def _go():
        loop = asyncio.get_running_loop()
        h = (await _invoke(run_bg, {"command": "sleep 1; echo DONE", "background": True}, tid)).split("'")[1]
        t0 = loop.time()
        done = await _invoke(read_bg, {"handle": h, "wait_s": 30}, tid)
        waited = loop.time() - t0
        h2 = (await _invoke(run_bg, {"command": "sleep 30", "background": True}, tid)).split("'")[1]
        short = await _invoke(read_bg, {"handle": h2, "wait_s": 0.2}, tid)
        await _invoke(kill_bg, {"handle": h2}, tid)
        close_bash_session(tid)
        return done, waited, short

    done, waited, short = asyncio.run(_go())
    assert "finished (exit_code=0)" in done and "DONE" in done
    assert waited < 10  # returned at exit, not after the 30 s wait
    assert "status: running" in short


# --- WSL counts as bash only with a distro (#235) -------------------------------------------------


def _windows_bash(monkeypatch, *, on_path: str | None, listing: bytes, code: int = 0):
    from types import SimpleNamespace

    from ziro.tools import shell

    shell._wsl_has_distro.cache_clear()
    monkeypatch.setattr(shell, "os", SimpleNamespace(name="nt"))
    monkeypatch.setattr(shell, "_WIN_BASH_CANDIDATES", ())
    monkeypatch.setattr(shell, "which_on_path", lambda name: on_path)
    monkeypatch.setattr(shell.shutil, "which", lambda name, **kw: r"C:\Windows\System32\wsl.exe")
    monkeypatch.setattr(shell.subprocess, "run",
                        lambda argv, **kw: SimpleNamespace(returncode=code, stdout=listing))
    try:
        return shell._resolve_bash(ShellConfig())
    finally:
        shell._wsl_has_distro.cache_clear()


def test_wsl_without_distro_is_not_bash(monkeypatch):
    with pytest.raises(RuntimeError, match="no bash was found"):
        _windows_bash(monkeypatch, on_path=None, listing="no distributions".encode("utf-16-le"), code=1)
    with pytest.raises(RuntimeError, match="no bash was found"):
        _windows_bash(monkeypatch, on_path=None, listing="\r\n".encode("utf-16-le"))


def test_wsl_utf16_listing_parsed(monkeypatch):
    assert _windows_bash(monkeypatch, on_path=None, listing="Ubuntu\r\n".encode("utf-16-le")) == ["wsl", "bash", "-lc"]


@pytest.mark.parametrize("launcher", [r"C:\Windows\System32\bash.exe",
                                      r"C:\Users\me\AppData\Local\Microsoft\WindowsApps\bash.exe"])
def test_system32_bash_is_treated_as_wsl(monkeypatch, launcher):
    with pytest.raises(RuntimeError):
        _windows_bash(monkeypatch, on_path=launcher, listing=b"", code=1)
    assert _windows_bash(monkeypatch, on_path=launcher, listing="Ubuntu".encode("utf-16-le")) == [launcher, "-lc"]


def test_other_bash_on_path_needs_no_wsl_check(monkeypatch):
    found = r"C:\msys64\usr\bin\bash.exe"
    assert _windows_bash(monkeypatch, on_path=found, listing=b"", code=1) == [found, "-lc"]
