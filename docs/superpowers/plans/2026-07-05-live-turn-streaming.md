# Live Turn Streaming Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Replace the static "Agent working…" loader in the Textual TUI with a live turn view — reasoning streams dim then collapses, tool calls render inline and persist, and the answer streams incrementally.

**Architecture:** A rendering-only change over events the runner already emits. A new pure translator (`app/tui/turn_stream.py::TurnStream`) converts the runner's raw `token`/`state` events into high-level display events; a new mutable `LiveTurn` widget holds the streaming tail while finished content commits into the existing append-only `TranscriptLog`. No graph, `AgentState`, or `TurnRunner` contract change.

**Tech Stack:** Python 3.12, Textual (TUI), Rich (rendering), LangGraph/LangChain (message shapes — read only, duck-typed), pytest + pytest-textual-snapshot, `uv` for commands.

**Spec:** `docs/superpowers/specs/2026-07-05-live-turn-streaming-design.md` (supersedes N3/Phase C of the earlier `2026-07-05-chat-experience-design.md`, which shipped A+B and left C unimplemented).

## Global Constraints

- **Scope: Textual TUI only.** No change to the `--no-tui` REPL, headless `-p`, or the `chat_once` JSON contract. Those pass `on_event=None`, so none of this code path runs for them.
- **Torch-free + config-free shell:** `import app.tui.app` and `import app.tui.demo` must stay torch-free (subprocess guards in `tests/test_instant_tui.py` and `tests/test_tui_snapshots.py::test_demo_app_builds_torch_free`). The new `app/tui/turn_stream.py` must import only stdlib/dataclasses at module level; its one heavier dependency (`app.permissions.gate.redact_args`) must be imported **function-locally** so a top-level `import app.tui.turn_stream` from `app.tui.app` stays clean.
- **`LiveTurn` stays out of the reactive `UIStore`** — the transcript region is explicitly out of store scope (per the reactive-TUI design; `TranscriptLog` is imperative), and `LiveTurn` follows the same rule. Drive it directly, do not add store fields.
- **Windows commands:** `uv run pytest …`, `uv run mypy app`.
- **Commit trailer (every commit):** end the message with
  `Co-Authored-By: Claude Opus 4.8 (1M context) <noreply@anthropic.com>`.
- **Known pre-existing test noise (not caused by this work):** `test_launch_sync` mutates `.vscode/launch.json` (revert it if dirty); a `pageup` Pilot snapshot/timing flake — both pass when run standalone. See `MEMORY.md` → "Known flaky tests (ziro)".
- **Snapshots:** regenerate deliberately with `uv run pytest tests/test_tui_snapshots.py --snapshot-update`. Idle baselines must be unaffected — `LiveTurn` is `display=False` when idle (a `display:none` widget occupies no space), so `test_idle_ui` etc. must not change.

---

### Task 1: `TurnStream` — reasoning/answer token events (pure)

**Files:**
- Create: `app/tui/turn_stream.py`
- Test: `tests/test_turn_stream.py`

**Interfaces:**
- Consumes: the runner's `token` event value — `{"type": "token", "chunk": <chunk>}` where `chunk` is either a `(message, metadata)` tuple (real astream "messages" mode) or a bare string/message (the demo).
- Produces (for later tasks):
  - `class StreamEvent` — dataclass with fields `kind: str`, `text: str = ""`, `id: str = ""`, `name: str = ""`, `args: str = ""`, `status: str = "ok"`, `preview: str = ""`.
  - `class TurnStream` with `on_token(chunk) -> list[StreamEvent]` (this task) and `on_state(values) -> list[StreamEvent]` (Task 2).
  - Module constant `_AGENT_NODE = "agent"`.

- [ ] **Step 1: Write the failing test**

```python
# tests/test_turn_stream.py
from __future__ import annotations

from app.tui.turn_stream import StreamEvent, TurnStream


class _Chunk:
    """Duck-typed AIMessageChunk stand-in."""
    type = "AIMessageChunk"
    def __init__(self, *, content="", reasoning=""):
        self.content = content
        self.additional_kwargs = {"reasoning_content": reasoning} if reasoning else {}


_AGENT = {"langgraph_node": "agent"}


def test_answer_token_from_agent_node():
    ev = TurnStream().on_token((_Chunk(content="Hello "), _AGENT))
    assert ev == [StreamEvent(kind="answer", text="Hello ")]


def test_reasoning_token_from_agent_node():
    ev = TurnStream().on_token((_Chunk(reasoning="Let me think"), _AGENT))
    assert ev == [StreamEvent(kind="reasoning", text="Let me think")]


def test_non_agent_node_is_dropped():
    # The compaction summarizer streams under "compaction" — must not leak.
    ev = TurnStream().on_token((_Chunk(content="summary text"), {"langgraph_node": "compaction"}))
    assert ev == []


def test_bare_string_chunk_is_answer():
    # Demo path emits bare strings with no metadata → treat as agent answer.
    ev = TurnStream().on_token("plain")
    assert ev == [StreamEvent(kind="answer", text="plain")]


def test_reasoning_missing_field_is_graceful():
    # No reasoning field anywhere → no reasoning event, no error.
    ev = TurnStream().on_token((_Chunk(content="ans"), _AGENT))
    assert all(e.kind != "reasoning" for e in ev)
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/test_turn_stream.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'app.tui.turn_stream'`.

