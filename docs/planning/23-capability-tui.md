# Capability TUI Panel + Commands Plan

> **⚠ Replan 2026-07-03 — rescoped.** Full audit:
> [`../superpowers/specs/2026-07-03-pending-features-replan-design.md`](../superpowers/specs/2026-07-03-pending-features-replan-design.md)
> (crevice C10). Corrections that override this document:
> 1. **Footer flavour indicator goes through the reactive store**, not direct
>    `set_session` calls. Five coordinated edits: `messages.py`
>    (`SessionSwitched.flavour`), `store.py` (reactive field), `app.py`
>    (`on_session_switched` fold), `widgets.py` (`_bind_store` watch), then the
>    `set_session(flavour=)` param. `set_session` already has an `effort`
>    param this plan's quoted signature misses (`widgets.py:505`).
> 2. **Panel stays modal-local** (matches `mcp_panel.py` — `self._busy`,
>    direct table repaint; modals are exempt from the store rule). But the
>    capability manager is SYNC → actions run via `asyncio.to_thread(...)`;
>    drop the copied async `submit` seam (dead).
> 3. **`/flavour` belongs to F22** — this plan's `_flavour` handler and its
>    `apply_flavour`/`all_flavours` names are dropped; read
>    `session.active_flavour` only (API: `use_flavour`/`list_flavours`).
> 4. **`runner.capabilities` / `runner.active_flavour` don't exist** — F20/F21
>    wiring defines them; this plan consumes, never defines.
> 5. Facts: F17's binding is **Ctrl+O** (not Ctrl+M); Ctrl+B remains free.
>    `chat_once` needs the dedicated pre-branch for headless
>    `/capability` (commands registered without it fall through to a model
>    turn — register `interactive_only` consistently or add the branch).

> Plan **23** · Track **H** · **Wave 7** · Hard deps: **F21**, **F20**, **F12**, **F14** · Size: **M**
> Design spec (authoritative):
> [`../superpowers/specs/2026-06-26-sdk-capability-plane-flavours-design.md`](../superpowers/specs/2026-06-26-sdk-capability-plane-flavours-design.md)
> — §7 (CLI/TUI surface), §5.3 (`CapabilityManager` API this plan drives), §8–§11.
> **Mirrors plan [`17-mcp-control-panel.md`](17-mcp-control-panel.md) exactly** — a TUI
> `ModalScreen` panel over a manager, with add/remove actions run in Textual
> *workers*. F23 is to the `CapabilityManager` (F21) what F17 is to the `McpManager`
> (F18): pure front-end over a finished backbone.
> Hard dep [`21-capability-registry.md`] ships the `CapabilityManager`
> (`app/capabilities/manager.py`) — this plan **consumes** that API verbatim; it does
> not redesign it. Soft (rendered, never blocking): F12 TUI shipped
> ([`12-cli-revamp.md`](12-cli-revamp.md) — the panel is a new `ModalScreen` mirroring
> [`app/tui/modals.py`](../../app/tui/modals.py) `ApprovalModal`, opened from
> `ZiroTUI`), F14 Commands shipped ([`14-command-system.md`](14-command-system.md)
> — `/capability` + `/flavour` register into the same `CommandRegistry` both surfaces
> share), F20 SDK ([`20-sdk-facade.md`] — gives the session a reachable manager handle).
> Roadmap card: [`../../ROADMAP.md`](../../ROADMAP.md) **F23** (Track H, Wave 7).

## Context

After **F21** ships, Ziro has a *live* capability manager
([`app/capabilities/manager.py`](../../app/capabilities/manager.py), spec §5.3) but
**no way for a human to see or drive it from the terminal**. The backbone holds a
`CapabilityRegistry` (the four built-ins: `voice-local`, `guardrails-local`, `shell`,
`webfetch`) and exposes:

- `status(id: str | None = None) -> dict[str, CapabilityState]` — a synchronous
  snapshot (deps/models/enabled/ready per capability).
- `add(id, *, mode="auto"|"guided") -> AddResult` — pip-install the extra (auto, when
  the env allows), download model artifacts, flip the policy YAML, hot-load.
- `remove(id, *, purge_models=False, uninstall=False) -> RemoveResult`.

