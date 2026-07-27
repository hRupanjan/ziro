# Background subagents — event-driven completion path

**Status:** design
**Date:** 2026-07-24
**Related:** F09 subagents (`ziro/subagents/`), F13 worker queue (`ziro/queue/`),
background shell (`run_shell_bg`/`read_shell_bg`/`kill_shell_bg`, `ziro/tools/shell.py`)

## Problem

Both spawn tools block the parent turn. `spawn_subagent` `await`s
`run_subagent`; `dispatch_subagents` runs children concurrently but behind one
barrier (`await run_subagents`). So subagents are **parallel-but-synchronous** —
the parent turn cannot end until every child returns. There is no "spawn a
long child, keep working, learn when it's done" path.

This is the same split the background shell just closed for `run_shell`
(blocking) vs `run_shell_bg` (detached + poll). Subagents want the same, plus —
to match Claude Code / Codex — a **push** on completion rather than a poll.

## How Claude Code / Codex do it (the model we're copying)

They are long-lived **host processes** with an **event-driven** agent loop that
wakes on *either* user input *or* a completion event. Background work (shell,
subagent) is owned by the host's task registry, not the agent's control flow;
on completion the host injects a `<task-notification>` and **re-invokes** the
agent. The agent never blocked — it ended its turn, and a *later* turn was
triggered by the event.

Ziro's turn model is **user-input-driven**: a turn starts only when the user
types. The missing machinery is (1) a host-owned detached-run registry and
(2) a completion → inject-a-turn event path. The **TUI already provides the
host** (`TurnRunner` on a persistent event loop); headless `chat_once` is
structurally one-shot (`asyncio.run` closes the loop at turn end) and stays
blocking.

## Existing seams this reuses (nothing new invented)

| Need | Existing mechanism |
|---|---|
| Fire-and-forget task held across turns | `_TITLE_TASKS` set in `runner.py` (create_task + done-callback discard) |
| Result parking across turns | store key `("subagent_runs", parent_thread)` + `load_transcript` / `get_subagent_transcript` |
| Compact run ledger | `AgentState.subagent_runs` (`_append_runs` dedupe by `run_id`) |
| Cross-thread → UI inject | `App.post_message` / `call_from_thread` |
| Turn triggered without fresh typing | `_pending_input` + `_drain_pending` (queued-input replay) |
| Mutation deferred to a clean turn boundary | `_deferred_actions` + `_drain_deferred_actions` / `_defer_or_run` |
| Detached process lifecycle reaped on thread switch | the `_BG` pattern in `shell.py`, reaped by `close_bash_session` |

## Design

Two phases. Phase 1 is the foundation (poll, mirrors the bg shell exactly);
Phase 2 is the **event path** the request is about (push on completion). Phase 1
alone is already useful and ships the harder half (detached run + parking +
lifecycle); Phase 2 is the notify-and-reinvoke layer on top.

### Phase 1 — detached run + poll (foundation)

Three tools in `ziro/subagents/tool.py`, registered alongside the existing three
(same `subagent` namespace ⇒ same F09 rights intersection + policy gate):

- **`spawn_subagent_bg(agent_id, task)`** → snapshots `InjectedState` at spawn
  (a bg run must NOT read live parent state later), starts
  `run_subagent(...)` on a detached task held in a module registry
  `_SUB_BG[thread_id][handle]` (handle `sub_N`), returns the handle immediately.
  The task's result is written to the same store location `run_subagent`
  already uses, plus a small in-memory status (`running`/`completed`/`failed`).
- **`read_subagent_bg(handle)`** → status + compact summary once done (the same
  `_render(result)` the blocking tool returns); points at
  `get_subagent_transcript(run_id)` for the full transcript.
- **`kill_subagent_bg(handle)`** → cancels the task, drops the handle.

Registry `_SUB_BG` is process-lifetime and **reaped by the existing
`close_bash_session` seam** — extend it (already the reap point for `_BG` bg
shells and `_SESSIONS` persistent bash) to also cancel `_SUB_BG[thread_id]`, so
thread switch / `/new` / shutdown clean up detached runs for free, no new
teardown wiring.