- [ ] **Step 3: Write minimal implementation**

```python
# app/tui/turn_stream.py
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
```

- [ ] **Step 4: Run test to verify it passes**

Run: `uv run pytest tests/test_turn_stream.py -v`
Expected: PASS (5 tests).

- [ ] **Step 5: Commit**

```bash
git add app/tui/turn_stream.py tests/test_turn_stream.py
git commit -m "$(printf 'feat(tui): TurnStream translator — reasoning/answer token events\n\nCo-Authored-By: Claude Opus 4.8 (1M context) <noreply@anthropic.com>')"
```

---

### Task 2: `TurnStream.on_state` — tool_start/tool_end diffing + redaction

**Files:**
- Modify: `app/tui/turn_stream.py`
- Test: `tests/test_turn_stream.py`

**Interfaces:**
- Consumes: the runner's `state` event value — `{"type": "state", "values": <dict>}`; `values["messages"]` is a list of LangChain messages (real) or duck-typed fakes (tests/demo).
- Produces: `TurnStream.on_state(values) -> list[StreamEvent]` emitting `tool_start` (from a newly-seen `AIMessage` with `tool_calls`) and `tool_end` (from a newly-seen `ToolMessage`), matched by `tool_call_id`. Reuses `app/permissions/gate.py::redact_args` for arg scrubbing (imported function-locally).

- [ ] **Step 1: Write the failing test**

```python
# tests/test_turn_stream.py  (append)
class _Msg:
    """Duck-typed AIMessage / ToolMessage stand-in."""
    def __init__(self, **kw):
        self.__dict__.update(kw)


def test_tool_start_from_ai_tool_calls():
    ai = _Msg(type="ai", id="m1",
              tool_calls=[{"id": "c1", "name": "read_file", "args": {"path": "a.py"}}])
    ev = TurnStream().on_state({"messages": [ai]})
    assert ev == [StreamEvent(kind="tool_start", id="c1", name="read_file", args="a.py")]


def test_tool_end_from_tool_message():
    tm = _Msg(type="tool", id="m2", tool_call_id="c1", name="read_file",
              status="success", content="728 lines\nmore")
    ev = TurnStream().on_state({"messages": [tm]})
    assert ev == [StreamEvent(kind="tool_end", id="c1", name="read_file",
                              status="success", preview="728 lines more")]


def test_seen_messages_not_re_emitted():
    ai = _Msg(type="ai", id="m1",
              tool_calls=[{"id": "c1", "name": "grep", "args": {"pattern": "x"}}])
    s = TurnStream()
    first = s.on_state({"messages": [ai]})
    second = s.on_state({"messages": [ai]})  # same message on the next values tick
    assert len(first) == 1 and second == []


def test_args_secret_is_redacted():
    ai = _Msg(type="ai", id="m1",
              tool_calls=[{"id": "c1", "name": "call", "args": {"api_key": "sk-secret"}}])
    ev = TurnStream().on_state({"messages": [ai]})
    assert "sk-secret" not in ev[0].args and ev[0].args != ""


def test_non_message_state_is_ignored():
    assert TurnStream().on_state({"todos": []}) == []
    assert TurnStream().on_state("nope") == []
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/test_turn_stream.py -v`
Expected: FAIL — `AttributeError: 'TurnStream' object has no attribute 'on_state'`.

- [ ] **Step 3: Write minimal implementation**

Add the `on_state` method to `TurnStream` (after `on_token`):

```python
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
```

Add these module-level helpers (after `_reasoning_delta`):

```python
# Single-line preview cap for a tool result (the full output is already capped at
# ingestion by nodes.py::_cap_tool_text; this is just the transcript teaser).
_PREVIEW_CHARS = 120


def _key(msg: Any) -> str:
    mid = getattr(msg, "id", None)
    return mid if isinstance(mid, str) and mid else f"obj:{id(msg)}"


def _format_args(args: Any) -> str:
    if not isinstance(args, dict) or not args:
        return ""
    # Function-local: keeps `import app.tui.turn_stream` torch/config-free.
    from app.permissions.gate import redact_args
    try:
        red = redact_args(args)
    except Exception:  # noqa: BLE001 — display must never raise
        red = args
    items = list(red.items())
    if len(items) == 1:  # e.g. read_file(a.py) — value alone reads cleaner
        s = _stringify(items[0][1])
        return s[:60] + ("…" if len(s) > 60 else "")
    parts = []
    for k, v in items:
        s = _stringify(v)
        parts.append(f"{k}={s[:40] + ('…' if len(s) > 40 else '')}")
    return ", ".join(parts)


def _stringify(v: Any) -> str:
    return v if isinstance(v, str) else repr(v)


def _preview(content: Any) -> str:
    if isinstance(content, list):
        content = " ".join(
            b.get("text", "") if isinstance(b, dict) else str(b) for b in content
        )
    s = str(content).strip().replace("\n", " ")
    return s[:_PREVIEW_CHARS] + ("…" if len(s) > _PREVIEW_CHARS else "")
```

- [ ] **Step 4: Run test to verify it passes**

Run: `uv run pytest tests/test_turn_stream.py -v`
Expected: PASS (10 tests total). Also `uv run mypy app` clean.

- [ ] **Step 5: Commit**

