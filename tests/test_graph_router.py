"""Tests for the agent router's empty-reply guard (app/graph/graph.py)."""

from langchain_core.messages import AIMessage, HumanMessage
from langgraph.graph import END, START, StateGraph

from ziro.graph.graph import (
    _FALLBACK_TEXT,
    _REPROMPT_NUDGE,
    _empty_reply_streak,
    _is_empty_reply,
    _make_agent_router,
    make_reply_fallback_node,
    make_reprompt_node,
)
from ziro.graph.state import AgentState, extract_text


def _ai_reasoning_only():
    """An AIMessage whose only content block is reasoning — the test-42 shape."""
    return AIMessage(
        content=[{"type": "reasoning", "content": [{"type": "reasoning_text", "text": "thinking"}]}]
    )


def _nudge():
    return HumanMessage(content="answer now", additional_kwargs=dict(_REPROMPT_NUDGE))


# --------------------------------------------------------------------------- #
# _is_empty_reply
# --------------------------------------------------------------------------- #
def test_is_empty_reply_true_for_blank_text():
    assert _is_empty_reply(AIMessage(content="   ")) is True


def test_is_empty_reply_true_for_reasoning_only():
    assert _is_empty_reply(_ai_reasoning_only()) is True


def test_is_empty_reply_false_with_text():
    assert _is_empty_reply(AIMessage(content="here is the answer")) is False


def test_is_empty_reply_false_with_tool_calls():
    msg = AIMessage(content="", tool_calls=[{"name": "t", "args": {}, "id": "c1"}])
    assert _is_empty_reply(msg) is False


def test_is_empty_reply_false_for_human():
    assert _is_empty_reply(HumanMessage(content="")) is False


# --------------------------------------------------------------------------- #
# _empty_reply_streak
# --------------------------------------------------------------------------- #
def test_streak_zero_when_last_is_answer():
    msgs = [HumanMessage(content="hi"), AIMessage(content="answer")]
    assert _empty_reply_streak(msgs) == 0


def test_streak_one_for_single_empty():
    msgs = [HumanMessage(content="hi"), _ai_reasoning_only()]
    assert _empty_reply_streak(msgs) == 1


def test_streak_counts_across_nudges():
    # empty → nudge → empty : streak is 2 (nudge skipped, human input breaks it).
    msgs = [HumanMessage(content="hi"), _ai_reasoning_only(), _nudge(), _ai_reasoning_only()]
    assert _empty_reply_streak(msgs) == 2


def test_streak_resets_on_genuine_human_turn():
    # A real (non-nudge) human message breaks the streak → fresh turn.
    msgs = [_ai_reasoning_only(), HumanMessage(content="new question"), _ai_reasoning_only()]
    assert _empty_reply_streak(msgs) == 1


# --------------------------------------------------------------------------- #
# router
# --------------------------------------------------------------------------- #
def test_router_tools_on_tool_calls():
    route = _make_agent_router(enable_output_guard=False)
    msg = AIMessage(content="", tool_calls=[{"name": "t", "args": {}, "id": "c1"}])
    assert route({"messages": [HumanMessage(content="hi"), msg]}) == "tools"


def test_router_reprompts_first_empty():
    route = _make_agent_router(enable_output_guard=False)
    msgs = [HumanMessage(content="hi"), _ai_reasoning_only()]
    assert route({"messages": msgs}) == "reprompt"


def test_router_falls_back_after_retry_exhausted():
    route = _make_agent_router(enable_output_guard=False)
    # streak 2 > max_reprompts (1) → fallback instead of looping forever.
    msgs = [HumanMessage(content="hi"), _ai_reasoning_only(), _nudge(), _ai_reasoning_only()]
    assert route({"messages": msgs}) == "reply_fallback"


def test_router_normal_answer_ends():
    route = _make_agent_router(enable_output_guard=False)
    msgs = [HumanMessage(content="hi"), AIMessage(content="the answer")]
    assert route({"messages": msgs}) == END


