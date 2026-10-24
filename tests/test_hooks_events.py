import asyncio
import contextlib
import threading
import time

import pytest

from ziro.hooks import HookRegistry, HookRunner
from ziro.hooks.events import EventChannel, EventDecision, lifecycle_event
from ziro.hooks.models import HookDecision, HookEvent, HooksConfig, hook_context


def _ctx(ch, event=HookEvent.pre_tool, **kw):
    return hook_context(event, {"configurable": {"thread_id": "t", "event_channel": ch,
                                                 "subagent_depth": kw.pop("depth", 0)}}, **kw)


def _runner():
    return HookRunner(HookRegistry.from_config(HooksConfig()))


def _wait(pred, s=2.0):
    end = time.monotonic() + s
    while not pred() and time.monotonic() < end:
        time.sleep(0.01)
    return pred()


def test_observer_gets_events_in_order_without_hooks():
    ch, got = EventChannel(), []
    ch.subscribe(lambda ev: got.append(ev.event))
    r = _runner()
    for e in (HookEvent.pre_turn, HookEvent.pre_tool, HookEvent.post_turn):
        r.run(e, _ctx(ch, e, tool_name="x"))
    assert _wait(lambda: len(got) == 3) and got == [HookEvent.pre_turn, HookEvent.pre_tool, HookEvent.post_turn]


def test_slow_observer_never_blocks_and_drops_are_counted():
    ch = EventChannel(maxsize=2)
    gate = threading.Event()
    ch.subscribe(lambda ev: gate.wait(5))
    r = _runner()
    t0 = time.monotonic()
    for _ in range(10):
        r.run(HookEvent.post_tool, _ctx(ch, HookEvent.post_tool, tool_name="x"))
    assert time.monotonic() - t0 < 1.0 and ch.dropped >= 1
    gate.set()


def test_deciding_subscriber_denies_and_timeout_uses_on_error():
    ch = EventChannel()
    ch.subscribe(lambda ev: HookDecision(verb="deny", reason="sub"), events={HookEvent.pre_tool}, decide=True)
    out = _runner().run(HookEvent.pre_tool, _ctx(ch, tool_name="x"))
    assert (out.verb, out.reason, out.decided_by) == ("deny", "sub", "subscriber")

    ch2 = EventChannel()

    async def slow(ev):
        await asyncio.sleep(2)

    ch2.subscribe(slow, events={HookEvent.pre_tool}, decide=True, timeout_s=0.1, on_error="deny")
    assert _runner().run(HookEvent.pre_tool, _ctx(ch2, tool_name="x")).verb == "deny"


def test_decide_on_notify_only_or_without_events_raises():
    ch = EventChannel()
    with pytest.raises(ValueError, match="notify-only"):
        ch.subscribe(lambda ev: None, events={HookEvent.post_model}, decide=True)
    with pytest.raises(ValueError, match="explicit events"):
        ch.subscribe(lambda ev: None, decide=True)


async def test_same_loop_async_decider_refused():
    ch = EventChannel()
    ch.bind_turn_loop(asyncio.get_running_loop())

    async def d(ev):
        return None

    with pytest.raises(RuntimeError):
        ch.subscribe(d, events={HookEvent.pre_tool}, decide=True)


async def test_stream_unsubscribes_on_exit_and_tags_subagent_depth():
    ch = EventChannel()
    r = _runner()

    async def produce():
        await asyncio.sleep(0.05)
        await r.arun(HookEvent.post_tool, _ctx(ch, HookEvent.post_tool, tool_name="x", depth=1))

    task = asyncio.create_task(produce())
    # aclosing: a bare `break` leaves the generator's finally to the loop's asyncgen finalizer task
    async with contextlib.aclosing(ch.stream(events={HookEvent.post_tool})) as events:
        async for ev in events:
            assert ev.depth == 1
            break
    await task
    assert not ch.wants(HookEvent.post_tool)


def test_args_redacted_in_event():
    ch, got = EventChannel(), []
    ch.subscribe(got.append)
    _runner().run(HookEvent.pre_tool, _ctx(ch, tool_name="x", tool_args={"api_key": "secret", "q": "ok"}))
    assert _wait(lambda: got) and got[0].tool_args == {"api_key": "***", "q": "ok"}


# --- beyond the plan's tests: one negative test per guard ---


def test_nested_args_redacted_and_result_preview_bounded():
    ev = lifecycle_event(HookEvent.post_tool, _ctx(None, HookEvent.post_tool, tool_name="x",
                         tool_args={"cfg": {"token": "s3cret"}}, tool_result="y" * 500), None)
    assert ev.tool_args == {"cfg": {"token": "***"}} and ev.result_preview == "y" * 200 and ev.decision is None


def test_published_event_carries_the_decision():
    ch, got = EventChannel(), []
    ch.subscribe(got.append)
    ch.subscribe(lambda ev: HookDecision(verb="deny", reason="no"), events={HookEvent.pre_tool}, decide=True)
    _runner().run(HookEvent.pre_tool, _ctx(ch, tool_name="x"))
    assert _wait(lambda: got) and got[0].decision == EventDecision("deny", "no", "subscriber")


def test_deciding_subscriber_not_called_for_other_events_or_unmatched_tools():
    ch, seen = EventChannel(), []
    ch.subscribe(lambda ev: seen.append(ev.event), events={HookEvent.pre_tool}, matcher="fs:*", decide=True)
    r = _runner()
    r.run(HookEvent.post_tool, _ctx(ch, HookEvent.post_tool, tool_name="x"))
    r.run(HookEvent.pre_tool, _ctx(ch, tool_name="x", qualified_name="shell:run"))
    assert seen == []
    r.run(HookEvent.pre_tool, _ctx(ch, tool_name="x", qualified_name="fs:read"))
    assert seen == [HookEvent.pre_tool]


