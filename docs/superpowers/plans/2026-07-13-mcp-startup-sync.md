# MCP Startup Sync Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A slow/dead MCP server can never pin `connecting` forever; it fails fast (~15s), and the TUI shows a live, human-readable `MCP n/total connected · k failed` readout plus a failure-only settle summary.

**Architecture:** Bound the unbounded `_fetch_one` fallback and make it cancellable; skip the fallback on a persistent-session timeout; lower the fail-fast floor to 15s; map errors to short human reasons. Add `mcp_connected`/`mcp_error` counts to `startup_status`, render them in the footer, and post a failure-only settle summary from the App. No graph/state change; turns already run during connect.

**Tech Stack:** Python 3.12, asyncio, Textual (TUI), pytest (offline — fakes/`unittest.mock.patch`, no real subprocess/network).

## Global Constraints

- `asyncio.TimeoutError is TimeoutError` (verified) — `except asyncio.TimeoutError` catches `wait_for` timeouts.
- Files: engine in `packages/ziro-core/src/ziro/…` (import `ziro.*`); TUI in `app/tui/…`.
- `_server_timeout(cfg) -> float`; `_CONNECT_TIMEOUT_FLOOR_S` is the floor; effective budget is `max(floor, per-server timeout_s)` — a server's YAML `timeout_s` still overrides the (lowered) floor.
- The footer reads status via `.get(key, default)` — adding keys is backward-safe; but also update the `demo.py` stub for completeness.
- `startup_status()` MUST keep its existing keys (`build_ready`, `model_ready`, `mcp_connecting`, `mcp_total`, `mcp_done`, `ready`) — only ADD `mcp_connected`, `mcp_error`.
- Settle summary is **failure-only** (silent on all-connected) and fires **once** per initial connect. Budget: **15s** floor.
- `mypy .` stays clean on touched files. Offline tests only.

---

## File structure

| File | Responsibility | Change |
|---|---|---|
| `packages/ziro-core/src/ziro/tools/mcp_client.py` | `_fetch_one` re-raises `CancelledError` | Modify |
| `packages/ziro-core/src/ziro/tools/mcp_manager.py` | Bound fallback, skip-on-timeout, floor 15s, `humanize_mcp_error` | Modify |
| `packages/ziro-core/src/ziro/runtime/runner.py` | `startup_status` `+mcp_connected/+mcp_error` | Modify |
| `app/tui/widgets.py` | Footer `MCP n/total connected · k failed` | Modify |
| `app/tui/demo.py` | Stub gains the new keys | Modify |
| `app/tui/app.py` | `_prev_mcp_done` + failure-only settle summary | Modify |
| `tests/test_mcp_client.py`, `tests/test_mcp_manager.py`, `tests/test_startup_mcp.py`, `tests/test_tui.py` | Tests | Modify |

---

## Task 1: Bound the fallback, fail fast, humanize errors

**Files:**
- Modify: `packages/ziro-core/src/ziro/tools/mcp_client.py` (`_fetch_one` ~182-202)
- Modify: `packages/ziro-core/src/ziro/tools/mcp_manager.py` (`_CONNECT_TIMEOUT_FLOOR_S` ~57; `_connect_locked` ~194-262; new `humanize_mcp_error`)
- Test: `tests/test_mcp_client.py`, `tests/test_mcp_manager.py`

**Interfaces:**
- Produces: `humanize_mcp_error(exc: BaseException, timeout_s: float) -> str`; `_connect_locked` never leaves a server `connecting` (always `connected`/`error`); `_fetch_one` propagates `CancelledError`.

- [ ] **Step 1: Write the failing tests**

Add to `tests/test_mcp_client.py`:

```python
def test_fetch_one_reraises_cancelled():
    """_fetch_one must NOT swallow CancelledError, so a wait_for() timeout around it
    actually fires (the fix for the never-ending 'connecting')."""
    import asyncio

    from ziro.tools.mcp_client import _fetch_one

    class _HangingClient:
        async def get_tools(self, server_name=None):
            await asyncio.Event().wait()  # hang forever
            return []

    async def go():
        with pytest.raises(asyncio.TimeoutError):
            await asyncio.wait_for(_fetch_one(_HangingClient(), "s"), timeout=0.05)

    asyncio.run(go())
```

