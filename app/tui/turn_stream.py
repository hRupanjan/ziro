"""Pure translator: the runner's raw astream events → high-level display events.

`TurnRunner._invoke` emits two raw event shapes to the TUI event sink:
  {"type": "token", "chunk": (message_chunk, metadata)}   # astream "messages" mode
  {"type": "state", "values": <full AgentState dict>}      # astream "values" mode

`TurnStream` (one per turn) converts those into clean, ordered display events —
reasoning/answer token deltas (from the token stream, filtered to the top-level
"agent" node) and tool_start/tool_end (by diffing the messages list in successive
state snapshots, Task 2). Holds NO Textual references, so it is unit-testable with
plain dicts and duck-typed fake messages.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

# The graph node whose LLM tokens are the user-facing turn (app/graph/graph.py
# registers it as "agent"). The compaction summarizer streams under "compaction";
# subagents run in a separate nested graph and never appear in this astream — so
# filtering to "agent" is exact.
_AGENT_NODE = "agent"


@dataclass
class StreamEvent:
    """One high-level display event. `kind` selects which fields are meaningful."""
    kind: str  # "reasoning" | "answer" | "tool_start" | "tool_end"
    text: str = ""      # reasoning/answer delta
    id: str = ""        # tool_call_id (tool_start/tool_end)
    name: str = ""      # tool name
    args: str = ""      # formatted, redacted args (tool_start)
    status: str = "ok"  # "ok" | "error" (tool_end)
    preview: str = ""   # short result preview (tool_end)


class TurnStream:
    def __init__(self) -> None:
        self._seen: set[str] = set()  # message keys already turned into tool events

    def on_token(self, chunk: Any) -> list[StreamEvent]:
        msg, meta = _unwrap(chunk)
        node = meta.get("langgraph_node") if isinstance(meta, dict) else None
        # Explicit non-agent node → drop. No metadata (demo bare strings) → keep.
        if node is not None and node != _AGENT_NODE:
            return []
        out: list[StreamEvent] = []
        reasoning = _reasoning_delta(msg)
        if reasoning:
            out.append(StreamEvent(kind="reasoning", text=reasoning))
        answer = _answer_delta(msg)
        if answer:
            out.append(StreamEvent(kind="answer", text=answer))
        return out


def _unwrap(chunk: Any) -> tuple[Any, dict]:
    if isinstance(chunk, tuple) and len(chunk) == 2:
        meta = chunk[1] if isinstance(chunk[1], dict) else {}
        return chunk[0], meta
    return chunk, {}


def _answer_delta(msg: Any) -> str:
    content = getattr(msg, "content", msg)
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for block in content:
            if isinstance(block, str):
                parts.append(block)
            elif (
                isinstance(block, dict)
                and block.get("type") in (None, "text")
                and isinstance(block.get("text"), str)
            ):
                parts.append(block["text"])
        return "".join(parts)
    return ""


def _reasoning_delta(msg: Any) -> str:
    # Primary path: OpenRouter-via-langchain_openai surfaces reasoning deltas in
    # additional_kwargs. Exact key verified against real output during impl —
    # both candidates are checked; absent → "" (graceful, never an error).
    ak = getattr(msg, "additional_kwargs", None)
    if isinstance(ak, dict):
        for key in ("reasoning_content", "reasoning"):
            v = ak.get(key)
            if isinstance(v, str) and v:
                return v
    # Secondary path: some providers put reasoning in content blocks.
    content = getattr(msg, "content", None)
    if isinstance(content, list):
        parts: list[str] = []
        for block in content:
            if isinstance(block, dict) and block.get("type") in ("reasoning", "thinking"):
                t = block.get("text") or block.get("reasoning") or ""
                if isinstance(t, str):
                    parts.append(t)
        return "".join(parts)
    return ""
