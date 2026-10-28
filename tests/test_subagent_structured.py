"""F44 Part B: subagent ``response_format`` via a ``submit_result`` tool."""

from __future__ import annotations

from unittest.mock import MagicMock

from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langgraph.checkpoint.memory import MemorySaver
from langgraph.store.memory import InMemoryStore

from ziro.subagents.structured import (
    accepted_result,
    failed_submissions,
    schema_problem,
    submission_message,
)

S = {"type": "object", "properties": {"n": {"type": "integer"}}, "required": ["n"]}


def _call(args: dict[str, object], cid: str = "c1") -> dict[str, object]:
    return {"id": cid, "name": "submit_result", "args": args, "type": "tool_call"}


# --- B1: schema checks and submission helpers -------------------------------


def test_schema_problem_accepts_object_schema() -> None:
    assert schema_problem(S) is None
    local = {
        "type": "object",
        "$defs": {"a": {"type": "string"}},
        "properties": {"x": {"$ref": "#/$defs/a"}},
    }
    assert schema_problem(local) is None


def test_schema_problem_refuses_non_object_root() -> None:
    assert schema_problem({"type": "array"}) == "response_format root must be type: object"
    assert schema_problem("x") == "response_format must be a JSON Schema object"


def test_schema_problem_refuses_oversize() -> None:
    big = {"type": "object", "description": "x" * 33000}
    assert schema_problem(big) == "response_format is larger than 32 KB"


def test_schema_problem_refuses_remote_ref() -> None:
    schema = {"type": "object", "properties": {"x": {"$ref": "https://example.com/s.json"}}}
    assert schema_problem(schema) == "response_format uses a remote $ref: https://example.com/s.json"


def test_schema_problem_refuses_invalid_schema() -> None:
    schema = {"type": "object", "properties": {"x": {"type": "nope"}}}
    problem = schema_problem(schema)
    assert problem is not None and problem.startswith("invalid JSON Schema:")


def test_submission_accepts_valid() -> None:
    msg = submission_message(_call({"n": 3}), S, 0)  # type: ignore[arg-type]
    assert msg.status == "success"
    assert msg.name == "submit_result" and msg.tool_call_id == "c1"
    assert msg.content == "Result accepted. Finish now with one short line."


def test_submission_retry_countdown() -> None:
    bad = _call({"n": "x"})
    m0 = submission_message(bad, S, 0)  # type: ignore[arg-type]
    m1 = submission_message(bad, S, 1)  # type: ignore[arg-type]
    m2 = submission_message(bad, S, 2)  # type: ignore[arg-type]
    assert m0.status == m1.status == m2.status == "error"
    assert str(m0.content).startswith("Result does not match the schema: ")
    assert str(m0.content).endswith("(2 retries left).")
    assert str(m1.content).endswith("(1 retry left).")
    assert str(m2.content).endswith("No retries left: finish with a plain text answer.")


def test_submission_refused_after_retries_spent_even_if_valid() -> None:
    msg = submission_message(_call({"n": 3}), S, 3)  # type: ignore[arg-type]
    assert msg.status == "error"
    assert msg.content == "No retries left: finish with a plain text answer."


def test_accepted_result_last_success_wins() -> None:
    ok = [
        AIMessage("", tool_calls=[_call({"n": 1}, "a")]),  # type: ignore[list-item]
        ToolMessage("ok", name="submit_result", tool_call_id="a", status="success"),
        AIMessage("", tool_calls=[_call({"n": 2}, "b")]),  # type: ignore[list-item]
        ToolMessage("ok", name="submit_result", tool_call_id="b", status="success"),
    ]
    assert accepted_result(ok) == {"n": 2}
    errs = [
        AIMessage("", tool_calls=[_call({"n": "x"}, "a"), _call({"n": "y"}, "b")]),  # type: ignore[list-item]
        ToolMessage("bad", name="submit_result", tool_call_id="a", status="error"),
        ToolMessage("bad", name="submit_result", tool_call_id="b", status="error"),
    ]
    assert accepted_result(errs) is None
    assert failed_submissions(errs) == 2


