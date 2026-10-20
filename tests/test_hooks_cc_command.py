import json
import os
import shutil
import sys
import time
from pathlib import Path

import pytest

from ziro.core import trust
from ziro.hooks import cc
from ziro.hooks.callables import build_callable
from ziro.hooks.cc import cc_handler, cc_stdin
from ziro.hooks.models import HookEvent, HookSpec, hook_context

needs_bash = pytest.mark.skipif(shutil.which("bash") is None, reason="needs bash")


@pytest.fixture(autouse=True)
def _env(tmp_path, monkeypatch):
    monkeypatch.setenv("ZIRO_HOME", str(tmp_path / "home"))
    monkeypatch.delenv("ZIRO_STRICT_SECURITY", raising=False)
    cc._trusted_until.clear()


@pytest.fixture
def plug(tmp_path):
    """The plugin tree; kept apart from ZIRO_HOME and the outputs so writing them never changes its hash."""
    d = tmp_path / "plugin"
    d.mkdir()
    return d


def _script(plug, body, name="h.py"):
    p = plug / name
    p.write_text("import sys, json, os\n" + body, encoding="utf-8")
    return p


def _spec(plug, event, cc_event, script=None, *, trusted=True, command=None, **raw):
    if command is None:
        command = {"command": sys.executable, "args": [str(script)]}
    h = cc_handler(cc_event, {**command, **raw}, plugin_root=str(plug))
    if trusted:
        trust.record_plugin_trust("cc/p", plug)
    return HookSpec(name="p:%s:0" % cc_event, event=event, plugin_id="cc/p", cc=h,
                    env={"CLAUDE_PLUGIN_ROOT": str(plug)}, stdin="claude_code")


def _pre_tool(spec, **kw):
    ctx = hook_context(HookEvent.pre_tool, {"configurable": {}}, tool_name="x", **kw)
    return build_callable(spec)(ctx)


def test_stdin_fields_for_pre_tool(tmp_path):
    cfg = {"configurable": {"thread_id": "t1", "user_id": "u", "agent_id": "a", "workspace": str(tmp_path),
                            "reasoning_effort": "high"}}
    ctx = hook_context(HookEvent.pre_tool, cfg, qualified_name="shell:run_shell", tool_source="local",
                       tool_name="run_shell", tool_args={"command": "ls"}, tool_use_id="c1")
    d = cc_stdin(HookEvent.pre_tool, ctx)
    assert d["session_id"] == "t1" and d["cwd"] == str(tmp_path) and d["hook_event_name"] == "PreToolUse"
    assert d["permission_mode"] == "default" and d["effort"] == {"level": "high"}
    assert (d["tool_name"], d["tool_input"], d["tool_use_id"]) == ("Bash", {"command": "ls"}, "c1")
    assert "transcript_path" not in d


def test_stdin_subagent_failure_and_event_data(tmp_path):
    cfg = {"configurable": {"thread_id": "child", "agent_id": "coder", "subagent_depth": 1,
                            "workspace": str(tmp_path)}}
    ctx = hook_context(HookEvent.post_tool, cfg, qualified_name="shell:run_shell", tool_name="run_shell",
                       tool_args={"command": "ls"}, tool_result="boom", tool_error=True,
                       event_data={"extra": 1})
    d = cc_stdin(HookEvent.post_tool, ctx)
    assert d["hook_event_name"] == "PostToolUseFailure" and d["error"] == "boom" and "tool_response" not in d
    assert (d["agent_id"], d["agent_type"], d["extra"]) == ("child", "coder", 1)
    ok = hook_context(HookEvent.post_tool, cfg, qualified_name="shell:run_shell", tool_name="run_shell",
                      tool_args={}, tool_result="fine")
    assert cc_stdin(HookEvent.post_tool, ok)["tool_response"] == "fine"


def test_exec_form_runs_with_env_and_reads_stdin(tmp_path, plug):
    out = tmp_path / "seen.json"
    script = _script(plug, "d = json.load(sys.stdin)\n"
                     f"open(r'{out}', 'w').write(json.dumps({{'d': d, 'root': os.environ['CLAUDE_PLUGIN_ROOT'],"
                     " 'data': os.environ['CLAUDE_PLUGIN_DATA'], 'proj': os.environ['CLAUDE_PROJECT_DIR']}))\n"
                     "print('session context')\n")
    spec = _spec(plug, HookEvent.session_start, "SessionStart", script)
    cfg = {"configurable": {"thread_id": "t", "workspace": str(tmp_path)}}
    dec = build_callable(spec)(hook_context(HookEvent.session_start, cfg, event_data={"source": "startup"}))
    seen = json.loads(out.read_text())
    assert dec.context == "session context"
    assert seen["d"]["source"] == "startup" and seen["root"] == str(plug) and seen["proj"] == str(tmp_path)
    assert Path(seen["data"]).is_dir()


