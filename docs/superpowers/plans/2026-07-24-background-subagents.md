# Background Subagents Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Let the parent spawn a subagent that runs detached, so the parent turn ends instead of blocking, and the model learns the result later — Phase 1 by polling (mirrors the background shell), Phase 2 by an event-driven completion notice injected as a turn (Claude-Code parity). Design: [`docs/superpowers/specs/2026-07-24-background-subagents-design.md`](../specs/2026-07-24-background-subagents-design.md).

**Architecture:** A detached `asyncio.Task` runs `run_subagent` off the parent turn, held in a process-lifetime registry `_SUB_BG[thread_id][handle]` (mirrors `_BG` for background shells). Result lands in the store location `run_subagent` already writes; a small in-memory status drives `read_subagent_bg`. Reaped at thread teardown beside the existing `close_bash_session` calls. In headless (no persistent loop) `spawn_subagent_bg` falls back to blocking. Phase 2 adds an `on_subagent_done` sink on `SpawnContext`; the TUI turns it into a `SubagentDone` message that injects a turn when idle or queues it when busy.

**Tech Stack:** Python, asyncio, LangGraph, Textual, pytest. Engine `ziro` under `packages/ziro-core/src/ziro/`; TUI under `app/tui/`; tests at repo-root `tests/`.

## Global Constraints

- Engine source is `packages/ziro-core/src/ziro/`; import `ziro.*` (never `app.*` in new code).
- New policy fields all default to the OFF/cheap value ⇒ zero behavior change until an agent opts in. Assert this.
- The three bg tools register under the existing `subagent` namespace, so the F09 rights intersection + `_plugin_gate` apply unchanged. Do NOT bypass either.
- A detached run survives across turns only while the event loop lives — TUI yes, headless no. `spawn_subagent_bg` MUST run inline (blocking) when the turn config carries no persistent-loop marker. Never leave an orphaned task that will be killed with nothing to poll.
- Snapshot `InjectedState` at spawn; a detached run must never read live parent state later.
- Never break a turn / never wedge the UI: bg-path errors surface as a tool string or a transcript line, never an exception out of `run_turn`/`_drive`.
- Reuse existing seams — `_TITLE_TASKS` (held fire-and-forget task), `_pending_input`/`_drain_pending`, `_deferred_actions`, `post_message`/`call_from_thread`. Do not invent parallel machinery.
- `git commit` messages end with the repo's `Co-Authored-By: Claude Opus 4.8 (1M context)` trailer.

---

## Phase 1 — detached run + poll (foundation)

### Task 1: Policy fields `enable_background` + `max_background`

**Files:**
- Modify: `packages/ziro-core/src/ziro/subagents/models.py` — `SpawnPolicy`
- Test: `tests/test_background_subagents.py` (new)

**Interfaces:**
- Produces: `SpawnPolicy.enable_background: bool = False`, `SpawnPolicy.max_background: int = 4`.

- [ ] **Step 1: Failing test**

```python
from ziro.subagents.models import SpawnPolicy

def test_spawn_policy_background_defaults_off():
    p = SpawnPolicy()
    assert p.enable_background is False
    assert p.max_background == 4
```

- [ ] **Step 2: Run → FAIL** (`AttributeError: enable_background`). `pytest tests/test_background_subagents.py -v`
- [ ] **Step 3: Add the two fields** to `SpawnPolicy` (beside `enable_parallel`/`max_parallel`), with the docstring note that background is TUI-only (blocking fallback headless).
- [ ] **Step 4: Run → PASS.**

---

### Task 2: `BackgroundSubagent` holder + `_SUB_BG` registry + detached runner

**Files:**
- Modify: `packages/ziro-core/src/ziro/subagents/orchestrator.py`
- Test: `tests/test_background_subagents.py`

