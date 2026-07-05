"""Todo schema — the task record carried in AgentState.

A single, precisely-specified TypedDict. Plan 09 (Subagents) consumes ``Todo``
items as delegated tasks and relies on the ``agent_id`` / ``result`` fields, so
they ship here now (``total=False`` optional) to avoid a second state migration.
"""

from typing import Literal

from typing_extensions import TypedDict

TodoStatus = Literal["pending", "in_progress", "done", "cancelled"]


class Todo(TypedDict, total=False):
    id: str             # stable unique id (assigned by write_todos if omitted); reducer key
    content: str        # the task, imperative ("Fetch the Q3 revenue figures")
    status: TodoStatus  # lifecycle state; default "pending"
    # --- optional, reserved for plan 09 (Subagents) ---
    result: str         # short outcome note when status reaches done/cancelled
    agent_id: str       # if delegated, the child profile that owns this item
