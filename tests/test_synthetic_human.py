from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

from ziro.graph.nodes import tool_round_count
from ziro.graph.state import MEDIA_FOLLOWUP, collect_turn_reply, is_synthetic_human


def test_tags_are_synthetic():
    for tag in ("reprompt_nudge", "budget_nudge", MEDIA_FOLLOWUP, "ziro_ref_inline"):
        assert is_synthetic_human(HumanMessage(content="x", additional_kwargs={tag: True}))
    assert not is_synthetic_human(HumanMessage(content="real"))
    assert not is_synthetic_human(AIMessage(content="x"))


def test_collect_turn_reply_spans_media_followup():
    msgs = [
        HumanMessage(content="look at it"),
        AIMessage(content="Reading the image.", tool_calls=[{"name": "read_file", "args": {}, "id": "1"}]),
        ToolMessage("[image a.png ... attached below]", tool_call_id="1"),
        HumanMessage(content=[{"type": "text", "text": "media"}], additional_kwargs={MEDIA_FOLLOWUP: True}),
        AIMessage(content="It is a cat."),
    ]
    assert collect_turn_reply(msgs) == "Reading the image.\n\nIt is a cat."


def test_tool_round_count_skips_followup():
    msgs = [
        HumanMessage(content="go"),
        AIMessage(content="", tool_calls=[{"name": "read_file", "args": {}, "id": "1"}]),
        ToolMessage("x", tool_call_id="1"),
        HumanMessage(content="m", additional_kwargs={MEDIA_FOLLOWUP: True}),
        AIMessage(content="", tool_calls=[{"name": "read_file", "args": {}, "id": "2"}]),
    ]
    assert tool_round_count(msgs) == 2


def _tc(**kw):
    return AIMessage("", tool_calls=[{"name": "read_file", "args": {}, "id": "1"}], **kw)


def test_is_turn_start():
    from ziro.graph.state import REF_EXPAND, REF_INLINE, is_turn_start

    q = HumanMessage("q")
    tm = ToolMessage("x", tool_call_id="1")
    assert is_turn_start([q])
    assert is_turn_start([q, HumanMessage("x", additional_kwargs={REF_INLINE: True})])
    assert is_turn_start([q, _tc(additional_kwargs={REF_EXPAND: True}), tm])
    assert not is_turn_start([q, AIMessage("hi")])
    assert not is_turn_start([q, _tc(), tm])
    assert not is_turn_start([q, AIMessage(""), HumanMessage("n", additional_kwargs={"reprompt_nudge": True})])
    assert not is_turn_start([])


def test_tool_round_count_skips_ref_expand():
    from ziro.graph.state import REF_EXPAND

    call = [{"name": "read_file", "args": {}, "id": "1"}]
    msgs = [
        HumanMessage(content="q"),
        AIMessage(content="", tool_calls=call, additional_kwargs={REF_EXPAND: True}),
        ToolMessage("x", tool_call_id="1"),
        AIMessage(content="", tool_calls=[{"name": "read_file", "args": {}, "id": "2"}]),
    ]
    assert tool_round_count(msgs) == 1
