# tests/test_clear_compact.py
"""D96: /clear and /compact [instructions], hook source clear, trigger manual, SessionEnd reason clear."""
import asyncio
import threading
from types import SimpleNamespace
from unittest.mock import MagicMock

from langchain_core.messages import AIMessage, HumanMessage

from tests.test_compaction import _msgs
from ziro.compaction.models import CompactionConfig
from ziro.compaction.node import COMPACTION_OFF_NOTICE, make_compaction_node, run_manual_compaction

SIX = [("h", "a"), ("a", "b"), ("h", "c"), ("a", "d"), ("h", "e"), ("a", "f")]


def _node(summarizer, runner=None):
    cfg = CompactionConfig(keep_recent_min=2, model_context_window=100000)
    return make_compaction_node(summarizer, cfg, model="m", window=100000, schema_bytes_fn=lambda a: 0, runner=runner)


def test_manual_compaction_forces_and_passes_instructions():
    seen: list = []

    def summ(existing, dropped, instructions=""):
        seen.append(instructions)
        return "S"

    node = _node(summ)
    state = {"messages": _msgs(SIX), "turn_notices": []}
    assert node(state, {"configurable": {"thread_id": "t"}}) == {}  # automatic path: under the trigger
    out = node(state, {"configurable": {"thread_id": "t", "compact_manual": {"instructions": "keep the API names"}}})
    assert len(out["messages"]) == 4 and out["running_summary"] == "S" and seen == ["keep the API names"]
    assert out["turn_notices"] == ["Compacted 4 messages."]
    assert node({"messages": [], "turn_notices": []},
                {"configurable": {"compact_manual": {"instructions": ""}}}) == {"turn_notices": ["Nothing to compact."]}


def test_manual_compaction_hooks_see_trigger_manual():
    from tests.test_hooks_lifecycle_sites import _ev, _runner
    from ziro.hooks.models import HookEvent

    _ev.clear()
    node = _node(lambda existing, dropped: "S", runner=_runner((HookEvent.pre_compact, "_rec"),
                                                              (HookEvent.post_compact, "_rec")))
    node({"messages": _msgs(SIX), "turn_notices": []}, {"configurable": {"thread_id": "t", "compact_manual": {}}})
    assert [(e, d["trigger"]) for e, d in _ev] == [("pre_compact", "manual"), ("post_compact", "manual")]


def test_summarizer_prompt_carries_instructions():
    from ziro.compaction.summarizer import make_summarizer

    llm = MagicMock()
    llm.invoke.return_value = AIMessage(content="new")
    summarize = make_summarizer(llm, CompactionConfig())
    assert summarize("", [HumanMessage("x")], "keep numbers") == "new"
    assert "The user asked the summary to focus on: keep numbers" in llm.invoke.call_args[0][0]
    summarize("", [HumanMessage("x")])
    assert "focus on" not in llm.invoke.call_args[0][0]


async def test_compact_routes_start_to_compaction_to_end_without_model_call(monkeypatch):
    from langgraph.checkpoint.memory import MemorySaver
    from langgraph.store.memory import InMemoryStore

    from ziro.graph.graph import build_graph
    from ziro.profiles.spec_profile import SpecProfile
    from ziro.spec import AgentSpec

    monkeypatch.setattr("ziro.io.media_filter.input_modalities", lambda m, p, t=None: None)
    llm = MagicMock()
    llm.bind_tools.return_value = llm
    llm.with_retry.return_value = llm
    llm.invoke.side_effect = lambda *a, **k: AIMessage("ok")  # a shared instance would get one id and replace itself
    spec = AgentSpec(compaction=CompactionConfig(strategy="trim", keep_recent_min=2, model_context_window=100000))
    g = build_graph(llm, InMemoryStore(), MemorySaver(), profile=SpecProfile(spec))
    cfg = {"configurable": {"thread_id": "tc", "user_id": "u"}}
    for text in ("one", "two", "three"):
        await g.ainvoke({"messages": [HumanMessage(text)]}, cfg)
    assert await run_manual_compaction(g, cfg, enabled=True) == ["Compacted 4 messages."]
    assert llm.invoke.call_count == 3
    assert len((await g.aget_state(cfg)).values["messages"]) == 2
    out = await g.ainvoke({"messages": [HumanMessage("four")]}, cfg)  # nothing persisted reroutes a turn
    assert out["messages"][-1].content == "ok" and llm.invoke.call_count == 4
    assert await run_manual_compaction(g, cfg, enabled=False) == [COMPACTION_OFF_NOTICE]


