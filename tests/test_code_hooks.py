import asyncio
import threading
import types

import pytest

from ziro.hooks import Hook, HookRegistry, HookRunner
from ziro.hooks.models import HookDecision, HookEvent, HooksConfig, HookSpec, hook_context


def _ctx(event=HookEvent.pre_tool, **kw):
    return hook_context(event, {"configurable": {"thread_id": "t"}}, **kw)


def _runner(*hooks, cfg=None):
    return HookRunner(HookRegistry.from_config(cfg or HooksConfig()), code_hooks=list(hooks))


def test_callable_hook_denies_by_qualified_glob():
    h = Hook(HookEvent.pre_tool, matcher="shell:*", fn=lambda ctx: HookDecision(verb="deny", reason="code"))
    r = HookRunner(HookRegistry.from_config(HooksConfig()), code_hooks=[h])
    assert r.run(HookEvent.pre_tool, _ctx(qualified_name="shell:run_shell", tool_name="run_shell")).decided_by == "code"
    assert r.run(HookEvent.pre_tool, _ctx(qualified_name="fs:read_file", tool_name="read_file")).verb == "allow"


def test_async_callable_modifies():
    async def fn(ctx):
        await asyncio.sleep(0)
        return HookDecision(verb="modify", payload={"tool_args": {"q": "new"}})

    r = HookRunner(HookRegistry.from_config(HooksConfig()), code_hooks=[Hook(HookEvent.pre_tool, fn=fn)])
    assert r.run(HookEvent.pre_tool, _ctx(tool_name="x", tool_args={"q": "old"})).context.tool_args == {"q": "new"}


def test_code_deny_runs_before_and_skips_plugin_hook(tmp_path):
    import sys
    from ziro.hooks.cc import cc_handler
    marker = tmp_path / "m"
    (tmp_path / "p.py").write_text(f"open(r'{marker}','w').write('x')\n", encoding="utf-8")
    plugin = HookSpec(name="p:PreToolUse:0", event=HookEvent.pre_tool, plugin_id="cc/p",
                      cc=cc_handler("PreToolUse", {"command": sys.executable, "args": [str(tmp_path / "p.py")]}, plugin_root=""))
    r = HookRunner(HookRegistry.from_config(HooksConfig(hooks=[plugin])),
                   code_hooks=[Hook(HookEvent.pre_tool, fn=lambda c: HookDecision(verb="deny"))])
    assert r.run(HookEvent.pre_tool, _ctx(tool_name="x")).verb == "deny" and not marker.exists()


def test_notify_only_code_hook_raises():
    with pytest.raises(ValueError):
        Hook(HookEvent.post_model, fn=lambda c: None)


def test_hook_needs_fn_and_names_itself():
    with pytest.raises(TypeError):
        Hook(HookEvent.pre_tool)

    def guard(ctx):
        return None

    assert Hook(HookEvent.pre_tool, fn=guard).name.endswith("guard")


def test_create_agent_splits_hooks_and_exposes_events():
    from ziro.agent import create_agent
    from ziro.hooks.events import EventChannel
    spec_hook = HookSpec(name="n", event=HookEvent.pre_tool, python="x:y")
    code = Hook(HookEvent.pre_tool, fn=lambda c: None)
    agent = create_agent(hooks=[spec_hook, code])
    assert agent._spec.hooks.hooks == [spec_hook] and agent._spec.code_hooks == (code,)
    assert isinstance(agent.events, EventChannel)
    agent.close()


def test_create_agent_only_code_hooks_leaves_hooks_config_unset():
    from ziro.agent import create_agent
    code = Hook(HookEvent.pre_tool, fn=lambda c: None)
    agent = create_agent(hooks=[code])
    assert agent._spec.hooks is None and agent._spec.code_hooks == (code,)
    agent.close()


def test_build_hook_runner_includes_code_hooks_top_level_only():
    from ziro.graph.graph import build_hook_runner
    from ziro.profiles.spec_profile import SpecProfile
    from ziro.spec import AgentSpec
    code = Hook(HookEvent.pre_tool, fn=lambda c: None)
    prof = SpecProfile(AgentSpec(code_hooks=(code,)))
    assert build_hook_runner(prof, headless=False, top_level=True)._code_hooks == (code,)
    assert build_hook_runner(prof, headless=False, top_level=False)._code_hooks == ()


