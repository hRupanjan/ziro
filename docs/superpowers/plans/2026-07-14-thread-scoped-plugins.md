# Thread-Scoped Plugin Activation + "Active plugins" Sidebar — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Make plugin activation a per-thread decision (a new thread inherits the global default; in-session toggles override only that thread) and show the current thread's active plugins in the TUI side pane.

**Architecture:** Per-thread overrides live on the `threads.json` entry; a resolver `effective_active_ids(thread_id)` computes activation (override → global default → installed-on). Surfacers expose the **union of all installed plugins** (tagged by plugin id) and activation is enforced at the point of use — hooks/skills/subagents/macros gate live per turn off the active `thread_id`; MCP (live processes) is re-synced on switch/toggle. The side pane gains an "Active plugins" section fed by a dedicated `PluginsChanged` message.

**Tech Stack:** Python 3.12, LangGraph, Textual TUI, pydantic, pytest.

## Global Constraints

- **Import-light:** `ziro/plugins/`, `ziro/state/threads_index.py`, and `app/onboarding/*` must stay torch-free and config-free (no `import app.core.config` / `ziro.core.config` at module load). Use function-local imports for anything heavier.
- **Never-raise surfacing:** every plugin surfacer and hot-load step is best-effort — a parse/IO failure returns `[]`/`{}`/no-op, never an exception that breaks a turn or startup.
- **Namespaced ids are never indexed:** thread helpers skip any `thread_id` containing `"::"` (subagent/job threads), exactly like `set_thread_llm`.
- **Global default is the fallback, not a snapshot:** a thread with no override for plugin `X` follows the live `plugins_state.json` value (default `True` when absent).
- **In-session toggles are thread-only:** `/plugins enable|disable` and the TUI PluginPanel must NOT call `discovery.set_plugin_enabled` (global) anymore. The global default changes only via install and the headless `ziro plugin enable/disable` CLI.
- **Plugin id vs label:** a plugin's canonical id is `p.id` (e.g. `cc/ralph-loop`); its short label is `p.id.rsplit("/", 1)[-1]` (e.g. `ralph-loop`). Overrides/resolver key on `p.id`; the sidebar shows short labels.
- **Trust unchanged:** plugin hooks and stdio MCP still require `trust.plugin_dangerous_allowed(...)`; thread-scoping never widens trust.

---

## Phase A — State model & resolver

### Task A1: Per-thread plugin overrides in the thread index

**Files:**
- Modify: `packages/ziro-core/src/ziro/state/threads_index.py` (add two functions after `thread_llm`, line 125)
- Test: `tests/test_threads_index_plugins.py` (create)

**Interfaces:**
- Produces:
  - `set_thread_plugin(thread_id: str, plugin_id: str, active: bool) -> None`
  - `thread_plugin_overrides(thread_id: str) -> dict[str, bool]`

- [ ] **Step 1: Write the failing test**

Create `tests/test_threads_index_plugins.py`:

```python
from ziro.state import threads_index as ti


def _isolate(tmp_path, monkeypatch):
    monkeypatch.setattr(ti, "index_path", lambda: tmp_path / "threads.json")


def test_overrides_empty_when_unset(tmp_path, monkeypatch):
    _isolate(tmp_path, monkeypatch)
    assert ti.thread_plugin_overrides("u_default_abcd1234") == {}


def test_set_and_read_override_roundtrip(tmp_path, monkeypatch):
    _isolate(tmp_path, monkeypatch)
    ti.set_thread_plugin("u_default_abcd1234", "cc/ralph-loop", True)
    ti.set_thread_plugin("u_default_abcd1234", "cc/caveman", False)
    assert ti.thread_plugin_overrides("u_default_abcd1234") == {
        "cc/ralph-loop": True, "cc/caveman": False,
    }


def test_overrides_are_per_thread(tmp_path, monkeypatch):
    _isolate(tmp_path, monkeypatch)
    ti.set_thread_plugin("u_default_aaaaaaaa", "cc/x", True)
    assert ti.thread_plugin_overrides("u_default_bbbbbbbb") == {}


def test_namespaced_thread_never_indexed(tmp_path, monkeypatch):
    _isolate(tmp_path, monkeypatch)
    ti.set_thread_plugin("run-1::sub::scout::0", "cc/x", True)
    assert ti.thread_plugin_overrides("run-1::sub::scout::0") == {}
    assert not (tmp_path / "threads.json").exists()


def test_plugins_key_does_not_trip_flavour_migration(tmp_path, monkeypatch):
    # A `plugins`-carrying entry still has the `flavour` key, so it is NOT legacy.
    _isolate(tmp_path, monkeypatch)
    ti.set_thread_plugin("u_default_cccccccc", "cc/x", True)
    ti._migrate_legacy_index()
    assert not (tmp_path / "threads.json.pre-flavour.bak").exists()
```

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/test_threads_index_plugins.py -v`
Expected: FAIL with `AttributeError: module 'ziro.state.threads_index' has no attribute 'set_thread_plugin'`

- [ ] **Step 3: Write minimal implementation**

In `packages/ziro-core/src/ziro/state/threads_index.py`, insert after `thread_llm` (after line 125):

```python
def set_thread_plugin(thread_id: str, plugin_id: str, active: bool) -> None:
    """Persist ONE per-thread plugin activation override (thread-scoped plugins).
    Only the plugins a thread explicitly toggled are stored; unset plugins fall
    through to the global default at resolve time. Creates a minimal, flavour-aware
    entry when the toggle precedes the thread's first turn (mirrors set_thread_llm).
    Namespaced ids are never indexed. Best-effort atomic write; never raises."""
    if "::" in thread_id:
        return
    idx = load_index()
    entry = idx.setdefault(thread_id, {
        "user": "", "agent": "", "title": "", "created_at": monotonic_now(),
        "last_at": monotonic_now(), "title_source": "fallback", "flavour": None,
    })
    plugins = entry.setdefault("plugins", {})
    if not isinstance(plugins, dict):
        plugins = {}
        entry["plugins"] = plugins
    plugins[plugin_id] = bool(active)
    atomic_write_json(index_path(), idx)


def thread_plugin_overrides(thread_id: str) -> dict[str, bool]:
    """A thread's explicit ``{plugin_id: active}`` overrides, or ``{}`` when unset/
    legacy. The resolver merges these onto the global default."""
    entry = load_index().get(thread_id)
    if not isinstance(entry, dict):
        return {}
    plugins = entry.get("plugins")
    if not isinstance(plugins, dict):
        return {}
    return {str(k): bool(v) for k, v in plugins.items()}
```

- [ ] **Step 4: Run test to verify it passes**

Run: `pytest tests/test_threads_index_plugins.py -v`
Expected: PASS (5 passed)

- [ ] **Step 5: Commit**

```bash
git add packages/ziro-core/src/ziro/state/threads_index.py tests/test_threads_index_plugins.py
git commit -m "feat(plugins): per-thread plugin activation overrides in threads.json"
```

---

### Task A2: The activation resolver + config helper + labels

**Files:**
- Modify: `packages/ziro-core/src/ziro/plugins/discovery.py` (add resolver block after `set_plugin_enabled`, line 428)
- Test: `tests/test_plugin_resolver.py` (create)

**Interfaces:**
- Consumes: `PluginRegistry.plugins()` (registry.py:16), `load_enabled_state()` (discovery.py:37), `thread_plugin_overrides` (Task A1).
- Produces:
  - `effective_active_ids(thread_id: str | None) -> set[str]`
  - `active_ids_from_configurable(configurable: dict | None) -> set[str]`
  - `active_plugin_labels(thread_id: str | None) -> list[str]`
  - `_surface_plugins() -> list[Plugin]` (internal; all installed)

- [ ] **Step 1: Write the failing test**

Create `tests/test_plugin_resolver.py`:

```python
import ziro.plugins.discovery as disc
from ziro.plugins.models import Plugin
from ziro.plugins.registry import PluginRegistry


def _reg(*ids):
    reg = PluginRegistry()
    for pid in ids:
        reg.add(Plugin(id=pid, name=pid.rsplit("/", 1)[-1]))
    return reg


def _patch(monkeypatch, reg, global_state, overrides):
    monkeypatch.setattr(disc, "_REGISTRY", reg)
    monkeypatch.setattr(disc, "load_enabled_state", lambda: dict(global_state))
    monkeypatch.setattr(disc, "thread_plugin_overrides", lambda tid: dict(overrides))


def test_installed_default_on(monkeypatch):
    _patch(monkeypatch, _reg("cc/a", "cc/b"), {}, {})
    assert disc.effective_active_ids("t1") == {"cc/a", "cc/b"}


def test_global_default_off_excluded(monkeypatch):
    _patch(monkeypatch, _reg("cc/a", "cc/b"), {"cc/b": False}, {})
    assert disc.effective_active_ids("t1") == {"cc/a"}


