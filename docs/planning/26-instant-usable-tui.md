# Instant Usable TUI Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.
>
> Plan **26** · Track **I** (Performance & Startup) · Hard deps: **F25** (shipped) ·
> Size: **M/L**. Roadmap card: [`../../ROADMAP.md`](../../ROADMAP.md) **F26**.

**Goal:** Make the Textual TUI **appear in well under a second and be usable
immediately** — accepting input, showing the transcript and footer — while the heavy
ML/LLM imports and graph build finish on a background thread; any turn typed before
the engine is ready is **queued** and runs the moment it is, so nothing is removed
and nothing is lost.

**Architecture:** Split "paint the shell" from "build the engine." The shell is pure
Textual (no torch); the engine (torch + langchain + the compiled graph) builds on the
existing background graph-loop thread. The app boots with **no runner**, renders a
responsive `● starting…` shell, queues input, and is handed the ready runner via a
thread-safe callback — at which point commands register, the footer fills in, and the
queue drains in order.

**Tech Stack:** Textual (already used), `threading`/`asyncio` (already used), the F25
`startup_status` + footer indicator, the F13 input-buffer pattern. No new dependency.

## Global Constraints

- **Remove nothing.** Every feature (guardrails, MCP, voice, subagents, commands,
  approvals) works exactly as today once the engine is ready. This plan changes
  *when* things load and *how input is gated*, never *what* loads.
- **Never run a turn without a built graph.** Input before readiness is queued, not
  dropped and not run against a half-built engine.
- **No graph/`AgentState`/checkpoint change.** Driver-layer + TUI-layer only.
- **Dev-first**, carries to prod unchanged (no backend-specific behaviour).
- **`mypy .` clean** on touched files; the headless `-p`/`chat_once` path is
  untouched (it already awaits its build — only the **interactive TUI** changes).

---

## Context

`python -m app.main --user X` shows the TUI at **~10-11s** (measured), all of it a
blank/frozen terminal. The model load (F24) and MCP connect (F25) are already off the
critical path; what remains is **work that must finish before the graph can run a
turn**, split two ways:

| Cost | Time (measured) | Why |
|---|---|---|
| Heavy imports | **~5.7s** | `from app.cli.runner import TurnRunner` and `from app.commands.builtins import register_builtins` (line 34, via `app.commands.session` → graph → langchain) drag in **torch** at module load. |
| Graph build | **~5s** | `runner.session()` → `_rebuild` → `build_graph` (LangGraph compile + node/persona wiring + the LLM client). |

Today's launcher serializes all of it before the first paint
([`app/main.py:396-461`](../../app/main.py) `_launch_tui`): it imports the TUI (torch),
builds the runner, runs `runner.session()` on a background loop, and **blocks on
`started.wait()`** ([`app/main.py:447`](../../app/main.py)) before calling `app.run()`.
So the screen is empty for imports + build.

### The enabling facts (measured)

1. **The shell is torch-free.** `import app.tui.modals/theme/widgets` and
   `app.graph.interrupts` load with **`torch` absent** from `sys.modules`. Only two
   module-level imports in [`app/tui/app.py`](../../app/tui/app.py) pull torch:
   `from app.cli.runner import TurnRunner` (line 22, used **only** as a type
   annotation) and `from app.commands.builtins import register_builtins` (line 34).
   Defer those two and `import DeepAgentTUI` costs only Textual (~1.7s the first time,
   then cached) — **no torch**.
2. **The engine already runs on its own thread.** `_launch_tui` builds the session on
   a dedicated `graph_loop` ([`app/main.py:422-446`](../../app/main.py)) and turns are
   marshalled to it via `run_coroutine_threadsafe`
   ([`app/tui/app.py:158-176`](../../app/cli/runner.py)). So the build can finish
   *after* the app paints, and turns still execute correctly once `runner.graph` is set.
3. **F25 already polls readiness.** `TurnRunner.startup_status()` + the footer
   `_tick_startup` timer ([`app/tui/app.py` on_mount](../../app/tui/app.py)) already
   tick every 0.4s; we extend them to know when the build is ready and to drain the
   input queue.

### Why this is the "in between"