```bash
git add app/tui/turn_stream.py tests/test_turn_stream.py
git commit -m "$(printf 'feat(tui): TurnStream tool_start/tool_end from state diff + redaction\n\nCo-Authored-By: Claude Opus 4.8 (1M context) <noreply@anthropic.com>')"
```

---

### Task 3: `LiveTurn` widget + `TranscriptLog` commit helpers

**Files:**
- Modify: `app/tui/widgets.py`
- Modify: `app/tui/styles.tcss`
- Test: `tests/test_live_turn.py`

**Interfaces:**
- Produces:
  - `class LiveTurn(Static)` — `push_reasoning(text)`, `push_answer(text)`, `has_reasoning: bool`, `has_answer: bool`, `take_reasoning() -> str`, `take_answer() -> str`, `clear()`.
  - `TranscriptLog` new methods: `commit_reasoning(seconds: float)`, `commit_tool_start(name: str, args: str)`, `commit_tool_end(status: str, preview: str)`.
- Removes: `TranscriptLog.stream_token`, `TranscriptLog._extract_chunk_text`, and the `self._stream_buffer` field (dead — never painted). Grep confirms the only caller is `app/tui/app.py:1863`, rewired in Task 4.

- [ ] **Step 1: Write the failing test**

```python
# tests/test_live_turn.py
from __future__ import annotations

import pytest
from textual.app import App, ComposeResult

from app.tui.widgets import LiveTurn, TranscriptLog


class _Harness(App):
    def compose(self) -> ComposeResult:
        yield TranscriptLog(id="t")
        yield LiveTurn(id="l")


@pytest.mark.asyncio
async def test_liveturn_reasoning_then_take():
    async with _Harness().run_test() as pilot:
        live = pilot.app.query_one(LiveTurn)
        assert live.display is False
        live.push_reasoning("thinking…")
        assert live.has_reasoning and live.display is True
        assert live.take_reasoning() == "thinking…"
        assert not live.has_reasoning


@pytest.mark.asyncio
async def test_liveturn_answer_take_and_clear():
    async with _Harness().run_test() as pilot:
        live = pilot.app.query_one(LiveTurn)
        live.push_answer("Hel")
        live.push_answer("lo")
        assert live.has_answer
        assert live.take_answer() == "Hello"
        live.push_answer("x")
        live.clear()
        assert not live.has_answer and live.display is False


@pytest.mark.asyncio
async def test_transcript_commit_helpers_write_lines():
    async with _Harness().run_test() as pilot:
        log = pilot.app.query_one(TranscriptLog)
        # Should not raise and should write a line each (RichLog.lines grows).
        before = len(log.lines)
        log.commit_reasoning(4.0)
        log.commit_tool_start("read_file", "a.py")
        log.commit_tool_end("success", "728 lines")
        await pilot.pause()
        assert len(log.lines) > before


@pytest.mark.asyncio
async def test_stream_token_removed():
    # The dead buffer path is gone.
    assert not hasattr(TranscriptLog, "stream_token")
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/test_live_turn.py -v`
Expected: FAIL — `ImportError: cannot import name 'LiveTurn'`.

- [ ] **Step 3: Write minimal implementation**

In `app/tui/widgets.py`:

1. Add imports near the top (after the existing `from rich.markdown import Markdown`):

```python
from rich.text import Text
from textual.markup import escape as markup_escape
```

2. In `TranscriptLog.__init__`, delete `self._stream_buffer: str = ""`.

3. In `TranscriptLog.add_agent`, delete the line `self._stream_buffer = ""`.

4. Delete the whole `stream_token` method and the `_extract_chunk_text` staticmethod.

5. Add the commit helpers to `TranscriptLog` (place after `add_agent`):

```python
    def commit_reasoning(self, seconds: float) -> None:
        """Append the collapsed one-line reasoning summary to scrollback."""
        secs = max(1, round(seconds))
        self.write(f"[dim italic]⏿ thought for {secs}s[/dim italic]")

    def commit_tool_start(self, name: str, args: str) -> None:
        """Append the inline tool-call line (persists in scrollback)."""
        steel = active().secondary
        call = f"{name}({args})" if args else f"{name}()"
        self.write(f"[{steel}]⏺[/{steel}] {markup_escape(call)}")

    def commit_tool_end(self, status: str, preview: str) -> None:
        """Append the tool-result line under its call."""
        color = active().error if status == "error" else "dim"
        text = preview or ("error" if status == "error" else "done")
        self.write(f"  [{color}]⎿ {markup_escape(text)}[/{color}]")
```

6. Add the `LiveTurn` widget (place after `TranscriptLog`, before `SidePane`):