def test_thread_override_wins_over_global(monkeypatch):
    # b globally off but turned ON in this thread; a globally on but turned OFF.
    _patch(monkeypatch, _reg("cc/a", "cc/b"), {"cc/b": False}, {"cc/b": True, "cc/a": False})
    assert disc.effective_active_ids("t1") == {"cc/b"}


def test_none_thread_falls_to_global(monkeypatch):
    _patch(monkeypatch, _reg("cc/a", "cc/b"), {"cc/a": False}, {"should": "be ignored"})
    # thread_plugin_overrides is only consulted for a real id; None → global only.
    monkeypatch.setattr(disc, "thread_plugin_overrides", lambda tid: {})
    assert disc.effective_active_ids(None) == {"cc/b"}


def test_active_ids_from_configurable_explicit_wins(monkeypatch):
    _patch(monkeypatch, _reg("cc/a", "cc/b"), {}, {})
    assert disc.active_ids_from_configurable({"plugin_active_ids": ["cc/a"]}) == {"cc/a"}


def test_active_ids_from_configurable_falls_to_thread(monkeypatch):
    _patch(monkeypatch, _reg("cc/a", "cc/b"), {"cc/b": False}, {})
    assert disc.active_ids_from_configurable({"thread_id": "t1"}) == {"cc/a"}


def test_active_plugin_labels_short_and_sorted(monkeypatch):
    _patch(monkeypatch, _reg("cc/ralph-loop", "mkt/caveman"), {"mkt/caveman": False}, {})
    assert disc.active_plugin_labels("t1") == ["ralph-loop"]
```

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/test_plugin_resolver.py -v`
Expected: FAIL with `AttributeError: module 'ziro.plugins.discovery' has no attribute 'effective_active_ids'`

- [ ] **Step 3: Write minimal implementation**

In `packages/ziro-core/src/ziro/plugins/discovery.py`, append after `set_plugin_enabled` (after line 428):

```python
# --- thread-scoped activation (per-thread plugins) --------------------------

def _surface_plugins() -> list["Plugin"]:
    """Plugins whose components are ELIGIBLE to surface = every installed plugin.
    Activation is decided per-thread at the point of use (``effective_active_ids``),
    not here — so a plugin that is globally-off but turned ON in one thread is still
    surfaced (and gated live). Was ``reg.enabled()``. ``_REGISTRY is None`` → []."""
    reg = _REGISTRY
    return reg.plugins() if reg is not None else []


def effective_active_ids(thread_id: str | None) -> set[str]:
    """The set of plugin ids ACTIVE for ``thread_id``. Precedence per installed
    plugin: thread override → global default (``plugins_state.json``) → installed-on
    (True). ``thread_id`` None/legacy ⇒ pure global default. Builds the registry if
    needed so a fresh process resolves correctly."""
    get_registry()
    overrides = thread_plugin_overrides(thread_id) if thread_id else {}
    global_state = load_enabled_state()
    out: set[str] = set()
    for p in _surface_plugins():
        if p.id in overrides:
            active = overrides[p.id]
        else:
            active = global_state.get(p.id, True)
        if active:
            out.add(p.id)
    return out


def active_ids_from_configurable(configurable: dict | None) -> set[str]:
    """The active set for a run, from its ``RunnableConfig`` configurable subset.
    An explicit ``plugin_active_ids`` (set by the subagent orchestrator so a child
    inherits its parent thread's set) wins; otherwise resolve from ``thread_id``."""
    cfg = configurable or {}
    explicit = cfg.get("plugin_active_ids")
    if explicit is not None:
        return {str(x) for x in explicit}
    return effective_active_ids(cfg.get("thread_id"))


def active_plugin_labels(thread_id: str | None) -> list[str]:
    """Short labels (``p.id`` last segment) of the plugins active for ``thread_id``,
    sorted — what the TUI side pane lists."""
    active = effective_active_ids(thread_id)
    return sorted(p.id.rsplit("/", 1)[-1] for p in _surface_plugins() if p.id in active)
```

Add the import at the top of the file (after line 23):

```python
from ziro.state.threads_index import thread_plugin_overrides
```

- [ ] **Step 4: Run test to verify it passes**

Run: `pytest tests/test_plugin_resolver.py -v`
Expected: PASS (7 passed)

- [ ] **Step 5: Commit**

```bash
git add packages/ziro-core/src/ziro/plugins/discovery.py tests/test_plugin_resolver.py
git commit -m "feat(plugins): effective_active_ids resolver + config/label helpers"
```

---

## Phase B — Surfacers: union + point-of-use gating

### Task B1: Skills — surface the union, filter search by active set

**Files:**
- Modify: `packages/ziro-core/src/ziro/plugins/discovery.py` (`enabled_plugin_skill_roots` 191-206; add `plugin_skill_owners`)
- Modify: `packages/ziro-core/src/ziro/rag/retriever.py` (`_skill_roots` 26-31; `search_skills` 154-202)
- Test: `tests/test_plugin_skill_scope.py` (create)

**Interfaces:**
- Consumes: `_surface_plugins`, `active_ids_from_configurable` (A2), `_plugin_dir` (discovery.py:183).
- Produces: `plugin_skill_owners() -> dict[str, str]` (`skill_name → plugin_id`).

- [ ] **Step 1: Write the failing test**

Create `tests/test_plugin_skill_scope.py`:

```python
import ziro.plugins.discovery as disc
from ziro.plugins.models import Plugin, PluginSource
from ziro.plugins.registry import PluginRegistry


def _plugin_with_skill(tmp_path, pid, skill_name):
    root = tmp_path / pid.replace("/", "_")
    (root / "skills" / skill_name).mkdir(parents=True)
    return Plugin(id=pid, name=pid.rsplit("/", 1)[-1],
                  source=PluginSource(kind="local", locator=str(root)))


def test_plugin_skill_owners_maps_name_to_id(tmp_path, monkeypatch):
    reg = PluginRegistry()
    reg.add(_plugin_with_skill(tmp_path, "cc/ralph-loop", "ralph-loop"))
    monkeypatch.setattr(disc, "_REGISTRY", reg)
    assert disc.plugin_skill_owners() == {"ralph-loop": "cc/ralph-loop"}


def test_skill_roots_include_globally_off_plugin(tmp_path, monkeypatch):
    # union: a globally-off plugin's skill dir is still a root (gated at search time).
    p = _plugin_with_skill(tmp_path, "cc/off", "off-skill")
    p.enabled = False
    reg = PluginRegistry()
    reg.add(p)
    monkeypatch.setattr(disc, "_REGISTRY", reg)
    roots = [str(r) for r in disc.enabled_plugin_skill_roots()]
    assert any("off" in r for r in roots)
```

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/test_plugin_skill_scope.py -v`
Expected: FAIL with `AttributeError: ... has no attribute 'plugin_skill_owners'`

- [ ] **Step 3: Write minimal implementation**

In `discovery.py`, change `enabled_plugin_skill_roots` (line 202) to iterate the union — replace `for p in reg.enabled():` with `for p in _surface_plugins():` and drop the `reg is None` early-return in favor of `_surface_plugins()` (which already handles None). The function body becomes:

```python
def enabled_plugin_skill_roots() -> list[Path]:
    """The ``skills/`` dirs of every INSTALLED plugin (the union — activation is
    gated per-thread at search time, F-thread-plugins). Registry order; ``_REGISTRY``
    None → []."""
    out: list[Path] = []
    for p in _surface_plugins():
        base = _plugin_dir(p)
        if base is not None and (base / "skills").is_dir():
            out.append(base / "skills")
    return out
```

Then add, right after it:

```python
def plugin_skill_owners() -> dict[str, str]:
    """``{skill_name: plugin_id}`` for every installed plugin's ``skills/<name>/``
    dir — used to gate skill search by the thread's active set. Native skills are
    absent from this map (always allowed). Registry order; later wins a name clash."""
    out: dict[str, str] = {}
    for p in _surface_plugins():
        base = _plugin_dir(p)
        skills_dir = base / "skills" if base is not None else None
        if skills_dir is None or not skills_dir.is_dir():
            continue
        for child in skills_dir.iterdir():
            if child.is_dir() and not child.name.startswith("."):
                out[child.name] = p.id
    return out
```

In `retriever.py`, update `_skill_roots` docstring reference is fine (already calls `enabled_plugin_skill_roots`). Add a filter in `search_skills`. After the `scope`/`results` block resolves `results` (line 180, before building `content`), insert:

```python
        results = _filter_plugin_skills(results, config)
        if not results:
            return "No relevant skills found for this query."
```

And add the helper near `_scoped_skills` (after line 136):

```python
def _plugin_active_ids(config: Optional[RunnableConfig]) -> Optional[set[str]]:
    """The active plugin-id set for this run, or None when there are no plugin
    skills at all (skip filtering entirely)."""
    from ziro.plugins.discovery import active_ids_from_configurable, plugin_skill_owners

    if not plugin_skill_owners():
        return None
    configurable = (config or {}).get("configurable", {}) or {}
    return active_ids_from_configurable(configurable)


