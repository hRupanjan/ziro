"""F58: a steer joins the turn that is already running.

A turn-boundary scan (where the turn began, whether a turn started, a per-turn
budget) skips a steer, so nothing resets mid-turn and the reply text before it
is kept. A content scan (compaction, memory extraction) keeps it.
"""

from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

from ziro.compaction.node import last_human_index
from ziro.compaction.summarizer import _render_transcript
from ziro.graph.nodes import tool_round_count, turn_from_index
from ziro.graph.state import (
    STEER,
    _SYNTHETIC_HUMAN_TAGS,
    collect_turn_reply,
    is_steer,
    is_synthetic_human,
    is_turn_boundary_human,
    is_turn_start,
)
from ziro.graph.steer import STEER_NOTES, Steer, steer_message, strip_steer_note
from ziro.memory.extract import extraction_messages
from ziro.state.fork import fork_points


def _call(cid: str) -> AIMessage:
    return AIMessage("", tool_calls=[{"name": "read_file", "args": {}, "id": cid}])


def _steer(n: int = 1, text: str = "use pytest") -> HumanMessage:
    return steer_message(Steer(n, f"t{n}", text))


def test_steer_is_not_turn_start():
    msgs = [
        HumanMessage("task"),
        _call("1"),
        ToolMessage("ok", tool_call_id="1"),
        _steer(1, "use pytest"),
    ]
    assert not is_turn_start(msgs)
    assert not is_turn_start([HumanMessage("task"), AIMessage("done"), _steer(2, "and also")])
    assert is_turn_start([HumanMessage("task"), AIMessage("done"), _steer(3, "and also"), HumanMessage("next")])


def test_only_a_real_human_message_is_a_turn_boundary():
    steer = _steer(1)
    assert is_steer(steer) and not is_synthetic_human(steer)
    assert not is_turn_boundary_human(steer)
    assert is_turn_boundary_human(HumanMessage("hi"))
    assert not is_turn_boundary_human(HumanMessage("x", additional_kwargs={"reprompt_nudge": True}))
    assert not is_turn_boundary_human(AIMessage("x"))
    assert not is_steer(HumanMessage("hi"))


def test_steer_message_shape_and_ids():
    m = _steer(7, "hi")
    assert m.content.startswith(STEER_NOTES["user"]) and m.content.endswith("hi")
    assert m.content == STEER_NOTES["user"] + "\n\nhi"
    assert m.additional_kwargs[STEER] == "t7"
    assert strip_steer_note(m) == "hi"
    assert strip_steer_note(HumanMessage("plain text")) == "plain text"
    assert STEER == "ziro_steer" and STEER not in _SYNTHETIC_HUMAN_TAGS


def test_steer_kept_by_compaction_and_memory_inputs():
    m = _steer(2, "keep the API")
    assert not is_synthetic_human(m)
    assert "keep the API" in _render_transcript([HumanMessage("x"), m])
    assert m in extraction_messages([HumanMessage("x"), m])


def test_turn_reply_spans_steer():
    msgs = [
        HumanMessage("task"),
        AIMessage("part one"),
        ToolMessage("ok", tool_call_id="1"),
        _steer(3, "use pytest"),
        AIMessage("part two"),
    ]
    assert collect_turn_reply(msgs) == "part one\n\npart two"


def test_turn_from_skips_steer():
    msgs = [
        HumanMessage("earlier"),
        AIMessage("old reply"),
        HumanMessage("task"),
        _call("1"),
        ToolMessage("ok", tool_call_id="1"),
        _steer(4, "use pytest"),
    ]
    assert turn_from_index(msgs) == 2
    assert turn_from_index([]) == 0
    assert turn_from_index([_steer(5)]) == 0


def test_a_steer_does_not_reset_the_turn_budgets():
    msgs = [
        HumanMessage("task"),
        _call("1"),
        ToolMessage("ok", tool_call_id="1"),
        _steer(6, "faster"),
        _call("2"),
        ToolMessage("ok", tool_call_id="2"),
    ]
    assert tool_round_count(msgs) == 2
    assert last_human_index(msgs) == 0


def test_a_steer_does_not_close_a_turn_for_a_fork():
    msgs = [
        HumanMessage("task"),
        AIMessage("part one", id="a1"),
        _steer(8, "go on"),
        AIMessage("part two", id="a2"),
    ]
    assert [p.message_id for p in fork_points(msgs)] == ["a2"]
