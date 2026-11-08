"""Tests for the HITL interrupt/resume plumbing (app/graph/interrupts.py + drivers)."""

from __future__ import annotations

import asyncio
import os
import tempfile
from typing import Annotated, TypedDict

from langchain_core.messages import AnyMessage
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import END, START, StateGraph
from langgraph.graph.message import add_messages
from langgraph.types import Command

from ziro.graph.interrupts import (
    MAX_INTERRUPT_ROUNDS,
    InterruptKind,
    InterruptRequest,
    InterruptResponse,
    raise_interrupt,
    render_interactive,
    render_non_interactive,
    request_handoff,
    request_permission,
    _format_prompt,
)


# --------------------------------------------------------------------------- #
# Contract round-trip (unit, no graph)
# --------------------------------------------------------------------------- #
def test_request_model_dump_roundtrip_is_identity():
    req = InterruptRequest(
        kind=InterruptKind.TOOL_PERMISSION,
        reason="Approve tool call: demo_tool",
        payload={"tool": "demo_tool", "args": {"x": 1}},
        options=["allow", "deny", "allow_always"],
        default_action="deny",
    )
    dump = req.model_dump()
    rebuilt = InterruptRequest(**dump)
    assert rebuilt == req
    assert rebuilt.kind == InterruptKind.TOOL_PERMISSION
    assert rebuilt.reason == "Approve tool call: demo_tool"
    assert rebuilt.options == ["allow", "deny", "allow_always"]


def test_request_dump_is_json_serializable():
    import json

    req = InterruptRequest(kind=InterruptKind.HANDOFF, reason="escalate", payload={"a": 1})
    # kind must serialize to the string value so it survives the checkpoint round-trip.
    dump = req.model_dump()
    encoded = json.dumps(dump)
    assert '"handoff"' in encoded
    assert InterruptRequest(**json.loads(encoded)).kind == InterruptKind.HANDOFF


def test_response_parses_from_dict():
    resp = InterruptResponse(action="allow", payload={"edited": True}, source="human")
    rebuilt = InterruptResponse(**resp.model_dump())
    assert rebuilt == resp
    assert rebuilt.source == "human"


def test_response_default_source_is_human():
    resp = InterruptResponse(action="allow")
    assert resp.source == "human"
    assert resp.payload == {}


# --------------------------------------------------------------------------- #
# raise_interrupt re-hydration branches (monkeypatched interrupt())
# --------------------------------------------------------------------------- #
def test_raise_interrupt_rehydrates_dict(monkeypatch):
    resume = {"action": "allow", "source": "human"}
    monkeypatch.setattr("ziro.graph.interrupts.interrupt", lambda payload: resume)
    out = raise_interrupt(InterruptRequest(kind=InterruptKind.VALIDATION, reason="r"))
    assert isinstance(out, InterruptResponse)
    assert out.action == "allow"
    assert out.source == "human"


def test_raise_interrupt_passes_through_typed_response(monkeypatch):
    typed = InterruptResponse(action="deny", source="auto_deny")
    monkeypatch.setattr("ziro.graph.interrupts.interrupt", lambda payload: typed)
    out = raise_interrupt(InterruptRequest(kind=InterruptKind.VALIDATION, reason="r"))
    assert out is typed


def test_raise_interrupt_handles_bare_string(monkeypatch):
    monkeypatch.setattr("ziro.graph.interrupts.interrupt", lambda payload: "allow")
    out = raise_interrupt(InterruptRequest(kind=InterruptKind.VALIDATION, reason="r"))
    assert out.action == "allow"
    assert out.source == "human"


def test_raise_interrupt_passes_dumped_request_to_interrupt(monkeypatch):
    captured = {}

    def fake_interrupt(payload):
        captured["payload"] = payload
        return {"action": "deny"}

    monkeypatch.setattr("ziro.graph.interrupts.interrupt", fake_interrupt)
    raise_interrupt(
        InterruptRequest(kind=InterruptKind.TOOL_PERMISSION, reason="approve x")
    )
    # The interrupt() call must receive a plain JSON-serializable dict.
    assert isinstance(captured["payload"], dict)
    assert captured["payload"]["kind"] == "tool_permission"
    assert captured["payload"]["reason"] == "approve x"


