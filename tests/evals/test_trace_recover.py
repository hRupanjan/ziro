import uuid

import pytest
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

from trace_recover import normalize_messages
from cascade import Trajectory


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


def test_normalize_empty_list():
    assert normalize_messages([]) == Trajectory(tool_names=[], final_reply="")


def test_normalize_whitespace_not_final_reply():
    msgs = [
        AIMessage(content="   "),
        AIMessage(content="real answer"),
    ]
    assert normalize_messages(msgs).final_reply == "real answer"


def test_normalize_toolmessage_not_final_reply():
    msgs = [
        AIMessage(content="assistant reply"),
        ToolMessage(content="tool output", tool_call_id="1"),
    ]
    assert normalize_messages(msgs).final_reply == "assistant reply"


@pytest.mark.asyncio
async def test_recover_trajectory_roundtrip(tmp_path, monkeypatch):
    monkeypatch.setenv("ZIRO_WORKSPACE", str(tmp_path))
    from ziro.memory.checkpointer import get_checkpointer
    from trace_recover import recover_trajectory

    tid = uuid.uuid4().hex
    async with get_checkpointer() as cp:
        cfg = {"configurable": {"thread_id": tid, "checkpoint_ns": ""}}
        await cp.aput(
            cfg,
            {
                "v": 1,
                "id": uuid.uuid4().hex,
                "ts": "",
                "channel_values": {"messages": [AIMessage(content="final answer")]},
                "channel_versions": {},
                "versions_seen": {},
            },
            {},
            {},
        )
    t = await recover_trajectory(tid)
    assert t is not None and t.final_reply == "final answer"


@pytest.mark.asyncio
async def test_recover_missing_thread_returns_none(tmp_path, monkeypatch):
    monkeypatch.setenv("ZIRO_WORKSPACE", str(tmp_path))
    from trace_recover import recover_trajectory

    assert await recover_trajectory("does-not-exist") is None
