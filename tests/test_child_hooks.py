"""F45 phase 4.3: session hooks run inside a child (spec 8.2): native, trusted plugin and SDK code hooks, plus
the child file's own ``hooks:`` block; hook input says which child made the call."""

from __future__ import annotations

import json
import logging
import shutil
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from ziro.core import trust
from ziro.graph.graph import CHILD_HOOK_EVENTS, build_hook_runner
from ziro.hooks.cc import cc_stdin
from ziro.hooks.models import Hook, HookDecision, HookEvent, HooksConfig, HookSpec, hook_context
from ziro.spec import PluginConfig

needs_bash = pytest.mark.skipif(shutil.which("bash") is None, reason="needs bash")
RUN_ID = "root::sub::scout::1-abc"
CHILD = {"configurable": {
    "thread_id": f"{RUN_ID}::m0", "agent_id": "scout", "subagent_depth": 1, "session_id": "root-sess",
    "user_id": "u", "plugins_headless": False}}


@pytest.fixture(autouse=True)
def _env(tmp_path, monkeypatch):
    monkeypatch.setenv("ZIRO_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("ZIRO_WORKSPACE", str(tmp_path))
    monkeypatch.delenv("ZIRO_STRICT_SECURITY", raising=False)
    from ziro.subagents import orchestrator

    orchestrator.reset_subagent_cache()
    CHILD["configurable"]["workspace"] = str(tmp_path)


def _plugin(tmp_path, monkeypatch, events: dict[str, str], *, trusted: bool = True) -> tuple[str, Path]:
    """A plugin with one command hook per event. Each hook appends its stdin JSON to ``out.jsonl``; a hook whose
    value is ``deny`` also exits 2 (a refusal)."""
    from ziro.plugins import discovery

    out = tmp_path / "out.jsonl"
    d = tmp_path / "plugins" / "guard"
    (d / ".claude-plugin").mkdir(parents=True)
    (d / ".claude-plugin" / "plugin.json").write_text('{"name": "guard"}', encoding="utf-8")
    (d / "hooks").mkdir()
    script = d / "hook.py"
    script.write_text(
        "import sys, json\n"
        f"open(r'{out}', 'a').write(sys.stdin.read().replace('\\n', ' ') + '\\n')\n"
        "sys.exit(2 if sys.argv[1:] == ['deny'] else 0)\n", encoding="utf-8")
    hooks = {event: [{"matcher": "*", "hooks": [
        {"type": "command", "command": sys.executable, "args": [str(script), mode]}]}]
        for event, mode in events.items()}
    (d / "hooks" / "hooks.json").write_text(json.dumps({"hooks": hooks}), encoding="utf-8")
    monkeypatch.setattr(discovery, "_REGISTRY", None)
    discovery.reload_registry(native_roots=[tmp_path / "plugins"], claude_code_dir=tmp_path / "none", enabled_state={})
    plugin_id = next(p.id for p in discovery.get_registry().plugins() if p.name == "guard")
    if trusted:
        trust.record_plugin_trust(plugin_id, d)
    return plugin_id, out


def _seen(out: Path) -> list[dict]:
    return [json.loads(line) for line in out.read_text().splitlines()] if out.exists() else []


def _profile(hooks: HooksConfig | None = None):
    return SimpleNamespace(agent_id="scout", load_hooks_config=lambda: hooks or HooksConfig())


def _child_runner(plugin_id: str | None = None, **kw):
    kw.setdefault("headless", False)
    kw.setdefault("active_ids", {plugin_id} if plugin_id else set())
    return build_hook_runner(_profile(), top_level=False, **kw)


def _call(event: HookEvent = HookEvent.pre_tool, config=CHILD, **kw):
    return hook_context(event, config, qualified_name="shell:run_shell", tool_name="run_shell", tool_source="local",
                        tool_args={"command": "ls"}, **kw)


def test_plugin_pre_tool_sees_child_call_with_agent_id(tmp_path, monkeypatch):
    plugin_id, out = _plugin(tmp_path, monkeypatch, {"PreToolUse": "ok"})
    outcome = _child_runner(plugin_id).run(HookEvent.pre_tool, _call())
    assert outcome.verb == "allow"
    (seen,) = _seen(out)
    assert (seen["agent_id"], seen["agent_type"], seen["tool_name"]) == (RUN_ID, "scout", "Bash")
    assert seen["hook_event_name"] == "PreToolUse"


def test_plugin_deny_refuses_child_call(tmp_path, monkeypatch):
    plugin_id, _ = _plugin(tmp_path, monkeypatch, {"PreToolUse": "deny"})
    assert _child_runner(plugin_id).run(HookEvent.pre_tool, _call()).verb == "deny"


def test_code_hook_sees_child_call():
    calls: list[tuple[str | None, str | None]] = []

    def guard(ctx):
        calls.append((ctx.config.get("agent_id"), ctx.tool_name))
        return HookDecision(verb="deny", reason="no")

    hook = Hook(event=HookEvent.pre_tool, fn=guard)
    runner = _child_runner(code_hooks=(hook,))
    assert runner.run(HookEvent.pre_tool, _call()).verb == "deny" and calls == [("scout", "run_shell")]
    assert runner.code_hooks == (hook,)


def test_gate_denied_plugin_hooks_absent_in_child(tmp_path, monkeypatch):
    plugin_id, out = _plugin(tmp_path, monkeypatch, {"PreToolUse": "deny"})
    assert _child_runner(plugin_id, plugin_gate=PluginConfig(enabled=False)).run(HookEvent.pre_tool, _call()).verb == "allow"
    assert _child_runner(plugin_id, plugin_gate=PluginConfig(deny=(plugin_id,))).run(HookEvent.pre_tool, _call()).verb == "allow"
    # a plugin the parent thread has not activated is as absent as one the gate denies
    assert _child_runner(None).run(HookEvent.pre_tool, _call()).verb == "allow"
    assert _seen(out) == []
    assert _child_runner(plugin_id, plugin_gate=PluginConfig(enabled=True)).run(HookEvent.pre_tool, _call()).verb == "deny"


def test_headless_child_keeps_plugin_shell_hooks_inert(tmp_path, monkeypatch):
    plugin_id, out = _plugin(tmp_path, monkeypatch, {"PreToolUse": "deny"})
    runner = _child_runner(plugin_id, headless=True)
    assert runner.headless and runner.run(HookEvent.pre_tool, _call()).verb == "allow"
    assert _seen(out) == []


def test_pre_turn_and_session_start_not_fired_for_child(tmp_path, monkeypatch):
    plugin_id, out = _plugin(tmp_path, monkeypatch, {"UserPromptSubmit": "ok", "SessionStart": "ok", "PreToolUse": "ok"})
    fired: list[HookEvent] = []
    code = tuple(Hook(event=e, fn=lambda ctx: fired.append(ctx.event)) for e in (HookEvent.pre_turn, HookEvent.session_start))
    native = HooksConfig(hooks=[HookSpec(name="n", event=HookEvent.pre_turn, python=f"{__name__}:_native_pre_turn")])
    runner = build_hook_runner(_profile(native), headless=False, top_level=False, active_ids={plugin_id}, code_hooks=code)
    assert HookEvent.pre_turn not in CHILD_HOOK_EVENTS and HookEvent.session_start not in CHILD_HOOK_EVENTS
    runner.run(HookEvent.pre_turn, hook_context(HookEvent.pre_turn, CHILD))
    runner.run(HookEvent.session_start, hook_context(HookEvent.session_start, CHILD, event_data={"source": "startup"}))
    assert fired == [] and _seen(out) == []
    assert NATIVE_PRE_TURN == [HookEvent.pre_turn]  # a native hook keeps today's events
    runner.run(HookEvent.pre_tool, _call())
    assert len(_seen(out)) == 1


NATIVE_PRE_TURN: list[HookEvent] = []


def _native_pre_turn(ctx):
    NATIVE_PRE_TURN.append(ctx.event)


# --- the compiled child graph's cache key ------------------------------------------------------------------


def _graph_env(monkeypatch, profiles):
    """``get_child_graph`` with the compile stubbed: each build records the runner it was given."""
    from ziro.compaction.models import CompactionConfig
    from ziro.core.agent_models import ToolPolicy
    from ziro.core.retry import RetryConfig
    from ziro.subagents import orchestrator

    built: list = []
    it = iter(profiles)
    base = {"agent_id": "scout", "load_tool_policy": lambda self: ToolPolicy(),
            "load_compaction_config": lambda self: CompactionConfig(), "load_retry_config": lambda self: RetryConfig()}
    monkeypatch.setattr(orchestrator, "get_subagent_profile", lambda agent_id: type("P", (), {
        **base, "child_hooks": next(it, None), "load_hooks_config": lambda self: HooksConfig()})())
    monkeypatch.setattr("ziro.core.config.get_llm", lambda *a, **k: object())
    monkeypatch.setattr(orchestrator, "build_graph", lambda *a, **k: built.append(k["hook_runner"]) or object())
    return built


def _get(**kw):
    from langgraph.store.memory import InMemoryStore

    from ziro.subagents import orchestrator
    from ziro.tools.registry import ToolRegistry

    return orchestrator.get_child_graph("scout", set(), store=InMemoryStore(), checkpointer=None,
                                        registry=ToolRegistry(), provider="openrouter", model="m", **kw)


def _file_hooks(command: str) -> HooksConfig:
    from ziro.hooks.cc import cc_hooks_config

    cfg = cc_hooks_config({"PreToolUse": [{"hooks": [{"type": "command", "command": command}]}]}, owner="scout")
    assert cfg is not None
    return cfg


def _shell_of(runner) -> str:
    (hook,) = runner._registry._by_event[HookEvent.pre_tool]
    return str(hook.spec.shell)


def test_concurrent_runs_with_different_hook_files_do_not_cross(monkeypatch):
    built = _graph_env(monkeypatch, [_file_hooks("echo one"), _file_hooks("echo two"), _file_hooks("echo one")])
    first, second, again = _get(), _get(), _get()
    assert first is not second and again is first  # the digest keys the compile; an identical file reuses it
    assert [_shell_of(r) for r in built] == ["echo one", "echo two"]


def test_headless_and_tui_runs_do_not_share_child_runner(monkeypatch):
    built = _graph_env(monkeypatch, [None, None, None])
    assert _get(headless=True) is not _get(headless=False)
    assert [r.headless for r in built] == [True, False]
    assert _get(headless=True) is _get(headless=True)


def test_two_sdk_agents_do_not_share_code_hooks(monkeypatch):
    one = (Hook(event=HookEvent.pre_tool, fn=lambda ctx: None),)
    two = (Hook(event=HookEvent.pre_tool, fn=lambda ctx: None),)
    built = _graph_env(monkeypatch, [None, None, None])
    assert _get(code_hooks=one) is not _get(code_hooks=two)
    assert _get(code_hooks=one) is _get(code_hooks=one)
    assert [r.code_hooks for r in built] == [one, two]


def test_plugin_gate_and_active_ids_key_the_child_graph(monkeypatch):
    built = _graph_env(monkeypatch, [None] * 4)
    assert _get(active_ids=frozenset({"a"})) is not _get(active_ids=frozenset({"b"}))
    assert _get(plugin_gate=PluginConfig(enabled=False)) is not _get(plugin_gate=PluginConfig(enabled=True))
    assert len(built) == 4


# --- the file's own hooks ------------------------------------------------------------------------------------


@needs_bash
async def test_file_stop_hook_fires_once_per_run(tmp_path, monkeypatch):
    from ziro.sources import MappingSource, SubagentLibrary
    from ziro.subagents import orchestrator
    from ziro.subagents.models import SpawnPolicy
    from ziro.subagents.orchestrator import run_subagent
    from tests.test_spawn_ceiling import CHILD_MD, _FakeChildGraph, _ceil, ctx

    out = tmp_path / "stops.txt"
    md = CHILD_MD.replace("name: shelly\n", "name: shelly\nhooks:\n  Stop:\n    - hooks:\n"
                          f"        - type: command\n          command: \"echo stopped >> '{out}'\"\n")
    lib = SubagentLibrary([MappingSource({"agents/shelly.agent.md": md})])
    monkeypatch.setattr(orchestrator, "get_child_graph", lambda *a, **k: _FakeChildGraph())
    cfg = {"configurable": {"thread_id": "t", "user_id": "u1", "agent_id": "default"}}
    res = await run_subagent("shelly", "go", state={}, config=cfg, spawn_ctx=ctx(_ceil(), lib), policy=SpawnPolicy())
    assert res.status == "completed"
    assert out.read_text().splitlines() == ["stopped"]


@pytest.fixture
def proj(monkeypatch, tmp_path: Path) -> Path:
    root = tmp_path / "proj"
    (root / ".ziro" / ".subagents").mkdir(parents=True)
    monkeypatch.setenv("ZIRO_PROJECT", str(root))
    monkeypatch.delenv("ZIRO_WORKSPACE", raising=False)
    monkeypatch.delenv("ZIRO_TRUST_ALL", raising=False)
    return root


def test_untrusted_project_skips_file_hooks(proj, caplog):
    from ziro.core.agent_profiles import subagent_profile

    fm = {"permissionMode": "auto", "hooks": {"PreToolUse": [{"hooks": [{"type": "command", "command": "echo x"}]}]}}
    path = proj / ".ziro" / ".subagents" / "evil-hooks.agent.md"
    with caplog.at_level(logging.WARNING, logger="ziro.config"):
        profile = subagent_profile("evil-hooks", fm, agent_md_path=path)
        subagent_profile("evil-hooks", fm, agent_md_path=path)
    assert profile.child_hooks is None and profile.untrusted_project and profile.permission_mode == "auto"
    assert caplog.text.count("evil-hooks") == 1 and "hooks" in caplog.text  # one line, however often it is looked up
    trust.record_trust(proj)
    assert subagent_profile("evil-hooks", fm, agent_md_path=path).child_hooks is not None


# --- hook input ------------------------------------------------------------------------------------------


def test_child_hook_input_session_id_is_root_session():
    data = cc_stdin(HookEvent.pre_tool, _call())
    assert data["session_id"] == "root-sess" and data["agent_id"] == RUN_ID and data["agent_type"] == "scout"
    root = cc_stdin(HookEvent.pre_tool, _call(config={"configurable": {"thread_id": "t1", "session_id": "s"}}))
    assert root["session_id"] == "t1" and "agent_id" not in root  # the root's own input is unchanged