```python
class LiveTurn(Static):
    """The mutable in-progress-turn region: shows the single streaming span
    (reasoning OR answer) currently in flight. Finished spans commit into the
    TranscriptLog; this widget only ever holds the growing tail. Hidden when idle.

    Rendered as a Rich ``Text`` (not markup) so model/tool text containing '[' is
    never mis-parsed as console markup."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__("", *args, **kwargs)
        self._reasoning: str = ""
        self._answer: str = ""

    def on_mount(self) -> None:
        self.display = False

    @property
    def has_reasoning(self) -> bool:
        return bool(self._reasoning)

    @property
    def has_answer(self) -> bool:
        return bool(self._answer)

    def push_reasoning(self, text: str) -> None:
        self._reasoning += text
        self._render()

    def push_answer(self, text: str) -> None:
        self._answer += text
        self._render()

    def take_reasoning(self) -> str:
        r, self._reasoning = self._reasoning, ""
        self._render()
        return r

    def take_answer(self) -> str:
        a, self._answer = self._answer, ""
        self._render()
        return a

    def clear(self) -> None:
        self._reasoning = ""
        self._answer = ""
        self.display = False
        self.update("")

    def _render(self) -> None:
        if self._answer:
            self.display = True
            self.update(Text(self._answer))
        elif self._reasoning:
            self.display = True
            self.update(Text(self._reasoning, style="italic dim"))
        else:
            self.display = False
            self.update("")
```

In `app/tui/styles.tcss`, add (after the `#working` block):

```css
/* Live turn region: the streaming reasoning/answer tail, between the transcript
   and the working indicator. display:none when idle (no idle layout change). */
#live {
    height: auto;
    max-height: 10;
    padding: 0 2;
    background: $background;
    color: $foreground;
}
```

- [ ] **Step 4: Run test to verify it passes**

Run: `uv run pytest tests/test_live_turn.py -v`
Expected: PASS (4 tests). Also `uv run mypy app` clean.

- [ ] **Step 5: Commit**

```bash
git add app/tui/widgets.py app/tui/styles.tcss tests/test_live_turn.py
git commit -m "$(printf 'feat(tui): LiveTurn streaming region + TranscriptLog commit helpers\n\nCo-Authored-By: Claude Opus 4.8 (1M context) <noreply@anthropic.com>')"
```

---

### Task 4: Wire streaming into `app.py` (`_on_event` / `_drive` / phase indicator)

**Files:**
- Modify: `app/tui/app.py`
- Test: `tests/test_tui_streaming.py`

**Interfaces:**
- Consumes: `TurnStream` / `StreamEvent` (Task 1-2), `LiveTurn` + `TranscriptLog` commit helpers (Task 3), `WorkingIndicator.set_phase` (added here).
- Produces: rewired `_on_event`; new `_dispatch_stream_event`, `_commit_reasoning_if_open`, `_finalize_turn`, `_set_phase`; per-turn state `self._stream`, `self._reasoning_t0`, `self._answer_committed`. `WorkingIndicator.set_phase(label)` in `app/tui/widgets.py`.

- [ ] **Step 1: Write the failing test**

```python
# tests/test_tui_streaming.py
from __future__ import annotations

import pytest

from app.tui.widgets import LiveTurn, TranscriptLog
from tests.test_tui_snapshots import _SnapRunner  # reuse the deterministic stub


def _app():
    from app.tui.app import ZiroTUI
    return ZiroTUI(_SnapRunner(), initial_theme="carbon")


class _Chunk:
    type = "AIMessageChunk"
    def __init__(self, *, content="", reasoning=""):
        self.content = content
        self.additional_kwargs = {"reasoning_content": reasoning} if reasoning else {}


class _Msg:
    def __init__(self, **kw):
        self.__dict__.update(kw)


_AGENT = {"langgraph_node": "agent"}


@pytest.mark.asyncio
async def test_reasoning_then_answer_commits_summary_and_streams():
    from app.tui.turn_stream import TurnStream
    async with _app().run_test() as pilot:
        app = pilot.app
        app._stream = TurnStream()
        app._reasoning_t0 = None
        app._answer_committed = False
        app._on_event({"type": "token", "chunk": (_Chunk(reasoning="Deciding…"), _AGENT)})
        app._on_event({"type": "token", "chunk": (_Chunk(content="Here"), _AGENT)})
        await pilot.pause()
        log = app.query_one(TranscriptLog)
        live = app.query_one(LiveTurn)
        # reasoning collapsed into the transcript; answer now streaming in the live region
        assert any("thought for" in str(line) for line in log.lines)
        assert live.has_answer
        assert app._reasoning_t0 is None  # span closed when the answer began


@pytest.mark.asyncio
async def test_tool_events_commit_inline_feed():
    from app.tui.turn_stream import TurnStream
    async with _app().run_test() as pilot:
        app = pilot.app
        app._stream = TurnStream()
        app._reasoning_t0 = None
        app._answer_committed = False
        ai = _Msg(type="ai", id="m1",
                  tool_calls=[{"id": "c1", "name": "read_file", "args": {"path": "a.py"}}])
        tm = _Msg(type="tool", id="m2", tool_call_id="c1", name="read_file",
                  status="success", content="728 lines")
        app._on_event({"type": "state", "values": {"messages": [ai], "todos": [],
                                                    "active_tools": [], "usage": {}}})
        app._on_event({"type": "state", "values": {"messages": [ai, tm], "todos": [],
                                                    "active_tools": [], "usage": {}}})
        await pilot.pause()
        lines = " ".join(str(line) for line in app.query_one(TranscriptLog).lines)
        assert "read_file" in lines and "728 lines" in lines


@pytest.mark.asyncio
async def test_finalize_commits_streamed_answer_once():
    from app.cli.runner import TurnResult
    from app.tui.turn_stream import TurnStream
    async with _app().run_test() as pilot:
        app = pilot.app
        app._stream = TurnStream()
        app._reasoning_t0 = None
        app._answer_committed = False
        app._on_event({"type": "token", "chunk": (_Chunk(content="Final answer"), _AGENT)})
        await pilot.pause()
        app._finalize_turn(TurnResult(thread_id="t1", agent_id="researcher",
                                      reply="Final answer"))
        await pilot.pause()
        live = app.query_one(LiveTurn)
        lines = " ".join(str(line) for line in app.query_one(TranscriptLog).lines)
        assert not live.has_answer and live.display is False
        assert lines.count("Final answer") == 1  # not duplicated by the res.reply fallback


@pytest.mark.asyncio
async def test_finalize_falls_back_to_reply_when_nothing_streamed():
    from app.cli.runner import TurnResult
    from app.tui.turn_stream import TurnStream
    async with _app().run_test() as pilot:
        app = pilot.app
        app._stream = TurnStream()
        app._reasoning_t0 = None
        app._answer_committed = False
        app._finalize_turn(TurnResult(thread_id="t1", agent_id="researcher",
                                      reply="Guardrail refusal"))
        await pilot.pause()
        lines = " ".join(str(line) for line in app.query_one(TranscriptLog).lines)
        assert "Guardrail refusal" in lines
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/test_tui_streaming.py -v`
Expected: FAIL — `AttributeError` on `_finalize_turn` / mismatched `_on_event` behavior.

