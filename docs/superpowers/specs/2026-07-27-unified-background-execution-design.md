# Unified background execution: one tool per surface, config-driven routing

Status: approved design, not yet implemented
Date: 2026-07-27
Supersedes the tool surface introduced by
`2026-07-24-background-subagents-design.md` and
`2026-07-24-durable-background-shells-design.md`. Those documents remain the
reference for the durable-shell store, recovery, and PID-reuse guard, none of
which this design changes.

## Problem

Background execution ships today as *twin tools*. Shell has `run_shell` and
`run_shell_bg`; subagents have `spawn_subagent` and `spawn_subagent_bg`. Ten
tools cover what six could, and the only thing steering the model toward the
right twin is docstring prose. Three concrete consequences:

1. **Routing is an LLM guess.** Nothing deterministic decides foreground versus
   background. A per-agent config can enable the capability but cannot express
   "this agent always detaches" or "this agent never does".

2. **Foreground timeout destroys work.** `run_shell` kills the process tree at
   `timeout_s` and returns `[timeout: command exceeded 30s and was killed]`. A
   31 second build is thrown away, and the model must guess again.

3. **A blocking run cannot be stopped by anyone.** `kill_subagent_bg` is only
   registered when `enable_background: true`, and `cancel()` exists only on
   `BackgroundRun`. A child spawned through the blocking path has no handle, no
   registry entry, and no cancel path: not for the model, not for a timeout.
   Nothing bounds it but `child_recursion_count_default: 25`, which counts
   turns, not time. (`/tasks` is read-only today and stays that way; it is not
   part of this problem or its fix.)

## Core invariant

**Every run is registered at birth. Blocking is spawn-then-wait on top of the
same registry.**

This one change is what makes the rest fall out:

- Read and kill work on any run regardless of how it was launched: the model
  can stop a blocking child with `kill_shell`/`kill_subagent`, and the
  wall-clock cap bounds one even if nobody calls either. `/tasks` stays a
  read-only view; a kill affordance there is not part of what this ships.
- Timeout escalation becomes a `return`, not a handoff. The run was already
  detached from birth, so the tool simply stops waiting and hands back the
  handle it already holds. Nothing is adopted, so nothing can be lost.
- The synthetic `__pending_j` padding that keeps parallel spawns under
  `max_spawns_per_thread` survives on both paths: `dispatch_subagents` applies
  it inline on the interactive path, `run_subagents` still fabricates it on the
  headless path, because the per-child cap check reads parent state rather
  than the registry.

Claude Code splits timeout behavior between auto-backgrounding for simple
commands and hard SIGTERM for complex pipelines. That carve-out exists because
adopting a process spawned with `communicate()` pipes is only tractable when
there is one clean process to hand off. Register-at-birth removes the reason for
the split, so ziro has one uniform path. Ziro also already runs every command
through a single bash (`interpreter: "bash"`, `-lc`), and `_kill_tree` already
handles process trees.

## Config surface

```yaml
# shell_policy.yaml
background: auto        # auto | always | never   (new)
timeout_s: 120          # was 30

# subagent_policy.yaml
background: auto        # auto | always | never   (replaces enable_background)
timeout_s: 300          # new; no wall-clock bound exists today
max_background: 4       # now counts RUNNING detached runs only
max_parallel: 3         # unchanged
```

`background` has identical semantics on both surfaces:

| value | behavior |
| --- | --- |
| `auto` | honor the model's `background` param; escalate to a handle at `timeout_s` |
| `always` | detach regardless of the param |
| `never` | block regardless of the param; a timeout kills, as today |

The `background` param stays in both tool schemas and is **silently ignored**
under `always` and `never`. That is the point: the parameter exists for the
`auto` case and carries no authority when config has decided.

`background` is typed `Literal["auto", "always", "never"]`, not `str`.
`enable_background` is deleted from `SpawnPolicy`.

Two behaviors are forced by the runtime rather than chosen:

- **Headless always blocks.** No event loop survives turn end, so a detached
  task would have nothing to poll. This is today's behavior at
  `subagents/tool.py` in `spawn_subagent_bg` and is preserved.
- **`dispatch_subagents` always detaches when interactive.** It takes no
  `background` param.

### Wait budget

