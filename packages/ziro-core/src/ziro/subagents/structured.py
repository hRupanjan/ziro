"""Structured subagent results (F44 Part B): ``response_format`` checks and the
``submit_result`` tool.

A child run with a ``response_format`` (a JSON Schema object) gets one extra
bound tool, ``submit_result``, whose argument schema is that schema. The agent
graph answers it in ``dynamic_tool_node`` (no F06 gate: it has no side effect)
with :func:`submission_message`; the orchestrator reads the accepted
submission back with :func:`accepted_result`. Schemas are checked before any
child compiles (:func:`schema_problem`): root ``type: object``, at most 32 KB
serialized, no remote ``$ref`` (nothing is ever fetched).
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence

from jsonschema import Draft202012Validator
from jsonschema.exceptions import SchemaError, best_match
from langchain_core.messages import AIMessage, BaseMessage, ToolCall, ToolMessage
from langchain_core.tools import BaseTool, StructuredTool
from referencing.exceptions import Unresolvable

SUBMIT_RESULT = "submit_result"
MAX_SUBMIT_RETRIES = 2
SCHEMA_MAX_BYTES = 32 * 1024
FALLBACK_SUFFIX = "(no valid structured result)"
SUBMIT_INSTRUCTION = (
    "When you are done, call submit_result once with your final result. Its arguments "
    "must match the schema; it is how your result reaches the parent."
)
_NO_RETRIES = "No retries left: finish with a plain text answer."
_REF_KEYS = ("$ref", "$dynamicRef")


def _remote_ref(node: object) -> str | None:
    """First ``$ref``/``$dynamicRef`` that is not a local ``#...`` pointer.
    Iterative, so a deeply nested schema cannot blow the stack."""
    stack = [node]
    while stack:
        cur = stack.pop()
        if isinstance(cur, Mapping):
            for key in _REF_KEYS:
                ref = cur.get(key)
                if isinstance(ref, str) and not ref.startswith("#"):
                    return ref
            stack.extend(cur.values())
        elif isinstance(cur, list):
            stack.extend(cur)
    return None


def schema_problem(schema: object) -> str | None:
    """``None`` when ``schema`` is a usable ``response_format``, else why not."""
    if not isinstance(schema, Mapping):
        return "response_format must be a JSON Schema object"
    if schema.get("type") != "object":
        return "response_format root must be type: object"
    try:
        size = len(json.dumps(schema).encode())
    except RecursionError:
        return "response_format is nested too deeply"
    except (TypeError, ValueError):
        return "response_format must be a JSON Schema object"
    if size > SCHEMA_MAX_BYTES:
        return "response_format is larger than 32 KB"
    if (ref := _remote_ref(schema)) is not None:
        return f"response_format uses a remote $ref: {ref}"
    try:
        Draft202012Validator.check_schema(schema)
    except SchemaError as err:
        return f"invalid JSON Schema: {err.message}"
    except RecursionError:
        return "response_format is nested too deeply"
    return None


def _never_called(**_: object) -> str:
    raise RuntimeError("submit_result is answered by dynamic_tool_node, never invoked")


def submit_result_tool(schema: Mapping[str, object]) -> BaseTool:
    """The binding-only ``submit_result`` tool for ``schema``."""
    return StructuredTool.from_function(
        func=_never_called,
        name=SUBMIT_RESULT,
        description="Deliver your final result to the parent. Call once, when done.",
        args_schema=dict(schema),
    )


def _schema_error(args: object, schema: Mapping[str, object]) -> str | None:
    try:
        err = best_match(Draft202012Validator(schema).iter_errors(args))
    except Unresolvable as exc:
        return f"the schema has an unresolvable $ref ({exc})"
    except RecursionError:
        return "the result is nested too deeply"
    return None if err is None else f"{err.json_path}: {err.message}"


def submission_message(
    call: ToolCall, schema: Mapping[str, object], prior_failures: int
) -> ToolMessage:
    """Answer one ``submit_result`` call. ``prior_failures`` counts the error
    answers this child already got (earlier rounds plus this round)."""

    def _msg(content: str, status: str) -> ToolMessage:
        return ToolMessage(
            content, name=SUBMIT_RESULT, tool_call_id=call["id"] or "", status=status
        )

    if prior_failures > MAX_SUBMIT_RETRIES:
        return _msg(_NO_RETRIES, "error")
    problem = _schema_error(call["args"], schema)
    if problem is None:
        return _msg("Result accepted. Finish now with one short line.", "success")
    left = MAX_SUBMIT_RETRIES - prior_failures
    head = f"Result does not match the schema: {problem}."
    if left > 0:
        retries = "retry" if left == 1 else "retries"
        return _msg(f"{head} Fix it and call submit_result again ({left} {retries} left).", "error")
    return _msg(f"{head} {_NO_RETRIES}", "error")


def failed_submissions(messages: Sequence[BaseMessage]) -> int:
    """How many ``submit_result`` answers were errors."""
    return sum(
        1
        for m in messages
        if isinstance(m, ToolMessage) and m.name == SUBMIT_RESULT and m.status == "error"
    )


def accepted_result(messages: Sequence[BaseMessage]) -> dict[str, object] | None:
    """Arguments of the last accepted ``submit_result`` call, else ``None``."""
    calls: dict[str, dict[str, object]] = {}
    for m in messages:
        if isinstance(m, AIMessage):
            for tc in m.tool_calls:
                if tc["name"] == SUBMIT_RESULT and tc["id"]:
                    calls[tc["id"]] = dict(tc["args"])
    result: dict[str, object] | None = None
    for m in messages:
        if (
            isinstance(m, ToolMessage)
            and m.name == SUBMIT_RESULT
            and m.status == "success"
            and m.tool_call_id in calls
        ):
            result = calls[m.tool_call_id]
    return result