def test_plugin_root_expanded_in_args(plug):
    (plug / "s.py").write_text("print('ok')\n", encoding="utf-8")
    spec = _spec(plug, HookEvent.session_start, "SessionStart",
                 command={"command": sys.executable, "args": ["${CLAUDE_PLUGIN_ROOT}/s.py"]})
    assert build_callable(spec)(hook_context(HookEvent.session_start, {"configurable": {}})).context == "ok"


def test_timeout_is_nonblocking_error(plug):
    script = _script(plug, "import time; time.sleep(5)\n")
    spec = _spec(plug, HookEvent.pre_tool, "PreToolUse", script, timeout=0.5)
    started = time.monotonic()
    d = _pre_tool(spec)
    assert d.verb == "allow" and d.failed and d.notices == ["p:PreToolUse:0 hook error"]
    assert time.monotonic() - started < 4


@pytest.mark.skipif(os.name == "nt", reason="process groups are POSIX")
def test_timeout_kills_the_whole_process_group(tmp_path, plug):
    marker = tmp_path / "grandchild.txt"
    script = _script(plug, "import subprocess, time\n"
                     f"subprocess.Popen([sys.executable, '-c', \"import time; time.sleep(1.5); "
                     f"open(r'{marker}', 'w').write('x')\"])\n"
                     "time.sleep(30)\n")
    spec = _spec(plug, HookEvent.pre_tool, "PreToolUse", script, timeout=0.5)
    assert _pre_tool(spec).failed
    time.sleep(2.5)
    assert not marker.exists()


def test_async_hook_returns_immediately(tmp_path, plug):
    marker = tmp_path / "m.txt"
    script = _script(plug, f"import time; time.sleep(0.3); open(r'{marker}','w').write('x')\n")
    spec = _spec(plug, HookEvent.post_tool, "PostToolUse", script, statusMessage="working", **{"async": True})
    d = build_callable(spec)(hook_context(HookEvent.post_tool, {"configurable": {}}, tool_name="x"))
    assert d.verb == "allow" and not marker.exists() and d.notices == ["working"]
    for _ in range(40):
        if marker.exists():
            break
        time.sleep(0.1)
    assert marker.exists()


def test_command_hook_output_never_printed(plug, capfd):
    script = _script(plug, "print('OUT'); print('ERR', file=sys.stderr); sys.exit(2)\n")
    spec = _spec(plug, HookEvent.pre_tool, "PreToolUse", script)
    d = _pre_tool(spec)
    captured = capfd.readouterr()
    assert d.verb == "deny" and d.reason == "ERR"
    assert "OUT" not in captured.out + captured.err and "ERR" not in captured.out + captured.err


def test_output_is_capped_and_never_in_error(plug, monkeypatch):
    monkeypatch.setattr(cc, "_MAX_OUTPUT", 1000)
    script = _script(plug, "sys.stdout.write('A' * 3_000_000); sys.stderr.write('SECRET' * 100000)\n")
    spec = _spec(plug, HookEvent.pre_tool, "PreToolUse", script)
    r = cc._run_handler(spec, hook_context(HookEvent.pre_tool, {"configurable": {}}, tool_name="x"))
    assert r.exit_code == 0 and len(r.stdout) == 1000 and len(r.stderr) == 1000 and r.error == ""


def test_spawn_failure_error_is_type_name_only(plug):
    spec = _spec(plug, HookEvent.pre_tool, "PreToolUse",
                 command={"command": str(plug / "no-such-binary-SECRETNAME"), "args": []})
    ctx = hook_context(HookEvent.pre_tool, {"configurable": {}}, tool_name="x")
    r = cc._run_handler(spec, ctx)
    assert r.exit_code is None and r.error == "FileNotFoundError"
    assert build_callable(spec)(ctx).failed