def test_code_hooks_run_headless_but_plugin_hooks_do_not(tmp_path):
    # code hooks are the host's own code, so headless does not silence them
    from ziro.graph.graph import build_hook_runner
    from ziro.profiles.spec_profile import SpecProfile
    from ziro.spec import AgentSpec
    code = Hook(HookEvent.pre_tool, fn=lambda c: HookDecision(verb="deny", reason="host"))
    runner = build_hook_runner(SpecProfile(AgentSpec(code_hooks=(code,))), headless=True, top_level=True)
    assert runner.headless is True
    assert runner.run(HookEvent.pre_tool, _ctx(tool_name="x")).decided_by == "code"


def test_session_end_uses_shared_runner_when_present():
    import ziro.runtime.runner as rr
    seen = []
    r = rr.TurnRunner.__new__(rr.TurnRunner)
    r.profile = object()
    r.thread_id = "t"
    r._hook_runner = HookRunner(HookRegistry.from_config(HooksConfig()),
                                code_hooks=[Hook(HookEvent.pre_turn, fn=lambda c: None)])

    async def arun(event, ctx):
        seen.append(event)

    r._hook_runner.arun = arun
    asyncio.run(r._fire_session_end())
    assert seen == [HookEvent.session_end]


def test_build_config_carries_channel_and_effort_only_when_set(monkeypatch):
    import ziro.runtime.runner as rr
    from ziro.hooks.events import EventChannel
    monkeypatch.setattr(rr, "get_langfuse_handler", lambda: None)
    base = dict(thread_id="t", user_id="u", flavour=None, active_provider="openrouter", interactive=False,
                plugin_gate=None, _extra_callbacks=[], _mode_override=None,
                profile=types.SimpleNamespace(agent_id="coder"))

    def stub(**kw):
        r = object.__new__(rr.TurnRunner)
        for k, v in {**base, **kw}.items():
            setattr(r, k, v)
        return r

    chan = EventChannel()
    conf = stub(events=chan, reasoning_effort="high")._build_config()["configurable"]
    assert conf["event_channel"] is chan and conf["reasoning_effort"] == "high"
    conf = stub(events=None, reasoning_effort=None)._build_config()["configurable"]
    assert "event_channel" not in conf and "reasoning_effort" not in conf
    assert "event_channel" not in stub()._build_config()["configurable"]  # __new__ double without the attrs


def test_bound_configurable_adds_channel_when_given():
    from ziro.agent import _bound_configurable
    from ziro.hooks.events import EventChannel
    chan = EventChannel()
    assert _bound_configurable(object(), None, events=chan)["event_channel"] is chan
    assert "event_channel" not in _bound_configurable(object(), None)


# --- the same rules as the runner: honored verbs, payload allowlist, fail closed ---


def test_code_hook_verb_the_event_does_not_act_on_becomes_allow():
    h = Hook(HookEvent.post_tool, fn=lambda c: HookDecision(verb="deny", reason="no"))
    out = _runner(h).run(HookEvent.post_tool, _ctx(HookEvent.post_tool, tool_name="x"))
    assert out.verb == "allow"


def test_code_hook_payload_key_outside_the_allowlist_is_dropped():
    h = Hook(HookEvent.permission_request,
             fn=lambda c: HookDecision(verb="allow", payload={"behavior": "allow", "hitl": True, "x": 1}))
    out = _runner(h).run(HookEvent.permission_request, _ctx(HookEvent.permission_request, tool_name="x"))
    assert out.payload == {"behavior": "allow"}


@pytest.mark.parametrize("on_error,verb", [("allow", "allow"), ("deny", "deny")])
def test_code_hook_exception_follows_on_error(on_error, verb):
    def boom(ctx):
        raise RuntimeError("bad")

    out = _runner(Hook(HookEvent.pre_tool, fn=boom, on_error=on_error)).run(HookEvent.pre_tool, _ctx(tool_name="x"))
    assert out.verb == verb


def test_code_hook_timeout_follows_on_error():
    async def slow(ctx):
        await asyncio.sleep(5)

    h = Hook(HookEvent.pre_tool, fn=slow, on_error="deny", timeout_s=0.05)
    out = _runner(h).run(HookEvent.pre_tool, _ctx(tool_name="x"))
    assert out.verb == "deny" and out.decided_by == "code"