No per-call `timeout` parameter. Duration is config-only, consistent with taking
routing away from the model. Shell moves from 30s to 120s (matching Claude
Code's default) because 30s was chosen when a timeout destroyed work; now that
it escalates, the shorter value only buys extra poll round-trips. Subagents get
300s, their first wall-clock bound.

## Tool surface

Shell, 4 tools to 3:

| tool | change |
| --- | --- |
| `run_shell(command, background=False, cwd=None)` | gains the param |
| `read_shell(handle)` | renamed from `read_shell_bg` |
| `kill_shell(handle)` | renamed from `kill_shell_bg` |
| `run_shell_bg` | deleted |

Subagents, 6 tools to 5:

| tool | change |
| --- | --- |
| `spawn_subagent(agent_id, task, background=False)` | gains the param |
| `dispatch_subagents(tasks)` | no param; always detaches when interactive |
| `read_subagent(handle)` | renamed from `read_subagent_bg` |
| `kill_subagent(handle)` | renamed from `kill_subagent_bg` |
| `get_subagent_transcript(run_id)` | unchanged, kept |
| `spawn_subagent_bg` | deleted |

`get_subagent_transcript` is not a twin of `read_subagent`. Different key
(`run_id` versus handle), different payload (full capped transcript versus
status and concise result), and it works on runs that finished turns ago.

All eight tools register **unconditionally**. `enable_background` no longer
gates tool existence, which is precisely what makes `kill_subagent` reachable
for a blocking child.

### Permissions

Permission strings collapse to `shell:run_shell`, `shell:read_shell`,
`shell:kill_shell`. This is not a weakening: the default agent today lists both
`shell:run_shell` and `shell:run_shell_bg` under `ask:`, so a single
`ask: shell:run_shell` gate covering both forms is identical in strength. Read
and kill stay under `allow:`, since polling or stopping a run the human already
approved needs no second modal.

## Execution model

### run_shell

1. `_prep(...)`: permission gate, env scrub, scratch resolve. Unchanged.
2. `detach = resolve_background(cfg.background, param)`. `always` gives True,
   `never` gives False, `auto` gives the param.
3. Spawn through the path `run_shell_bg` uses today, build `BackgroundShell`,
   register `_BG[tid][handle]`. **Always.** File-backed when
   `persist_background` is on, PIPE otherwise.
4. If `detach`, check the background cap, then return the handle.
5. Otherwise `await asyncio.wait_for(bg.wait(), cfg.timeout_s)`:
   - finished: drain, deregister, return today's `exit_code` / `stdout` /
     `stderr` block byte-identical to now
   - timed out and `background: never`: `_kill_tree`, deregister, return today's
     `[timeout: ...was killed]` message verbatim
   - timed out otherwise: check the background cap (see below), then leave it
     running and return the handle plus "exceeded 120s"

Inline completion deregisters, so `_BG` holds only live runs and the
"running only" counting for `max_background` is just `len()`.

### spawn_subagent

Mirrors `run_shell`. Plugin gate, depth check, and `max_spawns_per_thread` check
are unchanged and still run first. Then register via
`start_background_subagent` (interactive), then detach or await to `timeout_s`.
Headless keeps today's inline `run_subagent` call.

### dispatch_subagents

Interactive: register N runs, return N handles immediately. `max_parallel`
continues to bound how many execute concurrently; queued children are registered
but not yet running.

Headless: falls back to today's `run_subagents` gather, returning N results.
That path keeps its `__pending_j` synthetic-state entries, because its per-child
`max_spawns_per_thread` check reads parent state rather than the registry.

## Cap accounting

`max_background` counts **running detached runs**. A run that is currently being
awaited inline does not count.

The cap is therefore checked **at the moment a run becomes detached**, not at
spawn. There are three such moments: a detached spawn, an escalation at
timeout, and a `dispatch_subagents` batch. Checking at spawn instead would be
wrong, because a fifth inline `ls` would be refused while four detached shells
run, letting inline work consume the background budget.

When an **explicit detached spawn** finds the cap full, nothing is spawned and
the call returns today's refusal, extended to shell:

```
[background cap reached: 4 concurrent background shells; wait for one to
 finish or kill_shell one]
```

`dispatch_subagents` IS cap-checked, as a whole batch, before any child in it
registers: if the already-running detached count plus the batch size would
exceed `max_background`, the whole call is refused rather than registering a
partial batch. This is on top of, not instead of, `max_parallel` bounding how
many of an *accepted* batch run concurrently (queued children do not count
toward `max_background`); the design still requires `max_parallel <=
max_background`, and profile load validates it and clamps `max_parallel` down
with a warning if a config violates it.

When escalation finds the cap full, the run is killed rather than escalated, and
the message says so:

```
[timeout: exceeded 120s; background is full (4/4), so the command was killed.
 Kill one with kill_shell(<handle>) and retry.]
```

Outstanding handles remain bounded overall because `max_spawns_per_thread: 8`
already caps total spawns in a thread.

## Carve-out: persistent bash sessions

`session: persistent` keeps one bash per thread so `cd` and virtualenv activation
persist across calls. That session cannot register-at-birth, because it is shared
and there is no individual process to hand off. Under `session: persistent`, a
timeout kills the session and reports it, exactly as today, with no escalation.

This affects nobody today: `session` defaults to `"oneshot"` and no shipped
`shell_policy.yaml` sets `persistent`. It is documented as an opt-in limitation.

## Error handling

Unchanged surfaces: `[blocked: ...]` from the permission gate, `[error: ...]` on
spawn failure, and the inline success block byte-identical to today's.

Changed surface: a stale handle now reads `[no such shell: <handle>]` and
`[no such subagent: <handle>]`, dropping "background" from both, since a
handle can now belong to an inline run too.

New surfaces: the cap-full escalation message above, and the escalation notice
naming the handle and the elapsed budget.

## Testing

71 tests exist across the four affected files (`test_shell.py`,
`test_bg_shell_store.py`, `test_bg_shell_recovery.py`,
`test_background_subagents.py`). About 19 lines reference the old tool names, so
the bulk of the migration is a mechanical rename. New coverage:

- `resolve_background` matrix: 3 policy values by 2 param values, all 6 cells
- escalation returns a handle **and** the process is still alive
- escalation with the cap full kills instead, and the message names the cap
- `background: never` plus timeout kills and leaves no registry entry
- `kill_subagent` stops a child spawned with `background=False`. This is
  impossible today and is the motivating case for the whole design.
- `dispatch_subagents` returns N handles interactive, N results headless
- inline completion deregisters, so `read_shell` on that handle is unknown
- `session: persistent` plus timeout kills the session and does not escalate
- a config with `max_parallel > max_background` loads with `max_parallel`
  clamped down and a warning emitted

## Migration

Hard rename. No deprecation aliases, no load-time warning for stale entries. A
stale `shell:run_shell_bg` in an out-of-repo `permissions.yaml` simply matches no
registered tool and has no effect.

| files | change |
| --- | --- |
| `tools/shell_models.py`, `subagents/models.py` | add `background`, `timeout_s`; delete `enable_background` |
| `tools/shell.py`, `subagents/tool.py`, `subagents/orchestrator.py` | tool collapse, register-at-birth; `__pending_j` padding survives on both the interactive (`dispatch_subagents`) and headless (`run_subagents`) paths |
| 4 x `shell_policy.yaml` | add `background: auto`, `timeout_s: 120` |
| 7 x `subagent_policy.yaml` | `enable_background: true` becomes `background: auto`; add `timeout_s: 300` |
| 4 x `permissions.yaml` | drop `_bg` entries, collapse to 3 shell strings |
| 4 test files | rename references, add the cases above |
| `AGENTS.md`, `configuring-ziro-agents` SKILL.md and config-files-reference.md | retitle the background sections |
| `app/tui/app.py`, `app/commands/builtins.py` | cosmetic strings naming old tools |

The two prior design documents under `docs/superpowers/specs/` stay as-is. They
are historical records, not live documentation.

`mypy .` stays green.

## Out of scope

- Making the graph's tool-call loop concurrent. `nodes.py` iterates
  `last.tool_calls` sequentially with the HITL interrupt inside the loop and
  resume-idempotency via `answered`. Parallel tool calls in one assistant
  message therefore execute serially, which is why `dispatch_subagents` cannot
  be replaced by N `spawn_subagent` calls the way Claude Code does it.
- Rule-based routing (regex on the command, per-command duration hints). The
  tri-state config plus timeout escalation covers the need without a rule
  engine.
- Per-call `timeout` parameters on either surface.
- Any change to the durable-shell store, recovery, or PID-reuse guard.
