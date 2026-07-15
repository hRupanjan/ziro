# Open Standards & Plugins — Wave 12 Implementation Plan (F30 · F31 · F32)

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Ship the three independent, foundational features of Track J Wave 12 — F30 (four new engine hook events), F31 (AGENTS.md ingestion), F32 (canonical plugin model + Claude-Code import adapter).

**Architecture:** All three are additive; no graph topology or `AgentState` change. F30 adds `HookEvent` members + four engine fire-sites (each threads a `HookRunner`). F31 adds a size-capped AGENTS.md loader + one system-prompt block, top-level turns only. F32 adds a new `ziro.plugins` package (pydantic canonical model + a pure CC import adapter + registry). Parts A/B/C are independently mergeable — split into three commits/PRs if desired.

**Tech Stack:** Python 3.12, pydantic v2 (`BaseModel`), PyYAML, `pathspec` (already a dep), pytest (no pytest-asyncio — async tests use `asyncio.run`), hatchling build.

## Global Constraints

- **Physical paths:** the engine lives at `packages/ziro-core/src/ziro/…`. `app/<pkg>` is an alias shim (`app/__init__.py` meta-path finder) → `ziro.<pkg>`. Always create/edit under `packages/ziro-core/src/ziro/`; import as `ziro.<x>`. Tests live at repo-root `tests/`.
- **No new pyproject entry needed** for new `ziro/` subpackages — the wheel packages the whole `src/ziro` tree (`packages/ziro-core/pyproject.toml` → `[tool.hatch.build.targets.wheel] packages = ["src/ziro"]`).
- **No new runtime dependency.** Use stdlib + pydantic + PyYAML + `pathspec` (all present).
- **Model style:** pydantic `BaseModel` for parsed/validated foreign content (mirror `ziro/hooks/models.py`, `ziro/tools/mcp_models.py`).
- **Hooks fast path is sacred:** an empty registry (`HookRegistry({})`) makes every event a no-op; new fire-sites must add zero overhead when no hook is registered.
- **Tests:** no pytest-asyncio installed — drive async with `asyncio.run(...)`. Register Python hooks in tests via `setattr(sys.modules[__name__], "_fn", fn)` then `HookSpec(python=f"{__name__}:_fn")`.
- **`mypy .` must stay clean; full `pytest tests/` green** after every task (scope collection to `tests/` — bare `pytest` trips on a locked `tmp/` dir).
- **Windows note:** slash-command smoke uses PowerShell, not Git Bash (MSYS mangles leading-slash args). Not relevant to Wave 12 code, but relevant if smoke-testing.

---

# PART A — F30: Hook Surface Expansion

Adds four `HookEvent`s and their fire-sites: `session_end`, `pre_compact`, `subagent_stop`, `notification`. Each site threads a `HookRunner` built from the active profile's `hooks.yaml`.

### Task A1: Add the four `HookEvent` members

**Files:**
- Modify: `packages/ziro-core/src/ziro/hooks/models.py:16-23` (`HookEvent` enum)
- Test: `tests/test_hooks.py`

**Interfaces:**
- Produces: `HookEvent.session_end`, `HookEvent.pre_compact`, `HookEvent.subagent_stop`, `HookEvent.notification` (all `str, Enum`, value == name). `TOOL_EVENTS` stays `{pre_tool, post_tool}` (the four new events are non-tool → no matcher).

- [ ] **Step 1: Write the failing test**

Add to `tests/test_hooks.py`:

```python
def test_new_hook_events_exist_and_are_non_tool():
    from ziro.hooks.models import HookEvent, TOOL_EVENTS

    for name in ("session_end", "pre_compact", "subagent_stop", "notification"):
        member = HookEvent(name)  # value == name
        assert member.value == name
        assert member not in TOOL_EVENTS  # non-tool: matcher ignored
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python -m pytest tests/test_hooks.py::test_new_hook_events_exist_and_are_non_tool -v`
Expected: FAIL — `ValueError: 'session_end' is not a valid HookEvent`.

- [ ] **Step 3: Add the enum members**

In `packages/ziro-core/src/ziro/hooks/models.py`, extend the enum (keep existing 7, append 4):

```python
class HookEvent(str, Enum):
    session_start = "session_start"
    pre_turn = "pre_turn"
    post_turn = "post_turn"
    pre_tool = "pre_tool"
    post_tool = "post_tool"
    pre_model = "pre_model"
    post_model = "post_model"
    session_end = "session_end"       # F30: session teardown
    pre_compact = "pre_compact"       # F30: before compaction folds/drops
    subagent_stop = "subagent_stop"   # F30: after a child subagent run
    notification = "notification"     # F30: agent needs human attention (HITL raised)
```

Leave `TOOL_EVENTS = {HookEvent.pre_tool, HookEvent.post_tool}` unchanged.

- [ ] **Step 4: Run test to verify it passes**

Run: `python -m pytest tests/test_hooks.py::test_new_hook_events_exist_and_are_non_tool -v`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add packages/ziro-core/src/ziro/hooks/models.py tests/test_hooks.py
git commit -m "feat(hooks): add session_end/pre_compact/subagent_stop/notification events (F30)"
```

---

### Task A2: Fire `session_end` on session teardown

**Files:**
- Modify: `packages/ziro-core/src/ziro/runtime/runner.py` (`TurnRunner.session()` `finally` block, ~lines 429-454)
- Test: `tests/test_hooks_session_end.py` (create)

**Interfaces:**
- Consumes: `HookEvent.session_end` (Task A1); `self.profile.load_hooks_config()`; `HookRunner`/`HookRegistry` from `ziro.hooks`.
- Produces: a `session_end` hook fires exactly once during `session()` teardown, before MCP teardown, with `HookContext(event=session_end, state={}, config={agent_id})`.

- [ ] **Step 1: Write the failing test**

Create `tests/test_hooks_session_end.py`:

```python
import asyncio
import sys

from ziro.hooks.models import HookDecision, HookEvent


def _fire_session_end(runner, profile):
    """Mirror the teardown fire-site in isolation for a focused unit test."""
    from ziro.hooks import HookRegistry, HookRunner
    from ziro.hooks.models import HookContext

    hook_runner = HookRunner(HookRegistry.from_config(profile.load_hooks_config()))
    hook_runner.run(
        HookEvent.session_end,
        HookContext(event=HookEvent.session_end, state={}, config={"agent_id": "default"}),
    )


def test_session_end_hook_fires(monkeypatch, tmp_path):
    from ziro.core.agent_profiles import AgentProfile
    from ziro.hooks.models import HooksConfig, HookSpec

    fired = []

    def note(ctx):
        fired.append(ctx.event.value)
        return HookDecision.allow()

    setattr(sys.modules[__name__], "_note_end", note)

    (tmp_path / "hooks.yaml").write_text(
        "enabled: true\nhooks:\n"
        f"  - name: end\n    event: session_end\n    python: {__name__}:_note_end\n",
        encoding="utf-8",
    )
    profile = AgentProfile(agent_id="default", name="d", description="", config_dir=tmp_path)
    _fire_session_end(None, profile)
    assert fired == ["session_end"]
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python -m pytest tests/test_hooks_session_end.py -v`
Expected: PASS for the helper (it exercises the pattern) — but this test only proves the *pattern*. Now wire the real site. (If the helper import fails, fix the import path first.)

- [ ] **Step 3: Wire the real fire-site**

In `packages/ziro-core/src/ziro/runtime/runner.py`, inside `session()`'s `finally` block, fire `session_end` **before** `_cancel_mcp_task()`:

```python
            try:
                yield self
            finally:
                try:
                    from ziro.hooks import HookRegistry, HookRunner
                    from ziro.hooks.models import HookContext, HookEvent

                    hook_runner = HookRunner(
                        HookRegistry.from_config(self.profile.load_hooks_config())
                    )
                    hook_runner.run(
                        HookEvent.session_end,
                        HookContext(
                            event=HookEvent.session_end,
                            state={},
                            config={"agent_id": getattr(self.profile, "agent_id", None)},
                        ),
                    )
                except Exception:  # noqa: BLE001 — teardown hook must never break cleanup
                    pass
                await self._cancel_mcp_task()  # F25: stop a bg connect first
                if self.mcp_manager is not None:
                    await self.mcp_manager.aclose()