async def test_clear_source_on_the_new_thread():
    from tests.test_hooks_context_provider import _runner, calls
    from ziro.context.providers import HooksContextProvider
    from ziro.context.types import TurnContext

    calls.clear()
    turn = TurnContext(config={"configurable": {"thread_id": "new", "session_start_source": "clear"}},
                       profile=MagicMock(agent_id="a"), user_message="hi", todos=[],
                       messages=(HumanMessage("hi"),))
    await HooksContextProvider(_runner()).snapshot(turn)
    assert calls[0] == ("session_start", {"source": "clear"})


def test_clear_conversation_fires_session_end_then_new_thread():
    import ziro.runtime.runner as rr
    from ziro.hooks.models import HookEvent

    seen: list = []
    r = rr.TurnRunner.__new__(rr.TurnRunner)
    r.profile, r.thread_id = object(), "old"
    async def arun(ev, ctx):
        seen.append((ev, ctx.config.get("thread_id"), dict(ctx.event_data)))

    r._hook_runner = SimpleNamespace(arun=arun)

    def new_thread():
        r.thread_id = "new"
        r._config = {"configurable": {"thread_id": "new"}}

    r.new_thread = new_thread
    asyncio.run(r.clear_conversation())
    assert seen == [(HookEvent.session_end, "old", {"reason": "clear"})]
    assert r.thread_id == "new" and r._config["configurable"]["session_start_source"] == "clear"
    seen.clear()
    asyncio.run(r._fire_session_end())
    assert seen[0][2] == {"reason": "other"}


def test_repl_clear_and_compact_commands():
    from rich.console import Console

    from ziro_cli.commands.builtins import register_builtins
    from ziro_cli.commands.registry import RETIRED_COMMANDS, CommandRegistry

    reg = CommandRegistry()
    register_builtins(reg)
    assert "clear" not in RETIRED_COMMANDS
    calls: list = []

    async def compact_now(instructions=""):
        calls.append(instructions)
        return ["Compacted 4 messages."]

    main_thread = threading.get_ident()

    async def clear():  # the hooks go off the loop inside; the thread switch stays on it
        calls.append(("clear", threading.get_ident() == main_thread))

    s = SimpleNamespace(thread_id="t2", pending_coro=None, clear_conversation=clear, compact_now=compact_now)
    console = Console(record=True, width=100)
    assert reg.dispatch("/clear", s, console).handled and calls == []  # type: ignore[arg-type]
    asyncio.run(s.pending_coro)
    assert calls == [("clear", True)] and "Started a fresh conversation: t2" in console.export_text()
    calls.clear()
    assert reg.dispatch("/compact keep API names", s, console).handled  # type: ignore[arg-type]
    asyncio.run(s.pending_coro)
    assert calls[-1] == "keep API names" and "Compacted 4 messages." in console.export_text()


def test_manual_compaction_blocked_by_pre_compact_drops_nothing_and_hides_the_reason():
    from tests.test_hooks_lifecycle_sites import _deny, _ev, _runner  # noqa: F401 - _deny is resolved by name
    from ziro.hooks.models import HookEvent

    _ev.clear()
    node = _node(lambda existing, dropped: "S", runner=_runner((HookEvent.pre_compact, "_deny")))
    out = node({"messages": _msgs(SIX), "turn_notices": []}, {"configurable": {"thread_id": "t", "compact_manual": {}}})
    assert "messages" not in out and out["turn_notices"] == ["Compaction was blocked by a PreCompact hook."]
    assert "keep it" not in str(out) and _ev == ["pre_compact"]


def test_session_end_clear_drops_what_hooks_hold_for_the_old_thread_only():
    import ziro.runtime.runner as rr
    from ziro.hooks.models import HookSpec
    from ziro.hooks.registry import add_pending_context, add_thread_hooks, mark_skill_registered, pop_pending_context, thread_hooks

    spec = HookSpec(name="skill-h", event="pre_turn", command="true")
    for tid in ("old", "other"):
        add_thread_hooks(tid, [spec])
        mark_skill_registered(tid, "p:s")
        add_pending_context(tid, "queued")
    async def arun(ev, ctx):
        return None

    runner = SimpleNamespace(arun=arun)
    asyncio.run(rr.afire_session_end(object(), "old", reason="other", runner=runner))  # type: ignore[arg-type]
    assert thread_hooks("old") and pop_pending_context("old") == "queued"  # teardown keeps them
    add_pending_context("old", "queued")
    asyncio.run(rr.afire_session_end(object(), "old", reason="clear", runner=runner))  # type: ignore[arg-type]
    assert not thread_hooks("old") and pop_pending_context("old") == "" and mark_skill_registered("old", "p:s")
    assert thread_hooks("other") and pop_pending_context("other") == "queued"  # another thread is untouched