def test_slow_sync_decider_is_bounded_by_its_timeout():
    ch, gate = EventChannel(), threading.Event()
    ch.subscribe(lambda ev: gate.wait(5), events={HookEvent.pre_tool}, decide=True, timeout_s=0.1, on_error="deny")
    t0 = time.monotonic()
    out = _runner().run(HookEvent.pre_tool, _ctx(ch, tool_name="x"))
    gate.set()
    assert out.verb == "deny" and time.monotonic() - t0 < 1.0


def test_decider_exception_and_bad_dict_follow_on_error():
    def boom(ev):
        raise ValueError("bad")

    for fn in (boom, lambda ev: {"verb": "nonsense"}):
        for on_error, verb in (("allow", "allow"), ("deny", "deny")):
            ch = EventChannel()
            ch.subscribe(fn, events={HookEvent.pre_tool}, decide=True, on_error=on_error)
            assert _runner().run(HookEvent.pre_tool, _ctx(ch, tool_name="x")).verb == verb


def test_decider_dict_is_coerced_and_modify_folds_tool_args():
    ch = EventChannel()
    ch.subscribe(lambda ev: {"verb": "modify", "payload": {"tool_args": {"q": "new"}}},
                 events={HookEvent.pre_tool}, decide=True)
    out = _runner().run(HookEvent.pre_tool, _ctx(ch, tool_name="x", tool_args={"q": "old", "k": 1}))
    assert out.verb == "allow" and out.context.tool_args == {"q": "new", "k": 1}


def test_unhonored_decider_verb_is_downgraded_to_allow():
    ch = EventChannel()  # post_tool does not act on deny
    ch.subscribe(lambda ev: HookDecision(verb="deny", reason="x"), events={HookEvent.post_tool}, decide=True)
    out = _runner().run(HookEvent.post_tool, _ctx(ch, HookEvent.post_tool, tool_name="x"))
    assert out.verb == "allow" and out.decided_by == ""


def test_decider_interrupt_stops_the_chain():
    ch = EventChannel()
    ch.subscribe(lambda ev: HookDecision(verb="interrupt", reason="ask"), events={HookEvent.pre_tool}, decide=True)
    out = _runner().run(HookEvent.pre_tool, _ctx(ch, tool_name="x"))
    assert (out.verb, out.decided_by) == ("interrupt", "subscriber")


def test_planning_failure_fails_closed_where_the_event_can_deny():
    class Broken(EventChannel):
        def deciders(self, event, ctx):
            raise RuntimeError("boom")

    ch = Broken()
    ch.subscribe(lambda ev: None)  # an observer, so the runner has a reason to consult the channel
    r = _runner()
    out = r.run(HookEvent.pre_tool, _ctx(ch, tool_name="x"))
    assert (out.verb, out.decided_by) == ("deny", "runner")
    assert r.run(HookEvent.post_tool, _ctx(ch, HookEvent.post_tool, tool_name="x")).verb == "allow"


def test_publication_never_raises():
    class Broken(EventChannel):
        def wants(self, event):
            return True

        def publish(self, ev):
            raise RuntimeError("boom")

    out = _runner().run(HookEvent.pre_tool, _ctx(Broken(), tool_name="x"))
    assert out.verb == "allow"


async def test_async_decider_on_its_own_loop_works_from_another_thread():
    ch = EventChannel()

    async def d(ev):
        return HookDecision(verb="deny", reason="on-loop")

    ch.subscribe(d, events={HookEvent.pre_tool}, decide=True)
    out = await asyncio.to_thread(_runner().run, HookEvent.pre_tool, _ctx(ch, tool_name="x"))
    assert (out.verb, out.reason) == ("deny", "on-loop")


async def test_decider_whose_loop_is_the_calling_loop_falls_back_to_on_error():
    ch = EventChannel()

    async def d(ev):
        return HookDecision(verb="deny", reason="never runs")

    ch.subscribe(d, events={HookEvent.pre_tool}, decide=True, on_error="allow")
    out = _runner().run(HookEvent.pre_tool, _ctx(ch, tool_name="x"))  # blocking the loop thread: would deadlock
    assert out.verb == "allow"


async def test_bind_turn_loop_refuses_an_existing_decider_on_that_loop():
    ch = EventChannel()

    async def d(ev):
        return None

    ch.subscribe(d, events={HookEvent.pre_tool}, decide=True)
    with pytest.raises(RuntimeError):
        ch.bind_turn_loop(asyncio.get_running_loop())


def test_observer_exception_does_not_stop_later_events():
    ch, got = EventChannel(), []

    def obs(ev):
        got.append(ev.event)
        raise RuntimeError("boom")

    ch.subscribe(obs)
    r = _runner()
    r.run(HookEvent.pre_turn, _ctx(ch, HookEvent.pre_turn))
    r.run(HookEvent.post_turn, _ctx(ch, HookEvent.post_turn))
    assert _wait(lambda: len(got) == 2)


def test_exit_in_a_decider_never_escapes_the_runner():
    ch = EventChannel()

    def bad(ev):
        raise SystemExit(1)

    ch.subscribe(bad, events=[HookEvent.pre_tool], decide=True, on_error="deny")
    out = _runner().run(HookEvent.pre_tool, _ctx(ch, tool_name="x"))
    assert out.verb == "deny"  # fails closed per on_error
