# New-thread command + picker row — design

**Date:** 2026-07-15
**Status:** approved (pending implementation plan)

## Problem

Starting a fresh thread mid-chat is *implemented* but *undiscoverable*.

`/thread new` already works in both frontends — `_thread` in
`app/commands/builtins.py` (REPL, via `ChatSession.clear_thread()`) and the
`arg == "new"` branch in `app/tui/app.py` (TUI, via `TurnRunner.new_thread()`).
It absorbed the retired `/clear` in the 2026-07-04 command consolidation.

What is missing is any way to *find* it:

1. **The in-chat picker has no "+ New thread" row.** `ThreadPickerScreen`
   supports one via `allow_new`, but the in-chat call site passes
   `allow_new=False` — only the launch-time picker gets the row. So `/thread`,
   the natural discovery path, is a dead end for creating a thread.
2. **The empty-threads case is a hard stop.** In-chat `/thread` with no indexed
   threads prints `"No indexed threads yet for this user."` and returns, offering
   no way forward.
3. **No dedicated command.** "New thread" is reachable only as a sub-argument of
   a browse command.

### Why the picker row was not simply enabled

`allow_new` conflates three concerns, and the third is a genuine blocker:

- whether to render the row,
- what Esc means,
- **"+ New thread" and Esc both `dismiss(None)`** — so the consumer cannot tell
  them apart.

At launch that conflation is harmless: there is no current thread, so cancel and
new are the same outcome. In-chat they are opposites — cancel must keep the
current thread, new must replace it. Flipping `allow_new=True` without splitting
the return values would make Esc silently discard the user's thread.

## Decisions