# --------------------------------------------------------------------------- #
# Convenience builders
# --------------------------------------------------------------------------- #
def test_request_permission_builds_correct_request(monkeypatch):
    captured = {}
    monkeypatch.setattr(
        "ziro.graph.interrupts.interrupt",
        lambda payload: captured.update(payload) or {"action": "allow"},
    )
    out = request_permission("demo_tool", {"q": "hi"})
    assert captured["kind"] == "tool_permission"
    assert captured["payload"] == {"tool": "demo_tool", "args": {"q": "hi"}}
    assert captured["options"] == ["allow", "allow_session", "deny", "allow_always"]
    assert captured["default_action"] == "deny"
    assert out.action == "allow"


def test_request_handoff_builds_correct_request(monkeypatch):
    captured = {}
    monkeypatch.setattr(
        "ziro.graph.interrupts.interrupt",
        lambda payload: captured.update(payload) or {"action": "ok"},
    )
    out = request_handoff("need a human", {"ctx": 1})
    assert captured["kind"] == "handoff"
    assert captured["reason"] == "need a human"
    assert captured["payload"] == {"ctx": 1}
    assert captured["options"] == []
    assert captured["default_action"] == "__queue__"
    assert out.action == "ok"


# --------------------------------------------------------------------------- #
# render_interactive
# --------------------------------------------------------------------------- #
def test_render_interactive_maps_typed_answer(monkeypatch):
    monkeypatch.setattr("builtins.input", lambda *a: "allow")
    req = InterruptRequest(
        kind=InterruptKind.TOOL_PERMISSION,
        reason="approve",
        options=["allow", "deny", "allow_always"],
        default_action="deny",
    )
    resp = render_interactive(req)
    assert resp.action == "allow"
    assert resp.source == "human"


def test_render_interactive_blank_falls_back_to_default(monkeypatch):
    monkeypatch.setattr("builtins.input", lambda *a: "")
    req = InterruptRequest(
        kind=InterruptKind.TOOL_PERMISSION,
        reason="approve",
        options=["allow", "deny"],
        default_action="deny",
    )
    resp = render_interactive(req)
    assert resp.action == "deny"


def test_render_interactive_invalid_reasks(monkeypatch, capsys):
    answers = iter(["maybe", "deny"])
    monkeypatch.setattr("builtins.input", lambda *a: next(answers))
    req = InterruptRequest(
        kind=InterruptKind.TOOL_PERMISSION,
        reason="approve",
        options=["allow", "deny"],
        default_action="deny",
    )
    resp = render_interactive(req)
    assert resp.action == "deny"
    assert "maybe was not sent to chat" in capsys.readouterr().out


def test_render_interactive_handoff_is_freetext(monkeypatch):
    monkeypatch.setattr("builtins.input", lambda *a: "Sure, here is your answer.")
    req = InterruptRequest(kind=InterruptKind.HANDOFF, reason="escalate")
    resp = render_interactive(req)
    assert resp.action == "Sure, here is your answer."
    assert resp.source == "human"


def test_format_prompt_includes_reason_and_options():
    req = InterruptRequest(
        kind=InterruptKind.TOOL_PERMISSION,
        reason="Approve tool call: demo_tool",
        payload={"tool": "demo_tool"},
        options=["allow", "deny"],
        default_action="deny",
    )
    text = _format_prompt(req)
    assert "Approve tool call: demo_tool" in text
    assert "allow" in text and "deny" in text


