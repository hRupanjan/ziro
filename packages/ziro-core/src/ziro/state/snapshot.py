"""Read-only helpers over a checkpointer: the settled snapshot of a thread (F44).

Shared by session fork (``ziro/state/fork.py``) and ``/side``; nothing here writes."""
from __future__ import annotations

from typing import cast

from langchain_core.messages import BaseMessage
from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.base import BaseCheckpointSaver


def thread_config(thread_id: str) -> RunnableConfig:
    return {"configurable": {"thread_id": thread_id, "checkpoint_ns": ""}}


async def latest_values(checkpointer: BaseCheckpointSaver, thread_id: str) -> dict[str, object] | None:
    """The newest checkpoint's channel values, or ``None`` when the thread has none."""
    tup = await checkpointer.aget_tuple(thread_config(thread_id))
    return None if tup is None else dict(tup.checkpoint["channel_values"])


async def latest_messages(checkpointer: BaseCheckpointSaver, thread_id: str) -> list[BaseMessage] | None:
    values = await latest_values(checkpointer, thread_id)
    return None if values is None else list(cast("list[BaseMessage]", values.get("messages") or []))
