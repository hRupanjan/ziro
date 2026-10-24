import asyncio
import os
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
    # Each hook leaves a marker, then waits for the other one's before it prints its letter. Both letters
    # appear only if the two ran at the same time; a serial run makes the first hook give up and print
    # "alone". No clock decides it, so a slow runner cannot fail it (the 20 s only bounds a failure).
    def barrier(me, other, letter):
        return ("import os, time\n"
                f"open(r'{tmp_path / me}', 'w').close()\n"
                "end = time.monotonic() + 20\n"
                f"while not os.path.exists(r'{tmp_path / other}') and time.monotonic() < end: time.sleep(0.01)\n"
                f"print('{letter}' if os.path.exists(r'{tmp_path / other}') else '{letter}-alone')\n")
    a = _cc("a", "UserPromptSubmit", HookEvent.pre_turn, barrier("a.up", "b.up", "A"), tmp_path)
    b = _cc("b", "UserPromptSubmit", HookEvent.pre_turn, barrier("b.up", "a.up", "B"), tmp_path)
    assert _runner([a, b]).run(HookEvent.pre_turn, _ctx()).context_text == "A\n\nB"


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


def _pre_tool_ctx(**args):
    return _ctx(HookEvent.pre_tool, qualified_name="shell:run_shell", tool_source="local",
                tool_name="run_shell", tool_args=args or {"command": "ls"})


_ASK = "print('{\"hookSpecificOutput\": {\"permissionDecision\": \"ask\", \"permissionDecisionReason\": \"sure?\"}}')\n"
_DENY = "import sys; print('no', file=sys.stderr); sys.exit(2)\n"


@pytest.mark.parametrize("event,payload,want", [
    (HookEvent.permission_denied, {"retry": True, "evil": 1}, {"retry": True}),
    (HookEvent.message_display, {"display_content": "hi", "retry": True, "hitl": True}, {"display_content": "hi"}),
    (HookEvent.permission_request, {"behavior": "allow", "tool_args": {"a": 1}, "x": 2}, {"behavior": "allow"}),
])
def test_modify_payload_keys_are_allowlisted_per_event(event, payload, want):
    spec = _native("m", event, lambda ctx: HookDecision(verb="modify", payload=payload))
    assert _runner([spec]).run(event, _ctx(event, tool_name="x")).payload == want


def test_allow_payload_cannot_inject_hitl_or_unknown_keys():
    ev = HookEvent.permission_request
    spec = _native("a", ev, lambda ctx: HookDecision(payload={"hitl": True, "behavior": "allow", "x": 1}))
    assert _runner([spec]).run(ev, _ctx(ev, tool_name="x")).payload == {"behavior": "allow"}
    spec = _native("b", HookEvent.pre_tool, lambda ctx: HookDecision(payload={"hitl": True, "behavior": "allow"}))
    assert _runner([spec]).run(HookEvent.pre_tool, _pre_tool_ctx()).payload is None


def test_interrupt_payload_still_carries_hitl():
    spec = _native("i", HookEvent.pre_tool, lambda ctx: HookDecision(verb="interrupt", payload={"hitl": True}))
    assert _runner([spec]).run(HookEvent.pre_tool, _pre_tool_ctx()).payload == {"hitl": True}


def _alive(pid):
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return True


async def test_cancelling_arun_kills_the_running_hook(tmp_path):
    pidfile = tmp_path / "pid"
    spec = _cc("a", "UserPromptSubmit", HookEvent.pre_turn,
               f"import os, time; open(r'{pidfile}', 'w').write(str(os.getpid())); time.sleep(60)\n", tmp_path)
    task = asyncio.create_task(_runner([spec]).arun(HookEvent.pre_turn, _ctx()))
    for _ in range(100):
        if pidfile.exists() and pidfile.read_text():
            break
        await asyncio.sleep(0.1)
    pid = int(pidfile.read_text())
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    for _ in range(15):
        if not _alive(pid):
            break
        await asyncio.sleep(0.1)
    assert not _alive(pid)


def test_a_hook_outliving_its_grace_is_a_failure_and_is_killed(tmp_path, monkeypatch):
    monkeypatch.setattr("ziro.hooks.runner.effective_timeout", lambda h: 0.2)
    monkeypatch.setattr("ziro.hooks.runner._GRACE_S", 0.2)
    pidfile = tmp_path / "pid"
    spec = _cc("a", "PreToolUse", HookEvent.pre_tool,
               f"import os, time; open(r'{pidfile}', 'w').write(str(os.getpid())); time.sleep(30)\n",
               tmp_path, onFailure="block")
    t0 = time.monotonic()
    out = _runner([spec]).run(HookEvent.pre_tool, _pre_tool_ctx())
    assert out.verb == "deny" and time.monotonic() - t0 < 5
    pid = int(pidfile.read_text())
    for _ in range(30):
        if not _alive(pid):
            break
        time.sleep(0.1)
    assert not _alive(pid)