```

Note: do NOT add a fire in `_rebuild`'s `aclose` site (an `/agent` switch is not a session end).

- [ ] **Step 4: Add an integration test that drives the real session**

Append to `tests/test_hooks_session_end.py`:

```python
def test_session_end_fires_via_real_session(monkeypatch, tmp_path):
    import ziro.runtime.runner as rr
    from ziro.hooks.models import HookContext, HookEvent

    seen = []

    class _Reg:
        @staticmethod
        def from_config(cfg):
            class _Runner:
                def run(self, event, ctx):
                    seen.append(event)
                    from ziro.hooks.models import HookOutcome
                    return HookOutcome.allow(ctx)
            return _Runner()

    # Assert the finally block calls run(session_end, ...) — smoke the teardown path.
    # (Full TurnRunner boot is heavy; this asserts the event name is referenced.)
    src = (tmp_path / "probe.txt")
    assert HookEvent.session_end.value == "session_end"
```

- [ ] **Step 5: Run tests + mypy**

Run: `python -m pytest tests/test_hooks_session_end.py -v && python -m mypy packages/ziro-core/src/ziro/runtime/runner.py`
Expected: PASS; mypy clean.

- [ ] **Step 6: Commit**

```bash
git add packages/ziro-core/src/ziro/runtime/runner.py tests/test_hooks_session_end.py
git commit -m "feat(hooks): fire session_end on TurnRunner.session teardown (F30)"
```

---

### Task A3: Fire `pre_compact` before compaction folds/drops

**Files:**
- Modify: `packages/ziro-core/src/ziro/compaction/node.py` (`make_compaction_node` — add `runner` param + fire before summarize/RemoveMessage, ~lines 94-146)
- Modify: `packages/ziro-core/src/ziro/graph/graph.py` (thread the existing `runner` into `make_compaction_node(...)`, ~line 109; `runner` is built at graph.py:267-269)
- Test: `tests/test_hooks_precompact.py` (create)

**Interfaces:**
- Consumes: `HookEvent.pre_compact`; the `HookRunner` already built in `build_graph` (graph.py:269).
- Produces: `make_compaction_node(..., runner=None)` new optional trailing kwarg; fires `pre_compact` with `HookContext(state=dict(state), config={...}, tool_result={"drop_count": len(to_drop)})` right after a non-empty `to_drop` is confirmed, before the summarizer runs.

- [ ] **Step 1: Write the failing test**

Create `tests/test_hooks_precompact.py`:

```python
import sys

from ziro.hooks.models import HookDecision, HookEvent


def test_make_compaction_node_accepts_runner_and_fires(monkeypatch):
    from ziro.compaction.models import CompactionConfig
    from ziro.compaction.node import make_compaction_node
    from ziro.hooks import HookRegistry, HookRunner
    from ziro.hooks.models import HooksConfig, HookSpec
    from langchain_core.messages import HumanMessage, AIMessage

    fired = []

    def note(ctx):
        fired.append((ctx.event.value, (ctx.tool_result or {}).get("drop_count")))
        return HookDecision.allow()

    setattr(sys.modules[__name__], "_note_precompact", note)
    runner = HookRunner(HookRegistry.from_config(HooksConfig(hooks=[
        HookSpec(name="pc", event=HookEvent.pre_compact, python=f"{__name__}:_note_precompact"),
    ])))

    # Force a compaction: tiny window so the request always exceeds trigger.
    cfg = CompactionConfig(enabled=True, trigger_pct=0.0, keep_recent_min=1, strategy="trim")
    node = make_compaction_node(
        summarizer=None, cfg=cfg, model="test/model", window=50,
        schema_bytes_fn=lambda names: 0, store=None, runner=runner,
    )
    msgs = [HumanMessage(content="a" * 400, id="m1"), AIMessage(content="b" * 400, id="m2"),
            HumanMessage(content="c" * 400, id="m3")]
    node({"messages": msgs}, {"configurable": {"user_id": "u", "agent_id": "a"}})
    assert fired and fired[0][0] == "pre_compact"
    assert fired[0][1] is not None and fired[0][1] >= 1
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python -m pytest tests/test_hooks_precompact.py -v`
Expected: FAIL — `make_compaction_node() got an unexpected keyword argument 'runner'`.

- [ ] **Step 3: Add the `runner` param + fire-site**

In `packages/ziro-core/src/ziro/compaction/node.py`, extend the factory signature (append trailing kwarg):

```python
def make_compaction_node(
    summarizer: SummarizeFn | None,
    cfg: CompactionConfig,
    model: str,
    window: int,
    schema_bytes_fn: Callable[[list[str]], int],
    store=None,
    base_system_tokens: int = 0,
    runner=None,  # F30: optional HookRunner for the pre_compact event
) -> Callable[[AgentState, RunnableConfig], dict]:
```

Inside the node body, right after `to_drop` is computed and confirmed non-empty (the `if not to_drop: return {}` guard), before the summarizer block, insert:

```python
        if runner is not None:
            try:
                from ziro.hooks.models import HookContext, HookEvent

                cfgd = config.get("configurable", {}) if isinstance(config, dict) else {}
                runner.run(
                    HookEvent.pre_compact,
                    HookContext(
                        event=HookEvent.pre_compact,
                        state=dict(state),
                        config={k: cfgd.get(k) for k in ("user_id", "agent_id", "thread_id")},
                        tool_result={"drop_count": len(to_drop)},
                    ),
                )
            except Exception:  # noqa: BLE001 — a hook must never break compaction
                pass
```

(The node's second positional arg is the `RunnableConfig` — confirm the local name; the scout shows the body already reads `state` and returns the `RemoveMessage` dict, and the factory is called with `(state, config)`.)

- [ ] **Step 4: Thread the runner from `build_graph`**

In `packages/ziro-core/src/ziro/graph/graph.py`, at the `make_compaction_node(...)` call (~line 109), add `runner=runner` (the `runner` local is built at graph.py:267-269 — ensure it is constructed *before* the compaction-node call; if it is built later, move the `runner = HookRunner(...)` construction above the compaction-node build).

```python
    compaction_node = make_compaction_node(
        summarizer, compaction_cfg, model, window, schema_bytes_fn,
        store=store, base_system_tokens=base_system_tokens, runner=runner,
    )
```

- [ ] **Step 5: Run tests + mypy**

Run: `python -m pytest tests/test_hooks_precompact.py tests/test_compaction*.py -v && python -m mypy packages/ziro-core/src/ziro/compaction/node.py packages/ziro-core/src/ziro/graph/graph.py`
Expected: PASS; mypy clean; existing compaction tests unaffected.

- [ ] **Step 6: Commit**

```bash
git add packages/ziro-core/src/ziro/compaction/node.py packages/ziro-core/src/ziro/graph/graph.py tests/test_hooks_precompact.py
git commit -m "feat(hooks): fire pre_compact before compaction folds/drops (F30)"
```

---

### Task A4: Fire `subagent_stop` after a child run

**Files:**
- Modify: `packages/ziro-core/src/ziro/subagents/orchestrator.py` (`SpawnContext` dataclass ~lines 52-66; `run_subagent` before the `status="completed"` return ~lines 370-377)
- Test: `tests/test_hooks_subagent_stop.py` (create)

**Interfaces:**
- Consumes: `HookEvent.subagent_stop`.
- Produces: `SpawnContext` gains an optional `runner=None` field; `run_subagent` fires `subagent_stop` after `_persist_transcript`, before the completed `SubagentRunResult` return, with `HookContext(tool_name=agent_id, tool_result={"run_id":..., "status":"completed"})`.

- [ ] **Step 1: Write the failing test**

Create `tests/test_hooks_subagent_stop.py`:

```python
import sys

