# New-thread Command Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Make starting a fresh thread discoverable — add `/new`, `Ctrl+N`, and a "+ New thread" row in the in-chat thread picker.

**Architecture:** `/thread new` already works; this exposes it. The picker is unblocked by splitting `allow_new`'s conflated duties behind a `NEW` sentinel (mirroring the existing `BACK` sentinel) plus an `esc_starts_new` flag. All four entry points funnel through one lifted `ZiroTUI._start_new_thread()` method. A folded-in fix gives `TurnRunner` the bash-session cleanup `ChatSession` already has.

**Tech Stack:** Python 3.12, Textual 8.2.7, pytest (no pytest-asyncio — `tests/conftest.py` runs bare `async def test_*` via an `asyncio.run` hook), rich.

**Spec:** `docs/superpowers/specs/2026-07-15-new-thread-command-design.md`

## Global Constraints

- **Launch-flow behavior must not change.** `ThreadPickerScreen`'s constructor defaults (`allow_new=True, esc_starts_new=True`) reproduce today exactly: Esc → new thread, row → new thread.
- **One implementation.** `/new`, `Ctrl+N`, the picker row, and `/thread new` must all call the same `ZiroTUI._start_new_thread()`. No copies.
- **`app/onboarding/*` is config-free** — never import `app.core.config` / `ziro.core.config` there (it freezes env into module constants at import).
- **Sentinels are plain `str`** so they slot into the existing `str | None` dismiss channel with no type widening (see `BACK`'s comment in `app/onboarding/flow.py`).
- **`/clear` stays retired.** Do not re-register it.
- Tests: bare `async def test_*` needs no decorator. Textual screens are driven through a host `App` + `run_test()` pilot.
- Commit after every task.

---

### Task 1: `NEW` sentinel + picker contract

**Files:**
- Modify: `app/onboarding/flow.py:22` (add `NEW` beside `BACK`)
- Modify: `app/tui/screens/pickers.py:112-175` (`ThreadPickerScreen`)
- Create: `tests/test_new_thread.py`

**Interfaces:**
- Consumes: `BACK` from `app/onboarding/flow.py`.
- Produces:
  - `NEW: Final[str] = "__new__"` in `app/onboarding/flow.py`.
  - `ThreadPickerScreen(rows, allow_new=True, esc_starts_new=True, on_delete=None)` — dismisses `NEW` when the new row is chosen, a thread id for a real row, `BACK` on Ctrl+B, and `NEW`/`None` on Esc per `esc_starts_new`.

- [ ] **Step 1: Write the failing tests**

Create `tests/test_new_thread.py`:

```python
"""/new + the in-chat picker's '+ New thread' row (2026-07-15 design)."""

from __future__ import annotations

from typing import Any

from textual.app import App, ComposeResult
from textual.widgets import Static

from app.onboarding.flow import BACK, NEW
from app.tui.screens.pickers import ThreadPickerScreen

_ROWS: list[tuple[str, dict]] = [
    ("u1_default_aaa", {"title": "First thread", "agent": "default", "last_at": ""}),
    ("u1_default_bbb", {"title": "Second thread", "agent": "default", "last_at": ""}),
]


def _host(screen: ThreadPickerScreen) -> App:
    """Minimal host App so a ModalScreen can be pushed (mirrors test_mcp_panel.py)."""

    class Host(App):
        result: Any = "__unset__"

        def compose(self) -> ComposeResult:
            yield Static("host")

        def on_mount(self) -> None:
            def _done(r: Any) -> None:
                self.result = r

            self.push_screen(screen, _done)

    return Host()


async def test_new_row_dismisses_new_sentinel():
    # "+ New thread" is the first row and starts highlighted.
    app = _host(ThreadPickerScreen(_ROWS, allow_new=True, esc_starts_new=False))
    async with app.run_test() as pilot:
        await pilot.pause()
        await pilot.press("enter")
        await pilot.pause()
        assert app.result == NEW


async def test_real_row_dismisses_thread_id():
    app = _host(ThreadPickerScreen(_ROWS, allow_new=True, esc_starts_new=False))
    async with app.run_test() as pilot:
        await pilot.pause()
        await pilot.press("down")   # off "+ New thread" onto the first real row
        await pilot.press("enter")
        await pilot.pause()
        assert app.result == "u1_default_aaa"


async def test_esc_cancels_when_esc_starts_new_false():
    # In-chat: Esc must KEEP the current thread → None, never NEW.
    app = _host(ThreadPickerScreen(_ROWS, allow_new=True, esc_starts_new=False))
    async with app.run_test() as pilot:
        await pilot.pause()
        await pilot.press("escape")
        await pilot.pause()
        assert app.result is None


async def test_esc_starts_new_when_flag_set():
    # Launch: Esc means "+ New thread" (today's behavior), now spelled NEW.
    app = _host(ThreadPickerScreen(_ROWS, allow_new=True, esc_starts_new=True))
    async with app.run_test() as pilot:
        await pilot.pause()
        await pilot.press("escape")
        await pilot.pause()
        assert app.result == NEW


async def test_ctrl_b_dismisses_back():
    app = _host(ThreadPickerScreen(_ROWS, allow_new=True, esc_starts_new=False))
    async with app.run_test() as pilot:
        await pilot.pause()
        await pilot.press("ctrl+b")
        await pilot.pause()
        assert app.result == BACK


async def test_hint_tracks_esc_semantics_not_allow_new():
    # The hint must not lie: allow_new=True + esc_starts_new=False → "Esc to cancel".
    app = _host(ThreadPickerScreen(_ROWS, allow_new=True, esc_starts_new=False))
    async with app.run_test() as pilot:
        await pilot.pause()
        hint = str(app.screen.query_one("#pick-hint", Static).renderable)
        assert "cancel" in hint.lower()
        assert "new thread" not in hint.lower()


async def test_allow_new_false_hides_row():
    app = _host(ThreadPickerScreen(_ROWS, allow_new=False, esc_starts_new=False))
    async with app.run_test() as pilot:
        await pilot.pause()
        await pilot.press("enter")
        await pilot.pause()
        # No "+ New thread" row → the first row IS a real thread.
        assert app.result == "u1_default_aaa"
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `python -m pytest tests/test_new_thread.py -v`
Expected: FAIL — `ImportError: cannot import name 'NEW' from 'app.onboarding.flow'`

- [ ] **Step 3: Add the `NEW` sentinel**

In `app/onboarding/flow.py`, directly below the `BACK` definition (line 22):

```python
BACK: Final[str] = "__back__"

# 2026-07-15: the shared "start a fresh thread" sentinel. ThreadPickerScreen
# dismisses this when its "+ New thread" row is chosen; each consumer maps it to
# its own meaning (the launch flow → apply_thread_choice(None); in-chat → mint a
# fresh thread). It exists because the row and Esc previously BOTH dismissed
# None, so an in-chat consumer could not tell "start fresh" from "cancel" — two
# opposite intents. Same plain-str rationale as BACK: it slots into the existing
# `str | None` dismiss channel, and no real thread id can collide with it (ids
# are minted as `{user}_{agent}_{uuid4hex[:8]}`).
NEW: Final[str] = "__new__"
```

- [ ] **Step 4: Rewrite `ThreadPickerScreen`'s contract**

In `app/tui/screens/pickers.py`, update the import (line 17):

```python
from app.onboarding.flow import BACK, NEW
```

Replace the class docstring, `BINDINGS`, `__init__`, `compose`, `action_new_thread`, and `on_option_list_option_selected` (lines 112-175) with:

```python
class ThreadPickerScreen(ModalScreen[str | None]):
    """'+ New thread' (default) above resumable threads; dismisses one of:

    - a thread id   — resume that thread
    - ``NEW``       — start a fresh thread
    - ``BACK``      — Ctrl+B, step back (launch flow only)
    - ``None``      — Esc/cancel, do nothing

    ``allow_new`` renders the "+ New thread" row. ``esc_starts_new`` says what
    Esc means, and is SEPARATE from ``allow_new`` on purpose: at launch there is
    no current thread, so Esc → new is correct; in-chat, Esc must keep the thread
    you are in. One flag cannot honestly express both, and conflating them is why
    the row could not simply be enabled in-chat (the row and Esc both dismissed
    ``None``, so the consumer could not tell "start fresh" from "cancel").

    An optional ``on_delete`` (thread deletion, Batch 2) wires a destructive Del
    key on a highlighted REAL thread row: confirm via ``ConfirmModal``, then
    run the async callback and — on success — drop that row from the
    ``OptionList`` in place, staying open (delete several, then pick one)."""

    DEFAULT_CSS = _BOX_CSS.format(cls="ThreadPickerScreen")
    _NEW = "__new__"

    BINDINGS = [
        Binding("escape", "escape", "Cancel", show=False),
        _BACK_BINDING,
        Binding("delete", "delete_thread", "Delete", show=True),
    ]

    def __init__(
        self,
        rows: list[tuple[str, dict]],
        allow_new: bool = True,
        esc_starts_new: bool = True,
        on_delete: "Callable[[str], Awaitable[bool]] | None" = None,
    ) -> None:
        super().__init__()
        self._rows = rows
        self._allow_new = allow_new
        self._esc_starts_new = esc_starts_new
        self._on_delete = on_delete
        self._titles = {tid: (e.get("title") or tid) for tid, e in rows}

    def action_back(self) -> None:
        self.dismiss(BACK)

    def compose(self) -> ComposeResult:
        options: list[Option] = []
        if self._allow_new:
            options.append(Option("+ New thread", id=self._NEW))
        for tid, e in self._rows:
            title = e.get("title") or tid
            label = f"{title}  ·  {e.get('agent', '?')}  ·  {_age(e.get('last_at', ''))}"
            options.append(Option(label, id=tid))
        with Vertical(id="pick-box"):
            yield Static("Pick a thread", id="pick-title")
            # markup=False: titles are user-authored first-message text — render
            # any Rich-markup-looking brackets literally instead of parsing them.
            yield OptionList(*options, id="thread-list", markup=False)
            hint_bits = ["Enter to choose"]
            # Keyed on esc_starts_new, NOT allow_new: with the row shown in-chat
            # (allow_new=True, esc_starts_new=False) the old wording would claim
            # "Esc for new thread" while Esc actually cancels.
            hint_bits.append(
                "Esc for new thread" if self._esc_starts_new else "Esc to cancel"
            )
            if self._on_delete is not None:
                hint_bits.append("Del to delete")
            yield Static("  ·  ".join(hint_bits), id="pick-hint")

    def action_escape(self) -> None:
        """Esc: start fresh (launch — nothing to cancel to) or cancel (in-chat)."""
        self.dismiss(NEW if self._esc_starts_new else None)

    def on_mount(self) -> None:
        self.query_one("#thread-list", OptionList).focus()

    def on_option_list_option_selected(self, event: OptionList.OptionSelected) -> None:
        self.dismiss(NEW if event.option.id == self._NEW else str(event.option.id))
```

- [ ] **Step 5: Run the tests to verify they pass**

Run: `python -m pytest tests/test_new_thread.py -v`
Expected: PASS (7 tests)

- [ ] **Step 6: Commit**

```bash
git add app/onboarding/flow.py app/tui/screens/pickers.py tests/test_new_thread.py
git commit -m "feat(pickers): NEW sentinel + esc_starts_new on ThreadPickerScreen

The '+ New thread' row and Esc both dismissed None, so an in-chat consumer
could not tell 'start fresh' from 'cancel'. Split the two: the row now
dismisses a NEW sentinel (mirroring BACK), and Esc's meaning moves to its own
esc_starts_new flag. Launch defaults reproduce today's behavior exactly."
```

---

### Task 2: Launch flow maps `NEW`

**Files:**
- Modify: `app/tui/app.py:331-337` (`_thread_done`)
- Test: `tests/test_onboarding_launch.py` (existing tests must still pass)

**Interfaces:**
- Consumes: `NEW` from `app/onboarding/flow.py`; `ThreadPickerScreen` from Task 1.
- Produces: nothing new — this task keeps the launch flow behaviorally identical.

`apply_thread_choice(state, None)` already means "+ New thread" (`app/onboarding/flow.py:121-125`). The picker now says `NEW` instead of `None`, so the launch consumer translates.

- [ ] **Step 1: Run the existing launch tests to confirm Task 1 broke them**

Run: `python -m pytest tests/test_onboarding_launch.py -v`
Expected: FAIL — `test_tui_ctrl_b_on_agent_picker_returns_to_thread_picker` presses `enter` on "+ New thread" and expects `AgentPickerScreen`; the picker now returns `NEW`, which `apply_thread_choice` treats as a thread id rather than "new".

- [ ] **Step 2: Map `NEW` → `None` in `_thread_done`**

In `app/tui/app.py`, the `Step.THREAD` branch. Add `NEW` to the existing import and translate:

```python
        elif step is Step.THREAD:
            from ziro.state.threads_index import threads_for
            from app.tui.screens.pickers import ThreadPickerScreen

            def _thread_done(tid: str | None) -> None:
                if tid == BACK:
                    self._flow_back()
                    return
                self._flow_history.append(dataclasses.replace(state))
                # The picker now spells "+ New thread" (and Esc, since this
                # screen keeps esc_starts_new=True) as NEW; apply_thread_choice's
                # contract is None-means-new. Translate at the boundary rather
                # than widening its signature — the launch flow is the only
                # consumer that conflates cancel with new.
                apply_thread_choice(state, None if tid == NEW else tid)
                self._advance_flow()
```

Add `NEW` to the `app.onboarding.flow` import at the top of the module (it already imports `BACK`, `Step`, `apply_thread_choice`, …). Locate that import and extend it:

```python
from app.onboarding.flow import BACK, NEW, Step, apply_flavour_choice, apply_thread_choice
```

> Match the existing import line's exact member list — add only `NEW` to it; do not rewrite the other names.

- [ ] **Step 3: Run the launch tests to verify they pass**

Run: `python -m pytest tests/test_onboarding_launch.py -v`
Expected: PASS — launch behavior identical (Esc and the row both still start a new thread).

- [ ] **Step 4: Commit**

```bash
git add app/tui/app.py
git commit -m "fix(tui): map the picker's NEW sentinel to apply_thread_choice(None)

Keeps the launch flow byte-identical after the ThreadPickerScreen contract
change: the row and Esc both still start a new thread."
```

---

### Task 3: Lift `_apply_new()` to a method

**Files:**
- Modify: `app/tui/app.py:1123-1141` (the `/thread new` branch)
- Test: `tests/test_tui.py` (existing `/thread new` coverage must still pass)

**Interfaces:**
- Consumes: `TurnRunner.new_thread()`, `_resync_plugin_mcp()`, `_refresh_plugin_sidebar()`, `_refresh_footer()`, `_refresh_usage()`.
- Produces: `async ZiroTUI._start_new_thread() -> None` — the single new-thread implementation Tasks 4 and 6 both call.

Pure refactor, no behavior change. This is the load-bearing step: left as a closure, `/new`, `Ctrl+N`, the picker row, and `/thread new` would each grow their own copy of a six-step ordered sequence and drift.

- [ ] **Step 1: Add the method**

In `app/tui/app.py`, add next to the other `_refresh_*` helpers (before `_defer_or_run`):

```python
    async def _start_new_thread(self) -> None:
        """Start a fresh thread on the same agent/model — the ONE implementation
        behind every entry point: ``/new``, ``Ctrl+N``, the in-chat picker's
        "+ New thread" row, and ``/thread new`` (which absorbed the retired
        ``/clear``).

        Order matters: mint the thread first so ``_resync_plugin_mcp`` and the
        sidebar reconcile against the NEW thread's active plugin set, then clear
        the transcript and reset the footer/meter so no stale state survives."""
        assert self.runner is not None
        self.runner.new_thread()
        await self.runner._resync_plugin_mcp()
        self._refresh_plugin_sidebar()
        log = self.query_one(TranscriptLog)
        log.clear()
        self._refresh_footer()
        await self._refresh_usage()  # fresh thread → reset tokens + hide meter
        log.write(f"[dim]Started a fresh thread: {self.runner.thread_id}[/dim]")
```

- [ ] **Step 2: Point the `/thread new` branch at it**

Replace the `if arg == "new":` block (`app/tui/app.py:1123-1141`) with:

```python
            if arg == "new":
                # Absorbs the retired /clear: start a fresh thread, same agent/model.
                if self._defer_or_run(
                    "[dim]new thread queued — starts when this turn finishes[/dim]",
                    "new thread", lambda: self._start_new_thread(),
                ):
                    return True
                await self._start_new_thread()
                return True
```

- [ ] **Step 3: Run the TUI tests to verify no regression**

Run: `python -m pytest tests/test_tui.py -v -k "thread"`
Expected: PASS — `/thread new` behaves exactly as before.

- [ ] **Step 4: Commit**

```bash
git add app/tui/app.py
git commit -m "refactor(tui): lift _apply_new closure to _start_new_thread()

One implementation for every new-thread entry point. Pure refactor — /thread
new is unchanged; /new, Ctrl+N and the picker row will call this next."
```

---

### Task 4: "+ New thread" row in the in-chat picker

**Files:**
- Modify: `app/tui/app.py:1172-1203` (`_picked_thread` + the `push_screen` call)
- Test: `tests/test_new_thread.py`

**Interfaces:**
- Consumes: `NEW` (Task 1), `ZiroTUI._start_new_thread()` (Task 3), `_defer_or_run`, `_switch`.
- Produces: `ZiroTUI.action_new_thread()` — the shared "start a fresh thread from a user gesture" entry point (defer-or-run + loader). Task 6 binds `Ctrl+N` and `/new` to this same method; do not re-implement its body there.

- [ ] **Step 1: Write the failing test**

Append to `tests/test_new_thread.py`:

```python
# --------------------------------------------------------------------------- #
# In-chat picker: the row exists and starts a fresh thread
# --------------------------------------------------------------------------- #


async def test_in_chat_picker_offers_new_row_and_starts_fresh(monkeypatch, tmp_path):
    """/thread (no arg) in-chat must offer '+ New thread' and mint a thread when
    it is chosen — the gap this feature closes (the row used to be suppressed)."""
    monkeypatch.setenv("ZIRO_WORKSPACE", str(tmp_path))
    from app.tui.app import ZiroTUI
    from tests.test_tui import _FakeRunner

    from ziro.state import threads_index as ti

    # _FakeRunner defaults: user_id="u1", thread_id="t1", flavour=None.
    ti.record_turn("u1_default_aaa", "u1", "default", "hi", flavour=None)

    app = ZiroTUI(_FakeRunner())
    async with app.run_test() as pilot:
        await pilot.pause()
        await app._handle_command("/thread")
        await pilot.pause()
        assert isinstance(app.screen, ThreadPickerScreen)
        await pilot.press("enter")   # "+ New thread"
        await pilot.pause()
        await pilot.pause()
        assert app.runner.new_thread_calls == 1


async def test_in_chat_picker_esc_keeps_current_thread(monkeypatch, tmp_path):
    """Esc must NOT mint a thread in-chat — the regression the esc_starts_new
    split exists to prevent."""
    monkeypatch.setenv("ZIRO_WORKSPACE", str(tmp_path))
    from app.tui.app import ZiroTUI
    from tests.test_tui import _FakeRunner

    from ziro.state import threads_index as ti

    ti.record_turn("u1_default_aaa", "u1", "default", "hi", flavour=None)

    app = ZiroTUI(_FakeRunner())
    async with app.run_test() as pilot:
        await pilot.pause()
        await app._handle_command("/thread")
        await pilot.pause()
        await pilot.press("escape")
        await pilot.pause()
        assert app.runner.new_thread_calls == 0
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `python -m pytest tests/test_new_thread.py -v -k in_chat`
Expected: FAIL — `assert 0 == 1`; the picker is constructed with `allow_new=False`, so Enter selects a real thread rather than "+ New thread".

- [ ] **Step 3: Add the shared `action_new_thread()` entry point**

In `app/tui/app.py`, next to `action_cycle_think`. This is the ONE place the
defer-or-run + loader sequence lives; Task 6 binds `Ctrl+N` and `/new` to it.

```python
    def action_new_thread(self) -> None:
        """Start a fresh thread on the same agent/model — the shared entry point
        for every user gesture that asks for one: the in-chat picker's
        "+ New thread" row, ``Ctrl+N``, and ``/new``.

        Defers to the next clean turn boundary when a turn is in flight — minting
        a thread mid-turn would swap the runner's live session state out from
        under it (same reason /thread new defers)."""
        if self.runner is None:  # F26: ignore engine-bound gestures while booting
            return
        if self._defer_or_run(
            "[dim]new thread queued — starts when this turn finishes[/dim]",
            "new thread", lambda: self._start_new_thread(),
        ):
            return
        # clear=False: _start_new_thread() clears the transcript itself.
        self._switch(self._start_new_thread(), "new thread", clear=False)
```

- [ ] **Step 4: Enable the row and route `NEW`**

In `app/tui/app.py`, update `_picked_thread` and the `push_screen` call:

```python
                def _picked_thread(tid: str | None) -> None:
                    # None = Esc/cancel; BACK = Ctrl+B — only the LAUNCH flow's
                    # controller can "go back a step"; in-chat it just closes.
                    # Without the BACK guard the raw-switch fallback below would
                    # resume a thread literally named "__back__".
                    if tid is None or tid == BACK:
                        return
                    if tid == NEW:
                        self.action_new_thread()
                        return
                    entry = dict(rows).get(tid, {})
                    agent = entry.get("agent")
                    notice = f"thread → {tid}"

                    async def _go() -> None:
                        assert self.runner is not None
                        if agent and agent != self.runner.profile.agent_id:
                            await self.runner.switch_agent(agent)
                        self.runner.switch_thread(tid)
                        await self.runner._resync_plugin_mcp()
                        self._refresh_plugin_sidebar()

                    if self._defer_or_run(
                        f"[dim]{notice} queued — applies when this turn finishes[/dim]",
                        notice,
                        lambda: self._switch_worker(_go(), notice, clear=True,
                                                     replay_history=True),
                    ):
                        return
                    self._switch(_go(), notice, clear=True, replay_history=True)

                self.push_screen(
                    ThreadPickerScreen(rows, allow_new=True, esc_starts_new=False,
                                       on_delete=_delete_thread_live),
                    _picked_thread,
                )
                return True
```

- [ ] **Step 5: Run the tests to verify they pass**

Run: `python -m pytest tests/test_new_thread.py -v`
Expected: PASS (9 tests)

- [ ] **Step 6: Commit**

```bash
git add app/tui/app.py tests/test_new_thread.py
git commit -m "feat(tui): offer '+ New thread' in the in-chat thread picker

The picker suppressed the row (allow_new=False) because the row and Esc were
indistinguishable, so enabling it would have made Esc discard your thread. With
the NEW sentinel that ambiguity is gone: the row starts fresh, Esc cancels."
```

---

### Task 5: `/new` command (registry + REPL)

**Files:**
- Modify: `app/commands/builtins.py:124-127` (`SAFE_WHILE_BUSY_COMMANDS`), `~247` (add `_new` near `_thread`), `~1080` (`register_builtins`)
- Test: `tests/test_commands.py`

**Interfaces:**
- Consumes: `_thread(session, arg, console)` — the existing handler; its `"new"` branch calls `session.clear_thread()`.
- Produces: `_new(session, arg, console) -> CommandResult`, registered as `Command("new", …)`.

- [ ] **Step 1: Write the failing tests**

Append to `tests/test_commands.py`:

```python
def test_new_command_starts_fresh_thread():
    # /new is the dedicated spelling of /thread new (2026-07-15 design).
    s = make_session()
    old = s.thread_id
    s.commands.get("new").handler(s, "", FakeConsole())
    assert s.thread_id != old
    assert s.config["configurable"]["thread_id"] == s.thread_id


def test_new_and_thread_new_are_equivalent():
    # Both spellings must run ONE implementation — no drift.
    a, b = make_session(), make_session()
    a.commands.get("new").handler(a, "", FakeConsole())
    b.commands.get("thread").handler(b, "new", FakeConsole())
    assert a.thread_id != "u1_researcher_abc123"
    assert b.thread_id != "u1_researcher_abc123"


def test_new_is_safe_while_busy():
    # /new mid-turn must DEFER like /thread new, not be dropped by the busy guard.
    from app.commands.builtins import is_safe_while_busy

    assert is_safe_while_busy("/new")


def test_new_registered_under_session_category():
    s = make_session()
    cmd = s.commands.get("new")
    assert cmd is not None
    assert cmd.category == "session"
    assert cmd.source == "builtin"
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `python -m pytest tests/test_commands.py -v -k "new"`
Expected: FAIL — `AttributeError: 'NoneType' object has no attribute 'handler'` (no `new` command registered).

- [ ] **Step 3: Add `"new"` to `SAFE_WHILE_BUSY_COMMANDS`**

In `app/commands/builtins.py`:

```python
SAFE_WHILE_BUSY_COMMANDS = frozenset({
    "mcp", "skills", "help", "h", "settings", "thread", "threads", "resume",
    "user", "voice", "agent", "model", "capability", "cap", "new",
})
```

> `/new` is not a popup, but it belongs here for the same reason `/thread` does: without it the busy guard silently DROPS `/new` mid-turn while `/thread new` defers — two spellings of one action behaving differently. The front-end defers the mutation via `_defer_or_run` (see the comment above this frozenset).

- [ ] **Step 4: Add the `_new` handler**

In `app/commands/builtins.py`, immediately after `_thread`:

```python
def _new(session: ChatSession, arg: str, console: Console) -> CommandResult:
    """/new — start a fresh thread on the same agent/model.

    The dedicated spelling of ``/thread new`` (which absorbed the retired
    ``/clear``). Delegates rather than duplicating, so the two can never drift.
    Takes no argument; anything trailing is ignored."""
    return _thread(session, "new", console)
```

- [ ] **Step 5: Register it**

In `register_builtins`, directly after the `thread` registration:

```python
    registry.register(
        Command("new", "Start a fresh thread (same agent/model).", _new,
                usage="/new", category="session")
    )
```

- [ ] **Step 6: Run the tests to verify they pass**

Run: `python -m pytest tests/test_commands.py -v -k "new"`
Expected: PASS (4 tests)

- [ ] **Step 7: Run the full command suite for regressions**

Run: `python -m pytest tests/test_commands.py -v`
Expected: PASS

- [ ] **Step 8: Commit**

```bash
git add app/commands/builtins.py tests/test_commands.py
git commit -m "feat(commands): add /new, the dedicated fresh-thread command

Delegates to /thread new so there is one implementation. Added to
SAFE_WHILE_BUSY_COMMANDS so it defers mid-turn instead of being dropped."
```

---

### Task 6: `/new` + `Ctrl+N` in the TUI

**Files:**
- Modify: `app/tui/app.py:94-126` (`BINDINGS`), `~1120` (`_handle_command`)
- Test: `tests/test_new_thread.py`

**Interfaces:**
- Consumes: `ZiroTUI.action_new_thread()` (Task 4) — already carries the runner-None guard, the defer-or-run, and the loader.
- Produces: nothing new.

Both additions here are one-liners that delegate to `action_new_thread()`. Do **not** re-implement its body — Task 4 owns that sequence.

The TUI must intercept `/new` in `_handle_command` **before** the registry fall-through (`app/tui/app.py:1516`). Falling through would call `_thread(runner, "new", …)` → `runner.clear_thread()`, which `TurnRunner` does not have (it has `new_thread()`) — the try/except would swallow it as `"/new failed: 'TurnRunner' object has no attribute 'clear_thread'"`. This mirrors why `thread` is intercepted at line 1120.

- [ ] **Step 1: Write the failing tests**

Append to `tests/test_new_thread.py`:

```python
# --------------------------------------------------------------------------- #
# /new + Ctrl+N in the TUI
# --------------------------------------------------------------------------- #


async def test_slash_new_starts_fresh_thread():
    from app.tui.app import ZiroTUI
    from tests.test_tui import _FakeRunner

    app = ZiroTUI(_FakeRunner())
    async with app.run_test() as pilot:
        await pilot.pause()
        handled = await app._handle_command("/new")
        await pilot.pause()
        assert handled is True
        assert app.runner.new_thread_calls == 1


async def test_ctrl_n_starts_fresh_thread():
    from app.tui.app import ZiroTUI
    from tests.test_tui import _FakeRunner

    app = ZiroTUI(_FakeRunner())
    async with app.run_test() as pilot:
        await pilot.pause()
        await pilot.press("ctrl+n")
        await pilot.pause()
        await pilot.pause()
        assert app.runner.new_thread_calls == 1


async def test_ctrl_n_inert_while_engine_booting():
    """F26: engine-bound keys must no-op before the runner is attached
    (_launch_tui constructs ZiroTUI(runner=None) and attaches later)."""
    from app.tui.app import ZiroTUI

    app = ZiroTUI(None)
    async with app.run_test() as pilot:
        await pilot.pause()
        await pilot.press("ctrl+n")   # must not raise
        await pilot.pause()
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `python -m pytest tests/test_new_thread.py -v -k "slash_new or ctrl_n"`
Expected: FAIL — `/new` reports "Unknown command" (`new_thread_calls == 0`); `ctrl+n` is unbound.

- [ ] **Step 3: Add the `Ctrl+N` binding**

In `app/tui/app.py`'s `BINDINGS`, after the `ctrl+o` line:

```python
        Binding("ctrl+o", "open_mcp", "MCP panel", show=False),
        # Fresh thread (also via /new, the picker's "+ New thread" row, and
        # /thread new). Deliberately NOT priority: ctrl+n is unbound on
        # TextArea/Input/OptionList (verified), so nothing swallows it, and a
        # non-priority app binding is excluded from a pushed ModalScreen's
        # binding chain — which is what we want here (Ctrl+N must not mint a
        # thread out from under an open approval modal). Contrast ctrl+s/ctrl+c
        # above, which are priority precisely BECAUSE they must reach the App
        # from a modal.
        Binding("ctrl+n", "new_thread", "New thread", show=False),
```

The binding resolves to `action_new_thread()`, added in Task 4. Nothing else to write for `Ctrl+N`.

- [ ] **Step 4: Intercept `/new` in `_handle_command`**

In `app/tui/app.py`, immediately before the `if name in ("thread", "threads", "resume"):` branch:

```python
        if name == "new":
            self.action_new_thread()
            return True
```

- [ ] **Step 5: Run the tests to verify they pass**

Run: `python -m pytest tests/test_new_thread.py -v`
Expected: PASS (12 tests)

- [ ] **Step 6: Commit**

```bash
git add app/tui/app.py tests/test_new_thread.py
git commit -m "feat(tui): /new command + Ctrl+N binding for a fresh thread

Both route through _start_new_thread(), deferring mid-turn like /thread new.
/new is intercepted before the registry fall-through, which would otherwise
call clear_thread() (a ChatSession method TurnRunner does not have)."
```

---

### Task 7: `TurnRunner` bash-session cleanup

**Files:**
- Modify: `packages/ziro-core/src/ziro/runtime/runner.py:597-665` (`switch_thread`, `new_thread`, `delete_thread`)
- Modify: `app/commands/session.py:475-485` (`delete_thread`)
- Test: `tests/test_new_thread.py`

**Interfaces:**
- Consumes: `close_bash_session(thread_id)` from `ziro.tools.shell`.
- Produces: `TurnRunner._close_bash_session() -> None`.

**Why this is here:** `ChatSession` closes a thread's persistent bash session on leave (`switch_thread`, `clear_thread`, `rebuild_for_user`); `TurnRunner` — which powers the TUI *and* headless — never does. This feature takes the TUI from one thread-leaving entry point to four, so it makes the gap easy to hit.

**What it is NOT:** not cross-thread contamination — `_SESSIONS` is keyed by `thread_id`, so a new thread always gets a clean bash. The real costs are (1) an orphaned `bash -li` per abandoned thread, alive for the process lifetime, and (2) the frontends disagreeing on resume (REPL: fresh bash per visit; TUI: stale session reused). Unreachable in a default install — `session: persistent` is opt-in, `oneshot` is the `ShellConfig` default, and no shipped agent sets `session:`.

Only **two** explicit calls are needed. `switch_user()`, `rebuild_for_user()`, and `delete_thread()`'s current-thread path all funnel through `new_thread()`.

- [ ] **Step 1: Write the failing tests**

Append to `tests/test_new_thread.py`:

```python
# --------------------------------------------------------------------------- #
# TurnRunner bash-session cleanup (leaving a thread closes its bash session)
# --------------------------------------------------------------------------- #


def _closes(monkeypatch) -> list[str]:
    """Record close_bash_session(thread_id) calls."""
    closed: list[str] = []
    monkeypatch.setattr("ziro.tools.shell.close_bash_session", closed.append)
    return closed


def test_new_thread_closes_outgoing_bash_session(monkeypatch):
    from tests.test_runner_coupling import _runner

    closed = _closes(monkeypatch)
    r = _runner(monkeypatch)
    outgoing = r.thread_id
    r.new_thread()
    assert closed == [outgoing]
    assert r.thread_id != outgoing


def test_switch_thread_closes_outgoing_bash_session(monkeypatch):
    from tests.test_runner_coupling import _runner

    closed = _closes(monkeypatch)
    r = _runner(monkeypatch)
    outgoing = r.thread_id
    r.switch_thread("u_default_bbbb2222")
    assert closed == [outgoing]


def test_switch_user_closes_via_new_thread(monkeypatch):
    """Transitive coverage: switch_user/rebuild_for_user funnel through
    new_thread, so they need no explicit call of their own."""
    from tests.test_runner_coupling import _runner

    monkeypatch.setattr("ziro.state.users.touch_user", lambda uid: None)
    closed = _closes(monkeypatch)
    r = _runner(monkeypatch)
    outgoing = r.thread_id
    r.switch_user("u2")
    assert closed == [outgoing]


async def test_delete_thread_closes_the_deleted_threads_session(monkeypatch):
    """Deleting a NON-current thread must still kill its bash session — the
    thread is permanently gone, so nothing will ever reclaim it."""
    from tests.test_runner_coupling import _runner

    async def _fake_del(tid, checkpointer=None):
        return True

    monkeypatch.setattr("ziro.memory.checkpointer.delete_thread", _fake_del)
    closed = _closes(monkeypatch)
    r = _runner(monkeypatch)
    await r.delete_thread("u_default_OTHER")
    assert "u_default_OTHER" in closed
```

> `_runner` is `tests/test_runner_coupling.py`'s existing factory (line 21) — it builds a real `TurnRunner` cheaply against a stub `_Profile`. Cross-test-module imports are an established pattern here (`tests/test_tui_reactive.py:8`, `tests/test_instant_tui.py:104`).

- [ ] **Step 2: Run the tests to verify they fail**

Run: `python -m pytest tests/test_new_thread.py -v -k "bash or closes"`
Expected: FAIL — `assert [] == ['u_default_aaaa1111']`; `TurnRunner` never calls `close_bash_session`.

- [ ] **Step 3: Add the helper to `TurnRunner`**

In `packages/ziro-core/src/ziro/runtime/runner.py`, next to `new_thread`:

```python
    def _close_bash_session(self) -> None:
        """F27: tear down any persistent bash session bound to the CURRENT thread
        before we leave it. Mirrors ``ChatSession._close_bash_session`` — without
        it the TUI/headless path leaks one ``bash -li`` per abandoned thread for
        the life of the process, and resuming a thread reuses its stale session
        while the REPL hands back a fresh one. No-op unless shell ran in
        ``session: persistent`` mode."""
        from ziro.tools.shell import close_bash_session

        close_bash_session(self.thread_id)
```

- [ ] **Step 4: Call it from the two thread-leaving sites**

`new_thread` — close BEFORE reassigning `self.thread_id`:

```python
    def new_thread(self) -> None:
        """/new · /thread new: start a fresh thread on the same agent/model."""
        import uuid as _uuid

        self._close_bash_session()  # must precede the reassign — it reads thread_id
        self.thread_id = f"{self.user_id}_{self.profile.agent_id}_{_uuid.uuid4().hex[:8]}"
        self._config = self._build_config()
```

`switch_thread` — same, before line 605's reassign:

```python
        prev = (self.active_provider, self.active_model)
        self._close_bash_session()  # must precede the reassign — it reads thread_id
        self.thread_id = thread_id
```

- [ ] **Step 5: Close the deleted thread's session in both frontends**

`TurnRunner.delete_thread`:

```python
    async def delete_thread(self, thread_id: str) -> bool:
        """TUI /threads (Del key) · the launch picker's live equivalent:
        permanently delete a thread's index entry + checkpointed conversation
        (never memory), via the live checkpointer. If it was the CURRENT
        thread, mint a fresh one — the session can't keep pointing at a purged
        thread."""
        from ziro.memory.checkpointer import delete_thread as _del
        from ziro.tools.shell import close_bash_session

        ok = await _del(thread_id, checkpointer=self._checkpointer)
        # The thread is gone for good, so nothing will ever reclaim its bash
        # session. new_thread() below only covers the CURRENT-thread case.
        close_bash_session(thread_id)
        if thread_id == self.thread_id:
            self.new_thread()
        return ok
```

`ChatSession.delete_thread` (`app/commands/session.py`) — same gap, same fix:

```python
    async def delete_thread(self, thread_id: str) -> bool:
        """/threads (Del) · REPL ``/thread delete <n|id>``: permanently delete a
        thread's index entry + checkpointed conversation (never memory), via the
        live checkpointer. If it was the CURRENT thread, follow with the fresh-
        thread path — the session can't keep pointing at a purged thread."""
        from ziro.memory.checkpointer import delete_thread as _del
        from ziro.tools.shell import close_bash_session

        ok = await _del(thread_id, checkpointer=self.checkpointer)
        # The thread is gone for good; clear_thread() below only covers the
        # CURRENT-thread case.
        close_bash_session(thread_id)
        if thread_id == self.thread_id:
            self.clear_thread()
        return ok
```

- [ ] **Step 6: Run the tests to verify they pass**

Run: `python -m pytest tests/test_new_thread.py -v -k "bash or closes"`
Expected: PASS (4 tests)

- [ ] **Step 7: Run the shell + session suites for regressions**

Run: `python -m pytest tests/test_shell.py tests/test_commands.py tests/test_session_coupling.py tests/test_runner_coupling.py -v`
Expected: PASS

- [ ] **Step 8: Commit**

```bash
git add packages/ziro-core/src/ziro/runtime/runner.py app/commands/session.py tests/test_new_thread.py
git commit -m "fix(runner): close a thread's persistent bash session on leave

ChatSession did this at all three thread-leaving sites; TurnRunner (TUI +
headless) did it nowhere, leaking one bash -li per abandoned thread and
disagreeing with the REPL on resume semantics. Two explicit calls cover it —
switch_user/rebuild_for_user/delete_thread funnel through new_thread.

Also close the DELETED thread's session in both frontends: a purged thread is
gone for good, so nothing would ever reclaim it."
```

---

### Task 8: Empty-threads hint, docs, snapshots

**Files:**
- Modify: `app/tui/app.py:1147-1149` (empty-rows message)
- Modify: `CLAUDE.md` (the F28 in-chat commands paragraph)
- Modify: `README.md` (command table, if it lists `/thread`)
- Test: `tests/test_new_thread.py`, `tests/test_tui_snapshots.py`

**Interfaces:**
- Consumes: everything from Tasks 1-7.
- Produces: nothing new.

- [ ] **Step 1: Write the failing test**

Append to `tests/test_new_thread.py`:

```python
async def test_empty_thread_list_points_at_slash_new(monkeypatch, tmp_path):
    """With no indexed threads, /thread must not be a dead end — it points at
    /new rather than opening a one-row picker."""
    monkeypatch.setenv("ZIRO_WORKSPACE", str(tmp_path))
    from app.tui.app import ZiroTUI
    from tests.test_tui import _FakeRunner, _transcript_text

    # No record_turn call → this user has no indexed threads.
    app = ZiroTUI(_FakeRunner())
    async with app.run_test() as pilot:
        await pilot.pause()
        await app._handle_command("/thread")
        await pilot.pause()
        # No picker pushed — just a hint naming /new.
        assert not isinstance(app.screen, ThreadPickerScreen)
        assert "/new" in _transcript_text(app)
```

- [ ] **Step 2: Run the test to verify it fails**

Run: `python -m pytest tests/test_new_thread.py -v -k empty_thread`
Expected: FAIL — the message reads "No indexed threads yet for this user." with no `/new`.

- [ ] **Step 3: Update the message**

In `app/tui/app.py`:

```python
                rows = threads_for(self.runner.user_id, self.runner.flavour)
                if not rows:
                    # Not a dead end, and not a one-row picker either: a menu whose
                    # only entry is "+ New thread" is a menu with one item.
                    log.write("[dim]No indexed threads yet — /new starts one.[/dim]")
                    return True
```

- [ ] **Step 4: Run the test to verify it passes**

Run: `python -m pytest tests/test_new_thread.py -v -k empty_thread`
Expected: PASS

- [ ] **Step 5: Update `CLAUDE.md`**

In the **First-Run Onboarding & Session Pickers (F28)** section, find the `**In-chat commands**` bullet and its `/thread [n|id|new]` sentence. Update it to record the new surface:

```markdown
  `/thread [n|id|new]` (aliases `threads`, `resume`) lists this user's
  threads, resumes by index or id, or starts fresh with `new` (absorbs the old
  `/clear`); indexed resume rebuilds the agent first if the thread belongs to
  a different one. The in-chat picker offers a **"+ New thread"** row (the
  launch picker always did); Esc there cancels rather than starting one —
  `ThreadPickerScreen`'s `allow_new` (show the row) and `esc_starts_new` (what
  Esc means) are separate flags because the two contexts genuinely disagree.
  **`/new`** (Ctrl+N in the TUI) is the dedicated spelling of `/thread new`;
  every entry point funnels through `ZiroTUI._start_new_thread()`.
```

- [ ] **Step 6: Update `README.md` if it lists thread commands**

Run: `grep -n "thread new\|/thread" README.md`
If a command table lists `/thread`, add a `/new` row beside it matching the table's existing column shape. If there is no such table, skip — do not invent one.

- [ ] **Step 7: Regenerate the TUI snapshot baselines**

The in-chat picker gained a row, so any snapshot covering it has shifted.

Run: `python -m pytest tests/test_tui_snapshots.py --snapshot-update`
Then: `git diff tests/__snapshots__/` — **read the diff**. Expect only the added "+ New thread" row and the changed hint text. Any other visual change means something in Tasks 1-6 was wrong; stop and investigate rather than accepting the new baseline.

- [ ] **Step 8: Run the full suite**

Run: `python -m pytest tests/ -q`
Expected: PASS. Known-flaky, unrelated to this work (see the project's memory notes): `launch_sync` env-fail mutating `launch.json`, a `pageup` Pilot flake, and `test_config` needing a real `OPENROUTER_API_KEY`. Any *other* failure is yours.

- [ ] **Step 9: Type check**

Run: `mypy .`
Expected: no new errors.

- [ ] **Step 10: Commit**

```bash
git add app/tui/app.py CLAUDE.md README.md tests/test_new_thread.py tests/__snapshots__/
git commit -m "docs+polish: point empty /thread at /new; document the new surface

Regenerates TUI snapshot baselines for the picker's added row."
```

---

## Verification

After Task 8, drive the real app to confirm the feature works end-to-end (not just green tests):

```bash
python -m app.tui.demo    # torch-free scripted TUI — confirms the shell renders
```

Then, in a real session (`ziro`, or `python -m app.main --user <id>`):

1. Type `/new` → transcript clears, footer shows a new thread id.
2. Press `Ctrl+N` → same.
3. Type `/thread` → the picker shows "+ New thread" at the top; Enter on it starts fresh.
4. Type `/thread` again → press Esc → **the current thread survives** (this is the regression the `esc_starts_new` split prevents).
5. `/help` → `/new` appears under **session**.
6. Start a turn, and mid-turn type `/new` → it queues and applies at the turn boundary.
