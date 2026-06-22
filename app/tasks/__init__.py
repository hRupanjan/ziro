"""F08 Task Execution — explicit, durable todo-list planning surface.

A direct port of the Deep Agents ``TodoList`` planning pattern: the model
maintains a planning checklist in ``AgentState`` (persisted by the checkpointer),
and a rendered view of it is injected into the system prompt each turn — next to
the memory and running-summary blocks. The list structures the agent's plan and
surfaces it; the LLM remains the executor (no scheduler, no new graph node).
"""

from app.tasks.models import Todo, TodoStatus
from app.tasks.reducer import ReplaceTodos, _merge_todos
from app.tasks.render import render_todos
from app.tasks.tools import make_todo_tools

__all__ = [
    "Todo",
    "TodoStatus",
    "ReplaceTodos",
    "_merge_todos",
    "render_todos",
    "make_todo_tools",
]