**Interfaces:**
- Produces:
  - `class BackgroundSubagent` — wraps the detached `asyncio.Task`, exposes `.status` (`"running"|"completed"|"failed"|"cancelled"`), `.result: SubagentRunResult | None`, `.run_id`, `.cancel()`.
  - `_SUB_BG: dict[str, dict[str, BackgroundSubagent]]` + `_SUB_SEQ: dict[str, int]`.
  - `start_background_subagent(agent_id, task, *, state, config, spawn_ctx, policy, on_done=None) -> str` — snapshots `state`, spawns the task, registers it, returns the `sub_N` handle. `on_done` is the Phase-2 sink (default `None`).
  - `read_background_subagent(thread_id, handle) -> tuple[str, SubagentRunResult | None]` — `(status, result-or-None)`.
  - `close_subagent_bg(thread_id) -> None` / `close_all_subagent_bg() -> None` — cancel + drop (Task 4 wires these to teardown).

- [ ] **Step 1: Failing test** — drive one detached run end-to-end with a fake `run_subagent` (monkeypatch `orchestrator.run_subagent` to an async fn returning a canned `SubagentRunResult`) so the test is torch-free:

```python
import asyncio
import ziro.subagents.orchestrator as orch
from ziro.subagents.models import SpawnPolicy, SubagentRunResult

def test_background_run_completes_and_is_readable(monkeypatch):
    async def fake_run(agent_id, task, *, state, config, spawn_ctx, policy):
        await asyncio.sleep(0.05)
        return SubagentRunResult(run_id="r1", agent_id=agent_id, status="completed", summary="done")
    monkeypatch.setattr(orch, "run_subagent", fake_run)

    async def go():
        h = orch.start_background_subagent(
            "scout", "find X", state={}, config={"configurable": {"thread_id": "t1"}},
            spawn_ctx=None, policy=SpawnPolicy(enable_background=True),
        )
        st, res = orch.read_background_subagent("t1", h)
        assert st == "running" and res is None
        for _ in range(40):
            st, res = orch.read_background_subagent("t1", h)
            if st == "completed":
                break
            await asyncio.sleep(0.02)
        orch.close_subagent_bg("t1")
        return h, st, res
    h, st, res = asyncio.run(go())
    assert h == "sub_1" and st == "completed" and res.summary == "done"
```

- [ ] **Step 2: Run → FAIL** (`AttributeError: start_background_subagent`).
- [ ] **Step 3: Implement.** `BackgroundSubagent.__init__` takes a coroutine, does `self._task = asyncio.ensure_future(coro)` + a done-callback that stores `self.result`/flips status (catching exceptions → `"failed"`, `CancelledError` → `"cancelled"`) and then calls `on_done(result)` if set. `start_background_subagent` shallow-copies `state`, builds the coro from `run_subagent(...)`, registers it (handle `sub_{n}` from `_SUB_SEQ`), returns the handle. `read_background_subagent` reads status/result. `close_subagent_bg`/`close_all_subagent_bg` cancel + clear (mirror `close_bash_session`/`close_all_bash_sessions` in `shell.py`).
- [ ] **Step 4: Run → PASS.**

---

### Task 3: The three bg tools, registered when `enable_background`

**Files:**
- Modify: `packages/ziro-core/src/ziro/subagents/tool.py` — `make_subagent_tools`
- Test: `tests/test_background_subagents.py`

**Interfaces:**
- `make_subagent_tools` returns `[spawn_subagent, dispatch_subagents, get_subagent_transcript]` PLUS `[spawn_subagent_bg, read_subagent_bg, kill_subagent_bg]` **only when `policy.enable_background`** (so an agent without it is byte-identical).

Tools (all `@tool`, async, same `subagent` namespace):
- `spawn_subagent_bg(agent_id, task, state, config)` → `_plugin_gate` (reuse), enforce `max_background` against `len(_SUB_BG.get(thread_id, {}))`, then: **if the turn config has no persistent-loop marker → run inline** (call the existing `run_subagent`, return `_render(result)` — the blocking fallback, Task 5) **else** `start_background_subagent(...)` and return the handle string. Returns a plain `str` (no `Command`/ledger update — the ledger fills when the model reads the result and, in Phase 2, when the notice is injected).
- `read_subagent_bg(handle, config)` → `read_background_subagent(thread_id, handle)`; render `status: running` or the completed `_render(result)`; unknown handle → `[no such background subagent: <handle>]`.
- `kill_subagent_bg(handle, config)` → cancel + drop; unknown → graceful string.

