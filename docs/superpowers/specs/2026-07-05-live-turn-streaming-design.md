# Live Turn Streaming — Reasoning, Tool Activity & Streamed Answer (TUI)

**Date:** 2026-07-05
**Status:** Design — approved shape, pending spec review
**Scope:** Textual TUI only (`ziro` / `python -m app.main`). The `--no-tui` rich
REPL and the headless `-p` / `chat_once` paths are explicitly out of scope.

## Relationship to prior work

This **supersedes N3 / Phase C** of the earlier chat-experience effort
(`docs/superpowers/specs/2026-07-05-chat-experience-design.md` §N3;
`docs/superpowers/plans/2026-07-05-chat-experience.md` Phase C), which was never
implemented and was deliberately minimal — it deferred the reasoning trace and
showed tool activity only as a working-indicator label plus a compact
"used N tools" summary line. This spec delivers the fuller experience the user
asked for: a **live reasoning stream that collapses**, a **persistent inline tool
feed** (`⏺ name(args)` / `⎿ preview`), and the **streamed answer**. Phases A (N1,
thread title) and B (N2, sticky-thread agent switch) of that prior effort already
shipped and are untouched here. A key implementation difference: the prior Phase C
enriched `TurnRunner._invoke` to emit `tool_call`/`tool_result` events; this design
leaves `_invoke` untouched and derives all display events in the TUI via the pure
`TurnStream` translator (token content + `values` message diffing).

## Problem

During a turn the TUI shows only a generic `Agent working…` spinner, then the
entire reply appears at once when the turn finishes. The user sees no reasoning,
no tool activity, and no incremental answer — the experience reads as "stuck on a
loader," and the answer arrives as one late block.

The plumbing to fix this already exists and is unused:

- `TurnRunner._invoke` (`app/cli/runner.py`) already drives the graph with
  `graph.astream(stream_mode=["messages", "values"])` and emits two events to the
  TUI: `{"type": "token", "chunk": (msg, metadata)}` and
  `{"type": "state", "values": <full state>}`.
- The TUI's `_on_event` (`app/tui/app.py`) routes `token` →
  `TranscriptLog.stream_token()` and `state` → a `StateChanged` message.
- **The gap:** `TranscriptLog.stream_token()` (`app/tui/widgets.py`) only appends
  each token to `self._stream_buffer` — **it never paints it.** Then at turn end
  `_drive` calls `add_agent(res.reply)`, which discards the buffer and writes the
  whole reply as Markdown at once. So tokens are streamed from the graph but never
  shown, and there is no surface for reasoning or per-tool-call activity.

So this is a **rendering** feature, not a graph feature. No graph topology or
`AgentState` change — the same discipline as the F16 context meter and F26
instant-shell work.

## Goals

1. **Stream the answer live** — the reply appears incrementally as the model
   produces it, instead of as one block at the end.
2. **Show tool activity live and persistently** — each tool call renders inline
   in the transcript as it happens (Claude-Code-style feed) and stays in
   scrollback: `⏺ name(args)` then `⎿ <result preview>`. Detail level = tool name
   + key args + a short, redacted result preview.
3. **Show reasoning live, then collapse** — reasoning/thinking tokens stream in a
   dim region while the model thinks; once the answer (or a tool call) begins, the
   region collapses to a one-line `⏿ thought for Ns` summary committed to
   scrollback.
4. **Honest phase indicator** — the spinner label reflects the current phase
   (`Thinking… / Using <tool>… / Responding…`) rather than a static string.

### Non-goals (YAGNI)

- Re-expanding a *past* turn's collapsed reasoning from scrollback. The full
  reasoning was visible live as it streamed; the committed summary is a static
  one-liner. (Possible later follow-up: a `/reasoning` reprint or a keybinding —
  not in this scope.)
- Any change to the `--no-tui` REPL, headless `-p`, or the `chat_once` JSON
  contract.
- Collapsing the tool feed — the user chose "persists," so tool lines stay.

## Constraint that drives the design

`RichLog` (the base class of `TranscriptLog`) is **append-only** — it cannot
re-render an already-written line. A live-streaming answer re-flows its paragraph
on every token, which append-only cannot express. Therefore the mutable,
re-rendering content must live in a *separate* widget; only *finished* content is
committed into the append-only `TranscriptLog`.

## Chosen approach — Live region + RichLog scrollback

Add one new mutable widget (`LiveTurn`) that renders only the **currently
streaming tail** (one reasoning span, or one answer span, at a time). Finished
content commits into the existing `TranscriptLog`. This keeps the battle-tested
follow-the-bottom scroll logic and the SVG snapshot baselines intact for all
committed history, and isolates every streaming concern to one new widget plus a
pure translator.

Rejected alternatives:

- **Full widget-per-turn transcript rewrite** (replace RichLog with a
  `VerticalScroll` of per-turn widgets, reasoning as a real `Collapsible`). Most
  Claude-like and gives permanent expand/collapse, but a large rewrite of a core
  surface — must re-implement the tuned scroll behavior and regenerate every
  snapshot baseline. Higher regression risk for a nice-to-have (persistent
  expand). Rejected.