(Ensure `import pytest` is present at the top of `tests/test_mcp_client.py`.)

Add to `tests/test_mcp_manager.py`:

```python
def test_humanize_mcp_error_maps_common_causes():
    import asyncio

    from ziro.tools.mcp_manager import humanize_mcp_error

    assert humanize_mcp_error(asyncio.TimeoutError(), 15) == "timed out (15s)"
    assert "command not found" in humanize_mcp_error(FileNotFoundError("npx"), 15)
    assert humanize_mcp_error(RuntimeError("Connection refused by host"), 15) == "connection refused"
    long = humanize_mcp_error(RuntimeError("x" * 500), 15)
    assert len(long) <= 120


def test_persistent_timeout_marks_error_without_calling_fetch(monkeypatch):
    """A persistent-session TIMEOUT must fail fast: NO per-call fallback, state=error."""
    import asyncio

    reg = _registry()
    mgr = McpManager(reg, {"servers": {"slow": {"transport": "stdio", "command": "npx",
                                                 "timeout_s": 0.05, "enabled": True}}})
    fetch_called = {"n": 0}

    async def fake_build(cfg):
        return {"transport": "stdio"}

    async def never(self, server_name, client, timeout_s):  # patched onto the class → self first
        raise asyncio.TimeoutError

    async def fake_fetch(client, name):
        fetch_called["n"] += 1
        return [_tool("x")]

    monkeypatch.setattr("ziro.tools.mcp_manager._build_connection", fake_build)
    monkeypatch.setattr("ziro.tools.mcp_manager.McpManager._build_client", lambda self, c: object())
    monkeypatch.setattr("ziro.tools.mcp_manager.McpManager._open_persistent_session", never)
    monkeypatch.setattr("ziro.tools.mcp_manager._fetch_one", fake_fetch)

    st = asyncio.run(mgr.connect("slow"))
    assert st.state == "error"
    assert "timed out" in (st.last_error or "")
    assert fetch_called["n"] == 0  # fallback skipped on timeout


def test_bounded_fallback_never_hangs(monkeypatch):
    """A fast persistent error → per-call fallback; if that fallback HANGS it is
    bounded by the connect budget and the server ends in 'error', never 'connecting'."""
    import asyncio

    reg = _registry()
    mgr = McpManager(reg, {"servers": {"h": {"transport": "stdio", "command": "npx",
                                             "timeout_s": 0.05, "enabled": True}}})

    async def fake_build(cfg):
        return {"transport": "stdio"}

    async def fast_error(self, server_name, client, timeout_s):  # patched onto class → self first
        raise RuntimeError("persistent transport unsupported")

    async def hang(client, name):
        await asyncio.Event().wait()  # would hang forever if unbounded
        return []

    monkeypatch.setattr("ziro.tools.mcp_manager._build_connection", fake_build)
    monkeypatch.setattr("ziro.tools.mcp_manager.McpManager._build_client", lambda self, c: object())
    monkeypatch.setattr("ziro.tools.mcp_manager.McpManager._open_persistent_session", fast_error)
    monkeypatch.setattr("ziro.tools.mcp_manager._fetch_one", hang)

    st = asyncio.run(asyncio.wait_for(mgr.connect("h"), timeout=5))  # test-level guard
    assert st.state == "error"
    assert "timed out" in (st.last_error or "")
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `python -m pytest tests/test_mcp_client.py::test_fetch_one_reraises_cancelled tests/test_mcp_manager.py -k "humanize or persistent_timeout or bounded_fallback" -v`
Expected: FAIL — `_fetch_one` swallows cancellation (wait_for never raises); `humanize_mcp_error` undefined; the fallback is unbounded / not timeout-skipped.

- [ ] **Step 3: `_fetch_one` re-raises `CancelledError`**

In `packages/ziro-core/src/ziro/tools/mcp_client.py`, in `_fetch_one`, add a `CancelledError` guard before the `except BaseException`:

```python
        return tools
    except asyncio.CancelledError:
        raise  # never swallow cancellation — a wait_for timeout must actually fire
    except BaseException as exc:
