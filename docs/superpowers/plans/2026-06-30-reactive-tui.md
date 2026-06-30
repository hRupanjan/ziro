# Reactive Event-Based TUI + UI Peek — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Replace the TUI's hand-called `update_*`/`_refresh_*` repaints with a central reactive `UIStore` mutated only via typed Textual `Message`s, and make the running UI inspectable via SVG snapshots + a `textual serve` demo harness.

**Architecture:** Events (turn lifecycle, stream ticks, session switches, startup polls) are posted as typed `textual.message.Message`s. `on_<Message>` handlers on the App fold each into a single non-visual `UIStore` widget that holds all state-bearing data as Textual `reactive()` fields. Render widgets subscribe with `self.watch(store, "field", handler)` and repaint automatically. Transcript token-streaming and the slash-suggestion popup stay imperative (interaction mechanics, not derived state).

**Tech Stack:** Python 3.12, Textual ≥8.2.7, textual-dev ≥1.8.0 (`textual serve`), pytest ≥9.0.3, pytest-textual-snapshot (new), Playwright MCP (manual peek).

## Global Constraints

- Demo/serve path must stay **torch-free** — `app/tui/demo.py` and `app/tui/store.py`/`messages.py` must not import the graph stack (`app.graph.*`, `app.cli.runner` at module import). Match the existing `app/tui/app.py` `TYPE_CHECKING`-only pattern for runner imports.
- Cross-thread UI mutation goes through `App.post_message` / `call_from_thread` only (the graph runs on a dedicated background loop).
- Preserve all existing behavior covered by `tests/test_tui.py` — every task keeps `pytest tests/test_tui.py` green.
- `mypy .` must stay green (project rule: no new `Any`, concrete inferred types).
- Snapshot runs must be deterministic: pin terminal size, theme `carbon`, and freeze the spinner frame.
- Windows host: use `pytest` via `uv run pytest`; do not shell out to POSIX-only tools in tests.

---

## File Structure

- `app/tui/store.py` — **Create.** `UIStore(Static)` non-visual reactive holder. One responsibility: own all state-bearing UI data.
- `app/tui/messages.py` — **Create.** Typed `Message` subclasses; the only mutation vocabulary.
- `app/tui/demo.py` — **Create.** `ScriptedRunner` + `main()`; deterministic served app.
- `app/tui/app.py` — **Modify.** Mount the store; add `on_<Message>` handlers; replace `update_*`/`_refresh_*` call sites with message posts; translate stream events to messages.
- `app/tui/widgets.py` — **Modify.** Widgets gain `watch(store, ...)` subscriptions; keep render bodies.
- `tests/test_tui_store.py` — **Create.** Unit tests for `UIStore` + messages (no App mount).
- `tests/test_tui_reactive.py` — **Create.** Pilot tests asserting store→widget reactivity.
- `tests/test_tui_snapshots.py` — **Create.** `pytest-textual-snapshot` SVG baselines.
- `tests/__snapshots__/` — **Create (generated).** Committed SVG baselines.
- `docs/tui-peek.md` — **Create.** Runbook: serve + Playwright peek + snapshot update.
- `pyproject.toml` — **Modify.** Add `pytest-textual-snapshot` to the dev/test group.

---

## Task 1: Snapshot infrastructure + baseline lock

Lock the *current* UI as an SVG baseline before any refactor, so later tasks prove "no visual regression".

**Files:**
- Modify: `pyproject.toml` (dev/test dependency group)
- Create: `tests/test_tui_snapshots.py`
- Create (generated): `tests/__snapshots__/test_tui_snapshots/*.svg`

**Interfaces:**
- Consumes: `app.tui.app.DeepAgentTUI`, the `_FakeRunner` pattern from `tests/test_tui.py`.
- Produces: `snap_app_factory()` helper returning a configured `DeepAgentTUI` for snapshots; reused by Task 7.

- [ ] **Step 1: Find the dev dependency group**

Run: `grep -n "dependency-groups\|\[project.optional" pyproject.toml`
Expected: locate the existing dev/test group (the one carrying `pytest`).

- [ ] **Step 2: Add the snapshot plugin**

Add `pytest-textual-snapshot>=1.0.0` to that group, then:

Run: `uv sync`
Expected: resolves and installs `pytest-textual-snapshot` (+ `syrupy`).

- [ ] **Step 3: Write the first snapshot test (idle UI)**

Create `tests/test_tui_snapshots.py`:

```python
"""SVG snapshot baselines for the TUI (pytest-textual-snapshot).

Each test renders a deterministic app state to SVG; the committed baseline under
tests/__snapshots__/ is diffed on every run. Update baselines deliberately with:
    uv run pytest tests/test_tui_snapshots.py --snapshot-update
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from app.cli.runner import TurnResult
from app.tui.app import DeepAgentTUI


@dataclass
class _FakeProfile:
    agent_id: str = "researcher"
    name: str | None = "Researcher"
    model: str | None = None
    description: str = "a fake agent"
    enabled: bool = True
    voice_enabled: bool = False

    def load_voice_config(self):
        from app.voice.models import VoiceConfig
        return VoiceConfig(enabled=self.voice_enabled)

    def load_compaction_config(self):
        from app.compaction.models import CompactionConfig
        return CompactionConfig(
            model_context_window=10000, reserved_output_tokens=1000,
            schema_headroom_pct=0.05, trigger_pct=0.75,
        )


@dataclass
class _SnapRunner:
    profile: _FakeProfile = field(default_factory=_FakeProfile)
    thread_id: str = "t1"
    active_model: str = "anthropic/claude-x"
    reasoning_effort: str | None = "medium"

    def startup_status(self) -> dict:
        return {"build_ready": True, "model_ready": True, "mcp_connecting": 0,
                "mcp_total": 0, "mcp_done": True, "ready": True}

    async def get_state_messages(self) -> list:
        return []


def snap_app_factory(runner: Any | None = None) -> DeepAgentTUI:
    """A DeepAgentTUI wired to a deterministic runner, carbon theme pinned."""
    return DeepAgentTUI(runner or _SnapRunner(), initial_theme="carbon")


def test_idle_ui(snap_compare):
    assert snap_compare(snap_app_factory(), terminal_size=(100, 30))
```

- [ ] **Step 4: Generate the baseline**

Run: `uv run pytest tests/test_tui_snapshots.py --snapshot-update`
Expected: PASS; an SVG is written under `tests/__snapshots__/test_tui_snapshots/`.

- [ ] **Step 5: Verify the baseline matches on a normal run**

Run: `uv run pytest tests/test_tui_snapshots.py -q`
Expected: PASS (no diff).

- [ ] **Step 6: Commit**

```bash
git add pyproject.toml uv.lock tests/test_tui_snapshots.py tests/__snapshots__
git commit -m "test: add TUI SVG snapshot infra + idle baseline"
```

---

## Task 2: Scripted demo harness + peek runbook

A deterministic, torch-free app for `textual serve` + Playwright, and the runbook for using it.

**Files:**
- Create: `app/tui/demo.py`
- Create: `docs/tui-peek.md`

**Interfaces:**
- Consumes: `app.tui.app.DeepAgentTUI`.
- Produces: `ScriptedRunner` (emits canned `on_event` ticks + an approval via `renderer`); `build_demo_app() -> DeepAgentTUI`; `main()` CLI entry. Reused by Task 7 snapshots.

- [ ] **Step 1: Write the demo-app smoke test**

Add to `tests/test_tui_snapshots.py`:

```python
def test_demo_app_builds_torch_free():
    import sys
    from app.tui.demo import build_demo_app
    app = build_demo_app()
    assert app is not None
    assert "torch" not in sys.modules  # demo path must not import the graph stack
```

- [ ] **Step 2: Run it (fails — no module)**

Run: `uv run pytest tests/test_tui_snapshots.py::test_demo_app_builds_torch_free -q`
Expected: FAIL with `ModuleNotFoundError: app.tui.demo`.

- [ ] **Step 3: Implement the demo harness**

Create `app/tui/demo.py`:

```python
"""Deterministic, torch-free demo app for `textual serve` + Playwright peeking.

    python -m app.tui.demo            # run in this terminal
    textual serve "python -m app.tui.demo"   # serve for the browser
    python -m app.tui.demo --real     # serve the actual engine (needs keys; slow)

The ScriptedRunner emits canned stream events on a timeline so the browser shows a
realistic, populated UI with no LLM, network, or torch import.
"""
from __future__ import annotations

import asyncio
import sys
from dataclasses import dataclass, field
from typing import Any

from app.tui.app import DeepAgentTUI


@dataclass
class _DemoProfile:
    agent_id: str = "researcher"
    name: str | None = "Researcher"
    model: str | None = None
    description: str = "factual research aide"
    enabled: bool = True
    voice_enabled: bool = False

    def load_voice_config(self):
        from app.voice.models import VoiceConfig
        return VoiceConfig(enabled=self.voice_enabled)

    def load_compaction_config(self):
        from app.compaction.models import CompactionConfig
        return CompactionConfig(
            model_context_window=10000, reserved_output_tokens=1000,
            schema_headroom_pct=0.05, trigger_pct=0.75,
        )


class _DemoHuman:
    def __init__(self, text: str) -> None:
        self.content = text


@dataclass
class ScriptedRunner:
    """Stand-in TurnRunner that scripts a populated turn (tokens, todos, usage)."""
    profile: _DemoProfile = field(default_factory=_DemoProfile)
    thread_id: str = "demo-thread"
    active_model: str = "anthropic/claude-x"
    reasoning_effort: str | None = "medium"
    runs: list = field(default_factory=list)

    def startup_status(self) -> dict:
        return {"build_ready": True, "model_ready": True, "mcp_connecting": 0,
                "mcp_total": 0, "mcp_done": True, "ready": True}

    def make_human(self, text: str, attach: Any) -> tuple[_DemoHuman, list]:
        return _DemoHuman(text), []

    async def run_turn(self, human, *, renderer, on_event=None):
        from app.cli.runner import TurnResult
        self.runs.append(human)
        if on_event is not None:
            for tok in ("Looking ", "into ", "that ", "now…"):
                on_event({"type": "token", "chunk": tok})
                await asyncio.sleep(0.15)
            on_event({"type": "state", "values": {
                "todos": [
                    {"content": "Search the corpus", "status": "done"},
                    {"content": "Summarize findings", "status": "in_progress"},
                    {"content": "Draft reply", "status": "pending"},
                ],
                "active_tools": ["rag:search_rag", "webfetch:web_fetch"],
                "usage": {"total_tokens": 6200},
            }})
        return TurnResult(thread_id=self.thread_id, agent_id="researcher",
                          reply="Here is what I found, with sources.")

    async def get_state_messages(self) -> list:
        return []

    def reset_langfuse(self) -> None: ...


def build_demo_app() -> DeepAgentTUI:
    return DeepAgentTUI(ScriptedRunner(), initial_theme="carbon")


def main() -> None:
    if "--real" in sys.argv:
        from app.main import main as real_main  # lazy: pulls the graph stack
        real_main()
        return
    build_demo_app().run()


if __name__ == "__main__":
    main()
```