def _filter_plugin_skills(results: list, config: Optional[RunnableConfig]) -> list:
    """Drop hits whose owning plugin is inactive for this thread. Native skills
    (not owned by any plugin) always pass."""
    from ziro.plugins.discovery import plugin_skill_owners

    active = _plugin_active_ids(config)
    if active is None:
        return results
    owners = plugin_skill_owners()
    kept = []
    for d in results:
        name = d.metadata.get("skill_name", "")
        owner = owners.get(name)
        if owner is None or owner in active:
            kept.append(d)
    return kept
```

- [ ] **Step 4: Run test to verify it passes**

Run: `pytest tests/test_plugin_skill_scope.py tests/test_plugin_resolver.py -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add packages/ziro-core/src/ziro/plugins/discovery.py packages/ziro-core/src/ziro/rag/retriever.py tests/test_plugin_skill_scope.py
git commit -m "feat(plugins): surface union of plugin skills, filter search by thread"
```

---

### Task B2: Hooks — tag plugin hooks and gate them per thread at run time

**Files:**
- Modify: `packages/ziro-core/src/ziro/hooks/models.py` (`HookSpec`, add `plugin_id`)
- Modify: `packages/ziro-core/src/ziro/hooks/registry.py` (`Hook.invoke`, gate)
- Modify: `packages/ziro-core/src/ziro/plugins/discovery.py` (`enabled_plugin_hook_specs` 361-404: union + set `plugin_id`)
- Test: `tests/test_plugin_hook_gate.py` (create)

**Interfaces:**
- Consumes: `active_ids_from_configurable` (A2), `HookContext.config` (models.py:69).
- Produces: `HookSpec.plugin_id: str | None`.

- [ ] **Step 1: Write the failing test**

Create `tests/test_plugin_hook_gate.py`:

```python
import ziro.plugins.discovery as disc
from ziro.hooks.models import HookContext, HookEvent, HookSpec
from ziro.hooks.registry import Hook


def _ctx(thread_id):
    return HookContext(event=HookEvent.pre_turn, state={},
                       config={"thread_id": thread_id})


def test_plugin_hook_noops_when_inactive(monkeypatch):
    monkeypatch.setattr(disc, "effective_active_ids", lambda tid: set())
    calls = []
    spec = HookSpec(name="cc/x:UserPromptSubmit:0", event=HookEvent.pre_turn,
                    python="tests.test_plugin_hook_gate:_record", plugin_id="cc/x")
    globals()["_record"] = lambda ctx: calls.append(1)
    hook = Hook(spec)
    out = hook.invoke(_ctx("t1"))
    assert out.verb == "allow"
    assert calls == []  # gated: the underlying callable never ran


def test_plugin_hook_runs_when_active(monkeypatch):
    monkeypatch.setattr(disc, "effective_active_ids", lambda tid: {"cc/x"})
    calls = []
    globals()["_record2"] = lambda ctx: calls.append(1)
    spec = HookSpec(name="cc/x:UserPromptSubmit:0", event=HookEvent.pre_turn,
                    python="tests.test_plugin_hook_gate:_record2", plugin_id="cc/x")
    Hook(spec).invoke(_ctx("t1"))
    assert calls == [1]


def test_native_hook_never_gated(monkeypatch):
    monkeypatch.setattr(disc, "effective_active_ids", lambda tid: set())
    calls = []
    globals()["_record3"] = lambda ctx: calls.append(1)
    spec = HookSpec(name="native", event=HookEvent.pre_turn,
                    python="tests.test_plugin_hook_gate:_record3")  # no plugin_id
    Hook(spec).invoke(_ctx("t1"))
    assert calls == [1]
```

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/test_plugin_hook_gate.py -v`
Expected: FAIL (`HookSpec` has no field `plugin_id` → pydantic ValidationError)

- [ ] **Step 3: Write minimal implementation**

In `hooks/models.py`, add to `HookSpec` (after line 53, `stdin`):

```python
    # Thread-scoped plugins: set for a plugin-surfaced hook so the runner can no-op
    # it when its owning plugin is inactive for the current thread. None → native
    # hook (never gated).
    plugin_id: str | None = None
```

In `hooks/registry.py`, change `Hook.invoke` (line 40) to gate first:

```python
    def invoke(self, ctx: HookContext) -> HookDecision:
        if self.spec.plugin_id and not self._plugin_active(ctx):
            return HookDecision.allow()  # plugin inactive for this thread → no-op
        try:
            return self._fn(ctx)
        except Exception as exc:  # a buggy hook must never crash a turn
            return HookDecision(verb=self.spec.on_error, reason=f"hook error: {exc}")

    def _plugin_active(self, ctx: HookContext) -> bool:
        try:
            from ziro.plugins.discovery import active_ids_from_configurable

            return self.spec.plugin_id in active_ids_from_configurable(ctx.config)
        except Exception:  # noqa: BLE001 — never let gating crash a turn
            return True  # fail-open: a gate error must not silently kill a hook
```

In `discovery.py`, `enabled_plugin_hook_specs`: change `for p in reg.enabled():` (line 376) to `for p in _surface_plugins():`, drop the `reg is None` early return (use `_surface_plugins()`), and add `plugin_id=p.id` to the `HookSpec(...)` call (after `on_error="allow",`, line 401). The trust gate stays exactly as is. The head becomes:

```python
    from ziro.core import trust
    from ziro.hooks.models import HookEvent, HookSpec

    out: list = []
    for p in _surface_plugins():
        base = _plugin_dir(p)
        if base is None:
            continue
        if not trust.plugin_dangerous_allowed(p.id, base, headless=headless):
            continue  # untrusted third-party shell → inert
        ...
                on_error="allow",  # a third-party hook must never hard-block a turn
                plugin_id=p.id,
            ))
```

- [ ] **Step 4: Run test to verify it passes**

Run: `pytest tests/test_plugin_hook_gate.py -v`
Expected: PASS (3 passed)

- [ ] **Step 5: Commit**

```bash
git add packages/ziro-core/src/ziro/hooks/models.py packages/ziro-core/src/ziro/hooks/registry.py packages/ziro-core/src/ziro/plugins/discovery.py tests/test_plugin_hook_gate.py
git commit -m "feat(plugins): tag plugin hooks with plugin_id, gate per thread at run time"
```

---

### Task B3: Prompt-macros — register the union, decline inactive plugins at dispatch

**Files:**
- Modify: `packages/ziro-core/src/ziro/plugins/discovery.py` (`enabled_plugin_command_specs` 249-274: union + 4-tuple with `plugin_id`)
- Modify: `app/commands/prompt_macros.py` (`make_prompt_command` 90-116, `register_plugin_prompt_commands` 119-142)
- Test: `tests/test_plugin_macro_gate.py` (create)

**Interfaces:**
- Consumes: `_surface_plugins`, `effective_active_ids` (A2), `ChatSession.thread_id` (session.py:72).
- Produces: `enabled_plugin_command_specs() -> list[tuple[str, str, str, str]]` (id, template, description, **plugin_id**); `make_prompt_command(name, template, description, plugin_id)`.

- [ ] **Step 1: Write the failing test**

Create `tests/test_plugin_macro_gate.py`:

```python
import types

import ziro.plugins.discovery as disc
from app.commands.prompt_macros import make_prompt_command


class _Console:
    def __init__(self):
        self.lines = []
    def print(self, *a, **k):
        self.lines.append(" ".join(str(x) for x in a))


def _session(thread_id="t1"):
    return types.SimpleNamespace(thread_id=thread_id, pending_human=None)


def test_macro_declined_when_plugin_inactive(monkeypatch):
    monkeypatch.setattr(disc, "effective_active_ids", lambda tid: set())
    cmd = make_prompt_command("ralph-loop:cancel", "do $ARGUMENTS", "", "cc/ralph-loop")
    s = _session()
    cmd.handler(s, "now", _Console())
    assert s.pending_human is None  # never queued a turn


def test_macro_runs_when_plugin_active(monkeypatch):
    monkeypatch.setattr(disc, "effective_active_ids", lambda tid: {"cc/ralph-loop"})
    cmd = make_prompt_command("ralph-loop:cancel", "do $ARGUMENTS", "", "cc/ralph-loop")
    s = _session()
    cmd.handler(s, "now", _Console())
    assert s.pending_human is not None
    assert "do now" in s.pending_human.content
```

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/test_plugin_macro_gate.py -v`
Expected: FAIL with `TypeError: make_prompt_command() takes 3 positional arguments but 4 were given`

- [ ] **Step 3: Write minimal implementation**

In `discovery.py`, `enabled_plugin_command_specs`: change `for p in reg.enabled():` (line 263) to `for p in _surface_plugins():`, drop the `reg is None` early return, change the return type to a 4-tuple, and append `p.id`:

```python
def enabled_plugin_command_specs() -> list[tuple[str, str, str, str]]:
    """``(namespaced_id, template, description, plugin_id)`` for every INSTALLED
    plugin's ``commands/*.md`` (the union — activation is gated per-thread at dispatch,
    F-thread-plugins). ``_REGISTRY`` None → []. ``!bash`` forms stripped as before."""
    out: list[tuple[str, str, str, str]] = []
    for p in _surface_plugins():
        ns = p.id.rsplit("/", 1)[-1].lower()
        for comp in p.components:
            if comp.kind != "command":
                continue
            template = _strip_shell_blocks(str(comp.payload.get("template", "")))
            description = str(comp.payload.get("description", ""))
            out.append((f"{ns}:{comp.name.lower()}", template, description, p.id))
    return out
