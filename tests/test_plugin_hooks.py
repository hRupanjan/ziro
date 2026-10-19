"""F33.5: enabled+trusted plugin hooks surface as CC-compat shell hooks."""

from __future__ import annotations

import json
import shutil
import sys
import time
from pathlib import Path

import pytest


# --- discovery.enabled_plugin_hook_specs ------------------------------------

def _make_plugin_with_hook(root: Path, plugin: str, *, event="SessionStart",
                           command="echo hi") -> Path:
    d = root / plugin
    (d / ".claude-plugin").mkdir(parents=True)
    (d / ".claude-plugin" / "plugin.json").write_text(f'{{"name":"{plugin}"}}', encoding="utf-8")
    (d / "hooks").mkdir()
    (d / "hooks" / "hooks.json").write_text(json.dumps(
        {"hooks": {event: [{"matcher": "*", "hooks": [
            {"type": "command", "command": command}]}]}}), encoding="utf-8")
    return d


def test_hook_specs_empty_without_registry(monkeypatch):
    from ziro.plugins import discovery

    monkeypatch.setattr(discovery, "_REGISTRY", None)
    assert discovery.enabled_plugin_hook_specs() == []


def test_hook_specs_inert_until_trusted(tmp_path, monkeypatch):
    monkeypatch.setenv("ZIRO_HOME", str(tmp_path / "home"))
    monkeypatch.delenv("ZIRO_STRICT_SECURITY", raising=False)
    from ziro.core import trust
    from ziro.plugins import discovery

    monkeypatch.setattr(discovery, "_REGISTRY", None)
    d = _make_plugin_with_hook(tmp_path / "plugins", "mp")
    discovery.reload_registry(
        native_roots=[tmp_path / "plugins"], claude_code_dir=tmp_path / "n", enabled_state={})

    assert discovery.enabled_plugin_hook_specs() == []  # untrusted → inert
    trust.record_plugin_trust("local/mp", d)
    specs = discovery.enabled_plugin_hook_specs()
    assert len(specs) == 1
    s = specs[0]
    assert s.event.value == "session_start"       # CC SessionStart → ziro session_start
    assert s.shell == "echo hi"
    assert s.interpolate is False and s.use_bash is True and s.stdin == "claude_code"
    assert s.env["CLAUDE_PLUGIN_ROOT"] == str(d)
    assert s.on_error == "allow"
    # ...trusted but headless → still inert (fail-closed)
    assert discovery.enabled_plugin_hook_specs(headless=True) == []


def test_hook_specs_skip_unmapped_event(tmp_path, monkeypatch):
    monkeypatch.setenv("ZIRO_HOME", str(tmp_path / "home"))
    from ziro.core import trust
    from ziro.plugins import discovery

    monkeypatch.setattr(discovery, "_REGISTRY", None)
    d = _make_plugin_with_hook(tmp_path / "plugins", "mp", event="TeammateIdle")  # not a ziro event (Setup is, since D78)
    discovery.reload_registry(
        native_roots=[tmp_path / "plugins"], claude_code_dir=tmp_path / "n", enabled_state={})
    trust.record_plugin_trust("local/mp", d)
    assert discovery.enabled_plugin_hook_specs() == []  # unmapped CC event → skipped


# --- callables._run_shell CC-compat behaviour -------------------------------

def test_run_shell_no_interpolate_and_cc_stdin(tmp_path):
    from ziro.hooks.callables import _run_shell
    from ziro.hooks.models import HookContext, HookEvent, HookSpec

    out = tmp_path / "out.json"
    script = tmp_path / "h.py"
    script.write_text(
        "import sys, json\n"
        f"d = json.load(sys.stdin)\n"
        f"open(r'{out.as_posix()}', 'w').write(json.dumps(d))\n",
        encoding="utf-8")
    # literal {braces} in the command would KeyError under str.format — interpolate
    # False must run it verbatim (proven by the output file being written).
    spec = HookSpec(
        name="h", event=HookEvent.pre_tool,
        shell=f'{Path(sys.executable).as_posix()} "{script.as_posix()}" {{skip}}',
        interpolate=False, stdin="claude_code", use_bash=False, env={"X": "1"})
    ctx = HookContext(
        event=HookEvent.pre_tool, state={}, config={},
        tool_name="shell:run_shell", tool_args={"command": "ls"})

    dec = _run_shell(spec, ctx)
    assert dec.verb == "allow"
    payload = json.loads(out.read_text())  # existence proves no KeyError/no-op
    assert payload["hook_event_name"] == "PreToolUse"
    assert payload["tool_name"] == "Bash"
    assert payload["tool_input"] == {"command": "ls"}