- [ ] **Step 4: Run the smoke test (passes)**

Run: `uv run pytest tests/test_tui_snapshots.py::test_demo_app_builds_torch_free -q`
Expected: PASS.

- [ ] **Step 5: Write the peek runbook**

Create `docs/tui-peek.md`:

```markdown
# Peeking at the TUI

Two ways to *see* the TUI without a live agent.

## SVG snapshots (CI regression)
- Run baselines:   `uv run pytest tests/test_tui_snapshots.py -q`
- Update baselines (after an intended visual change):
  `uv run pytest tests/test_tui_snapshots.py --snapshot-update`
- Baselines live in `tests/__snapshots__/`. Review SVG diffs in the HTML report
  pytest-textual-snapshot prints on failure.

## Live browser (Playwright)
1. Serve the deterministic demo:
   `textual serve "python -m app.tui.demo"`
   It prints a localhost URL (default http://localhost:8000).
2. Drive it with the Playwright MCP: navigate to the URL, then
   screenshot / click / type. The ScriptedRunner populates tokens, todos,
   active tools, and usage on a timeline.
3. To exercise the real engine instead (needs API keys, non-deterministic):
   `textual serve "python -m app.tui.demo --real"`.

Keep the demo path torch-free — `test_demo_app_builds_torch_free` guards it.
```

- [ ] **Step 6: Manually verify serve boots (optional, local)**

Run: `textual serve "python -m app.tui.demo"` then open the printed URL; confirm the shell paints. Ctrl+C to stop.
Expected: populated TUI in the browser.

- [ ] **Step 7: Commit**

```bash
git add app/tui/demo.py docs/tui-peek.md tests/test_tui_snapshots.py
git commit -m "feat: scripted textual-serve demo harness + peek runbook"
```

---

## Task 3: `UIStore` reactive holder

The single source of truth. A non-visual `Static` so Textual reactives + cross-widget `watch` work, while staying queryable and unit-friendly.

**Files:**
- Create: `app/tui/store.py`
- Create: `tests/test_tui_store.py`

**Interfaces:**
- Produces: `UIStore(Static)` with reactive fields:
  `agent_name: str`, `agent_id: str`, `model: str`, `thread: str`, `effort: str`,
  `busy: bool`, `turn_active: bool`, `build_ready: bool`,
  `startup: dict`, `todos: list`, `active_tools: list`, `used_tokens: int | None`,
  `theme: str`.
  Defaults: strings `""`, bools `False`, `startup={}`, lists `[]`, `used_tokens=None`, `theme="carbon"`.

- [ ] **Step 1: Write the failing unit test**

Create `tests/test_tui_store.py`:

```python
"""Unit tests for UIStore — reactive defaults + assignment, no App mount needed."""
from __future__ import annotations

from app.tui.store import UIStore


def test_store_defaults():
    s = UIStore()
    assert s.agent_name == ""
    assert s.busy is False
    assert s.turn_active is False
    assert s.startup == {}
    assert s.todos == []
    assert s.active_tools == []
    assert s.used_tokens is None
    assert s.theme == "carbon"


def test_store_assignment_sticks():
    s = UIStore()
    s.agent_name = "Researcher"
    s.busy = True
    s.todos = [{"content": "x", "status": "pending"}]
    s.used_tokens = 4096
    assert s.agent_name == "Researcher"
    assert s.busy is True
    assert s.todos == [{"content": "x", "status": "pending"}]
    assert s.used_tokens == 4096
```

- [ ] **Step 2: Run it (fails — no module)**