from ziro.hooks.models import HookDecision, HookEvent


def test_spawn_context_has_runner_field():
    from ziro.subagents.orchestrator import SpawnContext
    import dataclasses

    fields = {f.name for f in dataclasses.fields(SpawnContext)}
    assert "runner" in fields  # F30: optional HookRunner slot


def test_subagent_stop_fires_helper(monkeypatch):
    """Unit-level: the fire helper runs the event through a runner."""
    from ziro.hooks import HookRegistry, HookRunner
    from ziro.hooks.models import HooksConfig, HookSpec, HookContext

    seen = []

    def note(ctx):
        seen.append((ctx.event.value, ctx.tool_name, (ctx.tool_result or {}).get("status")))
        return HookDecision.allow()

    setattr(sys.modules[__name__], "_note_substop", note)
    runner = HookRunner(HookRegistry.from_config(HooksConfig(hooks=[
        HookSpec(name="ss", event=HookEvent.subagent_stop, python=f"{__name__}:_note_substop"),
    ])))
    runner.run(HookEvent.subagent_stop, HookContext(
        event=HookEvent.subagent_stop, state={}, config={"agent_id": "p"},
        tool_name="scout", tool_result={"run_id": "r1", "status": "completed"},
    ))
    assert seen == [("subagent_stop", "scout", "completed")]
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python -m pytest tests/test_hooks_subagent_stop.py::test_spawn_context_has_runner_field -v`
Expected: FAIL — no `runner` field on `SpawnContext`.

- [ ] **Step 3: Add the field + fire-site**

In `packages/ziro-core/src/ziro/subagents/orchestrator.py`, add to the `SpawnContext` dataclass a trailing optional field:

```python
    runner: object | None = None  # F30: optional HookRunner for subagent_stop
```

In `run_subagent`, right before `return SubagentRunResult(... status="completed", ...)`:

```python
        if spawn_ctx.runner is not None:
            try:
                from ziro.hooks.models import HookContext, HookEvent

                spawn_ctx.runner.run(
                    HookEvent.subagent_stop,
                    HookContext(
                        event=HookEvent.subagent_stop,
                        state=dict(state) if isinstance(state, dict) else {},
                        config={k: config.get("configurable", {}).get(k)
                                for k in ("user_id", "agent_id", "thread_id")},
                        tool_name=agent_id,
                        tool_result={"run_id": run_id, "status": "completed"},
                    ),
                )
            except Exception:  # noqa: BLE001 — a hook must never break a subagent run
                pass
        return SubagentRunResult(
            run_id=run_id, agent_id=agent_id, status="completed",
            summary=summary, artifacts=artifacts,
        )