```

In `prompt_macros.py`, update `make_prompt_command` to take `plugin_id` and gate in `_handler` (replace lines 90-116):

```python
def make_prompt_command(name: str, template: str, description: str,
                        plugin_id: str) -> Command:
    """Build a ``Command`` that expands ``template`` and queues the turn on
    ``session.pending_human``. Thread-scoped plugins: the macro is DECLINED (no turn
    queued) when its owning plugin is inactive for the session's current thread."""
    help_text = (description or "plugin prompt macro").strip().splitlines()[0][:80]

    def _handler(session: "ChatSession", arg: str, console: "Console") -> CommandResult:
        from langchain_core.messages import HumanMessage

        from ziro.plugins.discovery import effective_active_ids

        if plugin_id not in effective_active_ids(getattr(session, "thread_id", None)):
            console.print(
                f"[yellow]Plugin '{plugin_id}' is not active in this thread. "
                f"Enable it with /plugins enable {plugin_id}[/yellow]"
            )
            return CommandResult()
        expanded = expand_template(template, arg)
        session.pending_human = HumanMessage(
            content=expanded,
            additional_kwargs={"ziro_plugin_command": name, "ziro_plugin_args": arg},
        )
        return CommandResult()

    return Command(
        name=name,
        help=help_text,
        handler=_handler,
        usage=f"/{name} [args]",
        category="tools",
        source="plugin",
    )
```

In `register_plugin_prompt_commands` (line 137), unpack the 4-tuple:

```python
    for name, template, description, plugin_id in specs:
        if registry.get(name) is not None:
            continue  # control/native/earlier plugin wins the exact-name clash
        registry.register(make_prompt_command(name, template, description, plugin_id))
        added += 1
```

- [ ] **Step 4: Run test to verify it passes**

Run: `pytest tests/test_plugin_macro_gate.py -v`
Expected: PASS (2 passed)

- [ ] **Step 5: Commit**

```bash
git add packages/ziro-core/src/ziro/plugins/discovery.py app/commands/prompt_macros.py tests/test_plugin_macro_gate.py
git commit -m "feat(plugins): register union of plugin macros, decline inactive at dispatch"
```

---

### Task B4: Subagents — surface the union, gate spawns, inherit parent's set

**Files:**
- Modify: `packages/ziro-core/src/ziro/plugins/discovery.py` (`enabled_plugin_agent_specs` 209-232: union; add `plugin_subagent_owners`)
- Modify: `packages/ziro-core/src/ziro/subagents/tool.py` (`spawn_subagent` / `dispatch_subagents` gate)
- Modify: `packages/ziro-core/src/ziro/subagents/orchestrator.py` (child_config: add `plugin_active_ids`, line 344-355)
- Test: `tests/test_plugin_subagent_gate.py` (create)

**Interfaces:**
- Consumes: `_surface_plugins`, `active_ids_from_configurable` (A2).
- Produces: `plugin_subagent_owners() -> dict[str, str]` (`subagent_id → plugin_id`).

- [ ] **Step 1: Write the failing test**

Create `tests/test_plugin_subagent_gate.py`:

```python
from pathlib import Path

import ziro.plugins.discovery as disc
from ziro.plugins.models import Plugin, PluginComponent, PluginSource
from ziro.plugins.registry import PluginRegistry


def _plugin_with_agent(tmp_path, pid, agent_name):
    root = tmp_path / pid.replace("/", "_")
    (root / "agents").mkdir(parents=True)
    (root / "agents" / f"{agent_name}.md").write_text("# body", encoding="utf-8")
    return Plugin(
        id=pid, name=pid.rsplit("/", 1)[-1],
        source=PluginSource(kind="local", locator=str(root)),
        components=[PluginComponent(kind="agent", name=agent_name,
                                    path=f"agents/{agent_name}.md")],
    )


def test_owners_map_and_union(tmp_path, monkeypatch):
    p = _plugin_with_agent(tmp_path, "cc/caveman", "cs-caveman-mode")
    p.enabled = False  # globally off, still surfaced (union)
    reg = PluginRegistry()
    reg.add(p)
    monkeypatch.setattr(disc, "_REGISTRY", reg)
    specs = disc.enabled_plugin_agent_specs()
    assert any(sid == "caveman:cs-caveman-mode" for sid, _ in specs)
    assert disc.plugin_subagent_owners() == {"caveman:cs-caveman-mode": "cc/caveman"}
```

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/test_plugin_subagent_gate.py -v`
Expected: FAIL with `AttributeError: ... has no attribute 'plugin_subagent_owners'`

- [ ] **Step 3: Write minimal implementation**

In `discovery.py`, `enabled_plugin_agent_specs`: change `for p in reg.enabled():` (line 218) to `for p in _surface_plugins():`, drop the `reg is None` early return. Then add after it:

```python
def plugin_subagent_owners() -> dict[str, str]:
    """``{namespaced_subagent_id: plugin_id}`` for every installed plugin's
    ``agents/*.md`` — used to gate ``spawn_subagent`` by the thread's active set."""
    out: dict[str, str] = {}
    for p in _surface_plugins():
        base = _plugin_dir(p)
        if base is None:
            continue
        ns = p.id.rsplit("/", 1)[-1]
        for comp in p.components:
            if comp.kind == "agent" and (base / comp.path).is_file():
                out[f"{ns}:{comp.name}"] = p.id
    return out
```

In `subagents/tool.py`, gate at the top of `spawn_subagent` (after the docstring, before `run_subagent`, line 70). Add a shared helper above `make_subagent_tools` (after line 52):

```python
def _plugin_gate(agent_id: str, config: RunnableConfig) -> str | None:
    """If ``agent_id`` is a plugin-owned subagent inactive for this thread, return a
    decline message; else None. Never raises (surfacing is best-effort)."""
    try:
        from ziro.plugins.discovery import (
            active_ids_from_configurable,
            plugin_subagent_owners,
        )

        owner = plugin_subagent_owners().get(agent_id)
        if owner is None:
            return None
        active = active_ids_from_configurable((config or {}).get("configurable", {}))
        if owner not in active:
            return (f"Subagent '{agent_id}' belongs to plugin '{owner}', which is not "
                    f"active in this thread (/plugins enable {owner}).")
    except Exception:  # noqa: BLE001
        return None
    return None
```

Then in `spawn_subagent`, before `run_subagent`:

```python
        gate = _plugin_gate(agent_id, config)
        if gate is not None:
            return Command(update={"messages": [ToolMessage(gate, tool_call_id=tool_call_id)]})
```

And in `dispatch_subagents`, after the `enable_parallel` guard (line 93), drop gated tasks:

```python
        blocked = [t for t in tasks if _plugin_gate(str(t.get("agent_id", "")), config)]
        if blocked:
            names = ", ".join(str(t.get("agent_id", "")) for t in blocked)
            return Command(update={"messages": [ToolMessage(
                f"These subagents are inactive plugins in this thread: {names}. "
                "Enable them with /plugins enable <id> or drop them.",
                tool_call_id=tool_call_id)]})
```

In `subagents/orchestrator.py`, thread the parent's active set into the child config — in the `child_config["configurable"]` dict (after `"scoped_skills": child_skills,`, line 350):

```python
                # Thread-scoped plugins: the child inherits the PARENT thread's active
                # set (its own `::` thread is never indexed, so the resolver couldn't
                # recover it). active_ids_from_configurable reads this first.
                "plugin_active_ids": sorted(_parent_active_ids(cfg)),
```

Add the helper near the top of `run_subagent`'s module (module-level, after imports):

```python
def _parent_active_ids(parent_configurable: dict) -> set[str]:
    from ziro.plugins.discovery import active_ids_from_configurable

    try:
        return active_ids_from_configurable(parent_configurable)
    except Exception:  # noqa: BLE001
        return set()
```

- [ ] **Step 4: Run test to verify it passes**

Run: `pytest tests/test_plugin_subagent_gate.py -v`
Expected: PASS (1 passed)

- [ ] **Step 5: Commit**

```bash
git add packages/ziro-core/src/ziro/plugins/discovery.py packages/ziro-core/src/ziro/subagents/tool.py packages/ziro-core/src/ziro/subagents/orchestrator.py tests/test_plugin_subagent_gate.py
git commit -m "feat(plugins): surface union of plugin subagents, gate spawn by thread, inherit parent set"
```

---

### Task B5: MCP — filter surfaced servers by the thread's active set

**Files:**
- Modify: `packages/ziro-core/src/ziro/plugins/discovery.py` (`enabled_plugin_mcp_servers` 298-326, `merge_plugin_mcp_servers` 329-343: add `active_ids`)
- Test: `tests/test_plugin_mcp_scope.py` (create)

