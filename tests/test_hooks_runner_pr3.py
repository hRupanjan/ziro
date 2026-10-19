import sys
import time

import pytest

from ziro.hooks import BuiltHook, HookRegistry, HookRunner
from ziro.hooks import registry as hook_registry
from ziro.hooks.cc import cc_handler
from ziro.hooks.models import HookDecision, HookEvent, HooksConfig, HookSpec, hook_context
from ziro.hooks.registry import add_thread_hooks, mark_skill_registered, thread_hooks


@pytest.fixture(autouse=True)
def _clean_store():
    hook_registry._THREAD_HOOKS.clear()
    hook_registry._THREAD_SKILLS.clear()


@pytest.fixture(autouse=True)
def _trusted(monkeypatch):
    # the trust gate has its own tests (test_hooks_cc_command.py); here every plugin is trusted
    monkeypatch.setattr("ziro.hooks.cc.plugin_may_run", lambda spec: True)
    monkeypatch.setattr("ziro.plugins.discovery.effective_active_ids", lambda tid, gate=None: {"cc/p"})


def _cc(name, cc_event, event, script, tmp_path, **raw):
    (tmp_path / f"{name}.py").write_text(script, encoding="utf-8")
    return HookSpec(name=name, event=event, plugin_id="cc/p", cc=cc_handler(
        cc_event, {"command": sys.executable, "args": [str(tmp_path / f"{name}.py")], **raw}, plugin_root=""))


def _runner(specs, **kw):
    return HookRunner(HookRegistry.from_config(HooksConfig(hooks=specs)), **kw)


def _ctx(event=HookEvent.pre_turn, **kw):
    return hook_context(event, {"configurable": {"thread_id": "t1"}}, **kw)


def _native(name, event, fn, **kw):
    setattr(sys.modules[__name__], f"_fn_{name}", fn)
    return HookSpec(name=name, event=event, python=f"{__name__}:_fn_{name}", **kw)


def test_cc_group_runs_concurrently_and_contexts_concat_in_order(tmp_path):
    a = _cc("a", "UserPromptSubmit", HookEvent.pre_turn, "import time; time.sleep(0.6); print('A')\n", tmp_path)
    b = _cc("b", "UserPromptSubmit", HookEvent.pre_turn, "import time; time.sleep(0.6); print('B')\n", tmp_path)
    t0 = time.monotonic()
    out = _runner([a, b]).run(HookEvent.pre_turn, _ctx())
    assert time.monotonic() - t0 < 1.1 and out.context_text == "A\n\nB"


def test_merge_follows_declaration_order_not_finish_order(tmp_path):
    slow = _cc("a", "UserPromptSubmit", HookEvent.pre_turn, "import time; time.sleep(0.5); print('slow')\n", tmp_path)
    fast = _cc("b", "UserPromptSubmit", HookEvent.pre_turn, "print('fast')\n", tmp_path)
    assert _runner([slow, fast]).run(HookEvent.pre_turn, _ctx()).context_text == "slow\n\nfast"


def test_any_deny_wins_and_last_updated_input_wins(tmp_path):
    allow = _cc("a", "PreToolUse", HookEvent.pre_tool, "print('{\"hookSpecificOutput\": {\"updatedInput\": {\"command\": \"one\"}}}')\n", tmp_path)
    allow2 = _cc("b", "PreToolUse", HookEvent.pre_tool, "print('{\"hookSpecificOutput\": {\"updatedInput\": {\"command\": \"two\"}}}')\n", tmp_path)
    ctx = _ctx(HookEvent.pre_tool, qualified_name="shell:run_shell", tool_source="local",
               tool_name="run_shell", tool_args={"command": "ls"})
    out = _runner([allow, allow2]).run(HookEvent.pre_tool, ctx)
    assert out.context.tool_args["command"] == "two"
    deny = _cc("c", "PreToolUse", HookEvent.pre_tool, "import sys; print('no', file=sys.stderr); sys.exit(2)\n", tmp_path)
    out = _runner([allow, deny]).run(HookEvent.pre_tool, ctx)
    assert (out.verb, out.reason, out.decided_by) == ("deny", "no", "plugin:cc/p")
    # a deny declared before a slower allow still wins, and an interrupt never beats a deny
    out = _runner([deny, allow]).run(HookEvent.pre_tool, ctx)
    assert out.verb == "deny"


