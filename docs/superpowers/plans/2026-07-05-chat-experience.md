# Chat Experience — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: subagent-driven-development or executing-plans. Steps use checkbox (`- [ ]`) syntax.

**Goal:** thread title in the status bar; agent switch keeps the thread with memory-follows-conversation; stream the answer + show live tool activity.

**Spec:** `docs/superpowers/specs/2026-07-05-chat-experience-design.md`
**Branch:** `feature/first-run-onboarding`. Three phases, run sequentially (A→B→C; they share `app.py`/`runner.py` so cannot parallelize), review gate each.

## Global Constraints
- `import app.main`, `import app.tui.app`, `app/tui/screens/*`, `app/onboarding/*` stay torch/config-free (subprocess guards). New threads_index helper (`owner_agent`) must NOT import config (it may import `app.core.agent_profiles` for the known-id list — that's config-free since Task-4 lazification; verify).
- Backward-compat is load-bearing for N2: an un-switched thread must produce `memory_scope == agent_id` (identical behavior).
- Headless (`on_event=None`) path unchanged; JSON contract intact.
- Known pre-existing failures: `test_launch_sync` (revert `.vscode/launch.json`), Pilot timing flakes (`test_pageup…`, `test_turn_error…`) — pass standalone.
- Windows: `uv run pytest …`, `uv run mypy app`. Commits: conventional prefix + `Co-Authored-By: Claude Fable 5 <noreply@anthropic.com>`.

---

### Phase A — Thread title in the status bar (one commit)

**Files:** `app/tui/app.py` (`_thread_display` new, `_refresh_footer`, `_drive` turn-end timer); tests: `tests/test_tui.py`.

- [ ] RED: Pilot test — stub runner with `thread_id="u_default_deadbeef"`; seed the threads index (via `ZIRO_WORKSPACE` tmp fixture) with that id titled "Weekly Plan"; call `_refresh_footer`; assert `store.thread == "Weekly Plan"`. Second test: no index entry → `store.thread` ends with `deadbeef` (id-suffix), not the raw full id.
- [ ] Implement `_thread_display(self, thread_id)` (function-local `load_index`, try/except → `f"…{thread_id[-8:]}"`), use it in `_refresh_footer`'s `SessionSwitched(thread=…)`. In `_drive`'s finally (after the deferred-action drain), add `self.set_timer(2.5, self._refresh_footer)` so an async-generated title appears (only when a runner exists; guard).
- [ ] GREEN + `uv run pytest tests/test_tui.py tests/test_tui_reactive.py -v`; `uv run mypy app` clean.
- [ ] Commit: `feat(tui): show the generated thread title in the status bar`.

---

### Phase B — Sticky-thread agent switch + memory scope (one commit)

**Files:** `app/onboarding/threads_index.py` (`owner_agent` new), `app/cli/runner.py` (`switch_agent`, `_build_config`), `app/commands/session.py` (`rebuild_for_agent`, `_make_config`), `app/graph/nodes.py` (memory-scope resolution, 2 sites); tests: `tests/test_onboarding_threads_index.py`, `tests/test_runner.py`, `tests/test_commands.py`/`tests/test_nodes.py`.

- [ ] RED tests:
  1. `owner_agent("ribhu_researcher_docker_aaaa0001")` → `"researcher_docker"` (underscore-bearing agent via known-id match); `owner_agent("u_default_bbbb0002")` → `"default"`; `owner_agent("garbage")` → `None`. (Uses the real bundled agent ids.)
  2. `TurnRunner.switch_agent` keeps `thread_id` (build a runner-like stub or reuse the existing switch test pattern — assert `thread_id` UNCHANGED across the switch, was previously regenerated).
  3. `_build_config`/`_make_config` include `configurable["memory_scope"]` = `owner_agent(thread_id) or profile.agent_id`.
  4. Node resolution: a config with `memory_scope="agentA"` + `agent_id="agentB"` → `load_memories` called with `agentA` (monkeypatch `load_memories` to record the agent arg); with no `memory_scope` → falls back to `agent_id` (today's behavior).
- [ ] Implement:
  - `threads_index.owner_agent(thread_id) -> str | None`: `from app.core.agent_profiles import all_agent_profiles` (config-free), `_parse_thread_id(thread_id, [p.agent_id for p in all_agent_profiles()])` → return the agent or None; wrap in try/except → None.
  - `TurnRunner.switch_agent`: delete the `self.thread_id = f"{...}"` line — keep the current thread; everything else (profile swap, `_rebuild`) unchanged. `_build_config`: add `"memory_scope": owner_agent(self.thread_id) or self.profile.agent_id` to `configurable` (function-local import).
  - `ChatSession.rebuild_for_agent`: same — remove the fresh-thread line; `_make_config` adds `memory_scope`.
  - `app/graph/nodes.py`: line ~149 `agent_id = cfg.get("memory_scope") or cfg.get("agent_id", profile.agent_id)`; line ~614 the save_memory tool `agent_id = cfg.get("memory_scope") or cfg.get("agent_id", "default")`. Keep variable names/log lines otherwise intact.
- [ ] Verify the permission-scope read at nodes.py:378 (`perm_agent = cfg.get("agent_id",…)`) is NOT changed — permissions stay per LIVE agent (only memory follows the thread). Note in the report.
- [ ] GREEN + `uv run pytest tests/test_onboarding_threads_index.py tests/test_runner.py tests/test_commands.py tests/test_nodes.py tests/test_subagents.py -v` (subagents test guards the config threading); `uv run mypy app` clean.
- [ ] Commit: `feat(chat): agent switch keeps the thread; memory follows the conversation`.

---

### Phase C — Streaming + live tool activity (one commit)

> **SUPERSEDED (2026-07-05):** Phase C was never implemented and is replaced by the
> fuller `docs/superpowers/specs/2026-07-05-live-turn-streaming-design.md` +
> `docs/superpowers/plans/2026-07-05-live-turn-streaming.md` (live reasoning stream,
> persistent inline tool feed, streamed answer). Do NOT execute the Phase C steps
> below — they are kept only for historical context. Phases A and B shipped.

**Files:** `app/tui/widgets.py` (`StreamingReply` new; `TranscriptLog.stream_token` may move/stay), `app/tui/app.py` (`compose` mounts the widget; `_on_event` new kinds; `_drive` reset+summary+clear; throttle tick), `app/cli/runner.py` (`_invoke` event enrichment); tests: `tests/test_tui.py`, `tests/test_runner.py`, snapshots.

- [ ] RED tests:
  1. `runner._invoke` with a stubbed `graph.astream` yielding a `("messages",(AIMessage(tool_calls=[{"name":"web_fetch",...}]),{}))` chunk, a `("messages",(ToolMessage(name="web_fetch",...),{}))` chunk, and a token chunk → the on_event sink records `tool_call`/`tool_result`/`token` in order. (Build the stub the way `tests/test_runner.py` stubs the graph.)
  2. TUI: driving a stub turn whose event sink emits two `tool_call`s → after the turn, transcript contains "used 2 tools" and the tool names; a turn with no tool events → no summary line.
  3. TUI streaming: feeding `_on_event({"type":"token",...})` twice makes the `StreamingReply` widget visible with the accumulated text; turn end hides it and the transcript has the committed reply once (not duplicated).
- [ ] Implement:
  - `StreamingReply(Static)` in widgets.py: `display=False`; `feed(text)` sets buffer + (throttled) `update`; `reset()` clears buffer + hides. Keep it plain-text (no Markdown) while streaming.
  - `compose`: mount `StreamingReply(id="streaming")` between `TranscriptLog` and `WorkingIndicator` (or above the input) — pick the spot that keeps layout stable; regen snapshot if a baseline covers idle layout (it should be display=False → no visual change idle; verify).
  - `stream_token` path: `_on_event` "token" → append to the streaming widget (start the ~0.1s repaint `set_interval` on first token, store the timer, stop it at turn end). Keep the `_stream_buffer` accumulation for the final commit OR read the widget's buffer.
  - `_on_event` new kinds `tool_call`/`tool_result`: update `WorkingIndicator` text (`⚙ calling {name}…`) and append to `self._turn_tools`.
  - `_drive`: `self._turn_tools = []` at start; on success after `add_agent`, if `_turn_tools`: `TranscriptLog.write("[dim]✓ used {n} tools: {names}[/dim]")`; in `finally`, `query_one(StreamingReply).reset()` + stop the throttle timer (guarded).
  - `runner._invoke`: in the `else` (messages) branch, defensively unwrap `(msg, meta)`; if `msg` is an `AIMessage` with non-empty `tool_calls`, emit one `{"type":"tool_call","name":tc name}` per call; elif `msg` is a `ToolMessage`, emit `{"type":"tool_result","name":getattr(msg,"name",…)}`; ALWAYS still emit the `{"type":"token","chunk":chunk}` (so streaming text is unaffected). Import AIMessage/ToolMessage locally. Never raise.
- [ ] GREEN + full sweep `uv run pytest tests/test_tui.py tests/test_runner.py tests/test_tui_reactive.py tests/test_tui_snapshots.py tests/test_onboarding_snapshots.py tests/test_instant_tui.py -v`; `uv run mypy app` clean; snapshots stable ×2.
- [ ] Commit: `feat(tui): stream the reply and show live tool activity`.

### Phase D — docs (fold into C or separate small commit)
- [ ] CLAUDE.md: F26/F28 sections — one line each on sticky-thread agent switch (memory follows the conversation), streamed replies + tool-activity, thread-title status bar. `uv run pytest -q` full suite green apart from known pre-existing.
