# MCP Control Panel Plan

> Plan **17** · Track **E + F** · **Wave 6** · Hard deps: [18] · Size: **L**
> Hard dep: [`18-universal-mcp-oauth.md`](18-universal-mcp-oauth.md) — F18 ships
> the `McpManager` connection backbone; this plan is its TUI/REPL front-end and
> **consumes** that API verbatim (it does not redesign it).
> Soft (rendered, never blocking): F12 TUI shipped
> ([`12-cli-revamp.md`](12-cli-revamp.md) — the panel is a new `ModalScreen`
> mirroring `ApprovalModal`, opened from `DeepAgentTUI`), F14 Commands shipped
> ([`14-command-system.md`](14-command-system.md) — `/mcp` registers into the same
> `CommandRegistry` both surfaces share).
> Roadmap card: [`../../ROADMAP.md`](../../ROADMAP.md) **F17** (Track E + F, Wave 6).

## Context

After F18 ships, DeepAgent has a *live* MCP connection manager but **no way for a
human to see or drive it**. The backbone (`McpManager` in
[`app/tools/mcp_manager.py`](../../app/tools/mcp_manager.py), per F18) holds a
`MultiServerMCPClient`, a `dict[str, ServerStatus]`, and exposes async
`connect` / `disconnect` / `reconnect` plus a synchronous `status()` snapshot. It
re-ingests a server's tools into the shared `ToolRegistry` on every (re)connect so
`search_tools` stays current. What is missing is the *control surface*: today the
only ways to change MCP topology are to edit `mcp_servers.yaml` and restart, or to
switch agents (`/agent`, which rebuilds the whole registry +
[`runner.py:_rebuild`](../../app/cli/runner.py)). Neither is a "wire this server up
right now" gesture.

Two existing facts make this front-end small:

**1. The TUI already has the exact modal + worker idiom this panel needs.**
[`app/tui/app.py`](../../app/tui/app.py) drives every long action through a Textual
worker and surfaces HITL via a `ModalScreen`:

```python
# app/tui/app.py:481-484 — long work never blocks the UI thread
def _start_turn(self, human: Any) -> None:
    self._busy = True
    self.query_one(WorkingIndicator).start()
    self.run_worker(self._drive(human), exclusive=True)

# app/tui/app.py:522-524 — the interrupt renderer pushes a modal and awaits a choice
async def _approve(self, req: InterruptRequest) -> InterruptResponse:
    return await self.push_screen_wait(ApprovalModal(req))
```

The MCP panel reuses both: it *is* a `ModalScreen` like
[`ApprovalModal`](../../app/tui/modals.py), and its connect/disconnect/reconnect
actions run in workers exactly like `_drive` / `_switch`, never on the UI thread.

**2. The command surface already exists and is shared.** F14 built a single
[`CommandRegistry`](../../app/commands/registry.py) that both the REPL
([`app/main.py:84-85`](../../app/main.py)) and the TUI
([`app/tui/app.py:67-68`](../../app/tui/app.py)) construct from the same
[`register_builtins`](../../app/commands/builtins.py). Adding `/mcp` is one
`registry.register(Command(...))` and a TUI dispatch arm in
[`_handle_command`](../../app/tui/app.py) — the proven F11/F13 plug-in path.

### The enabling observation

**F17 is pure front-end over a finished backbone.** Everything stateful — sessions,
OAuth, re-ingest, the non-fatal posture — lives in `McpManager` (F18). This plan
adds *zero* graph topology, *zero* `AgentState` fields, and *zero* MCP wire logic.
It (a) makes the manager reachable from both front-ends (it is built at startup
beside the registry/graph, per F18; F17 only ensures a handle is held on the
runner/session/app), (b) renders `status()` as a panel/table, and (c) maps three
buttons to three async manager methods that already return the resulting
`ServerStatus`. The discipline mirrors F12: the TUI is a thin viewer + button
surface over a core it does not own.

### How it relates to existing work

- **F18 (hard dep).** This plan calls **only** the F18 public API
  (restated under *Key abstractions*). It never imports `mcp_client`, never touches
  the `ToolRegistry`, never runs an OAuth flow — F18 owns all of that. If F18 is not
  yet merged, F17 cannot ship; the panel has nothing to drive.
- **F12 TUI (soft).** The panel is a new `ModalScreen` opened by a keybinding +
  action on [`DeepAgentTUI`](../../app/tui/app.py), styled by adding tokens to
  [`app/tui/styles.tcss`](../../app/tui/styles.tcss). No change to the turn loop.
- **F14 Commands (soft).** `/mcp` is a registered `Command`; the REPL handler prints
  a table, the TUI handler opens the panel. Both reach the manager via the session/
  app, never via a second code path.
- **No graph change.** The manager sits upstream of `build_graph`; the panel sits
  upstream of that. Nothing in `app/graph/` is touched.

## Key abstractions

### The F18 `McpManager` contract (consumed, not designed here)