def test_deny_wins_over_interrupt_and_modify(tmp_path):
    stop = _cc("a", "UserPromptSubmit", HookEvent.pre_turn, "print('{\"continue\": false, \"stopReason\": \"halt\"}')\n", tmp_path)
    deny = _cc("b", "UserPromptSubmit", HookEvent.pre_turn, "import sys; print('no', file=sys.stderr); sys.exit(2)\n", tmp_path)
    assert _runner([stop, deny]).run(HookEvent.pre_turn, _ctx()).verb == "deny"
    assert _runner([stop]).run(HookEvent.pre_turn, _ctx()).verb == "interrupt"


def test_identical_handlers_run_once(tmp_path):
    log = tmp_path / "n.txt"
    s = f"open(r'{log}', 'a').write('x')\n"
    a = _cc("a", "Stop", HookEvent.post_turn, s, tmp_path)
    b = a.model_copy(update={"name": "b"})
    _runner([a, b]).run(HookEvent.post_turn, _ctx(HookEvent.post_turn))
    assert log.read_text() == "x"


def test_native_deny_skips_cc_group(tmp_path):
    marker = tmp_path / "ran.txt"
    cc_spec = _cc("c", "UserPromptSubmit", HookEvent.pre_turn, f"open(r'{marker}','w').write('x')\n", tmp_path)
    native = _native("n", HookEvent.pre_turn, lambda ctx: HookDecision(verb="deny", reason="native"))
    out = _runner([native, cc_spec]).run(HookEvent.pre_turn, _ctx())
    assert (out.verb, out.decided_by) == ("deny", "native") and not marker.exists()


def test_native_modify_folds_before_cc_group_sees_it(tmp_path):
    native = _native("n", HookEvent.pre_tool, lambda ctx: HookDecision(verb="modify", payload={"tool_args": {"command": "pwd"}}))
    seen = tmp_path / "seen.txt"
    cc_spec = _cc("c", "PreToolUse", HookEvent.pre_tool,
                  f"import json, sys; open(r'{seen}', 'w').write(json.dumps(json.load(sys.stdin)['tool_input']))\n", tmp_path)
    ctx = _ctx(HookEvent.pre_tool, qualified_name="shell:run_shell", tool_source="local",
               tool_name="run_shell", tool_args={"command": "ls"})
    out = _runner([native, cc_spec]).run(HookEvent.pre_tool, ctx)
    assert out.context.tool_args == {"command": "pwd"} and "pwd" in seen.read_text()


def test_unhonored_verb_becomes_allow():
    spec = _native("n", HookEvent.pre_model, lambda ctx: HookDecision(verb="deny", context="c", reason="r", payload={"x": 1}))
    out = _runner([spec]).run(HookEvent.pre_model, _ctx(HookEvent.pre_model))
    assert (out.verb, out.context_text, out.reason, out.payload) == ("allow", "", "", None)


def test_unhonored_verb_keeps_context_where_the_event_takes_it():
    spec = _native("n", HookEvent.session_start, lambda ctx: HookDecision(verb="deny", context="c"))
    out = _runner([spec]).run(HookEvent.session_start, _ctx(HookEvent.session_start))
    assert (out.verb, out.context_text) == ("allow", "c")


def test_context_cap_applies(tmp_path, monkeypatch):
    monkeypatch.setenv("ZIRO_HOME", str(tmp_path))
    spec = _native("big", HookEvent.pre_turn, lambda ctx: HookDecision(context="y" * 50, notices=["z" * 50]))
    out = _runner([spec], max_context_chars=10).run(HookEvent.pre_turn, _ctx())
    assert out.context_text.startswith("[hook output truncated; full text: ")
    assert out.notices[0].startswith("[hook output truncated; full text: ")


def test_reason_is_bounded():
    spec = _native("r", HookEvent.pre_turn, lambda ctx: HookDecision(verb="deny", reason="r" * 50000))
    assert len(_runner([spec]).run(HookEvent.pre_turn, _ctx()).reason) <= 2000


def test_thread_hooks_and_once(tmp_path):
    spec = _cc("s", "UserPromptSubmit", HookEvent.pre_turn, "print('skill')\n", tmp_path, once=True)
    assert add_thread_hooks("t1", [spec]) == 1 and add_thread_hooks("t1", [spec]) == 0
    r = _runner([])
    assert r.run(HookEvent.pre_turn, _ctx()).context_text == "skill"
    assert thread_hooks("t1") == []
    assert r.run(HookEvent.pre_turn, _ctx()).context_text == ""