# --------------------------------------------------------------------------- #
# render_non_interactive
# --------------------------------------------------------------------------- #
def test_render_non_interactive_permission_denies():
    req = InterruptRequest(
        kind=InterruptKind.TOOL_PERMISSION,
        reason="approve",
        options=["allow", "deny"],
        default_action="deny",
    )
    resp = render_non_interactive(req)
    assert resp.action == "deny"
    assert resp.source == "auto_deny"


def test_render_non_interactive_handoff_queues():
    req = InterruptRequest(kind=InterruptKind.HANDOFF, reason="escalate", default_action="__queue__")
    resp = render_non_interactive(req)
    assert resp.action == "__queue__"
    assert resp.source == "auto_deny"


def test_render_non_interactive_honors_env_override(monkeypatch):
    monkeypatch.setenv("CHAT_ONCE_INTERRUPT_DEFAULT", "allow")
    req = InterruptRequest(
        kind=InterruptKind.TOOL_PERMISSION,
        reason="approve",
        options=["allow", "deny"],
        default_action="deny",
    )
    resp = render_non_interactive(req)
    assert resp.action == "allow"
    assert resp.source == "policy"


def test_render_non_interactive_defaults_to_deny_when_no_default():
    req = InterruptRequest(kind=InterruptKind.VALIDATION, reason="r")
    resp = render_non_interactive(req)
    assert resp.action == "deny"
    assert resp.source == "auto_deny"


# --------------------------------------------------------------------------- #
# Driver loop (integration, InMemorySaver) — a node interrupts then resumes
# --------------------------------------------------------------------------- #
class _S(TypedDict):
    messages: Annotated[list[AnyMessage], add_messages]
    decision: str


def _permission_node(state: _S) -> dict:
    resp = request_permission("demo_tool", {"q": "hi"})
    return {"decision": resp.action}


def _permission_graph(checkpointer):
    """One-node graph that asks for permission, then records the decision."""
    g = StateGraph(_S)
    g.add_node("ask", _permission_node)
    g.add_edge(START, "ask")
    g.add_edge("ask", END)
    return g.compile(checkpointer=checkpointer)


def test_driver_loop_interrupt_then_resume():
    graph = _permission_graph(InMemorySaver())
    config = {"configurable": {"thread_id": "t1"}}

    result = graph.invoke({"messages": []}, config=config)
    interrupts = result.get("__interrupt__")
    assert interrupts, "first invoke must surface an interrupt"

    intr = interrupts[0]
    req = InterruptRequest(**intr.value)
    assert req.kind == InterruptKind.TOOL_PERMISSION
    assert req.payload == {"tool": "demo_tool", "args": {"q": "hi"}}

    # Resume with the LangGraph-recommended id→value map shape.
    resp = InterruptResponse(action="allow", source="human")
    resume_map = {intr.id: resp.model_dump()}
    final = graph.invoke(Command(resume=resume_map), config=config)
    assert "__interrupt__" not in final
    assert final["decision"] == "allow"


def test_driver_loop_deny_path():
    graph = _permission_graph(InMemorySaver())
    config = {"configurable": {"thread_id": "t-deny"}}
    result = graph.invoke({"messages": []}, config=config)
    intr = result["__interrupt__"][0]
    resp = render_non_interactive(InterruptRequest(**intr.value))
    final = graph.invoke(Command(resume={intr.id: resp.model_dump()}), config=config)
    assert final["decision"] == "deny"


def test_repl_permission_prompt_labels_session_allow_option():
    class Console:
        def __init__(self):
            self.lines: list[str] = []

        def print(self, value, **_kwargs):
            self.lines.append(str(value))

    console = Console()
    response = render_interactive(InterruptRequest(
        kind=InterruptKind.TOOL_PERMISSION, reason="Approve deploy",
        options=["allow", "allow_session", "deny"], default_action="deny",
    ), console, read_line=lambda _prompt: "allow_session")
    assert response.action == "allow_session"
    assert any("Allow every call of this tool for this session, all agents" in line
               for line in console.lines)