Run: `uv run pytest tests/test_tui_store.py -q`
Expected: FAIL with `ModuleNotFoundError: app.tui.store`.

- [ ] **Step 3: Implement `UIStore`**

Create `app/tui/store.py`:

```python
"""Central reactive state store for the TUI (the single source of truth).

A non-visual ``Static`` (display:none) so Textual ``reactive`` descriptors and
cross-widget ``self.watch(store, "field", cb)`` subscriptions work. Mutated ONLY by
the App's ``on_<Message>`` handlers (see app/tui/messages.py); never by widgets.
Render widgets subscribe to the fields they paint and repaint in their watchers.
"""
from __future__ import annotations

from textual.reactive import reactive
from textual.widgets import Static


class UIStore(Static):
    # session identity
    agent_name: reactive[str] = reactive("")
    agent_id: reactive[str] = reactive("")
    model: reactive[str] = reactive("")
    thread: reactive[str] = reactive("")
    effort: reactive[str] = reactive("")
    # lifecycle
    busy: reactive[bool] = reactive(False)
    turn_active: reactive[bool] = reactive(False)
    build_ready: reactive[bool] = reactive(False)
    startup: reactive[dict] = reactive(dict)
    # content
    todos: reactive[list] = reactive(list)
    active_tools: reactive[list] = reactive(list)
    used_tokens: reactive[int | None] = reactive(None)
    # chrome
    theme: reactive[str] = reactive("carbon")

    def on_mount(self) -> None:
        self.display = False
```

Note: `reactive(dict)` / `reactive(list)` pass the factory so each instance gets a fresh mutable default (Textual calls it per instance).

- [ ] **Step 4: Run the unit tests (pass)**

Run: `uv run pytest tests/test_tui_store.py -q`
Expected: PASS (both tests).

- [ ] **Step 5: Commit**

```bash
git add app/tui/store.py tests/test_tui_store.py
git commit -m "feat: UIStore reactive state holder for the TUI"
```

---

## Task 4: Typed UI messages

The mutation vocabulary. Plain `Message` subclasses carrying payloads.

**Files:**
- Create: `app/tui/messages.py`
- Modify: `tests/test_tui_store.py` (append construction tests)

**Interfaces:**
- Produces these `Message` subclasses (constructor args → attributes):
  - `SessionSwitched(agent_name: str, agent_id: str, model: str, thread: str, effort: str)`
  - `BusyChanged(busy: bool, turn_active: bool)`
  - `StartupTicked(status: dict)`
  - `StateChanged(todos: list, active_tools: list, used_tokens: int | None)`
  - `ThemeChanged(theme: str)`
  - `UsageChanged(used_tokens: int | None)`

- [ ] **Step 1: Write the failing construction test**

Append to `tests/test_tui_store.py`:

```python
def test_messages_carry_payload():
    from app.tui.messages import (
        BusyChanged, SessionSwitched, StartupTicked, StateChanged,
        ThemeChanged, UsageChanged,
    )
    s = SessionSwitched(agent_name="R", agent_id="researcher",
                        model="m", thread="t", effort="medium")
    assert (s.agent_name, s.agent_id, s.model, s.thread, s.effort) == \
        ("R", "researcher", "m", "t", "medium")
    assert BusyChanged(busy=True, turn_active=True).busy is True
    assert StartupTicked(status={"ready": True}).status == {"ready": True}
    sc = StateChanged(todos=[1], active_tools=["a"], used_tokens=5)
    assert (sc.todos, sc.active_tools, sc.used_tokens) == ([1], ["a"], 5)
    assert ThemeChanged(theme="nord").theme == "nord"
    assert UsageChanged(used_tokens=9).used_tokens == 9
```

- [ ] **Step 2: Run it (fails — no module)**

Run: `uv run pytest tests/test_tui_store.py::test_messages_carry_payload -q`
Expected: FAIL with `ModuleNotFoundError: app.tui.messages`.

- [ ] **Step 3: Implement the messages**

Create `app/tui/messages.py`:

```python
"""Typed Textual messages — the ONLY vocabulary that mutates the UIStore.

The App's ``on_<Message>`` handlers fold each into the store; reactive watchers on
the render widgets then repaint. Posting (App.post_message) is thread-safe, so the
graph-loop stream sink can post these via call_from_thread without touching widgets.
"""
from __future__ import annotations

from textual.message import Message


class SessionSwitched(Message):
    def __init__(self, *, agent_name: str, agent_id: str, model: str,
                 thread: str, effort: str) -> None:
        self.agent_name = agent_name
        self.agent_id = agent_id
        self.model = model
        self.thread = thread
        self.effort = effort
        super().__init__()


class BusyChanged(Message):
    def __init__(self, *, busy: bool, turn_active: bool) -> None:
        self.busy = busy
        self.turn_active = turn_active
        super().__init__()


class StartupTicked(Message):
    def __init__(self, *, status: dict) -> None:
        self.status = status
        super().__init__()


class StateChanged(Message):
    def __init__(self, *, todos: list, active_tools: list,
                 used_tokens: int | None) -> None:
        self.todos = todos
        self.active_tools = active_tools
        self.used_tokens = used_tokens
        super().__init__()


class UsageChanged(Message):
    def __init__(self, *, used_tokens: int | None) -> None:
        self.used_tokens = used_tokens
        super().__init__()


class ThemeChanged(Message):
    def __init__(self, *, theme: str) -> None:
        self.theme = theme
        super().__init__()
```