**Interfaces:**
- Produces: `enabled_plugin_mcp_servers(*, headless=False, active_ids: set[str] | None = None)`; `merge_plugin_mcp_servers(mcp_config, *, headless=False, active_ids: set[str] | None = None)`.
- Note: `active_ids=None` preserves the legacy `reg.enabled()` behavior (back-compat).

- [ ] **Step 1: Write the failing test**

Create `tests/test_plugin_mcp_scope.py`:

```python
import ziro.plugins.discovery as disc
from ziro.plugins.models import Plugin, PluginComponent, PluginSource
from ziro.plugins.registry import PluginRegistry


def _mcp_plugin(tmp_path, pid):
    root = tmp_path / pid.replace("/", "_")
    root.mkdir(parents=True)
    return Plugin(
        id=pid, name=pid.rsplit("/", 1)[-1],
        source=PluginSource(kind="local", locator=str(root)),
        components=[PluginComponent(
            kind="mcp_server", name="srv", path=".mcp.json",
            payload={"config": {"url": "https://example.test/mcp"}})],
    )


def test_active_ids_filters_servers(tmp_path, monkeypatch):
    reg = PluginRegistry()
    reg.add(_mcp_plugin(tmp_path, "cc/a"))
    reg.add(_mcp_plugin(tmp_path, "cc/b"))
    monkeypatch.setattr(disc, "_REGISTRY", reg)
    got = disc.enabled_plugin_mcp_servers(active_ids={"cc/a"})
    assert list(got.keys()) == ["a:srv"]


def test_merge_active_ids(tmp_path, monkeypatch):
    reg = PluginRegistry()
    reg.add(_mcp_plugin(tmp_path, "cc/a"))
    monkeypatch.setattr(disc, "_REGISTRY", reg)
    merged = disc.merge_plugin_mcp_servers({"servers": {}}, active_ids=set())
    assert merged["servers"] == {}  # none active → nothing folded in
```

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/test_plugin_mcp_scope.py -v`
Expected: FAIL with `TypeError: enabled_plugin_mcp_servers() got an unexpected keyword argument 'active_ids'`

- [ ] **Step 3: Write minimal implementation**

In `discovery.py`, change `enabled_plugin_mcp_servers` signature (line 298) and its iteration:

```python
def enabled_plugin_mcp_servers(
    *, headless: bool = False, active_ids: set[str] | None = None,
) -> dict[str, dict]:
    """``{<plugin>:<server>: server_config}`` for plugins' ``.mcp.json``. When
    ``active_ids`` is given, only those plugin ids surface (thread-scoped); None keeps
    the legacy global ``reg.enabled()`` behavior. http/sse always safe; stdio inert
    unless trusted. ``_REGISTRY`` None → {}."""
    reg = _REGISTRY
    if reg is None:
        return {}
    from ziro.core import trust

    pool = _surface_plugins() if active_ids is not None else reg.enabled()
    out: dict[str, dict] = {}
    for p in pool:
        if active_ids is not None and p.id not in active_ids:
            continue
        base = _plugin_dir(p)
        if base is None:
            continue
        ns = p.id.rsplit("/", 1)[-1]
        for comp in p.components:
            if comp.kind != "mcp_server":
                continue
            server = _cc_mcp_to_server(comp.payload.get("config", {}))
            if server is None:
                continue
            dangerous = any(g.kind == "process_spawn" for g in comp.grants)
            if dangerous and not trust.plugin_dangerous_allowed(p.id, base, headless=headless):
                continue
            out[f"{ns}:{comp.name}"] = server
    return out
```

Change `merge_plugin_mcp_servers` (line 329) to thread `active_ids` through:

```python
def merge_plugin_mcp_servers(
    mcp_config: dict, *, headless: bool = False, active_ids: set[str] | None = None,
) -> dict:
    """Fold plugin MCP servers into ``mcp_config['servers']`` (native wins a clash).
    ``active_ids`` filters to a thread's active plugins (None → global). Never mutates
    the input."""
    get_registry()
    plugin_servers = enabled_plugin_mcp_servers(headless=headless, active_ids=active_ids)
    if not plugin_servers:
        return mcp_config
    merged = dict(mcp_config or {})
    servers = dict(merged.get("servers", {}))
    for name, cfg in plugin_servers.items():
        servers.setdefault(name, cfg)
    merged["servers"] = servers
    return merged
```

- [ ] **Step 4: Run test to verify it passes**

Run: `pytest tests/test_plugin_mcp_scope.py -v`
Expected: PASS (2 passed)

- [ ] **Step 5: Commit**

```bash
git add packages/ziro-core/src/ziro/plugins/discovery.py tests/test_plugin_mcp_scope.py
git commit -m "feat(plugins): filter surfaced MCP servers by thread active set"
```

---

## Phase C — Wiring: thread-scoped toggles + re-surface on switch

### Task C1: `/plugins enable|disable` writes a thread override + thread-scoped hot-load

**Files:**
- Modify: `app/commands/builtins.py` (`_plugins` enable/disable branch 982-992; `_plugin_hotload_coro` 693-732)
- Test: `tests/test_plugins_command_thread_scope.py` (create)

**Interfaces:**
- Consumes: `set_thread_plugin` (A1), `effective_active_ids` (A2), `ChatSession.thread_id`.

- [ ] **Step 1: Write the failing test**

Create `tests/test_plugins_command_thread_scope.py`:

```python
import types

import app.commands.builtins as b
import ziro.plugins.discovery as disc
import ziro.state.threads_index as ti


class _Console:
    def __init__(self):
        self.lines = []
    def print(self, *a, **k):
        self.lines.append(" ".join(str(x) for x in a))


def test_enable_writes_thread_override_not_global(tmp_path, monkeypatch):
    monkeypatch.setattr(ti, "index_path", lambda: tmp_path / "threads.json")
    # plugin exists in the registry
    monkeypatch.setattr(disc, "get_registry", lambda: types.SimpleNamespace(
        plugins=lambda: [types.SimpleNamespace(id="cc/ralph-loop")]))
    called_global = []
    monkeypatch.setattr(disc, "set_plugin_enabled",
                        lambda *a, **k: called_global.append(a))
    session = types.SimpleNamespace(thread_id="u_default_abcd1234", pending_coro=None)
    b._plugins(session, "enable cc/ralph-loop", _Console())
    assert ti.thread_plugin_overrides("u_default_abcd1234") == {"cc/ralph-loop": True}
    assert called_global == []  # global state untouched
    assert session.pending_coro is not None  # hot-load queued
```

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/test_plugins_command_thread_scope.py -v`
Expected: FAIL (`thread_plugin_overrides` empty — still calls `set_plugin_enabled`)

- [ ] **Step 3: Write minimal implementation**

In `builtins.py`, replace the enable/disable branch (lines 982-992) of `_plugins`:

```python
    if sub in ("enable", "disable"):
        if not rest:
            console.print("[yellow]Usage: /plugins enable|disable <id>[/yellow]")
            return CommandResult()
        want = sub == "enable"
        # Thread-scoped: write an override for THIS thread only; the global default
        # (plugins_state.json) is untouched — set it out-of-band via `ziro plugin …`.
        known = any(p.id == rest for p in discovery.get_registry().plugins())
        if not known:
            console.print(f"[yellow]No such plugin: {rest}[/yellow]")
            return CommandResult()
        from ziro.state.threads_index import set_thread_plugin

        set_thread_plugin(session.thread_id, rest, want)
        console.print(f"[green]{sub}d[/green] {rest} [dim]for this thread.[/dim]")
        session.pending_coro = _plugin_hotload_coro(session, console)
        return CommandResult()
```

In `_plugin_hotload_coro` (line 713), pass the thread's active set to the MCP merge:

```python
        if mgr is not None and prof is not None:
            from ziro.plugins.discovery import (
                effective_active_ids,
                merge_plugin_mcp_servers,
            )

            headless = not getattr(session, "interactive", True)
            active = effective_active_ids(getattr(session, "thread_id", None))
            merged = merge_plugin_mcp_servers(
                prof.load_mcp_config(), headless=headless, active_ids=active)
```

- [ ] **Step 4: Run test to verify it passes**

Run: `pytest tests/test_plugins_command_thread_scope.py -v`
Expected: PASS (1 passed)

- [ ] **Step 5: Commit**

```bash
git add app/commands/builtins.py tests/test_plugins_command_thread_scope.py
git commit -m "feat(plugins): /plugins enable|disable writes a thread override + scoped hot-load"
```

---

### Task C2: `ChatSession` re-syncs MCP for the thread on switch; build uses active set

**Files:**
- Modify: `app/commands/session.py` (`rebuild_for_agent` MCP merge 290-296; `switch_thread` 368-394; add `_resync_plugin_mcp`)
- Test: `tests/test_session_thread_plugin_mcp.py` (create)

**Interfaces:**
- Consumes: `effective_active_ids`, `merge_plugin_mcp_servers(active_ids=...)`.
- Produces: `ChatSession._resync_plugin_mcp() -> None` (async).

