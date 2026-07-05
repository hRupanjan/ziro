from __future__ import annotations

from app.tui.turn_stream import StreamEvent, TurnStream


class _Chunk:
    """Duck-typed AIMessageChunk stand-in."""
    type = "AIMessageChunk"
    def __init__(self, *, content="", reasoning=""):
        self.content = content
        self.additional_kwargs = {"reasoning_content": reasoning} if reasoning else {}


_AGENT = {"langgraph_node": "agent"}


def test_answer_token_from_agent_node():
    ev = TurnStream().on_token((_Chunk(content="Hello "), _AGENT))
    assert ev == [StreamEvent(kind="answer", text="Hello ")]


def test_reasoning_token_from_agent_node():
    ev = TurnStream().on_token((_Chunk(reasoning="Let me think"), _AGENT))
    assert ev == [StreamEvent(kind="reasoning", text="Let me think")]


def test_non_agent_node_is_dropped():
    # The compaction summarizer streams under "compaction" — must not leak.
    ev = TurnStream().on_token((_Chunk(content="summary text"), {"langgraph_node": "compaction"}))
    assert ev == []


def test_bare_string_chunk_is_answer():
    # Demo path emits bare strings with no metadata → treat as agent answer.
    ev = TurnStream().on_token("plain")
    assert ev == [StreamEvent(kind="answer", text="plain")]


def test_reasoning_missing_field_is_graceful():
    # No reasoning field anywhere → no reasoning event, no error.
    ev = TurnStream().on_token((_Chunk(content="ans"), _AGENT))
    assert all(e.kind != "reasoning" for e in ev)