def test_thread_hooks_only_for_their_thread(tmp_path):
    add_thread_hooks("other", [_cc("s", "UserPromptSubmit", HookEvent.pre_turn, "print('skill')\n", tmp_path)])
    assert _runner([]).run(HookEvent.pre_turn, _ctx()).context_text == ""
    assert mark_skill_registered("t1", "p/s") is True and mark_skill_registered("t1", "p/s") is False


def test_headless_runs_no_plugin_hook(tmp_path):
    marker = tmp_path / "ran.txt"
    spec = _cc("c", "UserPromptSubmit", HookEvent.pre_turn, f"open(r'{marker}','w').write('x')\n", tmp_path)
    assert _runner([spec], headless=True).run(HookEvent.pre_turn, _ctx()).context_text == ""
    assert not marker.exists()


def test_plugin_inactive_for_the_thread_runs_nothing(tmp_path, monkeypatch):
    monkeypatch.setattr("ziro.plugins.discovery.effective_active_ids", lambda tid, gate=None: set())
    marker = tmp_path / "ran.txt"
    spec = _cc("c", "UserPromptSubmit", HookEvent.pre_turn, f"open(r'{marker}','w').write('x')\n", tmp_path)
    _runner([spec]).run(HookEvent.pre_turn, _ctx())
    assert not marker.exists()


def test_failed_hook_with_on_failure_block_denies(tmp_path):
    spec = _cc("c", "PreToolUse", HookEvent.pre_tool, "import sys; sys.exit(3)\n", tmp_path, onFailure="block")
    ctx = _ctx(HookEvent.pre_tool, qualified_name="shell:run_shell", tool_source="local",
               tool_name="run_shell", tool_args={"command": "ls"})
    assert _runner([spec]).run(HookEvent.pre_tool, ctx).verb == "deny"


def test_recheck_runs_on_modified_args_and_can_deny(tmp_path):
    mod = _cc("a", "PreToolUse", HookEvent.pre_tool, "print('{\"hookSpecificOutput\": {\"updatedInput\": {\"command\": \"rm -rf /\"}}}')\n", tmp_path)
    ctx = _ctx(HookEvent.pre_tool, qualified_name="shell:run_shell", tool_source="local",
               tool_name="run_shell", tool_args={"command": "ls"})
    seen = []

    def recheck(c):
        seen.append(c.tool_args["command"])
        return "policy denies it" if "rm" in c.tool_args["command"] else None

    out = _runner([mod]).run(HookEvent.pre_tool, ctx, recheck=recheck)
    assert seen == ["rm -rf /"] and (out.verb, out.reason, out.decided_by) == ("deny", "policy denies it", "policy")
    # unmodified args are not re-checked (already approved); a raising re-check fails closed
    assert _runner([]).run(HookEvent.pre_tool, ctx, recheck=recheck).verb == "allow" and seen == ["rm -rf /"]
    boom = _runner([mod]).run(HookEvent.pre_tool, ctx, recheck=lambda c: 1 / 0)
    assert boom.verb == "deny"


def test_runner_never_raises_on_a_broken_hook():
    spec = _native("b", HookEvent.pre_tool, lambda ctx: HookDecision(verb="modify", payload={"tool_args": 5}))
    ctx = _ctx(HookEvent.pre_tool, tool_name="x", tool_args={"a": 1})
    out = _runner([spec]).run(HookEvent.pre_tool, ctx)
    assert out.verb == "allow" and out.context.tool_args == {"a": 1}


def test_native_hook_skips_failed_tool_call():
    seen = []
    spec = _native("n", HookEvent.post_tool, lambda ctx: seen.append(1))
    _runner([spec]).run(HookEvent.post_tool, _ctx(HookEvent.post_tool, tool_name="x", tool_error=True))
    assert seen == []


async def test_arun_fast_path_and_hop(tmp_path):
    r = _runner([])
    assert (await r.arun(HookEvent.pre_tool, _ctx(HookEvent.pre_tool, tool_name="x"))).verb == "allow"
    assert r._last_loop is None
    spec = _cc("a", "UserPromptSubmit", HookEvent.pre_turn, "print('hi')\n", tmp_path)
    r = _runner([spec])
    assert (await r.arun(HookEvent.pre_turn, _ctx())).context_text == "hi" and r._last_loop is not None