- **Stream straight into RichLog** (append tokens directly). Smallest diff, but
  append-only fragments the answer — each chunk a separate log entry, markdown
  breaks mid-stream. Trades the loader for a garbled stream. Rejected.

## Components

### 1. `app/tui/turn_stream.py` — `TurnStream` (new, pure, testable)

One instance per turn. Converts the runner's raw astream events into clean,
high-level display events. No Textual import — unit-testable with plain dicts.

Cross-event state it holds:

- `_seen_ids: set[str]` — message ids already turned into tool events (for
  diffing the `values` stream).
- `_pending_tools: dict[str, ToolCallInfo]` — tool calls seen (by `tool_call_id`)
  awaiting their `ToolMessage`, so `tool_end` can be matched to `tool_start`.

Public surface:

```python
class TurnStream:
    def on_token(self, chunk) -> list[StreamEvent]: ...   # (msg, metadata) tuple
    def on_state(self, values: dict) -> list[StreamEvent]: ...
```

`StreamEvent` is a small tagged record (a dataclass or a `{"kind": ...}` dict);
kinds:

| kind | fields | source |
|---|---|---|
| `reasoning` | `text` | `on_token`, `node=="agent"`, reasoning content on the chunk |
| `answer` | `text` | `on_token`, `node=="agent"`, visible answer delta |
| `tool_start` | `id, name, args` | `on_state` diff: new `AIMessage.tool_calls` |
| `tool_end` | `id, name, status, preview` | `on_state` diff: new `ToolMessage` |

(The `state` event itself — todos / active_tools / usage — is dispatched by the
TUI directly to the existing `StateChanged` path and does not need a
`TurnStream` event.)

Correctness rules:

- **Node filter:** only `metadata.get("langgraph_node") == "agent"` tokens become
  `reasoning`/`answer`. The compaction summarizer streams under `"compaction"`
  (dropped); subagents run in a separate nested graph invocation, so their tokens
  never appear in this astream at all.
- **Answer text extraction** reuses the existing `_extract_chunk_text` logic
  (string content, or list-of-blocks with `type == "text"`).
- **Reasoning extraction** reads the reasoning delta off the chunk. Exact field
  from OpenRouter-via-`langchain_openai` is verified against real streamed output
  during implementation — candidates: `additional_kwargs["reasoning_content"]`,
  `additional_kwargs["reasoning"]`, or a content block of type
  `reasoning`/`thinking`. **Graceful fallback:** if no reasoning field is found,
  no `reasoning` events fire — never an error; answer/tools unaffected. Models
  with reasoning effort off simply never emit reasoning.
- **Tool diffing** is order-preserving and id-based (not fragile
  `tool_call_chunks` parsing): each `on_state` compares `values["messages"]`
  against `_seen_ids`; a newly-seen `AIMessage` with `tool_calls` yields one
  `tool_start` per call; a newly-seen `ToolMessage` yields a `tool_end` matched by
  `tool_call_id`.
- **Redaction / truncation:** `tool_start.args` (a dict) is scrubbed with the
  existing `app/permissions/gate.py::redact_args` helper (masks secret-looking
  keys, truncates long values) before being formatted into the `name(args)`
  line. `tool_end.preview` is a plain string (the `ToolMessage` content), so it
  is just truncated to a short single-line cap (~120 chars, newlines collapsed) —
  the full output is already capped at ingestion by `_cap_tool_text`. Neither a
  secret nor a huge blob lands in the transcript.

### 2. `app/tui/widgets.py` — `LiveTurn` (new widget)

A mutable `Static` (or a thin `Vertical` wrapper) mounted between
`TranscriptLog` and `WorkingIndicator`. `display=False` when idle. Holds at most
one active span at a time:

- a reasoning buffer, rendered dim/italic, or
- an answer buffer, rendered as plain text (no markdown re-parse per token — the
  final committed block is the markdown-rendered one).

Capped max-height with internal follow-the-bottom scroll so a long stream never
pushes the input off-screen. Methods: `push_reasoning(text)`,
`push_answer(text)`, `take_reasoning() -> str`, `take_answer() -> str`,
`clear()`.

### 3. `app/tui/widgets.py` — `TranscriptLog` commit helpers (extend)

New append helpers that reuse the existing follow-the-bottom `write`:

- `commit_reasoning(seconds: float)` → writes a dim `⏿ thought for Ns` line.
- `commit_tool_start(name: str, args: str)` → writes `⏺ name(args)`.
- `commit_tool_end(status: str, preview: str)` → writes `  ⎿ preview` (styled by
  ok/error).

`stream_token`/`_stream_buffer` (the dead buffer) is removed — its job moves to
`LiveTurn`. `add_agent(text)` stays as the final-answer committer (markdown), and
is the reconciliation fallback.

### 4. `app/tui/app.py` — `_on_event` + `_drive` (rewire)

- `_drive` creates a fresh `TurnStream` at the start of each turn and stores it on
  the app for the duration.