- [ ] **Step 1: Write the failing test**

Create `tests/test_session_thread_plugin_mcp.py`:

```python
import asyncio
import types

import app.commands.session as sess_mod


class _Mgr:
    def __init__(self):
        self.synced = None
    async def sync_servers(self, cfg):
        self.synced = cfg
        return ([], [])


def test_resync_passes_thread_active_ids(monkeypatch):
    captured = {}
    monkeypatch.setattr(sess_mod, "_ignore", None, raising=False)

    def _merge(cfg, *, headless=False, active_ids=None):
        captured["active_ids"] = active_ids
        return {"servers": {}}

    monkeypatch.setattr("ziro.plugins.discovery.merge_plugin_mcp_servers", _merge)
    monkeypatch.setattr("ziro.plugins.discovery.effective_active_ids",
                        lambda tid: {"cc/x"})

    s = object.__new__(sess_mod.ChatSession)
    s.mcp_manager = _Mgr()
    s.profile = types.SimpleNamespace(load_mcp_config=lambda: {})
    s.thread_id = "u_default_abcd1234"
    s.interactive = True
    asyncio.run(s._resync_plugin_mcp())
    assert captured["active_ids"] == {"cc/x"}
    assert s.mcp_manager.synced == {"servers": {}}
```

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/test_session_thread_plugin_mcp.py -v`
Expected: FAIL with `AttributeError: 'ChatSession' object has no attribute '_resync_plugin_mcp'`

- [ ] **Step 3: Write minimal implementation**

In `session.py`, add the helper method to `ChatSession` (place near `switch_thread`, after line 394):

```python
    async def _resync_plugin_mcp(self) -> None:
        """Reconcile the live McpManager to THIS thread's active plugin set (connect
        newly-active plugin servers, disconnect ones the thread deactivated). Cheap
        no-op when there is no manager. Best-effort — never raises into the loop."""
        mgr = getattr(self, "mcp_manager", None)
        prof = getattr(self, "profile", None)
        if mgr is None or prof is None:
            return
        from ziro.plugins.discovery import (
            effective_active_ids,
            merge_plugin_mcp_servers,
        )

        headless = not getattr(self, "interactive", True)
        active = effective_active_ids(self.thread_id)
        merged = merge_plugin_mcp_servers(
            prof.load_mcp_config(), headless=headless, active_ids=active)
        try:
            await mgr.sync_servers(merged)
        except Exception:  # noqa: BLE001 — MCP reconcile is best-effort
            pass
```

Update the `rebuild_for_agent` MCP merge (line 294) to scope to the (fresh) thread's set:

```python
        from ziro.plugins.discovery import (
            effective_active_ids,
            merge_plugin_mcp_servers,
        )

        mcp_cfg = merge_plugin_mcp_servers(
            profile.load_mcp_config(), headless=False,
            active_ids=effective_active_ids(self.thread_id))
```

Make `switch_thread` re-sync after it sets the new thread. `switch_thread` is sync, so schedule the async re-sync on the session's `pending_coro` (the same seam the loop drains). At the end of `switch_thread` (after line 394), add:

```python
        # Thread-scoped plugins: reconcile MCP + refresh the sidebar for the new
        # thread's active set at the next turn-end boundary.
        self.pending_coro = self._resync_plugin_mcp()
```

- [ ] **Step 4: Run test to verify it passes**

Run: `pytest tests/test_session_thread_plugin_mcp.py -v`
Expected: PASS (1 passed)

- [ ] **Step 5: Commit**

```bash
git add app/commands/session.py tests/test_session_thread_plugin_mcp.py
git commit -m "feat(plugins): ChatSession re-syncs MCP to thread active set on switch/build"
```

---

### Task C3: `TurnRunner` re-syncs MCP on thread switch (TUI driver)

**Files:**
- Modify: `packages/ziro-core/src/ziro/runtime/runner.py` (`switch_thread` 563-577, `new_thread` 590-595, the build's MCP merge)
- Test: `tests/test_runner_thread_plugin_mcp.py` (create)

**Interfaces:**
- Consumes: `effective_active_ids`, `merge_plugin_mcp_servers(active_ids=...)`.
- Produces: `TurnRunner._resync_plugin_mcp() -> None` (async); a `_pending_resync` awaitable the TUI drains (see Task D3 note).

- [ ] **Step 1: Locate the runner's plugin MCP merge**

Run: `grep -n "merge_plugin_mcp_servers" packages/ziro-core/src/ziro/runtime/runner.py`
Expected: one call inside the build (`_rebuild`/`connect`) around line 346.

- [ ] **Step 2: Write the failing test**

Create `tests/test_runner_thread_plugin_mcp.py`:

```python
import asyncio
import types

import ziro.runtime.runner as runner_mod


class _Mgr:
    def __init__(self):
        self.synced = None
    async def sync_servers(self, cfg):
        self.synced = cfg
        return ([], [])


def test_runner_resync_uses_thread_active_ids(monkeypatch):
    captured = {}

    def _merge(cfg, *, headless=False, active_ids=None):
        captured["active_ids"] = active_ids
        return {"servers": {}}

    monkeypatch.setattr("ziro.plugins.discovery.merge_plugin_mcp_servers", _merge)
    monkeypatch.setattr("ziro.plugins.discovery.effective_active_ids",
                        lambda tid: {"cc/y"})
    r = object.__new__(runner_mod.TurnRunner)
    r.mcp_manager = _Mgr()
    r.profile = types.SimpleNamespace(load_mcp_config=lambda: {})
    r.thread_id = "u_default_abcd1234"
    r.interactive = True
    asyncio.run(r._resync_plugin_mcp())
    assert captured["active_ids"] == {"cc/y"}
```

- [ ] **Step 3: Run test to verify it fails**

Run: `pytest tests/test_runner_thread_plugin_mcp.py -v`
Expected: FAIL with `AttributeError: 'TurnRunner' object has no attribute '_resync_plugin_mcp'`

- [ ] **Step 4: Write minimal implementation**

Add the method to `TurnRunner` (near `switch_thread`, after line 577). Match the existing attribute name for the manager (grep confirmed it is `mcp_manager`):

```python
    async def _resync_plugin_mcp(self) -> None:
        """Reconcile the live McpManager to THIS thread's active plugin set. Cheap
        no-op when there is no manager. Best-effort — never raises."""
        mgr = getattr(self, "mcp_manager", None)
        prof = getattr(self, "profile", None)
        if mgr is None or prof is None:
            return
        from ziro.plugins.discovery import (
            effective_active_ids,
            merge_plugin_mcp_servers,
        )

        headless = not getattr(self, "interactive", True)
        active = effective_active_ids(self.thread_id)
        merged = merge_plugin_mcp_servers(
            prof.load_mcp_config(), headless=headless, active_ids=active)
        try:
            await mgr.sync_servers(merged)
        except Exception:  # noqa: BLE001
            pass
```

Update the build's `merge_plugin_mcp_servers(...)` call (≈line 346) to add `active_ids=effective_active_ids(self.thread_id)` (import `effective_active_ids` alongside `merge_plugin_mcp_servers` at that call site).

`switch_thread` and `new_thread` are sync; the TUI drives the actual re-sync (Task D3 calls `runner._resync_plugin_mcp()` after a switch). No coroutine is scheduled inside the runner here — the TUI owns the await.

- [ ] **Step 5: Run test to verify it passes**

Run: `pytest tests/test_runner_thread_plugin_mcp.py -v`
Expected: PASS (1 passed)

- [ ] **Step 6: Commit**

```bash
git add packages/ziro-core/src/ziro/runtime/runner.py tests/test_runner_thread_plugin_mcp.py
git commit -m "feat(plugins): TurnRunner._resync_plugin_mcp scopes MCP to thread active set"
```

---

### Task C4: PluginPanel + app toggle become thread-scoped

**Files:**
- Modify: `app/tui/plugin_panel.py` (`PluginPanel.__init__`, `_row_cells` state cell 103-124)
- Modify: `app/tui/app.py` (`action_open_plugins` 755-764; `_apply_plugin_toggle` 766-799)
- Test: `tests/test_plugin_panel_thread_state.py` (create)

**Interfaces:**
- Consumes: `set_thread_plugin`, `effective_active_ids`, `TurnRunner.thread_id`, `TurnRunner._resync_plugin_mcp`.
- Produces: `PluginPanel(apply, submit, is_active)` — `is_active: Callable[[str], bool]`.

- [ ] **Step 1: Write the failing test**

Create `tests/test_plugin_panel_thread_state.py`:

```python
from app.tui.plugin_panel import PluginPanel


def test_panel_accepts_is_active_callable():
    async def _apply(pid, enable):
        return None
    async def _submit(coro):
        return await coro
    panel = PluginPanel(apply=_apply, submit=_submit, is_active=lambda pid: pid == "cc/on")
    assert panel._is_active("cc/on") is True
    assert panel._is_active("cc/off") is False