It is not "fast but a frozen mock" and not "correct but a 10s blank screen." The shell
is real and interactive in <1s; the engine arrives behind it; input typed in the gap
is queued and runs. True *time-to-first-reply* is unchanged (the import+build is real
work) — but the terminal is **never blank or hung**, which is the actual complaint.

## Goals / Non-Goals

**Goals**

1. **Shell paints in <1s** (Phase 2) — `DeepAgentTUI` imports torch-free; the heavy
   imports happen on the background thread.
2. **The shell is usable immediately** — input box accepts text; transcript, header,
   and footer render; torch-free slash commands (`/help`, `/quit`, `/clear`) work.
3. **Input is queued, never lost** — a turn (or engine-dependent command) submitted
   before the engine is ready is buffered and runs, in order, the moment it is.
4. **Honest booting indicator** — the footer shows `● starting…` (reusing F25) until
   the engine is ready, then clears; a queued turn shows a "queued — starting…" line.
5. **Nothing removed** — once ready, every feature behaves exactly as today.
6. **Incremental + safe** — Phase 1 lands the non-blocking launch + queue (paint after
   imports, ~5.7s, low risk); Phase 2 adds the torch-free import + late-bound runner
   (<1s, the speed win). Either is shippable alone.

**Non-Goals**

- **No headless (`-p`/`chat_once`) change** — it already awaits its build for its one
  turn; correctness there must not regress.
- **No graph/`AgentState`/persona change.**
- **No new way to *run* turns** — queued turns funnel through the existing
  `_start_turn`/`run_turn`; we only delay *when* they start.
- **No agent-picker rework** — the console picker (no `--agent`) still runs before the
  TUI (it needs user input, not load time); optional TUI-modal picker is out of scope.
- **No attempt to delete torch** — it is required by embeddings + the DeBERTa guardrail;
  Phase 2 *moves* its import off the paint thread, it does not remove it.

## Key abstractions

### 1. Build-readiness signal on `TurnRunner` (`app/cli/runner.py`)

The app needs one boolean: is the graph built? `self.graph` already is `None` until
`_wire_graph` runs. Expose it through `startup_status()` (extend the F25 dict) so the
existing footer poll learns about it for free:

```python
# app/cli/runner.py — startup_status() (ADD build_ready; keep all F25 keys)
def startup_status(self) -> dict:
    from app.core.embeddings import get_provider
    model_ready = get_provider().is_ready()
    task = self._mcp_task
    mcp_done = task is None or task.done()
    connecting = total = 0
    if self.mcp_manager is not None:
        st = self.mcp_manager.status()
        total = len(st)
        connecting = sum(1 for s in st.values() if s.state == "connecting")
    build_ready = self.graph is not None          # NEW — the graph is compiled
    return {
        "build_ready": build_ready,               # NEW
        "model_ready": model_ready,
        "mcp_connecting": connecting,
        "mcp_total": total,
        "mcp_done": mcp_done,
        # ``ready`` now also requires the build to be done.
        "ready": build_ready and model_ready and mcp_done,
    }
```

> `build_ready` is the gate for running turns; `ready` (build + model + MCP) is the
> gate for *clearing* the indicator. A turn only needs `build_ready` — the model warms
> behind the first guarded turn and MCP tools arrive live (F24/F25 unchanged).

### 2. Input queue + booting gate in the TUI (`app/tui/app.py`)

The app gains a tiny pending-input buffer and a booting flag. Submitting while booting
buffers the raw text and shows a queued line; `_drain_pending` replays them in order
once `build_ready`.

```python
# app/tui/app.py — DeepAgentTUI (NEW state + gating)
# __init__:
    self._pending_input: list[str] = []   # raw lines typed before the engine is ready
    self._build_ready = False             # flipped by the startup poll

# on_input_submitted (the existing handler) — gate engine-bound work while booting:
    async def on_input_submitted(self, event: Input.Submitted) -> None:
        text = event.value.strip()
        event.input.value = ""
        if not text:
            return
        # Torch-free commands always work (registered lazily once ready, but /help and
        # /quit are safe to handle even while booting — see _try_local_command).
        if text.startswith("/") and self._try_local_command(text):
            return
        if not self._build_ready:
            self._pending_input.append(text)
            self.query_one(TranscriptLog).append_meta(f"queued (starting…): {text}")
            return
        await self._start_turn_from_text(text)

    def _drain_pending(self) -> None:
        """Replay queued input in order once the engine is ready (called from the
        startup poll on the UI thread)."""
        pending, self._pending_input = self._pending_input, []
        for text in pending:
            self.run_worker(self._start_turn_from_text(text), exclusive=False)
```