This plan locks against the public API F18 documents. **Do not re-specify it** — the
restatement below is the integration contract only.

```python
# app/tools/mcp_manager.py  (F18 — owned there)
async def connect(server_name: str) -> ServerStatus
async def disconnect(server_name: str) -> ServerStatus
async def reconnect(server_name: str) -> ServerStatus
def    status() -> dict[str, ServerStatus]
```

`ServerStatus` (Pydantic, `app/tools/mcp_models.py`):

| field | type | meaning |
|---|---|---|
| `name` | `str` | server id (the `mcp_servers.yaml` key) |
| `state` | `Literal["disconnected","connecting","connected","error"]` | live lifecycle state |
| `transport` | `Literal["stdio","sse","streamable_http","websocket"]` | wire transport |
| `auth_kind` | `Literal["none","headers","oauth"]` | auth mode (panel shows a lock glyph for `oauth`) |
| `tool_count` | `int` | number of tools currently ingested |
| `tools` | `list[str]` | qualified `<server>:<tool>` names (the expand-row content) |
| `last_error` | `str \| None` | failure detail shown on `state=="error"` |

**Behavioural guarantees F17 relies on:**

- All three mutating calls are **non-raising** — a failure returns
  `ServerStatus(state="error", last_error=...)`. The panel never needs a try/except
  around them for control flow (it keeps one only to never wedge the UI).
- The manager **re-ingests tools into the shared `ToolRegistry` itself**. The panel
  does **not** touch the registry, does **not** call `index_descriptions()`, does
  **not** rebuild the graph. A reconnect makes tools reappear in `search_tools`
  automatically.
- Each mutating call **returns the resulting `ServerStatus`**, so the panel refreshes
  the affected row from the return value without a follow-up `status()`.

### `McpManagerProvider` — the handle both front-ends read