```

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/test_plugin_panel_thread_state.py -v`
Expected: FAIL with `TypeError: __init__() got an unexpected keyword argument 'is_active'`

- [ ] **Step 3: Write minimal implementation**

In `plugin_panel.py`, extend `__init__` (line 57) and use `is_active` for the state cell:

```python
    def __init__(self, apply: Apply, submit: Submit,
                 is_active: Callable[[str], bool] | None = None) -> None:
        super().__init__()
        self._apply = apply
        self._submit = submit
        self._is_active = is_active or (lambda pid: True)
        self._busy: set[str] = set()  # plugin ids with an in-flight toggle
```

In `_row_cells` (line 106-111), replace the `p.enabled` branch with the thread-scoped state, and `action_act`/`action_toggle_plugin` reads too:

```python
        if busy:
            state = f"[{pal.primary}]◐ …[/{pal.primary}]"
        elif self._is_active(p.id):
            state = f"[{pal.secondary}]● on[/{pal.secondary}]"
        else:
            state = f"[{pal.muted}]○ off[/{pal.muted}]"
```

In `action_act` (line 173) and `action_toggle_plugin` (line 168), replace `p.enabled` reads with `self._is_active(p.id)`:

```python
    def action_toggle_plugin(self) -> None:
        pid = self._selected()
        p = self._plugin(pid) if pid else None
        if p is not None:
            self.action_act(not self._is_active(p.id))
```
```python
    def action_act(self, enable: bool) -> None:
        pid = self._selected()
        p = self._plugin(pid) if pid else None
        if p is None or pid in self._busy or self._is_active(p.id) == enable:
            return
        self._busy.add(p.id)
        self._render_table()
        self._run_toggle(p.id, enable)
```

In `app.py`, `action_open_plugins` (line 764) passes `is_active`:

```python
        self.push_screen(PluginPanel(
            apply=self._apply_plugin_toggle, submit=self._submit,
            is_active=lambda pid: pid in self._thread_active_ids()))
```

Add a small helper on the app (near `_apply_plugin_toggle`):

```python
    def _thread_active_ids(self) -> set[str]:
        from ziro.plugins.discovery import effective_active_ids

        tid = getattr(self.runner, "thread_id", None)
        return effective_active_ids(tid)
```

Rewrite `_apply_plugin_toggle` (lines 766-799) to write a thread override + thread-scoped MCP re-sync + macro re-register + sidebar refresh (no global write, no skills reindex needed — search filters live):

```python
    async def _apply_plugin_toggle(self, plugin_id: str, enable: bool) -> None:
        """Toggle a plugin FOR THE CURRENT THREAD: write a thread override, reconcile
        MCP to the new active set, re-register macros, and refresh the sidebar. Each
        step is best-effort so a toggle never wedges the panel."""
        from ziro.state.threads_index import set_thread_plugin

        tid = getattr(self.runner, "thread_id", None)
        if tid is None:
            return
        set_thread_plugin(tid, plugin_id, enable)
        if self.runner is not None:
            try:
                await self.runner._resync_plugin_mcp()
            except Exception:  # noqa: BLE001
                pass
        if self.commands is not None:
            try:
                from app.commands.prompt_macros import register_plugin_prompt_commands

                register_plugin_prompt_commands(self.commands)
                self.query_one(CommandSuggestions).set_commands(self.commands.all())
            except Exception:  # noqa: BLE001
                pass
        self._refresh_plugin_sidebar()  # Task D3
```

> Note: `_refresh_plugin_sidebar` is added in Task D3; if executing tasks strictly in order, temporarily stub it as `pass` and wire it in D3. Prefer doing D1–D3 before this final line, or land this line in D3's commit.

- [ ] **Step 4: Run test to verify it passes**

Run: `pytest tests/test_plugin_panel_thread_state.py -v`
Expected: PASS (1 passed)

- [ ] **Step 5: Commit**

```bash
git add app/tui/plugin_panel.py app/tui/app.py tests/test_plugin_panel_thread_state.py
git commit -m "feat(plugins): PluginPanel + app toggle are thread-scoped (per-thread state + override)"
```

---

## Phase D — "Active plugins" sidebar section

### Task D1: Store field + `PluginsChanged` message + app handler

**Files:**
- Modify: `app/tui/store.py` (add `active_plugins`, after line 29)
- Modify: `app/tui/messages.py` (add `PluginsChanged`)
- Modify: `app/tui/app.py` (add `on_plugins_changed`)
- Test: `tests/test_plugins_message.py` (create)

**Interfaces:**
- Produces: `UIStore.active_plugins: reactive[list]`; `PluginsChanged(active_plugins: list)`.

- [ ] **Step 1: Write the failing test**

Create `tests/test_plugins_message.py`:

```python
from app.tui.messages import PluginsChanged
from app.tui.store import UIStore


def test_store_has_active_plugins_default_empty():
    assert "active_plugins" in UIStore.__dict__ or hasattr(UIStore, "active_plugins")


def test_plugins_changed_carries_list():
    msg = PluginsChanged(active_plugins=["ralph-loop", "caveman"])
    assert msg.active_plugins == ["ralph-loop", "caveman"]
```

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/test_plugins_message.py -v`
Expected: FAIL with `ImportError: cannot import name 'PluginsChanged'`

- [ ] **Step 3: Write minimal implementation**

In `store.py`, add after line 29 (`active_tools`):

```python
    active_plugins: reactive[list] = reactive(list)  # plugins active in this thread → SidePane
```

In `messages.py`, add:

```python
class PluginsChanged(Message):
    """The current thread's active-plugin list changed (not part of the graph
    stream — pushed from the plugin layer on attach/switch/toggle)."""

    def __init__(self, *, active_plugins: list) -> None:
        self.active_plugins = active_plugins
        super().__init__()
```

In `app.py`, add the import to the messages import line (where `StateChanged` etc. are imported) and add a handler near `on_state_changed` (after line 511):

```python
    def on_plugins_changed(self, msg: PluginsChanged) -> None:
        self.store.active_plugins = msg.active_plugins
```

- [ ] **Step 4: Run test to verify it passes**

Run: `pytest tests/test_plugins_message.py -v`
Expected: PASS (2 passed)

- [ ] **Step 5: Commit**

```bash
git add app/tui/store.py app/tui/messages.py app/tui/app.py tests/test_plugins_message.py
git commit -m "feat(tui): active_plugins store field + PluginsChanged message"
```

---

### Task D2: `SidePane` renders the "Active plugins" section

**Files:**
- Modify: `app/tui/widgets.py` (`SidePane._bind_store` 311-319, `update_state` 321-352)
- Modify: `app/tui/app.py` (initial paint call, line 436)
- Test: `tests/test_sidepane_plugins.py` (create)

**Interfaces:**
- Produces: `SidePane.update_state(todos, active_tools, active_plugins=())`.

- [ ] **Step 1: Write the failing test**

Create `tests/test_sidepane_plugins.py`:

```python
from app.tui.widgets import SidePane


def test_update_state_renders_active_plugins():
    pane = SidePane()
    pane.update = lambda text: setattr(pane, "last_text", text)  # avoid mount
    pane.update_state([], [], ["ralph-loop", "caveman"])
    assert "Active plugins" in pane.last_text
    assert "ralph-loop" in pane.last_text
    assert "caveman" in pane.last_text


def test_update_state_plugins_none():
    pane = SidePane()
    pane.update = lambda text: setattr(pane, "last_text", text)
    pane.update_state([], [], [])
    # the section header exists with a (none) placeholder
    assert "Active plugins" in pane.last_text
    assert pane.last_text.count("(none)") >= 1
```

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/test_sidepane_plugins.py -v`
Expected: FAIL — `update_state` takes 2 positional args (`todos`, `active_tools`), not 3; and "Active plugins" not in output.

- [ ] **Step 3: Write minimal implementation**

In `widgets.py`, extend `_bind_store` (line 313-319) to also repaint on `active_plugins`:

```python
    def _bind_store(self, store: "UIStore") -> None:
        """Repaint from the store whenever todos, active_tools or active_plugins change."""
        def _repaint(_value: object = None) -> None:
            self.update_state(
                list(store.todos), list(store.active_tools), list(store.active_plugins))
        self.watch(store, "todos", _repaint, init=False)
        self.watch(store, "active_tools", _repaint, init=False)
        self.watch(store, "active_plugins", _repaint, init=False)
        self.watch(store, "theme", _repaint, init=False)
```

Extend `update_state` (line 321) signature and append the third block before `text = "\n".join(lines)` (after line 349):

```python
    def update_state(self, todos: list, active_tools: list[str],
                     active_plugins: list[str] = ()) -> None:
        p = active()
        ...
        lines += ["", f"[b][{p.secondary}]Active plugins[/{p.secondary}][/b]"]
        if active_plugins:
            lines += [f"  [dim]-[/dim] {n}" for n in active_plugins]
        else:
            lines.append("  [dim](none)[/dim]")
        text = "\n".join(lines)
        self.last_text = text
        self.update(text)
```