def test_router_normal_answer_goes_to_output_guard():
    route = _make_agent_router(enable_output_guard=True)
    msgs = [HumanMessage(content="hi"), AIMessage(content="the answer")]
    assert route({"messages": msgs}) == "output_guard"


# --------------------------------------------------------------------------- #
# nodes
# --------------------------------------------------------------------------- #
def test_reprompt_node_emits_marked_nudge():
    out = make_reprompt_node()({"messages": []})
    msg = out["messages"][0]
    assert isinstance(msg, HumanMessage)
    assert msg.additional_kwargs.get("reprompt_nudge") is True


def test_fallback_node_emits_nonblank_ai_message():
    out = make_reply_fallback_node()({"messages": []})
    msg = out["messages"][0]
    assert isinstance(msg, AIMessage)
    assert msg.content.strip()


# --------------------------------------------------------------------------- #
# End-to-end graph: the test-42 scenario (read-all-files → reasoning-only reply)
# --------------------------------------------------------------------------- #
def _guarded_graph(agent_node, enable_output_guard=False):
    """Minimal graph wiring the empty-reply guard exactly as build_graph does."""
    g = StateGraph(AgentState)
    g.add_node("agent", agent_node)
    g.add_node("reprompt", make_reprompt_node())
    g.add_node("reply_fallback", make_reply_fallback_node())
    g.add_edge(START, "agent")
    g.add_edge("reprompt", "agent")
    paths = {
        "tools": END,  # not exercised here; mapping must exist for the router
        "reprompt": "reprompt",
        "reply_fallback": "reply_fallback",
        END: END,
    }
    g.add_conditional_edges("agent", _make_agent_router(enable_output_guard), paths)
    g.add_edge("reply_fallback", END)
    return g.compile()


def _scripted_agent(factories):
    """Fake agent node returning a *fresh* scripted AIMessage on each call.

    Factories (not reused instances) so every reply gets a unique message id —
    otherwise ``add_messages`` dedupes by id and silently drops repeats, which a
    real LLM never does.
    """
    box = {"i": 0}

    def agent_node(state, config=None):
        i = box["i"]
        resp = factories[min(i, len(factories) - 1)]()
        box["i"] = i + 1
        return {"messages": [resp]}

    return agent_node


def test_test42_recovers_after_one_reprompt():
    # Turn 1 (after the file reads): reasoning-only, empty — the test-42 bug.
    # Turn 2 (after the nudge): a real answer.
    factories = [
        _ai_reasoning_only,
        lambda: AIMessage(content="Here is a summary of all the JSON files in tmp/: ..."),
    ]
    graph = _guarded_graph(_scripted_agent(factories))
    out = graph.invoke(
        {"messages": [HumanMessage(content="read all files in tmp and summarize")]}
    )
    final = out["messages"][-1]
    # User gets the real answer, not a blank message.
    assert isinstance(final, AIMessage)
    assert "summary of all the JSON files" in extract_text(final.content)
    # Exactly one nudge was injected.
    nudges = [
        m for m in out["messages"]
        if (getattr(m, "additional_kwargs", None) or {}).get("reprompt_nudge")
    ]
    assert len(nudges) == 1


def test_test42_serves_fallback_when_model_stays_empty():
    # Model never recovers — always reasoning-only. Guard must stop and serve a
    # non-blank fallback (and not recurse forever).
    graph = _guarded_graph(_scripted_agent([_ai_reasoning_only]))
    out = graph.invoke(
        {"messages": [HumanMessage(content="read all files in tmp and summarize")]}
    )
    final = out["messages"][-1]
    assert isinstance(final, AIMessage)
    assert extract_text(final.content) == _FALLBACK_TEXT
    # One nudge attempted (MAX_EMPTY_REPROMPTS=1), then fallback.
    nudges = [
        m for m in out["messages"]
        if (getattr(m, "additional_kwargs", None) or {}).get("reprompt_nudge")
    ]
    assert len(nudges) == 1
