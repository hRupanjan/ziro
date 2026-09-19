"""Recover a normalized Trajectory from a completed TUI run.

Layer 2 of the harness. `normalize_messages` is a pure function over a
LangChain message list; `recover_trajectory` is the thin I/O wrapper that reads
that list back from the durable checkpointer by thread id."""

from __future__ import annotations

from cascade import Trajectory


def normalize_messages(messages: list) -> Trajectory:
    tool_names: list[str] = []
    final_reply = ""
    for m in messages:
        calls = getattr(m, "tool_calls", None) or []
        for c in calls:
            name = c.get("name") if isinstance(c, dict) else getattr(c, "name", None)
            if name:
                tool_names.append(name)
        content = getattr(m, "content", None)
        if isinstance(content, str) and content.strip() and not calls:
            final_reply = content
    return Trajectory(tool_names=tool_names, final_reply=final_reply)
