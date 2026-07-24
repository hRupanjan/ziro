# Durable / reattachable background shells

**Status:** design
**Date:** 2026-07-24
**Related:** background shell (`run_shell_bg`/`read_shell_bg`/`kill_shell_bg`,
`ziro/tools/shell.py`), F13 worker queue (`ziro/queue/worker.py` — the
store-mirrored `recover()` precedent), project scratch (`ziro/fs/scratch.py`)

## Problem

`run_shell_bg` tracks a background process in an **in-memory** registry
`_BG[thread_id][handle]`, with output drained into an in-memory `bytearray`. That
works only while the ziro process lives:

- Turn errors / graph crash / langfuse reset, **process alive**, same thread →
  `read_shell_bg` still works (`_BG` intact). This already matches Claude Code's
  "the host process survived, only the conversation resumed" behavior.
- **ziro process restarts** → `_BG` is gone. The OS process may still be running
  (orphaned after a hard kill — see the process-lifetime note in the background
  design), but ziro has **no way to reattach**: no persisted PID, no recoverable
  output. A restarted ziro cannot answer "status?" for a shell a dead session
  started.

Goal: survive a full process restart. A shell launched by `run_shell_bg` should
be **queryable and killable after ziro restarts**, the way Claude Code appeared
to reattach to an hours-long command across a dead session.

## Why the in-memory design can't be patched in place

Two hard facts drive the design:

1. **You cannot recover an OS pipe across processes.** A restarted ziro did not
   spawn the child, so it never held the child's stdout/stderr file descriptors.
   The live-drain task model (`BackgroundShell._drain` reading `proc.stdout`) is
   unrecoverable. Reattached output MUST come from a **file** the child writes,
   tailed by offset — not a pipe.
2. **The registry must outlive the process.** In-memory `_BG` → must be mirrored
   to a durable store (the F13 `("jobs", user_id)` precedent), rekeyed and
   rebuilt on startup.

So this is not a tweak to `_BG`; it is a file-backed output path + a persisted
registry + a startup recovery pass.

## Design

Four phases. Phase 1 (file-backed output) is the enabling change; 2 (durable
registry) + 3 (recovery) deliver reattach; 4 fixes the teardown/orphan
semantics the durability introduces.

### Phase 1 — file-backed output

`BackgroundShell` writes each stream to a file under the thread's scratch dir
(`resolve_scratch_dir(thread_id)`, already the sanctioned per-thread out-of-repo
area) instead of only an in-memory buffer:

- `<scratch>/bg/<handle>.out` and `<handle>.err` (or one merged `.log` — see fork
  below). The drain task appends to the file; `read_shell_bg` reads **by offset**
  (`_out_read` becomes a file position, not a bytearray slice).
- The in-memory buffer becomes a small tail cache / can be dropped entirely — the
  file is the source of truth, so a restarted process reads the same bytes the
  live process did.
- Cap stays: rotate/stop at `max_output_bytes * N`; the file is the cap unit.

This alone makes output recoverable; it is useful even without restart (large
output no longer pins memory).

### Phase 2 — durable registry

Mirror handle metadata to the `BaseStore` (the same store instance F13 uses),
namespaced `("bg_shells", thread_id)` (precedent: `("jobs", user_id)`,
`("subagent_runs", thread)`):

```
value = {handle, pid, pgid, command, cwd, out_file, err_file,
         started_at, status, exit_code}
```

Written on spawn, updated on exit (status/exit_code) by the `wait()` task. `pgid`
(POSIX process-group id) / the Windows process-group pid is stored so a
reattached process can `killpg`/`taskkill /T` the whole tree without holding the
`Process` object.

A `persist_background: bool` (ShellConfig, default **false**) gates this: only
persist-marked shells are durable. Non-persisted shells keep today's
in-memory-only, kill-on-exit behavior (byte-identical). This keeps the durable
path opt-in and the blast radius small.

### Phase 3 — startup recovery

`recover_bg_shells(store, thread_id) -> None` (mirrors `WorkerPool.recover`),
called from `TurnRunner.session()` setup (and `ChatSession`), rebuilds `_BG` for
the thread:

1. Read `("bg_shells", thread_id)` entries.
2. For each, **liveness-check the PID** (see fork on PID reuse). Live → register a
   `ReattachedBackgroundShell` (a `BackgroundShell` variant whose "drain" is a
   file tail from the persisted offset and whose `wait()` is a liveness poll,
   since it has no `Process` object). Dead → fold in the recorded exit and drop
   (or keep as a readable terminal record until GC).
3. `read_shell_bg`/`kill_shell_bg` then work against reattached handles
   transparently: read tails the file; kill uses the stored `pgid`.

Result: a restarted ziro, resuming the same thread, answers "status?" for a
shell still running from the dead session — the requested behavior.

### Phase 4 — teardown + orphan semantics

Durability changes what "clean exit" means:

- **Persist-marked shells are NOT killed on teardown.** `close_bash_session` /
  `close_all_bash_sessions` today kill every `_BG` tree. With persistence on, a
  persist-marked shell should be **left running + its state flushed**, so the
  next process can adopt it. Non-persisted shells still die on teardown.
