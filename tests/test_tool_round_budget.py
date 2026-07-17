from pathlib import Path

from ziro.core.config import load_tool_policy


def test_load_tool_policy_defaults_budgets_to_none(tmp_path):
    # Missing file → both budgets default None.
    missing = tmp_path / "nope.yaml"
    pol = load_tool_policy(missing)
    assert pol["soft_tool_round_budget"] is None
    assert pol["hard_tool_round_budget"] is None


def test_load_tool_policy_reads_budgets(tmp_path):
    p = tmp_path / "tool_policy.yaml"
    p.write_text("soft_tool_round_budget: 40\nhard_tool_round_budget: 60\n")
    pol = load_tool_policy(p)
    assert pol["soft_tool_round_budget"] == 40
    assert pol["hard_tool_round_budget"] == 60


from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

from ziro.graph.nodes import tool_round_count


def _ai_tool(name="t"):
    return AIMessage(content="", tool_calls=[{"name": name, "args": {}, "id": name}])


def test_round_count_zero_when_no_tool_calls():
    msgs = [HumanMessage(content="hi"), AIMessage(content="hello")]
    assert tool_round_count(msgs) == 0


def test_round_count_counts_tool_rounds_this_turn():
    msgs = [
        HumanMessage(content="do it"),
        _ai_tool("a"), ToolMessage(content="ok", tool_call_id="a"),
        _ai_tool("b"), ToolMessage(content="ok", tool_call_id="b"),
    ]
    assert tool_round_count(msgs) == 2


def test_round_count_resets_after_real_human_message():
    msgs = [
        HumanMessage(content="turn 1"),
        _ai_tool("a"), ToolMessage(content="ok", tool_call_id="a"),
        HumanMessage(content="turn 2"),
        _ai_tool("b"), ToolMessage(content="ok", tool_call_id="b"),
    ]
    assert tool_round_count(msgs) == 1


def test_round_count_skips_nudge_human_messages():
    nudge = HumanMessage(content="wrap up", additional_kwargs={"budget_nudge": True})
    msgs = [
        HumanMessage(content="do it"),
        _ai_tool("a"), ToolMessage(content="ok", tool_call_id="a"),
        nudge,
        _ai_tool("b"), ToolMessage(content="ok", tool_call_id="b"),
    ]
    # Both rounds belong to the same turn; the nudge is not a real boundary.
    assert tool_round_count(msgs) == 2


def test_round_count_parallel_fanout_is_one_round():
    fanout = AIMessage(
        content="",
        tool_calls=[
            {"name": "a", "args": {}, "id": "a"},
            {"name": "b", "args": {}, "id": "b"},
        ],
    )
    msgs = [HumanMessage(content="go"), fanout]
    assert tool_round_count(msgs) == 1