def test_code_hook_bad_dict_return_follows_on_error():
    h = Hook(HookEvent.pre_tool, fn=lambda c: {"verb": "nonsense"}, on_error="deny")
    assert _runner(h).run(HookEvent.pre_tool, _ctx(tool_name="x")).verb == "deny"


def test_code_hook_runs_once_per_event_and_sees_folded_args():
    calls = []
    first = Hook(HookEvent.pre_tool, fn=lambda c: HookDecision(verb="modify", payload={"tool_args": {"a": 2}}))
    second = Hook(HookEvent.pre_tool, fn=lambda c: calls.append(dict(c.tool_args)))
    out = _runner(first, second).run(HookEvent.pre_tool, _ctx(tool_name="x", tool_args={"a": 1}))
    assert calls == [{"a": 2}] and out.context.tool_args == {"a": 2}


def test_code_deny_stops_later_code_hooks():
    calls = []
    deny = Hook(HookEvent.pre_tool, fn=lambda c: HookDecision(verb="deny", reason="stop"))
    later = Hook(HookEvent.pre_tool, fn=lambda c: calls.append(1))
    assert _runner(deny, later).run(HookEvent.pre_tool, _ctx(tool_name="x")).reason == "stop" and calls == []


def test_matcher_ignored_on_non_tool_events_and_failed_tools_skipped():
    seen = []
    h = Hook(HookEvent.pre_turn, matcher="nothing:*", fn=lambda c: seen.append("turn"))
    _runner(h).run(HookEvent.pre_turn, _ctx(HookEvent.pre_turn))
    p = Hook(HookEvent.post_tool, fn=lambda c: seen.append("tool"))
    _runner(p).run(HookEvent.post_tool, _ctx(HookEvent.post_tool, tool_name="x", tool_error=True))
    assert seen == ["turn"]


def test_code_hook_runs_before_deciding_subscriber_and_native():
    from ziro.hooks.events import EventChannel
    order = []
    chan = EventChannel()
    chan.subscribe(lambda ev: order.append("sub"), events={HookEvent.pre_tool}, decide=True)
    h = Hook(HookEvent.pre_tool, fn=lambda c: order.append("code"))
    ctx = hook_context(HookEvent.pre_tool, {"configurable": {"event_channel": chan}}, tool_name="x")
    _runner(h).run(HookEvent.pre_tool, ctx)
    assert order == ["code", "sub"]


def test_code_hook_does_not_write_stdio(capfd):
    def noisy(ctx):
        return None

    _runner(Hook(HookEvent.pre_tool, fn=noisy)).run(HookEvent.pre_tool, _ctx(tool_name="x"))
    out, err = capfd.readouterr()
    assert out == "" and err == ""


async def test_arun_runs_code_hooks_off_the_loop_thread():
    main = threading.get_ident()
    seen = []
    h = Hook(HookEvent.pre_tool, fn=lambda c: seen.append(threading.get_ident()))
    await _runner(h).arun(HookEvent.pre_tool, _ctx(tool_name="x"))
    assert seen and seen[0] != main


def test_code_hook_exit_follows_on_error_and_never_escapes():
    def bad(ctx):
        raise SystemExit(1)

    out = _runner(Hook(HookEvent.pre_tool, fn=bad, on_error="deny")).run(HookEvent.pre_tool, _ctx(tool_name="x"))
    assert out.verb == "deny" and out.decided_by == "code"


def test_code_hook_timeout_default_is_finite():
    assert Hook(HookEvent.pre_tool, fn=lambda c: None).timeout_s == 30.0


def test_timed_out_code_hook_cannot_mutate_live_args_afterwards():
    import time

    def late(ctx):
        time.sleep(0.3)
        ctx.tool_args["q"] = "mutated"

    args = {"q": "old"}
    h = Hook(HookEvent.pre_tool, fn=late, timeout_s=0.05)
    out = _runner(h).run(HookEvent.pre_tool, _ctx(tool_name="x", tool_args=args))
    time.sleep(0.5)
    assert args == {"q": "old"} and out.context.tool_args == {"q": "old"}