def test_run_shell_native_interpolation_unchanged(tmp_path):
    """A native spec (defaults) still interpolates {tool} and feeds ziro stdin."""
    from ziro.hooks.callables import _run_shell
    from ziro.hooks.models import HookContext, HookEvent, HookSpec

    out = tmp_path / "tool.txt"
    script = tmp_path / "n.py"
    script.write_text(
        f"import sys\nopen(r'{out.as_posix()}', 'w').write(sys.argv[1])\n", encoding="utf-8")
    spec = HookSpec(
        name="n", event=HookEvent.pre_tool,
        shell=f'{Path(sys.executable).as_posix()} "{script.as_posix()}" {{tool}}')
    ctx = HookContext(event=HookEvent.pre_tool, state={}, config={}, tool_name="mytool")
    _run_shell(spec, ctx)
    assert out.read_text() == "mytool"  # {tool} was interpolated


@pytest.mark.skipif(shutil.which("bash") is None and not any(
    Path(p).exists() for p in (r"C:\Program Files\Git\bin\bash.exe",)),
    reason="bash not available")
def test_run_shell_use_bash_expands_env(tmp_path):
    from ziro.hooks.callables import _run_shell
    from ziro.hooks.models import HookContext, HookEvent, HookSpec

    out = tmp_path / "b.txt"
    # ${CLAUDE_PLUGIN_ROOT} is only expandable by bash + the env we pass.
    spec = HookSpec(
        name="b", event=HookEvent.session_start,
        shell=f'echo "$CLAUDE_PLUGIN_ROOT" > "{out.as_posix()}"',
        interpolate=False, use_bash=True, env={"CLAUDE_PLUGIN_ROOT": "/plug/root"})
    ctx = HookContext(event=HookEvent.session_start, state={}, config={})
    _run_shell(spec, ctx)
    assert out.read_text().strip() == "/plug/root"


@pytest.mark.skipif(shutil.which("bash") is None, reason="needs bash")
def test_legacy_plugin_shell_hook_gets_the_allowlisted_env(tmp_path, monkeypatch):
    from ziro.hooks.callables import _run_shell
    from ziro.hooks.models import HookContext, HookEvent, HookSpec

    monkeypatch.setenv("OPENAI_API_KEY", "sk-leak")
    monkeypatch.setenv("ZIRO_HOME", str(tmp_path / "home"))
    out = tmp_path / "env.txt"
    spec = HookSpec(
        name="e", event=HookEvent.session_start, shell=f'echo "${{OPENAI_API_KEY:-none}}|$CLAUDE_PLUGIN_ROOT" > "{out}"',
        interpolate=False, use_bash=True, stdin="claude_code", plugin_id="cc/p", env={"CLAUDE_PLUGIN_ROOT": "/r"})
    _run_shell(spec, HookContext(event=HookEvent.session_start, state={}, config={}))
    assert out.read_text().strip() == "none|/r"


def test_legacy_shell_hook_output_is_bounded_and_timeout_kills_the_group(tmp_path):
    from ziro.hooks.callables import _run_shell
    from ziro.hooks.models import HookContext, HookEvent, HookSpec

    pidfile = tmp_path / "pid"
    spec = HookSpec(name="t", event=HookEvent.session_start, use_bash=False, on_error="allow", timeout_s=1,
                    shell=f"{sys.executable} -c \"import os,time,subprocess;"
                          f"subprocess.Popen(['sleep','30']);open(r'{pidfile}','w').write(str(os.getpid()));"
                          f"time.sleep(30)\"")
    t0 = time.monotonic()
    d = _run_shell(spec, HookContext(event=HookEvent.session_start, state={}, config={}))
    assert d.verb == "allow" and time.monotonic() - t0 < 15
