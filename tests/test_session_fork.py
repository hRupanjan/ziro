"""F44 Part A: session fork (fork points, fork_thread, shared state)."""
from __future__ import annotations

import pytest
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langgraph.checkpoint.memory import MemorySaver
from langgraph.graph import END, START, StateGraph

from ziro.graph.state import MONITOR_WAKE, STOP_CONTINUE_TAG, AgentState
from ziro.state.fork import ForkPoint, ForkRefused, fork_notice, fork_points, resolve_fork_target
from ziro.state.snapshot import latest_values


@pytest.fixture(autouse=True)
def _sandbox_state_files(tmp_path, monkeypatch):
    """Keep threads.json / media / checkpoints out of the real workspace."""
    monkeypatch.setenv("ZIRO_WORKSPACE", str(tmp_path / "ws"))
    monkeypatch.setenv("ZIRO_HOME", str(tmp_path / "home"))


def _tiny_graph(saver):
    """respond -> post: ``post`` writes a later checkpoint that still ends on the reply."""

    def _n(state) -> int:
        return sum(1 for m in state["messages"] if m.type == "human")

    def respond(state):
        n = _n(state)
        return {"messages": [AIMessage(f"re:{state['messages'][-1].content}", id=f"ai-{n}")]}

    def post(state):
        n = _n(state)
        return {"tool_permissions": [f"grant-{n}"], "running_summary": f"sum-{n}"}

    g = StateGraph(AgentState)
    g.add_node("respond", respond)
    g.add_node("post", post)
    g.add_edge(START, "respond")
    g.add_edge("respond", "post")
    g.add_edge("post", END)
    return g.compile(checkpointer=saver)


async def _turn(graph, tid: str, text: str, n: int) -> None:
    await graph.ainvoke({"messages": [HumanMessage(text, id=f"h-{n}")]}, {"configurable": {"thread_id": tid}})


def test_fork_points_number_turn_closing_replies():
    h1, ai1 = HumanMessage("q1", id="h1"), AIMessage("", id="a1", tool_calls=[{"id": "c1", "name": "t", "args": {}}])
    msgs = [h1, ai1, ToolMessage("r", tool_call_id="c1", id="t1"), AIMessage("ans1", id="a2"),
            HumanMessage("q2", id="h2"), AIMessage("ans2", id="a3")]
    assert [(p.n, p.message_id, p.preview) for p in fork_points(msgs)] == [(1, "a2", "ans1"), (2, "a3", "ans2")]


def test_fork_points_skip_mid_turn_replies():
    # reply followed by a Stop-hook continuation or a reprompt nudge is mid-turn
    msgs = [HumanMessage("q", id="h"), AIMessage("x", id="a1"),
            HumanMessage("go on", id="s", additional_kwargs={STOP_CONTINUE_TAG: True}), AIMessage("y", id="a2")]
    assert [p.message_id for p in fork_points(msgs)] == ["a2"]


def test_fork_points_monitor_wake_closes_previous_turn():
    msgs = [HumanMessage("q", id="h"), AIMessage("x", id="a1"),
            HumanMessage("out", id="w", additional_kwargs={MONITOR_WAKE: True}), AIMessage("y", id="a2")]
    assert [p.message_id for p in fork_points(msgs)] == ["a1", "a2"]


def test_fork_points_empty():
    assert fork_points([]) == [] and fork_points([HumanMessage("q", id="h")]) == []


def test_resolve_fork_target():
    pts = [ForkPoint(1, "a", "x"), ForkPoint(2, "b", "y")]
    assert resolve_fork_target(pts, None) == "b" and resolve_fork_target(pts, 1) == "a"
    with pytest.raises(ForkRefused, match=r"^No agent reply 3: pick 1-2\.$"):
        resolve_fork_target(pts, 3)
    with pytest.raises(ForkRefused, match="Nothing to fork yet: this thread has no agent reply."):
        resolve_fork_target([], None)


def test_fork_notice_text():
    assert fork_notice("s1", "n1") == "Forked s1 to n1. Return to the original with /thread s1."


async def test_latest_values_none_for_unknown_thread():
    assert await latest_values(MemorySaver(), "nope") is None