# --------------------------------------------------------------------------- #
# Resume after process restart (AsyncSqliteSaver) — Prod-parity proof
# --------------------------------------------------------------------------- #
def test_resume_after_restart_sqlite():
    from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver

    def build(cp):
        return _permission_graph(cp)

    tmp = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
    tmp.close()
    db_path = tmp.name
    config = {"configurable": {"thread_id": "restart-thread"}}

    async def pause():
        # --- Process 1: invoke to the pause ---
        async with AsyncSqliteSaver.from_conn_string(db_path) as cp1:
            graph1 = build(cp1)
            result = await graph1.ainvoke({"messages": []}, config=config)
            interrupts = result.get("__interrupt__")
            assert interrupts
            return interrupts[0].id

    async def resume(intr_id):
        # --- Process 2: fresh graph + fresh checkpointer on the SAME db + thread ---
        async with AsyncSqliteSaver.from_conn_string(db_path) as cp2:
            graph2 = build(cp2)
            resp = InterruptResponse(action="allow", source="human")
            return await graph2.ainvoke(
                Command(resume={intr_id: resp.model_dump()}), config=config
            )

    try:
        intr_id = asyncio.run(pause())
        final = asyncio.run(resume(intr_id))
        assert "__interrupt__" not in final
        assert final["decision"] == "allow"
    finally:
        os.unlink(db_path)


# --------------------------------------------------------------------------- #
# No-interference: interrupt does NOT append a message / trigger reply_fallback
# --------------------------------------------------------------------------- #
def test_interrupt_does_not_append_message():
    graph = _permission_graph(InMemorySaver())
    config = {"configurable": {"thread_id": "no-interfere"}}
    result = graph.invoke({"messages": []}, config=config)
    # A pause must surface __interrupt__ and must NOT have synthesized any reply.
    assert result.get("__interrupt__")
    assert result["messages"] == []


# --------------------------------------------------------------------------- #
# Antipattern guard: drivers build Command(resume=...), never Command(update=...)
# --------------------------------------------------------------------------- #
def test_command_resume_shape_not_update():
    resp = InterruptResponse(action="allow")
    cmd = Command(resume={"some-id": resp.model_dump()})
    assert cmd.resume is not None
    # The update channel must remain unused by the interrupt resume contract.
    assert cmd.update in (None, {}, [])


# --------------------------------------------------------------------------- #
# Non-interactive bound: a node that re-interrupts on deny terminates within
# MAX_INTERRUPT_ROUNDS (mirrors the chat_once driver loop).
# --------------------------------------------------------------------------- #
class _LoopState(TypedDict):
    messages: Annotated[list[AnyMessage], add_messages]
    rounds: int


def _always_interrupt_node(state: _LoopState) -> dict:
    # Re-interrupts every time, regardless of the resume value (denial never
    # satisfies it) — the pathological case the bound must contain.
    request_permission("never_satisfied", {})
    return {"rounds": state.get("rounds", 0) + 1}


def _always_interrupt_graph(checkpointer):
    g = StateGraph(_LoopState)
    g.add_node("ask", _always_interrupt_node)
    g.add_edge(START, "ask")
    g.add_edge("ask", END)
    return g.compile(checkpointer=checkpointer)


def test_non_interactive_loop_is_bounded():
    graph = _always_interrupt_graph(InMemorySaver())
    config = {"configurable": {"thread_id": "bounded"}}

    invoke_input: "dict | Command" = {"messages": []}
    interrupt_log: list[dict] = []
    rounds = 0
    last_result: dict = {}
    for _ in range(MAX_INTERRUPT_ROUNDS):
        rounds += 1
        last_result = graph.invoke(invoke_input, config=config)
        interrupts = last_result.get("__interrupt__")
        if not interrupts:
            break
        resume_map = {}
        for intr in interrupts:
            req = InterruptRequest(**intr.value)
            resp = render_non_interactive(req)
            interrupt_log.append({"action": resp.action, "source": resp.source})
            resume_map[intr.id] = resp.model_dump()
        invoke_input = Command(resume=resume_map)

    # CRITICAL: the loop terminated within the bound — automation never hangs.
    assert rounds <= MAX_INTERRUPT_ROUNDS
    # At least one interrupt was auto-resolved → chat_once flags interrupted=True.
    assert interrupt_log
    assert all(e["source"] == "auto_deny" for e in interrupt_log)
    # The driver exited because the node either completed or the bound was hit —
    # in both cases no __interrupt__ leaks past the loop into a hung state.
    if rounds < MAX_INTERRUPT_ROUNDS:
        assert "__interrupt__" not in last_result