> `_start_turn_from_text` is a thin wrapper extracting the existing
> `on_input_submitted` body (build the `HumanMessage`, dispatch a command, or
> `_start_turn`). `_try_local_command` handles only the commands that need no engine
> (`/help`, `/quit`, `/clear`, `/theme`); everything else, while booting, is queued.

### 3. Non-blocking launch + late-bound runner (`app/main.py`, `app/tui/app.py`)

**Phase 1** (paint after imports): `_launch_tui` starts `app.run()` **without**
`started.wait()`. The app polls `startup_status()["build_ready"]` (already ticking via
F25) and flips `self._build_ready` + drains the queue when true.

**Phase 2** (paint before imports): `app.tui.app` is made torch-free (defer the two
imports), and the app boots with `runner=None`. The background thread imports the heavy
stack, builds the session, and hands the runner back via `app.call_from_thread`:

```python
# app/tui/app.py — torch-free imports (CHANGED)
# line 22:  from app.cli.runner import TurnRunner          → move under TYPE_CHECKING
# line 34:  from app.commands.builtins import register_builtins → delete (lazy below)

# __init__ no longer requires a built runner:
    def __init__(self, *, graph_loop=None, initial_theme=None) -> None:
        super().__init__()
        self.runner = None            # late-bound; set by attach_runner()
        self._initial_theme = initial_theme
        self._graph_loop = graph_loop
        self.commands = None          # registered in attach_runner (register_builtins → torch)
        ...

    def attach_runner(self, runner) -> None:
        """Called via call_from_thread once the background build finishes. Wires the
        ready runner, registers commands (now that torch is loaded), and repaints."""
        from app.commands.builtins import register_builtins   # lazy: pulls torch
        from app.commands.registry import CommandRegistry
        self.runner = runner
        self.commands = CommandRegistry()
        register_builtins(self.commands)
        self._build_ready = True
        self._refresh_footer()
        self._drain_pending()
```

```python
# app/main.py — _launch_tui (Phase 2 shape)
def _launch_tui(args) -> bool:
    try:
        from app.tui.app import DeepAgentTUI      # torch-free now → fast
    except ImportError:
        return False
    import threading, asyncio
    _silence_console_logging(); _make_console_encoding_safe()

    graph_loop = asyncio.new_event_loop()
    app = DeepAgentTUI(graph_loop=graph_loop,
                       initial_theme=_resolve_initial_theme(getattr(args, "theme", None)))
    stop = threading.Event(); err: dict = {}

    def _bg() -> None:
        asyncio.set_event_loop(graph_loop)
        async def _hold() -> None:
            try:
                from app.cli.runner import TurnRunner          # heavy import HERE (off the UI)
                runner = TurnRunner(args.user, agent=args.agent, thread_id=args.thread,
                                    interactive=True, reasoning_effort=getattr(args, "think", None))
                async with runner.session():                  # builds graph (+bg warm/MCP)
                    app.call_from_thread(app.attach_runner, runner)
                    while not stop.is_set():
                        await asyncio.sleep(0.1)
            except BaseException as exc:                       # surface a build failure in-UI
                err["e"] = exc
                app.call_from_thread(app.boot_failed, repr(exc))
        try:
            graph_loop.run_until_complete(_hold())
        finally:
            graph_loop.close()

    thread = threading.Thread(target=_bg, name="deepagent-graph", daemon=True)
    thread.start()
    try:
        app.run()                                             # paints the shell immediately
    finally:
        stop.set()
        graph_loop.call_soon_threadsafe(lambda: None)
        thread.join(timeout=5)
    return True
```

