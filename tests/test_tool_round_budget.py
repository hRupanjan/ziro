from ziro.core.config import load_tool_policy


def test_load_tool_policy_defaults_budgets_to_none(tmp_path):
    # Missing file → both budgets default None.
    missing = tmp_path / "nope.yaml"
    pol = load_tool_policy(missing)
    assert pol.soft_tool_round_budget is None
    assert pol.hard_tool_round_budget is None


def test_load_tool_policy_reads_budgets(tmp_path):
    p = tmp_path / "tool_policy.yaml"
    p.write_text("soft_tool_round_budget: 40\nhard_tool_round_budget: 60\n")
    pol = load_tool_policy(p)
    assert pol.soft_tool_round_budget == 40
    assert pol.hard_tool_round_budget == 60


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


from unittest.mock import MagicMock

from langchain_core.tools import tool
from langgraph.store.memory import InMemoryStore

from ziro.tools.registry import ToolRegistry


@tool
def _dummy(x: str) -> str:
    """Dummy tool for budget tests."""
    return x


def _make_node(soft=None, hard=None):
    from ziro.core.agent_profiles import get_agent_profile
    import ziro.graph.nodes as nodes_mod

    store = InMemoryStore()
    fake_llm = MagicMock()
    fake_llm.bind_tools.return_value = fake_llm
    fake_llm.with_retry.return_value = fake_llm
    fake_llm.invoke.return_value = MagicMock(content="done", tool_calls=None,
                                             response_metadata={"finish_reason": "stop"})
    node = nodes_mod.make_agent_node(
        fake_llm, ToolRegistry(), [_dummy], [], store,
        profile=get_agent_profile("default"),
        soft_budget=soft, hard_budget=hard,
    )
    return node, fake_llm


def _turn_with_rounds(k):
    msgs = [HumanMessage(content="go")]
    for i in range(k):
        msgs.append(_ai_tool(f"t{i}"))
        msgs.append(ToolMessage(content="ok", tool_call_id=f"t{i}"))
    return {"messages": msgs, "active_tools": []}


def test_below_soft_binds_tools_no_note(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    node, llm = _make_node(soft=3, hard=5)
    node(_turn_with_rounds(1), {"configurable": {"user_id": "u"}})
    bound = llm.bind_tools.call_args[0][0]
    assert any(getattr(t, "name", None) == "_dummy" for t in bound)  # tools preserved below soft budget
    sys_txt = llm.invoke.call_args[0][0][0].content
    assert "tool-call" not in sys_txt.lower()


def test_at_hard_binds_empty_tools(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    node, llm = _make_node(soft=3, hard=5)
    node(_turn_with_rounds(5), {"configurable": {"user_id": "u"}})
    bound = llm.bind_tools.call_args[0][0]
    assert bound == []  # no tools offered → model must answer
    sys_txt = llm.invoke.call_args[0][0][0].content
    assert "budget reached" in sys_txt.lower()


def test_both_none_is_noop(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("ziro.graph.nodes.load_agents_md", lambda cfg: "")  # repo AGENTS.md mentions budgets
    node, llm = _make_node(soft=None, hard=None)
    node(_turn_with_rounds(50), {"configurable": {"user_id": "u"}})
    bound = llm.bind_tools.call_args[0][0]
    assert any(getattr(t, "name", None) == "_dummy" for t in bound)  # tools untouched, no budgets set
    sys_txt = llm.invoke.call_args[0][0][0].content
    assert "budget" not in sys_txt.lower()


def test_default_agent_ships_budgets():
    from ziro.core.agent_profiles import get_agent_profile

    pol = get_agent_profile("default").load_tool_policy()
    assert pol.soft_tool_round_budget == 40
    assert pol.hard_tool_round_budget == 60