- [ ] **Step 4: Run the test (pass)**

Run: `uv run pytest tests/test_tui_store.py::test_messages_carry_payload -q`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add app/tui/messages.py tests/test_tui_store.py
git commit -m "feat: typed UI messages as the store-mutation vocabulary"
```

---

## Task 5: Mount the store + subscribe widgets (additive, no behavior change)

Wire `UIStore` into the App and add `on_<Message>` handlers that mutate it. Widgets gain `watch(store, ...)` subscriptions **alongside** the existing `update_*` (which still runs). Nothing is deleted yet — this task proves reactivity works while the old path is the safety net.

**Files:**
- Modify: `app/tui/app.py` (compose, on_mount, message handlers)
- Modify: `app/tui/widgets.py` (widget `watch` subscriptions)
- Create: `tests/test_tui_reactive.py`

**Interfaces:**
- Consumes: `UIStore` (Task 3); messages (Task 4).
- Produces: `DeepAgentTUI.store: UIStore`; handlers `on_session_switched`, `on_busy_changed`, `on_startup_ticked`, `on_state_changed`, `on_usage_changed`, `on_theme_changed`. Widget methods `_bind_store(store)` on `SidePane`, `StatusFooter`, `HeaderBar`, `ContextMeter`, `WorkingIndicator`.

- [ ] **Step 1: Write the failing reactive test**

Create `tests/test_tui_reactive.py`:

```python
"""Pilot tests: posting a message mutates the store AND repaints the bound widget."""
from __future__ import annotations

from app.tui.app import DeepAgentTUI
from app.tui.messages import SessionSwitched, StateChanged
from app.tui.widgets import SidePane, StatusFooter
# Reuse the fake runner from the main TUI test module.
from tests.test_tui import _FakeRunner


async def test_state_changed_message_updates_sidepane_via_store():
    app = DeepAgentTUI(_FakeRunner())
    async with app.run_test() as pilot:
        await pilot.pause()
        app.post_message(StateChanged(
            todos=[{"content": "do X", "status": "in_progress"}],
            active_tools=["rag:search_rag"], used_tokens=1234,
        ))
        await pilot.pause()
        assert app.store.todos[0]["content"] == "do X"
        assert app.store.used_tokens == 1234
        side = app.query_one(SidePane)
        assert "do X" in side.last_text            # widget repainted from the store
        assert "rag:search_rag" in side.last_text


async def test_session_switched_message_updates_footer_via_store():
    app = DeepAgentTUI(_FakeRunner())
    async with app.run_test() as pilot:
        await pilot.pause()
        app.post_message(SessionSwitched(
            agent_name="Researcher", agent_id="researcher",
            model="anthropic/claude-x", thread="t9", effort="high",
        ))
        await pilot.pause()
        assert app.store.agent_name == "Researcher"
        footer = app.query_one(StatusFooter)
        assert "Researcher" in footer.last_text
        assert "t9" in footer.last_text
```

- [ ] **Step 2: Run it (fails — no `app.store`)**

Run: `uv run pytest tests/test_tui_reactive.py -q`
Expected: FAIL with `AttributeError: 'DeepAgentTUI' object has no attribute 'store'`.

- [ ] **Step 3: Mount the store in the App**

In `app/tui/app.py`, import the store + messages near the other tui imports:

```python
from app.tui.store import UIStore
from app.tui.messages import (
    BusyChanged, SessionSwitched, StartupTicked, StateChanged,
    ThemeChanged, UsageChanged,
)
```

In `__init__`, before widgets exist, create the store and keep a handle:

```python
        self.store = UIStore(id="store")
```

In `compose`, yield it first inside the root (it is display:none):

```python
        yield self.store
```

(Place `yield self.store` as the first child of the outer `Horizontal()` — or before it — so `query_one(UIStore)` resolves and `self.app.store` is available to widgets in their `on_mount`.)

- [ ] **Step 4: Add message handlers that mutate the store**

Add to `DeepAgentTUI` (anywhere among the handlers):

```python
    def on_session_switched(self, msg: SessionSwitched) -> None:
        self.store.agent_name = msg.agent_name
        self.store.agent_id = msg.agent_id
        self.store.model = msg.model
        self.store.thread = msg.thread
        self.store.effort = msg.effort

    def on_busy_changed(self, msg: BusyChanged) -> None:
        self.store.busy = msg.busy
        self.store.turn_active = msg.turn_active

    def on_startup_ticked(self, msg: StartupTicked) -> None:
        self.store.startup = msg.status
        self.store.build_ready = bool(msg.status.get("build_ready"))

    def on_state_changed(self, msg: StateChanged) -> None:
        self.store.todos = msg.todos
        self.store.active_tools = msg.active_tools
        if msg.used_tokens is not None:
            self.store.used_tokens = msg.used_tokens

    def on_usage_changed(self, msg: UsageChanged) -> None:
        self.store.used_tokens = msg.used_tokens

    def on_theme_changed(self, msg: ThemeChanged) -> None:
        self.store.theme = msg.theme