- **Orphan GC/adopt at startup.** Recovery is also the reaper: a persisted entry
  whose PID is dead → finalized/removed; a live one → adopted. A TTL
  (`bg_shell_ttl_hours`) bounds how long a still-running orphan is tracked.
- `/scratch` / thread-delete cleanup extends to the `<scratch>/bg/` files.

## Config (`shell_policy.yaml` / `ShellConfig`)

- `persist_background: bool = false` — enable the durable path (Phase 2-4).
- `bg_shell_ttl_hours: int = 24` — GC bound for tracked orphans.
- (`max_output_bytes` already caps per-stream; now the file is the cap unit.)

## Forks — DECIDED (2026-07-24)

1. **Kill-on-exit vs leave-running → config-based, default off.**
   `persist_background: bool = false`. Off = today's kill-on-exit, byte-identical.
   On = leave persist-marked shells running across exit + recover on startup.
2. **PID reuse → use `psutil`.** Add `psutil` as a dependency; a recovered kill
   is gated on a `psutil` start-time/cmdline match, never on a bare PID.

Full rationale below.

## Genuine forks — analysis

1. **Kill-on-exit vs leave-running (the core policy).** Durability only means
   something if a persist-marked shell **survives ziro exit** — but leaving
   detached processes alive across exits is exactly the orphan behavior the
   current design avoids. **Recommendation:** `persist_background` default
   **false** (today's safe kill-on-exit unchanged); when explicitly on, leave
   persist-marked shells running and rely on Phase-3 recovery + TTL GC to adopt
   or reap. Never leave a *non*-persisted shell.
2. **PID reuse.** `os.kill(pid, 0)` liveness is unsafe alone — the OS may have
   reused the PID for an unrelated process, and a stale `kill` would then kill the
   wrong process. Mitigations: (a) store + re-verify process start-time / cmdline
   (via `psutil` if available) before trusting a PID; (b) on POSIX, kill by the
   stored `pgid` of a session we created (`setsid`), which a reused bare PID won't
   match. **Recommendation:** verify start-time/cmdline before any recovered
   `kill`; treat a mismatch as "already gone," never kill on doubt.
3. **Cross-platform liveness/kill.** `psutil` is **NOT** a current dependency
   (verified against `pyproject.toml`/`uv.lock`), and it is the clean way to get
   both liveness and the process start-time / cmdline that fork 2 needs. Options:
   (a) add `psutil` as a dep — one import, cross-platform liveness + start-time +
   `pid_exists`; (b) stay stdlib — POSIX `os.kill(pid, 0)` + `killpg`, Windows
   `tasklist`/`taskkill /T` shelled out, and encode start-time yourself
   (`/proc/<pid>/stat` btime on Linux; unavailable portably on macOS/Windows,
   weakening fork 2's PID-reuse guard). **Recommendation:** add `psutil` — the
   PID-reuse guard is a safety property (fork 2), and hand-rolling start-time
   per-OS is exactly the kind of fragile platform code `psutil` exists to delete.
4. **Separate `.out`/`.err` vs merged `.log`.** Merged matches the persistent-bash
   sentinel path (one stream) and is simpler to tail; separate preserves the
   `run_shell_bg` stdout/stderr split. **Recommendation:** keep them separate
   (two offsets) to match `read_shell_bg`'s current contract.

## Non-goals / ceilings

- **Not the F13 queue.** F13 backgrounds whole *chat turns* durably; this is a
  single *shell command*. Different layer; no attempt to unify.
- **macOS hard-crash orphan prevention** stays unsolved (no `PR_SET_PDEATHSIG`);
  recovery adopts/reaps on next start rather than preventing the orphan. The
  companion `PR_SET_PDEATHSIG` (Linux) / Job Object (Windows) work is tracked
  separately (see the background-subagents "gap" note).
- **No live streaming across processes** — a reattached handle is poll-only
  (file tail); it does not resurrect the TUI live-stream for a pre-restart shell.
- `ponytail:` file-tail recovery + PID liveness is the pragmatic 90%; a
  bulletproof supervisor (a separate reaper daemon owning all bg processes) is
  the heavier alternative, deferred unless orphan-correctness becomes critical.

## Test plan

- Phase 1: bg output lands in `<scratch>/bg/<handle>.out`; `read_shell_bg` reads
  by offset; large output does not grow memory unbounded.
- Phase 2: spawn persists a `("bg_shells", thread_id)` entry with pid/pgid/files;
  exit updates status/exit_code; `persist_background=false` persists nothing.
- Phase 3: with a fake store pre-seeded with a live PID (a real sleep child) +
  an output file, `recover_bg_shells` rebuilds a readable/killable handle;
  a dead PID folds in the recorded exit; simulate "restart" by clearing `_BG`
  then recovering.
- Phase 4: persist-marked shell survives `close_bash_session` (not killed);
  non-persisted is killed; TTL GC drops an expired orphan; PID-reuse guard
  refuses to kill a start-time mismatch.