def test_schema_problem_handles_hostile_shapes() -> None:
    dyn = {"type": "object", "properties": {"x": {"$dynamicRef": "https://e.com/s"}}}
    assert schema_problem(dyn) == "response_format uses a remote $ref: https://e.com/s"
    deep: dict[str, object] = {}
    cur = deep
    for _ in range(5000):
        cur["a"] = {}
        cur = cur["a"]  # type: ignore[assignment]
    assert schema_problem({"type": "object", "properties": deep}) == (
        "response_format is nested too deeply"
    )
    # a dangling local $ref passes the schema check but must not crash validation
    dangling = {"type": "object", "properties": {"x": {"$ref": "#/$defs/missing"}}}
    msg = submission_message(_call({"x": 1}), dangling, 0)  # type: ignore[arg-type]
    assert msg.status == "error" and "unresolvable $ref" in str(msg.content)


# --- B2: the agent graph binds and answers submit_result ---------------------


def _graph(*replies: AIMessage):
    from ziro.graph.graph import build_graph
    from ziro.profiles.spec_profile import SpecProfile
    from ziro.spec import AgentSpec

    llm = MagicMock()
    llm.bind_tools.return_value = llm
    llm.with_retry.return_value = llm
    llm.invoke.side_effect = list(replies) if replies else (lambda *a, **k: AIMessage("ok"))
    graph = build_graph(llm, InMemoryStore(), MemorySaver(), profile=SpecProfile(AgentSpec(name="c")))
    return graph, llm


def _cfg(tid: str, fmt: object = None) -> dict[str, object]:
    configurable: dict[str, object] = {"thread_id": tid}
    if fmt is not None:
        configurable["response_format"] = fmt
    return {"configurable": configurable}


def _bound_names(llm: MagicMock) -> set[str]:
    return {t.name for t in llm.bind_tools.call_args[0][0]}


async def test_agent_node_binds_submit_result_only_with_format() -> None:
    graph, llm = _graph()
    await graph.ainvoke({"messages": [HumanMessage("hi")]}, _cfg("x", S))
    assert "submit_result" in _bound_names(llm)
    graph, llm = _graph()
    await graph.ainvoke({"messages": [HumanMessage("hi")]}, _cfg("y"))
    assert "submit_result" not in _bound_names(llm)


async def test_tool_node_answers_submit_result_without_permission_gate() -> None:
    graph, _ = _graph(
        AIMessage("", tool_calls=[_call({"n": 3})]),  # type: ignore[list-item]
        AIMessage("done"),
    )
    final = await graph.ainvoke({"messages": [HumanMessage("go")]}, _cfg("x", S))
    answers = [m for m in final["messages"] if isinstance(m, ToolMessage)]
    assert [(m.name, m.status) for m in answers] == [("submit_result", "success")]
    assert accepted_result(final["messages"]) == {"n": 3}
    assert "__interrupt__" not in final


async def test_failures_counted_within_one_round() -> None:
    calls = [_call({"n": v}, f"c{i}") for i, v in enumerate("abc")]
    graph, _ = _graph(AIMessage("", tool_calls=calls), AIMessage("done"))  # type: ignore[arg-type]
    final = await graph.ainvoke({"messages": [HumanMessage("go")]}, _cfg("x", S))
    answers = [str(m.content) for m in final["messages"] if isinstance(m, ToolMessage)]
    assert answers[0].endswith("(2 retries left).")
    assert answers[1].endswith("(1 retry left).")
    assert answers[2].endswith("No retries left: finish with a plain text answer.")


async def test_submit_result_without_format_is_not_active() -> None:
    graph, _ = _graph(AIMessage("", tool_calls=[_call({"n": 3})]), AIMessage("done"))  # type: ignore[list-item]
    final = await graph.ainvoke({"messages": [HumanMessage("go")]}, _cfg("x"))
    answer = next(m for m in final["messages"] if isinstance(m, ToolMessage))
    assert str(answer.content).startswith("Tool 'submit_result' is not active.")