> Phase 1 is the same shape but keeps the top-of-`_launch_tui` torch imports (so the
> heavy import is on the main thread, paint at ~5.7s) and passes the already-built
> runner; Phase 2 moves the import into `_bg` and late-binds via `attach_runner`. The
> `boot_failed(msg)` method paints the error in the transcript instead of crashing.

## Architecture

```
PHASE 2 (instant shell):
  main thread:  import app.tui.app (TORCH-FREE, ~1.7s Textual) ─► app.run() ─► SHELL PAINTS (<1s after import)
                       │                                              │  footer: ● starting…   input: accepted→queued
                       └── starts ──┐                                 │
  graph thread: ─────────────────► import TurnRunner (torch ~5.7s) ─► runner.session() (build ~5s)
                                          └────────────────────────────────► call_from_thread(attach_runner)
                                                                                   │ register commands, footer fills,
                                                                                   ▼ _drain_pending() runs queued turns
  user types in the gap ──► _pending_input ──────────────────────────────────────► runs in order, on the graph loop

  Graph topology / turn execution: UNCHANGED (runs on graph_loop exactly as today).
```

Properties:

- **Time-to-visible:** Phase 1 ≈ import time (~5.7s); Phase 2 ≈ Textual import (<1s,
  cached). Time-to-*interactive-engine* is unchanged (import+build is real work) — but
  the gap is a live, typing-accepting UI, not a frozen terminal.
- **Correctness:** a turn never starts before `build_ready`; queued turns run through
  the unchanged `_start_turn`. Engine-bound commands (`/agent`, `/model`, `/think`) are
  queued while booting and applied in order once ready.
- **Failure:** a build error is shown in the transcript (`boot_failed`) rather than a
  blank screen or stack trace; the shell stays usable for `/quit`.

## State changes

**None in `AgentState`.** New runtime state is UI-local: `self._pending_input`,
`self._build_ready`, late-bound `self.runner`/`self.commands`, plus one added key
(`build_ready`) in the F25 `startup_status()` dict. No checkpoint/persona/graph change.

## File-level changes

```
app/cli/runner.py     # CHANGED — startup_status() adds build_ready; ready requires it
app/tui/app.py        # CHANGED — torch-free imports (Phase 2); late-bound runner +
                      #           attach_runner/boot_failed; _pending_input + booting gate;
                      #           _try_local_command; _drain_pending; _start_turn_from_text;
                      #           on_mount tolerates runner=None; _tick_startup flips _build_ready
app/tui/widgets.py    # CHANGED (small) — TranscriptLog.append_meta (if absent) for the
                      #           "queued (starting…)" line; StatusFooter booting text
app/main.py           # CHANGED — _launch_tui: don't block on started.wait() (Phase 1);
                      #           move heavy import to _bg + attach_runner (Phase 2)
tests/test_instant_tui.py  # NEW
```

## Integration points

| Where | File:line (current) | Change |
|---|---|---|
| Launcher blocks on build | [`app/main.py:447`](../../app/main.py) | Phase 1: start `app.run()` without `started.wait()`. Phase 2: move `from app.cli.runner import TurnRunner` into `_bg`; late-bind via `attach_runner`. |
| TUI torch imports | [`app/tui/app.py:22`](../../app/tui/app.py), [`:34`](../../app/tui/app.py) | line 22 → `TYPE_CHECKING`; line 34 (`register_builtins`) → lazy inside `attach_runner`. |
| Readiness signal | [`app/cli/runner.py` `startup_status`](../../app/cli/runner.py) (F25) | add `build_ready = self.graph is not None`; `ready` requires it. |
| Startup poll | [`app/tui/app.py` `_tick_startup`](../../app/tui/app.py) (F25) | flip `self._build_ready` + `_drain_pending()` when `build_ready` turns true; still stop on `ready`. |
| Input handler | [`app/tui/app.py` `on_input_submitted`](../../app/tui/app.py) | gate engine-bound input → queue while booting; torch-free commands handled inline. |
| Footer/header session | [`app/tui/app.py` `_refresh_footer`](../../app/tui/app.py) | tolerate `runner=None` (show "starting…"); fill in on `attach_runner`. |
| Turn execution | [`app/tui/app.py` `_start_turn`/`_submit_turn`](../../app/tui/app.py) | **unchanged** — queued turns funnel through it once ready. |
| Headless path | [`app/cli/runner.py` `print_once`](../../app/cli/runner.py) | **unchanged** — still awaits its build. |