- [ ] **Step 1: Failing test** — `make_subagent_tools(None, SpawnPolicy(enable_background=True))` contains all six names; with `enable_background=False` contains exactly the original three.
- [ ] **Step 2: Run → FAIL.**
- [ ] **Step 3: Implement** the three tools + conditional append. Handle/thread_id read from `config["configurable"]["thread_id"]` (default `"_default"`, mirroring the shell bg tools).
- [ ] **Step 4: Run → PASS.**

---

### Task 4: Reap detached runs at thread teardown

**Files:**
- Modify: `packages/ziro-core/src/ziro/runtime/runner.py` — `_close_bash_session` (~L799) and shutdown path (~L637)
- Modify: `app/commands/session.py` — `_close_bash_session` (~L592)
- Test: `tests/test_background_subagents.py`

**Interfaces:**
- Consumes: `close_subagent_bg(thread_id)` / `close_all_subagent_bg()` from Task 2.
- Called at the SAME sites that already call `close_bash_session(thread_id)` / `close_all_bash_sessions()` — right beside them, so `/new`, `/thread` switch, `/user` switch, and shutdown cancel detached subagent runs too.

- [ ] **Step 1: Failing test** — monkeypatch `ziro.subagents.orchestrator.close_subagent_bg` to record calls; drive a `TurnRunner.new_thread()` (or the `_close_bash_session` helper directly) and assert it was called with the old `thread_id`. Mirror `tests/test_new_thread.py`'s `close_bash_session` recorder.
- [ ] **Step 2: Run → FAIL** (`assert [] == ['t...']`).
- [ ] **Step 3: Add one `close_subagent_bg(thread_id)` call beside each existing `close_bash_session(thread_id)`, and `close_all_subagent_bg()` beside `close_all_bash_sessions()`.** Import function-local (avoid a module-level `runner.py` → orchestrator import cycle; `runner.py` already imports `graph.graph`).
- [ ] **Step 4: Run → PASS. Also run `tests/test_new_thread.py` — no regression.**

---

### Task 5: Headless blocking fallback (persistent-loop marker)

**Files:**
- Modify: `packages/ziro-core/src/ziro/runtime/runner.py` — where `_config`/`configurable` is assembled (thread `interactive` through)
- Modify: `packages/ziro-core/src/ziro/subagents/tool.py` — `spawn_subagent_bg` branch (Task 3)
- Test: `tests/test_background_subagents.py`

**Interfaces:**
- `TurnRunner` already carries `self.interactive`. Ensure `configurable["interactive"]` (or an explicit `persistent_loop` key) is set from it, so a tool can tell a persistent-loop TUI turn from a one-shot headless turn.
- `spawn_subagent_bg`: `configurable.get("interactive")` falsy ⇒ run inline via `run_subagent` and return `_render(result)`; truthy ⇒ detached path.

- [ ] **Step 1: Failing test** — call `spawn_subagent_bg` with `config={"configurable": {"thread_id": "t", "interactive": False}}` (monkeypatched `run_subagent`); assert the return is the rendered completed result (blocking), and `_SUB_BG` has NO entry for `"t"` (nothing detached).
- [ ] **Step 2: Run → FAIL.**
- [ ] **Step 3: Implement** the marker thread-through + the fallback branch.
- [ ] **Step 4: Run → PASS.**

**Phase 1 checkpoint:** commit. `spawn_subagent_bg`/`read_subagent_bg`/`kill_subagent_bg` work in the TUI (detached + poll) and degrade to blocking headless. No event path yet — the model polls.

---

## Phase 2 — push on completion (the event path)

### Task 6: `on_subagent_done` sink on `SpawnContext`

**Files:**
- Modify: `packages/ziro-core/src/ziro/subagents/orchestrator.py` — `SpawnContext`, `start_background_subagent`
- Test: `tests/test_background_subagents.py`

**Interfaces:**
- `SpawnContext` gains `on_subagent_done: Callable[[str, str, str], None] | None = None` (`(run_id, agent_id, status)`), default `None` = Phase-1 poll-only.
- `BackgroundSubagent`'s done-callback, after storing the result, calls `spawn_ctx.on_subagent_done(...)` if set — inside a `try/except` (a sink error must never crash the callback).