```

(`asyncio` is already imported in this module.)

- [ ] **Step 4: Lower the fail-fast floor**

In `packages/ziro-core/src/ziro/tools/mcp_manager.py`, change:

```python
_CONNECT_TIMEOUT_FLOOR_S = 30.0
```

to:

```python
_CONNECT_TIMEOUT_FLOOR_S = 15.0
```

(Keep the existing comment; it still applies.)

- [ ] **Step 5: Add `humanize_mcp_error`**

In `packages/ziro-core/src/ziro/tools/mcp_manager.py`, add a module-level function (place it just below `_CONNECT_TIMEOUT_FLOOR_S`):

```python
def humanize_mcp_error(exc: BaseException, timeout_s: float) -> str:
    """Map a raw connect exception to a short, human-readable reason for the panel /
    settle summary. Unwraps ExceptionGroups; never raises."""
    inner: BaseException = exc
    while getattr(inner, "exceptions", None):
        inner = inner.exceptions[0]  # type: ignore[attr-defined]
    if isinstance(inner, asyncio.TimeoutError):
        return f"timed out ({int(timeout_s)}s)"
    msg = (str(inner) or type(inner).__name__).strip()
    low = msg.lower()
    if isinstance(inner, FileNotFoundError) or "winerror 2" in low \
            or "no such file" in low or "not found" in low:
        return "command not found (is npx/uvx/docker installed?)"
    if "refused" in low or "econnrefused" in low:
        return "connection refused"
    return msg.splitlines()[0][:120]
```

- [ ] **Step 6: Restructure `_connect_locked`**

In `packages/ziro-core/src/ziro/tools/mcp_manager.py`, replace the whole `_connect_locked` method (lines ~194-262) with:

```python
    async def _connect_locked(self, server_name: str) -> ServerStatus:
        cfg = self._servers.get(server_name)
        if cfg is None:
            return self._set(
                server_name,
                ServerStatus(name=server_name, state="error", last_error="unknown server"),
            )
        self._mark(server_name, state="connecting")
        cfg = {**cfg, "__server_name__": server_name}  # tells the OAuth broker its cache
        timeout_s = _server_timeout(cfg)
        # Computed here (not only inside _open_persistent_session) so it is in scope for
        # the outer except's humanized reason AND bounds the per-call fallback below.
        connect_timeout = max(timeout_s, _CONNECT_TIMEOUT_FLOOR_S)
        try:
            conn = await _build_connection(cfg)  # may run an OAuth flow (once)
            client = self._build_client({server_name: conn})
            self._clients[server_name] = client
            persist_error: Exception | None = None
            try:
                tools = await self._open_persistent_session(server_name, client, timeout_s)
            except asyncio.TimeoutError:
                # Slow/unresponsive server: a per-call fetch would also be slow, so fail
                # fast instead of spending a SECOND full budget. Outer handler marks error.
                await self._stop_owner(server_name)
                raise
            except Exception as exc:
                logger.warning(
                    "MCP '{}' persistent session unavailable ({}: {}); using per-call fetch.",
                    server_name,
                    type(exc).__name__,
                    exc,
                )
                await self._stop_owner(server_name)
                persist_error = exc
                # BOUNDED: a hung per-call fetch must never pin the server in "connecting".
                tools = await asyncio.wait_for(
                    _fetch_one(client, server_name), timeout=connect_timeout
                )
            if persist_error is not None and not tools:
                # Both paths died — surface an honest error, not "connected, 0 tools".
                raise RuntimeError(
                    f"{type(persist_error).__name__}: {persist_error}"
                ) from persist_error
            tools = _apply_allowlist(tools, cfg.get("allowlist") or None)
            gen = self._generation.get(server_name, 0) + 1
            self._generation[server_name] = gen
            tools = [
                self._wrap_reconnect(_wrap_timeout(t, timeout_s), server_name, gen)
                for t in tools
            ]
            reingest_mcp_server(self._registry, server_name, tools)
            self._safe_index()
            return self._mark(
                server_name,
                state="connected",
                tool_count=len(tools),
                tools=[f"{server_name}:{t.name}" for t in tools],
                tool_specs=self._tool_specs(server_name),
                last_error=None,
            )
        except Exception as exc:  # auth/config error, timeout, or both-paths-dead: non-fatal
            logger.warning("MCP '{}' connect failed: {}", server_name, exc)
            await self._close_session(server_name)
            reingest_mcp_server(self._registry, server_name, [])
            self._safe_index()
            return self._mark(
                server_name,
                state="error",
                last_error=humanize_mcp_error(exc, connect_timeout),
            )
