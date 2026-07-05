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


# ---- _preview / _extract_text: clean tool-result teasers (no object-repr noise) ----

from app.tui.turn_stream import _preview  # noqa: E402


def test_preview_list_of_text_blocks():
    content = [{"type": "text", "text": "line one\nline two"}]
    assert _preview(content) == "line one line two"


def test_preview_unwraps_message_object_not_repr():
    # A ToolMessage-like wrapper must render its .content text, NOT `content='...'`.
    class _Msgish:
        def __init__(self, c):
            self.content = c
        def __str__(self):
            return f"content={self.content!r}"  # the exact noise the user saw

    out = _preview(_Msgish("- tavily-search:tavily_search\n  Search the web"))
    assert "content=" not in out
    assert out.startswith("- tavily-search:tavily_search")


def test_preview_mcp_textcontent_object():
    class _TC:
        text = "12 passages found"

    assert _preview([_TC()]) == "12 passages found"


def test_preview_structureless_dict_is_empty_not_repr():
    # No text/content/output/result key → show nothing rather than `{'score': ...}`.
    assert _preview({"score": 0.9, "raw": {"a": 1}}) == ""


def test_preview_json_search_payload_summarized_to_count():
    # A search result blob → a terse "N results" teaser, not the raw JSON dump.
    js = '{"query":"movies","results":[{"title":"Avatar"},{"title":"Titanic"}]}'
    out = _preview(js)
    assert out == "2 results"
    assert not out.startswith("[") and "content=" not in out


def test_preview_json_prefers_human_answer_field():
    assert _preview('{"answer":"Avatar is #1","results":[1,2]}') == "Avatar is #1"


def test_preview_json_list_counts_items():
    assert _preview("[1, 2, 3, 4, 5]") == "5 items"


def test_preview_json_keys_when_no_list_or_answer():
    assert _preview('{"a": 1, "b": 2}') == "a, b"


def test_preview_non_json_is_passed_through():
    assert _preview("Activated: tavily-search:tavily_search") == \
        "Activated: tavily-search:tavily_search"


def test_preview_collapses_whitespace_and_caps():
    assert _preview("a\n\n  b   c") == "a b c"
    long = "x" * 200
    out = _preview(long)
    assert out.endswith("…") and len(out) <= 81  # _PREVIEW_CHARS (80) + ellipsis


def test_preview_never_raises_on_odd_shapes():
    for odd in (None, 42, object(), [None, {"k": "v"}]):
        _preview(odd)  # must not raise