- [ ] **Step 3: Write minimal implementation**

In `app/tui/app.py`:

1. Add a module-level import near the top (torch-free): `import time`. Add to the widgets import block the `LiveTurn` name, and add `from app.tui.turn_stream import StreamEvent, TurnStream`.

```python
from app.tui.widgets import (
    ChatInput,
    CommandSuggestions,
    ContextMeter,
    HeaderBar,
    LiveTurn,          # NEW
    SidePane,
    StatusFooter,
    TranscriptLog,
    WorkingIndicator,
    read_total_tokens,
)
from app.tui.turn_stream import StreamEvent, TurnStream  # NEW (torch/config-free)
```

2. In `__init__`, add the per-turn fields (near `self._busy = False`):

```python
        # Live streaming (per turn): the TurnStream translator, the monotonic start
        # of the current reasoning span (None when none open), and whether any answer
        # text was committed this turn (drives the res.reply reconciliation fallback).
        self._stream: "TurnStream | None" = None
        self._reasoning_t0: "float | None" = None
        self._answer_committed: bool = False
```

3. In `compose`, mount `LiveTurn` directly under the transcript:

```python
                yield HeaderBar(id="header")
                yield TranscriptLog(id="transcript")
                yield LiveTurn(id="live")          # NEW: streaming tail
                # Above the chatbox: suggestions (when typing '/') and the loader.
                yield CommandSuggestions(
```

4. Replace the whole `_on_event` method with:

```python
    def _on_event(self, ev: dict) -> None:
        """Stream sink → incremental paint.

        The turn runs in an async worker on the app's event loop, so widget
        mutation is already on the UI thread — call the widgets directly. Raw
        token/state events are translated by the per-turn TurnStream into
        high-level display events (reasoning/answer/tool_start/tool_end).
        """
        stream = self._stream
        kind = ev.get("type")
        if kind == "token":
            if stream is None:
                return
            for se in stream.on_token(ev.get("chunk")):
                self._dispatch_stream_event(se)
        elif kind == "state":
            values = ev.get("values") or {}
            self.post_message(StateChanged(
                todos=values.get("todos", []),
                active_tools=values.get("active_tools", []),
                used_tokens=read_total_tokens(values),
            ))
            if stream is None:
                return
            for se in stream.on_state(values):
                self._dispatch_stream_event(se)
```

5. Add the dispatch + helpers (place right after `_on_event`):

```python
    def _dispatch_stream_event(self, se: "StreamEvent") -> None:
        """Apply one high-level display event, honouring commit boundaries so
        scrollback order matches the true reasoning ↔ tool ↔ answer interleave."""
        live = self.query_one(LiveTurn)
        log = self.query_one(TranscriptLog)
        if se.kind == "reasoning":
            if self._reasoning_t0 is None:
                self._reasoning_t0 = time.monotonic()
            live.push_reasoning(se.text)
            self._set_phase("Thinking…")
        elif se.kind == "answer":
            self._commit_reasoning_if_open(log, live)
            live.push_answer(se.text)
            self._set_phase("Responding…")
        elif se.kind == "tool_start":
            if live.has_answer:               # close an open answer span first
                log.add_agent(live.take_answer())
                self._answer_committed = True
            self._commit_reasoning_if_open(log, live)
            log.commit_tool_start(se.name, se.args)
            self._set_phase(f"Using {se.name}…")
        elif se.kind == "tool_end":
            log.commit_tool_end(se.status, se.preview)

    def _commit_reasoning_if_open(self, log: "TranscriptLog", live: "LiveTurn") -> None:
        if live.has_reasoning:
            elapsed = 0.0
            if self._reasoning_t0 is not None:
                elapsed = time.monotonic() - self._reasoning_t0
            live.take_reasoning()
            log.commit_reasoning(elapsed)
            self._reasoning_t0 = None

    def _finalize_turn(self, res: "TurnResult") -> None:
        """Commit the streamed turn to scrollback + reconcile with res.reply."""
        log = self.query_one(TranscriptLog)
        live = self.query_one(LiveTurn)
        self._commit_reasoning_if_open(log, live)
        if live.has_answer:
            log.add_agent(live.take_answer())
            self._answer_committed = True
        live.clear()
        # If nothing ever streamed as answer text (guardrail block, non-streaming
        # model, empty-reply fallback), commit the authoritative assembled reply so
        # the turn is never blank. When answer text DID stream, its committed spans
        # already equal res.reply — do not double-commit.
        if not self._answer_committed and res.reply:
            log.add_agent(res.reply)

    def _set_phase(self, label: str) -> None:
        try:
            self.query_one(WorkingIndicator).set_phase(f"{label}  ·  Ctrl+S to stop")
        except Exception:  # noqa: BLE001 — indicator not mounted / shutting down
            pass
```