F17's only structural addition is making the manager **reachable**. F18 already
builds an `McpManager` at startup (it owns the runner/session/worker bootstrap edit,
[`18-universal-mcp-oauth.md` Integration points](18-universal-mcp-oauth.md): "hold
`self.mcp_manager`", "expose `self.mcp_manager`"). F17 depends on that handle and
threads it to the UI:

- **REPL:** the manager hangs off
  [`ChatSession`](../../app/commands/session.py) as `session.mcp_manager` (F18
  edits `session.py` to set it). The `/mcp` handler reads `session.mcp_manager`.
- **TUI:** the manager hangs off [`TurnRunner`](../../app/cli/runner.py) as
  `runner.mcp_manager` (F18 edits `runner.py`). `DeepAgentTUI` reaches it via
  `self.runner.mcp_manager`.

Because the manager mutates the *shared* registry that `build_graph` already wired,
a panel-driven reconnect is visible to the running graph with no rebuild — the same
shared-`_tools` propagation F18 documents for `view()` facades.

> If F18's final wiring names the attribute differently, F17 adapts the two reads;
> the contract is "a single `McpManager` per session, reachable from the front-end
> object", not the attribute name. This plan assumes `mcp_manager`.

## Architecture

No graph topology change, no `AgentState` change. The panel is a leaf on the F12 UI
tree; the command is a leaf on the F14 registry.

```
                         McpManager  (F18 — built at startup beside registry/graph)
                              │  status() / connect / disconnect / reconnect
        ┌─────────────────────┴───────────────────────────────────────────────┐
        │  reachable as runner.mcp_manager (TUI)  /  session.mcp_manager (REPL) │
        └───────────┬──────────────────────────────────────────┬──────────────┘
                    │ TUI                                        │ REPL
                    ▼                                            ▼
   /mcp  ──►  DeepAgentTUI.action_open_mcp()            /mcp  ──►  _mcp() handler
              push_screen(McpPanel(manager))                       prints status() table
                    │                                              (no panel, no loop)
                    ▼
        ┌──────────────────────────────────────────────────────────────────────┐
        │  app/tui/mcp_panel.py :: McpPanel(ModalScreen)                          │
        │   compose: DataTable(name|state|transport|auth|tools)  + action bar     │
        │   row select → toggle an expanded tools sub-panel (ServerStatus.tools)  │
        │   [Connect] [Disconnect] [Reconnect] [Refresh] [Close]                  │
        │        │ button press / key                                            │
        │        ▼                                                                │
        │   self.run_worker(self._do(action, server), exclusive=False)  ← WORKER  │
        │        │                                                                │
        │        ├─ set row state→"connecting" + spinner immediately             │
        │        ├─ st = await manager.<action>(server)   (non-raising)          │
        │        └─ refresh THAT row from the returned ServerStatus              │
        │           (error → render last_error; oauth-needed → delegate to F18)   │
        └──────────────────────────────────────────────────────────────────────┘
                    │ tools re-ingested by the manager (F18) → search_tools current
                    ▼
   ToolRegistry (shared)  ── unchanged by the panel; graph sees it live
```

Cross-loop note (TUI only): the F12 launcher
([`app/main.py:_launch_tui`](../../app/main.py)) runs the **graph session on a
dedicated background event loop** while Textual owns the main loop, so the
`McpManager` (built inside `runner.session()` on the graph loop) lives on the graph
loop. The panel therefore awaits manager calls **on the graph loop** via the same
`run_coroutine_threadsafe` marshalling `DeepAgentTUI` already uses for turns
([`app/tui/app.py:134-152`](../../app/tui/app.py) `_submit` / `_submit_turn`).
Re-using `app._submit` is the clean path — the panel hands the coroutine back to the
app, which marshals it. (When `graph_loop is None` — tests / degraded — `_submit`
awaits inline.)

## File-level changes

```
app/tui/mcp_panel.py     # NEW — McpPanel(ModalScreen): server table + tools expand + worker actions
app/tui/app.py           # CHANGED — keybinding + action_open_mcp; /mcp arm in _handle_command; _submit passthrough
app/tui/styles.tcss      # CHANGED — #mcp-panel / DataTable / state-cell styles (theme tokens)
app/commands/builtins.py # CHANGED — register /mcp; REPL handler prints session.mcp_manager.status() table
app/commands/session.py  # (F18 sets session.mcp_manager) — F17 reads it; no new field if F18 added it
tests/test_mcp_panel.py  # NEW — panel snapshot + worker-action row refresh + REPL table
```

> `session.mcp_manager` / `runner.mcp_manager` are **added by F18** (its Integration
> points). F17 ships only if those handles exist; if F18 left them unset for the
> stateless paths, F17 guards with `getattr(..., None)` and shows "MCP manager
> unavailable".

### `app/tui/mcp_panel.py` (new) — the panel `ModalScreen`

Mirrors [`ApprovalModal`](../../app/tui/modals.py): a `ModalScreen` that composes
its widgets, runs actions in workers, and dismisses on close. Colors come from the
active palette ([`app/tui/theme.py`](../../app/tui/theme.py) `active()`), exactly
like [`widgets.py`](../../app/tui/widgets.py).

```python
"""The MCP Control Panel for the DeepAgent TUI (F17).

A :class:`textual.screen.ModalScreen` that renders the live MCP server topology
from :meth:`McpManager.status` (F18) and maps Connect / Disconnect / Reconnect
buttons to the manager's async methods. Every mutating call runs in a Textual
worker (never on the UI thread) and refreshes the affected row from the returned
:class:`ServerStatus`. The panel NEVER touches the ToolRegistry — the manager
re-ingests tools itself, so a reconnect makes tools reappear in ``search_tools``.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Awaitable, Callable

from textual import work
from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical
from textual.screen import ModalScreen
from textual.widgets import Button, DataTable, Static

from app.tui.theme import active

if TYPE_CHECKING:
    from app.tools.mcp_manager import McpManager
    from app.tools.mcp_models import ServerStatus

# A "submit" maps a coroutine onto the loop the manager lives on. The app passes
# DeepAgentTUI._submit (graph-loop marshalling); tests pass an inline awaiter.
Submit = Callable[[Awaitable[Any]], Awaitable[Any]]

_STATE_GLYPH = {
    "connected": "●",
    "connecting": "◐",
    "disconnected": "○",
    "error": "✕",
}


class McpPanel(ModalScreen[None]):
    """Render + drive ``McpManager`` (F18). Dismisses with ``None`` (view-only)."""

    BINDINGS = [
        ("escape", "dismiss", "Close"),
        ("c", "act('connect')", "Connect"),
        ("d", "act('disconnect')", "Disconnect"),
        ("r", "act('reconnect')", "Reconnect"),
        ("f", "refresh", "Refresh"),
        ("enter", "toggle_tools", "Tools"),
    ]

    def __init__(self, manager: "McpManager", submit: Submit) -> None:
        super().__init__()
        self._manager = manager
        self._submit = submit
        self._busy: set[str] = set()      # servers with an in-flight action
        self._expanded: str | None = None  # server whose tools sub-panel is open

    def compose(self) -> ComposeResult:
        with Vertical(id="mcp-panel"):
            yield Static("MCP servers", id="mcp-title")
            table: DataTable = DataTable(id="mcp-table", cursor_type="row")
            table.add_columns("server", "state", "transport", "auth", "tools")
            yield table
            yield Static("", id="mcp-detail")   # tools list / last_error of the selected row
            with Horizontal(id="mcp-actions"):
                yield Button("Connect", id="mcp-connect")
                yield Button("Disconnect", id="mcp-disconnect")
                yield Button("Reconnect", id="mcp-reconnect")
                yield Button("Refresh", id="mcp-refresh")
                yield Button("Close", id="mcp-close")

    def on_mount(self) -> None:
        self._render_table()

    # ---- rendering -------------------------------------------------------

    def _render_table(self) -> None:
        """Repaint every row from manager.status() (a cheap, synchronous snapshot)."""
        p = active()
        table = self.query_one("#mcp-table", DataTable)
        table.clear()
        for st in self._manager.status().values():
            table.add_row(*self._row_cells(st), key=st.name)
        self._render_detail()

    def _row_cells(self, st: "ServerStatus") -> tuple[str, str, str, str, str]:
        p = active()
        glyph = _STATE_GLYPH.get(st.state, "?")
        # spinner glyph while an action is in flight (state forced to connecting)
        state = "connecting" if st.name in self._busy else st.state
        color = {"connected": p.secondary, "error": p.error,
                 "connecting": p.primary}.get(state, p.muted)
        lock = "🔒" if st.auth_kind == "oauth" else ""
        return (
            st.name,
            f"[{color}]{glyph} {state}[/{color}]",
            st.transport,
            f"{st.auth_kind} {lock}".strip(),
            str(st.tool_count),
        )

    def _selected_server(self) -> str | None:
        table = self.query_one("#mcp-table", DataTable)
        if table.row_count == 0:
            return None
        row = table.coordinate_to_cell_key(table.cursor_coordinate)
        return str(row.row_key.value) if row.row_key else None

    def _render_detail(self) -> None:
        """Bottom strip: expanded tools list, or last_error for the selected row."""
        name = self._expanded or self._selected_server()
        detail = self.query_one("#mcp-detail", Static)
        if not name:
            detail.update("")
            return
        st = self._manager.status().get(name)
        if st is None:
            detail.update("")
            return
        p = active()
        if st.state == "error" and st.last_error:
            detail.update(f"[{p.error}]error:[/{p.error}] {st.last_error}")
        elif self._expanded == name and st.tools:
            rows = "\n".join(f"  [dim]-[/dim] {t}" for t in st.tools)
            detail.update(f"[b]{name} tools[/b]\n{rows}")
        elif self._expanded == name:
            detail.update(f"[dim]{name}: no tools[/dim]")
        else:
            detail.update("")

    # ---- actions (all run in workers; never block the UI loop) -----------

    def action_toggle_tools(self) -> None:
        sel = self._selected_server()
        self._expanded = None if self._expanded == sel else sel
        self._render_detail()

    def action_refresh(self) -> None:
        self._render_table()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        bid = event.button.id or ""
        if bid == "mcp-close":
            self.dismiss(None)
        elif bid == "mcp-refresh":
            self._render_table()
        elif bid.startswith("mcp-"):
            self.action_act(bid.removeprefix("mcp-"))   # connect|disconnect|reconnect

    def action_act(self, verb: str) -> None:
        server = self._selected_server()
        if server is None or server in self._busy:
            return
        self._busy.add(server)
        self._render_table()           # show the connecting spinner immediately
        self._run_action(verb, server)

    @work(exclusive=False)             # one worker PER server → parallel-safe
    async def _run_action(self, verb: str, server: str) -> None:
        """Await the manager method on the graph loop, then refresh the row.

        ``manager.<verb>`` is non-raising (F18): it returns ServerStatus(error,...)
        on failure rather than throwing. We keep a guard only so the UI never wedges.
        """
        method = getattr(self._manager, verb)            # connect|disconnect|reconnect
        try:
            await self._submit(method(server))           # graph-loop marshalled
        except Exception as exc:                          # never wedge the panel
            self.app.bell()
            self.query_one("#mcp-detail", Static).update(
                f"[{active().error}]{verb} failed:[/{active().error}] {exc}"
            )
        finally:
            self._busy.discard(server)
            self._render_table()                          # reflect the returned status
```

Notes:

- **Workers, always.** `_run_action` is decorated `@work`, so each button press runs
  off the UI loop — the freeze risk F12 already solved for turns. The row shows a
  `connecting` spinner the instant the action starts (synchronous `_render_table`
  with `server in self._busy`), then repaints from the manager's post-call
  `status()` (which already holds the returned `ServerStatus`). `exclusive=False`
  lets two different servers reconnect concurrently; the manager serializes wire work
  under its own `asyncio.Lock` (F18).
- **No registry touch.** After `reconnect`, the manager has already re-ingested; the
  panel only repaints. Tools reappearing in `search_tools` is F18's job.
- **OAuth delegation.** When a connect needs OAuth, **F18 owns the flow**. The panel
  does not run PKCE/device-code. F18's device-code path "renders the device prompt in
  a modal" — F17 supplies that surface as a thin `OAuthPromptModal` (below) that F18
  calls back into, or, if F18 prints to its own surface, the panel simply shows
  `state="connecting"` until F18 resolves it and then repaints. The panel never
  parses tokens.

### OAuth surfacing (delegated to F18 — Phase 3)

F18's device-code flow needs to show the user a `verification_uri` + `user_code` and
wait. F17 provides only the *rendering hook*, mirroring how `ApprovalModal` renders an
`InterruptRequest`:

```python
class OAuthPromptModal(ModalScreen[None]):
    """Display an F18 device-code prompt; dismiss when the user has authorized.

    F17 does NOT implement OAuth — it only renders what F18 hands it (verification
    URI + user code) and lets the user dismiss once they've completed it in a
    browser. The actual poll/token-exchange runs inside the manager (F18)."""

    def __init__(self, verification_uri: str, user_code: str) -> None:
        super().__init__()
        self._uri, self._code = verification_uri, user_code

    def compose(self) -> ComposeResult:
        with Vertical(id="mcp-oauth"):
            yield Static("Authorize this MCP server", id="title")
            yield Static(f"Open: [u]{self._uri}[/u]")
            yield Static(f"Enter code: [b]{self._code}[/b]")
            yield Button("Done", id="oauth-done")

    def on_button_pressed(self, event: Button.Pressed) -> None:
        self.dismiss(None)
```

The integration point is a small callback F18 accepts (e.g. an `on_oauth_prompt`
hook on `connect`); if F18's API does not expose one in its first cut, F17 ships
the panel *without* the modal and the device prompt appears on F18's own surface
(the REPL line / the log). The acceptance criterion for OAuth is "the panel surfaces
an authorize prompt and delegates" — satisfied either way, with the modal as the
nicer path. **No token handling is added here.**

### `app/tui/app.py` (changed) — open the panel + `/mcp` arm

Two additions to [`DeepAgentTUI`](../../app/tui/app.py): a keybinding/action that
pushes the panel, and a `/mcp` arm in the existing `_handle_command`
([`app/tui/app.py:228-291`](../../app/tui/app.py)).

```python
# in DeepAgentTUI.BINDINGS (app/tui/app.py:42-52)
Binding("ctrl+m", "open_mcp", "MCP panel", show=False),

# new action
def action_open_mcp(self) -> None:
    """Ctrl+M (or /mcp): open the MCP control panel over the live manager."""
    manager = getattr(self.runner, "mcp_manager", None)
    if manager is None:
        self.query_one(TranscriptLog).write(
            "[yellow]MCP manager unavailable (no servers configured).[/yellow]"
        )
        return
    from app.tui.mcp_panel import McpPanel
    self.push_screen(McpPanel(manager, submit=self._submit))   # _submit marshals to the graph loop

# inside _handle_command (app/tui/app.py), beside the other name checks:
if name == "mcp":
    self.action_open_mcp()
    return True
```

`self._submit` ([`app/tui/app.py:134-139`](../../app/tui/app.py)) is the existing
graph-loop marshaller; passing it to the panel means the panel's `await
manager.connect(...)` runs on the loop the manager lives on, with the result
marshalled back to the UI — no new cross-loop plumbing.

### `app/commands/builtins.py` (changed) — register `/mcp`; REPL table

The REPL has no panel; `/mcp` prints a status table from `session.mcp_manager.status()`
(synchronous — no `await`, fits the sync handler shape). Registration sits beside the
other built-ins ([`builtins.py:169-205`](../../app/commands/builtins.py)).

```python
def _mcp(session: ChatSession, arg: str, console: Console) -> CommandResult:
    """/mcp: print the live MCP server status table.

    REPL surface (the TUI opens a panel instead — see DeepAgentTUI.action_open_mcp).
    status() is synchronous and non-raising (F18), so the handler stays sync. With
    an argument, show that one server's tools."""
    manager = getattr(session, "mcp_manager", None)
    if manager is None:
        console.print("[yellow]MCP manager unavailable (no servers configured).[/yellow]")
        return CommandResult()
    statuses = manager.status()
    if not statuses:
        console.print("[dim]No MCP servers configured.[/dim]")
        return CommandResult()

    if arg.strip():                      # /mcp <server> → that server's tools
        st = statuses.get(arg.strip())
        if st is None:
            console.print(f"[yellow]Unknown MCP server: {arg.strip()}[/yellow]")
            return CommandResult()
        console.print(f"[bold]{st.name}[/bold]  [dim]({st.state}, {st.tool_count} tools)[/dim]")
        for t in st.tools:
            console.print(f"  [cyan]{t}[/cyan]")
        if st.last_error:
            console.print(f"  [red]error:[/red] {st.last_error}")
        return CommandResult()

    from rich.table import Table         # rich is already a dep (main.py)
    table = Table(title="MCP servers")
    for col in ("server", "state", "transport", "auth", "tools"):
        table.add_column(col)
    for st in statuses.values():
        color = {"connected": "green", "error": "red",
                 "connecting": "yellow"}.get(st.state, "dim")
        table.add_row(
            st.name, f"[{color}]{st.state}[/{color}]", st.transport,
            st.auth_kind + (" 🔒" if st.auth_kind == "oauth" else ""),
            str(st.tool_count),
        )
    console.print(table)
    console.print("[dim]Connect/disconnect/reconnect live from the TUI panel "
                  "(Ctrl+M or /mcp in the TUI).[/dim]")
    return CommandResult()


# in register_builtins(...):
registry.register(
    Command("mcp", "Show MCP servers (TUI: open the control panel).", _mcp,
            usage="/mcp [server]")
)
```

> The REPL is intentionally **read-only** for connect/disconnect: those are async,
> and the F14 sync-handler shape would need the `pending_coro` dance
> ([`builtins.py:96`](../../app/commands/builtins.py)) for little gain — the live
> driving surface is the TUI panel. If interactive REPL connect is wanted later, a
> `pending_coro = session.mcp_manager.reconnect(arg)` follow-up is the same pattern
> `/agent` uses; out of scope for this wave.

### `app/tui/styles.tcss` (changed) — panel styles (theme tokens only)

Append, mirroring the existing `#modal` block
([`styles.tcss:68-92`](../../app/tui/styles.tcss)) so the palette stays
single-sourced ([`app/tui/theme.py`](../../app/tui/theme.py)):

```css
/* F17 MCP control panel — same token discipline as #modal */
#mcp-panel {
    align: center middle;
    width: 88;
    height: auto;
    max-height: 80%;
    border: round $primary;
    background: $surface;
    padding: 1 2;
}
#mcp-title { text-style: bold; color: $primary; }
#mcp-table { height: auto; max-height: 16; background: $surface; }
#mcp-detail { color: $secondary; padding: 1 0 0 0; }
#mcp-actions { height: auto; padding-top: 1; }
#mcp-actions Button { margin: 0 1 0 0; }
#mcp-oauth { align: center middle; width: 64; height: auto;
             border: round $primary; background: $surface; padding: 1 2; }
```

## Config examples

F17 adds **no config**. The servers the panel lists come from each agent's
`mcp_servers.yaml` (loaded via `AgentProfile.load_mcp_config()`), already extended by
F18 with the `auth:` overlay and `websocket` transport. For reference, a server the
panel will show as `oauth` + `streamable_http`:

```yaml
# app/agents/<id>/mcp_servers.yaml  (owned by F18; shown for panel context)
servers:
  linear:
    transport: streamable_http
    url: "https://mcp.linear.app/mcp"
    auth:
      type: oauth
      client_id: "${LINEAR_CLIENT_ID}"
      scopes: ["read", "write"]
      discovery_url: "https://mcp.linear.app/.well-known/oauth-authorization-server"
      flow: auto
    enabled: true
  filesystem:
    transport: stdio
    command: npx
    args: ["-y", "@modelcontextprotocol/server-filesystem", "${PROJECT_ROOT}"]
    enabled: true
```

The panel renders `linear` as `streamable_http · oauth 🔒` and `filesystem` as
`stdio · none`; their `state` / `tool_count` come live from `status()`.

## Integration points

| Where | File:line (current) | Change |
|---|---|---|
| Manager handle (TUI) | [`runner.py`](../../app/cli/runner.py) `self.mcp_manager` | **Set by F18.** F17 reads `self.runner.mcp_manager`; guards `None`. |
| Manager handle (REPL) | [`session.py`](../../app/commands/session.py) `self.mcp_manager` | **Set by F18.** F17's `_mcp` reads `session.mcp_manager`; guards `None`. |
| Open the panel | [`app/tui/app.py:42-52`](../../app/tui/app.py) `BINDINGS` | Add `Ctrl+M → action_open_mcp`; `action_open_mcp` pushes `McpPanel(manager, self._submit)`. |
| `/mcp` in TUI | [`app/tui/app.py:228-291`](../../app/tui/app.py) `_handle_command` | Add `if name == "mcp": self.action_open_mcp()`. |
| Graph-loop marshalling | [`app/tui/app.py:134-139`](../../app/tui/app.py) `_submit` | **Reused** — the panel awaits manager calls through it (no new plumbing). |
| `/mcp` in REPL | [`builtins.py:169-205`](../../app/commands/builtins.py) `register_builtins` | Register `Command("mcp", …)`; `_mcp` prints `session.mcp_manager.status()` table. |
| Panel styles | [`styles.tcss:68-92`](../../app/tui/styles.tcss) (`#modal`) | Append `#mcp-panel` / `#mcp-table` / `#mcp-detail` blocks (theme tokens). |
| Theme colors | [`app/tui/theme.py`](../../app/tui/theme.py) `active()` | **Reused** — `primary`/`secondary`/`muted`/`error` for state cells, like `widgets.py`. |
| `McpManager` API | [`mcp_manager.py`](../../app/tools/mcp_manager.py) (F18) | **Consumed only** — `connect`/`disconnect`/`reconnect`/`status`. No edit. |
| `ServerStatus` | [`mcp_models.py`](../../app/tools/mcp_models.py) (F18) | **Read only** — rendered into rows + the expand sub-panel. |
| Graph topology | [`app/graph/graph.py`](../../app/graph/graph.py) | **No change.** |
| `AgentState` | [`app/graph/state.py`](../../app/graph/state.py) | **No change** — no field, no reducer. |

## Risks

- **Async lifecycle actions blocking the UI thread.** A naive `await
  manager.reconnect(...)` inside an event handler would freeze Textual. *Mitigation:*
  every action runs in a `@work` worker (`_run_action`); the worker awaits through
  `self._submit`, which marshals onto the graph loop the manager lives on
  ([`app/tui/app.py:134-152`](../../app/tui/app.py)). The row shows a `connecting`
  spinner synchronously the instant the action fires. Same posture F12 proved for
  turns and `/agent` switches.
- **Stale status after a background reconnect.** `status()` is a point-in-time
  snapshot; a slow reconnect leaves the row stale until it returns. *Mitigation:*
  the worker repaints the affected row in its `finally` from the post-call
  `status()` (which holds the returned `ServerStatus`); a `Refresh` button / `f` key
  forces a full `_render_table`. (A future enhancement: F18 could expose a status
  change-callback the panel subscribes to; not required this wave.)
- **OAuth surfacing inside the TUI.** Running a browser/loopback or device-poll on
  the UI loop would freeze it, and token handling is sensitive. *Mitigation:*
  **delegate entirely to F18** — the flow runs inside `manager.connect` (off the UI
  loop via `_submit`); F17 renders only the device-code prompt
  (`OAuthPromptModal`) when F18 hands one back, and never parses or stores tokens.
  If F18's first cut prints the prompt on its own surface, the panel still works (row
  stays `connecting` then repaints).
