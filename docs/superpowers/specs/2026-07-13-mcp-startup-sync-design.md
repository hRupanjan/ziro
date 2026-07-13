# MCP startup sync — kill the hang, fail fast, readable status

**Date:** 2026-07-13
**Status:** Design — approved for planning
**Scope:** `packages/ziro-core/src/ziro/tools/{mcp_manager,mcp_client}.py`, `ziro/runtime/runner.py`, `app/tui/{widgets,app,demo}.py`. No graph / `AgentState` / checkpoint change.

## Problem (root-caused)

Opening ziro with MCP servers (esp. Claude-Code-imported stdio servers — github,
playwright, npx/docker) leaves the footer pinned on `● connecting MCP` and servers
stuck showing `connecting`, sometimes forever.

Confirmed causes:

1. **Unbounded fallback → infinite `connecting` (the bug).** `_connect_locked` opens
   the persistent session under a `wait_for(connect_timeout)` (30s floor). On any
   failure it falls back to `_fetch_one` — `await client.get_tools(...)` with **no
   timeout** (`mcp_client.py:185`). A slow/hanging stdio server (npx/docker cold
   start) hangs that fallback indefinitely, so the server never leaves `connecting`,
   `connect_all`'s `gather` never completes, `startup_status()["mcp_done"]` never
   flips, and the footer indicator **never clears**. `_fetch_one`'s
   `except BaseException` (`mcp_client.py:188`) also swallows `CancelledError`, so it
   can't be bounded by wrapping alone.
2. **Double budget on a slow server.** Even bounded, a slow server would spend a full
   `connect_timeout` on the persistent open *then another* on the per-call fallback —
   ~60s worst case.
3. **Long fail-fast budget.** `_CONNECT_TIMEOUT_FLOOR_S = 30.0` (`mcp_manager.py:57`)
   means a dead server takes 30s to fail. (The recent `--prefer-offline` commit tuned
   per-server YAML `timeout_s`, not this floor.)
4. **Batch-gated, opaque footer.** The indicator clears only when the *whole* batch
   settles, so one slow stdio masks 4 already-connected servers, and it only ever
   reads `connecting MCP (n)` — no `3/5 connected`, no `1 failed`, no names. (The
   `McpPanel` *does* auto-poll — `set_interval(_POLL_INTERVAL_S, self._poll)` — so its
   `connecting` rows are honest, not stale.)

Turns are **not** blocked during connect (the queue drains on `build_ready`); the
damage is the never-clearing indicator, the perpetual `connecting`, and zero info.

## Goals

- **G1** — A server can **never** sit in `connecting` forever; the batch (and the
  footer) always settles.
- **G2** — Slow/dead servers fail **fast** (~15s, once — not 60s, not never).
- **G3** — The readout is **human-readable + live**: `● MCP 3/5 connected · 1 failed…`
  updating per-server, a failure-only settle summary, and a short human reason per
  errored server.

## Non-goals

- No lazy/deferred stdio connection (chosen: keep eager connect at startup). No change
  to *which* servers load or to plugin trust-gating.
- No graph/state/checkpoint change. `McpPanel` polling stays as-is.

## Design

### A. Connect flow: bound + fail-fast (`mcp_manager.py`, `mcp_client.py`)