6. In `_drive`, initialise the per-turn stream at the top (right after setting `self._turn_active = True`):

```python
        self._busy = True
        self._turn_active = True
        self._stream = TurnStream()
        self._reasoning_t0 = None
        self._answer_committed = False
        self.query_one(WorkingIndicator).start("Agent working…  ·  Ctrl+S to stop")
```

7. In `_drive`'s success branch, replace `self.query_one(TranscriptLog).add_agent(res.reply)` with `self._finalize_turn(res)`:

```python
        try:
            res = await self._submit_turn(human)
            self._finalize_turn(res)
            # F11: read the reply back aloud when voice is on (fail-open).
            if self._voice_on and self._voice_session is not None:
                await asyncio.to_thread(self._voice_session.speak, res.reply)
```

8. In `_drive`'s `except asyncio.CancelledError` branch, commit partial work before the "stopped" line:

```python
        except asyncio.CancelledError:
            # /stop or Ctrl+S cancelled the turn — keep any partial streamed work,
            # then report. (reset_langfuse as before.)
            live = self.query_one(LiveTurn)
            log = self.query_one(TranscriptLog)
            if live.has_answer:
                log.add_agent(live.take_answer())
            else:
                self._commit_reasoning_if_open(log, live)
            live.clear()
            log.write("[dim]■ stopped[/dim]")
            if self.runner is not None:
                self.runner.reset_langfuse()
```

9. In `_drive`'s `finally`, ensure the live region is cleared (after the existing modal cleanup) and drop the stream:

```python
        finally:
            self._busy = False
            self._turn_active = False
            self.post_message(BusyChanged(busy=False, turn_active=False))
            self._close_approval_modal()
            try:
                self.query_one(LiveTurn).clear()   # NEW: never leave a stale tail
            except Exception:  # noqa: BLE001
                pass
            self._stream = None
            # ... (rest unchanged: focus, deferred actions, drain, title timer)
```

In `app/tui/widgets.py`, add `set_phase` to `WorkingIndicator` (after `start`):

```python
    def set_phase(self, label: str) -> None:
        """Update the spinner's label mid-turn (Thinking… / Using X… / Responding…)."""
        self._label = label
        if self.display:
            self._tick()
```

- [ ] **Step 4: Run test to verify it passes**

Run: `uv run pytest tests/test_tui_streaming.py tests/test_live_turn.py tests/test_turn_stream.py -v`
Expected: PASS. Also `uv run mypy app` clean.

- [ ] **Step 5: Verify the torch-free shell guard still holds**