```

- [ ] **Step 5: Subscribe the widgets to the store**

In `app/tui/widgets.py`, add a `_bind_store` to each state-bearing widget. Example for `SidePane`:

```python
    def _bind_store(self, store) -> None:
        """Repaint from the store whenever todos or active_tools change."""
        def _repaint(_value) -> None:
            self.update_state(list(store.todos), list(store.active_tools))
        self.watch(store, "todos", _repaint, init=False)
        self.watch(store, "active_tools", _repaint, init=False)
```

For `StatusFooter` add `_bind_store` watching `agent_name`/`thread`/`model`/`effort` (call `set_session(...)` from store fields), plus `used_tokens` (call `update_usage({"usage": {"total_tokens": store.used_tokens}})`) and `startup` (call `set_startup(store.startup)`). For `HeaderBar` watch the session fields → `set_session`. For `ContextMeter` watch `used_tokens` → `update_usage`. For `WorkingIndicator` watch `busy` → `start()/stop()`.

Concrete `StatusFooter._bind_store`:

```python
    def _bind_store(self, store) -> None:
        def _session(_v=None) -> None:
            self.set_session(agent=store.agent_name or "—", thread=store.thread or "—",
                             model=store.model or "—", effort=store.effort or "default")
            if store.used_tokens is not None:
                self.update_usage({"usage": {"total_tokens": store.used_tokens}})
        for f in ("agent_name", "thread", "model", "effort"):
            self.watch(store, f, _session, init=False)
        self.watch(store, "used_tokens", lambda _v: store.used_tokens is not None and
                   self.update_usage({"usage": {"total_tokens": store.used_tokens}}),
                   init=False)
        self.watch(store, "startup", lambda _v: self.set_startup(store.startup), init=False)
```

- [ ] **Step 6: Call `_bind_store` from the App after mount**

In `DeepAgentTUI.on_mount`, after the store exists and widgets are mounted, bind them:

```python
        for w in (self.query_one(SidePane), self.query_one(StatusFooter),
                  self.query_one(HeaderBar), self.query_one(ContextMeter),
                  self.query_one(WorkingIndicator)):
            w._bind_store(self.store)
```

(Add `HeaderBar`, `ContextMeter`, `WorkingIndicator` to the existing widget imports in `app.py` if not already imported.)

- [ ] **Step 7: Run the reactive tests (pass)**

Run: `uv run pytest tests/test_tui_reactive.py -q`
Expected: PASS (both).

- [ ] **Step 8: Run the full TUI suite (still green — additive change)**

Run: `uv run pytest tests/test_tui.py tests/test_tui_store.py tests/test_tui_snapshots.py -q`
Expected: PASS. (Snapshots unchanged — the store path is additive; old `update_*` still drives the same renders.)

- [ ] **Step 9: Commit**

```bash
git add app/tui/app.py app/tui/widgets.py tests/test_tui_reactive.py
git commit -m "feat: mount UIStore + message handlers + widget store subscriptions"
```

---

## Task 6: Flip event flow to messages; delete imperative refresh

Make messages the *only* mutation path. Replace each `update_*`/`_refresh_*` call site with a message post, route stream events into messages, and delete the now-dead helpers.

**Files:**
- Modify: `app/tui/app.py`

**Interfaces:**
- Consumes: handlers + store from Task 5.
- Produces: `_on_event` posts `StateChanged`; `_refresh_footer`/`_refresh_usage` replaced by `_post_session()`/`_post_usage()` helpers; `_tick_startup` posts `StartupTicked`; switches/turn lifecycle post `SessionSwitched`/`BusyChanged`.

- [ ] **Step 1: Route the stream sink through a message**

Replace the body of `_on_event` so the `state` branch posts a message instead of poking widgets:

```python
    def _on_event(self, ev: dict) -> None:
        kind = ev.get("type")
        if kind == "token":
            self.query_one(TranscriptLog).stream_token(ev.get("chunk"))
        elif kind == "state":
            values = ev.get("values") or {}
            self.post_message(StateChanged(
                todos=values.get("todos", []),
                active_tools=values.get("active_tools", []),
                used_tokens=read_total_tokens(values),
            ))