```

- [ ] **Step 7: Run the tests to verify they pass**

Run: `python -m pytest tests/test_mcp_client.py tests/test_mcp_manager.py -q`
Expected: PASS — new tests green; existing manager tests (e.g. `test_persist_failure_with_empty_fallback_is_error`, `test_connect_all_one_failure_others_connect`) still pass (a *fast* persistent failure still uses the bounded fallback; `last_error` is now humanized text, still truthy).

- [ ] **Step 8: Commit**

```bash
git add packages/ziro-core/src/ziro/tools/mcp_client.py packages/ziro-core/src/ziro/tools/mcp_manager.py tests/test_mcp_client.py tests/test_mcp_manager.py
git commit -m "fix(mcp): bound the per-call fallback + fail fast; humanize connect errors"
```

---

## Task 2: Live readout counts + footer

**Files:**
- Modify: `packages/ziro-core/src/ziro/runtime/runner.py` (`startup_status` ~379-405)
- Modify: `app/tui/widgets.py` (`_startup_prefix` ~651-670)
- Modify: `app/tui/demo.py` (`startup_status` stub ~75-77)
- Test: `tests/test_startup_mcp.py`

**Interfaces:**
- Consumes: `McpManager.status()` states.
- Produces: `startup_status()` gains `mcp_connected: int`, `mcp_error: int`; footer renders `MCP {connected}/{total} connected[ · {error} failed]`.

- [ ] **Step 1: Write the failing tests**

Add to `tests/test_startup_mcp.py`:

```python
def test_startup_status_counts_connected_and_errored(monkeypatch):
    r = _make_runner(monkeypatch, interactive=True)
    _patch_provider_ready(monkeypatch, True)
    r.mcp_manager = _FakeManager(statuses={  # type: ignore[assignment]
        "a": _Status("connected"), "b": _Status("connected"),
        "c": _Status("connecting"), "d": _Status("error"),
    })
    r._mcp_task = _Task(done=False)  # type: ignore[assignment]
    s = r.startup_status()
    assert s["mcp_connected"] == 2
    assert s["mcp_error"] == 1
    assert s["mcp_connecting"] == 1
    assert s["mcp_total"] == 4


def test_footer_shows_mcp_counts_and_failures():
    from app.tui.widgets import StatusFooter

    f = StatusFooter()
    f._session_line = "agent: x"
    f.set_startup({"model_ready": True, "mcp_done": False, "mcp_total": 5,
                   "mcp_connected": 3, "mcp_error": 1, "mcp_connecting": 1, "ready": False})
    assert "MCP 3/5 connected" in f.last_text
    assert "1 failed" in f.last_text
    # settled → the MCP segment is gone
    f.set_startup({"model_ready": True, "mcp_done": True, "mcp_total": 5,
                   "mcp_connected": 5, "mcp_error": 0, "ready": True})
    assert "MCP" not in f.last_text
```

Update the two existing footer tests in `tests/test_startup_mcp.py`:

`test_footer_set_startup_shows_warming_and_connecting` — replace its `set_startup` + MCP assertion:

```python
    f.set_startup({"model_ready": False, "mcp_done": False, "mcp_total": 2,
                   "mcp_connected": 0, "mcp_connecting": 2, "mcp_error": 0, "ready": False})
    assert "warming model" in f.last_text
    assert "MCP 0/2 connected" in f.last_text
    assert "agent: x" in f.last_text  # session line still present