Run: `uv run pytest tests/test_instant_tui.py tests/test_tui_snapshots.py::test_demo_app_builds_torch_free -v`
Expected: PASS (top-level `import app.tui.app` + `build_demo_app()` stay torch-free — `turn_stream`'s `redact_args` import is function-local).

- [ ] **Step 6: Commit**

```bash
git add app/tui/app.py app/tui/widgets.py tests/test_tui_streaming.py
git commit -m "$(printf 'feat(tui): live reasoning/tool/answer stream in the transcript\n\nReplaces the static loader: reasoning streams dim then collapses, tool calls\nrender inline and persist, and the answer streams incrementally. Rendering-only\nover the astream events the runner already emits.\n\nCo-Authored-By: Claude Opus 4.8 (1M context) <noreply@anthropic.com>')"
```

---

### Task 5: Demo `ScriptedRunner` + snapshot baselines

**Files:**
- Modify: `app/tui/demo.py`
- Modify: `tests/test_tui_snapshots.py`
- Create (generated): `tests/__snapshots__/…` baselines

**Interfaces:**
- Consumes: everything from Tasks 1-4. The `ScriptedRunner.run_turn` scripts the new event shapes so `python -m app.tui.demo` (and `textual serve`) shows the live experience.

- [ ] **Step 1: Write the failing snapshot tests**

```python
# tests/test_tui_snapshots.py  (append)
class _StreamChunk:
    type = "AIMessageChunk"
    def __init__(self, *, content="", reasoning=""):
        self.content = content
        self.additional_kwargs = {"reasoning_content": reasoning} if reasoning else {}


class _StreamMsg:
    def __init__(self, **kw):
        self.__dict__.update(kw)


_AGENT_META = {"langgraph_node": "agent"}


def _seed_stream(app):
    from app.tui.turn_stream import TurnStream
    app._stream = TurnStream()
    app._reasoning_t0 = None
    app._answer_committed = False


def test_live_stream_midturn(snap_compare):
    async def run_before(pilot):
        app = pilot.app
        _seed_stream(app)
        app._on_event({"type": "token",
                       "chunk": (_StreamChunk(reasoning="Deciding which files to read"), _AGENT_META)})
        ai = _StreamMsg(type="ai", id="m1",
                        tool_calls=[{"id": "c1", "name": "read_file", "args": {"path": "app/tui/widgets.py"}}])
        tm = _StreamMsg(type="tool", id="m2", tool_call_id="c1", name="read_file",
                        status="success", content="728 lines")
        app._on_event({"type": "state", "values": {"messages": [ai], "todos": [],
                                                    "active_tools": ["fs:read_file"], "usage": {"total_tokens": 4200}}})
        app._on_event({"type": "state", "values": {"messages": [ai, tm], "todos": [],
                                                    "active_tools": ["fs:read_file"], "usage": {"total_tokens": 4600}}})
        app._on_event({"type": "token",
                       "chunk": (_StreamChunk(content="Here is what I found in the widget code"), _AGENT_META)})
        await pilot.pause()

    assert snap_compare(snap_app_factory(), terminal_size=(100, 30), run_before=run_before)


def test_live_stream_completed(snap_compare):
    from app.cli.runner import TurnResult

    async def run_before(pilot):
        app = pilot.app
        _seed_stream(app)
        ai = _StreamMsg(type="ai", id="m1",
                        tool_calls=[{"id": "c1", "name": "grep", "args": {"pattern": "stream_token"}}])
        tm = _StreamMsg(type="tool", id="m2", tool_call_id="c1", name="grep",
                        status="success", content="3 matches in 1 file")
        app._on_event({"type": "state", "values": {"messages": [ai], "todos": [],
                                                    "active_tools": ["fs:grep"], "usage": {}}})
        app._on_event({"type": "state", "values": {"messages": [ai, tm], "todos": [],
                                                    "active_tools": ["fs:grep"], "usage": {}}})
        app._on_event({"type": "token",
                       "chunk": (_StreamChunk(content="The buffer was never painted."), _AGENT_META)})
        app._finalize_turn(TurnResult(thread_id="t1", agent_id="researcher",
                                      reply="The buffer was never painted."))
        await pilot.pause()

    assert snap_compare(snap_app_factory(), terminal_size=(100, 30), run_before=run_before)
```

- [ ] **Step 2: Run to confirm they fail (no baseline yet)**

Run: `uv run pytest tests/test_tui_snapshots.py::test_live_stream_midturn tests/test_tui_snapshots.py::test_live_stream_completed -v`
Expected: FAIL — "no matching snapshot" / baseline missing.

- [ ] **Step 3: Script the new events in the demo runner**

In `app/tui/demo.py`, add duck-typed helpers and rewrite `ScriptedRunner.run_turn`'s event timeline:

```python
class _DemoChunk:
    type = "AIMessageChunk"
    def __init__(self, *, content="", reasoning=""):
        self.content = content
        self.additional_kwargs = {"reasoning_content": reasoning} if reasoning else {}


class _DemoMsg:
    def __init__(self, **kw):
        self.__dict__.update(kw)


_DEMO_AGENT = {"langgraph_node": "agent"}
```

```python
    async def run_turn(self, human, *, renderer, on_event=None):
        from app.cli.runner import TurnResult
        self.runs.append(human)
        if on_event is not None:
            for r in ("The user is asking about ", "the loader experience — ",
                      "let me check the widget code…"):
                on_event({"type": "token", "chunk": (_DemoChunk(reasoning=r), _DEMO_AGENT)})
                await asyncio.sleep(0.15)
            ai = _DemoMsg(type="ai", id="m1", tool_calls=[
                {"id": "c1", "name": "search_rag", "args": {"query": "loader"}}])
            base_state = {
                "todos": [
                    {"content": "Search the corpus", "status": "done"},
                    {"content": "Summarize findings", "status": "in_progress"},
                    {"content": "Draft reply", "status": "pending"},
                ],
                "active_tools": ["rag:search_rag", "webfetch:web_fetch"],
            }
            on_event({"type": "state", "values": {**base_state, "messages": [ai],
                                                  "usage": {"total_tokens": 6200}}})
            await asyncio.sleep(0.2)
            tm = _DemoMsg(type="tool", id="m2", tool_call_id="c1", name="search_rag",
                          status="success", content="12 passages found")
            on_event({"type": "state", "values": {**base_state, "messages": [ai, tm],
                                                  "usage": {"total_tokens": 6600}}})
            await asyncio.sleep(0.2)
            for tok in ("Here ", "is ", "what ", "I ", "found, ", "with ", "sources."):
                on_event({"type": "token", "chunk": (_DemoChunk(content=tok), _DEMO_AGENT)})
                await asyncio.sleep(0.12)
        return TurnResult(thread_id=self.thread_id, agent_id="researcher",
                          reply="Here is what I found, with sources.")
```

- [ ] **Step 4: Generate the baselines and re-run**

Run: `uv run pytest tests/test_tui_snapshots.py --snapshot-update`
Then: `uv run pytest tests/test_tui_snapshots.py -v`
Expected: PASS — new baselines created; the pre-existing idle/sidepane/meter/modal baselines are unchanged (LiveTurn is `display:none` when idle). Inspect the two new SVGs to confirm the mid-stream frame shows `⏿ thought`, `⏺ read_file(...)`, `⎿ 728 lines`, and the streaming answer in the live region; the completed frame shows the committed feed + the final `agent` markdown block with no live region.

- [ ] **Step 5: Confirm the demo still builds torch-free**

Run: `uv run pytest tests/test_tui_snapshots.py::test_demo_app_builds_torch_free -v`
Expected: PASS.

- [ ] **Step 6: Commit**

```bash
git add app/tui/demo.py tests/test_tui_snapshots.py tests/__snapshots__
git commit -m "$(printf 'test(tui): demo scripts the live stream + snapshot baselines\n\nCo-Authored-By: Claude Opus 4.8 (1M context) <noreply@anthropic.com>')"
```

---

### Task 6: Docs + full verification sweep

**Files:**
- Modify: `CLAUDE.md`

**Interfaces:** none (documentation + verification only).

- [ ] **Step 1: Document the feature in CLAUDE.md**

Add a short subsection near the "Reactive TUI State + UI Peek" section:

```markdown
### Live Turn Streaming (TUI)

The TUI streams a turn as it happens instead of showing a static
`Agent working…` loader then dumping the whole reply. `app/tui/turn_stream.py`'s
`TurnStream` (pure, per-turn) translates the runner's raw `token`/`state` astream
events into high-level display events — reasoning/answer deltas (filtered to the
`"agent"` node) and `tool_start`/`tool_end` (from diffing `values["messages"]`).
`app/tui/app.py::_on_event` dispatches them: reasoning + answer stream into the
mutable `LiveTurn` widget (`app/tui/widgets.py`), while finished spans commit into
the append-only `TranscriptLog` at each boundary — reasoning collapses to a
`⏿ thought for Ns` line, tool calls render inline as `⏺ name(args)` / `⎿ preview`
(persist), and the final answer commits as Markdown. `_finalize_turn` reconciles
with the authoritative `res.reply` so a guardrail block / non-streaming / empty
turn is never blank. TUI-only; the REPL + headless paths (`on_event=None`) are
unchanged. See `docs/superpowers/specs/2026-07-05-live-turn-streaming-design.md`.
```

- [ ] **Step 2: Full verification sweep**

Run: `uv run pytest tests/test_turn_stream.py tests/test_live_turn.py tests/test_tui_streaming.py tests/test_tui_snapshots.py tests/test_instant_tui.py -v`
Then the broader TUI + runner suites: `uv run pytest tests/test_tui.py tests/test_tui_reactive.py tests/test_runner.py -v`
Then: `uv run mypy app`
Expected: all green apart from the known pre-existing noise (`test_launch_sync` — revert `.vscode/launch.json` if dirty; the `pageup` Pilot flake passes standalone).

- [ ] **Step 3: Commit**

```bash
git add CLAUDE.md
git commit -m "$(printf 'docs: live turn streaming in the TUI (CLAUDE.md)\n\nCo-Authored-By: Claude Opus 4.8 (1M context) <noreply@anthropic.com>')"
```

---

## Self-Review

**Spec coverage:**
- Goal 1 (stream the answer) → Tasks 1 (`answer` events), 3 (`LiveTurn`), 4 (dispatch + `_finalize_turn`). ✓
- Goal 2 (persistent inline tool feed, name+args+result) → Tasks 2 (`tool_start`/`tool_end` + redaction/preview), 3 (`commit_tool_start`/`commit_tool_end`), 4 (dispatch). ✓
- Goal 3 (reasoning live then collapse) → Tasks 1 (`reasoning` events), 3 (`push_reasoning`/`commit_reasoning`), 4 (`_commit_reasoning_if_open` + timing). ✓
- Goal 4 (honest phase indicator) → Task 4 (`set_phase` + `_set_phase`). ✓
- Node filtering / summarizer + subagent exclusion → Task 1 (`_AGENT_NODE`) with a test. ✓
- Tool diffing by id / no re-emit → Task 2 with a test. ✓
- Redaction + truncation → Task 2 (`_format_args` via `redact_args`, `_preview`). ✓
- Edge cases: cancel (Task 4 step 8), guardrail/empty reconciliation (Task 4 `_finalize_turn` + test), reasoning-off models (Task 1 graceful fallback + test). ✓
- Testing: unit (Tasks 1-2), widget (Task 3), app wiring (Task 4), demo + snapshots (Task 5). ✓
- Torch-free guard preserved → Task 4 step 5, Task 5 step 5. ✓

**Placeholder scan:** No TBD/TODO/"handle edge cases"; every code step shows complete code. The one genuine unknown (exact reasoning field key) is implemented defensively (checks both candidate keys + content-block fallback + graceful empty) rather than deferred.

**Type consistency:** `StreamEvent`/`TurnStream.on_token`/`on_state` signatures match across Tasks 1-2 and their consumers in Task 4. `LiveTurn` methods (`push_reasoning`/`push_answer`/`take_reasoning`/`take_answer`/`has_reasoning`/`has_answer`/`clear`) and `TranscriptLog` commit helpers (`commit_reasoning`/`commit_tool_start`/`commit_tool_end`) are defined in Task 3 and used with identical names/signatures in Task 4. `WorkingIndicator.set_phase(label)` defined and called consistently. `_finalize_turn(res)` takes a `TurnResult` in Task 4 and Task 5's test.
