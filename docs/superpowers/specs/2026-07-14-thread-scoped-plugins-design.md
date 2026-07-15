# Thread-scoped plugin activation + "Active plugins" sidebar section

**Date:** 2026-07-14
**Status:** Design — approved for planning
**Scope:** `ziro/plugins/` (state model + surfacers), `ziro/state/threads_index.py` (per-thread overrides), `ziro/hooks/` (thread-gated plugin hooks), `ziro/rag/retriever.py` (skill-search filter), subagent enumeration + `spawn_subagent`, `app/commands/` (`_plugins`, prompt-macro dispatch, `ChatSession`), `ziro/runtime/runner.py` (`TurnRunner`), `app/tui/` (`store.py`, `messages.py`, `widgets.py`, `app.py`, `plugin_panel.py`). No graph topology change; one additive optional field on the `threads.json` entry.

## Problem

Two related asks:

1. **No plugin visibility in the sidebar.** The TUI side pane shows `Todos` and `Active tools` but nothing about plugins. A user running behavioral plugins (ralph-loop, caveman, …) can't tell at a glance which are active.
2. **Plugin activation is global, not thread-scoped.** A plugin's enabled/disabled flag lives in one flat per-user `~/.ziro/plugins_state.json` applied to a single process-wide registry (`_REGISTRY`). Toggling `/plugins enable X` affects **every thread and session** in the process. The user wants activation to be a **per-thread** decision: turn caveman/ralph-loop on for the one thread where you want that behavior, without leaking it into every other conversation.

### Current architecture (verified)

- **State (global per-user):** `ziro/plugins/discovery.py` — `~/.ziro/plugins_state.json` is `{plugin_id: bool}`; `discover_plugins` sets `p.enabled = enabled_state.get(id, True)` (default ON); a module-global singleton `_REGISTRY` is shared by the whole process; `PluginRegistry.enabled()` filters on the single `Plugin.enabled` bool.
- **Surfacing (build-time, global):** every surfacer reads `reg.enabled()` with no thread parameter — skills (`enabled_plugin_skill_roots`/`combined_skill_roots`), subagents (`enabled_plugin_agent_specs` → `all_subagent_profiles`), prompt-macros (`enabled_plugin_command_specs` → `register_plugin_prompt_commands`), MCP (`enabled_plugin_mcp_servers`/`merge_plugin_mcp_servers`), hooks (`enabled_plugin_hook_specs` folded into `build_graph`).
- **Thread identity:** a string `thread_id` (`{user}_{agent}_{8hex}`), carried into the graph **only** via `RunnableConfig["configurable"]["thread_id"]`. Per-thread metadata lives in `<DATA_DIR>/threads.json` (per-workspace) with fields `user`/`agent`/`title`/`flavour`/`provider`/`model`. `HookContext.config` carries the `configurable` subset (so hooks can see `thread_id` at run time).
- **Sidebar:** `SidePane` (`app/tui/widgets.py`) renders `UIStore.todos` + `UIStore.active_tools` via a `watch`→`update_state` repaint. Data flows graph-stream `values` → `StateChanged` → store. **There is no `active_plugins` channel in `AgentState`**, so the plugin list must be pushed into the store from the plugin layer, not the turn stream.

## Goals

- **G1** — A brand-new thread inherits the current global default plugin set; per-thread toggles override it, with no snapshot (always reflects the live global default for untouched plugins).
- **G2** — In-session toggling (`/plugins`, TUI PluginPanel) is **thread-scoped only** and never mutates global state. The global default is set out-of-band (install default-on + the headless `ziro plugin enable/disable` CLI).
- **G3** — Activation is enforced across all five surfaces (skills, subagents, prompt-macros, hooks, MCP) with **light thread switches**: cheap surfaces gate live per turn; only MCP does real connect/disconnect work on a switch/toggle.
- **G4** — The TUI side pane shows an **"Active plugins"** section listing only the plugins active in the current thread (`(none)` when empty), updated on attach, thread switch, toggle, and install/remove.

## Non-goals

