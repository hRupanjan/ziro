"""Structured subagent results (F44 Part B): ``response_format`` checks and the
``submit_result`` tool.

A child run with a ``response_format`` (a JSON Schema object) gets one extra
bound tool, ``submit_result``, whose argument schema is that schema. The agent
graph answers it in ``dynamic_tool_node`` (no F06 gate: it has no side effect)
with :func:`submission_message`; the orchestrator reads the accepted
submission back with :func:`accepted_result`. Schemas are checked before any
child compiles (:func:`schema_problem`): root ``type: object``, at most 32 KB
serialized (counted with local ``$ref`` targets expanded), no remote or recursive
``$ref`` (nothing is ever fetched) and no regex keyword (see :func:`_walk_problem`).
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence

from jsonschema import Draft202012Validator
from jsonschema.exceptions import SchemaError, best_match
from langchain_core.messages import BaseMessage, ToolCall, ToolMessage
from langchain_core.tools import BaseTool, StructuredTool
from referencing import Registry
from referencing.jsonschema import SchemaRegistry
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
# Keywords that rebase or name refs (or switch dialect below the root); a result
# schema needs none, and refusing them keeps every $ref a pointer into this document.
_UNSUPPORTED = ("$id", "$anchor", "$dynamicAnchor", "$dynamicRef", "$recursiveRef", "$schema")
# jsonschema's default registry fetches unknown URIs over HTTP; an empty one never does.
_NO_FETCH: SchemaRegistry = Registry()


def _pointer_target(root: Mapping[str, object], ref: str) -> object | None:
    """The node a plain ``#`` / ``#/a/0/b`` pointer names in ``root``, else ``None``."""
    node: object = root
    for seg in ref[2:].split("/") if ref != "#" else []:
        if isinstance(node, Mapping) and seg in node:
            node = node[seg]
        elif isinstance(node, list) and seg.isdecimal() and int(seg) < len(node):
            node = node[int(seg)]
        else:
            return None
    return node


def _walk_problem(root: Mapping[str, object], size: int) -> str | None:
    """Why ``root`` is unusable, walked the way binding and validation see it: each
    local ``$ref`` expanded in place, its bytes added to ``size``. A 3 KB chain of
    doubled refs expands to 2**40 nodes, and a branching recursive ref goes
    exponential in the child's nesting, so both are refused. Regex keywords are
    refused too: validation runs on the graph loop, and a backtracking ``pattern``
    over a child's string would freeze the whole process. Iterative, so a deeply
    nested schema cannot blow the stack."""
    stack: list[tuple[object, frozenset[str]]] = [(root, frozenset())]
    while stack:
        cur, refs = stack.pop()
        if isinstance(cur, list):
            stack.extend((v, refs) for v in cur)
        if not isinstance(cur, Mapping):
            continue
        for key in _REF_KEYS:
            ref = cur.get(key)
            if isinstance(ref, str) and not ref.startswith("#"):
                return f"response_format uses a remote $ref: {ref}"
        for key in _UNSUPPORTED:
            if isinstance(cur.get(key), str) and not (key == "$schema" and cur is root):
                return f"response_format uses {key}, which is not supported"
        if isinstance(cur.get("pattern"), str) or isinstance(cur.get("patternProperties"), Mapping):
            return "response_format uses a regex (pattern or patternProperties), which is not supported"
        ref = cur.get("$ref")
        if isinstance(ref, str):
            # no ~ or % escapes, so this resolves exactly as jsonschema and langchain do
            if (ref != "#" and not ref.startswith("#/")) or "~" in ref or "%" in ref:
                return f"response_format $ref must be a plain local pointer like #/$defs/name: {ref}"
            if ref in refs:
                return f"response_format uses a recursive $ref: {ref}"
            target = _pointer_target(root, ref)
            if target is None:
                return f"response_format has a $ref that does not resolve: {ref}"
            size += len(json.dumps(target).encode())
            if size > SCHEMA_MAX_BYTES:
                return "response_format is larger than 32 KB once its $refs are expanded"
            stack.append((target, refs | {ref}))
        stack.extend((v, refs) for v in cur.values())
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
    if (problem := _walk_problem(schema, size)) is not None:
        return problem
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
        err = best_match(Draft202012Validator(schema, registry=_NO_FETCH).iter_errors(args))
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

    def _msg(content: str, status: str, accepted: dict[str, object] | None = None) -> ToolMessage:
        return ToolMessage(
            content, name=SUBMIT_RESULT, tool_call_id=call["id"] or "", status=status,
            artifact=accepted,
        )

    if prior_failures > MAX_SUBMIT_RETRIES:
        return _msg(_NO_RETRIES, "error")
    problem = _schema_error(call["args"], schema)
    if problem is None:
        return _msg("Result accepted. Finish now with one short line.", "success", dict(call["args"]))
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
    """Arguments of the last accepted ``submit_result`` call, else ``None``.

    Read from the accepted answer's artifact (exactly what was validated), never
    paired back by tool-call id: a provider may repeat ids, which let unchecked
    arguments stand in for the accepted ones."""
    result: dict[str, object] | None = None
    for m in messages:
        if (
            isinstance(m, ToolMessage)
            and m.name == SUBMIT_RESULT
            and m.status == "success"
            and isinstance(m.artifact, dict)
        ):
            result = m.artifact
    return result
