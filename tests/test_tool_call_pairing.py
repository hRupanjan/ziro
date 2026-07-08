"""Native Anthropic strictly requires every ``tool_use`` block to be answered by a
``tool_result`` immediately after. ``_pair_tool_calls`` repairs an orphaned tool call
(an interrupted/abandoned tool — e.g. a subagent HITL never resumed, or /stop mid-tool)
that would otherwise 400 every later turn on the thread."""

from __future__ import annotations

from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

from ziro.graph.nodes import _pair_tool_calls, _strip_malformed_thinking


def _ai(*ids: str) -> AIMessage:
    return AIMessage(content="", tool_calls=[{"name": "t", "args": {}, "id": i} for i in ids])


def _orphans(msgs: list) -> list[str]:
    answered = {m.tool_call_id for m in msgs if isinstance(m, ToolMessage)}
    return [tc["id"] for m in msgs for tc in (getattr(m, "tool_calls", None) or [])
            if tc.get("id") not in answered]


def test_orphan_tool_use_gets_a_synthetic_result_right_after():
    msgs = [_ai("a1"), HumanMessage(content="next")]  # tool_use, then NOT a tool_result
    out = _pair_tool_calls(msgs)
    assert [type(m).__name__ for m in out] == ["AIMessage", "ToolMessage", "HumanMessage"]
    assert out[1].tool_call_id == "a1" and out[1].status == "error"
    assert _orphans(out) == []


def test_already_paired_is_left_unchanged():
    msgs = [_ai("a1"), ToolMessage("ok", tool_call_id="a1"), HumanMessage(content="x")]
    out = _pair_tool_calls(msgs)
    assert len(out) == len(msgs) and all(a is b for a, b in zip(out, msgs))


def test_partial_batch_only_missing_ids_synthesized_and_ordered():
    msgs = [
        _ai("a1", "a2", "a3"),
        ToolMessage("r1", tool_call_id="a1"),
        ToolMessage("r3", tool_call_id="a3"),
        HumanMessage(content="x"),
    ]
    out = _pair_tool_calls(msgs)
    # real results kept in place, the one missing id (a2) synthesized after them,
    # all before the following HumanMessage
    assert [m.tool_call_id for m in out if isinstance(m, ToolMessage)] == ["a1", "a3", "a2"]
    assert type(out[-1]).__name__ == "HumanMessage"
    assert _orphans(out) == []


def test_no_tool_calls_is_a_noop():
    msgs = [HumanMessage(content="hi"), AIMessage(content="hello")]
    out = _pair_tool_calls(msgs)
    assert len(out) == len(msgs) and all(a is b for a, b in zip(out, msgs))


# --- _strip_malformed_thinking: streamed thinking blocks that lost their text ---

def test_malformed_thinking_block_is_dropped_keeping_tool_use():
    # a signed thinking block with NO 'thinking' text (streaming aggregation loss),
    # alongside a tool_use — exactly the shape that 400s on Anthropic.
    ai = AIMessage(content=[
        {"type": "thinking", "signature": "abc", "index": 0},
        {"type": "tool_use", "id": "t1", "name": "x", "input": {}},
    ], tool_calls=[{"name": "x", "args": {}, "id": "t1"}])
    out = _strip_malformed_thinking([ai])
    assert [b["type"] for b in out[0].content] == ["tool_use"]     # thinking dropped
    assert [tc["id"] for tc in out[0].tool_calls] == ["t1"]        # tool_calls intact


def test_wellformed_thinking_block_is_kept():
    ai = AIMessage(content=[
        {"type": "thinking", "thinking": "let me reason...", "signature": "sig"},
        {"type": "text", "text": "answer"},
    ])
    out = _strip_malformed_thinking([ai])
    assert [b["type"] for b in out[0].content] == ["thinking", "text"]  # intact block kept


def test_string_content_and_openrouter_are_untouched():
    msgs = [HumanMessage(content="hi"), AIMessage(content="plain text reply")]
    out = _strip_malformed_thinking(msgs)
    assert all(a is b for a, b in zip(out, msgs))