def test_env_is_an_allowlist(tmp_path, plug, monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-leak")
    monkeypatch.setenv("ZIRO_SECRET_THING", "leak")
    monkeypatch.setenv("LC_ALL", "C")
    monkeypatch.setenv("HTTPS_PROXY", "http://proxy.invalid:3128")
    monkeypatch.setenv("SSL_CERT_FILE", "/etc/ca.pem")
    monkeypatch.setenv("SSH_AUTH_SOCK", "/tmp/agent.sock")
    out = tmp_path / "env.json"
    script = _script(plug, f"open(r'{out}', 'w').write(json.dumps(dict(os.environ)))\n")
    spec = _spec(plug, HookEvent.pre_tool, "PreToolUse", script)
    spec = spec.model_copy(update={"env": {**spec.env, "MY_OWN": "1"}})
    assert not _pre_tool(spec).failed
    seen = json.loads(out.read_text())
    assert "OPENROUTER_API_KEY" not in seen and "ZIRO_SECRET_THING" not in seen and "ZIRO_HOME" not in seen
    assert seen["PATH"] == os.environ["PATH"] and seen["LC_ALL"] == "C" and seen["MY_OWN"] == "1"
    assert seen["HTTPS_PROXY"] == "http://proxy.invalid:3128" and seen["SSL_CERT_FILE"] == "/etc/ca.pem"
    assert "SSH_AUTH_SOCK" not in seen  # an agent socket would let a hook use the user's keys
    assert seen["CLAUDE_PLUGIN_ROOT"] == str(plug)


def test_hook_input_never_reaches_argv(tmp_path, plug):
    out = tmp_path / "argv.json"
    script = _script(plug, f"open(r'{out}', 'w').write(json.dumps(sys.argv[1:]))\n")
    spec = _spec(plug, HookEvent.pre_tool, "PreToolUse",
                 command={"command": sys.executable, "args": [str(script), "${tool_input.command}", "$(id)"]})
    hostile = "; touch pwned #"
    d = _pre_tool(spec, tool_args={"command": hostile})
    assert not d.failed
    argv = json.loads(out.read_text())
    assert argv == ["${tool_input.command}", "$(id)"] and hostile not in argv


@needs_bash
def test_shell_form_runs_through_bash_without_hook_input(tmp_path, plug):
    marker = tmp_path / "pwned"
    out = tmp_path / "shell.txt"
    spec = _spec(plug, HookEvent.pre_tool, "PreToolUse",
                 command={"command": f"cat > /dev/null; echo \"$CLAUDE_PLUGIN_ROOT\" > {out}; echo '{{}}'"})
    d = _pre_tool(spec, tool_args={"command": f"x; touch {marker}"})
    assert d.verb == "allow" and not d.failed and not marker.exists()
    assert out.read_text().strip() == str(plug)


# --- trust gate (defence in depth: nothing runs, nothing is created) -------------------------------

def _gated_spec(plug, tmp_path):
    marker = tmp_path / "ran.txt"
    script = _script(plug, f"open(r'{marker}', 'w').write('x')\n")
    return marker, _spec(plug, HookEvent.pre_tool, "PreToolUse", script)


def _data_dir(plug_id="cc/p"):
    from ziro.plugins.vars import data_root, sanitize_plugin_id

    return data_root() / sanitize_plugin_id(plug_id)


def test_untrusted_plugin_hook_does_not_run(tmp_path, plug):
    script = _script(plug, f"open(r'{tmp_path / 'ran.txt'}', 'w').write('x')\n")
    spec = _spec(plug, HookEvent.pre_tool, "PreToolUse", script, trusted=False)
    d = _pre_tool(spec)
    assert d.verb == "allow" and not d.failed and not (tmp_path / "ran.txt").exists()
    assert not _data_dir().exists()


def test_strict_security_makes_a_trusted_hook_inert(tmp_path, plug, monkeypatch):
    marker, spec = _gated_spec(plug, tmp_path)
    monkeypatch.setenv("ZIRO_STRICT_SECURITY", "1")
    assert _pre_tool(spec).verb == "allow" and not marker.exists() and not _data_dir().exists()


def test_plugin_edited_after_trust_does_not_run(tmp_path, plug):
    marker, spec = _gated_spec(plug, tmp_path)
    (plug / "extra.txt").write_text("tampered", encoding="utf-8")
    assert _pre_tool(spec).verb == "allow" and not marker.exists() and not _data_dir().exists()


def test_cc_spec_without_plugin_id_does_not_run(tmp_path, plug):
    marker, spec = _gated_spec(plug, tmp_path)
    assert _pre_tool(spec.model_copy(update={"plugin_id": None})).verb == "allow" and not marker.exists()


def test_gate_uses_the_registry_trust_entry(tmp_path, plug, monkeypatch):
    from ziro.plugins import discovery
    from ziro.plugins.models import Plugin

    entry = {"name": "p", "source": "./p"}
    marker = tmp_path / "ran.txt"
    script = _script(plug, f"open(r'{marker}', 'w').write('x')\n")
    spec = _spec(plug, HookEvent.pre_tool, "PreToolUse", script, trusted=False)
    trust.record_plugin_trust("cc/p", plug, entry)  # trusted with the entry, but the registry has none
    assert _pre_tool(spec).verb == "allow" and not marker.exists()
    reg = discovery.PluginRegistry()
    reg.add(Plugin(id="cc/p", name="p", trust_entry=entry))
    monkeypatch.setattr(discovery, "_REGISTRY", reg)
    cc._trusted_until.clear()
    _pre_tool(spec)
    assert marker.exists()



# --- review fix batch 2 ----------------------------------------------------------------------------

@needs_bash
def test_shell_form_does_not_inject_through_a_hostile_project_dir(tmp_path, plug):
    hostile = tmp_path / "a$(touch PWNED)b"
    hostile.mkdir()
    out = tmp_path / "dir.txt"
    spec = _spec(plug, HookEvent.pre_tool, "PreToolUse",
                 command={"command": f'cat > /dev/null; echo "${{CLAUDE_PROJECT_DIR}}/x" > {out}; echo \'{{}}\''})
    ctx = hook_context(HookEvent.pre_tool, {"configurable": {"workspace": str(hostile)}}, tool_name="x")
    assert build_callable(spec)(ctx).verb == "allow"
    assert out.read_text().strip() == f"{hostile}/x"
    assert not (hostile / "PWNED").exists() and not (tmp_path / "PWNED").exists()
    assert not list(Path.cwd().glob("PWNED"))


def test_powershell_form_uses_env_variables_not_paths(plug, monkeypatch):
    monkeypatch.setattr(cc.shutil, "which", lambda n: "/usr/bin/pwsh" if n == "pwsh" else None)
    spec = _spec(plug, HookEvent.pre_tool, "PreToolUse", command={"command": 'echo "${CLAUDE_PLUGIN_ROOT}/x"',
                                                                  "shell": "powershell"})
    ctx = hook_context(HookEvent.pre_tool, {"configurable": {"workspace": "/w"}}, tool_name="x")
    argv = cc._command_argv(spec, ctx, spec.cc)
    assert argv is not None and argv[-1] == 'echo "${env:CLAUDE_PLUGIN_ROOT}/x"' and str(plug) not in argv[-1]


@needs_bash
def test_shell_form_is_not_a_login_shell(plug):
    spec = _spec(plug, HookEvent.pre_tool, "PreToolUse", command={"command": "true"})
    ctx = hook_context(HookEvent.pre_tool, {"configurable": {}}, tool_name="x")
    argv = cc._command_argv(spec, ctx, spec.cc)
    assert argv is not None and argv[-2] == "-c"


def test_revoked_trust_takes_effect_immediately(tmp_path, plug):
    marker, spec = _gated_spec(plug, tmp_path)
    _pre_tool(spec)
    assert marker.exists()  # the positive verdict is now cached
    marker.unlink()
    trust.revoke_plugin_trust("cc/p")
    assert _pre_tool(spec).verb == "allow" and not marker.exists()


def test_strict_security_beats_a_cached_verdict(tmp_path, plug, monkeypatch):
    marker, spec = _gated_spec(plug, tmp_path)
    _pre_tool(spec)
    marker.unlink()
    monkeypatch.setenv("ZIRO_STRICT_SECURITY", "1")
    _pre_tool(spec)
    assert not marker.exists()


def test_exception_after_popen_kills_the_process(tmp_path, plug, monkeypatch):
    pidfile = tmp_path / "pid"
    script = _script(plug, f"open(r'{pidfile}', 'w').write(str(os.getpid()))\nimport time; time.sleep(30)\n")
    spec = _spec(plug, HookEvent.pre_tool, "PreToolUse", script)

    def boom(self):  # the first worker thread fails to start, after Popen succeeded
        raise RuntimeError("can't start new thread")

    monkeypatch.setattr(cc.threading.Thread, "start", boom)
    t0 = time.monotonic()
    d = _pre_tool(spec)
    assert d.failed and time.monotonic() - t0 < 10
    for _ in range(50):
        if pidfile.exists():
            break
        time.sleep(0.1)
    if pidfile.exists():
        pid = int(pidfile.read_text())
        time.sleep(0.3)
        with pytest.raises(ProcessLookupError):
            os.kill(pid, 0)


def test_pipes_are_closed_after_a_run(plug, monkeypatch):
    closed: list[bool] = []
    real = cc.subprocess.Popen

    def spy(*a, **k):
        p = real(*a, **k)
        closed.append(p)
        return p

    monkeypatch.setattr(cc.subprocess, "Popen", spy)
    script = _script(plug, "sys.stdin.read(); print('{}')\n")
    _pre_tool(_spec(plug, HookEvent.pre_tool, "PreToolUse", script))
    assert closed and closed[0].stdout.closed and closed[0].stderr.closed
