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


def split_turns(messages: list) -> list[list]:
    """Split a thread's messages into per-turn slices on HumanMessage boundaries.

    Each user message opens a turn; its slice runs to the next user message.
    Messages before the first HumanMessage (system preamble) join the first turn."""
    turns: list[list] = []
    seen_human = False
    for m in messages:
        if getattr(m, "type", None) == "human":
            if seen_human:
                # Subsequent human messages open new turns
                turns.append([m])
            else:
                # First human message joins with any preamble
                if not turns:
                    turns.append([m])
                else:
                    turns[-1].append(m)
                seen_human = True
        else:
            if not turns:
                turns.append([m])
            else:
                turns[-1].append(m)
    return turns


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


async def recover_turns(thread_id: str) -> list[Trajectory] | None:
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
    return [normalize_messages(s) for s in split_turns(values["messages"])]