# --------------------------------------------------------------------------- #
# Ask-user-question (Task 3)
# --------------------------------------------------------------------------- #
def test_request_ask_user_question_builds_correct_request(monkeypatch):
    from ziro.graph.interrupts import request_ask_user_question

    captured = {}
    monkeypatch.setattr(
        "ziro.graph.interrupts.interrupt",
        lambda payload: captured.update(payload) or {"action": "answered", "payload": {"answers": {}}},
    )
    questions = [{"header": "Auth", "question": "Which?", "options": [{"label": "OAuth", "description": ""}], "multi_select": False}]
    out = request_ask_user_question(questions)
    assert captured["kind"] == "ask_user_question"
    assert captured["payload"] == {"questions": questions}
    assert captured["options"] == []
    assert captured["default_action"] == "__best_effort__"
    assert out.action == "answered"


def test_ask_user_question_kind_serializes():
    req = InterruptRequest(kind=InterruptKind.ASK_USER_QUESTION, reason="clarify", payload={"questions": []})
    dump = req.model_dump()
    assert dump["kind"] == "ask_user_question"
    assert InterruptRequest(**dump).kind == InterruptKind.ASK_USER_QUESTION


# --------------------------------------------------------------------------- #
# render_interactive for ASK_USER_QUESTION (Task 7)
# --------------------------------------------------------------------------- #
def _clarify_request(multi_select=False):
    return InterruptRequest(
        kind=InterruptKind.ASK_USER_QUESTION,
        reason="clarify",
        payload={
            "questions": [
                {
                    "header": "Auth method",
                    "question": "Which auth method?",
                    "options": [
                        {"label": "OAuth", "description": ""},
                        {"label": "API key", "description": ""},
                    ],
                    "multi_select": multi_select,
                }
            ]
        },
    )


def test_render_interactive_ask_user_question_single_select(monkeypatch):
    monkeypatch.setattr("builtins.input", lambda *a: "1")
    resp = render_interactive(_clarify_request())
    assert resp.action == "answered"
    assert resp.payload["answers"]["Auth method"] == ["OAuth"]


def test_render_interactive_ask_user_question_multi_select(monkeypatch):
    monkeypatch.setattr("builtins.input", lambda *a: "1,2")
    resp = render_interactive(_clarify_request(multi_select=True))
    assert resp.payload["answers"]["Auth method"] == ["OAuth", "API key"]


def test_render_interactive_ask_user_question_blank_defaults_to_first_option(monkeypatch):
    monkeypatch.setattr("builtins.input", lambda *a: "")
    resp = render_interactive(_clarify_request())
    assert resp.payload["answers"]["Auth method"] == ["OAuth"]


def test_render_interactive_ask_user_question_freetext_is_other(monkeypatch):
    monkeypatch.setattr("builtins.input", lambda *a: "SAML please")
    resp = render_interactive(_clarify_request())
    assert resp.payload["answers"]["Auth method"] == "Other: SAML please"


def test_render_interactive_ask_user_question_out_of_range_number_is_other(monkeypatch):
    monkeypatch.setattr("builtins.input", lambda *a: "5")
    resp = render_interactive(_clarify_request())
    assert resp.payload["answers"]["Auth method"] == "Other: 5"
