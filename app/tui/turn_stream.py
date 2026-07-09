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

import json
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

    def on_state(self, values: Any) -> list[StreamEvent]:
        if not isinstance(values, dict):
            return []
        messages = values.get("messages")
        if not isinstance(messages, list):
            return []
        out: list[StreamEvent] = []
        for m in messages:
            key = _key(m)
            if key in self._seen:
                continue
            mtype = getattr(m, "type", None)
            tool_calls = getattr(m, "tool_calls", None)
            if mtype == "ai" and tool_calls:
                self._seen.add(key)
                for tc in tool_calls:
                    out.append(StreamEvent(
                        kind="tool_start",
                        id=str(tc.get("id") or ""),
                        name=str(tc.get("name") or "tool"),
                        args=_format_args(tc.get("args")),
                    ))
            elif mtype == "tool":
                self._seen.add(key)
                out.append(StreamEvent(
                    kind="tool_end",
                    id=str(getattr(m, "tool_call_id", "") or ""),
                    name=str(getattr(m, "name", "") or "tool"),
                    status=str(getattr(m, "status", "") or "ok"),
                    preview=_preview(getattr(m, "content", "")),
                ))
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
                t = block.get("text") or block.get("reasoning") or block.get("thinking") or ""
                if isinstance(t, str):
                    parts.append(t)
        return "".join(parts)
    return ""


# Single-line preview cap for a tool result (the full output is already capped at
# ingestion by nodes.py::_cap_tool_text; this is just a terse transcript teaser).
_PREVIEW_CHARS = 80


def _key(msg: Any) -> str:
    mid = getattr(msg, "id", None)
    return mid if isinstance(mid, str) and mid else f"obj:{id(msg)}"


def _format_args(args: Any) -> str:
    if not isinstance(args, dict) or not args:
        return ""
    try:
        red = _deep_redact(args)
    except Exception:  # noqa: BLE001 — display must never raise; fail CLOSED (no args), never leak raw
        return ""
    items = list(red.items())
    if len(items) == 1:  # e.g. read_file(a.py) — value alone reads cleaner
        s = _stringify(items[0][1])
        return s[:60] + ("…" if len(s) > 60 else "")
    parts = []
    for k, v in items:
        s = _stringify(v)
        parts.append(f"{k}={s[:40] + ('…' if len(s) > 40 else '')}")
    return ", ".join(parts)


def _deep_redact(value: Any) -> Any:
    """Recursively mask secret-looking keys at every nesting level. redact_args
    only masks top-level string values, so a nested {"config": {"api_key": ...}}
    would otherwise reach the transcript verbatim."""
    # Function-local import keeps `import app.tui.turn_stream` torch/config-free.
    from ziro.permissions.gate import redact_args
    if isinstance(value, dict):
        return {k: _deep_redact(v) for k, v in redact_args(value).items()}
    if isinstance(value, list):
        return [_deep_redact(v) for v in value]
    return value


def _stringify(v: Any) -> str:
    return v if isinstance(v, str) else repr(v)


def _preview(content: Any) -> str:
    """A short, human-readable teaser of a tool result — for the ``⎿`` feed line.

    Tool results arrive in wildly different shapes: a plain string, a JSON payload,
    a list of content blocks (``[{"type":"text","text":...}]``), an MCP
    ``TextContent`` object (``.text``), or a message-like wrapper (``.content``).
    `_extract_text` unwraps the shape to the real text; `_summarize_json` reduces a
    JSON payload to a terse teaser (``10 results``) instead of dumping the blob; we
    then collapse whitespace and cap short so the feed reads like Claude's, not a
    data dump. Never raises — display must not crash a turn."""
    try:
        text = _summarize_json(_extract_text(content))
    except Exception:  # noqa: BLE001 — display must never raise
        text = ""
    s = " ".join(text.split())
    return s[:_PREVIEW_CHARS] + ("…" if len(s) > _PREVIEW_CHARS else "")


def _summarize_json(text: str) -> str:
    """A JSON tool payload → a terse teaser instead of the whole blob: a human
    field (``answer``/``summary``/…), else ``N <key>`` for the first list field
    (``10 results``), else the top-level keys. Non-JSON (or truncated, so
    unparseable) text is returned unchanged."""
    t = text.strip()
    if not t or t[0] not in "{[":
        return text
    try:
        data = json.loads(t)
    except Exception:  # noqa: BLE001 — truncated/not-JSON → show the raw text (capped)
        return text
    if isinstance(data, list):
        return f"{len(data)} items"
    if isinstance(data, dict):
        for k in ("answer", "summary", "text", "content", "message"):
            v = data.get(k)
            if isinstance(v, str) and v.strip():
                return v.strip()
        for k, v in data.items():
            if isinstance(v, list):
                return f"{len(v)} {k}"
        return ", ".join(str(k) for k in list(data)[:6])
    return text


def _extract_text(content: Any, _depth: int = 0) -> str:
    """Pull readable text out of a tool result of unknown shape. Bounded
    recursion (depth-capped), duck-typed, never raises — display must not crash."""
    if _depth > 4 or content is None:
        return ""
    if isinstance(content, str):
        return content
    if isinstance(content, bool):
        return str(content)
    if isinstance(content, (int, float)):
        return str(content)
    # MCP TextContent / rich-content objects expose a str .text.
    text_attr = getattr(content, "text", None)
    if isinstance(text_attr, str):
        return text_attr
    # Message-like wrapper (ToolMessage/AIMessage) → unwrap its .content; this is
    # what turns `content='...'`/`content=[{...}]` object-repr noise into real text.
    if hasattr(content, "content"):
        return _extract_text(content.content, _depth + 1)
    if isinstance(content, dict):
        for k in ("text", "content", "output", "result"):
            if k in content:
                return _extract_text(content[k], _depth + 1)
        return ""  # structured dict with no obvious text field → show nothing, not a repr
    if isinstance(content, (list, tuple)):
        return " ".join(
            t for t in (_extract_text(b, _depth + 1) for b in content) if t
        )
    return ""