In `app.py`, update the initial paint (line 436): `self.query_one(SidePane).update_state([], [], [])`.

- [ ] **Step 4: Run test to verify it passes**

Run: `pytest tests/test_sidepane_plugins.py -v`
Expected: PASS (2 passed)

- [ ] **Step 5: Update the TUI snapshot baseline (if present)**

Run: `pytest tests/test_tui_snapshots.py --snapshot-update`
Then: `pytest tests/test_tui_snapshots.py -v`
Expected: PASS (baselines regenerated to include the new section)

- [ ] **Step 6: Commit**

```bash
git add app/tui/widgets.py app/tui/app.py tests/test_sidepane_plugins.py tests/__snapshots__/
git commit -m "feat(tui): SidePane renders the Active plugins section"
```

---

### Task D3: Populate the sidebar on attach / thread switch / toggle

**Files:**
- Modify: `app/tui/app.py` (add `_refresh_plugin_sidebar`; call it on engine attach, after a thread switch, and in `_apply_plugin_toggle`)
- Test: `tests/test_app_plugin_sidebar_refresh.py` (create)

**Interfaces:**
- Consumes: `active_plugin_labels` (A2), `TurnRunner.thread_id`, `PluginsChanged` (D1).
- Produces: `ZiroTUI._refresh_plugin_sidebar() -> None`.

- [ ] **Step 1: Write the failing test**

Create `tests/test_app_plugin_sidebar_refresh.py`:

```python
import types

import app.tui.app as app_mod
from app.tui.messages import PluginsChanged


def test_refresh_posts_labels(monkeypatch):
    posted = []
    tui = object.__new__(app_mod.ZiroTUI)
    tui.runner = types.SimpleNamespace(thread_id="u_default_abcd1234")
    tui.post_message = lambda m: posted.append(m)
    monkeypatch.setattr("ziro.plugins.discovery.active_plugin_labels",
                        lambda tid: ["caveman", "ralph-loop"])
    tui._refresh_plugin_sidebar()
    assert len(posted) == 1
    assert isinstance(posted[0], PluginsChanged)
    assert posted[0].active_plugins == ["caveman", "ralph-loop"]


def test_refresh_no_runner_posts_empty(monkeypatch):
    posted = []
    tui = object.__new__(app_mod.ZiroTUI)
    tui.runner = None
    tui.post_message = lambda m: posted.append(m)
    tui._refresh_plugin_sidebar()
    assert posted[0].active_plugins == []
```

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/test_app_plugin_sidebar_refresh.py -v`
Expected: FAIL with `AttributeError: 'ZiroTUI' object has no attribute '_refresh_plugin_sidebar'`

- [ ] **Step 3: Write minimal implementation**

In `app.py`, add the method (near `_apply_plugin_toggle`):

```python
    def _refresh_plugin_sidebar(self) -> None:
        """Post the current thread's active-plugin labels to the store (SidePane).
        Best-effort — a plugin-layer hiccup must never break the UI."""
        labels: list = []
        try:
            if self.runner is not None:
                from ziro.plugins.discovery import active_plugin_labels

                labels = active_plugin_labels(getattr(self.runner, "thread_id", None))
        except Exception:  # noqa: BLE001
            labels = []
        self.post_message(PluginsChanged(active_plugins=labels))
```

Call it where the engine is attached (find `def attach_runner`) — add `self._refresh_plugin_sidebar()` at the end of that method. Then find the thread-switch handler in the TUI (grep `switch_thread` in `app.py`) and, after it calls `runner.switch_thread(...)`, add both the MCP re-sync (schedule `runner._resync_plugin_mcp()` on the graph loop the same way other deferred actions run) and `self._refresh_plugin_sidebar()`. Finally, ensure the last line of `_apply_plugin_toggle` (Task C4) calls `self._refresh_plugin_sidebar()`.

Run: `grep -n "def attach_runner\|switch_thread\|_deferred_actions\|_defer_or_run" app/tui/app.py`
to locate the exact insertion points, then wire the two calls at those sites.

- [ ] **Step 4: Run test to verify it passes**

Run: `pytest tests/test_app_plugin_sidebar_refresh.py -v`
Expected: PASS (2 passed)

- [ ] **Step 5: Commit**

```bash
git add app/tui/app.py tests/test_app_plugin_sidebar_refresh.py
git commit -m "feat(tui): populate Active plugins sidebar on attach/switch/toggle"
```

---

## Phase E — Regression sweep & docs

### Task E1: Fix surfacer callers that assumed global-disable behavior

**Files:**
- Modify: any test asserting a globally-*disabled* plugin is *absent* from `enabled_plugin_skill_roots` / `enabled_plugin_agent_specs` / `enabled_plugin_command_specs` / `enabled_plugin_hook_specs` (these now surface the union; activation is per-thread). Update them to assert on `effective_active_ids` / point-of-use gating instead.
- Test: existing suite.

- [ ] **Step 1: Run the full suite, list failures**

Run: `pytest -q`
Expected: some pre-existing plugin-surfacing tests fail because a disabled plugin now *surfaces* (by design). Note each.

- [ ] **Step 2: Update each failing assertion**

For a test that did `plugin.enabled = False; assert not enabled_plugin_command_specs()`, change it to assert the command *surfaces* but is *inactive* for a default thread: `assert "x:cmd" in {i for i,_,_,_ in disc.enabled_plugin_command_specs()}` and `assert "cc/x" not in disc.effective_active_ids("t1")` given `load_enabled_state` returns `{"cc/x": False}`. Repeat per surfacer. Do not weaken a test that checks trust (hooks/stdio-MCP) — that behavior is unchanged.

- [ ] **Step 3: Run the full suite green**

Run: `pytest -q`
Expected: PASS (all)

- [ ] **Step 4: Type check**

Run: `mypy .`
Expected: no new errors from the changed signatures (4-tuple command specs, `active_ids` kwargs, `HookSpec.plugin_id`, `active_plugins`).

- [ ] **Step 5: Commit**

```bash
git add -A
git commit -m "test(plugins): update surfacer tests for union+point-of-use gating"
```

---

### Task E2: Update CLAUDE.md (Plugins / TUI sections)

**Files:**
- Modify: `CLAUDE.md` (Plugins Track J section; Reactive TUI State section)

- [ ] **Step 1: Document the new behavior**

In the Track J plugins section, add a short paragraph: plugin **activation** is now **thread-scoped** — `threads.json` entries carry a `plugins: {id: bool}` override map; `discovery.effective_active_ids(thread_id)` resolves activation (override → global `plugins_state.json` default → installed-on); surfacers expose the union of installed plugins and gate at point-of-use (hooks/skills/subagents/macros run-time gate off `thread_id`; MCP re-synced on switch/toggle); in-session `/plugins` and the PluginPanel write thread overrides only, while the global default changes via install + the headless `ziro plugin enable/disable` CLI.

In the Reactive TUI section, note the `SidePane` now has an **Active plugins** section fed by `PluginsChanged`/`UIStore.active_plugins`.

- [ ] **Step 2: Commit**

```bash
git add CLAUDE.md
git commit -m "docs: thread-scoped plugin activation + Active plugins sidebar"
```

---

## Self-Review

**Spec coverage:**
- State model & resolver (spec §1) → A1, A2. ✓
- Hybrid enforcement — hooks/skills/subagents/macros run-time gate + MCP re-sync (spec §2) → B2, B1, B4, B3, B5. ✓
- Commands & global-default out-of-band (spec §3) → C1 (command), C4 (panel), plus the retained headless CLI (unchanged, no task needed). ✓
- Thread-switch re-surface (spec §3) → C2 (ChatSession), C3 (TurnRunner), D3 (TUI wiring). ✓
- Sidebar (spec §4) → D1, D2, D3. ✓
- Edge cases: migration no-op (A1 test), concurrency via resolver not `p.enabled` (A2 `_surface_plugins`), subagent inheritance (B4 `plugin_active_ids`). ✓
- Testing matrix (spec §Testing) → covered across A–D + E1 regression. ✓

**Placeholder scan:** One deliberate forward-reference: Task C4's final line calls `_refresh_plugin_sidebar` (added in D3) — flagged inline with a stub/ordering note. Task D3 Step 3 uses `grep` to locate `attach_runner`/`switch_thread` insertion points rather than quoting them (those exact lines weren't pinned during planning); every other step has complete code. No "TBD"/"add error handling"/"similar to Task N".

**Type consistency:** `effective_active_ids(thread_id)` / `active_ids_from_configurable(configurable)` / `active_plugin_labels(thread_id)` used consistently. `enabled_plugin_command_specs` → 4-tuple everywhere it's consumed (B3 register). `merge_plugin_mcp_servers(..., active_ids=)` / `enabled_plugin_mcp_servers(..., active_ids=)` consistent across B5/C1/C2/C3. `HookSpec.plugin_id` set in B2 discovery, read in B2 registry. `SidePane.update_state(todos, active_tools, active_plugins=())` consistent between D2 and app.py initial paint. `PluginsChanged(active_plugins=)` consistent D1/D3.