- No change to plugin **install / trust / consent / marketplace** — installation and trust stay global (a plugin's *tree* and trust hash are machine-global; only *activation* becomes thread-scoped).
- No graph topology, `AgentState`, or checkpoint-format change.
- No in-session way to edit the **global default** — that is deliberately out-of-band (see G2), realizing "only activated/disabled on the thread level."
- No REPL sidebar (the visual section is TUI-only); thread-scoped activation still applies to the REPL's `/plugins`.
- No new plugin *runtime* — prompt macros still run as agent turns.

## Design

### 1. State model & resolver

**Per-thread overrides on the existing thread entry.** `threads.json` entries gain an optional `plugins: dict[str, bool]` holding *only* the overrides toggled in that thread (absent/empty ⇒ none). New API in `ziro/state/threads_index.py`, mirroring `set_thread_llm` / `thread_llm` exactly (namespaced `::` ids skipped; best-effort atomic write; never raises):

```python
def set_thread_plugin(thread_id: str, plugin_id: str, active: bool) -> None: ...
def thread_plugin_overrides(thread_id: str) -> dict[str, bool]: ...   # {} when unset
```

`set_thread_plugin` upserts into `entry.setdefault("plugins", {})[plugin_id] = active`, creating a minimal flavour-aware entry when the toggle precedes the thread's first turn (same pattern as `set_thread_llm`).

**Resolver (in `ziro/plugins/discovery.py`).** Actual activation for a thread is computed, never stored as a full set:

```python
def effective_active_ids(thread_id: str | None) -> set[str]:
    """Plugin ids active for this thread. Precedence per installed plugin:
       thread override  →  global default (plugins_state.json)  →  installed-on (True)."""
```

- Iterates **all installed plugins** in the registry (not `reg.enabled()`).
- `override = thread_plugin_overrides(thread_id)`; `global = load_enabled_state()`.
- `active(id) = override[id] if id in override else global.get(id, True)`.
- `thread_id is None` (headless/legacy/subagent with no indexed id) ⇒ falls through to global default for every plugin — byte-identical to today's global behavior.

**Repurpose `Plugin.enabled` as the global default.** `Plugin.enabled` keeps meaning "the global default a new thread inherits." The registry must expose *all installed* plugins (even globally-off ones) so a thread can turn one **on**; a new `PluginRegistry.installed()` (or reuse `plugins()`) backs the resolver. Surfacers stop calling `reg.enabled()` and instead filter installed plugins through `effective_active_ids(thread_id)` (§2).

Because a new thread has no overrides, the resolver returns exactly the global default — this **is** the "inherit global default" behavior, with no snapshot to go stale.

### 2. Enforcement — hybrid (run-time filter + MCP re-sync)

`thread_id` is reachable at every needed point: `RunnableConfig["configurable"]["thread_id"]`, `HookContext.config["thread_id"]`, `session.thread_id` / `runner.thread_id`.

| Surface | Mechanism | Location |
|---|---|---|
| **Hooks** | `enabled_plugin_hook_specs` wraps each plugin hook's callable in a gate that returns `HookDecision.allow()` (no-op) when its owning plugin ∉ `effective_active_ids(ctx.config["thread_id"])`. All plugin hooks stay registered once in `build_graph`; **no graph rebuild** on switch. | `ziro/plugins/discovery.py` + `ziro/hooks/callables.py` |
| **Skills** | Index stays global (union of all installed plugins' skill roots). `search_skills` / `load_skill_ref` drop any hit whose owning plugin ∉ the thread's active set, using a `skill_root → plugin_id` map from `enabled_plugin_skill_roots`. Native (non-plugin) skills always pass. `thread_id` comes from the injected config already used for `scoped_skills`. | `ziro/rag/retriever.py` |
| **Subagents** | Plugin-provided subagents are filtered out of the spawnable list and rejected at `spawn_subagent` when their plugin ∉ the thread's active set. | subagent enumeration + `spawn_subagent` tool |
| **Prompt-macros** | The registry holds the union. On dispatch of `#<plugin>:<cmd>` (or `/…`), if the plugin ∉ the current thread's active set, decline with a one-line hint ("plugin `<id>` is not active in this thread — `/plugins enable <id>`") instead of expanding the macro. | `app/commands/` macro dispatch (`session.thread_id` known) |
| **MCP** | Stateful — re-synced, not filtered. On thread switch / toggle, recompute the thread's active plugin MCP servers and call `mcp_manager.sync_servers(...)` to connect/disconnect the delta, reusing the existing hot-load path scoped to the thread's set. | `ChatSession` / `TurnRunner` switch + toggle paths |

Only MCP does real work on a switch; the other four gate live per turn, so **thread switches stay light**.

### 3. Commands, panel, and the global default

- **In-session toggle → thread override.** `_plugins` (`app/commands/builtins.py`) `enable|disable` and the TUI **PluginPanel** `_apply(plugin_id, enable)` call `set_thread_plugin(session.thread_id, id, want)`, then run a **thread-scoped re-surface**: `mcp_manager.sync_servers(...)` for the new MCP delta + a sidebar refresh (§4). They no longer call `discovery.set_plugin_enabled` (which mutated global state + the shared registry). Skills/subagents/macros/hooks need no re-surface — they gate live.
- **PluginPanel display** reads the current thread's effective set (`effective_active_ids(session.thread_id)`) to show each plugin's on/off, so the panel reflects *this thread*.
- **Global default is out-of-band.** A plugin defaults on at **install** (unchanged). The **headless `ziro plugin enable/disable` CLI** (no thread context) continues to edit the global `plugins_state.json` — that is now explicitly "the default new threads inherit." In-session commands never touch it.
- **Thread switch.** `ChatSession.switch_thread` / `TurnRunner.switch_thread` (and `new_thread`), after setting `thread_id`, recompute the effective set, `sync_servers` MCP, and refresh the sidebar. No graph rebuild is added.

### 4. "Active plugins" sidebar section

- **Store:** `UIStore` gains `active_plugins: reactive[list] = reactive(list)` beside `active_tools` (`app/tui/store.py`).
- **Message:** a dedicated `PluginsChanged(active_plugins: list[str])` in `app/tui/messages.py` (plugins do not ride the graph stream, so this is separate from `StateChanged`). The App handler `on_plugins_changed` folds it into `self.store.active_plugins`.
- **Render:** `SidePane._bind_store` adds `self.watch(store, "active_plugins", _repaint, init=False)`; `update_state` gains a third block — header `Active plugins`, then `  - <name>` per active plugin, `  (none)` when empty — mirroring the Active tools block. `SidePane.update_state` signature and the initial `update_state([], [], [])` call in `app.py` grow one argument.
- **Population:** a small `_refresh_plugin_sidebar()` on the App computes `sorted(effective_active_ids(current_thread))` mapped to display names and posts `PluginsChanged`. Called on: engine attach, thread switch, plugin toggle, and plugin install/remove.

### 5. Edge cases, concurrency, migration

- **Migration:** none. Absence of a `plugins` key means "inherit global default." It does **not** trip the flavour `.bak` legacy migration in `_migrate_legacy_index` (that keys specifically on a missing `flavour` key, which every current-version write still sets).
- **Concurrency:** the shared `_REGISTRY` remains the installed-plugins union; per-thread activation is layered via the resolver, never by mutating `Plugin.enabled`. Safe with the F13 queue worker and concurrent subagent threads.
- **Subagents:** child (`::`) threads are never indexed, so the resolver would fall to global default. Instead, the parent's effective active-set is threaded into the child `RunnableConfig` so a child inherits the **parent thread's** activation (the child is part of the same task), keeping the F09 rights-intersection intact.
- **REPL:** thread-scoped activation applies (`/plugins` toggles per thread); there is simply no side pane to render.

## Testing

- **Unit — resolver:** override wins over global; global wins over installed-on; `None`/legacy thread ⇒ pure global; a globally-off plugin turned on in a thread is active only there.
- **Unit — threads_index:** `set_thread_plugin`/`thread_plugin_overrides` round-trip; namespaced-id guard; a `plugins`-less entry does not trigger legacy migration.
- **Unit — hook gate:** wrapped plugin hook no-ops (`allow`) when inactive for `ctx.config["thread_id"]`, runs when active.
- **Unit — skills/macros/subagents:** `search_skills` drops inactive-plugin hits and keeps native + active; macro dispatch declines an inactive plugin's command; the spawnable subagent list excludes inactive plugins.
- **Unit — MCP:** switch/toggle calls `sync_servers` with the correct connect/disconnect delta (mock manager).
- **TUI:** snapshot of the new "Active plugins" section (active list + `(none)`); it updates on toggle and on thread switch (`PluginsChanged` folded into the store → `SidePane` repaint).

## Key files

- `ziro/state/threads_index.py` — `set_thread_plugin` / `thread_plugin_overrides` (+ `plugins` field).
- `ziro/plugins/discovery.py` — `effective_active_ids(thread_id)` resolver; surfacers filter installed plugins by it; hook specs wrapped with the thread gate; `PluginRegistry.installed()`.
- `ziro/hooks/callables.py` — thread-gate wrapper support for plugin hooks.
- `ziro/rag/retriever.py` — skill-search filter by the thread's active set (skill-root→plugin map).
- subagent enumeration + `spawn_subagent` — filter/reject inactive-plugin children; thread the parent active-set into child config.
- `app/commands/builtins.py` (`_plugins`) + macro dispatch + `app/commands/session.py` (`ChatSession.switch_thread`, toggle) — thread-scoped writes + MCP re-sync + sidebar refresh.
- `ziro/runtime/runner.py` (`TurnRunner.switch_thread`/`new_thread`) — same thread-scoped re-surface.
- `app/tui/store.py` / `messages.py` / `widgets.py` / `app.py` — `active_plugins` field, `PluginsChanged` message, `SidePane` third section, `_refresh_plugin_sidebar()`.
- `app/tui/plugin_panel.py` — thread-scoped toggle + on/off display from `effective_active_ids(session.thread_id)`.