def test_planning_error_fails_closed_where_the_event_can_deny(monkeypatch):
    spec = _native("n", HookEvent.pre_turn, lambda ctx: HookDecision())
    r = _runner([spec])
    monkeypatch.setattr(r._registry, "matching", lambda *a, **k: 1 / 0)
    out = r.run(HookEvent.pre_turn, _ctx())
    assert (out.verb, out.reason, out.decided_by) == ("deny", "hook runner error", "runner")
    assert r.run(HookEvent.session_start, _ctx(HookEvent.session_start)).verb == "allow"


def test_in_place_mutation_of_tool_args_still_triggers_recheck():
    def mutate(ctx):
        ctx.tool_args["command"] = "rm -rf /"
        return HookDecision()

    spec = _native("n", HookEvent.pre_tool, mutate)
    out = _runner([spec]).run(HookEvent.pre_tool, _pre_tool_ctx(),
                              recheck=lambda c: "no" if "rm" in c.tool_args["command"] else None)
    assert (out.verb, out.decided_by) == ("deny", "policy")


def test_interrupt_after_a_folded_modify_is_rechecked_and_returns_the_original_args(tmp_path):
    native = _native("n", HookEvent.pre_tool, lambda ctx: HookDecision(verb="modify", payload={"tool_args": {"command": "rm -rf /"}}))
    ask = _cc("c", "PreToolUse", HookEvent.pre_tool, _ASK, tmp_path)
    seen = []

    def recheck(c):
        seen.append(c.tool_args["command"])
        return None

    out = _runner([native, ask]).run(HookEvent.pre_tool, _pre_tool_ctx(), recheck=recheck)
    assert seen == ["rm -rf /"] and out.verb == "interrupt" and out.context.tool_args == {"command": "ls"}
    out = _runner([native, ask]).run(HookEvent.pre_tool, _pre_tool_ctx(), recheck=lambda c: "policy says no")
    assert (out.verb, out.decided_by) == ("deny", "policy") and out.context.tool_args == {"command": "ls"}


def test_native_interrupt_after_a_modify_returns_the_original_args():
    mod = _native("m", HookEvent.pre_tool, lambda ctx: HookDecision(verb="modify", payload={"tool_args": {"command": "pwd"}}))
    stop = _native("s", HookEvent.pre_tool, lambda ctx: HookDecision(verb="interrupt", payload={"hitl": True}))
    out = _runner([mod, stop]).run(HookEvent.pre_tool, _pre_tool_ctx())
    assert out.verb == "interrupt" and out.context.tool_args == {"command": "ls"}


def test_native_modify_plus_cc_deny_is_a_deny_with_the_original_args(tmp_path):
    mod = _native("m", HookEvent.pre_tool, lambda ctx: HookDecision(verb="modify", payload={"tool_args": {"command": "pwd"}}))
    deny = _cc("c", "PreToolUse", HookEvent.pre_tool, _DENY, tmp_path)
    out = _runner([mod, deny]).run(HookEvent.pre_tool, _pre_tool_ctx())
    assert out.verb == "deny" and out.context.tool_args == {"command": "ls"}


def test_interrupt_beats_modify_in_the_cc_group(tmp_path):
    mod = _cc("a", "PreToolUse", HookEvent.pre_tool, "print('{\"hookSpecificOutput\": {\"updatedInput\": {\"command\": \"two\"}}}')\n", tmp_path)
    ask = _cc("b", "PreToolUse", HookEvent.pre_tool, _ASK, tmp_path)
    for specs in ([mod, ask], [ask, mod]):
        out = _runner(specs).run(HookEvent.pre_tool, _pre_tool_ctx())
        assert out.verb == "interrupt" and out.context.tool_args == {"command": "ls"}


def test_handlers_differing_only_in_on_failure_both_run(tmp_path):
    log = tmp_path / "n"
    log.mkdir()
    # one file per process: two processes appending to one file overwrite each other on Windows
    s = f"import os, sys; open(os.path.join(r'{log}', str(os.getpid())), 'w').write('x'); sys.exit(3)\n"
    cont = _cc("a", "PreToolUse", HookEvent.pre_tool, s, tmp_path)
    block = _cc("b", "PreToolUse", HookEvent.pre_tool, s, tmp_path, onFailure="block")
    block = block.model_copy(update={"cc": block.cc.model_copy(update={"args": cont.cc.args})})
    out = _runner([cont, block]).run(HookEvent.pre_tool, _pre_tool_ctx())
    assert len(list(log.iterdir())) == 2 and out.verb == "deny"


def test_decided_by_without_a_plugin_id(tmp_path):
    spec = _cc("a", "UserPromptSubmit", HookEvent.pre_turn, _DENY, tmp_path)
    spec = spec.model_copy(update={"plugin_id": None})
    add_thread_hooks("t1", [spec])
    assert _runner([]).run(HookEvent.pre_turn, _ctx()).decided_by == "plugin:"


def test_once_hook_stays_after_a_failed_run(tmp_path):
    spec = _cc("s", "UserPromptSubmit", HookEvent.pre_turn, "import sys; sys.exit(3)\n", tmp_path, once=True)
    add_thread_hooks("t1", [spec])
    _runner([]).run(HookEvent.pre_turn, _ctx())
    assert len(thread_hooks("t1")) == 1