- **Cross-loop access (TUI).** The manager lives on the graph loop, the panel on the
  UI loop. Calling a manager coroutine directly from the panel would attach it to the
  wrong loop. *Mitigation:* always go through `self._submit`
  (`run_coroutine_threadsafe` to the graph loop); never `asyncio.create_task` a
  manager coroutine from the panel.
- **Manager handle absent.** If F18's stateless paths (tests, scenarios) leave
  `mcp_manager` unset, a naive read crashes. *Mitigation:* both surfaces
  `getattr(..., None)` and show "MCP manager unavailable" rather than raising.
- **Concurrent actions on one server.** Double-clicking Reconnect could fire two
  workers for one server. *Mitigation:* the `self._busy` set rejects a second action
  on a busy server; the manager's own `asyncio.Lock` (F18) is the final backstop.
- **Hard dep ordering.** F17 cannot ship before F18 — the panel has nothing to drive.
  *Mitigation:* the header marks the hard dep; Phase 1 of this plan can be developed
  against a tiny `McpManager` stub fixture matching the F18 contract, then validated
  against the real manager once F18 merges.

## Acceptance criteria

1. **Panel lists every configured server with live status.** Opening the panel
   (Ctrl+M or `/mcp` in the TUI) shows one row per server in `manager.status()` with
   `name`, `state`, `transport`, `auth_kind` (lock glyph for `oauth`), and
   `tool_count`. A row select / Enter expands the server's `tools` list.