## Risks

| Risk | Mitigation |
|------|-----------|
| **A turn runs before the graph is built** (crash / None graph). | Every engine-bound submit is gated on `self._build_ready`; turns only ever start via `_start_turn`, which is reached only after `build_ready`. A test submits while booting and asserts it queues (no `_start_turn` call) then runs after `attach_runner`. |
| **`attach_runner` runs on the wrong thread** (Textual is not thread-safe). | The background thread calls it strictly via `app.call_from_thread(app.attach_runner, runner)`; all widget mutation happens on the UI thread. |
| **Torch leaks back into the shell import** (regression silently re-blocks paint). | A test imports `app.tui.app` in a subprocess and asserts `"torch" not in sys.modules` — guards the Phase-2 win permanently. |
| **Engine-bound command typed while booting** (`/agent x`). | Queued like a turn and applied in order once ready (it routes through the same dispatch after `attach_runner` registers commands). Torch-free `/help`/`/quit`/`/clear` handled inline so the user is never stuck. |
| **Build failure leaves a dead shell.** | `_bg` catches `BaseException` and calls `app.boot_failed(msg)`, which prints the error in the transcript and keeps `/quit` working — never a blank screen or raw traceback. |
| **`self.runner is None` dereference** in an existing method that assumed it. | Audit every `self.runner.` use; guard the ones reachable while booting (footer, side pane, key actions) to no-op/placeholder until `attach_runner`. Enumerated in Task 4. |
| **Queued-input ordering vs an interrupt/approval.** | Queue drains sequentially via `run_worker(..., exclusive=False)` but each turn still runs in the existing exclusive turn worker, so turns serialize exactly as today; an approval modal still blocks its own turn. |

## Acceptance criteria

1. **Torch-free shell import.** In a fresh subprocess, `import app.tui.app` leaves
   `torch` **absent** from `sys.modules` (Phase 2).
2. **Paint before build.** Launching the TUI, the shell (input + footer) is responsive
   while `runner` is still `None`; `attach_runner` later wires it up. (Asserted by a
   headless harness that drives `DeepAgentTUI` with a fake late-bound runner.)
3. **Input queued, not lost.** Submitting two lines while `_build_ready` is False
   buffers them (no turn starts); after `attach_runner`, both run in order through
   `_start_turn_from_text`.
4. **Torch-free commands work while booting.** `/help` and `/quit` are handled with
   `runner is None`.
5. **Indicator honest.** Footer shows `● starting…` until `ready`; a queued turn shows
   a "queued (starting…)" transcript line; both clear/resolve once ready.
6. **Nothing removed.** After `attach_runner`, a normal turn, `/agent`, `/model`,
   `/think`, an approval modal, and MCP tools all behave exactly as today (existing
   `tests/test_tui.py` + `test_runner.py` + `test_thinking.py` pass unchanged).
7. **Headless unchanged.** `-p`/`chat_once` JSON contract and behaviour byte-identical.
8. **`mypy .`** clean on touched files; full suite green (minus unrelated pre-existing).

## Testing

`tests/test_instant_tui.py` — offline; drive `DeepAgentTUI` via Textual's
`run_test()` pilot harness (already used by `tests/test_tui.py`) with a **fake runner**
(a light object exposing `profile`, `active_model`, `thread_id`, `reasoning_effort`,
`startup_status()`, and a recording `run_turn`), so no real graph/model is built:

- **Torch-free import** — `subprocess` runs `python -c "import app.tui.app, sys;
  assert 'torch' not in sys.modules"`; exit 0.
- **Boots without a runner** — `DeepAgentTUI(graph_loop=None)` mounts; footer renders a
  "starting…" line; `self.runner is None`, `self._build_ready is False`.
- **Queue while booting** — submit "hello" then "world" via the pilot; assert
  `_pending_input == ["hello", "world"]` and the fake runner's `run_turn` was **not**
  called; each got a "queued (starting…)" transcript line.