```

(`TranscriptLog.stream_token` stays imperative — transcript is out of store scope.)

- [ ] **Step 2: Replace `_refresh_footer` with a session post**

Replace `_refresh_footer`'s body so it derives values and posts `SessionSwitched` (boot mode posts placeholders); also configure the `ContextMeter` denominator (that part stays — it is config, not state):

```python
    def _refresh_footer(self) -> None:
        if self.runner is None:
            self.post_message(SessionSwitched(
                agent_name="—", agent_id="—", model="starting…",
                thread="—", effort="default"))
            return
        agent = getattr(self.runner.profile, "name", None) or self.runner.profile.agent_id
        self.post_message(SessionSwitched(
            agent_name=agent, agent_id=self.runner.profile.agent_id,
            model=self.runner.active_model or "env default",
            thread=self.runner.thread_id,
            effort=self.runner.reasoning_effort or "default"))
        cfg_loader = getattr(self.runner.profile, "load_compaction_config", None)
        if cfg_loader is not None:
            try:
                self.query_one(ContextMeter).configure(
                    model=self.runner.active_model, cfg=cfg_loader())
            except Exception:  # noqa: BLE001
                pass
```

- [ ] **Step 3: Replace `_refresh_usage` with a usage post**

```python
    async def _refresh_usage(self) -> None:
        if self.runner is None:
            return
        try:
            msgs = await self._submit(self.runner.get_state_messages())
        except Exception:  # noqa: BLE001
            msgs = []
        self.post_message(UsageChanged(used_tokens=read_total_tokens({"messages": msgs})))
```

- [ ] **Step 4: Post `StartupTicked` from `_tick_startup`**

In `_tick_startup`, replace the two `self.query_one(StatusFooter).set_startup(...)` calls with `self.post_message(StartupTicked(status=...))` (boot-mode dict and the real `status` dict respectively). Keep the `build_ready`/drain and timer-stop logic.

- [ ] **Step 5: Post `BusyChanged` at turn boundaries**

In `_drive`, set busy via a post at the start and in the `finally`:

```python
        self._busy = True
        self._turn_active = True
        self.post_message(BusyChanged(busy=True, turn_active=True))
```
and in `finally`:
```python
        self._busy = False
        self._turn_active = False
        self.post_message(BusyChanged(busy=False, turn_active=False))
```

Keep the `WorkingIndicator.start(...)`/`stop()` calls for now **only if** the indicator label is dynamic (the spinner label "Agent working… · Ctrl+S to stop" carries text the store boolean can't). Move the *visibility* to the store watcher (Task 5 binds `busy`→start/stop); pass the label by calling `self.query_one(WorkingIndicator).start(label)` before the post when a custom label is needed. The watcher's plain `start()` is idempotent.

- [ ] **Step 6: Delete dead direct-widget pokes**

Remove the now-redundant direct calls that the store path replaces:
- In `_on_event`, the old `SidePane.update_state` / `StatusFooter.update_usage` / `ContextMeter.update_usage` lines (replaced by Step 1).
- Any remaining `self.query_one(StatusFooter).set_startup(...)` outside the watcher.

Leave `SidePane.update_state([], [])` in `on_mount`/`_switch_theme` **only** if a test asserts an immediate clear; otherwise post `StateChanged(todos=[], active_tools=[], used_tokens=None)`.

- [ ] **Step 7: Run the full suite**

Run: `uv run pytest tests/test_tui.py tests/test_tui_reactive.py tests/test_tui_store.py -q`
Expected: PASS. If a test in `test_tui.py` asserted on `last_text` immediately after a synchronous call that is now async (message round-trip), add `await pilot.pause()` before the assert in that test.

- [ ] **Step 8: Re-baseline snapshots if the render is byte-identical (it should be)**

Run: `uv run pytest tests/test_tui_snapshots.py -q`
Expected: PASS (renders unchanged). If it fails purely from timing of a populated state, that is Task 7's territory — confirm the *idle* snapshot still matches.

- [ ] **Step 9: Commit**

```bash
git add app/tui/app.py
git commit -m "refactor: TUI mutates only via messages; delete imperative refresh"
```

---

## Task 7: Snapshot the populated states

Now that state flows through the store deterministically, lock the richer screens.

**Files:**
- Modify: `tests/test_tui_snapshots.py`
- Create (generated): new SVG baselines.

**Interfaces:**
- Consumes: `snap_app_factory` (Task 1), `ScriptedRunner`/`build_demo_app` (Task 2), messages (Task 4).

- [ ] **Step 1: Add a populated-side-pane snapshot**

```python
def test_sidepane_populated(snap_compare):
    from app.tui.messages import StateChanged

    async def run_before(pilot):
        pilot.app.post_message(StateChanged(
            todos=[
                {"content": "Search the corpus", "status": "done"},
                {"content": "Summarize findings", "status": "in_progress"},
                {"content": "Draft reply", "status": "pending"},
            ],
            active_tools=["rag:search_rag", "webfetch:web_fetch"],
            used_tokens=6200,
        ))
        await pilot.pause()

    assert snap_compare(snap_app_factory(), terminal_size=(100, 30),
                        run_before=run_before)