2. **A down server reconnects from the panel and its tools reappear in discovery.**
   Selecting an `error`/`disconnected` server and pressing Reconnect runs
   `manager.reconnect` in a worker; on success the row flips to `connected` with its
   `tool_count`, and the reconnected tools are subsequently returned by
   `search_tools` (the manager re-ingested them — the panel did not touch the
   registry).
3. **Disconnect removes a server's tools.** Disconnect flips the row to
   `disconnected`, `tool_count` → 0; the tools no longer surface in `search_tools`.
4. **`/mcp` works in TUI and REPL.** In the TUI `/mcp` opens the panel; in the REPL
   `/mcp` prints a status table (and `/mcp <server>` lists that server's tools), with
   **no LLM call** and no graph invoke.
5. **UI never freezes during a connect.** While a `connecting` action is in flight
   the row shows a spinner, the rest of the panel stays interactive (other rows
   selectable, Close works), and the main transcript/turn loop is unaffected. No
   manager call runs on the UI thread.
6. **Error surfacing.** A failed action leaves the row at `state="error"` and shows
   `last_error` in the detail strip; the panel never crashes (manager calls are
   non-raising; the worker guards anyway).
7. **OAuth delegation, no token handling.** An `oauth` server that needs
   authorization surfaces an "authorize in browser / enter device code" prompt and
   delegates the flow to F18; F17 contains no PKCE/device-code/token code, and no
   token material is rendered.
8. **No graph / state change.** `git diff` touches no file under `app/graph/`;
   `AgentState` is unchanged; `mypy .` is clean.

## Testing

`tests/test_mcp_panel.py` (TUI snapshot + worker behavior) and a REPL-table unit in
the command suite, all offline against a **stub `McpManager`** matching the F18
contract (a dataclass holding a `dict[str, ServerStatus]` whose `connect` /
`disconnect` / `reconnect` mutate it and return the row). No real MCP, no network.

- **Stub manager fixture** — exposes `status()` + async `connect`/`disconnect`/
  `reconnect`, each returning the resulting `ServerStatus`; a "failing" variant
  returns `state="error"` with `last_error` set. Asserts the panel only ever calls
  these four methods (no registry/`mcp_client` import in `mcp_panel.py`).
- **Panel render (`pytest-textual-snapshot`)** — initial table shows one row per
  stub server with the right state glyph/color, transport, auth (lock for `oauth`),
  and tool count; selecting a row + Enter expands its `tools` list in the detail
  strip; an `error` row renders `last_error`.
- **Worker action → row refresh** — pressing Reconnect on a `disconnected` row: the
  row shows `connecting` synchronously, the worker awaits the stub, and the row
  repaints to the returned `connected` status with the new `tool_count`. Assert the
  action ran in a worker (no UI-thread await) and that `self._busy` rejects a second
  press while in flight.
- **Disconnect** — row flips to `disconnected`, `tool_count` 0; Refresh re-reads
  `status()`.
- **Failure path** — a stub whose `reconnect` returns `state="error"` leaves the row
  red with `last_error` in the detail strip; no exception escapes.
- **`_submit` marshalling** — with a no-op inline `submit` (tests) the action awaits
  inline; assert the panel passes the coroutine to `submit` rather than awaiting the
  manager directly (so the graph-loop path is exercised in the app).
- **REPL `/mcp` table** — with a stub `session.mcp_manager`, `_mcp(session, "", console)`
  prints a row per server and makes **zero** `ainvoke` calls; `/mcp <server>` lists
  that server's tools; `/mcp` with `mcp_manager=None` prints the "unavailable"
  notice; an unknown server name is reported cleanly.
- **Command registration** — `register_builtins` registers `mcp`; `/help` lists it;
  the TUI's `_handle_command` routes `name == "mcp"` to `action_open_mcp` (mock the
  push) and consumes the line (no model turn).