```

`test_footer_set_startup_only_mcp_when_model_ready` — replace its `set_startup` + MCP assertion:

```python
    f.set_startup({"model_ready": True, "mcp_done": False, "mcp_total": 1,
                   "mcp_connected": 0, "mcp_connecting": 1, "mcp_error": 0, "ready": False})
    assert "warming model" not in f.last_text
    assert "MCP 0/1 connected" in f.last_text
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `python -m pytest tests/test_startup_mcp.py -k "counts_connected or shows_mcp_counts or shows_warming_and_connecting or only_mcp_when_model_ready" -v`
Expected: FAIL — `startup_status` has no `mcp_connected`/`mcp_error`; footer still renders `connecting MCP (n)`.

- [ ] **Step 3: Add counts to `startup_status`**

In `packages/ziro-core/src/ziro/runtime/runner.py`, in `startup_status`, replace:

```python
        connecting = total = 0
        if self.mcp_manager is not None:
            st = self.mcp_manager.status()
            total = len(st)
            connecting = sum(1 for s in st.values() if s.state == "connecting")
```

with:

```python
        connecting = connected = errored = total = 0
        if self.mcp_manager is not None:
            st = self.mcp_manager.status()
            total = len(st)
            for s in st.values():
                if s.state == "connecting":
                    connecting += 1
                elif s.state == "connected":
                    connected += 1
                elif s.state == "error":
                    errored += 1
```

And add the two keys to the returned dict (alongside `mcp_connecting`):

```python
            "mcp_connecting": connecting,
            "mcp_connected": connected,
            "mcp_error": errored,
            "mcp_total": total,
```

- [ ] **Step 4: Update the footer readout**

In `app/tui/widgets.py`, in `_startup_prefix`, replace:

```python
        if not status.get("mcp_done") and status.get("mcp_total"):
            parts.append(f"connecting MCP ({status.get('mcp_connecting', 0)})")
```

with:

```python
        if status.get("mcp_total") and not status.get("mcp_done"):
            seg = (f"MCP {status.get('mcp_connected', 0)}/"
                   f"{status.get('mcp_total', 0)} connected")
            if status.get("mcp_error"):
                seg += f" · {status.get('mcp_error')} failed"
            parts.append(seg)
```

- [ ] **Step 5: Update the demo stub**

In `app/tui/demo.py`, in `ScriptedRunner.startup_status`, add the two keys:

```python
    def startup_status(self) -> dict[str, object]:
        return {"build_ready": True, "model_ready": True, "mcp_connecting": 0,
                "mcp_connected": 0, "mcp_error": 0,
                "mcp_total": 0, "mcp_done": True, "ready": True}
```

- [ ] **Step 6: Run the tests to verify they pass**

Run: `python -m pytest tests/test_startup_mcp.py -q`
Expected: PASS (all — including the pre-existing `test_startup_status_warming_and_connecting`, which only asserts `mcp_connecting`/`mcp_total`/`mcp_done`, still present).

- [ ] **Step 7: Commit**

```bash
git add packages/ziro-core/src/ziro/runtime/runner.py app/tui/widgets.py app/tui/demo.py tests/test_startup_mcp.py
git commit -m "feat(mcp): live footer readout — MCP n/total connected + k failed"
```

---

## Task 3: Failure-only settle summary

**Files:**
- Modify: `app/tui/app.py` (`__init__` ~164-165; `on_startup_ticked` ~463-465; new `_maybe_post_mcp_summary`)
- Test: `tests/test_tui.py`

**Interfaces:**
- Consumes: Task 1's humanized `ServerStatus.last_error`; the `mcp_done` field.
- Produces: on the initial `mcp_done` False→True transition, a **failure-only**, **once-per-launch** dim transcript summary naming failed servers.

- [ ] **Step 1: Write the failing tests**

Add to `tests/test_tui.py`:

```python
class _FakeSt:
    def __init__(self, name, state, last_error=None):
        self.name, self.state, self.last_error = name, state, last_error


class _FakeMcpMgr:
    def __init__(self, statuses):
        self._s = statuses

    def status(self):
        return self._s


async def test_mcp_settle_summary_on_failure():
    from app.tui.messages import StartupTicked
    from app.tui.widgets import TranscriptLog

    runner = _FakeRunner()
    app = ZiroTUI(runner)
    async with app.run_test() as pilot:
        await pilot.pause()
        app.runner.mcp_manager = _FakeMcpMgr({  # type: ignore[attr-defined]
            "github": _FakeSt("github", "error", "timed out (15s)"),
            "fs": _FakeSt("fs", "connected"),
        })
        # connecting … then settled
        app.on_startup_ticked(StartupTicked(status={"mcp_done": False, "mcp_total": 2}))
        app.on_startup_ticked(StartupTicked(status={"mcp_done": True, "mcp_total": 2}))
        await pilot.pause()
        text = " ".join(str(line) for line in app.query_one(TranscriptLog).lines)
        assert "MCP: 1/2 connected" in text
        assert "1 failed" in text
        assert "github: timed out (15s)" in text
        # a second settled tick must NOT re-post
        n_before = len(app.query_one(TranscriptLog).lines)
        app.on_startup_ticked(StartupTicked(status={"mcp_done": True, "mcp_total": 2}))
        await pilot.pause()
        assert len(app.query_one(TranscriptLog).lines) == n_before


async def test_mcp_settle_summary_silent_when_all_connected():
    from app.tui.messages import StartupTicked
    from app.tui.widgets import TranscriptLog

    runner = _FakeRunner()
    app = ZiroTUI(runner)
    async with app.run_test() as pilot:
        await pilot.pause()
        app.runner.mcp_manager = _FakeMcpMgr({  # type: ignore[attr-defined]
            "fs": _FakeSt("fs", "connected"), "gh": _FakeSt("gh", "connected"),
        })
        app.on_startup_ticked(StartupTicked(status={"mcp_done": False, "mcp_total": 2}))
        app.on_startup_ticked(StartupTicked(status={"mcp_done": True, "mcp_total": 2}))
        await pilot.pause()
        text = " ".join(str(line) for line in app.query_one(TranscriptLog).lines)
        assert "MCP:" not in text  # clean run stays silent
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `python -m pytest tests/test_tui.py -k "mcp_settle_summary" -v`
Expected: FAIL — `on_startup_ticked` doesn't post a summary (and `_prev_mcp_done` / `_maybe_post_mcp_summary` don't exist yet).

- [ ] **Step 3: Initialise `_prev_mcp_done`**

In `app/tui/app.py`, in `ZiroTUI.__init__`, right after:

```python
        self._pending_input: list[str] = []
        self._build_ready: bool = runner is not None
```

add:

```python
        # Fires the one-time MCP settle summary on the mcp_done False→True edge.
        # Init True so the boot-phase tick (which posts mcp_done: True) isn't an edge.
        self._prev_mcp_done: bool = True
```

- [ ] **Step 4: Detect the settle edge in `on_startup_ticked`**

In `app/tui/app.py`, replace `on_startup_ticked`:

```python
    def on_startup_ticked(self, msg: StartupTicked) -> None:
        self.store.startup = msg.status
        self.store.build_ready = bool(msg.status.get("build_ready"))
        done = bool(msg.status.get("mcp_done"))
        if done and not self._prev_mcp_done and msg.status.get("mcp_total"):
            self._maybe_post_mcp_summary()
        self._prev_mcp_done = done
```

- [ ] **Step 5: Add `_maybe_post_mcp_summary`**

In `app/tui/app.py`, add the method (place it right after `on_startup_ticked`):

```python
    def _maybe_post_mcp_summary(self) -> None:
        """Failure-only: when the initial MCP connect settles, write one dim summary
        line IFF ≥1 server errored (naming up to 3 with their reason). A clean
        all-connected run stays silent — the indicator just clears."""
        if self.runner is None:
            return
        mgr = getattr(self.runner, "mcp_manager", None)
        if mgr is None:
            return
        try:
            st = mgr.status()
        except Exception:  # noqa: BLE001 — a summary must never wedge the UI
            return
        failed = [s for s in st.values() if s.state == "error"]
        if not failed:
            return
        total = len(st)
        connected = sum(1 for s in st.values() if s.state == "connected")
        named = ", ".join(f"{s.name}: {s.last_error}" for s in failed[:3])
        more = f" (+{len(failed) - 3} more)" if len(failed) > 3 else ""
        try:
            self.query_one(TranscriptLog).write(
                f"[dim]MCP: {connected}/{total} connected · {len(failed)} failed — "
                f"{named}{more}. Ctrl+O for details.[/dim]"
            )
        except Exception:  # noqa: BLE001
            pass