```

- [ ] **Step 2: Add a context-meter-hot snapshot**

```python
def test_context_meter_hot(snap_compare):
    from app.tui.messages import UsageChanged

    async def run_before(pilot):
        pilot.app.post_message(UsageChanged(used_tokens=7000))  # > reveal, near trigger
        await pilot.pause()

    assert snap_compare(snap_app_factory(), terminal_size=(100, 30),
                        run_before=run_before)
```

- [ ] **Step 3: Add an approval-modal snapshot**

```python
def test_approval_modal(snap_compare):
    from app.graph.interrupts import InterruptKind, InterruptRequest

    async def run_before(pilot):
        req = InterruptRequest(
            kind=InterruptKind.TOOL_PERMISSION,
            reason="Approve tool call: shell:run_shell",
            options=["allow", "deny", "allow_always"], default_action="deny")
        pilot.app.run_worker(pilot.app._approve(req))
        for _ in range(20):
            from app.tui.modals import ApprovalModal
            if isinstance(pilot.app.screen, ApprovalModal):
                break
            await pilot.pause()

    assert snap_compare(snap_app_factory(), terminal_size=(100, 30),
                        run_before=run_before)
```

- [ ] **Step 4: Generate the new baselines**

Run: `uv run pytest tests/test_tui_snapshots.py --snapshot-update -q`
Expected: PASS; three new SVGs written.

- [ ] **Step 5: Eyeball the SVGs**

Open the three new files under `tests/__snapshots__/test_tui_snapshots/` and confirm they show the intended populated states (todos with glyphs, amber/red meter, modal buttons).

- [ ] **Step 6: Verify a clean re-run**

Run: `uv run pytest tests/test_tui_snapshots.py -q`
Expected: PASS (no diff).

- [ ] **Step 7: Commit**

```bash
git add tests/test_tui_snapshots.py tests/__snapshots__
git commit -m "test: SVG snapshots for populated TUI states"
```

---

## Task 8: Cleanup + type check + final verification

Remove anything the refactor orphaned; prove the whole suite + types are green.

**Files:**
- Modify: `app/tui/app.py`, `app/tui/widgets.py` (dead-code removal only)

**Interfaces:** none new.

- [ ] **Step 1: Grep for orphaned imperative calls**

Run: `grep -n "update_state\|update_usage\|set_session\|set_startup\|_refresh_footer\|_refresh_usage" app/tui/app.py`
Expected: only the watcher-internal calls (in `widgets.py` `_bind_store`) and the `_refresh_*` definitions that now post messages remain; no stray direct widget pokes in `app.py` handlers. Remove any leftover.

- [ ] **Step 2: Remove unused widget imports**

If `app.py` no longer references a widget class directly (e.g. it only posts messages), drop it from the import — but keep `query_one(...)` targets (`SidePane`, `StatusFooter`, `HeaderBar`, `ContextMeter`, `WorkingIndicator`, `TranscriptLog`, `ChatInput`, `CommandSuggestions`) that are still queried.

- [ ] **Step 3: Type check**

Run: `uv run mypy .`
Expected: PASS (0 errors). Fix any `reactive`/message typing gaps with concrete types (no `Any`).

- [ ] **Step 4: Full TUI + adjacent suites**

Run: `uv run pytest tests/test_tui.py tests/test_tui_reactive.py tests/test_tui_store.py tests/test_tui_snapshots.py tests/test_tui_theme.py tests/test_instant_tui.py tests/test_context_meter.py -q`
Expected: PASS.

- [ ] **Step 5: Torch-free guard still holds**

Run: `uv run pytest tests/test_tui_silence.py tests/test_instant_tui.py -q`
Expected: PASS (shell + demo paths stay torch-free).

- [ ] **Step 6: Commit**

```bash
git add app/tui/app.py app/tui/widgets.py
git commit -m "chore: remove orphaned imperative TUI refresh; mypy green"
```

---

## Self-Review (completed)

- **Spec coverage:** central reactive store → Task 3; typed messages → Task 4; messages-only mutation → Task 6; state-bearing scope (transcript/suggestions left imperative) → honored in Tasks 5–6; SVG snapshots → Tasks 1,7; textual-serve demo + `--real` → Task 2; Pilot tests on store values → Task 5; migration phases 1–5 → Tasks 1–8; snapshot determinism (size/theme/spinner) → Tasks 1,7 + Global Constraints; torch-free demo → Tasks 2,8.
- **Placeholder scan:** no TBD/TODO; every code step shows real code; runbook + tests are concrete.
- **Type consistency:** message constructors (Task 4) match handler reads (Task 5) and posts (Task 6); `read_total_tokens` reused from `app/tui/widgets.py` for usage; `_bind_store` defined per widget (Task 5) and called once in `on_mount` (Task 5 Step 6).
- **Known risk to watch during execution:** if Textual's `reactive(dict)`/`reactive(list)` factory form is unavailable in the pinned version, fall back to `reactive({})`/`reactive([])` with `always_update=True` and never mutate in place (always reassign) — the message handlers already reassign, so this holds.