**Lifetime guard (the one hard constraint):** a detached task survives across
turns only while the event loop lives. True in the TUI. In headless (`-p`,
`chat_once`) `spawn_subagent_bg` must **fall back to blocking** (run inline and
return the result), because the loop dies at turn end — a detached task there
would be killed with nothing to poll. Gate on `config["configurable"]` carrying
an `interactive`/persistent-loop marker (the TUI turn config already threads
`interactive`; headless does not).

Phase 1 gets ~90% of the value: the model spawns a long child, keeps working,
and reads the result on any later turn. It's model-driven (poll), so no new
turn-scheduling semantics.

### Phase 2 — push on completion (the event path)

Layered on Phase 1's detached run. When a bg child finishes, the parent should
learn *without* the model remembering to poll.

1. **`TurnRunner` gains a completion callback.** `spawn_subagent_bg`'s detached
   task, in its done-callback, calls an injected
   `on_subagent_done(run_id, agent_id, status)` sink (threaded into
   `SpawnContext`, defaulting to `None` = Phase-1 poll-only). Mirrors how
   `run_turn` takes an `on_event` sink today.
2. **TUI wires the sink to a Textual message.** `attach_runner` sets
   `on_subagent_done = lambda ...: self.call_from_thread(self.post_message,
   SubagentDone(...))` (new message in `app/tui/messages.py`). The detached task
   runs on the app loop, so this is a plain `post_message`.
3. **`on_subagent_done` handler injects a turn — idle vs busy:**
   - **Idle** (`not self._busy`): inject a synthetic notification turn. A new
     `HumanMessage`-shaped system notice ("Background subagent `<id>`
     finished — run_id `<rid>`; read it with `get_subagent_transcript`") is
     fed through the **normal** `_drive`/`run_turn` path, so the model gets an
     event-driven turn exactly like Claude Code's re-invoke.
   - **Busy** (a turn is running): append to a `_pending_subagent_events` queue
     (a sibling of `_pending_input`) and drain it in `_drive`'s `finally`
     alongside `_drain_pending` — the completion is delivered at the next clean
     turn boundary, never barging into the running exclusive worker.

**Genuine fork — surfaced, not decided here:**
*Should a completion auto-start a turn (the model "speaks unprompted"), or only
inject a notice the model consumes on the user's next message?*
Claude Code auto-reinvokes. Auto-reinvoke is the true parity but means the agent
produces output (and spends tokens) with no user prompt — surprising and
metered. **Recommendation: notify-and-inject when idle, but make the injected
turn a real turn (parity), gated by a `subagent_policy.yaml`
`notify_on_completion: bool` (default `true`) + `auto_reinvoke: bool` (default
`false` → notice is queued and surfaces on the user's next turn; `true` →
event-driven turn fires immediately).** This keeps the cheap, predictable
behavior default and the full Claude-Code behavior opt-in.

## Config

`subagent_policy.yaml` gains:
- `enable_background: bool = false` — registers the three bg tools when on
  (mirrors `enable_parallel`).
- `max_background: int = 4` — cap on concurrent detached children per thread.
- `notify_on_completion: bool = true` (Phase 2).
- `auto_reinvoke: bool = false` (Phase 2 fork above).

## Non-goals / ceilings

- **Headless stays blocking** — structural (`asyncio.run` loop death), not a bug.
- **REPL (`ChatSession`) Phase 1 only** — the rich REPL is a blocking
  `input()` loop; it can poll but has no idle event pump for Phase 2's push.
  Phase 2 is TUI-only, like live-turn-streaming.
- **No cross-process durability** — a detached run dies with the host process
  (unlike F13 jobs, which persist via the store + `recover()`). If a bg
  subagent must survive a restart, that is F13's queue, not this. `ponytail:`
  in-process only; promote to the F13 WorkerPool if durability is required.

## Test plan

- Phase 1: spawn_bg returns a handle immediately (parent continues); read_bg
  reports `running` then `completed` with the summary; kill_bg cancels; the
  `close_bash_session` reap cancels a live detached run; headless config →
  spawn_bg runs inline (blocking fallback), no orphaned task.
- Phase 2: a done-callback posts `SubagentDone`; idle handler injects a turn;
  busy handler queues and drains at turn end; `auto_reinvoke=false` surfaces the
  notice without starting a turn.
