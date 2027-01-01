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


def test_split_turns_two_turns():
    from trace_recover import split_turns
    msgs = [
        HumanMessage(content="write it"),
        AIMessage(content="", tool_calls=[{"name": "write_file", "args": {}, "id": "1"}]),
        ToolMessage(content="ok", tool_call_id="1", name="write_file"),
        AIMessage(content="wrote it"),
        HumanMessage(content="read it back"),
        AIMessage(content="", tool_calls=[{"name": "read_file", "args": {}, "id": "2"}]),
        ToolMessage(content="approved", tool_call_id="2", name="read_file"),
        AIMessage(content="it says approved"),
    ]
    turns = [normalize_messages(s) for s in split_turns(msgs)]
    assert len(turns) == 2
    assert turns[0].tool_names == ["write_file"] and turns[0].final_reply == "wrote it"
    assert turns[1].tool_names == ["read_file"] and turns[1].final_reply == "it says approved"


def test_split_turns_keeps_media_followup_in_its_turn():
    """read_file on a PDF re-attaches the media as a tagged user-role message; that is
    the same turn, not a second one (doc_pdf_read scored as 2 turns before)."""
    from trace_recover import split_turns
    msgs = [
        HumanMessage(content="what is in brief.pdf?"),
        AIMessage(content="", tool_calls=[{"name": "read_file", "args": {}, "id": "1"}]),
        ToolMessage(content="[file brief.pdf attached below]", tool_call_id="1", name="read_file"),
        HumanMessage(content="Media returned by read_file:",
                     additional_kwargs={"ziro_media_followup": True}),
        AIMessage(content="", tool_calls=[{"name": "run_shell", "args": {}, "id": "2"}]),
        ToolMessage(content="ORCHID-7741", tool_call_id="2", name="run_shell"),
        AIMessage(content="ORCHID-7741"),
    ]
    turns = [normalize_messages(t) for t in split_turns(msgs)]
    assert len(turns) == 1
    assert turns[0].tool_names == ["read_file", "run_shell"]
    assert turns[0].final_reply == "ORCHID-7741"


def test_split_turns_trailing_incomplete_turn():
    from trace_recover import split_turns
    # final HumanMessage with no reply yet -> its own turn, empty reply
    msgs = [HumanMessage(content="q1"), AIMessage(content="a1"), HumanMessage(content="q2")]
    turns = [normalize_messages(s) for s in split_turns(msgs)]
    assert len(turns) == 2
    assert turns[0].final_reply == "a1"
    assert turns[1].final_reply == ""


def test_split_turns_leading_noise_joins_first():
    from trace_recover import split_turns
    msgs = [AIMessage(content="sys preamble"), HumanMessage(content="q"), AIMessage(content="a")]
    turns = split_turns(msgs)
    assert len(turns) == 1 and len(turns[0]) == 3


def test_normalize_extracts_used_and_surfaced_skills():
    found = (
        "---\nname: pdf\ndescription: x\n---\nbody\nname: not-a-skill\n\n---\n\n"
        "Available references for 'pdf-report': report_template.py"
    )
    msgs = [
        AIMessage(content="", tool_calls=[{"name": "search_skills", "args": {"query": "pdf"}, "id": "1"}]),
        ToolMessage(content=found, tool_call_id="1"),  # name unset, as seen live
        AIMessage(content="", tool_calls=[
            {"name": "load_skill_ref", "args": {"skill_name": "docx", "filename": "a.md"}, "id": "2"},
            {"name": "run_shell", "args": {"command": r"python skills\xlsx\scripts\recalc.py"}, "id": "3"},
            {"name": "run_shell", "args": {"command": "cat my_skills/foo/x"}, "id": "4"},
            {"name": "load_skill_ref", "args": {"skill_name": "memory", "filename": "t"}, "id": "5"},
        ]),
        ToolMessage(content="# docx reference", tool_call_id="2"),
        ToolMessage(content="File 't' not found in skill 'memory'.", tool_call_id="5"),
        AIMessage(content="done"),
    ]
    t = normalize_messages(msgs)
    assert t.skills_used == {"docx", "xlsx"}
    assert t.skills_surfaced == {"pdf", "pdf-report"}


def test_skill_path_only_from_path_args_and_actions_skip_discovery():
    msgs = [
        HumanMessage(content="go"),
        AIMessage(content="", tool_calls=[
            {"name": "search_skills", "args": {"query": "reportlab pdf"}, "id": "1"},
            {"name": "write_file", "args": {"path": "tmp://b.py",
                                            "content": "# see skills/pdf/SKILL.md\nimport reportlab"}, "id": "2"},
            {"name": "grep", "args": {"pattern": "skills/xlsx/", "path": "."}, "id": "3"},
            {"name": "read_file", "args": {"path": "skills/docx/SKILL.md"}, "id": "4"},
        ]),
        AIMessage(content="done"),
    ]
    t = normalize_messages(msgs)
    assert t.skills_used == {"docx"}  # free-text mentions of pdf/xlsx do not count
    assert "import reportlab" in t.actions
    assert "reportlab pdf" not in t.actions  # a search query is not an action


def test_calls_from_code_count_like_direct_calls():
    from ziro.code.config import CODE_CALLS

    made = [{"name": "fs:read_file", "args": '{"path": "a.txt"}', "ok": True, "reason": "", "result": ""},
            {"name": "shell:run_shell", "args": "python skills/pdf/scripts/x.py", "ok": True, "reason": "", "result": ""}]
    t = normalize_messages([
        HumanMessage(content="go"),
        AIMessage(content="", tool_calls=[{"name": "run_code", "args": {"code": "..."}, "id": "1"}]),
        ToolMessage(content="2", tool_call_id="1", additional_kwargs={CODE_CALLS: made}),
        AIMessage(content="done"),
    ])
    assert t.tool_names == ["read_file", "run_shell"]
    assert t.skills_used == {"pdf"}
    assert "a.txt" in t.actions and "x.py" in t.actions