- **OAuth prompt (Phase 3)** — `OAuthPromptModal(uri, code)` renders the URI + code
  and dismisses on "Done"; the panel contains no token/flow code (grep assertion).
- **Verification gate** — `mypy .` clean; snapshot suite green on Windows Terminal;
  a manual smoke: start the TUI with one reachable + one down MCP server, open the
  panel, reconnect the down one, confirm its tools then appear via `search_tools` in
  a following turn; run `/mcp` in the REPL and confirm the table.

## Phased task checklist

- [ ] **Phase 1 — `/mcp` REPL status table + manager handle wiring.**
  - [ ] Confirm F18 set `session.mcp_manager` ([`session.py`](../../app/commands/session.py))
        and `runner.mcp_manager` ([`runner.py`](../../app/cli/runner.py)); if a path
        leaves it unset, add the `getattr(..., None)` guards.
  - [ ] `app/commands/builtins.py` — `_mcp` handler (rich `Table` from
        `status()`, `/mcp <server>` tools view, `None`/empty guards) + register
        `Command("mcp", …)`.
  - [ ] REPL-table unit (stub manager; zero `ainvoke`; `/help` lists `/mcp`).

- [ ] **Phase 2 — Panel `ModalScreen` + worker actions.**
  - [ ] `app/tui/mcp_panel.py` — `McpPanel(ModalScreen)`: `DataTable` of servers,
        tools-expand detail strip, Connect/Disconnect/Reconnect/Refresh/Close
        buttons + keybindings, `@work` `_run_action` (spinner → await via `_submit`
        → row refresh), `self._busy` guard.
  - [ ] `app/tui/app.py` — `Ctrl+M` binding + `action_open_mcp` (push `McpPanel`,
        pass `self._submit`); `/mcp` arm in `_handle_command`; `None` guard.
  - [ ] `app/tui/styles.tcss` — `#mcp-panel` / `#mcp-table` / `#mcp-detail` /
        `#mcp-actions` (theme tokens, mirroring `#modal`).
  - [ ] `tests/test_mcp_panel.py` — render snapshot + worker action row refresh +
        disconnect + failure-path + busy-guard.

- [ ] **Phase 3 — OAuth prompt delegation + auto-refresh.**
  - [ ] `OAuthPromptModal` rendering F18's device-code prompt (uri + user_code);
        wire F18's prompt callback if its `connect` exposes one, else document that
        the prompt appears on F18's surface.
  - [ ] Auto-refresh on action: the worker's `finally` already repaints from
        `status()`; add the `Refresh`/`f` full-table re-read and (optional) a poll
        timer or F18 change-callback subscription for background state changes.
  - [ ] OAuth-prompt test (renders uri/code; no token code in `mcp_panel.py`).

- [ ] **Phase 4 — Tests, hardening, docs.**
  - [ ] Cross-loop test (panel passes the coroutine to `submit`, never awaits the
        manager directly); concurrency (two servers reconnect in parallel; one busy
        server rejects a second press).
  - [ ] `mypy .` clean; snapshot suite green; manual smoke (down server →
        reconnect → tools in `search_tools`; REPL `/mcp` table) on Windows Terminal.
  - [ ] Update [`README.md`](README.md) index + note F17 as the front-end of the F18
        backbone; confirm no `app/graph/` or `AgentState` diff.