def test_session_end_clear_hook_failure_never_blocks_the_clear():
    import ziro.runtime.runner as rr

    async def boom(ev, ctx):
        raise RuntimeError("hook crashed")

    asyncio.run(rr.afire_session_end(object(), "t", reason="clear", runner=SimpleNamespace(arun=boom)))  # type: ignore[arg-type]


def test_chat_session_clear_conversation_fires_then_clears_and_marks_source(monkeypatch):
    import ziro.runtime.runner as rr
    from ziro_cli.commands.session import ChatSession

    seen: list = []
    
    async def fake_end(profile, tid, *, reason, runner=None, channel=None):
        seen.append((tid, reason))

    monkeypatch.setattr(rr, "afire_session_end", fake_end)
    s = ChatSession.__new__(ChatSession)
    s.profile, s.thread_id, s._hook_runner = object(), "old", None  # type: ignore[assignment]
    s.config = {"configurable": {"thread_id": "old"}}

    def clear_thread():
        s.thread_id = "new"
        s.config = {"configurable": {"thread_id": "new"}}

    monkeypatch.setattr(s, "clear_thread", clear_thread, raising=False)
    asyncio.run(s.clear_conversation())
    assert seen == [("old", "clear")] and s.config["configurable"]["session_start_source"] == "clear"


async def test_clear_source_needs_a_fresh_thread_and_never_beats_resume_or_compact():
    from tests.test_hooks_context_provider import _runner, calls
    from ziro.context.providers import HooksContextProvider
    from ziro.context.types import TurnContext

    def turn(msgs, thread, reset=False):
        return TurnContext(config={"configurable": {"thread_id": thread, "session_start_source": "clear"}},
                           profile=MagicMock(agent_id="a"), user_message="hi", todos=[], messages=tuple(msgs), reset=reset)

    calls.clear()
    await HooksContextProvider(_runner()).snapshot(turn([HumanMessage("a"), AIMessage("b"), HumanMessage("c")], "t1"))
    await HooksContextProvider(_runner()).snapshot(turn([HumanMessage("a")], "t2", reset=True))
    assert [c for c in calls if c[0] == "session_start"] == [("session_start", {"source": "resume"}), ("session_start", {"source": "compact"})]


def test_session_end_is_bounded_and_kills_a_hung_hook(monkeypatch):
    import time

    import ziro.runtime.runner as rr

    monkeypatch.setattr(rr, "SESSION_END_TIMEOUT_S", 0.2)
    cancelled: list = []

    async def arun(ev, ctx):
        try:
            await asyncio.sleep(30)
        except asyncio.CancelledError:  # what HookRunner.arun turns into a process-group kill
            cancelled.append(True)
            raise

    t0 = time.monotonic()
    asyncio.run(rr.afire_session_end(object(), "t", reason="other", runner=SimpleNamespace(arun=arun)))  # type: ignore[arg-type]
    assert time.monotonic() - t0 < 5 and cancelled == [True]


def test_session_end_default_timeout_is_short():
    from ziro.hooks.cc import cc_handler, effective_timeout

    h = cc_handler("SessionEnd", {"type": "command", "command": "true"}, plugin_root="/p")
    assert h is not None and effective_timeout(h) == 10.0


def test_chat_session_end_session_fires_session_end_other(monkeypatch):
    import ziro.runtime.runner as rr
    from ziro_cli.commands.session import ChatSession

    seen: list = []

    async def fake_end(profile, tid, *, reason, runner=None, channel=None):
        seen.append((tid, reason))

    monkeypatch.setattr(rr, "afire_session_end", fake_end)
    s = ChatSession.__new__(ChatSession)
    s.profile, s.thread_id, s._hook_runner = object(), "t9", None  # type: ignore[assignment]
    asyncio.run(s.end_session())  # what the REPL's exit path calls (D104)
    assert seen == [("t9", "other")]
