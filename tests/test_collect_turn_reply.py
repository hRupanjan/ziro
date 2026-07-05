"""Regression tests for ``collect_turn_reply`` — the turn-reply assembler that
fixes the "content was missing" bug.

Root cause it guards against: the model bundles its substantive answer text into
the SAME AIMessage as a tool call (e.g. summarizing files while flipping a todo to
``done``), then emits a thin closing message once the tool loop settles. Reading
only ``messages[-1]`` surfaced the closer and dropped the real answer.
"""

from __future__ import annotations

from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

from ziro.graph.state import collect_turn_reply


def test_bundled_answer_then_closer_is_not_dropped():
    """The reported bug: answer text rides with a tool call, a thin closer ends
    the turn. Both must surface, in order."""
    msgs = [
        HumanMessage(content="get me the files"),
        AIMessage(
            content="Here is the full summary of S001 and B003 ...",
            tool_calls=[{"name": "update_todo", "args": {}, "id": "c1", "type": "tool_call"}],
        ),
        ToolMessage(content="ok", tool_call_id="c1"),
        AIMessage(content="All three tasks complete."),
    ]
    reply = collect_turn_reply(msgs)
    assert "full summary of S001 and B003" in reply
    assert "All three tasks complete." in reply
    assert reply.index("full summary") < reply.index("All three tasks")


def test_pure_tool_call_message_contributes_no_text():
    """An AIMessage that is only a tool call (empty text) is skipped — no blank
    lines, no stray separators."""
    msgs = [
        HumanMessage(content="hi"),
        AIMessage(
            content="",
            tool_calls=[{"name": "search_files", "args": {}, "id": "c1", "type": "tool_call"}],
        ),
        ToolMessage(content="found", tool_call_id="c1"),
        AIMessage(content="Done."),
    ]
    assert collect_turn_reply(msgs) == "Done."


def test_only_current_turn_is_collected():
    """Assistant text from a PRIOR turn (before the last human input) must not
    leak into this turn's reply."""
    msgs = [
        HumanMessage(content="first"),
        AIMessage(content="prior-turn answer"),
        HumanMessage(content="second"),
        AIMessage(content="this-turn answer"),
    ]
    assert collect_turn_reply(msgs) == "this-turn answer"


def test_reasoning_blocks_are_flattened_to_text():
    """List-of-blocks content (reasoning + text) collapses to its text blocks."""
    msgs = [
        HumanMessage(content="hi"),
        AIMessage(
            content=[
                {"type": "reasoning", "text": "internal"},
                {"type": "text", "text": "visible answer"},
            ]
        ),
    ]
    assert collect_turn_reply(msgs) == "visible answer"


def test_falls_back_to_last_message_when_no_assistant_text():
    """An empty-reply turn whose only tail is a fallback message still yields it."""
    msgs = [
        HumanMessage(content="hi"),
        AIMessage(content="(the model returned no answer)"),
    ]
    assert collect_turn_reply(msgs) == "(the model returned no answer)"


def test_no_human_message_collects_all_assistant_text():
    """Defensive: a stub/partial state with no HumanMessage still returns AI text
    rather than raising."""
    msgs = [AIMessage(content="hello")]
    assert collect_turn_reply(msgs) == "hello"


def test_empty_messages_returns_empty_string():
    assert collect_turn_reply([]) == ""