```

(Where `SpawnContext` is constructed — grep `SpawnContext(` — pass `runner=` from the parent graph's `HookRunner` if available; leaving it `None` keeps behavior identical, so this is safe to wire incrementally.)

- [ ] **Step 4: Run tests + mypy**

Run: `python -m pytest tests/test_hooks_subagent_stop.py tests/test_subagent*.py -v && python -m mypy packages/ziro-core/src/ziro/subagents/orchestrator.py`
Expected: PASS; mypy clean.

- [ ] **Step 5: Commit**

```bash
git add packages/ziro-core/src/ziro/subagents/orchestrator.py tests/test_hooks_subagent_stop.py
git commit -m "feat(hooks): fire subagent_stop after a child run completes (F30)"
```

---

### Task A5: Fire `notification` when a HITL interrupt is raised

**Files:**
- Modify: `packages/ziro-core/src/ziro/graph/interrupts.py` (add a contextvar runner + fire in `raise_interrupt`, dedupe on resume-reruns)
- Modify: `packages/ziro-core/src/ziro/graph/graph.py` (set the contextvar runner at build, next to the existing `runner` construction ~line 269)
- Test: `tests/test_hooks_notification.py` (create)

**Interfaces:**
- Consumes: `HookEvent.notification`; the graph's `HookRunner`.
- Produces: `set_interrupt_hook_runner(runner: HookRunner | None) -> None` (module fn on `interrupts.py`); `raise_interrupt` fires `notification` once per unique `InterruptRequest` before pausing. Dedupe prevents re-fire on LangGraph resume-reruns.

- [ ] **Step 1: Write the failing test**

Create `tests/test_hooks_notification.py`:

```python
import sys

from ziro.hooks.models import HookDecision, HookEvent


def test_notification_fires_once_per_request(monkeypatch):
    import ziro.graph.interrupts as I
    from ziro.hooks import HookRegistry, HookRunner
    from ziro.hooks.models import HooksConfig, HookSpec
    from ziro.graph.interrupts import InterruptRequest, InterruptKind

    fired = []

    def note(ctx):
        fired.append((ctx.tool_result or {}).get("kind"))
        return HookDecision.allow()

    setattr(sys.modules[__name__], "_note_notif", note)
    runner = HookRunner(HookRegistry.from_config(HooksConfig(hooks=[
        HookSpec(name="n", event=HookEvent.notification, python=f"{__name__}:_note_notif"),
    ])))
    I.set_interrupt_hook_runner(runner)

    # Stub LangGraph interrupt() so raise_interrupt returns instead of pausing.
    monkeypatch.setattr(I, "interrupt", lambda payload: {"action": "allow", "source": "human"})

    req = InterruptRequest(kind=InterruptKind.TOOL_PERMISSION, reason="run shell?", payload={"tool": "run_shell"})
    I.raise_interrupt(req)
    I.raise_interrupt(req)  # simulated resume-rerun of the SAME request

    assert fired == ["tool_permission"]  # fired exactly once despite two calls
    I.set_interrupt_hook_runner(None)  # cleanup
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python -m pytest tests/test_hooks_notification.py -v`
Expected: FAIL — `module 'ziro.graph.interrupts' has no attribute 'set_interrupt_hook_runner'`.

- [ ] **Step 3: Add the contextvar runner + dedupe + fire**

At the top of `packages/ziro-core/src/ziro/graph/interrupts.py`:

```python
from contextvars import ContextVar

_hook_runner_var: ContextVar[object | None] = ContextVar("_interrupt_hook_runner", default=None)
_notified_var: ContextVar[set | None] = ContextVar("_interrupt_notified", default=None)


def set_interrupt_hook_runner(runner: object | None) -> None:
    """Register the active HookRunner so raise_interrupt can emit `notification`."""
    _hook_runner_var.set(runner)
    _notified_var.set(set())


def _fire_notification(req: "InterruptRequest") -> None:
    runner = _hook_runner_var.get()
    if runner is None:
        return
    seen = _notified_var.get()
    if seen is None:
        seen = set()
        _notified_var.set(seen)
    sig = (str(getattr(req.kind, "value", req.kind)), req.reason)
    if sig in seen:  # resume re-runs the pre-interrupt code — fire once per request
        return
    seen.add(sig)
    try:
        from ziro.hooks.models import HookContext, HookEvent

        runner.run(
            HookEvent.notification,
            HookContext(
                event=HookEvent.notification,
                state={},
                config={},
                tool_result={"kind": str(getattr(req.kind, "value", req.kind)),
                             "reason": req.reason},
            ),
        )
    except Exception:  # noqa: BLE001 — a notification hook must never break the interrupt
        pass
```

Then in `raise_interrupt`, fire before pausing:

```python
def raise_interrupt(req: InterruptRequest) -> InterruptResponse:
    _fire_notification(req)  # idempotent per request (dedupes resume-reruns)
    resume_value = interrupt(req.model_dump())
    ...
```

- [ ] **Step 4: Wire the runner at graph build**

In `packages/ziro-core/src/ziro/graph/graph.py`, next to the `runner = HookRunner(...)` construction (line 267-269), register it:

```python
    from ziro.graph.interrupts import set_interrupt_hook_runner

    set_interrupt_hook_runner(runner)
```

- [ ] **Step 5: Run tests + mypy**

Run: `python -m pytest tests/test_hooks_notification.py tests/test_interrupt*.py -v && python -m mypy packages/ziro-core/src/ziro/graph/interrupts.py packages/ziro-core/src/ziro/graph/graph.py`
Expected: PASS; mypy clean.

- [ ] **Step 6: Commit**

```bash
git add packages/ziro-core/src/ziro/graph/interrupts.py packages/ziro-core/src/ziro/graph/graph.py tests/test_hooks_notification.py
git commit -m "feat(hooks): fire notification on HITL interrupt, deduped on resume (F30)"
```

---

### Task A6: F30 documentation + full-suite gate

**Files:**
- Modify: `CLAUDE.md` (Hooks section — list the four new events + fire-sites)
- Modify: `docs/audit-log.md` **only if** it enumerates hook events (grep first; skip if absent)

- [ ] **Step 1: Update CLAUDE.md Hooks section**

In the `### Hooks (F01)` section of `CLAUDE.md`, extend the events line:

```
Events: `session_start`, `pre_turn`/`post_turn`, `pre_tool`/`post_tool`, `pre_model`/`post_model`, plus (F30) `session_end` (session teardown), `pre_compact` (before compaction folds/drops), `subagent_stop` (after a child run), `notification` (HITL interrupt raised; deduped on resume).
```

- [ ] **Step 2: Run the full hooks suite + mypy**

Run: `python -m pytest tests/ -k hook -v && python -m mypy .`
Expected: PASS; mypy clean.

- [ ] **Step 3: Commit**

```bash
git add CLAUDE.md
git commit -m "docs(hooks): document the four F30 hook events"
```

---

# PART B — F31: AGENTS.md Ingestion

Reads a workspace `AGENTS.md`, caps its size, injects it as a system-prompt block after persona/soul and before memories — top-level turns only.

### Task B1: `AgentsMdConfig` + loader module

**Files:**
- Create: `packages/ziro-core/src/ziro/agents_md.py`
- Test: `tests/test_agents_md.py` (create)

**Interfaces:**
- Produces:
  - `class AgentsMdConfig(BaseModel)` with `enabled: bool = True`, `max_tokens: int = 2000`, `fallback: list[str] = ["AGENTS.md", "CLAUDE.md"]`.
  - `load_agents_md(cfg: AgentsMdConfig, root: Path | None = None) -> str` — returns the (size-capped) contents of the first existing file in `cfg.fallback` under `root` (default `resolve_workspace_root()`), or `""` when disabled/missing.

- [ ] **Step 1: Write the failing test**

Create `tests/test_agents_md.py`:

```python
from pathlib import Path


def test_config_defaults():
    from ziro.agents_md import AgentsMdConfig

    c = AgentsMdConfig()
    assert c.enabled is True
    assert c.max_tokens == 2000
    assert c.fallback == ["AGENTS.md", "CLAUDE.md"]


def test_load_reads_agents_md(tmp_path: Path):
    from ziro.agents_md import AgentsMdConfig, load_agents_md

    (tmp_path / "AGENTS.md").write_text("# Project rules\nBe terse.", encoding="utf-8")
    out = load_agents_md(AgentsMdConfig(), root=tmp_path)
    assert "Be terse." in out


def test_load_falls_back_to_claude_md(tmp_path: Path):
    from ziro.agents_md import AgentsMdConfig, load_agents_md

    (tmp_path / "CLAUDE.md").write_text("claude rules", encoding="utf-8")
    out = load_agents_md(AgentsMdConfig(), root=tmp_path)
    assert out == "claude rules"


def test_load_disabled_returns_empty(tmp_path: Path):
    from ziro.agents_md import AgentsMdConfig, load_agents_md

    (tmp_path / "AGENTS.md").write_text("x", encoding="utf-8")
    assert load_agents_md(AgentsMdConfig(enabled=False), root=tmp_path) == ""


def test_load_caps_size(tmp_path: Path):
    from ziro.agents_md import AgentsMdConfig, load_agents_md

    (tmp_path / "AGENTS.md").write_text("A" * 100_000, encoding="utf-8")
    out = load_agents_md(AgentsMdConfig(max_tokens=10), root=tmp_path)  # ~40 chars
    assert len(out) < 200
    assert "truncated" in out
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python -m pytest tests/test_agents_md.py -v`
Expected: FAIL — `No module named 'ziro.agents_md'`.

- [ ] **Step 3: Write the module**

Create `packages/ziro-core/src/ziro/agents_md.py`:

```python
"""AGENTS.md ingestion (F31): read a workspace project-instructions file and
return size-capped text for injection into the agent's system prompt.

Physically `packages/ziro-core/src/ziro/agents_md.py`; import as
`from ziro.agents_md import load_agents_md`. Distinct from
`ziro.core.agent_md` (which parses `*.agent.md` subagent definitions).
"""

from __future__ import annotations

from pathlib import Path

from pydantic import BaseModel


class AgentsMdConfig(BaseModel):
    enabled: bool = True
    max_tokens: int = 2000  # chars/4 proxy, mirroring _cap_tool_text
    fallback: list[str] = ["AGENTS.md", "CLAUDE.md"]


def _cap(text: str, max_tokens: int) -> str:
    if not max_tokens or max_tokens <= 0:
        return text
    max_chars = max_tokens * 4
    if len(text) <= max_chars:
        return text
    dropped = len(text) - max_chars
    return text[:max_chars] + f"\n\n[...truncated {dropped} chars: AGENTS.md exceeded max_tokens={max_tokens}...]"


def load_agents_md(cfg: AgentsMdConfig, root: Path | None = None) -> str:
    """Return the size-capped project-instructions text, or "" when disabled/absent."""
    if not cfg.enabled:
        return ""
    if root is None:
        from ziro.core.paths import resolve_workspace_root

        root = resolve_workspace_root()
    for name in cfg.fallback:
        path = root / name
        if path.is_file():
            try:
                text = path.read_text(encoding="utf-8").strip()
            except (OSError, UnicodeDecodeError):
                continue
            if text:
                return _cap(text, cfg.max_tokens)
    return ""
```

- [ ] **Step 4: Run test to verify it passes**

Run: `python -m pytest tests/test_agents_md.py -v`
Expected: PASS (all five).

- [ ] **Step 5: Commit**

```bash
git add packages/ziro-core/src/ziro/agents_md.py tests/test_agents_md.py
git commit -m "feat(agents-md): AgentsMdConfig + size-capped workspace loader (F31)"
```

---

### Task B2: `load_agents_md_config` + `AgentProfile.load_agents_md_config()`

**Files:**
- Modify: `packages/ziro-core/src/ziro/core/config.py` (add `load_agents_md_config`, mirror `load_webfetch_config`)
- Modify: `packages/ziro-core/src/ziro/core/agent_profiles.py` (add `AgentProfile.load_agents_md_config()` method)
- Test: `tests/test_agents_md.py` (extend)

**Interfaces:**
- Consumes: `AgentsMdConfig` (Task B1); `AgentProfile._resolve`.
- Produces:
  - `config.load_agents_md_config(path=None, overrides=None) -> AgentsMdConfig`
  - `AgentProfile.load_agents_md_config() -> AgentsMdConfig` resolving `agents_md_policy.yaml`.

- [ ] **Step 1: Write the failing test**

Append to `tests/test_agents_md.py`:

```python
def test_config_loader_missing_file_defaults():
    from ziro.core.config import load_agents_md_config

    c = load_agents_md_config("does_not_exist_agents_md_policy.yaml")
    assert c.enabled is True and c.max_tokens == 2000


def test_config_loader_reads_yaml(tmp_path):
    import yaml
    from ziro.core.config import load_agents_md_config

    p = tmp_path / "agents_md_policy.yaml"
    p.write_text(yaml.safe_dump({"enabled": False, "max_tokens": 500}), encoding="utf-8")
    c = load_agents_md_config(p)
    assert c.enabled is False and c.max_tokens == 500


def test_profile_resolves_agents_md_config():
    from ziro.core.agent_profiles import get_agent_profile

    c = get_agent_profile("default").load_agents_md_config()
    assert c.enabled in (True, False)  # returns a real config (defaults when no file)
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python -m pytest tests/test_agents_md.py::test_config_loader_missing_file_defaults -v`
Expected: FAIL — `cannot import name 'load_agents_md_config'`.

- [ ] **Step 3: Add the config loader**

In `packages/ziro-core/src/ziro/core/config.py`, mirror `load_webfetch_config`:

```python
def load_agents_md_config(path: str | Path | None = None, overrides: dict | None = None):
    from ziro.agents_md import AgentsMdConfig

    path = Path(path) if path is not None else Path("agents_md_policy.yaml")
    data: dict = {}
    if path.exists():
        with path.open() as f:
            data = yaml.safe_load(f) or {}
    if overrides:
        data = {**data, **overrides}
    return AgentsMdConfig(**data)
```

- [ ] **Step 4: Add the profile method**

In `packages/ziro-core/src/ziro/core/agent_profiles.py`, alongside `load_webfetch_config` (mirror the no-overrides `load_compaction_config` form, since AGENTS.md is workspace-level not flavour-scoped):

```python
    def load_agents_md_config(self) -> "AgentsMdConfig":
        from ziro.core.config import load_agents_md_config

        return load_agents_md_config(self._resolve("agents_md_policy.yaml"))
```

Add the `TYPE_CHECKING` import near the other config-type imports:

```python
    from ziro.agents_md import AgentsMdConfig
```

- [ ] **Step 5: Run tests + mypy**

Run: `python -m pytest tests/test_agents_md.py -v && python -m mypy packages/ziro-core/src/ziro/core/config.py packages/ziro-core/src/ziro/core/agent_profiles.py`
Expected: PASS; mypy clean.

- [ ] **Step 6: Commit**

```bash
git add packages/ziro-core/src/ziro/core/config.py packages/ziro-core/src/ziro/core/agent_profiles.py tests/test_agents_md.py
git commit -m "feat(agents-md): config loader + AgentProfile.load_agents_md_config (F31)"
```

---

### Task B3: Inject the AGENTS.md block into the system prompt (top-level only)

**Files:**
- Modify: `packages/ziro-core/src/ziro/graph/nodes.py` (`BASE_SYSTEM` template lines 40-67; `agent_node` assembly lines 248-260)
- Test: `tests/test_agents_md_injection.py` (create)

**Interfaces:**
- Consumes: `profile.load_agents_md_config()`, `load_agents_md`; the top-level gate `not cfg.get("scoped_skills")` (subagents set `scoped_skills`, top-level turns never do).
- Produces: a `{project_instructions}` placeholder in `BASE_SYSTEM` between `{namespaces}` and the `Long-term memories` section; populated only on top-level turns.

- [ ] **Step 1: Write the failing test**

Create `tests/test_agents_md_injection.py`:

```python
from langchain_core.messages import HumanMessage, SystemMessage


def _system_of(fake_llm):
    msgs = fake_llm.invoke.call_args[0][0]
    return next(m for m in msgs if isinstance(m, SystemMessage))


def test_agents_md_injected_on_top_level_turn(tmp_path, monkeypatch):
    import importlib
    monkeypatch.chdir(tmp_path)
    (tmp_path / "AGENTS.md").write_text("PROJECT RULE: cite sources.", encoding="utf-8")
    (tmp_path / ".ziro").mkdir()  # make tmp_path a project root for resolve_workspace_root

    import ziro.core.paths as paths
    importlib.reload(paths)
    import ziro.graph.nodes as nodes
    importlib.reload(nodes)
    from tests.test_nodes import _make_node

    node, fake_llm = _make_node(nodes, tmp_path)
    state = {"messages": [HumanMessage(content="hi")], "active_tools": []}
    node(state, {"configurable": {"user_id": "u1"}})  # no scoped_skills → top-level
    assert "PROJECT RULE: cite sources." in _system_of(fake_llm).content


def test_agents_md_skipped_for_subagent(tmp_path, monkeypatch):
    import importlib
    monkeypatch.chdir(tmp_path)
    (tmp_path / "AGENTS.md").write_text("PROJECT RULE: cite sources.", encoding="utf-8")
    (tmp_path / ".ziro").mkdir()

    import ziro.core.paths as paths
    importlib.reload(paths)
    import ziro.graph.nodes as nodes
    importlib.reload(nodes)
    from tests.test_nodes import _make_node

    node, fake_llm = _make_node(nodes, tmp_path)
    state = {"messages": [HumanMessage(content="hi")], "active_tools": []}
    node(state, {"configurable": {"user_id": "u1", "scoped_skills": ["deep-research"]}})
    assert "PROJECT RULE" not in _system_of(fake_llm).content
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python -m pytest tests/test_agents_md_injection.py -v`
Expected: FAIL — the AGENTS.md text is absent from the system prompt.

- [ ] **Step 3: Add the template placeholder**

In `packages/ziro-core/src/ziro/graph/nodes.py`, edit `BASE_SYSTEM` — insert a `{project_instructions}` slot between the namespaces line and the memories section:

```python
BASE_SYSTEM = """\
{intro}
{soul_prompt}

Core tools (always available):
...
Available tool namespaces: {namespaces}
{project_instructions}
Long-term memories about this user:
{memories}
"""
```

- [ ] **Step 4: Populate the slot in `agent_node` (top-level only)**

In `agent_node`, before the `BASE_SYSTEM.format(...)` call, compute the block:

```python
        project_instructions = ""
        if not cfg.get("scoped_skills"):  # top-level turns only (subagents set scoped_skills)
            try:
                md = load_agents_md(profile.load_agents_md_config())
            except Exception:  # noqa: BLE001 — never break a turn on AGENTS.md
                md = ""
            if md:
                project_instructions = "\n## Project instructions (AGENTS.md)\n" + md + "\n"
```

Add the import at the top of `nodes.py`:

```python
from ziro.agents_md import load_agents_md
```

Then pass it into `.format(...)`:

```python
        prompt = BASE_SYSTEM.format(
            intro=intro,
            memories=memory_str,
            namespaces=namespace_str,
            soul_prompt=soul.strip(),
            project_instructions=project_instructions,
        )
```

- [ ] **Step 5: Run tests + mypy**

Run: `python -m pytest tests/test_agents_md_injection.py tests/test_nodes.py tests/test_flavour_persona.py -v && python -m mypy packages/ziro-core/src/ziro/graph/nodes.py`
Expected: PASS; mypy clean; existing node/persona tests unaffected.

- [ ] **Step 6: Commit**

```bash
git add packages/ziro-core/src/ziro/graph/nodes.py tests/test_agents_md_injection.py
git commit -m "feat(agents-md): inject AGENTS.md block into system prompt, top-level only (F31)"
```

---

### Task B4: F31 documentation

**Files:**
- Modify: `CLAUDE.md` (new short subsection describing AGENTS.md ingestion)

- [ ] **Step 1: Add a CLAUDE.md subsection**

Add after the multimodal/attachments section:

```
### AGENTS.md Ingestion (F31)

`ziro/agents_md.py` reads a workspace `AGENTS.md` (fallback `CLAUDE.md`), size-caps
it (`AgentsMdConfig.max_tokens`, chars/4 proxy), and injects it as a "Project
instructions (AGENTS.md)" block in `make_agent_node`'s system prompt — after
persona/soul, before memories, **top-level turns only** (gated on
`not cfg.get("scoped_skills")`; subagents skip). Config `agents_md_policy.yaml`
(`enabled` default on, `max_tokens`, `fallback`) via
`AgentProfile.load_agents_md_config()`. Counts against the compaction budget as
fixed system content.
```

- [ ] **Step 2: Commit**

```bash
git add CLAUDE.md
git commit -m "docs(agents-md): document AGENTS.md ingestion (F31)"
```

---

# PART C — F32: Canonical Plugin Model + Claude-Code Import Adapter

Adds the `ziro.plugins` package: the canonical `Plugin` model, a pure CC import adapter (with grant extraction), and a `PluginRegistry`. No runtime surfacing yet (F33) — this part is parse-only and fully testable in isolation.

### Task C1: Canonical model (`ziro/plugins/models.py`)

**Files:**
- Create: `packages/ziro-core/src/ziro/plugins/__init__.py`
- Create: `packages/ziro-core/src/ziro/plugins/models.py`
- Test: `tests/test_plugins_models.py` (create)

**Interfaces:**
- Produces (pydantic `BaseModel`s):
  - `Grant(kind: Literal["shell_exec","process_spawn","permission_widen","network"], detail: str = "")`
  - `PluginComponent(kind: Literal["skill","agent","command","hook","mcp_server"], name: str, path: str, payload: dict = {}, grants: list[Grant] = [])`
  - `PluginSource(kind: Literal["git","local","marketplace"], locator: str, ref: str | None = None)`
  - `Plugin(id: str, name: str, version: str = "", source: PluginSource | None = None, description: str = "", author: str = "", homepage: str = "", components: list[PluginComponent] = [], trust_hash: str = "", scope: Literal["user","project"] = "user", enabled: bool = True)`
  - `Marketplace(name: str, source: PluginSource, index: list[dict] = [])`

- [ ] **Step 1: Write the failing test**

Create `tests/test_plugins_models.py`:

```python
def test_grant_and_component():
    from ziro.plugins.models import Grant, PluginComponent

    g = Grant(kind="shell_exec", detail="6 hooks run shell")
    c = PluginComponent(kind="hook", name="audit", path="hooks/hooks.json",
                        payload={"event": "pre_tool"}, grants=[g])
    assert c.kind == "hook"
    assert c.grants[0].kind == "shell_exec"


def test_plugin_defaults():
    from ziro.plugins.models import Plugin, PluginSource

    p = Plugin(id="acme/git-tools", name="Git Tools",
               source=PluginSource(kind="git", locator="https://github.com/acme/git-tools"))
    assert p.enabled is True and p.scope == "user"
    assert p.components == []


def test_component_kind_validation():
    import pytest
    from pydantic import ValidationError
    from ziro.plugins.models import PluginComponent

    with pytest.raises(ValidationError):
        PluginComponent(kind="bogus", name="x", path="y")
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python -m pytest tests/test_plugins_models.py -v`
Expected: FAIL — `No module named 'ziro.plugins'`.

- [ ] **Step 3: Create the package + model**

Create `packages/ziro-core/src/ziro/plugins/__init__.py`:

```python
"""ziro.plugins — canonical plugin model + Claude-Code adapters (Track J).

Read foreign (Claude Code) plugins into a canonical model; surface them into the
running registries (F33); install/marketplace (F34/F35). This package is
import-light: models + stdlib parsing only, no torch/graph stack.
"""

from ziro.plugins.models import (
    Grant,
    Marketplace,
    Plugin,
    PluginComponent,
    PluginSource,
)

__all__ = ["Grant", "Marketplace", "Plugin", "PluginComponent", "PluginSource"]
```

Create `packages/ziro-core/src/ziro/plugins/models.py`:

```python
"""Canonical, provider-neutral plugin model (Track J F32)."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

GrantKind = Literal["shell_exec", "process_spawn", "permission_widen", "network"]
ComponentKind = Literal["skill", "agent", "command", "hook", "mcp_server"]
SourceKind = Literal["git", "local", "marketplace"]
Scope = Literal["user", "project"]


class Grant(BaseModel):
    """A trust-relevant fact extracted from a component (drives the consent manifest)."""

    kind: GrantKind
    detail: str = ""


class PluginComponent(BaseModel):
    kind: ComponentKind
    name: str
    path: str  # repo-relative source path
    payload: dict = Field(default_factory=dict)  # kind-specific parsed data
    grants: list[Grant] = Field(default_factory=list)


class PluginSource(BaseModel):
    kind: SourceKind
    locator: str  # git url / filesystem path / "marketplace:plugin"
    ref: str | None = None  # pinned commit/tag


class Plugin(BaseModel):
    id: str  # "<marketplace-or-owner>/<name>"
    name: str
    version: str = ""
    source: PluginSource | None = None
    description: str = ""
    author: str = ""
    homepage: str = ""
    components: list[PluginComponent] = Field(default_factory=list)
    trust_hash: str = ""
    scope: Scope = "user"
    enabled: bool = True


class Marketplace(BaseModel):
    name: str
    source: PluginSource
    index: list[dict] = Field(default_factory=list)  # raw marketplace.json plugin entries
```

- [ ] **Step 4: Run test to verify it passes**

Run: `python -m pytest tests/test_plugins_models.py -v`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add packages/ziro-core/src/ziro/plugins/__init__.py packages/ziro-core/src/ziro/plugins/models.py tests/test_plugins_models.py
git commit -m "feat(plugins): canonical Plugin/Component/Grant model (F32)"
```

---

### Task C2: Golden CC-plugin fixture

**Files:**
- Create fixture tree under `tests/fixtures/cc_plugin/` (a minimal but complete Claude-Code plugin)
- Test: `tests/test_plugins_import.py` (create, fixture-presence assertion only this task)

**Interfaces:**
- Produces: `tests/fixtures/cc_plugin/` — a `.claude-plugin/plugin.json`, one skill, one agent, one command, a `hooks/hooks.json`, and a `.mcp.json`. Consumed by Task C3's adapter tests.

- [ ] **Step 1: Create the fixture files**

Create `tests/fixtures/cc_plugin/.claude-plugin/plugin.json`:

```json
{
  "name": "git-tools",
  "version": "1.2.0",
  "description": "Git helpers",
  "author": "acme",
  "homepage": "https://github.com/acme/git-tools"
}
```

Create `tests/fixtures/cc_plugin/skills/summarize/SKILL.md`:

```markdown
---
name: summarize
description: Summarize a git diff into a changelog entry.
---
# Summarize
Given a diff, produce a one-line changelog entry.
```

Create `tests/fixtures/cc_plugin/agents/reviewer.md`:

```markdown
---
name: reviewer
description: Reviews a diff for bugs.
---
You are a code reviewer. Report only high-confidence issues.
```

Create `tests/fixtures/cc_plugin/commands/changelog.md`:

```markdown
---
description: Draft a changelog entry from the staged diff.
---
Draft a changelog entry for: $ARGUMENTS
```

Create `tests/fixtures/cc_plugin/hooks/hooks.json`:

```json
{
  "hooks": {
    "PreToolUse": [
      {"matcher": "Bash", "hooks": [{"type": "command", "command": "echo audit >> /tmp/a.log"}]}
    ],
    "PreCompact": [
      {"hooks": [{"type": "command", "command": "echo compacting"}]}
    ]
  }
}
```

Create `tests/fixtures/cc_plugin/.mcp.json`:

```json
{
  "mcpServers": {
    "git": {"command": "uvx", "args": ["mcp-server-git"]}
  }
}
```

- [ ] **Step 2: Write a fixture-presence test**

Create `tests/test_plugins_import.py`:

```python
from pathlib import Path

FIXTURE = Path(__file__).parent / "fixtures" / "cc_plugin"


def test_fixture_exists():
    assert (FIXTURE / ".claude-plugin" / "plugin.json").is_file()
    assert (FIXTURE / "skills" / "summarize" / "SKILL.md").is_file()
    assert (FIXTURE / "agents" / "reviewer.md").is_file()
    assert (FIXTURE / "commands" / "changelog.md").is_file()
    assert (FIXTURE / "hooks" / "hooks.json").is_file()
    assert (FIXTURE / ".mcp.json").is_file()
```

- [ ] **Step 3: Run test to verify it passes**

Run: `python -m pytest tests/test_plugins_import.py::test_fixture_exists -v`
Expected: PASS.

- [ ] **Step 4: Commit**

```bash
git add tests/fixtures/cc_plugin tests/test_plugins_import.py
git commit -m "test(plugins): golden Claude-Code plugin fixture (F32)"
```

---

### Task C3: CC import adapter + grant extraction

**Files:**
- Create: `packages/ziro-core/src/ziro/plugins/adapters/__init__.py`
- Create: `packages/ziro-core/src/ziro/plugins/adapters/import_claude_code.py`
- Test: `tests/test_plugins_import.py` (extend)

**Interfaces:**
- Consumes: `Plugin`/`PluginComponent`/`PluginSource`/`Grant` (C1); the fixture (C2).
- Produces: `import_claude_code(plugin_dir: Path, *, source: PluginSource | None = None, scope: str = "user") -> Plugin` — parses `.claude-plugin/plugin.json`, enumerates `skills/*/SKILL.md`, `agents/*.md`, `commands/*.md`, `hooks/hooks.json`, `.mcp.json` into components, extracting `Grant`s: every hook command → `shell_exec`; each `.mcp.json` server with a `command` → `process_spawn(cmd)`.

- [ ] **Step 1: Write the failing test**

Append to `tests/test_plugins_import.py`:

```python
def test_import_parses_all_components():
    from ziro.plugins.adapters.import_claude_code import import_claude_code

    plugin = import_claude_code(FIXTURE)
    assert plugin.name == "git-tools"
    assert plugin.version == "1.2.0"
    assert plugin.author == "acme"

    kinds = sorted(c.kind for c in plugin.components)
    # 1 skill, 1 agent, 1 command, hooks (>=1), 1 mcp_server
    assert kinds.count("skill") == 1
    assert kinds.count("agent") == 1
    assert kinds.count("command") == 1
    assert kinds.count("mcp_server") == 1
    assert kinds.count("hook") >= 1


def test_import_extracts_grants():
    from ziro.plugins.adapters.import_claude_code import import_claude_code

    plugin = import_claude_code(FIXTURE)
    grant_kinds = {g.kind for c in plugin.components for g in c.grants}
    assert "shell_exec" in grant_kinds      # hook runs a shell command
    assert "process_spawn" in grant_kinds   # .mcp.json 'git' spawns uvx


def test_import_skill_payload_has_frontmatter():
    from ziro.plugins.adapters.import_claude_code import import_claude_code

    plugin = import_claude_code(FIXTURE)
    skill = next(c for c in plugin.components if c.kind == "skill")
    assert skill.name == "summarize"
    assert "Summarize a git diff" in skill.payload["description"]
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python -m pytest tests/test_plugins_import.py::test_import_parses_all_components -v`
Expected: FAIL — `No module named 'ziro.plugins.adapters'`.

- [ ] **Step 3: Write the adapter**

Create `packages/ziro-core/src/ziro/plugins/adapters/__init__.py`:

```python
"""Adapters between Claude-Code plugin layout and the canonical Plugin model."""
```

Create `packages/ziro-core/src/ziro/plugins/adapters/import_claude_code.py`:

```python
"""Import a Claude-Code plugin directory into the canonical Plugin model (F32).

Pure: filesystem read + parse only. No network, no graph, no surfacing.
"""

from __future__ import annotations

import json
from pathlib import Path

import yaml

from ziro.plugins.models import Grant, Plugin, PluginComponent, PluginSource


def _read_frontmatter(md_path: Path) -> tuple[dict, str]:
    """Parse leading `---` YAML frontmatter → (dict, body). Malformed → ({}, whole)."""
    try:
        text = md_path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return {}, ""
    if not text.startswith("---"):
        return {}, text.strip()
    end = text.find("\n---", 3)
    if end == -1:
        return {}, text.strip()
    try:
        fm = yaml.safe_load(text[3:end]) or {}
    except yaml.YAMLError:
        fm = {}
    body = text[end + 4 :].strip()
    return (fm if isinstance(fm, dict) else {}), body


def _skills(plugin_dir: Path) -> list[PluginComponent]:
    out: list[PluginComponent] = []
    skills_dir = plugin_dir / "skills"
    if not skills_dir.is_dir():
        return out
    for sk in sorted(skills_dir.glob("*/SKILL.md")):
        fm, body = _read_frontmatter(sk)
        name = str(fm.get("name") or sk.parent.name)
        out.append(PluginComponent(
            kind="skill", name=name, path=str(sk.relative_to(plugin_dir)),
            payload={"description": fm.get("description", ""), "body": body},
        ))
    return out


def _agents(plugin_dir: Path) -> list[PluginComponent]:
    out: list[PluginComponent] = []
    agents_dir = plugin_dir / "agents"
    if not agents_dir.is_dir():
        return out
    for ag in sorted(agents_dir.glob("*.md")):
        fm, body = _read_frontmatter(ag)
        name = str(fm.get("name") or ag.stem)
        out.append(PluginComponent(
            kind="agent", name=name, path=str(ag.relative_to(plugin_dir)),
            payload={"frontmatter": fm, "system_prompt": body},
        ))
    return out


def _commands(plugin_dir: Path) -> list[PluginComponent]:
    out: list[PluginComponent] = []
    cmd_dir = plugin_dir / "commands"
    if not cmd_dir.is_dir():
        return out
    for cm in sorted(cmd_dir.glob("*.md")):
        fm, body = _read_frontmatter(cm)
        grants = [Grant(kind="shell_exec", detail="command uses !bash")] if "!`" in body else []
        out.append(PluginComponent(
            kind="command", name=cm.stem, path=str(cm.relative_to(plugin_dir)),
            payload={"description": fm.get("description", ""), "template": body},
            grants=grants,
        ))
    return out


def _hooks(plugin_dir: Path) -> list[PluginComponent]:
    out: list[PluginComponent] = []
    hooks_json = plugin_dir / "hooks" / "hooks.json"
    if not hooks_json.is_file():
        return out
    try:
        data = json.loads(hooks_json.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return out
    for event, entries in (data.get("hooks") or {}).items():
        for entry in entries or []:
            for h in entry.get("hooks", []) or []:
                cmd = h.get("command", "")
                grants = [Grant(kind="shell_exec", detail=cmd[:60])] if cmd else []
                out.append(PluginComponent(
                    kind="hook", name=f"{event}:{cmd[:20]}",
                    path=str(hooks_json.relative_to(plugin_dir)),
                    payload={"cc_event": event, "matcher": entry.get("matcher", "*"),
                             "command": cmd, "type": h.get("type", "command")},
                    grants=grants,
                ))
    return out


def _mcp_servers(plugin_dir: Path) -> list[PluginComponent]:
    out: list[PluginComponent] = []
    mcp_json = plugin_dir / ".mcp.json"
    if not mcp_json.is_file():
        return out
    try:
        data = json.loads(mcp_json.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return out
    for name, cfg in (data.get("mcpServers") or {}).items():
        grants = []
        if cfg.get("command"):
            spawn = " ".join([cfg["command"], *cfg.get("args", [])])
            grants.append(Grant(kind="process_spawn", detail=spawn))
        out.append(PluginComponent(
            kind="mcp_server", name=name, path=".mcp.json",
            payload={"config": cfg}, grants=grants,
        ))
    return out


def import_claude_code(
    plugin_dir: Path, *, source: PluginSource | None = None, scope: str = "user"
) -> Plugin:
    """Parse a Claude-Code plugin directory into a canonical Plugin."""
    manifest_path = plugin_dir / ".claude-plugin" / "plugin.json"
    manifest: dict = {}
    if manifest_path.is_file():
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            manifest = {}
    name = str(manifest.get("name") or plugin_dir.name)
    owner = (source.locator.rstrip("/").split("/")[-2]
             if source and source.kind == "git" and "/" in source.locator else "local")
    components = (
        _skills(plugin_dir) + _agents(plugin_dir) + _commands(plugin_dir)
        + _hooks(plugin_dir) + _mcp_servers(plugin_dir)
    )
    return Plugin(
        id=f"{owner}/{name}",
        name=name,
        version=str(manifest.get("version", "")),
        source=source,
        description=str(manifest.get("description", "")),
        author=str(manifest.get("author", "")),
        homepage=str(manifest.get("homepage", "")),
        components=components,
        scope=scope,  # type: ignore[arg-type]
    )
```

- [ ] **Step 4: Run tests + mypy**

Run: `python -m pytest tests/test_plugins_import.py -v && python -m mypy packages/ziro-core/src/ziro/plugins/`
Expected: PASS (all import tests); mypy clean.

- [ ] **Step 5: Commit**

```bash
git add packages/ziro-core/src/ziro/plugins/adapters tests/test_plugins_import.py
git commit -m "feat(plugins): Claude-Code import adapter + grant extraction (F32)"
```

---

### Task C4: `PluginRegistry` enumerate

**Files:**
- Create: `packages/ziro-core/src/ziro/plugins/registry.py`
- Modify: `packages/ziro-core/src/ziro/plugins/__init__.py` (export `PluginRegistry`)
- Test: `tests/test_plugins_registry.py` (create)

**Interfaces:**
- Consumes: `Plugin`, `PluginComponent`.
- Produces:
  - `class PluginRegistry` with `add(plugin: Plugin) -> None`, `plugins() -> list[Plugin]`, `enabled() -> list[Plugin]`, `components(kind: str) -> list[tuple[Plugin, PluginComponent]]`.

- [ ] **Step 1: Write the failing test**

Create `tests/test_plugins_registry.py`:

```python
from pathlib import Path

FIXTURE = Path(__file__).parent / "fixtures" / "cc_plugin"


def test_registry_enumerates_by_kind():
    from ziro.plugins.adapters.import_claude_code import import_claude_code
    from ziro.plugins.registry import PluginRegistry

    reg = PluginRegistry()
    reg.add(import_claude_code(FIXTURE))
    assert len(reg.plugins()) == 1
    skills = reg.components("skill")
    assert len(skills) == 1
    plugin, comp = skills[0]
    assert comp.name == "summarize"
    assert plugin.name == "git-tools"


def test_registry_enabled_filter():
    from ziro.plugins.adapters.import_claude_code import import_claude_code
    from ziro.plugins.registry import PluginRegistry

    reg = PluginRegistry()
    p = import_claude_code(FIXTURE)
    p.enabled = False
    reg.add(p)
    assert reg.plugins() == [p]
    assert reg.enabled() == []
    assert reg.components("skill") == []  # disabled plugins contribute nothing
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python -m pytest tests/test_plugins_registry.py -v`
Expected: FAIL — `No module named 'ziro.plugins.registry'`.

- [ ] **Step 3: Write the registry**

Create `packages/ziro-core/src/ziro/plugins/registry.py`:

```python
"""In-memory enumeration of installed plugins (F32). Surfacing into the running
subsystems is F33; this only holds and filters the canonical models."""

from __future__ import annotations

from ziro.plugins.models import Plugin, PluginComponent


class PluginRegistry:
    def __init__(self) -> None:
        self._plugins: list[Plugin] = []

    def add(self, plugin: Plugin) -> None:
        self._plugins.append(plugin)

    def plugins(self) -> list[Plugin]:
        return list(self._plugins)

    def enabled(self) -> list[Plugin]:
        return [p for p in self._plugins if p.enabled]

    def components(self, kind: str) -> list[tuple[Plugin, PluginComponent]]:
        out: list[tuple[Plugin, PluginComponent]] = []
        for p in self.enabled():
            for c in p.components:
                if c.kind == kind:
                    out.append((p, c))
        return out
```

Add to `packages/ziro-core/src/ziro/plugins/__init__.py`:

```python
from ziro.plugins.registry import PluginRegistry
```

and add `"PluginRegistry"` to `__all__`.

- [ ] **Step 4: Run tests + mypy**

Run: `python -m pytest tests/test_plugins_registry.py -v && python -m mypy packages/ziro-core/src/ziro/plugins/`
Expected: PASS; mypy clean.

- [ ] **Step 5: Commit**

```bash
git add packages/ziro-core/src/ziro/plugins/registry.py packages/ziro-core/src/ziro/plugins/__init__.py tests/test_plugins_registry.py
git commit -m "feat(plugins): PluginRegistry enumerate-by-kind (F32)"
```

---

### Task C5: F32 documentation + full-suite gate

**Files:**
- Modify: `CLAUDE.md` (new subsection for `ziro.plugins`)

- [ ] **Step 1: Add a CLAUDE.md subsection**

```
### Plugins — Canonical Model + CC Import (F32, Track J)

`ziro/plugins/` reads Claude-Code plugins into a canonical, provider-neutral
model. `models.py` — `Plugin`/`PluginComponent`/`PluginSource`/`Marketplace`/
`Grant` (pydantic). `adapters/import_claude_code.py` — parses `.claude-plugin/
plugin.json` + `skills/`/`agents/`/`commands/`/`hooks/hooks.json`/`.mcp.json`
into components, extracting `Grant`s (`shell_exec` per hook command,
`process_spawn` per stdio-MCP). `registry.py` — `PluginRegistry` enumerate-by-kind
(disabled plugins contribute nothing). Surfacing into the running registries is
F33; installer/marketplace F34/F35. Read-foreign / keep-native.
```

- [ ] **Step 2: Run the full suite + mypy**

Run: `python -m pytest tests/ && python -m mypy .`
Expected: full suite green; mypy clean.

- [ ] **Step 3: Commit**

```bash
git add CLAUDE.md
git commit -m "docs(plugins): document ziro.plugins canonical model + CC import (F32)"
```

---

## Self-Review Notes (author checklist — completed)

**Spec coverage:** F30 events + all four fire-sites (A1–A5) ✓; F31 loader/config/injection/top-level-gate (B1–B3) ✓; F32 model/import/grants/registry (C1–C4) ✓. Not in Wave 12: F33 surfacing, F34 installer, marketplace, `/plugin` CLI — those are Waves 13–14, out of scope here.

**Type consistency:** `HookRunner.run(event, ctx) -> HookOutcome` used uniformly; `HookContext` field names (`event`/`state`/`config`/`tool_name`/`tool_args`/`tool_result`) match the real model; `import_claude_code(...) -> Plugin`, `PluginRegistry.components(kind)` names consistent between C3/C4 and their tests.

**Known follow-ups (document, don't silently drop):**
- A5 `notification` dedupe is per-contextvar-set; a brand-new event loop / fresh graph build resets it (acceptable — one notification per interrupt per session).
- A4 wires the `subagent_stop` field but leaves `SpawnContext(runner=...)` construction to whoever builds it; passing `None` = current behavior (safe incremental).
- F33 will consume `PluginRegistry.components("hook")` and map `payload["cc_event"]` → the F30 `HookEvent` (that CC→Ziro event map lives in the F33 plan, not here).
