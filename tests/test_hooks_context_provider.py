import sys
from unittest.mock import MagicMock

from langchain_core.messages import AIMessage, HumanMessage

from ziro.context.types import TurnBlocked, TurnContext
from ziro.hooks import HookRegistry, HookRunner
from ziro.hooks.models import HookDecision, HookEvent, HooksConfig, HookSpec

calls: list = []


def _rec(ctx):
    calls.append((ctx.event.value, dict(ctx.event_data)))
    return HookDecision(context=f"{ctx.event.value}-ctx")


def _block(ctx):
    return HookDecision(verb="deny", reason="no secrets")


def _runner(fn="_rec", events=(HookEvent.session_start, HookEvent.pre_turn)):
    specs = [HookSpec(name=f"h{i}", event=e, python=f"{__name__}:{fn}") for i, e in enumerate(events)]
    return HookRunner(HookRegistry.from_config(HooksConfig(hooks=specs)))


def _turn(msgs, reset=False):
    prof = MagicMock(agent_id="a")
    return TurnContext(config={"configurable": {"thread_id": "t1"}}, profile=prof, user_message="hi",
                       todos=[], messages=tuple(msgs), reset=reset)


async def test_session_once_turn_text_every_turn_and_diff():
    from ziro.context.providers import HooksContextProvider
    calls.clear()
    p = HooksContextProvider(_runner())
    s1 = await p.snapshot(_turn([HumanMessage("hi")]))
    assert s1.text == "session_start-ctx\n\npre_turn-ctx" and s1.diff(None) == s1.text
    s2 = await p.snapshot(_turn([HumanMessage("hi"), AIMessage("yo"), HumanMessage("again")]))
    assert [c[0] for c in calls] == ["session_start", "pre_turn", "pre_turn"]
    assert calls[0][1] == {"source": "startup"} and calls[1][1] == {"prompt": "hi"}
    assert s2.version != s1.version and s2.diff(s1) == "pre_turn-ctx"


async def test_compact_reset_refires_session_start():
    from ziro.context.providers import HooksContextProvider
    calls.clear()
    p = HooksContextProvider(_runner())
    await p.snapshot(_turn([HumanMessage("hi")]))
    await p.snapshot(_turn([HumanMessage("hi"), AIMessage("a"), HumanMessage("b")], reset=True))
    assert [c[1].get("source") for c in calls if c[0] == "session_start"] == ["startup", "compact"]


async def test_resume_source_when_history_has_ai():
    from ziro.context.providers import HooksContextProvider
    calls.clear()
    await HooksContextProvider(_runner()).snapshot(_turn([HumanMessage("a"), AIMessage("b"), HumanMessage("c")]))
    assert calls[0][1] == {"source": "resume"}


async def test_block_raises_turn_blocked():
    from ziro.context.providers import HooksContextProvider
    p = HooksContextProvider(_runner("_block", (HookEvent.pre_turn,)))
    try:
        await p.snapshot(_turn([HumanMessage("hi")]))
    except TurnBlocked as exc:
        assert exc.reason == "no secrets"
    else:
        raise AssertionError("expected TurnBlocked")


def _graph(hooks):
    from langgraph.checkpoint.memory import MemorySaver
    from langgraph.store.memory import InMemoryStore
    from ziro.graph.graph import build_graph
    from ziro.profiles.spec_profile import SpecProfile
    from ziro.spec import AgentSpec
    llm = MagicMock()
    llm.bind_tools.return_value = llm
    llm.with_retry.return_value = llm
    llm.invoke.return_value = AIMessage("ok")
    g = build_graph(llm, InMemoryStore(), MemorySaver(), profile=SpecProfile(AgentSpec(hooks=HooksConfig(hooks=hooks))))
    return g, llm


async def test_pre_turn_block_ends_turn_without_model_call():
    g, llm = _graph([HookSpec(name="b", event=HookEvent.pre_turn, python=f"{__name__}:_block")])
    out = await g.ainvoke({"messages": [HumanMessage("hi")]}, {"configurable": {"thread_id": "tb", "user_id": "u"}})
    assert llm.invoke.call_count == 0
    assert out["messages"][-1].content == "Prompt blocked by hook: no secrets"


async def test_session_start_and_pre_turn_fire_once():
    calls.clear()
    g, llm = _graph([HookSpec(name="s", event=HookEvent.session_start, python=f"{__name__}:_rec"),
                     HookSpec(name="p", event=HookEvent.pre_turn, python=f"{__name__}:_rec")])
    cfg = {"configurable": {"thread_id": "tf", "user_id": "u"}}
    await g.ainvoke({"messages": [HumanMessage("one")]}, cfg)
    await g.ainvoke({"messages": [HumanMessage("two")]}, cfg)
    assert [c[0] for c in calls] == ["session_start", "pre_turn", "pre_turn"]
    sent = llm.invoke.call_args[0][0]
    assert any("pre_turn-ctx" in str(m.content) for m in sent)


async def test_hooks_provider_writes_nothing_to_stdio(capfd):
    g, _ = _graph([HookSpec(name="s", event=HookEvent.session_start, python=f"{__name__}:_rec")])
    await g.ainvoke({"messages": [HumanMessage("x")]}, {"configurable": {"thread_id": "tq", "user_id": "u"}})
    c = capfd.readouterr()
    assert "session_start-ctx" not in c.out + c.err
