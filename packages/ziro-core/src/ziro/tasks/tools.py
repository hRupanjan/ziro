"""write_todos / update_todo — Command-returning state-mutating tools.

Mirrors the load_tools / unload_tools pattern in ziro/tools/meta_tools.py:
each returns ``Command(update={...})`` with a ``messages`` ack keyed to the
injected ``tool_call_id``, so the existing tool-node Command merge
(ziro/graph/nodes.py) answers every call and applies the ``todos`` update through
``_merge_todos`` with no special handling.
"""

from __future__ import annotations

import json
import uuid
from typing import Annotated

from langchain_core.messages import ToolMessage
from langchain_core.tools import InjectedToolCallId, tool
from langgraph.prebuilt import InjectedState
from langgraph.types import Command

from ziro.tasks.models import Todo
from ziro.tasks.reducer import ReplaceTodos

_VALID_STATUS = {"pending", "in_progress", "done", "cancelled"}


def _as_item(raw: object) -> dict:
    """Coerce one incoming todo element to a plain dict.

    Some providers hand back a list element that never got parsed as an object
    but as a one-key wrapper ``{"$text": '{"content": ...}'}`` — partial-JSON
    repair of a streamed tool call. That used to fall through
    ``raw.get("content", "")`` and silently store a blank todo (the sidebar then
    showed ``[x]`` rows with no text). Unwrap it; anything still unparseable
    yields ``{}`` so the caller reports it instead of writing an empty item.
    """
    if isinstance(raw, dict) and "content" not in raw and isinstance(raw.get("$text"), str):
        try:
            raw = json.loads(raw["$text"].strip())
        except ValueError:
            return {}
    return raw if isinstance(raw, dict) else {}


def make_todo_tools() -> list:
    @tool
    def write_todos(
        todos: list[dict],
        tool_call_id: Annotated[str, InjectedToolCallId],
    ) -> Command:
        """Create or fully rewrite the task plan as a checklist.

        Pass the WHOLE plan as a list of items, each {"content": str,
        "status": <status>}. Omit "id" to have one assigned. Use this to lay out
        a multi-step task before starting, and to re-plan. Keep at most one item
        "in_progress". Use update_todo to flip a single item's status without
        resending the whole list.

        "status" MUST be exactly one of these four values (do not invent others;
        any unrecognized value is coerced to "pending"):
        - "pending"     — not started yet
        - "in_progress" — currently working on it (at most one item)
        - "done"        — finished successfully
        - "cancelled"   — abandoned / no longer needed"""
        normalized: list[Todo] = []
        blanks = 0
        for element in todos:
            raw = _as_item(element)
            content = str(raw.get("content", "")).strip()
            if not content:
                blanks += 1
                continue
            status = raw.get("status", "pending")
            if status not in _VALID_STATUS:
                status = "pending"
            item: Todo = {
                "id": str(raw.get("id") or f"t{len(normalized) + 1}-{uuid.uuid4().hex[:4]}"),
                "content": content,
                "status": status,  # type: ignore[typeddict-item]
            }
            if raw.get("result"):
                item["result"] = str(raw["result"])
            if raw.get("agent_id"):
                item["agent_id"] = str(raw["agent_id"])
            normalized.append(item)
        if blanks and not normalized:
            # Never store a blank plan: the sidebar/prompt would show empty rows
            # the model can no longer identify. Report so it retries properly.
            return Command(
                update={
                    "messages": [
                        ToolMessage(
                            f"{blanks} item(s) had no \"content\", so no plan was "
                            f'written. Send todos as objects, e.g. [{{"content": '
                            f'"Do the thing", "status": "pending"}}].',
                            tool_call_id=tool_call_id,
                            status="error",
                        )
                    ]
                }
            )
        ack = f"Wrote plan with {len(normalized)} task(s)."
        if blanks:
            ack += f" Skipped {blanks} item(s) with no \"content\"."
        return Command(
            update={
                "todos": ReplaceTodos(normalized),  # full replacement -> _merge_todos
                "messages": [ToolMessage(ack, tool_call_id=tool_call_id)],
            }
        )

    @tool
    def update_todo(
        id: str,
        tool_call_id: Annotated[str, InjectedToolCallId],
        state: Annotated[dict, InjectedState],
        status: str = "",
        content: str = "",
        result: str = "",
    ) -> Command:
        """Update ONE task by id without resending the whole plan.

        Typical use: mark a step started (status="in_progress") or finished
        (status="done"), optionally with a short result note. Only the fields you
        pass are changed; the rest of the item and the rest of the list are
        untouched.

        "status", when given, MUST be exactly one of these four values (do not
        invent others; any unrecognized value is coerced to "pending"):
        - "pending"     — not started yet
        - "in_progress" — currently working on it (at most one item)
        - "done"        — finished successfully
        - "cancelled"   — abandoned / no longer needed
        Leave status="" to keep the current status unchanged."""
        existing = state.get("todos", [])
        existing_ids = {t.get("id") for t in existing}
        if id not in existing_ids:
            if existing:
                valid = ", ".join(f"'{t.get('id')}'" for t in existing)
                hint = f"Valid ids are: {valid}. Retry with one of these."
            else:
                hint = "There is no current plan. Call write_todos to create one."
            return Command(
                update={
                    "messages": [
                        ToolMessage(
                            f"No task with id '{id}'. {hint}",
                            tool_call_id=tool_call_id,
                            status="error",
                        )
                    ]
                }
            )
        patch: Todo = {"id": id}
        if status:
            patch["status"] = status if status in _VALID_STATUS else "pending"  # type: ignore[typeddict-item]
        if content:
            patch["content"] = content.strip()
        if result:
            patch["result"] = result.strip()
        ack = f"Updated task {id}" + (f" -> {patch.get('status')}" if status else "") + "."
        return Command(
            update={
                "todos": [patch],  # single-item list -> per-id merge
                "messages": [ToolMessage(ack, tool_call_id=tool_call_id)],
            }
        )

    return [write_todos, update_todo]