`add`/`remove` are **potentially long** (pip + HuggingFace download) and the spec
gates them behind a per-session lock (§5.3 `with self._lock:`, §9 "Concurrency"). The
control surface today is: edit `voice_policy.yaml` / `shell_policy.yaml` / … and
restart, or pass a pip extra at install. Neither is an "add this capability **now**"
gesture — which is exactly the goal item the spec calls out (§1.3, §7.2: "add a
capability later via a command or **a button click**").

Two existing facts make this front-end small (identical to F17's enabling facts):

**1. The TUI already has the exact modal + worker idiom this panel needs.**
[`app/tui/app.py`](../../app/tui/app.py) drives every long action through a Textual
worker and surfaces HITL via a `ModalScreen`:

```python
# app/tui/app.py:481-484 — long work never blocks the UI thread
def _start_turn(self, human: Any) -> None:
    self._busy = True
    self.query_one(WorkingIndicator).start()
    self.run_worker(self._drive(human), exclusive=True)

# app/tui/app.py:438-462 — a session switch runs in a worker, with the loader
def _switch(self, coro: Any, notice: str, *, clear: bool) -> None:
    ...
    self.run_worker(run(), exclusive=True)

# app/tui/app.py:522-524 — the interrupt renderer pushes a modal and awaits a choice
async def _approve(self, req: InterruptRequest) -> InterruptResponse:
    return await self.push_screen_wait(ApprovalModal(req))
```

The capability panel reuses both: it *is* a `ModalScreen` like
[`ApprovalModal`](../../app/tui/modals.py) (which composes `Static`/`Button`/`Input`
in a `Vertical(id="modal")` and dismisses `on_button_pressed`), and its add/remove
actions run in `@work` workers exactly like `_drive` / `_switch`, never on the UI
thread.

**2. The command surface already exists and is shared.** F14 built a single
[`CommandRegistry`](../../app/commands/registry.py) that both the REPL
([`app/main.py`] via `register_builtins`) and the TUI
([`app/tui/app.py:67-68`](../../app/tui/app.py)) construct from the same
[`register_builtins`](../../app/commands/builtins.py). Adding `/capability` + `/flavour`
is two `registry.register(Command(...))` calls plus a TUI dispatch arm in
[`_handle_command`](../../app/tui/app.py) (the proven F11/F13/voice/theme plug-in
path) and a recognition arm in [`chat_once.run`](../../app/cli/chat_once.py).

### The enabling observation

**F23 is pure front-end over a finished backbone.** Everything stateful — env
detection, pip subprocess, model download, policy round-trip, hot-load, the per-session
lock — lives in `CapabilityManager` (F21). This plan adds *zero* graph topology,
*zero* `AgentState` fields, *zero* capability logic. It (a) makes the manager reachable
from both front-ends, (b) renders `status()` as a panel/table, (c) maps two buttons to
`manager.add` / `manager.remove` (run in workers), and (d) renders the **guided**
branch of `AddResult` (locked/frozen env) as a sub-modal with the exact command + a
re-check button. The discipline mirrors F12/F17: the TUI is a thin viewer + button
surface over a core it does not own.

### How it relates to existing work

- **F21 (hard dep).** This plan calls **only** the F21 public API (restated under *Key
  abstractions*). It never imports `app/capabilities/builtins.py`, never runs pip,
  never downloads a model, never writes a policy YAML — F21 owns all of that. If F21 is
  not yet merged, F23 cannot ship; the panel has nothing to drive.
- **F20 SDK (hard dep).** F20 makes the session SDK-backed and is where the manager
  handle is constructed beside the registry/graph and exposed on the session/runner
  (spec §5.5 `CapabilityContext`, §4.2 "the CLI re-points to construct via the SDK").
  F23 only *reads* `session.capabilities` / `runner.capabilities`.
- **F12 TUI (soft).** The panel is a new `ModalScreen` opened by a keybinding + action
  on [`ZiroTUI`](../../app/tui/app.py), styled by adding tokens to
  [`app/tui/styles.tcss`](../../app/tui/styles.tcss). No change to the turn loop.
- **F14 Commands (soft).** `/capability` + `/flavour` are registered `Command`s; the
  REPL handler prints a table, the TUI handler opens the panel (or prints). Both reach
  the manager via the session/app, never via a second code path.
- **No graph change.** The manager sits upstream of `build_graph`; the panel sits
  upstream of that. Nothing in [`app/graph/`](../../app/graph/) is touched, no
  `AgentState` field is added.

## Key abstractions

### The F21 `CapabilityManager` contract (consumed, not designed here)

This plan locks against the API F21 documents (spec §5.3). **Do not re-specify it** —
the restatement below is the integration contract only.

```python
# app/capabilities/manager.py  (F21 — owned there)
def status(self, id: str | None = None) -> dict[str, CapabilityState]   # sync snapshot
def add(self, id: str, *, mode: Literal["auto","guided"] = "auto") -> AddResult
def remove(self, id: str, *, purge_models: bool = False,
           uninstall: bool = False) -> RemoveResult
```

`CapabilityState` (frozen dataclass, `app/capabilities/models.py`, spec §5.1):

| field | type | meaning |
|---|---|---|
| `deps_present` | `bool` | every `probe_imports` module importable |
| `models_present` | `bool` | every `model_artifacts` dest present (checksum-matched) |
| `enabled` | `bool` | the capability's `policy_targets` flag currently on |
| `requires_restart` | `bool` | hot-load impossible; needs a fresh process |
| `ready` (property) | `bool` | `deps_present and models_present and enabled` |

`Capability` (frozen dataclass, spec §5.1) supplies the per-row metadata the panel
labels with: `id`, `summary`, `extras: tuple[str, ...]`, `requires_restart`.
The panel reaches it via `manager.registry.get(id)` (the `CapabilityRegistry` is held
on the manager, spec §5.2/§5.3 `self.registry`).

`AddResult` (spec §5.3, returned by `add`): carries the **final** `CapabilityState`,
the ordered `steps: list[Step]`, and the detected `env: InstallEnv`. The fields F23
renders:

| field | type | panel use |
|---|---|---|
| `cap_id` | `str` | which row to refresh |
| `state` | `CapabilityState` | repaint the row's deps/models/enabled/ready |
| `steps` | `list[Step]` | each `Step` is `pip` / `download` / `policy` / `hotload` / **`guided`**; a `Step.guided(command)` carries the exact shell command to surface |
| `env` | `InstallEnv` | `env.can_pip` is False ⇒ the add went **guided** (frozen/locked/offline) |

**Behavioural guarantees F23 relies on (spec §5.3, §9):**

- `add`/`remove` **never silently fail** — a pip failure raises a typed
  `CapabilityInstallError`; a guided fallback returns an `AddResult` whose `steps`
  include a `Step.guided(...)` and whose `state.deps_present` is still False ("deps
  pending"). The panel keeps a `try/except` only so the UI never wedges.
- The manager **flips the policy + re-registers the tool/backend itself** through the
  existing bootstrap seam (`on_enable` → `build_local_registry`'s conditional path,
  spec §5.4). The panel does **not** touch the `ToolRegistry`, does **not** rebuild the
  graph. A `webfetch`/`shell` enable makes the tool reappear in `search_tools`
  automatically.
- `add` is **idempotent + re-detecting**: calling it again after the user has run a
  printed guided command auto-completes (spec §5.3 "the next `status`/`add`
  re-detects"). So the guided modal's "re-check" button is just a second `add` (or a
  `status`) in a worker.

### `CapabilitiesProvider` — the handle both front-ends read

F23's only structural addition is making the manager **reachable**. F20/F21 already
build a `CapabilityManager` at startup beside the registry/graph (spec §5.5
`CapabilityContext` carries the live `ToolRegistry` + a rebuild callback; the SDK owns
its construction). F23 depends on that handle and threads it to the UI:

- **REPL:** the manager hangs off [`ChatSession`](../../app/commands/session.py) as
  `session.capabilities` (a field set by F20/F21 when the SDK builds the session, the
  same way `voice_session` is set today, [`session.py:69`](../../app/commands/session.py)).
  The `/capability` + `/flavour` handlers read `session.capabilities`.
- **TUI:** the manager hangs off [`TurnRunner`](../../app/cli/runner.py) as
  `runner.capabilities`. `ZiroTUI` reaches it via `self.runner.capabilities`.

`status()`/`add()`/`remove()` are **synchronous** in the spec (§5.3 — they are not
`async def`); the per-session lock is `threading`-style, not an `asyncio.Lock`. So,
unlike F17 (whose manager methods were async coroutines marshalled across the graph
loop), F23's worker calls a **blocking** method and must run it off the UI thread with
`asyncio.to_thread` inside the worker — the same posture the TUI already uses for
blocking STT (`await asyncio.to_thread(self._voice_session.transcribe, audio)`,
[`app/tui/app.py:422`](../../app/tui/app.py)).

> If F20/F21's final wiring names the attribute differently (e.g.
> `session.cap_manager`), F23 adapts the two reads; the contract is "a single
> `CapabilityManager` per session, reachable from the front-end object". This plan
> assumes `capabilities`.

### Footer active-flavour display

[`StatusFooter`](../../app/tui/widgets.py) renders `agent · thread · model` via
`set_session(agent, thread, model)`. F22 adds an *active flavour* to the session; F23
extends `StatusFooter.set_session` with an optional `flavour: str | None = None` so the
footer reads `agent · thread · model · flavour` when one is active. The active flavour
is read off the runner (`getattr(self.runner, "active_flavour", None)`, set by F22);
absent ⇒ the footer is byte-identical to today.

## Architecture

No graph topology change, no `AgentState` change. The panel is a leaf on the F12 UI
tree; the commands are leaves on the F14 registry.

```
            CapabilityManager  (F21 — built at startup beside registry/graph by the SDK)
                 │  status() / add(id, mode) / remove(id)   ← all SYNCHRONOUS (per-session lock)
   ┌──────────────┴──────────────────────────────────────────────────────────┐
   │  reachable as runner.capabilities (TUI)  /  session.capabilities (REPL)  │
   └───────────┬──────────────────────────────────────────────┬──────────────┘
               │ TUI                                            │ REPL / chat_once
               ▼                                                ▼
  /capability ─► ZiroTUI.action_open_capabilities()   /capability ─► _capability() handler
                 push_screen(CapabilityPanel(manager))                    prints status() table
                       │                                                  (chat_once add = AUTO mode,
                       ▼                                                   prints AddResult JSON)
   ┌───────────────────────────────────────────────────────────────────────────┐
   │  app/tui/capability_panel.py :: CapabilityPanel(ModalScreen)                │
   │   compose: DataTable(id|deps|models|enabled|ready) + [Add][Remove][Refresh] │
   │   row select → Add/Remove buttons act on the selected capability            │
   │        │ button press / key                                                 │
   │        ▼                                                                     │
   │   self._busy.add(id); spinner;  @work  _run_action(verb, id)  ← WORKER       │
   │        │                                                                     │
   │        ├─ result = await asyncio.to_thread(manager.add, id, mode="auto")     │
   │        ├─ re-detect: repaint THAT row from result.state (or manager.status())│
   │        └─ if not result.env.can_pip  (guided)  ─────────┐                    │
   │                                                          ▼                    │
   │                                       push_screen(GuidedInstallModal(steps))  │
   │                                         shows exact pip command + [Re-check]   │
   │                                         [Re-check] → worker re-runs add/status │
   └───────────────────────────────────────────────────────────────────────────┘
               │ tool/backend re-registered by the manager (F21) → search_tools current
               ▼
   ToolRegistry (shared)  ── unchanged by the panel; graph sees it live
   StatusFooter  ── shows active flavour (set_session(flavour=…))
```

Cross-loop note (TUI only): the F12 launcher (`app/main.py` `_launch_tui`) runs the
**graph session on a dedicated background event loop** while Textual owns the main loop
([`app/tui/app.py:60-64`](../../app/tui/app.py)). But `manager.add`/`remove` are
*synchronous* blocking calls, not graph coroutines, and they mutate the shared
`ToolRegistry` directly (no graph-loop affinity for the call itself). So the panel does
**not** marshal them through `app._submit` (the graph-loop hop F17 needed for its async
manager). It runs them inside a `@work` worker via `asyncio.to_thread`, keeping the UI
loop free — the same blocking-call posture the TUI uses for STT. (If F21 makes any
method `async`, the panel swaps that one call to `await self._submit(...)`; the
`Submit` seam is passed in for exactly that forward-compat, mirroring F17.)

## File-level changes

```
app/tui/capability_panel.py  # NEW — CapabilityPanel(ModalScreen): capability table + worker Add/Remove
                             #        + GuidedInstallModal(ModalScreen) for the locked/frozen env path
app/tui/app.py               # CHANGED — Ctrl+B binding + action_open_capabilities; /capability + /flavour
                             #            arms in _handle_command; pass self._submit to the panel
app/tui/widgets.py           # CHANGED — StatusFooter.set_session gains optional flavour=; _refresh_footer reads it
app/tui/styles.tcss          # CHANGED — #cap-panel / #cap-table / #cap-detail / #cap-actions / #cap-guided (theme tokens)
app/commands/builtins.py     # CHANGED — register /capability + /flavour; REPL handlers over session.capabilities
app/cli/chat_once.py         # CHANGED — recognize /capability + /flavour (non-interactive: add = auto mode, print AddResult)
tests/test_capability_panel.py  # NEW — panel render + worker Add row refresh + guided modal + REPL/chat_once recognition
```

> `session.capabilities` / `runner.capabilities` are **added by F20/F21** (their
> Integration points / `CapabilityContext` wiring). F23 ships only if those handles
> exist; if a stateless path (tests, scenarios) leaves it unset, F23 guards with
> `getattr(..., None)` and shows "Capability manager unavailable".

### `app/tui/capability_panel.py` (new) — the panel `ModalScreen`

Mirrors [`ApprovalModal`](../../app/tui/modals.py) (a `ModalScreen` that composes its
widgets in a `Vertical`, runs actions, dismisses on close) and the F17 `McpPanel`
worker pattern. Colors come from the active palette
([`app/tui/theme.py`](../../app/tui/theme.py) `active()`), exactly like
[`widgets.py`](../../app/tui/widgets.py).

```python
"""The Capability Control Panel for the Ziro TUI (F23).

A :class:`textual.screen.ModalScreen` that renders the live capability plane from
:meth:`CapabilityManager.status` (F21) and maps Add / Remove buttons to the
manager's :meth:`add` / :meth:`remove`. Every mutating call runs in a Textual
worker (never on the UI thread); because the manager methods are SYNCHRONOUS and
may block on pip/download, the worker runs them via ``asyncio.to_thread``. On a
locked/frozen env (``AddResult.env.can_pip`` is False) the panel pushes a guided
install modal showing the exact command + a re-check button. The panel NEVER
touches the ToolRegistry — the manager re-registers tools/backends itself, so an
``add`` makes the tool reappear in ``search_tools``.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Awaitable, Callable

import asyncio

from textual import work
from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical
from textual.screen import ModalScreen
from textual.widgets import Button, DataTable, Static

from app.tui.theme import active

if TYPE_CHECKING:
    from app.capabilities.manager import CapabilityManager
    from app.capabilities.models import AddResult, CapabilityState

# A "submit" maps a coroutine onto the loop a future async manager method lives on.
# Today every manager method is sync (run via asyncio.to_thread), so the panel's
# default submit just awaits inline; the seam is kept for F17-parity forward-compat.
Submit = Callable[[Awaitable[Any]], Awaitable[Any]]


def _flag(value: bool) -> str:
    p = active()
    return f"[{p.secondary}]●[/{p.secondary}]" if value else f"[{p.muted}]○[/{p.muted}]"


class CapabilityPanel(ModalScreen[None]):
    """Render + drive ``CapabilityManager`` (F21). Dismisses with ``None``."""

    BINDINGS = [
        ("escape", "dismiss", "Close"),
        ("a", "act('add')", "Add"),
        ("r", "act('remove')", "Remove"),
        ("f", "refresh", "Refresh"),
    ]

    def __init__(self, manager: "CapabilityManager", submit: Submit) -> None:
        super().__init__()
        self._manager = manager
        self._submit = submit
        self._busy: set[str] = set()       # capability ids with an in-flight action

    def compose(self) -> ComposeResult:
        with Vertical(id="cap-panel"):
            yield Static("Capabilities", id="cap-title")
            table: DataTable = DataTable(id="cap-table", cursor_type="row")
            table.add_columns("capability", "deps", "models", "enabled", "ready")
            yield table
            yield Static("", id="cap-detail")   # summary / extras / pending of the selected row
            with Horizontal(id="cap-actions"):
                yield Button("Add", id="cap-add")
                yield Button("Remove", id="cap-remove")
                yield Button("Refresh", id="cap-refresh")
                yield Button("Close", id="cap-close")

    def on_mount(self) -> None:
        self._render_table()

    # ---- rendering -------------------------------------------------------

    def _render_table(self) -> None:
        """Repaint every row from manager.status() (a cheap, synchronous snapshot)."""
        table = self.query_one("#cap-table", DataTable)
        table.clear()
        for cap_id, st in self._manager.status().items():
            table.add_row(*self._row_cells(cap_id, st), key=cap_id)
        self._render_detail()

    def _row_cells(self, cap_id: str, st: "CapabilityState") -> tuple[str, ...]:
        p = active()
        if cap_id in self._busy:
            ready = f"[{p.primary}]◐ working[/{p.primary}]"
        elif st.ready:
            ready = f"[{p.secondary}]✓ ready[/{p.secondary}]"
        elif st.requires_restart and st.deps_present:
            ready = f"[{p.primary}]↻ restart[/{p.primary}]"
        else:
            ready = f"[{p.muted}]–[/{p.muted}]"
        return (cap_id, _flag(st.deps_present), _flag(st.models_present),
                _flag(st.enabled), ready)

    def _selected_id(self) -> str | None:
        table = self.query_one("#cap-table", DataTable)
        if table.row_count == 0:
            return None
        row = table.coordinate_to_cell_key(table.cursor_coordinate)
        return str(row.row_key.value) if row.row_key else None

    def _render_detail(self) -> None:
        name = self._selected_id()
        detail = self.query_one("#cap-detail", Static)
        if not name:
            detail.update("")
            return
        cap = self._manager.registry.get(name)
        st = self._manager.status().get(name)
        p = active()
        extras = ", ".join(cap.extras) or "no pip extra"
        line = f"[b]{name}[/b] — {cap.summary}  [dim]({extras})[/dim]"
        if st is not None and not st.deps_present and cap.extras:
            line += f"\n[{p.primary}]deps pending — Add to install[/{p.primary}]"
        detail.update(line)

    # ---- actions (all run in workers; never block the UI loop) -----------

    def action_refresh(self) -> None:
        self._render_table()

    def on_data_table_row_highlighted(self, event: "DataTable.RowHighlighted") -> None:
        self._render_detail()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        bid = event.button.id or ""
        if bid == "cap-close":
            self.dismiss(None)
        elif bid == "cap-refresh":
            self._render_table()
        elif bid in ("cap-add", "cap-remove"):
            self.action_act(bid.removeprefix("cap-"))   # add | remove

    def action_act(self, verb: str) -> None:
        cap_id = self._selected_id()
        if cap_id is None or cap_id in self._busy:
            return
        self._busy.add(cap_id)
        self._render_table()           # show the "working" spinner immediately
        self._run_action(verb, cap_id)

    @work(exclusive=False)             # one worker per capability → other rows stay live
    async def _run_action(self, verb: str, cap_id: str) -> None:
        """Run the (blocking) manager method off the UI thread, then refresh.

        ``manager.add``/``remove`` are synchronous and may block on pip/download, so
        we run them in a thread. ``add`` returns an AddResult; when its env can't pip
        (frozen/locked) it went GUIDED — surface the exact command in a sub-modal.
        """
        try:
            if verb == "add":
                result = await asyncio.to_thread(self._manager.add, cap_id, mode="auto")
                if not result.env.can_pip:
                    self.app.call_later(self._show_guided, result)
            else:
                await asyncio.to_thread(self._manager.remove, cap_id)
        except Exception as exc:                          # never wedge the panel
            self.app.bell()
            self.query_one("#cap-detail", Static).update(
                f"[{active().error}]{verb} failed:[/{active().error}] {exc}"
            )
        finally:
            self._busy.discard(cap_id)
            self._render_table()                          # repaint from the post-op status()

    def _show_guided(self, result: "AddResult") -> None:
        """Open the guided-install modal for a locked/frozen env."""
        commands = [s.command for s in result.steps
                    if getattr(s, "kind", "") == "guided" and getattr(s, "command", None)]
        self.push_screen(
            GuidedInstallModal(result.cap_id, commands, on_recheck=self._recheck)
        )

    def _recheck(self, cap_id: str) -> None:
        """Re-check from the guided modal: re-run add (re-detects; auto-completes
        once the user has run the printed command). Same worker path as a button."""
        if cap_id in self._busy:
            return
        self._busy.add(cap_id)
        self._render_table()
        self._run_action("add", cap_id)


class GuidedInstallModal(ModalScreen[None]):
    """Render the exact command an env-locked ``add`` could not run, plus a
    re-check button. F23 does NOT run pip here — it only displays what the manager
    (F21) handed back in ``AddResult.steps`` (the guided ``Step.command``)."""

    def __init__(self, cap_id: str, commands: list[str],
                 on_recheck: Callable[[str], None]) -> None:
        super().__init__()
        self._cap_id = cap_id
        self._commands = commands
        self._on_recheck = on_recheck

    def compose(self) -> ComposeResult:
        with Vertical(id="cap-guided"):
            yield Static(f"Add '{self._cap_id}' — run this", id="title")
            yield Static(
                "This environment can't install in-process (frozen / locked / "
                "offline). Models + policy were applied; run the command below, "
                "then Re-check.",
                id="reason",
            )
            for cmd in self._commands or ["(no command — already pending deps)"]:
                yield Static(f"[b]{cmd}[/b]", id="detail")
            with Horizontal():
                yield Button("Re-check", id="guided-recheck")
                yield Button("Close", id="guided-close")

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if (event.button.id or "") == "guided-recheck":
            self._on_recheck(self._cap_id)
        self.dismiss(None)
```

Notes:

- **Workers, always.** `_run_action` is decorated `@work`, so each button press runs
  off the UI loop. Because the manager methods are blocking + synchronous, the worker
  runs them via `asyncio.to_thread` (same pattern as STT in
  [`app/tui/app.py:422`](../../app/tui/app.py)). The row shows a `working` spinner the
  instant the action starts (synchronous `_render_table` with `id in self._busy`), then
  repaints from the post-call `status()` in `finally`. `exclusive=False` lets two
  different capabilities install concurrently; the manager serializes its own work under
  its per-session lock (spec §5.3, §9).
- **No registry touch.** After `add` enables `webfetch`/`shell`, the manager has already
  re-registered the tool; the panel only repaints. The tool reappearing in
  `search_tools` is F21's job (spec §5.4 `on_enable` → `build_local_registry`).
- **Guided delegation.** F23 does **not** run pip. When `AddResult.env.can_pip` is
  False, the add went guided; the panel renders the exact command F21 put in
  `AddResult.steps` (a `Step.guided(command)`) and offers a **Re-check** that re-runs
  `add` (which re-detects and auto-completes once deps appear, spec §5.3). The panel
  contains no pip/subprocess/download code (a grep assertion in tests pins this).

### `app/tui/app.py` (changed) — open the panel + `/capability` + `/flavour` arms

Three additions to [`ZiroTUI`](../../app/tui/app.py): a keybinding/action that
pushes the panel, and `/capability` + `/flavour` arms in the existing `_handle_command`
([`app/tui/app.py:228-291`](../../app/tui/app.py), beside the `/agent`, `/model`,
`/voice`, `/theme` arms).

```python
# in ZiroTUI.BINDINGS (app/tui/app.py:42-52)
Binding("ctrl+b", "open_capabilities", "Capabilities", show=False),

# new action
def action_open_capabilities(self) -> None:
    """Ctrl+B (or /capability): open the capability panel over the live manager."""
    manager = getattr(self.runner, "capabilities", None)
    if manager is None:
        self.query_one(TranscriptLog).write(
            "[yellow]Capability manager unavailable.[/yellow]"
        )
        return
    from app.tui.capability_panel import CapabilityPanel
    self.push_screen(CapabilityPanel(manager, submit=self._submit))

# inside _handle_command (app/tui/app.py), beside the other name checks:
if name in ("capability", "cap"):
    self.action_open_capabilities()
    return True
if name == "flavour":
    self._flavour(arg, log)            # list / switch + rebuild (see below)
    return True
```

`/flavour` in the TUI lists flavours or switches one. A switch reuses the existing
`_switch` worker plumbing ([`app/tui/app.py:438-462`](../../app/tui/app.py)) the same
way `/agent` does — F22 exposes `runner.switch_flavour(name)` returning an awaitable
(rebuild like `rebuild_for_agent`):

```python
def _flavour(self, arg: str, log: "TranscriptLog") -> None:
    """/flavour [name]: list flavours, or switch + rebuild the session (F22)."""
    manager = getattr(self.runner, "capabilities", None)
    if not arg:
        log.write("[bold]Flavours:[/bold]")
        for info in self.runner.list_flavours():            # F22 helper on the runner
            mark = "→" if info.name == getattr(self.runner, "active_flavour", None) else " "
            log.write(f"  {mark} [cyan]{info.name}[/cyan] — {info.description}")
        return
    # A switch ensures the flavour's capability set (via the manager) + swaps the
    # default agent, then rebuilds — reuse the /agent worker path.
    self._switch(self.runner.switch_flavour(arg), f"flavour → {arg}", clear=True)
```

> `runner.list_flavours()` / `runner.switch_flavour()` / `runner.active_flavour` are
> **F22 surface** (spec §6.2 `/flavour use <name>` "reuse `ChatSession.rebuild_for_agent`").
> If F22 lands them on `ChatSession` only, F23 reads through the runner's session
> handle; the contract is "a flavour list + a switch-and-rebuild", not the exact name.

`self._submit` ([`app/tui/app.py:134-139`](../../app/tui/app.py)) is passed to the
panel as the forward-compat marshaller for any future async manager method; today the
panel's `to_thread` path does not use it.

### `app/tui/widgets.py` (changed) — footer active-flavour

[`StatusFooter.set_session`](../../app/tui/widgets.py) gains an optional `flavour`
argument; the session line appends ` | flavour: <name>` only when one is active
(absent ⇒ byte-identical to today):

```python
def set_session(self, *, agent: str, thread: str, model: str,
                flavour: str | None = None) -> None:
    line = f"agent: {agent}  |  thread: {thread}  |  model: {model}"
    if flavour:
        line += f"  |  flavour: {flavour}"
    self._session_line = line
    self._set(self._session_line)
```

[`ZiroTUI._refresh_footer`](../../app/tui/app.py:166-174) passes it through:

```python
self.query_one(StatusFooter).set_session(
    agent=agent, thread=self.runner.thread_id, model=model,
    flavour=getattr(self.runner, "active_flavour", None),
)
```

### `app/commands/builtins.py` (changed) — register `/capability` + `/flavour`; REPL tables

The REPL has no panel; `/capability` prints a status table from
`session.capabilities.status()` (synchronous — fits the sync handler shape, like the
F17 `_mcp` table). `/capability add <id>` runs the manager in **auto** mode and prints
the `AddResult`. Registration sits beside the other built-ins
([`builtins.py:169-205`](../../app/commands/builtins.py)).

```python
def _capability(session: ChatSession, arg: str, console: Console) -> CommandResult:
    """/capability list | status <id> | add <id> | remove <id>.

    REPL surface (the TUI opens a panel instead — see action_open_capabilities).
    status() is synchronous (F21), so the handler stays sync. `add` runs in AUTO
    mode and prints the AddResult (guided steps included when the env is locked)."""
    manager = getattr(session, "capabilities", None)
    if manager is None:
        console.print("[yellow]Capability manager unavailable.[/yellow]")
        return CommandResult()
    sub, _, rest = arg.partition(" ")
    sub = sub.strip().lower() or "list"
    rest = rest.strip()

    if sub in ("list", ""):
        from rich.table import Table          # rich is already a dep (main.py)
        table = Table(title="Capabilities")
        for col in ("capability", "deps", "models", "enabled", "ready"):
            table.add_column(col)
        for cap_id, st in manager.status().items():
            yn = lambda b: "[green]yes[/green]" if b else "[dim]no[/dim]"
            ready = "[green]ready[/green]" if st.ready else "[dim]—[/dim]"
            table.add_row(cap_id, yn(st.deps_present), yn(st.models_present),
                          yn(st.enabled), ready)
        console.print(table)
        console.print("[dim]Add/remove live from the TUI panel (Ctrl+B), or "
                      "/capability add <id>.[/dim]")
        return CommandResult()

    if sub == "status":
        st = manager.status().get(rest)
        if st is None:
            console.print(f"[yellow]Unknown capability: {rest}[/yellow]")
            return CommandResult()
        cap = manager.registry.get(rest)
        console.print(f"[bold]{rest}[/bold] — {cap.summary}")
        console.print(f"  deps={st.deps_present} models={st.models_present} "
                      f"enabled={st.enabled} ready={st.ready}")
        return CommandResult()

    if sub == "add":
        if not rest:
            console.print("[yellow]Usage: /capability add <id>[/yellow]")
            return CommandResult()
        result = manager.add(rest, mode="auto")            # blocking; REPL is sync
        console.print(f"[green]add {rest}:[/green] ready={result.state.ready}")
        if not result.env.can_pip:
            for step in result.steps:
                cmd = getattr(step, "command", None)
                if getattr(step, "kind", "") == "guided" and cmd:
                    console.print(f"  [yellow]run:[/yellow] [b]{cmd}[/b]")
        return CommandResult()

    if sub == "remove":
        if not rest:
            console.print("[yellow]Usage: /capability remove <id>[/yellow]")
            return CommandResult()
        manager.remove(rest)
        console.print(f"[dim]removed {rest}[/dim]")
        return CommandResult()

    console.print(f"[yellow]Unknown: /capability {sub}. "
                  f"Try list | status <id> | add <id> | remove <id>.[/yellow]")
    return CommandResult()


def _flavour(session: ChatSession, arg: str, console: Console) -> CommandResult:
    """/flavour list | use <name>. `use` swaps the default agent + ensures the
    flavour's capability set, then rebuilds (queues the rebuild like /agent)."""
    sub, _, rest = arg.partition(" ")
    sub = sub.strip().lower() or "list"
    rest = rest.strip()
    if sub in ("list", ""):
        console.print("[bold]Flavours:[/bold]")
        for info in session.list_flavours():               # F22 helper on the session
            mark = "→" if info.name == getattr(session, "active_flavour", None) else " "
            console.print(f"  {mark} [cyan]{info.name}[/cyan] — {info.description}")
        return CommandResult()
    if sub == "use":
        if not rest:
            console.print("[yellow]Usage: /flavour use <name>[/yellow]")
            return CommandResult()
        session.pending_coro = session.use_flavour(rest)   # async rebuild (F22)
        console.print(f"[green]Switching to flavour '{rest}'…[/green]")
        return CommandResult()
    console.print(f"[yellow]Unknown: /flavour {sub}. Try list | use <name>.[/yellow]")
    return CommandResult()


# in register_builtins(...):
registry.register(
    Command("capability", "Show/add/remove capabilities (TUI: panel).", _capability,
            usage="/capability list|status <id>|add <id>|remove <id>", aliases=("cap",))
)
registry.register(
    Command("flavour", "List flavours / switch flavour.", _flavour,
            usage="/flavour list|use <name>")
)
```

> `session.list_flavours()` / `session.use_flavour()` / `session.active_flavour` are
> **F22 surface** (spec §6.2). F23 calls them; it does not implement flavour resolution.
> If F22 names them differently, F23 adapts the call site.

### `app/cli/chat_once.py` (changed) — recognize `/capability` + `/flavour`

[`chat_once.run`](../../app/cli/chat_once.py:31-79) already recognizes registered
commands and special-cases the session-control prefixes (`/agent`, `/thread`,
`/model`). `/capability` and `/flavour` are **not** interactive-only — they must work
headless (spec §7.1: "`chat_once` recognizes the same; non-interactive `add` runs in
auto mode, prints the `AddResult`; never prompts"). Add a branch before the
session-control prefix handling that runs the capability/flavour op and returns its
JSON directly (no graph turn):

```python
    if message.startswith("/"):
        name, _, rest = message[1:].partition(" ")
        cmd = _cmd_registry.get(name.strip().lower())
        if cmd is None:
            return {"error": f"unknown command: /{name}", "thread_id": thread_id}

        # F23: capability/flavour ops run headless and return their own JSON — no
        # model turn. `add` is auto-mode (never prompts); a locked env returns the
        # guided steps in the JSON so the caller can run them.
        if cmd.name in ("capability", "flavour"):
            return await _run_capability_cli(cmd.name, rest.strip(), agent)

        if cmd.interactive_only or cmd.name in ("help", "clear", "save", "quit"):
            return {
                "error": f"/{cmd.name} is interactive-only (not supported in single-shot)",
                "thread_id": thread_id,
            }
        # ... existing /agent /thread /model prefix handling unchanged ...
```

```python
async def _run_capability_cli(cmd_name: str, rest: str, agent: str | None) -> dict:
    """Headless /capability + /flavour: resolve the SDK-backed manager, run the op,
    return JSON. `add` is AUTO mode and never prompts (fail-closed on a locked env →
    the AddResult carries the guided steps)."""
    from app.capabilities.manager import build_capability_manager   # F21 SDK helper

    manager = build_capability_manager(agent=agent)                  # F21/F20 construction
    sub, _, target = rest.partition(" ")
    sub, target = (sub.strip().lower() or "list"), target.strip()
    if cmd_name == "capability":
        if sub in ("list", ""):
            return {"capabilities": {k: vars(v) for k, v in manager.status().items()}}
        if sub == "status":
            st = manager.status().get(target)
            return {"capability": target, "state": vars(st)} if st else \
                   {"error": f"unknown capability: {target}"}
        if sub == "add":
            result = manager.add(target, mode="auto")
            return {"added": target, "ready": result.state.ready,
                    "can_pip": result.env.can_pip,
                    "guided": [getattr(s, "command", None) for s in result.steps
                               if getattr(s, "kind", "") == "guided"]}
        if sub == "remove":
            manager.remove(target)
            return {"removed": target}
        return {"error": f"unknown: /capability {sub}"}
    # flavour
    if sub in ("list", ""):
        return {"flavours": [vars(f) for f in manager.list_flavours()]}  # F22
    if sub == "use":
        return {"error": "/flavour use is interactive-only (switches the live session)"}
    return {"error": f"unknown: /flavour {sub}"}
```

> `build_capability_manager(agent=...)` is the F21/F20 SDK helper that constructs a
> manager from a resolved profile (spec §5.5 `CapabilityContext`). If F21 exposes it
> under another name (e.g. via `Ziro(...).capabilities`), F23 adapts the one call.
> `/flavour use` is rejected headless (it mutates the live session, which a single-shot
> has none of) — consistent with how `chat_once` already rejects interactive-only ops.

### `app/tui/styles.tcss` (changed) — panel styles (theme tokens only)

Append, mirroring the existing `#modal` block
([`styles.tcss:68-92`](../../app/tui/styles.tcss)) so the palette stays single-sourced
([`app/tui/theme.py`](../../app/tui/theme.py)):

```css
/* F23 capability control panel — same token discipline as #modal */
#cap-panel {
    align: center middle;
    width: 84;
    height: auto;
    max-height: 80%;
    border: round $primary;
    background: $surface;
    padding: 1 2;
}
#cap-title { text-style: bold; color: $primary; }
#cap-table { height: auto; max-height: 14; background: $surface; }
#cap-detail { color: $secondary; padding: 1 0 0 0; }
#cap-actions { height: auto; padding-top: 1; }
#cap-actions Button { margin: 0 1 0 0; }
#cap-guided { align: center middle; width: 72; height: auto;
              border: round $primary; background: $surface; padding: 1 2; }
#cap-guided Button { margin: 1 1 0 0; }
```

## Integration points

| Where | File:line (current) | Change |
|---|---|---|
| Manager handle (TUI) | [`runner.py`](../../app/cli/runner.py) `self.capabilities` | **Set by F20/F21.** F23 reads `self.runner.capabilities`; guards `None`. |
| Manager handle (REPL) | [`session.py`](../../app/commands/session.py) `self.capabilities` | **Set by F20/F21** (like `voice_session`, [`session.py:69`](../../app/commands/session.py)). F23's `_capability`/`_flavour` read it; guard `None`. |
| Open the panel | [`app/tui/app.py:42-52`](../../app/tui/app.py) `BINDINGS` | Add `Ctrl+B → action_open_capabilities`; the action pushes `CapabilityPanel(manager, self._submit)`. |
| `/capability` + `/flavour` in TUI | [`app/tui/app.py:228-291`](../../app/tui/app.py) `_handle_command` | Add `if name in ("capability","cap"): action_open_capabilities()` and `if name == "flavour": _flavour(...)` arms. |
| Worker / blocking-call posture | [`app/tui/app.py:422`](../../app/tui/app.py) `asyncio.to_thread(...transcribe...)` | **Reused pattern** — the panel runs blocking `manager.add`/`remove` via `asyncio.to_thread` inside a `@work` worker. |
| `_submit` seam | [`app/tui/app.py:134-139`](../../app/tui/app.py) `_submit` | **Passed to the panel** as forward-compat for any future async manager method; unused by the `to_thread` path today. |
| `/capability` + `/flavour` in REPL | [`builtins.py:169-205`](../../app/commands/builtins.py) `register_builtins` | Register `Command("capability", …)` + `Command("flavour", …)`; handlers over `session.capabilities`. |
| `/capability` + `/flavour` headless | [`chat_once.py:46-68`](../../app/cli/chat_once.py) command preprocessing | Add a branch returning `_run_capability_cli(...)` JSON (auto add; no model turn). |
| Footer flavour | [`widgets.py:333-335`](../../app/tui/widgets.py) `StatusFooter.set_session` + [`app/tui/app.py:166-174`](../../app/tui/app.py) `_refresh_footer` | Add optional `flavour=`; pass `getattr(runner, "active_flavour", None)`. |
| Panel styles | [`styles.tcss:68-92`](../../app/tui/styles.tcss) (`#modal`) | Append `#cap-panel` / `#cap-table` / `#cap-detail` / `#cap-actions` / `#cap-guided` (theme tokens). |
| Theme colors | [`app/tui/theme.py`](../../app/tui/theme.py) `active()` | **Reused** — `primary`/`secondary`/`muted`/`error` for flags + state cells, like `widgets.py`. |
| `CapabilityManager` API | [`app/capabilities/manager.py`](../../app/capabilities/manager.py) (F21) | **Consumed only** — `status`/`add`/`remove`/`registry`. No edit. |
| `CapabilityState`/`AddResult` | [`app/capabilities/models.py`](../../app/capabilities/models.py) (F21) | **Read only** — rendered into rows + the guided modal. |
| Graph topology | [`app/graph/graph.py`](../../app/graph/graph.py) | **No change.** |
| `AgentState` | [`app/graph/state.py`](../../app/graph/state.py) | **No change** — no field, no reducer. |

## Risks

- **Long pip/download blocking the UI thread.** A naive `manager.add(...)` inside an
  event handler would freeze Textual for the entire pip + HuggingFace download.
  *Mitigation:* every action runs in a `@work` worker (`_run_action`), and because the
  manager methods are *synchronous + blocking*, the worker runs them via
  `asyncio.to_thread` — the proven STT posture ([`app/tui/app.py:422`](../../app/tui/app.py)).
  The row shows a `working` spinner synchronously the instant the action fires. Same
  freeze fix F12 proved for turns and F17 for reconnects.
- **Stale panel state after a background add.** `status()` is a point-in-time snapshot;
  a slow add leaves the row stale until it returns. *Mitigation:* the worker repaints
  the affected row in its `finally` from the post-call `status()` (and from
  `AddResult.state`); a `Refresh` button / `f` key forces a full `_render_table`. The
  guided modal's **Re-check** re-runs `add`, which re-detects and auto-completes once
  the user has run the printed command (spec §5.3).
- **Guided prompts inside the TUI.** Running pip / device-style prompts on the UI loop
  would freeze it, and the spec forbids the panel ever shelling out itself.
  *Mitigation:* the panel **delegates entirely to the manager** — when
  `AddResult.env.can_pip` is False, F21 has already done what it can (models + policy)
  and returned the exact command; F23 only renders that command (`Step.guided`) in
  `GuidedInstallModal` with a Re-check button. The panel contains no pip/subprocess/
  download code (grep-asserted in tests).
- **`app/tui/app.py` contention with F15/F16/F17 (one-owner rule).** Multiple Wave-6/7
  TUI features edit `BINDINGS` + `_handle_command` + `styles.tcss`. *Mitigation:*
  F23 adds **only** its own keybinding (`Ctrl+B`, distinct from F17's `Ctrl+M`), its own
  two `_handle_command` arms, and its own `#cap-*` style block — additive, no shared
  line rewritten. If two of these land in the same wave, they merge cleanly because each
  touches a distinct binding/name/selector; the panel files themselves are new and
  independent.
- **Manager handle absent.** A stateless path (tests, scenarios, or F20/F21 leaving it
  unset) would crash a naive read. *Mitigation:* every surface uses
  `getattr(..., "capabilities", None)` and shows "Capability manager unavailable".
- **Concurrent actions on one capability.** Double-clicking Add could fire two workers.
  *Mitigation:* the `self._busy` set rejects a second action on a busy capability; the
  manager's own per-session lock (spec §5.3) is the final backstop.
- **Hard dep ordering.** F23 cannot ship before F21 (no manager to drive) or before
  F20/F22 expose the session handle + flavour surface. *Mitigation:* the header marks
  the hard deps; Phase 1/2 develop against a tiny `CapabilityManager` stub fixture
  matching the spec §5.3 contract, validated against the real manager once F21 merges.

## Acceptance criteria

(Spec §10 item 8 is the anchor: "The capability panel adds/removes a capability from a
button, off the event loop, with a guided modal on a locked env." The criteria below
expand it for this front-end.)

1. **Panel lists every capability with live state.** Opening the panel (Ctrl+B or
   `/capability` in the TUI) shows one row per capability in `manager.status()` with
   `id`, `deps_present`, `models_present`, `enabled`, and `ready` flags. The detail
   strip shows the selected capability's `summary` + pip `extras` and a "deps pending"
   note when applicable.
2. **Button add works without a freeze.** Selecting a capability and pressing Add runs
   `manager.add(id, mode="auto")` in a worker (via `asyncio.to_thread`); the row shows
   a `working` spinner while in flight, the rest of the panel stays interactive (other
   rows selectable, Close works), and the main transcript/turn loop is unaffected. On
   success the row flips to `ready`. No manager call runs on the UI thread.
3. **Button remove works.** Pressing Remove runs `manager.remove(id)` in a worker; the
   row's `enabled` flag flips off and `ready` clears.
4. **Locked-env guided modal.** When `AddResult.env.can_pip` is False (frozen/locked/
   offline), the panel pushes `GuidedInstallModal` showing the **exact** command from
   `AddResult.steps`; pressing **Re-check** re-runs `add` (which re-detects and
   auto-completes once deps are present). F23 contains no pip/subprocess/download code.
5. **`/capability` works in TUI and REPL.** In the TUI `/capability` opens the panel; in
   the REPL `/capability list` prints a status table, `/capability status <id>` shows
   detail, `/capability add <id>` runs the manager in auto mode and prints the result
   (including guided steps on a locked env), `/capability remove <id>` removes — all with
   **no LLM call** and no graph invoke.
6. **`/capability` works headless (chat_once = auto mode).** `python -m app.cli.chat_once
   --user u --message "/capability list"` prints the capability JSON; `--message
   "/capability add voice-local"` runs `add(mode="auto")` and prints the `AddResult`
   JSON (with `can_pip` + `guided` steps); it never prompts.
7. **`/flavour` works.** `/flavour list` lists flavours (active marked) in TUI + REPL +
   headless; `/flavour use <name>` switches + rebuilds the live session (TUI/REPL);
   headless `/flavour use` is rejected cleanly.
8. **Footer shows the active flavour.** When a flavour is active the footer reads
   `agent · thread · model · flavour: <name>`; absent ⇒ byte-identical to today.
9. **Error surfacing.** A failed add (`CapabilityInstallError`) leaves the row state
   intact, rings the bell, and shows the error in the detail strip; the panel never
   crashes.
10. **No graph / state change.** `git diff` touches no file under `app/graph/`;
    `AgentState` is unchanged; `mypy .` is clean; the existing suite stays green.

## Testing

`tests/test_capability_panel.py` (Textual `run_test()` pilot tests + REPL/chat_once
units), all offline against a **stub `CapabilityManager`** matching the spec §5.3
contract — a dataclass holding a `dict[str, CapabilityState]` whose `add`/`remove`
mutate it and whose `add` returns an `AddResult`. Mirrors how `tests/test_tui.py`
drives the app with a `_FakeRunner` through `app.run_test()` and `pilot.pause()` /
`app.workers.wait_for_complete()`. No real pip, no network, no model download.

- **Stub manager fixture** — exposes sync `status()` + `add(id, mode)` + `remove(id)`
  and a `registry.get(id)` returning a stub `Capability` (`summary`, `extras`). An
  "auto-ok" variant flips `deps/models/enabled` true and returns
  `AddResult(env.can_pip=True, state.ready=True)`; a "locked" variant returns
  `AddResult(env.can_pip=False, steps=[guided("pip install ziro[voice-local]")])`.
  Asserts the panel only ever calls `status`/`add`/`remove`/`registry.get` (no
  `app.capabilities.builtins` / pip / `subprocess` import in `capability_panel.py` —
  grep assertion).
- **Panel render (`run_test`)** — mount `CapabilityPanel(stub, submit=inline)`; the
  `DataTable` shows one row per stub capability with the right deps/models/enabled
  glyphs + ready cell; selecting a row updates the detail strip with its summary +
  extras.
- **Worker Add → row refresh** — drive Add on a not-ready capability: the row shows
  `working` synchronously, the worker awaits the stub via `to_thread`, and the row
  repaints to `ready`. Use `await app.workers.wait_for_complete()` + `pilot.pause()`
  (the `test_tui.py` idiom). Assert `self._busy` rejects a second press while in flight,
  and that the manager method ran in a worker (not on the UI thread).
- **Remove** — Remove flips `enabled`/`ready` off; Refresh re-reads `status()`.
- **Guided modal** — with the "locked" stub, Add pushes `GuidedInstallModal`; assert
  it renders the exact command string, and that **Re-check** re-invokes `manager.add`
  (count the calls). Grep-assert no pip/subprocess in the module.
- **Footer flavour** — `StatusFooter.set_session(..., flavour="research")` puts
  `flavour: research` in `last_text`; `flavour=None` omits it.
- **REPL `/capability`** — with a stub `session.capabilities`, `_capability(session,
  "list", console)` prints a table; `"add voice-local"` calls `manager.add(...,
  mode="auto")` and prints the result; `"status shell"` / unknown sub / `None` manager
  all handled cleanly; **zero** `ainvoke` calls.
- **REPL `/flavour`** — `list` prints flavours (active marked); `use research` queues
  `session.pending_coro` (stub) and prints the switching notice.
- **chat_once recognition** — `chat_once.run(user, "/capability list", None)` returns
  the capability JSON (no graph turn); `"/capability add <id>"` returns the auto-mode
  `AddResult` JSON with `can_pip`/`guided`; `"/flavour use x"` returns the rejection;
  an unknown sub returns a clean error. Manager construction is monkeypatched to the
  stub.
- **Command registration** — `register_builtins` registers `capability` (+ alias `cap`)
  and `flavour`; `/help` lists both; the TUI's `_handle_command` routes
  `name in ("capability","cap")` to `action_open_capabilities` (mock the push) and
  `name == "flavour"` to `_flavour`, consuming the line (no model turn).
- **Verification gate** — `mypy .` clean; the panel/REPL/chat_once suite green on
  Windows Terminal; a manual smoke: start the TUI, open the panel (Ctrl+B), Add a
  policy-only capability (`webfetch`/`shell`), confirm the row flips to `ready` and the
  tool then appears via `search_tools` in a following turn; run `/capability list` in
  the REPL and `python -m app.cli.chat_once --user u --message "/capability list"`.

## Phased task checklist

- [ ] **Phase 1 — `/capability` + `/flavour` commands (REPL + headless; no TUI).**
  - [ ] Confirm F20/F21 set `session.capabilities` ([`session.py`](../../app/commands/session.py))
        and `runner.capabilities` ([`runner.py`](../../app/cli/runner.py)); if a path
        leaves it unset, add the `getattr(..., None)` guards.
  - [ ] [`app/commands/builtins.py`](../../app/commands/builtins.py) — `_capability`
        handler (rich `Table` from `status()`; `status`/`add`(auto)/`remove` subs;
        `None`/unknown guards) + `_flavour` handler (`list`/`use`) + register both
        `Command`s (`capability`+alias `cap`, `flavour`).
  - [ ] [`app/cli/chat_once.py`](../../app/cli/chat_once.py) — `/capability` + `/flavour`
        recognition branch returning `_run_capability_cli(...)` JSON (auto add; reject
        headless `/flavour use`; no model turn).
  - [ ] REPL + chat_once units (stub manager; zero `ainvoke`; `/help` lists both;
        auto-mode add asserted).

- [ ] **Phase 2 — `CapabilityPanel` ModalScreen + `app.py` keybinding + pilot tests.**
  - [ ] [`app/tui/capability_panel.py`](../../app/tui/capability_panel.py) (new) —
        `CapabilityPanel(ModalScreen)`: `DataTable` of capabilities, detail strip,
        Add/Remove/Refresh/Close buttons + keybindings, `@work` `_run_action`
        (spinner → `asyncio.to_thread(manager.add/remove)` → row refresh), `self._busy`
        guard. (Guided modal stubbed/empty this phase.)
  - [ ] [`app/tui/app.py`](../../app/tui/app.py) — `Ctrl+B` binding +
        `action_open_capabilities` (push `CapabilityPanel`, pass `self._submit`);
        `/capability` + `/flavour` arms in `_handle_command`; `None` guard.
  - [ ] [`app/tui/styles.tcss`](../../app/tui/styles.tcss) — `#cap-panel` / `#cap-table`
        / `#cap-detail` / `#cap-actions` (theme tokens, mirroring `#modal`).
  - [ ] `tests/test_capability_panel.py` — render snapshot + worker Add row refresh +
        Remove + busy-guard (manager mocked), via `run_test()` / `wait_for_complete()`.

- [ ] **Phase 3 — Worker-driven guided modal + footer flavour + spinner polish.**
  - [ ] `GuidedInstallModal` rendering `AddResult.steps` guided command(s) + a
        **Re-check** button that re-runs `add`; wire the `not env.can_pip` branch in
        `_run_action` to push it (via `self.app.call_later`).
  - [ ] [`app/tui/widgets.py`](../../app/tui/widgets.py) `StatusFooter.set_session`
        gains `flavour=`; [`app/tui/app.py`](../../app/tui/app.py) `_refresh_footer`
        passes `getattr(self.runner, "active_flavour", None)`; `/flavour use` in the
        TUI reuses the `_switch` worker path (F22 `runner.switch_flavour`).
  - [ ] Spinner: confirm the `working` cell renders synchronously the instant Add fires
        and clears in `finally`.
  - [ ] Guided-modal test (renders the exact command; Re-check re-invokes `add`; no
        pip/subprocess in `capability_panel.py` — grep) + footer-flavour test.
  - [ ] `mypy .` clean; suite green on Windows Terminal; manual smoke (Ctrl+B → Add a
        policy-only capability → row `ready` → tool in `search_tools`; REPL + headless
        `/capability list`); confirm no `app/graph/` or `AgentState` diff. Update
        [`README.md`](README.md) index + note F23 as the front-end of the F21 backbone.
```