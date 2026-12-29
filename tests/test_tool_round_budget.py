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
    fake_llm.bind_tools_uncallable.return_value = fake_llm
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


def test_at_hard_binds_uncallable_tools(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    node, llm = _make_node(soft=3, hard=5)
    node(_turn_with_rounds(5), {"configurable": {"user_id": "u"}})
    llm.bind_tools.assert_not_called()
    bound = llm.bind_tools_uncallable.call_args[0][0]
    assert [t.name for t in bound] == ["_dummy"]  # same tools, none callable → model must answer
    sent = llm.invoke.call_args[0][0]
    assert "budget reached" in sent[-1].content.lower() and "budget" not in sent[0].content.lower()


def test_both_none_is_noop(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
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


# --- #209: a budget changes neither the system prompt nor the tool list ---

from langchain_core.messages import BaseMessage  # noqa: E402

from ziro.llm.cache import REQUEST_NOTE  # noqa: E402

CALL = [{"name": "_dummy", "args": {"x": "1"}, "id": "c1"}]


class _Refused(Exception):
    def __init__(self, text: str, status: int = 400) -> None:
        super().__init__(text)
        self.status_code = status


def _capped(*replies, soft=3, hard=5):
    """The node at its hard budget, its model answering (or raising) ``replies`` in order."""
    node, llm = _make_node(soft=soft, hard=hard)
    llm.invoke.side_effect = list(replies)
    return node, llm


def _names(call) -> list[str]:
    return [t.name for t in call[0][0]]


def test_prefix_is_identical_across_budgets(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    systems, tools = set(), set()
    for rounds in (1, 3, 5):
        node, llm = _make_node(soft=3, hard=5)
        node(_turn_with_rounds(rounds), {"configurable": {"user_id": "u"}})
        used, other = llm.bind_tools, llm.bind_tools_uncallable
        if rounds == 5:
            used, other = other, used
        other.assert_not_called()
        tools.add(tuple(_names(used.call_args)))
        systems.add(llm.invoke.call_args[0][0][0].content)
    assert len(systems) == 1 and tools == {("_dummy",)}


def test_budget_notes_are_in_the_tail(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    for rounds, text in ((3, "You have made 3 tool-call rounds"), (5, "budget reached (5 rounds)")):
        node, llm = _make_node(soft=3, hard=5)
        node(_turn_with_rounds(rounds), {"configurable": {"user_id": "u"}})
        tail: BaseMessage = llm.invoke.call_args[0][0][-1]
        assert tail.additional_kwargs == {REQUEST_NOTE: True} and text in tail.content


def test_capped_reply_with_tool_calls_only_is_recalled_without_tools(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    node, llm = _capped(AIMessage("", tool_calls=CALL), AIMessage("done"))
    out = node(_turn_with_rounds(5), {"configurable": {"user_id": "u"}})
    assert llm.invoke.call_count == 2 and _names(llm.bind_tools.call_args) == []
    assert out["messages"][-1].content == "done" and not out["messages"][-1].tool_calls


def test_capped_reply_with_text_and_tool_calls_keeps_the_text(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    text = {"type": "text", "text": "answer"}
    node, llm = _capped(AIMessage(
        [text, {"type": "tool_use", "id": "c1", "name": "_dummy", "input": {"x": "1"}}], tool_calls=CALL,
        additional_kwargs={"tool_calls": [{"id": "c1", "type": "function", "function": {"name": "_dummy", "arguments": "{}"}}]}))
    reply = node(_turn_with_rounds(5), {"configurable": {"user_id": "u"}})["messages"][-1]
    assert llm.invoke.call_count == 1
    assert reply.content == [text] and not reply.tool_calls and "tool_calls" not in reply.additional_kwargs


def test_capped_recall_that_still_calls_tools_ends_the_turn(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    node, llm = _capped(AIMessage("", tool_calls=CALL), AIMessage("", tool_calls=CALL))
    reply = node(_turn_with_rounds(5), {"configurable": {"user_id": "u"}})["messages"][-1]
    assert llm.invoke.call_count == 2
    assert reply.content and "ziro_fallback" in reply.response_metadata and not reply.tool_calls


def test_rejected_tool_choice_falls_back_to_no_tools(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    for status in (400, 422):
        node, llm = _capped(_Refused("Unknown parameter: tool_choice", status), AIMessage("done"))
        out = node(_turn_with_rounds(5), {"configurable": {"user_id": "u"}})
        assert llm.bind_tools_uncallable.call_count == 1 and _names(llm.bind_tools.call_args) == []
        assert out["messages"][-1].content == "done"


def test_capped_reply_with_a_malformed_call_is_cleaned(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    bad = [{"name": "_dummy", "args": "{", "id": "c1", "error": "bad json", "type": "invalid_tool_call"}]
    node, _ = _capped(AIMessage("answer", invalid_tool_calls=bad))
    reply = node(_turn_with_rounds(5), {"configurable": {"user_id": "u"}})["messages"][-1]
    assert reply.content == "answer" and not reply.invalid_tool_calls and not reply.tool_calls


def test_effort_retry_while_capped_stays_uncallable(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    from ziro.llm import registry

    lowered = MagicMock()
    lowered.bind_tools_uncallable.return_value.invoke.return_value = AIMessage("done")
    monkeypatch.setattr(registry, "lower_effort_adapter", lambda adapter, thread: lowered)
    node, _ = _capped(_Refused("unsupported effort"))
    out = node(_turn_with_rounds(5), {"configurable": {"user_id": "u"}})
    lowered.bind_tools.assert_not_called()
    assert _names(lowered.bind_tools_uncallable.call_args) == ["_dummy"] and out["messages"][-1].content == "done"
