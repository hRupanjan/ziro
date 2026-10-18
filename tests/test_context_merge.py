from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

from ziro.context.render import context_message
from ziro.io.media_filter import merge_context_messages

C = context_message("## Mode\nm", "changes")


def test_clean_turn_start_merges_into_user_without_mutating_input():
    messages = [HumanMessage("hi"), C]
    out = merge_context_messages(messages)
    assert len(out) == 1 and out[0].content == "hi\n\n" + C.content
    assert len(messages) == 2 and messages[0].content == "hi"


def test_after_ref_inline_merges_into_inline_message():
    inline = HumanMessage("Contents of @a.py:\nx", additional_kwargs={"ziro_ref_inline": True})
    out = merge_context_messages([HumanMessage("see @a.py"), inline, C])
    assert [m.content for m in out] == ["see @a.py", inline.content + "\n\n" + C.content]


def test_list_content_gets_text_block():
    user = HumanMessage([{"type": "image", "url": "x"}])
    out = merge_context_messages([user, C])
    assert out[0].content[-1] == {"type": "text", "text": C.content}


def test_context_after_tool_result_stays_separate_and_pairs_intact():
    msgs = [HumanMessage("q"), AIMessage("", tool_calls=[{"id": "1", "name": "read_file", "args": {}}]),
            ToolMessage("r", tool_call_id="1"), C]
    out = merge_context_messages(msgs)
    assert out[:3] == msgs[:3] and out[3].content == C.content
    from langchain_anthropic.chat_models import _merge_messages
    last = _merge_messages(out)[-1]
    assert last.content[0]["type"] == "tool_result" and last.content[-1]["text"] == C.content


def test_context_after_ref_preread_stays_separate():
    ref_ai = AIMessage("", additional_kwargs={"ziro_ref_expand": True})
    tool = ToolMessage("file", tool_call_id="read")
    out = merge_context_messages([HumanMessage("inspect @a.py"), ref_ai, tool, C])
    assert out[-1] is C


def test_agent_node_sends_merged_copy_and_keeps_state(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    from tests.test_nodes import _make_config, _make_node
    import ziro.graph.nodes as nodes
    node, llm = _make_node(nodes, tmp_path)
    state = {"messages": [HumanMessage("hi"), C], "active_tools": []}
    node(state, _make_config())
    sent = llm.invoke.call_args[0][0]
    assert sent[-1].content == "hi\n\n" + C.content
    assert len(state["messages"]) == 2 and state["messages"][1] is C
