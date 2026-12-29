"""Pure translator: the runner's raw astream events → high-level display events.

`TurnRunner._invoke` emits three raw event shapes to the TUI event sink:
  {"type": "token", "chunk": (message_chunk, metadata)}   # astream "messages" mode
  {"type": "state", "values": <full AgentState dict>}      # astream "values" mode
  {"type": "custom", "data": <what a script does>}         # astream "custom" mode (F60)

`TurnStream` (one per turn) converts those into clean, ordered display events —
reasoning/answer token deltas (from the token stream, filtered to the top-level
"agent" node) and tool_start/tool_end (by diffing the messages list in successive
state snapshots, Task 2). Holds NO Textual references, so it is unit-testable with
plain dicts and duck-typed fake messages.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any

from ziro.code.config import CODE_CALLS, RUN_CODE

# The graph node whose LLM tokens are the user-facing turn (ziro/graph/graph.py
# registers it as "agent"). The compaction summarizer streams under "compaction";
# subagents run in a separate nested graph and never appear in this astream — so
# filtering to "agent" is exact.
_AGENT_NODE = "agent"


@dataclass
class StreamEvent:
    """One high-level display event. `kind` selects which fields are meaningful."""
    # "reasoning" | "answer" | "tool_start" | "tool_end" | "notice" | "code_start" | "code_call_start" | "code_call_end"
    kind: str
    text: str = ""      # reasoning/answer delta; a script's code (code_start); why a call failed (code_call_end)
    id: str = ""        # tool_call_id (tool_start/tool_end)
    name: str = ""      # tool name
    args: str = ""      # formatted, redacted args (tool_start)
    status: str = "ok"  # "ok" | "error" (tool_end, code_call_end)
    preview: str = ""   # short result preview (tool_end)
    parent_call_id: str = ""  # the run_code call a script's event belongs to


class TurnStream:
    def __init__(self, baseline: "list[Any] | None" = None, *, code_mode: bool = False) -> None:
        """``code_mode``: the agent has ``run_code``, whose code comes as an event of its own and not as an argument."""
        # Seed messages already present at turn start (prior turns' persisted
        # history) as seen: values snapshots carry the whole thread, so without this
        # every earlier turn's tool cards and answer would replay on the next turn.
        self._seen: set[str] = {_key(m) for m in (baseline or [])}
        self._answer_streamed = False  # any answer delta seen this turn (state fallback guard)
        self._in_think = False  # inside an inline <think>...</think> block (streaming)
        self._notices_seen = 0  # turn_notices already emitted (values snapshots repeat them)
        self._think_carry = ""  # buffered tail that may be a partial <think>/</think> tag
        self._code_mode = code_mode
        self._code_shown: dict[str, int] = {}  # per script, how many of its calls were passed on
        self._code_waiting: dict[str, dict[int, StreamEvent]] = {}  # calls that ended before an earlier one did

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
            # Route a possible inline <think>...</think> (minimax-m3 puts CoT in the
            # content string, not a reasoning_content field) to the reasoning pane.
            # Left in the answer, the tags fold the whole reply into one CommonMark
            # HTML block that rich.markdown renders blank. Stateful across deltas.
            for kind, text in self._route_think(answer):
                if kind == "answer":
                    self._answer_streamed = True
                out.append(StreamEvent(kind=kind, text=text))
        return out

    def _route_think(self, text: str) -> list[tuple[str, str]]:
        """Split streamed content into ordered ("answer"|"reasoning", chunk) parts,
        stripping inline think tags. Handles namespaced spellings (<think> and
        minimax-m3's <mm:think>) and a stray orphan </think> that bleeds into content
        when the reasoning itself arrived via the separate reasoning field. Buffers a
        partial tag straddling a chunk boundary in ``self._think_carry`` so a split
        "<mm:th"|"ink>" never leaks."""
        buf = self._think_carry + text
        self._think_carry = ""
        out: list[tuple[str, str]] = []
        while buf:
            if self._in_think:
                m = _CLOSE_RE.search(buf)
                if m:
                    if m.start() > 0:
                        out.append(("reasoning", buf[:m.start()]))
                    buf = buf[m.end():]
                    self._in_think = False
                    continue
                kind = "reasoning"
            else:
                # Answer state: an opening tag enters reasoning; a stray closing tag
                # (no opener; reasoning came via the reasoning field) is just dropped.
                # Filter out the None searches first, so each m is a real Match.
                mo, mc = _OPEN_RE.search(buf), _CLOSE_RE.search(buf)
                candidates = [(m.start(), opens, m)
                              for m, opens in ((mo, True), (mc, False)) if m is not None]
                if candidates:
                    start, opens, m = min(candidates, key=lambda c: c[0])
                    if start > 0:
                        out.append(("answer", buf[:start]))
                    buf = buf[m.end():]
                    self._in_think = opens   # open -> reasoning; orphan close -> stay
                    continue
                kind = "answer"
            keep = _think_tag_carry(buf)  # hold a partial tag for the next delta
            emit = buf[: len(buf) - keep] if keep else buf
            if emit:
                out.append((kind, emit))
            self._think_carry = buf[len(buf) - keep:] if keep else ""
            break
        return out

    def on_custom(self, data: object) -> list[StreamEvent]:
        """What a running script does. Its calls may run side by side; their ends are passed on in the order the
        code made the calls."""
        if not isinstance(data, dict):
            return []
        kind, parent = data.get("type"), str(data.get("parent_call_id") or "")
        if kind == "code_start":
            return [StreamEvent(kind="code_start", text=str(data.get("code") or ""), parent_call_id=parent)]
        if kind == "code_call_start":
            return [StreamEvent(kind="code_call_start", name=str(data.get("name") or "tool"), parent_call_id=parent)]
        index, shown = data.get("index"), self._code_shown.get(parent, 0)
        if kind != "code_call_end" or not isinstance(index, int) or index < shown:
            return []
        waiting = self._code_waiting.setdefault(parent, {})
        waiting[index] = _code_call(parent, data)
        out: list[StreamEvent] = []
        while shown in waiting:
            out.append(waiting.pop(shown))
            shown += 1
        self._code_shown[parent] = shown
        return out

    def on_state(self, values: Any) -> list[StreamEvent]:
        if not isinstance(values, dict):
            return []
        messages = values.get("messages")
        if not isinstance(messages, list):
            return []
        out: list[StreamEvent] = []
        notices = values.get("turn_notices") or []
        if len(notices) > self._notices_seen:
            out = [StreamEvent(kind="notice", text=n) for n in notices[self._notices_seen:]]
            self._notices_seen = len(notices)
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
                        args="" if self._code_mode and tc.get("name") == RUN_CODE else _format_args(tc.get("args")),
                    ))
            elif mtype == "tool":
                self._seen.add(key)
                call_id = str(getattr(m, "tool_call_id", "") or "")
                content = getattr(m, "content", "")
                if calls := _code_calls(m):  # whatever the stream did not bring
                    out.extend(calls[self._code_shown.get(call_id, 0):])
                    self._code_shown[call_id] = len(calls)
                    content = str(content).split("\n\nCalls: ")[0]  # the list for the model: it is shown already
                out.append(StreamEvent(
                    kind="tool_end",
                    id=call_id,
                    name=str(getattr(m, "name", "") or "tool"),
                    status=str(getattr(m, "status", "") or "ok"),
                    preview=_preview(content),
                ))
        # Non-streaming endpoints (e.g. OpenCode Go) emit no token deltas, so the
        # final answer never reaches on_token — it lands only in the values snapshot.
        # Surface ONLY the terminal message: the snapshot carries the whole persisted
        # thread, so iterating would replay every earlier turn's answer (a fresh
        # per-turn TurnStream can't dedup across turns). Split a leading inline
        # <think>...</think> block (minimax-m3 style) to the reasoning pane.
        if not self._answer_streamed and messages:
            last = messages[-1]
            key = _key(last)
            if (
                getattr(last, "type", None) == "ai"
                and not getattr(last, "tool_calls", None)
                and key not in self._seen
            ):
                text = _answer_delta(last)
                if text.strip():
                    self._seen.add(key)
                    reasoning, answer = _split_think(text)
                    if reasoning:
                        out.append(StreamEvent(kind="reasoning", text=reasoning))
                    if answer.strip():
                        out.append(StreamEvent(kind="answer", text=answer))
        return out


def _code_calls(message: object) -> list[StreamEvent]:
    """The calls of a finished script, from its saved result."""
    kwargs = getattr(message, "additional_kwargs", None)
    calls = kwargs.get(CODE_CALLS) if isinstance(kwargs, dict) else None
    parent = str(getattr(message, "tool_call_id", "") or "")
    return [_code_call(parent, call) for call in calls or [] if isinstance(call, dict)]


def _code_call(parent: str, call: dict[str, object]) -> StreamEvent:
    def line(key: str) -> str:
        text = " ".join(str(call.get(key) or "").split())
        return "".join(c if c.isprintable() else "\ufffd" for c in text)

    return StreamEvent(kind="code_call_end", name=line("name") or "tool", args=line("args")[:120], text=line("reason"),
                       status="ok" if call.get("ok") else "error", parent_call_id=parent)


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


# Inline think tags: some OpenAI-compatible endpoints (minimax-m3 via OpenCode/
# OpenRouter) put chain-of-thought in content rather than a reasoning_content field.
# ``ns:`` covers namespaced spellings like minimax-m3's <mm:think>...</mm:think>.
_NS = r"(?:[a-z0-9]+:)?"
_OPEN_RE = re.compile(rf"<{_NS}think>", re.IGNORECASE)
_CLOSE_RE = re.compile(rf"</{_NS}think>", re.IGNORECASE)
# State fallback (whole-content) forms: a full block, or a stray leading close tag
# (reasoning came via the reasoning field; only "</mm:think>" bled into content).
_THINK_RE = re.compile(rf"^\s*<{_NS}think>(.*?)</{_NS}think>\s*", re.DOTALL | re.IGNORECASE)
_ORPHAN_CLOSE_RE = re.compile(rf"^\s*</{_NS}think>\s*", re.IGNORECASE)
# Concrete tag spellings for the streaming split-across-deltas holdback. Kept to the
# spellings we actually see (not a generic namespace) so a literal "<thanks" in an
# answer is never held back waiting for a ":think" that will not come.
_THINK_TAGS = ("<think>", "</think>", "<mm:think>", "</mm:think>")


def _tail_tag_prefix(buf: str, tag: str) -> int:
    """Length of the longest suffix of ``buf`` that is a proper, non-empty prefix of
    ``tag`` (e.g. buf ending in "<thi" for tag "<think>") — how much to hold back so a
    tag split across chunk boundaries is not emitted as text. 0 if no such overlap."""
    for k in range(min(len(buf), len(tag) - 1), 0, -1):
        if buf[-k:] == tag[:k]:
            return k
    return 0


def _think_tag_carry(buf: str) -> int:
    """How much of ``buf``'s tail to hold as a possibly-partial think tag — the max
    holdback across every known tag spelling (<think>, <mm:think>, and their closes)."""
    return max(_tail_tag_prefix(buf, t) for t in _THINK_TAGS)


def _split_think(text: str) -> tuple[str, str]:
    """(reasoning, answer): strip a leading think block off ``text``. Handles a full
    <think>...</think> (namespaced too) or a stray leading </think> orphan. No such
    tag → ("", text)."""
    m = _THINK_RE.match(text)
    if m:
        return m.group(1).strip(), text[m.end():]
    mo = _ORPHAN_CLOSE_RE.match(text)   # orphan close: drop the tag, keep the answer
    if mo:
        return "", text[mo.end():]
    return "", text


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
    # Function-local import keeps `import ziro.io.turn_stream` torch/config-free.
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