**`_fetch_one` (`mcp_client.py`)** — re-raise cancellation so it can be bounded:
add `except asyncio.CancelledError: raise` *before* the existing
`except BaseException` (mirrors `_serve_session`'s pattern). Everything else unchanged
(still returns `[]` on a real error).

**`_connect_locked` (`mcp_manager.py`)** — restructure the connect body:

```python
timeout_s = _server_timeout(cfg)
connect_timeout = max(timeout_s, _CONNECT_TIMEOUT_FLOOR_S)   # computed early, in scope for except
...
persist_error: Exception | None = None
try:
    tools = await self._open_persistent_session(server_name, client, timeout_s)
except asyncio.TimeoutError:
    # G2: slow/unresponsive — a per-call fetch would also be slow, so fail fast
    # (don't spend a second full budget). Outer handler marks it error.
    await self._stop_owner(server_name)
    raise
except Exception as exc:
    # Fast persistent-session failure (e.g. transport unsupported) — per-call MAY work.
    logger.warning("MCP '{}' persistent session unavailable ({}: {}); using per-call fetch.",
                   server_name, type(exc).__name__, exc)
    await self._stop_owner(server_name)
    persist_error = exc
    # G1: BOUNDED — a hung per-call fetch must never pin "connecting" forever.
    tools = await asyncio.wait_for(_fetch_one(client, server_name), timeout=connect_timeout)
if persist_error is not None and not tools:
    raise RuntimeError(f"{type(persist_error).__name__}: {persist_error}") from persist_error
```

The outer `except Exception` (unchanged flow: `_close_session` + empty reingest +
`_safe_index`) marks `error` with a **human reason**:
`self._mark(server_name, state="error", last_error=humanize_mcp_error(exc, connect_timeout))`.

**`_CONNECT_TIMEOUT_FLOOR_S`: 30.0 → 15.0** (G2). Still `max(floor, per-server
timeout_s)`, so a genuinely slow server overrides via its YAML `timeout_s`.

**New helper `humanize_mcp_error(exc, timeout_s) -> str`** (module-level in
`mcp_manager.py`): unwrap `ExceptionGroup`, then map —
`asyncio.TimeoutError → "timed out ({int(timeout_s)}s)"`;
`FileNotFoundError` / `"winerror 2"` / `"no such file"` / `"not found"` →
`"command not found (is npx/uvx/docker installed?)"`;
`"connection refused"` / `"econnrefused"` → `"connection refused"`;
else the first line of `str(exc)` truncated to ~120 chars. The `McpPanel` detail strip
surfaces this reason automatically (it already renders `last_error` on the selected
row) — no panel code change needed.

### B. Live, readable readout (`runner.py`, `widgets.py`, `app.py`)

**`startup_status()` (`runner.py`)** — add two counts alongside the existing ones:

```python
connecting = connected = errored = total = 0
if self.mcp_manager is not None:
    st = self.mcp_manager.status()
    total = len(st)
    for s in st.values():
        if s.state == "connecting":   connecting += 1
        elif s.state == "connected":  connected += 1
        elif s.state == "error":      errored += 1
# ... dict gains:
"mcp_connected": connected,
"mcp_error": errored,
```

**Footer `_startup_prefix` (`widgets.py`)** — replace the `connecting MCP (n)` branch:

```python
if status.get("mcp_total") and not status.get("mcp_done"):
    seg = f"MCP {status.get('mcp_connected', 0)}/{status.get('mcp_total', 0)} connected"
    if status.get("mcp_error"):
        seg += f" · {status.get('mcp_error')} failed"
    parts.append(seg)
```

Updates live as `gather` settles (fast http/sse servers show immediately); the segment
drops once `mcp_done`, and the whole indicator clears on `ready` (unchanged).

**Settle summary (`app.py`, failure-only)** — in `on_startup_ticked`, detect the
`mcp_done` False→True transition and post a one-line dim transcript summary **only if
≥1 server errored**:

```python
def on_startup_ticked(self, msg: StartupTicked) -> None:
    self.store.startup = msg.status
    self.store.build_ready = bool(msg.status.get("build_ready"))
    done = bool(msg.status.get("mcp_done"))
    if done and not self._prev_mcp_done and msg.status.get("mcp_total"):
        self._maybe_post_mcp_summary()
    self._prev_mcp_done = done
```

`self._prev_mcp_done` initialised `True` in `__init__` (the boot-phase tick posts
`mcp_done: True`; the real connect drives it True→False→True, so the summary fires
exactly once when the initial `connect_all` settles). `_maybe_post_mcp_summary` reads
`self.runner.mcp_manager.status()`, and only when there are errors writes e.g.
`[dim]MCP: 4/5 connected · 1 failed — github: timed out (15s). Ctrl+O for details.[/dim]`
(names up to ~3 failed servers with their reason). All-connected runs stay silent.

**`demo.py`** — add `"mcp_connected"`/`"mcp_error"` to the `ScriptedRunner.startup_status`
stub so the demo/footer render the new fields (footer uses `.get(...)` defaults, so
this is belt-and-braces).

## Components & boundaries

| Unit | Responsibility | Change |
|---|---|---|
| `mcp_client._fetch_one` | Re-raise `CancelledError` so it's bindable to a timeout | Modify |
| `mcp_manager._connect_locked` | Early `connect_timeout`; skip fallback on timeout; bounded fallback; humanized error | Modify |
| `mcp_manager.humanize_mcp_error` | Raw exception → short human reason | New |
| `mcp_manager._CONNECT_TIMEOUT_FLOOR_S` | 30 → 15 | Modify |
| `runner.startup_status` | `+mcp_connected`, `+mcp_error` counts | Modify |
| `widgets.StatusFooter._startup_prefix` | `MCP n/total connected · k failed` | Modify |
| `app.on_startup_ticked` + `_maybe_post_mcp_summary` | Failure-only settle summary, once per launch | Modify/New |
| `demo.ScriptedRunner.startup_status` | New keys in the stub | Modify |

## Error handling / edge cases

- **Fallback hangs** → `wait_for(connect_timeout)` cancels it; `_fetch_one` re-raises
  `CancelledError`; outer handler marks `error("timed out")`. Never `connecting`
  forever. (G1)
- **Persistent open times out** → no fallback; marked `error` fast. (G2)
- **0 servers configured** → `mcp_total == 0`; footer shows no MCP segment; no summary.
- **All connected** → summary silent; footer clears on `ready`.
- **Agent switch / full `_rebuild`** reconnects MCP (new `_mcp_task`) → `mcp_done`
  cycles → summary may fire again (informative, acceptable). `/model` `_rebuild_graph`
  reuses MCP (no task) → no spurious summary.
- **`humanize_mcp_error`** never raises (pure string mapping over `str(exc)`).

## Testing

- **Bounded fallback (G1):** a fake client whose persistent session raises fast and
  whose `get_tools` hangs → `_connect_locked` returns `state="error"` within
  ~`connect_timeout`, never pending. (Use a short per-server `timeout_s` to keep the
  test fast.)
- **`_fetch_one` cancels:** `asyncio.wait_for(_fetch_one(hanging_client), 0.05)` raises
  `TimeoutError` (proves `CancelledError` is re-raised, not swallowed).
- **Skip fallback on timeout (G2):** a fake whose persistent open times out → the
  per-call path is **not** entered (spy on `get_tools`), state `error`.
- **Happy path:** persistent errors fast, per-call returns tools → `state="connected"`,
  tools ingested.
- **`humanize_mcp_error`:** `TimeoutError → "timed out (15s)"`; `FileNotFoundError →
  "command not found…"`; `"Connection refused" → "connection refused"`; long message
  truncates.
- **`startup_status` counts:** a manager with 3 connected / 1 connecting / 1 error →
  `mcp_connected==3`, `mcp_error==1`, `mcp_connecting==1`, `mcp_total==5`.
- **Footer:** `_startup_prefix({mcp_total:5, mcp_connected:3, mcp_error:1,
  mcp_done:False, build_ready:True, model_ready:True})` contains
  `"MCP 3/5 connected · 1 failed"`; with `mcp_done:True` the segment is absent.
- **Settle summary:** an App tick sequence …False→True with an errored server posts one
  dim summary naming it; an all-connected settle posts nothing; a second True tick
  doesn't re-post.
- Match existing MCP test patterns (`tests/test_mcp*.py`); keep offline (fakes, no real
  subprocess/network).

## Rollout / compatibility

- Pure robustness + UX change; no config/state migration. Existing `mcp_servers.yaml`
  per-server `timeout_s` overrides still win over the (now lower) floor.
