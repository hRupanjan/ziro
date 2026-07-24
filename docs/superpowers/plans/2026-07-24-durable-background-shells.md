# Durable / Reattachable Background Shells Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Make a `run_shell_bg` process queryable and killable **after ziro restarts**. Opt-in via `shell_policy.yaml` `persist_background` (default off, today's behavior byte-identical). Design: [`docs/superpowers/specs/2026-07-24-durable-background-shells-design.md`](../specs/2026-07-24-durable-background-shells-design.md).

**Architecture:** Background output goes to a file under the thread's scratch dir (an OS pipe can't be recovered across processes); handle metadata (pid/pgid/files/start-time) is mirrored to the `BaseStore` under `("bg_shells", thread_id)` (F13's `("jobs", user_id)` precedent); a startup pass rebuilds `_BG` from the store, liveness-checking PIDs with `psutil`. Persist-marked shells survive process exit and are adopted or reaped on next start; a PID-reuse guard refuses any recovered kill whose `psutil` start-time/cmdline doesn't match.

**Tech Stack:** Python, asyncio, `psutil` (NEW dep), LangGraph `BaseStore`, pytest. Engine `ziro` under `packages/ziro-core/src/ziro/`; tests at repo-root `tests/`.

## Global Constraints

- Engine source is `packages/ziro-core/src/ziro/`; import `ziro.*` (never `app.*` in new code).
- `persist_background` default **false** ⇒ zero behavior change: no file, no store write, kill-on-exit unchanged. Assert byte-identical non-persist behavior.
- A recovered/reattached shell is **poll-only** (file tail + liveness), never a live pipe — it has no `Process` object.
- **Never kill on doubt.** A recovered `kill` requires a `psutil` identity match (start-time + cmdline) against the stored metadata; a mismatch is treated as "already gone," never killed (PID-reuse safety).
- Non-persisted shells keep today's kill-on-teardown; only persist-marked shells survive exit.
- All store/file/psutil failures are non-fatal: a persistence miss degrades to in-memory-only, never crashes a turn or teardown.
- `git commit` messages end with the repo's `Co-Authored-By: Claude Opus 4.8 (1M context)` trailer.

---

## Phase 1 — file-backed output (the enabling change)

### Task 1: `psutil` dependency + a `procinfo` liveness/identity helper

**Files:**
- Modify: `packages/ziro-core/pyproject.toml` — add `psutil`
- Create: `packages/ziro-core/src/ziro/tools/procinfo.py`
- Test: `tests/test_procinfo.py` (new)

**Interfaces:**
- `proc_identity(pid: int) -> dict | None` — `{create_time, cmdline}` for a live pid, else None (dead / access-denied → None).
- `is_alive(pid: int, identity: dict | None = None) -> bool` — live AND (if `identity` given) start-time/cmdline match; a match failure ⇒ False (PID reused).
- `kill_tree(pid: int) -> None` — cross-platform tree kill (factor out of `shell.py::_kill_tree` so both call one impl).

- [ ] **Step 1: Failing test** — spawn a real `sleep`/`timeout` child; `proc_identity(pid)` is a dict with `create_time`; `is_alive(pid, identity)` True; after kill, `is_alive` False; `is_alive(pid, {"create_time": pid_time+9999})` False (reuse guard).
- [ ] **Step 2: Run → FAIL** (`ModuleNotFoundError: procinfo`).
- [ ] **Step 3: Implement** with `psutil` (`Process(pid).create_time()`/`.cmdline()`, `psutil.pid_exists`, `NoSuchProcess`/`AccessDenied` → None/False). `uv sync` after adding the dep.
- [ ] **Step 4: Run → PASS.**

---

### Task 2: `ShellConfig` persistence fields

**Files:**
- Modify: `packages/ziro-core/src/ziro/tools/shell_models.py` — `ShellConfig`
- Test: `tests/test_shell.py`

**Interfaces:**
- `ShellConfig.persist_background: bool = False`, `ShellConfig.bg_shell_ttl_hours: int = 24`.

- [ ] **Step 1: Failing test** — `ShellConfig().persist_background is False`, `ShellConfig().bg_shell_ttl_hours == 24`.
- [ ] **Step 2: Run → FAIL.**
- [ ] **Step 3: Add the two fields** (beside `max_output_bytes`), documented as the durable-bg gate.
- [ ] **Step 4: Run → PASS.**

---

### Task 3: file-backed `BackgroundShell` output

**Files:**
- Modify: `packages/ziro-core/src/ziro/tools/shell.py` — `BackgroundShell`, `run_shell_bg`
- Test: `tests/test_shell.py`

**Interfaces:**
- `BackgroundShell` gains `out_file`/`err_file` (paths under `<scratch>/bg/<handle>.{out,err}`). `_drain` appends the stream to its file (still capped at `max_output_bytes * 10`); the read cursor is a **file offset** per stream. `read_new` reads bytes from `offset..EOF`, advances the offset.
- `run_shell_bg` resolves `<scratch>/bg/` (via the `_prep` scratch dir), passes the file paths to `BackgroundShell`. When no thread scratch is available (headless), fall back to the current in-memory buffer (files need a stable dir).

- [ ] **Step 1: Failing test** — a bg command's output lands in `<scratch>/bg/<handle>.out`; `read_shell_bg` returns it incrementally by offset; a second read after more output returns only the new bytes.
- [ ] **Step 2: Run → FAIL.**
- [ ] **Step 3: Implement** file-append drain + offset reads. Keep a tiny in-memory tail only if needed; the file is the source of truth.
- [ ] **Step 4: Run → PASS. Re-run the existing bg-shell tests — no regression (they assert on `read_shell_bg` output, which is unchanged in shape).**

**Phase 1 checkpoint:** commit. Output is file-backed and offset-read; still in-memory registry, still kill-on-exit. No durability yet, but the foundation reattach needs is in place, and big output no longer pins memory.

---

## Phase 2 — durable registry

### Task 4: mirror handle metadata to the store

**Files:**
- Modify: `packages/ziro-core/src/ziro/tools/shell.py` — `BackgroundShell` (persist on spawn/exit), `run_shell_bg`
- Create: `packages/ziro-core/src/ziro/tools/bg_shell_store.py` (thin store helper)
- Test: `tests/test_bg_shell_store.py` (new)

**Interfaces:**
- `bg_shell_store.put(store, thread_id, record: dict)` / `list(store, thread_id) -> list[dict]` / `delete(store, thread_id, handle)` — namespaced `("bg_shells", thread_id)` (mirrors `ziro/queue/worker.py` `("jobs", user_id)`).
- Record: `{handle, pid, pgid, command, cwd, out_file, err_file, create_time, started_at, status, exit_code}` (`create_time` from `procinfo.proc_identity` for the reuse guard).
- `BackgroundShell` takes an optional `on_persist(record)` callback; called on spawn (`status="running"`) and from the done-callback (`status`+`exit_code`). Only wired when `persist_background`.

- [ ] **Step 1: Failing test** — with a fake in-memory store, a persist-marked bg spawn writes a `("bg_shells", tid)` record carrying pid + out_file + create_time; on exit the record's status→completed + exit_code set; `persist_background=false` writes nothing.
- [ ] **Step 2: Run → FAIL.**
- [ ] **Step 3: Implement** the store helper + the persist callback wiring (gated on `persist_background`). Store handle reaches `run_shell_bg` via the injected config (the spawn ctx already has the store? if not, thread it — the tool has `config`, and the store is reachable via the same seam the memory tools use).
- [ ] **Step 4: Run → PASS.**

---

## Phase 3 — startup recovery

### Task 5: `ReattachedBackgroundShell` + `recover_bg_shells`

**Files:**
- Modify: `packages/ziro-core/src/ziro/tools/shell.py`
- Test: `tests/test_bg_shell_recovery.py` (new)

**Interfaces:**
- `class ReattachedBackgroundShell` — a `BackgroundShell` variant with **no** `Process`/drain task: `read_new` tails the persisted `out_file`/`err_file` from the stored offset; `running` is `procinfo.is_alive(pid, identity)`; `cancel()` uses `procinfo.kill_tree(pid)` **only after** an identity match (else treats as gone).
- `recover_bg_shells(store, thread_id) -> int` — reads `bg_shell_store.list`, for each: live+identity-match → register a `ReattachedBackgroundShell` in `_BG`; dead → finalize (fold recorded exit, delete record); returns count adopted. Idempotent.

- [ ] **Step 1: Failing test** — seed a fake store with a record pointing at a REAL live `sleep` child (correct pid+create_time) and a hand-written out_file; clear `_BG`; `recover_bg_shells(store, tid)` registers a handle; `read_shell_bg` returns the file's contents; a record with a dead pid is finalized/dropped, not registered; a record whose create_time mismatches (PID reuse) is dropped, and `kill` never touches that pid.
- [ ] **Step 2: Run → FAIL.**
- [ ] **Step 3: Implement** the reattached class + recovery walk.
- [ ] **Step 4: Run → PASS.**

---

### Task 6: wire recovery into session startup

**Files:**
- Modify: `packages/ziro-core/src/ziro/runtime/runner.py` — `TurnRunner.session()` setup (near the store open)
- Modify: `app/commands/session.py` — `ChatSession` build (same seam)
- Test: `tests/test_bg_shell_recovery.py`

**Interfaces:**
- After the store is open and the thread_id is known, call `recover_bg_shells(store, thread_id)` when `persist_background` (read from the profile's shell config). Non-fatal (try/except, log).

- [ ] **Step 1: Failing test** — a `TurnRunner`-shaped stub with a seeded store + a live child, run through the recovery hook, exposes the handle to `read_shell_bg`. (Mirror the Task-4 `test_new_thread` stub style — no full engine build.)
- [ ] **Step 2: Run → FAIL.**
- [ ] **Step 3: Implement** the hook at both build sites, gated on `persist_background`.
- [ ] **Step 4: Run → PASS.**

**Phase 3 checkpoint:** commit. A restarted ziro resuming the same thread answers `read_shell_bg`/`kill_shell_bg` for a shell still running from a dead session — the target behavior.

---

## Phase 4 — teardown + orphan semantics

### Task 7: persist-marked shells survive teardown; TTL GC + orphan reap

**Files:**
- Modify: `packages/ziro-core/src/ziro/tools/shell.py` — `close_bash_session`/`close_all_bash_sessions`, `recover_bg_shells` (GC arm)
- Test: `tests/test_bg_shell_recovery.py` + `tests/test_shell.py`

**Interfaces:**
- `close_bash_session(thread_id)`: a **persist-marked** `_BG` entry is flushed (final record) + **left running**, not killed; a non-persisted entry is killed as today. (Needs the shell to know it is persist-marked — store a flag on `BackgroundShell`.)
- `recover_bg_shells` doubles as reaper: a persisted record older than `bg_shell_ttl_hours` OR whose pid is dead → finalized + deleted; optionally kill a live-but-expired orphan (config).
- `/scratch` cleanup + thread-delete extend to `<scratch>/bg/`.

- [ ] **Step 1: Failing test** — `close_bash_session` does NOT kill a persist-marked live shell (pid still alive after) but DOES kill a non-persisted one; a record past TTL is dropped by recovery; a dead-pid record is finalized.
- [ ] **Step 2: Run → FAIL.**
- [ ] **Step 3: Implement** the teardown branch + TTL GC.
- [ ] **Step 4: Run → PASS. Re-run `tests/test_new_thread.py` + the full `tests/test_shell.py` — no regression.**

**Phase 4 checkpoint:** commit.

---

## Docs

- [ ] `CLAUDE.md` Shell Execution (F10) — add a "Durable background shells" bullet: file-backed output, `("bg_shells", thread_id)` store mirror, `recover_bg_shells` on startup, `persist_background`/`bg_shell_ttl_hours`, psutil PID-reuse guard, persist-survives-teardown.
- [ ] `README.md` shell module row — note the durable bg path + `procinfo`/`bg_shell_store`.
- [ ] `pyproject` note: `psutil` is now a runtime dep.

## Non-goals / ceilings (from the spec)

- Not the F13 queue (whole turns) — this is one shell command.
- No hard-crash orphan *prevention* (no `PR_SET_PDEATHSIG`/Job Object here) — recovery adopts/reaps on next start. That prevention is separate work.
- Reattached handles are poll-only (file tail), never a resurrected live stream.
- `ponytail:` file-tail + psutil liveness is the pragmatic 90%; a dedicated reaper daemon owning all bg processes is the heavier alternative, deferred.
