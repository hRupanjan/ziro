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


class _Msg:
    """Duck-typed AIMessage / ToolMessage stand-in."""
    def __init__(self, **kw):
        self.__dict__.update(kw)


def test_tool_start_from_ai_tool_calls():
    ai = _Msg(type="ai", id="m1",
              tool_calls=[{"id": "c1", "name": "read_file", "args": {"path": "a.py"}}])
    ev = TurnStream().on_state({"messages": [ai]})
    assert ev == [StreamEvent(kind="tool_start", id="c1", name="read_file", args="a.py")]


def test_tool_end_from_tool_message():
    tm = _Msg(type="tool", id="m2", tool_call_id="c1", name="read_file",
              status="success", content="728 lines\nmore")
    ev = TurnStream().on_state({"messages": [tm]})
    assert ev == [StreamEvent(kind="tool_end", id="c1", name="read_file",
                              status="success", preview="728 lines more")]


def test_seen_messages_not_re_emitted():
    ai = _Msg(type="ai", id="m1",
              tool_calls=[{"id": "c1", "name": "grep", "args": {"pattern": "x"}}])
    s = TurnStream()
    first = s.on_state({"messages": [ai]})
    second = s.on_state({"messages": [ai]})  # same message on the next values tick
    assert len(first) == 1 and second == []


def test_args_secret_is_redacted():
    ai = _Msg(type="ai", id="m1",
              tool_calls=[{"id": "c1", "name": "call", "args": {"api_key": "sk-secret"}}])
    ev = TurnStream().on_state({"messages": [ai]})
    assert "sk-secret" not in ev[0].args and ev[0].args != ""


def test_non_message_state_is_ignored():
    assert TurnStream().on_state({"todos": []}) == []
    assert TurnStream().on_state("nope") == []


def test_nested_secret_is_redacted():
    ai = _Msg(type="ai", id="m1", tool_calls=[
        {"id": "c1", "name": "call_api",
         "args": {"config": {"api_key": "sk-live-abcdef1234567890"}}}])
    ev = TurnStream().on_state({"messages": [ai]})
    assert "sk-live-abcdef1234567890" not in ev[0].args


def test_multi_arg_formatting():
    ai = _Msg(type="ai", id="m1", tool_calls=[
        {"id": "c1", "name": "grep", "args": {"pattern": "x", "path": "app"}}])
    ev = TurnStream().on_state({"messages": [ai]})
    assert ev[0].args == "pattern=x, path=app"


def test_long_single_arg_is_truncated():
    ai = _Msg(type="ai", id="m1", tool_calls=[
        {"id": "c1", "name": "read", "args": {"path": "x" * 100}}])
    ev = TurnStream().on_state({"messages": [ai]})
    assert ev[0].args.endswith("…")
