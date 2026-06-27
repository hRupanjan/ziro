# Background MCP Connect + Unified Startup Indicator Plan

> Plan **25** · Track **I** (Performance & Startup) · Hard deps: **F24** (shipped in
> this branch) · Size: **M**
> Roadmap card: [`../../ROADMAP.md`](../../ROADMAP.md) **F25** (Track I).

## Context

F24 took the embedding-model load off the startup critical path — measured with MCP
stubbed, the build is ready to paint at **~9.5 s** (model still warming in the
background). But the **real** TUI does not paint that fast, because the build still
**awaits MCP connect**: `TurnRunner._rebuild` does `await
self.mcp_manager.connect_all()` ([`app/cli/runner.py:155-176`](../../app/cli/runner.py))
*before* the graph is wired and `_launch_tui` signals `started.set()`
([`app/main.py:447`](../../app/main.py)). In a real config that is **~24-30 s**
(filesystem stdio spawn + remote servers + retries on any dead/misconfigured server),
so the Textual app stays blank for the whole connect.

The enabling fact: **MCP tools are deferred and the registry is shared and live.**
`McpManager.connect_all` connects every server and, per server, ingests its tools
into the shared `ToolRegistry` and re-indexes
([`app/tools/mcp_manager.py:127-199`](../../app/tools/mcp_manager.py)). The graph's
meta-tools (`search_tools`/`list_tools`) query that **live** registry, and MCP tools
are never bound to the LLM directly — they are discovered on demand. So the graph can
be built with **local tools only**, painted, and MCP tools appear in the registry as
each server connects. No core-tool resolution depends on MCP (core tools are local).

## "Defer, don't degrade" for tools

Same principle as F24, applied to availability rather than result quality:

- **Local tools** (rag, memory, tasks, handoff, webfetch, shell, subagents) are fully
  registered at paint — nothing is missing or degraded.
- **MCP tools** are *best-effort by design already* — a down/slow server degrades to
  `state="error"` and is simply absent from discovery. Backgrounding connect makes a
  *still-connecting* server look identical to a slow one for a few seconds: its tools
  are not yet in the registry, so `search_tools` does not surface them **yet**. This
  is **not wrong data** — discovery never claims a tool exists that does not, and
  never returns a worse result; it just reflects fewer tools until connect settles. An
  honest `● connecting MCP…` indicator tells the user tools are still arriving.
- **Headless (`-p` / `chat_once`) keeps awaiting** connect — the single turn must see
  the full tool surface, so only the **interactive** path backgrounds it.

## Goals / Non-Goals

**Goals**

1. **Interactive build paints before MCP settles.** `TurnRunner._rebuild` wires the
   graph with local tools, then connects MCP on a **background task** (interactive
   only); `started.set()` / the banner fire at ~paint, not after connect.
2. **MCP tools appear live** as each server connects (the manager already ingests +
   re-indexes per server — no change there).
3. **Headless unchanged** — `interactive=False` still awaits `connect_all` so the one
   turn has every tool.
4. **Clean teardown** — `session()` cancels/awaits the in-flight connect task before
   `aclose()`.
5. **A unified startup indicator** — `TurnRunner.startup_status()` exposes
   `model_ready` (F24 provider) + `mcp_connecting`/`mcp_done`; the TUI footer shows
   `● warming model · connecting MCP (n)…` until both settle, then clears. REPL banner
   shows a one-line hint.

**Non-Goals**

- **No change to `McpManager`'s connect/ingest/index logic** — F25 only changes *who
  awaits it*. (Correction, post-ship: `connect_all` was *not* actually concurrent — it
  fanned out `self.connect(n)`, but each re-took the non-reentrant topology lock, so the
  servers connected one-at-a-time. Fixed afterward by fanning out `_connect_locked`
  under a single lock hold; see the concurrency note in `mcp_manager.py:connect_all`.)
- **No graph/`AgentState` change.**
- **No REPL `ChatSession` backgrounding** in this plan (the TUI is the default face;
  the REPL keeps awaiting connect — noted as a possible follow-up).