- [ ] **Step 1: Failing test** — pass a `SpawnContext(..., on_subagent_done=recorder)`; drive a detached run to completion; assert the recorder saw `(run_id, agent_id, "completed")`.
- [ ] **Step 2: Run → FAIL.**
- [ ] **Step 3: Implement** the field + the guarded call.
- [ ] **Step 4: Run → PASS.**

---

### Task 7: `SubagentDone` message + TUI idle-inject / busy-queue handler

**Files:**
- Modify: `app/tui/messages.py` — new `SubagentDone` message
- Modify: `app/tui/app.py` — `attach_runner` wires the sink; `on_subagent_done` handler; `_pending_subagent_events` queue drained in `_drive`'s `finally`
- Test: `tests/test_tui_background_subagents.py` (new; follow the `pytest-textual` / demo-app harness used by existing TUI tests)

**Interfaces:**
- `SubagentDone(run_id: str, agent_id: str, status: str)` — a `textual.message.Message`.
- `attach_runner`: set `runner.spawn_ctx.on_subagent_done = lambda rid, aid, st: self.call_from_thread(self.post_message, SubagentDone(rid, aid, st))`. (The detached task runs on the app loop; `call_from_thread` is the safe post from any context.)
- `on_subagent_done` handler: build the notice text (`"Background subagent '<aid>' finished (<status>) — run_id <rid>. Read it with get_subagent_transcript."`). **Idle** (`not self._busy`) → feed it through the normal `_drive`/`run_turn` path as a synthetic notification turn (gated by Task 8's `auto_reinvoke`). **Busy** → append to `self._pending_subagent_events` (init in `__init__` beside `_pending_input`), drained in `_drive`'s `finally` alongside `_drain_pending`.

- [ ] **Step 1: Failing test** — mount the demo/fake-runner app; post a `SubagentDone`; assert idle-path writes/injects the notice and busy-path queues it (assert `_pending_subagent_events` non-empty while `_busy`, drained after).
- [ ] **Step 2: Run → FAIL.**
- [ ] **Step 3: Implement** the message, the wiring, the handler, and the drain.
- [ ] **Step 4: Run → PASS.**

---

### Task 8: `notify_on_completion` + `auto_reinvoke` policy gate

**Files:**
- Modify: `packages/ziro-core/src/ziro/subagents/models.py` — `SpawnPolicy`
- Modify: `app/tui/app.py` — `on_subagent_done` reads the flags
- Test: `tests/test_background_subagents.py` + `tests/test_tui_background_subagents.py`

**Interfaces:**
- `SpawnPolicy.notify_on_completion: bool = True`, `SpawnPolicy.auto_reinvoke: bool = False`.
- Handler behavior: `notify_on_completion=False` → drop the event silently (poll-only). `auto_reinvoke=False` (default) → surface the notice as a transcript line + park it so the model sees it on the user's NEXT turn (do not start a turn). `auto_reinvoke=True` → inject a real event-driven turn immediately when idle (full Claude-Code parity).

- [ ] **Step 1: Failing test** — defaults: `notify_on_completion is True`, `auto_reinvoke is False`; and (TUI) with `auto_reinvoke=False` an idle `SubagentDone` writes a notice but does NOT call the turn path (assert no `run_turn`/`_submit_turn` invocation), while `auto_reinvoke=True` does.
- [ ] **Step 2: Run → FAIL.**
- [ ] **Step 3: Implement** the two flags + the handler branches.
- [ ] **Step 4: Run → PASS.**

**Phase 2 checkpoint:** commit. Completion pushes a notice by default; `auto_reinvoke: true` upgrades it to a Claude-Code-style event-driven turn.

---

## Docs

- [ ] Update `CLAUDE.md` Subagents (F09) section + the tools table with the three bg tools, the `_SUB_BG` registry reaped by the teardown seam, the headless blocking fallback, and the Phase-2 notice/`auto_reinvoke` behavior.
- [ ] Update `README.md` subagents module row.

## Non-goals / ceilings (from the spec)

- Headless stays blocking — structural (`asyncio.run` loop death), not a bug.
- REPL (`ChatSession`) gets Phase 1 only — no idle event pump for Phase 2.
- No cross-process durability — a detached run dies with the host process. `ponytail:` in-process only; use the F13 WorkerPool if a bg subagent must survive a restart.