- **attach_runner drains in order** — call `attach_runner(fake)`; assert
  `self.runner is fake`, `self._build_ready is True`, commands registered, and
  `run_turn` was called twice with "hello" then "world".
- **Torch-free command while booting** — submit `/help`; assert it rendered help and
  did **not** queue; `/quit` triggers exit with `runner is None`.
- **startup_status build_ready** — a `TurnRunner` with `graph=None` →
  `build_ready False`, `ready False`; set a sentinel `graph` → `build_ready True`.
- **boot_failed** — call `app.boot_failed("BoomError")`; transcript shows the error;
  the input box still accepts `/quit`.
- **No-regression** — `tests/test_tui.py`, `test_runner.py`, `test_thinking.py`,
  `test_startup_mcp.py` pass unchanged; `mypy .` clean. Manual smoke: launch with and
  without `--agent`, type during the boot gap, confirm the queued turn runs once ready,
  and that `/agent`/`/model`/approval all work after.

## Phased task checklist

### Task 1 — `build_ready` in `startup_status` (the gate; no UI)

**Files:** Modify [`app/cli/runner.py`](../../app/cli/runner.py); Test
`tests/test_instant_tui.py`.

- [ ] **Step 1: Write the failing test**
```python
def test_startup_status_build_ready(monkeypatch):
    from tests.test_startup_mcp import _make_runner   # reuse the light-runner helper
    r = _make_runner(monkeypatch, interactive=True)
    from app.core import embeddings as emb
    monkeypatch.setattr(emb, "get_provider", lambda: type("P", (), {"is_ready": lambda s: True})())
    r.graph = None
    assert r.startup_status()["build_ready"] is False
    assert r.startup_status()["ready"] is False
    r.graph = object()          # sentinel "compiled graph"
    s = r.startup_status()
    assert s["build_ready"] is True
```
- [ ] **Step 2: Run it — expect KeyError `build_ready` / FAIL.** `pytest tests/test_instant_tui.py::test_startup_status_build_ready -v`
- [ ] **Step 3: Implement** the `build_ready` addition shown in **Key abstractions (1)**.
- [ ] **Step 4: Run it — PASS.**
- [ ] **Step 5: Commit** `F26 Task 1: startup_status.build_ready gate`.

### Task 2 — Booting state + input queue + local commands (TUI, runner-agnostic)

**Files:** Modify [`app/tui/app.py`](../../app/tui/app.py),
[`app/tui/widgets.py`](../../app/tui/widgets.py); Test `tests/test_instant_tui.py`.

- [ ] **Step 1: Write failing tests** for: (a) boots with `runner=None`; (b) two
  submits while `_build_ready=False` land in `_pending_input` and call no `run_turn`;
  (c) `/help` while booting renders and does not queue. (Full fake-runner harness in
  **Testing**.)
- [ ] **Step 2: Run — FAIL** (`attach_runner`/`_pending_input` absent).
- [ ] **Step 3: Implement** `__init__` late-bind (`runner=None`, `_pending_input`,
  `_build_ready`, `commands=None`), `on_input_submitted` gate, `_try_local_command`,
  `_start_turn_from_text` (extracted from the old handler), `_drain_pending`,
  `boot_failed`, and `_refresh_footer`/`on_mount` tolerating `runner=None`. Add
  `TranscriptLog.append_meta` if missing.
- [ ] **Step 4: Run — PASS.**
- [ ] **Step 5: Commit** `F26 Task 2: TUI boots runner-less, queues input`.

### Task 3 — `attach_runner` + poll-drains-queue + `_tick_startup` (wire-up)

**Files:** Modify [`app/tui/app.py`](../../app/tui/app.py); Test `tests/test_instant_tui.py`.

- [ ] **Step 1: Write failing test** — `attach_runner(fake)` sets `runner`,
  `_build_ready=True`, registers commands, and drains `_pending_input` so `run_turn`
  is called in order ("hello", "world").
