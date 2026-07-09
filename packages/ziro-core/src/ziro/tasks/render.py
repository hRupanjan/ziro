"""render_todos — the size-capped prompt block.

Caps both item count and total characters so a runaway plan cannot bloat the
system prompt every turn (which would also skew compaction's token accounting).
Mirrors the chars-budget discipline of ``_cap_tool_text`` in ziro/graph/nodes.py.
"""

from __future__ import annotations

from ziro.tasks.models import Todo

_STATUS_GLYPH = {
    "pending": "[ ]",
    "in_progress": "[~]",
    "done": "[x]",
    "cancelled": "[-]",
}


def render_todos(todos: list[Todo], max_items: int = 50, max_chars: int = 2000) -> str:
    """Render the todo list for the system prompt. Returns "" when empty."""
    if not todos:
        return ""
    lines: list[str] = []
    for t in todos[:max_items]:
        glyph = _STATUS_GLYPH.get(t.get("status", "pending"), "[ ]")
        line = f"{glyph} ({t.get('id', '?')}) {str(t.get('content', '')).strip()}"
        if t.get("status") in ("done", "cancelled") and t.get("result"):
            line += f"  - {t['result']}"
        lines.append(line)
    if len(todos) > max_items:
        lines.append(f"... (+{len(todos) - max_items} more not shown)")
    block = "\n".join(lines)
    if len(block) > max_chars:
        block = block[:max_chars] + "\n... (todo list truncated)"
    return block