- **No new dependency.**

## Key changes

### 1. `TurnRunner` — background connect (interactive) + task tracking (`app/cli/runner.py`)

```python
# __init__: track the in-flight connect task
self._mcp_task: "asyncio.Task | None" = None

async def _rebuild(self) -> None:
    assert self._store is not None
    from app.core.embeddings import get_provider
    get_provider().start_warming()                       # F24
    llm = self._build_llm()
    registry = build_local_registry(self._store, profile=self.profile)
    if self.mcp_manager is not None:
        await self._cancel_mcp_task()                    # F25: stop a prior connect
        await self.mcp_manager.aclose()
    self.mcp_manager = McpManager(registry, self.profile.load_mcp_config())
    self._registry = registry
    self._wire_graph(llm)                                # graph ready — paint can happen
    await self._connect_mcp()                            # F25: bg (interactive) / await (headless)

async def _connect_mcp(self) -> None:
    """Connect MCP servers. Interactive: in the BACKGROUND so the UI paints before
    servers settle (tools appear live as each connects). Headless: AWAIT — the single
    turn needs the full surface."""
    assert self.mcp_manager is not None
    if not self.interactive:
        await self.mcp_manager.connect_all()
        return
    self._mcp_task = asyncio.create_task(self.mcp_manager.connect_all())

async def _cancel_mcp_task(self) -> None:
    task, self._mcp_task = self._mcp_task, None
    if task is not None and not task.done():
        task.cancel()
        try:
            await task
        except (asyncio.CancelledError, Exception):  # noqa: BLE001 — teardown best-effort
            pass
```

`session()`'s `finally` cancels the task before `aclose()`:

```python
finally:
    await self._cancel_mcp_task()
    if self.mcp_manager is not None:
        await self.mcp_manager.aclose()
```

### 2. `TurnRunner.startup_status()` — the indicator data (`app/cli/runner.py`)

```python
def startup_status(self) -> dict:
    """Snapshot of background-warm progress for the UI indicator. Thread-safe reads
    (enum + dict copy + task.done()), callable from the TUI (UI) thread while the
    build runs on the graph loop. ``ready`` ⇒ model warm AND MCP connect settled."""
    from app.core.embeddings import get_provider
    model_ready = get_provider().is_ready()
    task = self._mcp_task
    mcp_done = task is None or task.done()
    connecting = total = 0
    if self.mcp_manager is not None:
        st = self.mcp_manager.status()                   # dict copy; keys fixed at init
        total = len(st)
        connecting = sum(1 for s in st.values() if s.state == "connecting")
    return {
        "model_ready": model_ready,
        "mcp_connecting": connecting,
        "mcp_total": total,
        "mcp_done": mcp_done,
        "ready": model_ready and mcp_done,
    }
```

### 3. TUI footer indicator (`app/tui/widgets.py` + `app/tui/app.py`)

`StatusFooter.set_startup(status)` prepends an amber `● …` indicator to the session
line while startup work is in flight, clearing to the plain line once `ready`:

```python
# app/tui/widgets.py — StatusFooter
def set_startup(self, status: dict | None) -> None:
    if not status or status.get("ready"):
        self._set(self._session_line)
        return
    parts = []
    if not status.get("model_ready"):
        parts.append("warming model")
    if not status.get("mcp_done") and status.get("mcp_total"):
        parts.append(f"connecting MCP ({status.get('mcp_connecting', 0)})")
    if not parts:
        self._set(self._session_line)
        return
    amber = active().primary
    self._set(f"[{amber}]● {' · '.join(parts)}…[/{amber}]  [dim]|[/dim]  {self._session_line}")
```

`app/tui/app.py` `on_mount` starts a poll that stops once settled:

```python
self._startup_timer = self.set_interval(0.4, self._tick_startup)

def _tick_startup(self) -> None:
    try:
        status = self.runner.startup_status()    # cross-thread reads only
    except Exception:  # noqa: BLE001 — never let the indicator crash the UI
        return
    self.query_one(StatusFooter).set_startup(status)
    if status.get("ready") and self._startup_timer is not None:
        self._startup_timer.stop()
        self._startup_timer = None
```

