from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from trace_recover import normalize_messages


def test_normalize_extracts_tools_and_final_reply():
    msgs = [
        HumanMessage(content="do it"),
        AIMessage(content="", tool_calls=[
            {"name": "search_rag", "args": {"q": "x"}, "id": "1"},
        ]),
        ToolMessage(content="hits", tool_call_id="1", name="search_rag"),
        AIMessage(content="here is the answer"),
    ]
    t = normalize_messages(msgs)
    assert t.tool_names == ["search_rag"]
    assert t.final_reply == "here is the answer"


def test_final_reply_skips_toolcall_ai_messages():
    msgs = [
        AIMessage(content="thinking", tool_calls=[{"name": "a", "args": {}, "id": "1"}]),
        ToolMessage(content="r", tool_call_id="1", name="a"),
        AIMessage(content="final"),
    ]
    assert normalize_messages(msgs).final_reply == "final"