```

- [ ] **Step 6: Run the tests to verify they pass**

Run: `python -m pytest tests/test_tui.py -k "mcp_settle_summary" -v`
Expected: PASS (failure summary posts once; clean run silent).

- [ ] **Step 7: Full TUI suite for regressions**

Run: `python -m pytest tests/test_tui.py -q`
Expected: PASS.

- [ ] **Step 8: Commit**

```bash
git add app/tui/app.py tests/test_tui.py
git commit -m "feat(mcp): failure-only settle summary in the transcript"
```

---

## Task 4: Snapshots + mypy + full verification (controller-run)

**Files:**
- Modify: `tests/__snapshots__/` (regenerated only if the footer text change shifts a baseline).

**Interfaces:**
- Consumes: all prior tasks.

- [ ] **Step 1: Run the snapshot suites**

Run: `python -m pytest tests/test_tui_snapshots.py tests/test_onboarding_snapshots.py -q`
Expected: PASS, OR failures that are purely the intended `connecting MCP` → `MCP n/total connected` footer text.

- [ ] **Step 2: If (and only if) failures are the intended footer change, regenerate**

Run: `python -m pytest tests/test_tui_snapshots.py --snapshot-update` then re-run without the flag.
Expected: PASS.

- [ ] **Step 3: Typecheck touched files**

Run: `mypy packages/ziro-core/src/ziro/tools/mcp_manager.py packages/ziro-core/src/ziro/tools/mcp_client.py packages/ziro-core/src/ziro/runtime/runner.py app/tui/widgets.py app/tui/app.py app/tui/demo.py`
Expected: no new errors.

- [ ] **Step 4: Full relevant suite**

Run: `python -m pytest tests/test_mcp_client.py tests/test_mcp_manager.py tests/test_startup_mcp.py tests/test_mcp_panel.py tests/test_tui.py tests/test_instant_tui.py tests/test_tui_snapshots.py -q`
Expected: PASS.

- [ ] **Step 5: Commit (only if snapshots changed)**

```bash
git add tests/__snapshots__
git commit -m "test(tui): refresh snapshots for MCP footer readout"
```

---

## Self-review

**Spec coverage:**
- G1 (never `connecting` forever) → Task 1 (`_fetch_one` cancellable + `wait_for`-bounded fallback) + `test_bounded_fallback_never_hangs`. ✓
- G2 (fail fast ~15s, no double budget) → Task 1 (floor 15s + skip-fallback-on-timeout) + `test_persistent_timeout_marks_error_without_calling_fetch`. ✓
- G3 (readable + live) → Task 2 (counts + footer) + Task 1 (`humanize_mcp_error`) + Task 3 (failure-only settle summary). ✓
- Non-goals honoured: no lazy stdio; no plugin-trust change; panel unchanged (gets humanized reasons free via its existing detail strip). ✓

**Placeholder scan:** No TBD/TODO; each code step shows complete before/after; each test step gives assertions + exact run command + expected outcome. ✓

**Type consistency:** `humanize_mcp_error(exc: BaseException, timeout_s: float) -> str` defined Task 1, used in `_connect_locked` (Task 1) and validated (Task 1 test). `startup_status` keys `mcp_connected`/`mcp_error` defined Task 2, read by the footer (Task 2) and demo stub (Task 2). `_prev_mcp_done: bool` + `_maybe_post_mcp_summary()` defined Task 3, used in `on_startup_ticked` (Task 3). `connect_timeout` is computed before the `try` so it is in scope for the outer `except`'s `humanize_mcp_error(exc, connect_timeout)`. ✓