### 4. REPL banner hint (`app/main.py`)

After building the session, if `get_provider()` is not ready, the banner appends a
dim `(warming…)` — a one-line hint; the REPL still awaits MCP in `ChatSession` (out of
scope here).

## File-level changes

```
app/cli/runner.py     # CHANGED — _mcp_task; _connect_mcp (bg interactive / await headless);
                      #           _cancel_mcp_task; _rebuild reorder; session() cleanup;
                      #           startup_status()
app/tui/widgets.py    # CHANGED — StatusFooter.set_startup()
app/tui/app.py        # CHANGED — on_mount poll (_tick_startup) + _startup_timer
app/main.py           # CHANGED (small) — REPL banner (warming…) hint
tests/test_startup_perf.py  # +tests (background vs await; startup_status; footer render)
```

## Risks

| Risk | Mitigation |
|------|-----------|
| **A first turn needs an MCP tool before its server connects.** | MCP tools are deferred + best-effort already; a still-connecting server is indistinguishable from a slow one (no wrong data — discovery only ever returns registered tools). The indicator shows tools are still arriving; they appear within seconds. Headless (single-turn) still awaits, so its turn is complete. |
| **Background connect task leaks / fights teardown.** | `session()`'s `finally` and every `_rebuild`/`switch_agent` call `_cancel_mcp_task()` (cancel + await) before `aclose()`. |
| **Cross-thread read of provider/mcp status from the UI thread.** | `startup_status()` does only atomic reads (enum, `task.done()`) and `status()` returns a dict copy over init-fixed keys (no size-change). No mutation from the UI thread. |
| **Indicator fights `update_usage` during the first turn.** | The poll stops on `ready`; both write the session line transiently. Acceptable flicker for a few seconds; the poll is gone once settled. |
| **A turn starts while MCP is mid-connect and a tool reconnect races ingest.** | Unchanged from F18 — the manager ingests idempotently and tools bind to a generation; concurrent connect + a turn already coexist today (a `/agent` switch connects while the prior turn's tools live). |

## Acceptance criteria

1. **Interactive paints before MCP settles.** With `connect_all` made slow, an
   interactive `TurnRunner.session()` reaches its `yield` (paint) **before**
   `connect_all` completes; `self._mcp_task` is a live task. Headless
   (`interactive=False`) only returns **after** `connect_all` completes.
2. **MCP tools appear live.** After the background task completes, the registry holds
   the servers' tools (the manager ingests per server — unchanged).
3. **`startup_status()`** reports `model_ready`, `mcp_connecting`, `mcp_done`, and
   `ready = model_ready and mcp_done`.
4. **Footer indicator** shows `● warming model · connecting MCP (n)…` while in flight
   and clears to the session line once `ready`; the poll timer stops.
5. **Clean teardown** — leaving the session cancels the connect task; no
   "task was destroyed but pending" warnings; `aclose()` still runs.
6. **No regression** — `mypy .` clean; full suite green (minus the pre-existing
   context-meter failure); headless `-p` output/JSON contract unchanged.

## Phased task checklist

- [ ] **Phase 1 — Background connect + teardown (the core).**
  - [ ] `runner.py`: `_mcp_task`, `_connect_mcp`, `_cancel_mcp_task`, `_rebuild`
        reorder (wire graph → connect), `session()` cleanup.
  - [ ] tests: interactive backgrounds (paint before connect), headless awaits,
        teardown cancels the task.
- [ ] **Phase 2 — Indicator data + footer.**
  - [ ] `runner.startup_status()`.
  - [ ] `widgets.StatusFooter.set_startup()`; `app.on_mount` poll + stop-on-ready.
  - [ ] tests: `startup_status` matrix; `set_startup` render (warming / connecting /
        cleared).
- [ ] **Phase 3 — REPL banner hint + verification.**
  - [ ] `main.py` banner `(warming…)` hint.
  - [ ] end-to-end interactive timing (paint ≈ build time, not build+MCP); `mypy .` +
        full suite green.
