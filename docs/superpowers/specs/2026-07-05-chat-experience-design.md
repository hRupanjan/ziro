# Chat Experience — Thread Title, Sticky-Thread Agent Switch, Streaming + Tool Activity

**Date:** 2026-07-05
**Status:** Approved design, fast-mode
**Branch:** `feature/first-run-onboarding`

Three independent TUI-experience findings, one spec, three phases.

## N1 — Show the generated thread title in the status bar

**Problem:** `StatusFooter` shows `runner.thread_id` (raw `ribhu_default_a3f9c2d1`)
though we now generate AI titles into the threads index.

**Design:**
- New helper `ZiroTUI._thread_display(thread_id: str) -> str`: function-local
  `from app.onboarding.threads_index import load_index`; returns the entry's
  `title` if non-empty, else `…{thread_id[-8:]}` (never the full raw id).
  Config-free, never raises (missing/corrupt index → the id-suffix fallback).
- `_refresh_footer` passes `thread=self._thread_display(self.runner.thread_id)`
  instead of the raw id.
- **Async-title refresh:** the LLM title lands ~1-2s after the first turn (fire-
  and-forget in `run_turn`). `_drive`'s turn-end schedules a single
  `self.set_timer(2.5, self._refresh_footer)` so the generated name appears
  without waiting for the next turn. (Idempotent — a no-op if the title is
  still the fallback.)
- REPL unaffected (its banner already prints the id for copy-paste resume).

## N2 — Agent switch keeps the thread; memory follows the conversation

**Problem:** `switch_agent`/`rebuild_for_agent` mint a fresh thread_id, so
changing agent throws away the conversation. User wants the thread + history to
persist and the new agent to share the thread's memory.

**Design — memory scope bound to the thread:**
- `TurnRunner.switch_agent` and `ChatSession.rebuild_for_agent` **stop minting a
  new thread_id** — keep `self.thread_id`; rebuild only the graph (new profile:
  persona, model, tools, MCP, guardrails). `/thread new` and `clear_thread`
  still mint fresh threads (unchanged).
- **`memory_scope`** — the agent that *created* the thread, recovered from the
  thread_id. New helper `app/onboarding/threads_index.py::owner_agent(thread_id)
  -> str | None` reuses the existing `_parse_thread_id(tid, known_agent_ids)`
  (already handles underscore-bearing ids via longest-first known-id matching);
  returns the embedded agent or None.
- Config builders (`TurnRunner._build_config`, `ChatSession._make_config`) add
  `configurable["memory_scope"] = owner_agent(self.thread_id) or self.profile.agent_id`.
- `app/graph/nodes.py`: `load_memories` (line ~149) and the `save_memory` tool
  (line ~614) resolve the scope as `cfg.get("memory_scope") or cfg.get("agent_id", <default>)`.
- **Backward-compatible:** for any thread never switched, the thread_id embeds
  the current agent, so `owner_agent(tid) == agent_id == memory_scope` — byte-
  identical behavior. A switched thread keeps its original scope; a genuinely
  unparseable id falls back to the live agent_id (today's behavior).
- **Resume survives restart:** `memory_scope` is re-derived from the persistent
  thread_id every `_build_config`/`_make_config`, so no new persisted state.
- **Threads index:** `record_turn` keeps writing the *current* agent, so
  `/thread` resume restores the agent the user last used in that thread (correct
  — resume should land where they left off).
- The footer's agent label updates to the new agent (already via `_refresh_footer`
  on switch); the thread label (N1) stays the same title.

## N3 — Stream the answer + show live tool activity

**Streaming (draw the buffer that already exists):**
- Token streaming is fully plumbed (`_invoke` astream → `_on_event` "token" →
  `TranscriptLog.stream_token`), but `stream_token` only accumulates into an
  invisible `_stream_buffer` and `add_agent(reply)` renders the whole reply at
  the end. Fix: a dedicated `StreamingReply` widget (`Static`, `display=False`)
  mounted between the transcript and the working indicator. `stream_token`
  appends to the buffer AND updates the widget as **plain text**, throttled to
  ~10fps (a `set_interval(0.1, …)` repaint tick started on first token, stopped
  at turn end) so per-token Markdown cost is avoided. On turn end, `add_agent`
  commits the final reply to the transcript as proper Markdown and the streaming
  widget clears + hides. A cancelled/errored turn also clears it (in `_drive`'s
  finally).
- Autoscroll: the streaming widget grows at the bottom; follow only when the
  user is already at the bottom (reuse the transcript's follow rule).

**Live tool activity:**
- `runner._invoke` enriches the stream: on a `("messages", (msg, meta))` chunk
  whose `msg` is an `AIMessage` carrying `tool_calls`, emit
  `{"type": "tool_call", "name": <tool>}` per call; on a `ToolMessage` chunk,
  emit `{"type": "tool_result", "name": <msg.name>}`. Token chunks still emit
  `{"type":"token",...}` as today. (Defensive extraction — never raises; a chunk
  that isn't a recognizable message just flows through the token path.)
- `_on_event` handles the two new kinds: `tool_call` → set the working indicator
  to `⚙ calling {name}…` and append `{name}` to a per-turn `self._turn_tools`
  list; `tool_result` → (optional) flip to `✓ {name}`. `_drive` resets
  `self._turn_tools = []` at turn start and, on success, writes a compact
  `[dim]✓ used N tools: a, b, c[/dim]` line into the transcript when the list is
  non-empty (nothing when the turn used no tools).
- Headless (`-p`/`chat_once`) passes `on_event=None` → the astream branch and
  the enrichment never run; JSON contract unchanged.
- **Out of scope** (per user selection): reasoning-trace block, elapsed timer.

## Testing

- N1: `_thread_display` returns title when indexed, id-suffix otherwise, never
  raises on missing/corrupt index; footer shows the title after a stubbed turn +
  timer fire.
- N2: `owner_agent` parses `{user}_{agent}_{hex}` (incl. underscore-bearing
  user/agent) and returns None on garbage; `switch_agent`/`rebuild_for_agent`
  keep thread_id + history (thread_id unchanged after switch); `_build_config`/
  `_make_config` set `memory_scope` = creating agent; a switched thread's
  `load_memories`/`save_memory` use the original scope (unit test on the node
  resolution: `memory_scope` beats `agent_id`); un-switched thread == today
  (memory_scope == agent_id). `/thread new` after a switch mints a new scope.
- N3: `stream_token` paints the widget incrementally (buffer drawn, not just
  accumulated); turn end commits Markdown + clears the widget; `_invoke` emits
  `tool_call`/`tool_result` for AIMessage-with-tool_calls / ToolMessage chunks
  (stubbed astream); `_drive` writes the tool-summary line only when tools ran;
  cancelled turn clears the streaming widget; headless emits no events.
- Snapshot: a new baseline for the streaming widget mid-stream (deterministic
  buffer) + the tool-summary line; existing baselines unaffected when idle.
- Full sweep + `mypy app` green; torch/config-free guards hold.

## Phases (fast batches)
- **Phase A (N1):** thread-title display + async refresh. Small.
- **Phase B (N2):** sticky-thread agent switch + memory_scope. Careful — touches
  memory semantics; backward-compat test is load-bearing.
- **Phase C (N3):** streaming widget + tool-activity events. Largest.
