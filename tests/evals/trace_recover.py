"""Recover a normalized Trajectory from a completed TUI run.

Layer 2 of the harness. `normalize_messages` is a pure function over a
LangChain message list; `recover_trajectory` is the thin I/O wrapper that reads
that list back from the durable checkpointer by thread id."""

from __future__ import annotations

from cascade import Trajectory  # type: ignore[import-not-found]
from ziro.memory.checkpointer import get_checkpointer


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
        if (
            isinstance(content, str)
            and content.strip()
            and not calls
            and getattr(m, "type", None) == "ai"
        ):
            final_reply = content
    return Trajectory(tool_names=tool_names, final_reply=final_reply)


async def recover_trajectory(thread_id: str) -> Trajectory | None:
    async with get_checkpointer() as cp:
        snap = await cp.aget({"configurable": {"thread_id": thread_id}})
    if not snap:
        return None
    values = snap.get("channel_values", {})
    if "messages" not in values:
        raise KeyError(
            f"no 'messages' channel in checkpoint for {thread_id}; "
            f"keys were {sorted(values)}"
        )
    return normalize_messages(values["messages"])