| Decision | Choice | Rationale |
|---|---|---|
| Dedicated command | `/new` | The consolidation killed *duplicate concepts* (`/clear` vs `/thread new`), not short aliases. Fresh-thread is the most common session action and earns a top-level name. `/clear` stays retired — it historically implied "clear the transcript", which is not what this does. |
| Keybinding | `Ctrl+N` | Matches the existing pattern (Ctrl+S stop, Ctrl+T think, Ctrl+O MCP, Ctrl+R record). Verified unbound on `TextArea` / `Input` / `OptionList`. |
| Picker fix | `NEW` sentinel | Mirrors the proven `BACK` sentinel: a plain `str` fitting the existing `str | None` dismiss type with no widening. Rejected: an `on_new` callback (breaks the dismiss convention the other three pickers follow) and a `new_is_cancel` flag (preserves the conflation that caused the bug). |
| Bash-session fix | Fold in | See [Bash session cleanup](#5-bash-session-cleanup). |

## 1. Surface

Four entry points, **one** implementation:

| Entry | Frontend | Behavior |
|---|---|---|
| `/new` | REPL + TUI | Fresh thread, same agent/model |
| `Ctrl+N` | TUI | Same |
| `+ New thread` row | TUI in-chat `/thread` picker | Same |
| `/thread new` | REPL + TUI | Unchanged — still works |

`/new` takes no arguments. A variant like `/new <agent>` is deliberately omitted
(YAGNI) — `/agent` already starts a fresh thread on switch.

The empty-threads message gains a pointer:
`"No indexed threads yet — /new starts one."` The picker is **not** opened in
this case: a menu containing only "+ New thread" is a menu with one item.

## 2. Picker contract

`allow_new`'s double duty splits into two booleans that each do one thing:

```python
ThreadPickerScreen(rows, allow_new=True, esc_starts_new=True)   # launch — today's defaults
ThreadPickerScreen(rows, allow_new=True, esc_starts_new=False)  # in-chat — new
```

`NEW = "__new__"` is defined in `app/onboarding/flow.py` beside `BACK`.

Return values:

| Action | Dismisses |
|---|---|
| "+ New thread" row selected | `NEW` |
| Real thread row selected | that thread id |
| Ctrl+B | `BACK` |
| Esc | `NEW` if `esc_starts_new` else `None` |

The hint text keys off `esc_starts_new`, **not** `allow_new` — so it cannot lie
in either context ("Esc for new thread" at launch, "Esc to cancel" in-chat).

`esc_starts_new` exists because Esc genuinely means different things in the two
contexts. At launch there is no thread to keep, so Esc → new is correct and is
today's behavior. In-chat, Esc must preserve the current thread. One flag cannot
honestly express both.

**Launch behavior is unchanged.** Defaults (`allow_new=True,
esc_starts_new=True`) reproduce today exactly: Esc → new thread, row → new
thread. Only the internal representation changes (`None` → `NEW`).

## 3. Wiring

### The load-bearing constraint

`_apply_new()` is currently a **closure** inside the `/thread new` branch of
`app/tui/app.py`. It must be lifted to a `ZiroTUI` method (e.g.
`_start_new_thread()`) so all four entry points call one implementation. It
performs six ordered steps — `runner.new_thread()` → `_resync_plugin_mcp()` →
`_refresh_plugin_sidebar()` → `log.clear()` → `_refresh_footer()` →
`_refresh_usage()` → notice. Left as a closure, `/new`, `Ctrl+N`, the picker row,
and `/thread new` would each grow their own copy and drift.

### Call sites

- **Launch flow** (`_thread_done` in `app/tui/app.py`) — constructor defaults
  unchanged; map `NEW` → `None` before `apply_thread_choice`, preserving its
  existing "None means new" contract.
- **In-chat picker** (`_picked_thread`) — pass `esc_starts_new=False`; route
  `NEW` through `_defer_or_run` into `_start_new_thread()`. `None` and `BACK`
  continue to mean "do nothing".
- **REPL** — `/new` delegates to `_thread(session, "new", console)`, reusing the
  existing branch rather than duplicating `clear_thread()` plus its notice.
- **`SAFE_WHILE_BUSY_COMMANDS`** += `"new"`. Without this, `/new` typed mid-turn
  hits the busy guard and is silently dropped, while `/thread new` defers — the
  two spellings would behave differently mid-turn.
- **`Ctrl+N`** stays **non-priority**. It is unbound on `TextArea` / `Input` /
  `OptionList`, so it needs no `check_action` gate, and a non-priority app
  binding is naturally inert under a pushed `ModalScreen` — which is what we
  want (Ctrl+N should not mint a thread while an approval modal is open).

## 4. Command registration

```python
Command("new", "Start a fresh thread (same agent/model).", _new,
        usage="/new", category="session")
```

`category="session"` groups it with `/thread`, `/agent`, `/user` in `/help` and
the `/` palette.

## 5. Bash session cleanup

### The rule

Stated in `_close_bash_session`'s own docstring (`app/commands/session.py`):
*"tear down any persistent bash session bound to the CURRENT thread before we
leave it."* The `_SESSIONS` registry comment agrees — sessions die on "thread
switch / /clear / /reset". So: **leaving a thread closes its bash session.**

### Who honors it

`ChatSession` (REPL) does, at all three thread-leaving sites: `switch_thread`,
`clear_thread`, `rebuild_for_user`. `TurnRunner` — which powers the TUI **and**
headless, the primary frontend — honors it at **zero**. Outside its own
definition in `ziro/tools/shell.py`, `close_bash_session` has exactly two
callers: `app/commands/session.py` and `tests/test_shell.py`.

### What actually goes wrong

Not cross-thread contamination — `_SESSIONS` is keyed by `thread_id`, so a new
thread mints a new key and always gets a clean bash. The key already guarantees
that isolation. The two real consequences:

1. **Process leak** — one orphaned `bash -li` per abandoned thread that ran a
   persistent shell command, alive for the process lifetime. `/new` twenty times
   in a long TUI session leaves twenty stray bash processes.
2. **The frontends disagree on resume** — REPL: resuming a thread gives a *fresh*
   bash (state is per-visit). TUI: resuming reuses the *old* session (state is
   per-thread, surviving the visit). Same user action, two semantics, with no
   design doc picking one.

### Severity today

Low, and **not currently reachable**. `session: persistent` is opt-in;
`oneshot` is the `ShellConfig` default, and none of the four shipped agents
(`default`, `life_coach`, `researcher`, `researcher_docker`) set `session:` at
all. Nothing leaks in a default install — which is why it has gone unnoticed.

### Why fold it in now

This feature's entire purpose is making thread-leaving **easy and frequent**,
taking the TUI from one entry point to four. That is precisely the "problem that
affects the work" case. The fix also settles which semantic is correct —
**per-visit**, matching the REPL — rather than leaving the frontends disagreeing.

### The fix

Add a `_close_bash_session()` helper to `TurnRunner` mirroring `ChatSession`'s,
then call it from the sites that abandon a thread. Only **two explicit calls** are
needed:

- `new_thread()` — before reassigning `self.thread_id`.
- `switch_thread()` — before reassigning `self.thread_id`.

`switch_user()`, `rebuild_for_user()`, and `delete_thread()`'s current-thread
path all funnel through `new_thread()` and are covered transitively.

**One extension, flagged for explicit approval:** `delete_thread(tid)` where
`tid` is *not* the current thread leaves that thread's bash session alive even
though the thread is permanently gone. Both frontends have this gap. The
obviously-correct behavior is to close the *deleted* thread's session
unconditionally — one `close_bash_session(thread_id)` call in each of
`TurnRunner.delete_thread` and `ChatSession.delete_thread`. This is a small
step beyond "mirror ChatSession in TurnRunner"; it is called out here rather
than done silently.

## 6. Testing

- `ThreadPickerScreen` returns `NEW` on row-select; `None` vs `NEW` on Esc per
  `esc_starts_new`; `BACK` on Ctrl+B.
- Launch flow unchanged: Esc and the row both still start a new thread.
- In-chat picker renders the "+ New thread" row; selecting it starts a fresh
  thread; Esc keeps the current one.
- `/new` registered in both frontends; dispatches; appears in `/help` under
  `session`.
- `Ctrl+N` mints a fresh thread; inert while a modal is pushed.
- `/new` mid-turn defers to the turn boundary (same as `/thread new`).
- REPL `/new` and `/thread new` are equivalent.
- `TurnRunner.new_thread()` / `switch_thread()` close the outgoing thread's bash
  session; `delete_thread` closes the deleted thread's.
- TUI snapshot baselines regenerated — the in-chat picker gains a row
  (`pytest tests/test_tui_snapshots.py --snapshot-update`).

## 7. Out of scope

- `/clear` stays retired.
- No `/new <agent>` variant.
- No change to `AgentState`, the graph, or thread persistence.
- The REPL has no picker; the "+ New thread" row is TUI-only. The REPL's
  `/thread` listing already prints `"/thread new starts fresh"`.