- `_on_event`:
  - `type == "token"` → `for ev in stream.on_token(chunk)`: dispatch (below).
  - `type == "state"` → post the existing `StateChanged`, **and**
    `for ev in stream.on_state(values)`: dispatch tool events.
- Dispatch of high-level events, applying the commit boundaries:
  - `reasoning` → `LiveTurn.push_reasoning`; ensure phase = Thinking.
  - `answer` → if a reasoning span is open, first commit it
    (`commit_reasoning(elapsed)`, `LiveTurn.clear()`); then
    `LiveTurn.push_answer`; phase = Responding.
  - `tool_start` → if an answer span is open, commit it as markdown
    (`add_agent(LiveTurn.take_answer())`); if a reasoning span is open, commit its
    summary; `LiveTurn.clear()`; then `commit_tool_start`; phase = Using `<name>`.
  - `tool_end` → `commit_tool_end`.
- **Turn end (`_drive` finally / success):** commit any open answer span; if
  nothing was ever committed as answer text this turn, commit `res.reply` (the
  authoritative `collect_turn_reply` assembly) so the turn is never blank; clear
  `LiveTurn`; drop the `TurnStream`.
- **`WorkingIndicator`** label is set from the current phase so there's honest
  motion even before the first token.

## Data flow

```
graph.astream(["messages","values"])
        │
        ▼
TurnRunner._invoke  ──emit──▶  _on_event(ev)          [app/tui/app.py]
   {"type":"token","chunk":(msg,meta)}   │
   {"type":"state","values":{…}}         ▼
                              TurnStream.on_token / on_state   [pure]
                                         │  → [reasoning|answer|tool_start|tool_end]
                                         ▼
                       ┌─────────────────┴─────────────────┐
                 live tail                            committed history
                 LiveTurn (mutable)   ──boundary──▶   TranscriptLog (append-only)
                                                       ⏿ thought for Ns
                                                       ⏺ tool(args) / ⎿ preview
                                                       final markdown answer
```

Resulting scrollback for a `reason → tools → answer` turn:

```
you
> …

⏿ thought for 4s
⏺ read_file(app/tui/widgets.py)
  ⎿ 728 lines
⏺ grep("stream_token", app/tui)
  ⎿ 3 matches in 1 file

agent
<final markdown answer>
```

## Error handling & edge cases

- **Stop / Ctrl+S (`CancelledError`):** in `_drive`'s existing cancel branch,
  commit whatever is in `LiveTurn` as-is (partial work not lost), then clear —
  alongside the existing approval-modal cleanup and `reset_langfuse`.
- **Guardrail block:** the blocked path makes no agent LLM call, so no stream
  events fire; commit `res.reply` (the refusal) as today.
- **Empty-reply fallback / reprompt:** handled by the turn-end reconciliation —
  if nothing streamed as answer, `res.reply` (which carries the fallback message)
  is committed.
- **Reasoning-off models:** no reasoning events; feed is tool lines + answer.
- **Interleaved answer/tool spans:** each contiguous answer span commits as its
  own markdown block when a tool interrupts it; the concatenation matches
  `collect_turn_reply`. Common case (single answer at the end) = one block.
- **Mid-turn approval / clarify modals:** unchanged; they pause the stream and it
  resumes after the human responds.
- **Voice:** unchanged — speaks the final `res.reply`.

## Testing

- **`TurnStream` unit tests** (no Textual): canned `token`/`state` dicts assert
  emitted events — node filtering drops `compaction` tokens; tool diffing pairs
  `tool_start`/`tool_end` by id; reasoning detection + graceful no-field fallback;
  args/preview redaction via `redact_args`.
- **`LiveTurn` / `TranscriptLog` widget tests:** push→take buffer behavior; commit
  helpers write the expected styled lines; commit-boundary sequencing (reasoning
  span closes on first answer/tool; answer span closes on tool/turn-end).
- **Demo + snapshots:** extend `app/tui/demo.py`'s torch-free `ScriptedRunner` to
  script reasoning/tool/answer events; add/refresh `pytest-textual-snapshot`
  baselines (`tests/test_tui_snapshots.py`) for (a) a mid-stream frame with the
  live region active and (b) a completed-turn frame with the committed feed.
  Regenerate with `pytest tests/test_tui_snapshots.py --snapshot-update`.

## Files touched

| File | Change |
|---|---|
| `app/tui/turn_stream.py` | **new** — `TurnStream` translator + `StreamEvent` |
| `app/tui/widgets.py` | **new** `LiveTurn`; `TranscriptLog` commit helpers; remove dead `stream_token`/`_stream_buffer` |
| `app/tui/app.py` | rewire `_on_event`/`_drive`; per-turn `TurnStream`; phase-aware `WorkingIndicator` label; mount `LiveTurn` |
| `app/tui/demo.py` | `ScriptedRunner` scripts reasoning/tool/answer events |
| `tests/test_tui_snapshots.py` + baselines | new/updated snapshots |
| `tests/…` | new `TurnStream` + widget unit tests |

No changes to `app/graph/*`, `AgentState`, `TurnRunner`'s event contract, the
REPL, or headless paths.