- [ ] **Step 2: Run — FAIL.**
- [ ] **Step 3: Implement** `attach_runner` (lazy `register_builtins` import) and make
  `_tick_startup` flip `self._build_ready` + call `_drain_pending()` when
  `startup_status()["build_ready"]`.
- [ ] **Step 4: Run — PASS.**
- [ ] **Step 5: Commit** `F26 Task 3: attach_runner + drain queue on ready`.

### Task 4 — Torch-free shell import (Phase 2 enabler)

**Files:** Modify [`app/tui/app.py`](../../app/tui/app.py); Test `tests/test_instant_tui.py`.

- [ ] **Step 1: Write failing test** — subprocess `import app.tui.app` asserts
  `"torch" not in sys.modules`.
- [ ] **Step 2: Run — FAIL** (torch present via lines 22/34).
- [ ] **Step 3: Implement** — move `from app.cli.runner import TurnRunner` (line 22) under
  `TYPE_CHECKING`; delete the module-level `from app.commands.builtins import
  register_builtins` (line 34) — it is imported lazily in `attach_runner` (Task 3).
  Audit every `self.runner.`/`self.commands.` use reachable before `attach_runner`
  (footer, side pane, key bindings, suggestions) and guard each with an `is not None`
  check or early return.
- [ ] **Step 4: Run — PASS;** also run `tests/test_tui.py` to prove the shell still
  composes.
- [ ] **Step 5: Commit** `F26 Task 4: torch-free TUI shell import`.

### Task 5 — Non-blocking launcher + late-bound build (`app/main.py`)

**Files:** Modify [`app/main.py`](../../app/main.py); Test `tests/test_instant_tui.py`
(launcher unit) + manual smoke.

- [ ] **Step 1: Write failing test** — a unit test for a small extracted helper
  `_build_runner_in_background(app, args, graph_loop, stop)` that, given a fake app +
  a stubbed `TurnRunner.session`, calls `app.call_from_thread(app.attach_runner, ...)`
  exactly once (assert via a recording fake) and never blocks the caller.
- [ ] **Step 2: Run — FAIL** (helper absent).
- [ ] **Step 3: Implement** the `_launch_tui` reshape in **Key abstractions (3)**: build
  the app first, move the heavy import + `runner.session()` into `_bg`, call
  `attach_runner` via `call_from_thread`, start `app.run()` without `started.wait()`,
  and route a build failure to `boot_failed`.
- [ ] **Step 4: Run — PASS.**
- [ ] **Step 5: Manual smoke** — `python -m app.main --user dev --agent default`: shell
  appears immediately, footer shows `● starting…`, typing during the gap queues, the
  queued turn runs once ready; repeat without `--agent` (picker first). Commit
  `F26 Task 5: non-blocking TUI launch with late-bound build`.

### Task 6 — Docs + full verification

**Files:** Modify [`CLAUDE.md`](../../CLAUDE.md), [`ROADMAP.md`](../../ROADMAP.md).

- [ ] **Step 1:** CLAUDE.md — note the instant-usable-TUI behaviour (shell paints
  torch-free; engine builds in the background; input queues until ready) under the
  Track-E / F24 section.
- [ ] **Step 2:** Run `mypy .` (clean on touched files) and the full suite (green minus
  unrelated pre-existing); fix any regression.
- [ ] **Step 3: Commit** `F26 Task 6: docs + verification`.

## Self-Review

- **Spec coverage:** shell-fast (Task 4/5) ✓; usable/queue (Task 2/3) ✓; nothing
  removed (gating + unchanged `_start_turn`, Task 2/6) ✓; honest indicator (Task 2/3,
  reuses F25) ✓; incremental (Phase 1 = Tasks 1-3+5-without-import-move; Phase 2 =
  Task 4 + import move) ✓; headless untouched ✓.
- **Placeholder scan:** none — every code step shows the code; the runner audit (Task 4)
  is an explicit enumeration step, not a vague "handle edge cases."
- **Type consistency:** `startup_status()` keys (`build_ready`/`ready`) match across
  Tasks 1/3; `attach_runner`, `_drain_pending`, `_start_turn_from_text`,
  `_try_local_command`, `boot_failed`, `_pending_input`, `_build_ready` names are used
  identically in every task that references them.
