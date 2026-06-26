# MCP Control Panel — keyboard traversal, auto-refresh, and tool peek

Date: 2026-06-26
Status: approved (design questions answered by user)
Scope: `app/tui/mcp_panel.py`, `app/tools/mcp_models.py`, `app/tools/mcp_manager.py`,
`app/commands/builtins.py`, plus tests.

## Problem

The F17 MCP control panel (`McpPanel`, a Textual `ModalScreen`) shipped with three
gaps:

1. **No arrow-key traversal.** The panel's `DataTable` is never focused on mount, so
   up/down keys reach no widget and the user cannot move the row cursor.
2. **No auto-refresh.** The table repaints only on a manual `f`/Refresh or after an
   action worker completes. Background state changes — a dropped connection, a
   transparent reconnect-and-retry, an OAuth flow finishing — never appear until the
   user forces a repaint.
3. **No tool peek.** A connected server exposes only a flat list of qualified tool
   names (`ServerStatus.tools: list[str]`). The user cannot see each tool's function
   name, argument signature, or description from the panel.

## Constraints

- **The panel must not touch the `ToolRegistry`.** `test_mcp_panel.py`
  (`test_mcp_panel_module_has_no_token_or_registry_code`) asserts the panel module
  references none of `reingest`, `index_descriptions`, token/PKCE symbols. Tool
  metadata therefore flows to the panel **through the manager**, not by the panel
  reaching into the registry.
- **Additive, back-compatible models.** The stub manager in tests and the real F18
  manager both populate `ServerStatus.tools` as `list[str]`. New tool metadata is an
  additive field so existing tests, stubs, and the persisted contract keep working.
- **No graph topology / `AgentState` change.** This is a front-end + manager-snapshot
  change only.

## Design

### 1. Arrow-key traversal

`McpPanel.on_mount` focuses the `DataTable` after the first render:

```python
def on_mount(self) -> None:
    self._render_table()
    self.query_one("#mcp-table", DataTable).focus()
```

The existing `on_data_table_row_highlighted` handler already repaints the detail strip
as the row cursor moves, so traversal immediately reflects the selected row's
error/state. `cursor_type="row"` is already set, so up/down move whole rows once the
table holds focus.

### 2. Auto-refresh — diff-based ~1s poll

`on_mount` starts `self.set_interval(1.0, self._poll)`. `_poll` repaints **only when the
status snapshot changed**, so idle ticks never clear the table or jump the cursor:

```python
def _poll(self) -> None:
    sig = self._status_signature()
    if sig != self._last_sig:
        self._last_sig = sig
        self._render_table()

def _status_signature(self) -> tuple:
    return tuple(
        (st.name, st.state, st.tool_count, st.last_error)
        for st in self._manager.status().values()
    )
```

`_last_sig` is seeded in `__init__` to a sentinel and set on the first `_render_table`.
The in-flight `_busy` spinner still wins: `_row_cells` forces `connecting` for a server
with an action in flight, and a poll repaint preserves that because `_busy` is checked
at render time. The poll is a no-op while `_busy` matches the live state (no signature
change). `set_interval` timers are cancelled automatically when the screen is dismissed.

### 3. Tool peek — dedicated scrollable modal

**Models** (`app/tools/mcp_models.py`):

```python
class ToolSpec(BaseModel):
    """One tool's peekable surface: function name, arg signature, description."""
    name: str
    args: str = ""          # e.g. "query: str, k?: int" (from registry args_summary)
    description: str = ""

class ServerStatus(BaseModel):
    ...
    tools: list[str] = []          # unchanged: qualified names "<server>:<tool>"
    tool_specs: list[ToolSpec] = []  # additive: richer per-tool metadata
```

**Manager** (`app/tools/mcp_manager.py`): in `_connect_locked`, after `reingest_mcp_server`
the manager builds `tool_specs` from its **own** registry — it already holds
`self._registry`, so the panel still never imports it:

```python
specs = [
    ToolSpec(name=d.name, args=d.args_summary, description=d.description)
    for d in self._registry.all_descriptors()
    if d.namespace == server_name
]
```

`disconnect` clears `tool_specs` alongside `tools`.

**UI** (`app/tui/mcp_panel.py`): a new `McpToolsModal(ModalScreen[None])` rendering a
`VerticalScroll` of per-tool entries — `name(args)` in bold, description dimmed
beneath. `Enter` on a connected row pushes it (replacing the old inline-toggle);
`escape` dismisses. When a server has `tool_specs`, render those; otherwise fall back to
the bare `tools` names (keeps the stub-driven panel tests green and degrades gracefully
if a connection used the per-call fetch path before specs were attached). The inline
`#mcp-detail` strip is retained for `last_error`.

`action_toggle_tools` becomes `action_peek_tools`: build the modal from the selected
row's `ServerStatus` and `push_screen` it. No registry access in the panel.

**REPL parity** (`app/commands/builtins.py`, `/mcp <server>`): when `tool_specs` is
present, print `name(args) — description` per tool; otherwise the current bare-name
list. Cheap, keeps the two surfaces consistent.

## Data flow

```
McpManager._connect_locked
  → reingest_mcp_server(registry, name, tools)        (existing)
  → build tool_specs from registry.all_descriptors()  (new)
  → ServerStatus(tools=[...], tool_specs=[...])        (additive)

McpPanel.set_interval(1s) → _poll → diff → _render_table   (auto-refresh)
McpPanel Enter → action_peek_tools → push McpToolsModal(status)  (peek; no registry)
```

## Testing

New / changed tests in `tests/test_mcp_panel.py` and `tests/test_mcp_manager.py`:

- DataTable holds focus after mount.
- `_poll` repaints when the status signature changes; is a no-op (no cursor jump, no
  extra repaint) when unchanged.
- `Enter` on a connected row pushes `McpToolsModal`; the modal renders each tool's
  name, args, and description from `tool_specs`.
- `McpToolsModal` falls back to bare `tools` names when `tool_specs` is empty.
- `McpManager` populates `tool_specs` from registry descriptors on connect, and clears
  them on disconnect.
- Update `test_selecting_row_and_enter_expands_tools` for the modal (Enter no longer
  writes the inline strip).
- `test_mcp_panel_module_has_no_token_or_registry_code` stays green (panel references no
  registry/token symbols).

## Files

| File | Change |
|------|--------|
| `app/tools/mcp_models.py` | `ToolSpec` model + `ServerStatus.tool_specs` field |
| `app/tools/mcp_manager.py` | fill `tool_specs` on connect; clear on disconnect |
| `app/tui/mcp_panel.py` | focus table on mount; diff-based poll; `McpToolsModal` |
| `app/commands/builtins.py` | `/mcp <server>` renders specs when present |
| `tests/test_mcp_panel.py` | focus, poll, peek-modal tests; update Enter test |
| `tests/test_mcp_manager.py` | tool_specs populated/cleared assertions |

## Out of scope

- Editing `mcp_servers.yaml` from the panel.
- Live tool invocation from the peek modal.
- Changing the per-call vs persistent-session connection machinery.
