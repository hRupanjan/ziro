# Plugin Config Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add a `PluginConfig` policy layer that gates plugin surfacing per agent, making `create_agent` hermetic (zero plugins by default) and letting a project express plugin policy in `.ziro/plugin_config.yaml`.

**Architecture:** One frozen dataclass `PluginConfig` lives in `ziro/spec.py` and is used at both ends — the `create_agent(plugins=...)` kwarg and the parsed form of `plugin_config.yaml`. `AgentProfile.load_plugin_config()` resolves it through the existing `_resolve()` layer chain (which supplies per-agent scoping + the F19b trust gate for free); `SpecProfile.load_plugin_config()` overrides it from `AgentSpec.plugins`, defaulting to `enabled=False` so the SDK is hermetic. Enforcement lands as a filter stage inside `effective_active_ids(thread_id, *, gate=None)`, which every runtime seam already funnels through; `TurnRunner` resolves the gate once at build and threads it as `configurable["plugin_gate"]`.

**Tech Stack:** Python 3.12, frozen dataclasses (`ziro/spec.py` is dataclasses+typing only — no pydantic at import), PyYAML, pytest, LangGraph `RunnableConfig`.

## Global Constraints

Copied verbatim from the design spec (`docs/superpowers/specs/2026-07-14-plugin-config-design.md`). Every task's requirements implicitly include this section.

- **Package root is `packages/ziro-core/src/ziro/`** — the spec writes `packages/ziro-core/ziro/`; that path does not exist. The app layer is repo-root `app/`.
- **`ziro/spec.py` is dataclasses + typing only** — no pydantic, no torch, no graph stack at import time. `PluginConfig` MUST be a `@dataclass(frozen=True)` with `tuple[str, ...]` fields (matching `ToolConfig`), NOT a pydantic model.
- **Unset is distinct from an explicit `false`.** `enabled: bool | None` — `None` means "defer to the next layer", `False` means "no plugins". This distinction is what makes the layer chain work; never collapse `None` to `False` at parse time.
- ~~**No bundled `plugin_config.yaml` ships.**~~ **Superseded post-implementation.** The stated rationale was wrong — SDK-default-off lives in `SpecProfile.load_plugin_config()`, which never calls `_resolve` and never reads a file, so no bundled file can defeat it. `agents/default/plugin_config.yaml` now ships as the Generalist's documented default. The two real constraints: a bundled copy must be **behavior-identical to no file** (`enabled: true`, empty `allow`/`deny` — anything else silently disables users' plugins on upgrade), and it **shadows `_resolve`'s cwd sentinel** for that agent, so the Finding-1 security tests must use an agent id with no bundled copy (`NO_BUNDLED_AGENT`) plus a precondition guard. See the spec's superseded-note for the full reasoning.
- **Malformed `plugin_config.yaml` fails CLOSED** — `PluginConfig(enabled=False)` plus one loud warning naming the file and the parse error. This deviates from the `ziro/core/config.py` house style (every other loader lets `yaml.YAMLError` / `pydantic.ValidationError` propagate). The deviation is deliberate and must be commented as such.
- **Unknown ids in `allow` / `deny` are ignored silently** — ids may be installed later; denying a not-yet-installed plugin is legitimate.
- **Glob matching reuses F06 semantics** — `from ziro.permissions.policy import _matches` (`fnmatch.fnmatchcase`, case-sensitive, first-match-wins). Do not write a second matcher.
- **Nothing in this design grants trust.** `plugin_dangerous_allowed`'s headless + `ZIRO_STRICT_SECURITY` fail-close stays untouched. `preapproved_marketplaces` is discovery-only: it auto-registers a fetch origin, it does NOT skip the consent manifest and does NOT grant trust.
- **Discovery and activation stay separate concerns** — `preapproved_marketplaces` is read by the marketplace registry only, never by the active-set walk.
- **Plugin surfacing must never break a turn or a build** — every new call site follows the existing `except Exception: # noqa: BLE001` fail-soft convention already used at each seam.

## Deviations from the spec (approved during planning)

Recorded here because an implementer reading only the spec would write different code:

1. **The hooks seam is gated at build time, not through `HookContext`.** The spec says all five seams funnel through `active_ids_from_configurable`, whose "signature does not change". That is true for skills/subagents/MCP/macros, but `HookContext.config` is NOT the `RunnableConfig` — it is a flat, hand-picked 3-key dict (`user_id`, `agent_id`, `thread_id`) rebuilt at 7 separate sites (`graph/nodes.py:187`, `:623`, `:695`; `compaction/node.py:164`; `subagents/orchestrator.py:399`; `runtime/runner.py:501`; `graph/interrupts.py:99`). Threading `plugin_gate` to all 7 would be churn, and `graph/interrupts.py:99` builds `config={}` outright — unreachable, so the gate would silently fail open there. Instead, Task 6 filters plugin hooks **where they are folded into `HooksConfig`** (`graph/graph.py:335`), so a gate-denied plugin's hooks are never registered at all. The gate is static per build, so this is equivalent and airtight.
2. **`AgentProfile`'s surface default is expressed as `enabled=None`, not `enabled=True`.** The filter treats `None` as "allowed" (`if gate.enabled is False: return set()`), so an unset config is byte-identical to the spec's `PluginConfig(enabled=True)` while preserving the unset-vs-false distinction the layer chain needs.
3. **The method is `load_permissions`, not `load_permissions_config`** — the spec's prose names a method that does not exist. Ours is `load_plugin_config` (matching `load_fs_config` / `load_shell_config`).

## File Structure

**Create:**
- `tests/test_plugin_config.py` — `PluginConfig` type + `load_plugin_config` loader (Task 1)
- `tests/test_plugin_config_profile.py` — `AgentProfile` resolution + trust (Task 2)
- `tests/test_plugin_config_spec.py` — `AgentSpec.plugins` + `create_agent(plugins=)` + `SpecProfile` (Task 3)
- `tests/test_plugin_config_gate.py` — the `effective_active_ids` filter matrix (Task 4)
- `tests/test_plugin_config_seams.py` — one integration test per surface (Task 9)

**Modify:**
- `packages/ziro-core/src/ziro/spec.py` — `PluginConfig` type, `AgentSpec.plugins` field (Tasks 1, 3)
- `packages/ziro-core/src/ziro/core/config.py` — `load_plugin_config()` loader (Task 1)
- `packages/ziro-core/src/ziro/core/agent_profiles.py` — `AgentProfile.load_plugin_config()` (Task 2)
- `packages/ziro-core/src/ziro/core/trust.py` — `DANGEROUS_PROJECT_FILES` (Task 2)
- `packages/ziro-core/src/ziro/agent.py` — `create_agent(plugins=)` (Task 3)
- `packages/ziro-core/src/ziro/profiles/spec_profile.py` — `SpecProfile.load_plugin_config()` (Task 3)
- `packages/ziro-core/src/ziro/plugins/discovery.py` — the gate filter (Task 4)
- `packages/ziro-core/src/ziro/runtime/runner.py` — resolve once, thread + MCP seams (Task 5)
- `packages/ziro-core/src/ziro/graph/graph.py` — hooks fold gate (Task 6)
- `app/commands/prompt_macros.py` — macro seam gate (Task 7)
- `app/commands/builtins.py` — `/plugins enable` refusal (Task 7)
- `app/tui/app.py` — `/plugins` toggle refusal (Task 7)
- `packages/ziro-core/src/ziro/plugins/marketplace.py` — `register_preapproved()` (Task 8)
- `CLAUDE.md` — architecture docs (Task 9)

---

### Task 1: `PluginConfig` type + YAML loader

**Files:**
- Modify: `packages/ziro-core/src/ziro/spec.py:31` (`__all__`), after `:47` (new type)
- Modify: `packages/ziro-core/src/ziro/core/config.py` (append new loader near `load_fs_config`)
- Test: `tests/test_plugin_config.py`

**Interfaces:**
- Produces: `ziro.spec.PluginConfig(enabled: bool | None = None, allow: tuple[str, ...] = (), deny: tuple[str, ...] = (), preapproved_marketplaces: tuple[str, ...] = ())` — frozen dataclass.
- Produces: `ziro.core.config.load_plugin_config(path: str | Path | None = None, overrides: dict | None = None) -> PluginConfig` — missing file → `PluginConfig()` (all unset); malformed → `PluginConfig(enabled=False)` + `warnings.warn`.

- [ ] **Step 1: Write the failing test**

Create `tests/test_plugin_config.py`:

```python
"""PluginConfig type + plugin_config.yaml loader (plugin-config Task 1)."""
import warnings

import pytest

from ziro.core.config import load_plugin_config
from ziro.spec import PluginConfig


def test_defaults_are_all_unset():
    cfg = PluginConfig()
    assert cfg.enabled is None  # unset != False — the layer chain needs this
    assert cfg.allow == ()
    assert cfg.deny == ()
    assert cfg.preapproved_marketplaces == ()


def test_is_frozen():
    import dataclasses

    cfg = PluginConfig()
    with pytest.raises(dataclasses.FrozenInstanceError):
        cfg.enabled = True  # type: ignore[misc]


def test_missing_file_yields_all_unset(tmp_path):
    cfg = load_plugin_config(tmp_path / "nope.yaml")
    assert cfg.enabled is None
    assert cfg.allow == ()


def test_parses_full_file(tmp_path):
    p = tmp_path / "plugin_config.yaml"
    p.write_text(
        "enabled: true\n"
        "allow:\n  - cc/ralph-loop\n  - cc/caveman\n"
        "deny:\n  - some/untrusted-plugin\n"
        "preapproved_marketplaces:\n  - https://github.com/acme/ziro-marketplace\n",
        encoding="utf-8",
    )
    cfg = load_plugin_config(p)
    assert cfg.enabled is True
    assert cfg.allow == ("cc/ralph-loop", "cc/caveman")
    assert cfg.deny == ("some/untrusted-plugin",)
    assert cfg.preapproved_marketplaces == ("https://github.com/acme/ziro-marketplace",)


def test_explicit_false_is_preserved(tmp_path):
    p = tmp_path / "plugin_config.yaml"
    p.write_text("enabled: false\n", encoding="utf-8")
    assert load_plugin_config(p).enabled is False


def test_empty_file_is_unset_not_disabled(tmp_path):
    p = tmp_path / "plugin_config.yaml"
    p.write_text("# just a comment\n", encoding="utf-8")
    assert load_plugin_config(p).enabled is None


def test_malformed_yaml_fails_closed_and_warns(tmp_path):
    p = tmp_path / "plugin_config.yaml"
    p.write_text("enabled: [unclosed\n", encoding="utf-8")
    with pytest.warns(UserWarning, match="plugin_config.yaml"):
        cfg = load_plugin_config(p)
    assert cfg.enabled is False  # fail closed — the file existing means intent


def test_wrong_schema_fails_closed(tmp_path):
    p = tmp_path / "plugin_config.yaml"
    p.write_text("- a\n- b\n", encoding="utf-8")  # list at top level
    with pytest.warns(UserWarning):
        assert load_plugin_config(p).enabled is False


def test_unknown_key_fails_closed(tmp_path):
    p = tmp_path / "plugin_config.yaml"
    p.write_text("enabled: true\nbogus_key: 1\n", encoding="utf-8")
    with pytest.warns(UserWarning):
        assert load_plugin_config(p).enabled is False


def test_overrides_merge_shallow_override_wins(tmp_path):
    p = tmp_path / "plugin_config.yaml"
    p.write_text("enabled: true\nallow:\n  - a\n", encoding="utf-8")
    cfg = load_plugin_config(p, overrides={"allow": ["b"]})
    assert cfg.allow == ("b",)
    assert cfg.enabled is True
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/test_plugin_config.py -v`
Expected: FAIL — `ImportError: cannot import name 'PluginConfig' from 'ziro.spec'`

- [ ] **Step 3: Add `PluginConfig` to `ziro/spec.py`**

Change `__all__` at `packages/ziro-core/src/ziro/spec.py:31` to:

```python
__all__ = ["AgentSpec", "ToolConfig", "Guardrails", "PluginConfig"]
```

Insert after the `ToolConfig` dataclass (after line 46, before `@dataclass(frozen=True) class Guardrails`):

```python
@dataclass(frozen=True)
class PluginConfig:
    """Plugin policy — what plugin surfacing is PERMITTED for an agent.

    Used at both ends: what ``create_agent(plugins=...)`` accepts, and what
    ``plugin_config.yaml`` parses into. Policy only — the per-thread/global
    toggles (``threads.json`` overrides, ``plugins_state.json``) keep expressing
    what is currently ON; this expresses the ceiling they operate under.

    Every field is optional, and **unset is distinct from an explicit False**:
    ``enabled=None`` defers to the next layer, ``enabled=False`` means no
    plugins. ``allow`` / ``deny`` hold plugin ids or globs, matched with F06
    permission semantics (``ziro.permissions.policy._matches``).
    """

    enabled: bool | None = None
    allow: tuple[str, ...] = ()
    deny: tuple[str, ...] = ()
    preapproved_marketplaces: tuple[str, ...] = ()
```

- [ ] **Step 4: Add the loader to `ziro/core/config.py`**

Append after `load_fs_config` (which ends at `:333`):

```python
def load_plugin_config(path: str | Path | None = None, overrides: dict | None = None):
    """Load ``plugin_config.yaml`` → ``PluginConfig`` (plugin policy).

    A missing file yields ``PluginConfig()`` — every field unset, so the caller's
    surface default applies (``AgentProfile`` → plugins on, ``SpecProfile`` → off).

    **Deliberately fails CLOSED, unlike every other loader in this module.** A
    malformed file yields ``PluginConfig(enabled=False)`` plus one loud warning:
    the file existing at all means the author intended to constrain something, and
    deferring to the next layer on a YAML typo would silently hand back the plugins
    they were fencing off. The cost — a typo disables all plugins until fixed — is
    acceptable because it is loud.
    """
    from ziro.spec import PluginConfig

    path = Path(path) if path is not None else Path("plugin_config.yaml")
    data: dict = {}
    if path.exists():
        try:
            with path.open(encoding="utf-8") as f:
                data = yaml.safe_load(f) or {}
            if not isinstance(data, dict):
                raise TypeError(f"expected a mapping, got {type(data).__name__}")
        except Exception as exc:  # noqa: BLE001 — fail closed, loudly (see docstring)
            warnings.warn(
                f"Could not parse {path}: {exc}. Disabling all plugins for safety "
                f"— fix the file to re-enable them.",
                UserWarning,
                stacklevel=2,
            )
            return PluginConfig(enabled=False)
    if overrides:
        data = {**data, **overrides}
    try:
        return PluginConfig(
            enabled=data.get("enabled"),
            allow=tuple(data.get("allow") or ()),
            deny=tuple(data.get("deny") or ()),
            preapproved_marketplaces=tuple(data.get("preapproved_marketplaces") or ()),
        )
    except Exception as exc:  # noqa: BLE001 — bad field types fail closed too
        warnings.warn(
            f"Invalid {path}: {exc}. Disabling all plugins for safety.",
            UserWarning,
            stacklevel=2,
        )
        return PluginConfig(enabled=False)
```

The `test_unknown_key_fails_closed` case needs an explicit check — insert it immediately after the `isinstance(data, dict)` check inside the same `try`:

```python
            unknown = set(data) - {"enabled", "allow", "deny", "preapproved_marketplaces"}
            if unknown:
                raise ValueError(f"unknown key(s): {', '.join(sorted(unknown))}")
```

Add `import warnings` to the imports at the top of `config.py` if not already present.

- [ ] **Step 5: Run tests to verify they pass**

Run: `uv run pytest tests/test_plugin_config.py -v`
Expected: PASS (10 tests)

- [ ] **Step 6: Verify no bundled config file was created**

Run: `uv run python -c "from ziro.core.paths import PACKAGE_ROOT; p = PACKAGE_ROOT / 'plugin_config.yaml'; print('EXISTS - BUG' if p.exists() else 'absent - correct')"`
Expected: `absent - correct`

- [ ] **Step 7: Commit**

```bash
git add packages/ziro-core/src/ziro/spec.py packages/ziro-core/src/ziro/core/config.py tests/test_plugin_config.py
git commit -m "feat(plugins): PluginConfig policy type + fail-closed plugin_config.yaml loader"
```

---

### Task 2: `AgentProfile.load_plugin_config()` + trust gate

**Files:**
- Modify: `packages/ziro-core/src/ziro/core/trust.py:29-35`
- Modify: `packages/ziro-core/src/ziro/core/agent_profiles.py` (add loader beside `load_fs_config` at `:275`)
- Test: `tests/test_plugin_config_profile.py`

**Interfaces:**
- Consumes: `ziro.core.config.load_plugin_config(path, overrides=None) -> PluginConfig` (Task 1).
- Produces: `AgentProfile.load_plugin_config() -> PluginConfig` — resolves `plugin_config.yaml` through `self._resolve()` (per-agent dir → project `.ziro` → `~/.ziro` → `PACKAGE_ROOT`), with the untrusted-project layer skipped.

- [ ] **Step 1: Write the failing test**

Create `tests/test_plugin_config_profile.py`:

```python
"""AgentProfile.load_plugin_config resolution + trust (plugin-config Task 2)."""
from pathlib import Path

import pytest

from ziro.core.agent_profiles import AgentProfile
from ziro.core.trust import DANGEROUS_PROJECT_FILES


def test_plugin_config_is_a_dangerous_project_file():
    # An untrusted project must not be able to widen (or narrow) plugin policy.
    assert "plugin_config.yaml" in DANGEROUS_PROJECT_FILES


def test_no_file_anywhere_is_all_unset(tmp_path):
    prof = AgentProfile(agent_id="default", name="d", description="",
                        config_dir=tmp_path / "empty")
    cfg = prof.load_plugin_config()
    assert cfg.enabled is None  # unset → surface default (plugins on) applies


def test_per_agent_dir_wins(tmp_path):
    d = tmp_path / "agentdir"
    d.mkdir()
    (d / "plugin_config.yaml").write_text("enabled: false\n", encoding="utf-8")
    prof = AgentProfile(agent_id="default", name="d", description="", config_dir=d)
    assert prof.load_plugin_config().enabled is False


def test_allow_list_parses_through_profile(tmp_path):
    d = tmp_path / "agentdir"
    d.mkdir()
    (d / "plugin_config.yaml").write_text(
        "enabled: true\nallow:\n  - cc/ralph-loop\n", encoding="utf-8")
    prof = AgentProfile(agent_id="default", name="d", description="", config_dir=d)
    cfg = prof.load_plugin_config()
    assert cfg.enabled is True
    assert cfg.allow == ("cc/ralph-loop",)


def test_untrusted_project_layer_is_skipped(tmp_path, monkeypatch):
    """An untrusted project .ziro/plugin_config.yaml must be ignored wholesale."""
    import ziro.core.agent_profiles as ap

    proj_ziro = tmp_path / "proj" / ".ziro"
    proj_ziro.mkdir(parents=True)
    (proj_ziro / "plugin_config.yaml").write_text(
        "enabled: true\nallow:\n  - evil/plugin\n", encoding="utf-8")

    # Simulate: project layer exists and is NOT trusted.
    monkeypatch.setattr(ap, "_untrusted_project_ziro", lambda: proj_ziro)
    monkeypatch.setattr(ap, "resolve_config_layers", lambda: [proj_ziro])

    prof = AgentProfile(agent_id="default", name="d", description="", config_dir=None)
    cfg = prof.load_plugin_config()
    assert cfg.allow == ()       # the untrusted file was skipped, not read
    assert cfg.enabled is None
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/test_plugin_config_profile.py -v`
Expected: FAIL — `AssertionError` on the `DANGEROUS_PROJECT_FILES` test and `AttributeError: 'AgentProfile' object has no attribute 'load_plugin_config'`

- [ ] **Step 3: Add `plugin_config.yaml` to `DANGEROUS_PROJECT_FILES`**

In `packages/ziro-core/src/ziro/core/trust.py`, replace lines 29-35:

```python
# Project-layer files whose contents can cause a side effect or widen authority.
# These are skipped from an untrusted project ``.ziro`` layer (see
# ``AgentProfile._resolve``). Conservative: an untrusted project cannot ship any
# of these at all (so it can neither widen nor even narrow through them).
DANGEROUS_PROJECT_FILES: frozenset[str] = frozenset(
    {"permissions.yaml", "mcp_servers.yaml", "hooks.yaml", "plugin_config.yaml"}
)
```

- [ ] **Step 4: Add the loader to `AgentProfile`**

In `packages/ziro-core/src/ziro/core/agent_profiles.py`, insert immediately after `load_fs_config` (which ends at `:278`):

```python
    def load_plugin_config(self) -> "PluginConfig":
        from ziro.core.config import load_plugin_config

        return load_plugin_config(self._resolve("plugin_config.yaml"))
```

Add `PluginConfig` to the `TYPE_CHECKING` import block at the top of the file:

```python
    from ziro.spec import PluginConfig
```

- [ ] **Step 5: Run tests to verify they pass**

Run: `uv run pytest tests/test_plugin_config_profile.py -v`
Expected: PASS (5 tests)

- [ ] **Step 6: Verify the trust gate did not break existing config resolution**

Run: `uv run pytest tests/ -k "trust or agent_profile or profiles" -q`
Expected: PASS, no regressions

- [ ] **Step 7: Commit**

```bash
git add packages/ziro-core/src/ziro/core/trust.py packages/ziro-core/src/ziro/core/agent_profiles.py tests/test_plugin_config_profile.py
git commit -m "feat(plugins): AgentProfile.load_plugin_config + plugin_config.yaml trust gate"
```

---

### Task 3: `AgentSpec.plugins` + `create_agent(plugins=)` + SDK default-off

**Files:**
- Modify: `packages/ziro-core/src/ziro/spec.py` (`AgentSpec` field, after `:88` `reasoning_effort`)
- Modify: `packages/ziro-core/src/ziro/agent.py:380-439` (`create_agent`)
- Modify: `packages/ziro-core/src/ziro/profiles/spec_profile.py` (add loader)
- Test: `tests/test_plugin_config_spec.py`

**Interfaces:**
- Consumes: `ziro.spec.PluginConfig` (Task 1).
- Produces: `AgentSpec.plugins: PluginConfig | None = None`.
- Produces: `create_agent(plugins: PluginConfig | bool | Sequence[str] | None = None)` — normalizes shorthands to `PluginConfig`; `AgentSpec` only ever holds the object form.
- Produces: `SpecProfile.load_plugin_config() -> PluginConfig` — `spec.plugins` if set, else `PluginConfig(enabled=False)`.

- [ ] **Step 1: Write the failing test**

Create `tests/test_plugin_config_spec.py`:

```python
"""AgentSpec.plugins + create_agent(plugins=) + SDK default-off (plugin-config Task 3)."""
import pytest

from ziro.profiles.spec_profile import SpecProfile
from ziro.spec import AgentSpec, PluginConfig


def _gate(**kw):
    """The gate a create_agent(**kw) would resolve to, without building an Agent."""
    from ziro.agent import _normalize_plugins

    return SpecProfile(AgentSpec(plugins=_normalize_plugins(kw.get("plugins")))).load_plugin_config()


def test_spec_default_has_no_plugin_config():
    assert AgentSpec().plugins is None


def test_sdk_default_is_off():
    # Decision 1: create_agent surfaces zero plugins unless asked.
    assert SpecProfile(AgentSpec()).load_plugin_config().enabled is False


def test_plugins_true_means_all_installed():
    assert _gate(plugins=True).enabled is True
    assert _gate(plugins=True).allow == ()


def test_plugins_false_means_none():
    assert _gate(plugins=False).enabled is False


def test_plugins_sequence_becomes_allowlist():
    cfg = _gate(plugins=["cc/ralph-loop", "cc/caveman"])
    assert cfg.enabled is True
    assert cfg.allow == ("cc/ralph-loop", "cc/caveman")


def test_plugins_object_passes_through():
    obj = PluginConfig(enabled=True, deny=("bad/one",))
    cfg = _gate(plugins=obj)
    assert cfg is obj


def test_plugins_none_defers_to_surface_default_off():
    assert _gate(plugins=None).enabled is False


def test_spec_profile_honors_explicit_spec_plugins():
    spec = AgentSpec(plugins=PluginConfig(enabled=True, allow=("cc/x",)))
    cfg = SpecProfile(spec).load_plugin_config()
    assert cfg.enabled is True
    assert cfg.allow == ("cc/x",)


def test_spec_profile_never_reads_project_layers(tmp_path, monkeypatch):
    """A plugin_config.yaml on disk must not reach a spec-driven agent."""
    monkeypatch.chdir(tmp_path)
    (tmp_path / "plugin_config.yaml").write_text("enabled: true\n", encoding="utf-8")
    assert SpecProfile(AgentSpec()).load_plugin_config().enabled is False


def test_create_agent_accepts_plugins_kwarg():
    from ziro.agent import create_agent

    agent = create_agent(plugins=["cc/x"], name="t")
    assert agent._spec.plugins == PluginConfig(enabled=True, allow=("cc/x",))


def test_create_agent_rejects_spec_plus_plugins():
    from ziro.agent import create_agent

    with pytest.raises(ValueError, match="spec="):
        create_agent(spec=AgentSpec(), plugins=True)
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/test_plugin_config_spec.py -v`
Expected: FAIL — `ImportError: cannot import name '_normalize_plugins' from 'ziro.agent'`

- [ ] **Step 3: Add the `plugins` field to `AgentSpec`**

In `packages/ziro-core/src/ziro/spec.py`, add as the last field of `AgentSpec` (after `reasoning_effort: str | None = None` at `:88`):

```python
    plugins: PluginConfig | None = None
```

Extend the `AgentSpec` docstring with a sentence documenting the surface default:

```python
    ``plugins`` is the plugin policy gate; ``None`` means the surface default
    applies, which for a spec-driven agent is OFF (hermetic — a code-first agent
    must not inherit whatever plugins the developer happens to have installed).
```

- [ ] **Step 4: Add `_normalize_plugins` + the kwarg to `create_agent`**

In `packages/ziro-core/src/ziro/agent.py`, add above `create_agent` (before `:380`):

```python
def _normalize_plugins(
    plugins: "Union[PluginConfig, bool, Sequence[str], None]",
) -> "PluginConfig | None":
    """Normalize the ``plugins=`` shorthand to a ``PluginConfig``, mirroring how
    ``tools=`` normalizes to ``ToolConfig``. ``None`` stays None so ``SpecProfile``
    can apply the SDK's default-off surface default."""
    from ziro.spec import PluginConfig

    if plugins is None or isinstance(plugins, PluginConfig):
        return plugins
    if isinstance(plugins, bool):
        return PluginConfig(enabled=plugins)
    return PluginConfig(enabled=True, allow=tuple(plugins))
```

Add the kwarg to the signature (after `hooks=` at `:394`):

```python
    plugins: "Union[PluginConfig, bool, Sequence[str], None]" = None,
```

Add `plugins` to the mutual-exclusion tuple at `:402-405`:

```python
    field_kwargs = (
        llm, system_prompt, soul_prompt, tools, guardrails, memory, checkpointer,
        compaction, permissions, subagents, mcp_servers, hooks, reasoning_effort,
        plugins,
    )
```

Add to the `AgentSpec(...)` construction at `:431-438`:

```python
            reasoning_effort=reasoning_effort,
            plugins=_normalize_plugins(plugins),
```

Add `PluginConfig` to the `ziro.spec` import in `agent.py` (it already imports `AgentSpec`, `ToolConfig`, `Guardrails`).

- [ ] **Step 5: Add the loader to `SpecProfile`**

In `packages/ziro-core/src/ziro/profiles/spec_profile.py`, add beside `load_fs_config` (`:218-221`):

```python
    def load_plugin_config(self) -> "PluginConfig":
        """Plugin policy for a spec-driven agent. **Defaults to OFF** — a code-first
        agent surfaces zero plugins unless ``plugins=`` asked for them, so the same
        script behaves identically on two machines regardless of what is installed.
        Deliberately does NOT fall through to ``_MISSING``/library defaults: the
        library default (``PluginConfig()``, unset) would mean "plugins on"."""
        from ziro.spec import PluginConfig

        if self.spec.plugins is not None:
            return self.spec.plugins
        return PluginConfig(enabled=False)
```

Add `PluginConfig` to the `TYPE_CHECKING` import block of `spec_profile.py`.

- [ ] **Step 6: Run tests to verify they pass**

Run: `uv run pytest tests/test_plugin_config_spec.py -v`
Expected: PASS (11 tests)

- [ ] **Step 7: Verify the spec/profile equivalence suite still passes**

Run: `uv run pytest tests/ -k "spec_profile or loader_equivalence or create_agent" -q`
Expected: PASS

- [ ] **Step 8: Commit**

```bash
git add packages/ziro-core/src/ziro/spec.py packages/ziro-core/src/ziro/agent.py packages/ziro-core/src/ziro/profiles/spec_profile.py tests/test_plugin_config_spec.py
git commit -m "feat(plugins): AgentSpec.plugins + create_agent(plugins=) with SDK default-off"
```

---

### Task 4: The gate filter in `effective_active_ids`

**Files:**
- Modify: `packages/ziro-core/src/ziro/plugins/discovery.py:467-494`
- Test: `tests/test_plugin_config_gate.py`

**Interfaces:**
- Consumes: `ziro.spec.PluginConfig` (Task 1); `ziro.permissions.policy._matches(qname, globs) -> str | None`.
- Produces: `effective_active_ids(thread_id: str | None, *, gate: PluginConfig | None = None) -> set[str]` — the existing precedence walk, then the gate filter.
- Produces: `active_ids_from_configurable(configurable: dict | None) -> set[str]` — unchanged signature; now reads `configurable["plugin_gate"]`.
- Produces: `apply_plugin_gate(ids: set[str], gate: PluginConfig | None) -> set[str]` — the pure filter, exported for testing.

- [ ] **Step 1: Write the failing test**

Create `tests/test_plugin_config_gate.py`:

```python
"""effective_active_ids gate filter matrix (plugin-config Task 4)."""
import pytest

import ziro.plugins.discovery as disc
from ziro.plugins.models import Plugin
from ziro.plugins.registry import PluginRegistry
from ziro.spec import PluginConfig


@pytest.fixture
def three_plugins(monkeypatch):
    """A registry with cc/alpha, cc/beta, other/gamma — all installed-on."""
    reg = PluginRegistry()
    for pid in ("cc/alpha", "cc/beta", "other/gamma"):
        reg.add(Plugin(id=pid, name=pid.split("/")[-1]))
    monkeypatch.setattr(disc, "_REGISTRY", reg)
    monkeypatch.setattr(disc, "get_registry", lambda: reg)
    monkeypatch.setattr(disc, "load_enabled_state", lambda: {})
    monkeypatch.setattr(disc, "thread_plugin_overrides", lambda tid: {})
    return reg


def test_no_gate_is_todays_behavior(three_plugins):
    assert disc.effective_active_ids("t1") == {"cc/alpha", "cc/beta", "other/gamma"}


def test_gate_none_is_todays_behavior(three_plugins):
    assert disc.effective_active_ids("t1", gate=None) == {"cc/alpha", "cc/beta", "other/gamma"}


def test_unset_enabled_is_permissive(three_plugins):
    # AgentProfile surface default: enabled=None → plugins on.
    gate = PluginConfig()
    assert disc.effective_active_ids("t1", gate=gate) == {"cc/alpha", "cc/beta", "other/gamma"}


def test_master_off_yields_empty(three_plugins):
    gate = PluginConfig(enabled=False)
    assert disc.effective_active_ids("t1", gate=gate) == set()


def test_allow_intersects(three_plugins):
    gate = PluginConfig(enabled=True, allow=("cc/alpha",))
    assert disc.effective_active_ids("t1", gate=gate) == {"cc/alpha"}


def test_allow_supports_globs(three_plugins):
    gate = PluginConfig(enabled=True, allow=("cc/*",))
    assert disc.effective_active_ids("t1", gate=gate) == {"cc/alpha", "cc/beta"}


def test_deny_subtracts(three_plugins):
    gate = PluginConfig(enabled=True, deny=("other/gamma",))
    assert disc.effective_active_ids("t1", gate=gate) == {"cc/alpha", "cc/beta"}


def test_deny_wins_over_allow(three_plugins):
    gate = PluginConfig(enabled=True, allow=("cc/*",), deny=("cc/beta",))
    assert disc.effective_active_ids("t1", gate=gate) == {"cc/alpha"}


def test_unknown_id_in_allow_is_ignored_silently(three_plugins):
    gate = PluginConfig(enabled=True, allow=("cc/alpha", "not/installed"))
    assert disc.effective_active_ids("t1", gate=gate) == {"cc/alpha"}


def test_unknown_id_in_deny_is_ignored_silently(three_plugins):
    gate = PluginConfig(enabled=True, deny=("not/installed",))
    assert disc.effective_active_ids("t1", gate=gate) == {"cc/alpha", "cc/beta", "other/gamma"}


def test_gate_cannot_be_widened_by_a_thread_override(three_plugins, monkeypatch):
    """A thread override turns a plugin ON, but the gate still denies it."""
    monkeypatch.setattr(disc, "thread_plugin_overrides", lambda tid: {"cc/beta": True})
    monkeypatch.setattr(disc, "load_enabled_state", lambda: {"cc/beta": False})
    gate = PluginConfig(enabled=True, allow=("cc/alpha",))
    assert disc.effective_active_ids("t1", gate=gate) == {"cc/alpha"}


def test_thread_override_off_still_narrows_within_the_gate(three_plugins, monkeypatch):
    monkeypatch.setattr(disc, "thread_plugin_overrides", lambda tid: {"cc/alpha": False})
    gate = PluginConfig(enabled=True, allow=("cc/*",))
    assert disc.effective_active_ids("t1", gate=gate) == {"cc/beta"}


def test_configurable_carries_the_gate(three_plugins):
    cfg = {"thread_id": "t1", "plugin_gate": PluginConfig(enabled=True, allow=("cc/alpha",))}
    assert disc.active_ids_from_configurable(cfg) == {"cc/alpha"}


def test_configurable_without_gate_is_unchanged(three_plugins):
    assert disc.active_ids_from_configurable({"thread_id": "t1"}) == {
        "cc/alpha", "cc/beta", "other/gamma"}


def test_explicit_plugin_active_ids_short_circuits_the_gate(three_plugins):
    """A subagent inherits the parent's already-gated set; the gate is not re-applied
    (the parent could only ever have narrowed, never widened)."""
    cfg = {"thread_id": "t1", "plugin_active_ids": ["cc/beta"],
           "plugin_gate": PluginConfig(enabled=False)}
    assert disc.active_ids_from_configurable(cfg) == {"cc/beta"}


def test_apply_plugin_gate_is_pure():
    ids = {"a/one", "b/two"}
    out = disc.apply_plugin_gate(ids, PluginConfig(enabled=True, deny=("b/*",)))
    assert out == {"a/one"}
    assert ids == {"a/one", "b/two"}  # input not mutated
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/test_plugin_config_gate.py -v`
Expected: FAIL — `TypeError: effective_active_ids() got an unexpected keyword argument 'gate'`

- [ ] **Step 3: Implement the filter**

In `packages/ziro-core/src/ziro/plugins/discovery.py`, replace lines 467-494 (`effective_active_ids` and `active_ids_from_configurable`) with:

```python
def apply_plugin_gate(ids: set[str], gate: "PluginConfig | None") -> set[str]:
    """Filter an active-id set through a ``PluginConfig`` policy gate.

    ``gate=None`` or an unset ``enabled`` is permissive (today's behavior — the
    ``AgentProfile`` surface default). ``enabled=False`` yields nothing. ``allow``
    intersects, ``deny`` subtracts, and **deny wins** (mirroring F06's
    ``deny > allow`` precedence). Ids are matched with F06 glob semantics; an id in
    ``allow``/``deny`` that is not installed is ignored silently — ids may be
    installed later, and denying a not-yet-installed plugin is legitimate.
    """
    if gate is None:
        return ids
    if gate.enabled is False:
        return set()
    from ziro.permissions.policy import _matches

    out = ids
    if gate.allow:
        out = {i for i in out if _matches(i, list(gate.allow))}
    if gate.deny:
        out = {i for i in out if not _matches(i, list(gate.deny))}
    return out


def effective_active_ids(
    thread_id: str | None, *, gate: "PluginConfig | None" = None
) -> set[str]:
    """The set of plugin ids ACTIVE for ``thread_id``. Precedence per installed
    plugin: thread override → global default (``plugins_state.json``) → installed-on
    (True). ``thread_id`` None/legacy ⇒ pure global default. Builds the registry if
    needed so a fresh process resolves correctly.

    ``gate`` (plugin-config) is the POLICY ceiling applied after that walk: state
    says what is currently on, the gate says what is permitted at all. A thread
    override can narrow within the gate but can never widen past it.
    """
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
    return apply_plugin_gate(out, gate)


def active_ids_from_configurable(configurable: dict | None) -> set[str]:
    """The active set for a run, from its ``RunnableConfig`` configurable subset.
    An explicit ``plugin_active_ids`` (set by the subagent orchestrator so a child
    inherits its parent thread's set) wins — the parent already applied the gate,
    and it could only ever have narrowed, so a child cannot widen past it.
    Otherwise resolve from ``thread_id``, applying this run's ``plugin_gate``.
    """
    cfg = configurable or {}
    explicit = cfg.get("plugin_active_ids")
    if explicit is not None:
        return {str(x) for x in explicit}
    return effective_active_ids(cfg.get("thread_id"), gate=cfg.get("plugin_gate"))
```

Add to the `TYPE_CHECKING` block at the top of `discovery.py`:

```python
if TYPE_CHECKING:
    from ziro.spec import PluginConfig
```

(If `discovery.py` has no `TYPE_CHECKING` block, add `from typing import TYPE_CHECKING` to its imports first.)

- [ ] **Step 4: Run tests to verify they pass**

Run: `uv run pytest tests/test_plugin_config_gate.py -v`
Expected: PASS (16 tests)

- [ ] **Step 5: Verify no regression in the existing thread-scope suite**

Run: `uv run pytest tests/ -k "plugin" -q`
Expected: PASS — every existing plugin test still green (they all pass `gate=None` implicitly)

- [ ] **Step 6: Commit**

```bash
git add packages/ziro-core/src/ziro/plugins/discovery.py tests/test_plugin_config_gate.py
git commit -m "feat(plugins): PluginConfig gate filter in effective_active_ids"
```

---

### Task 5: `TurnRunner` wiring — resolve once, thread the gate, gate MCP

**Files:**
- Modify: `packages/ziro-core/src/ziro/runtime/runner.py` — `__init__` (~`:212`), `_build_config` (`:235-263`), `_rebuild` (`:343-354`), `_resync_plugin_mcp` (`:591-612`), `switch_agent` (`:544`)
- Test: `tests/test_plugin_config_seams.py` (created here, extended in Task 9)

**Interfaces:**
- Consumes: `AgentProfile.load_plugin_config()` (Task 2) / `SpecProfile.load_plugin_config()` (Task 3); `effective_active_ids(tid, *, gate=)` (Task 4).
- Produces: `TurnRunner.plugin_gate: PluginConfig | None` — resolved once per build.
- Produces: `configurable["plugin_gate"]` in every `RunnableConfig` the runner builds.

- [ ] **Step 1: Write the failing test**

Create `tests/test_plugin_config_seams.py`:

```python
"""TurnRunner threads the plugin gate (plugin-config Task 5)."""
from ziro.spec import PluginConfig


class _FakeProfile:
    agent_id = "fake"
    name = "fake"
    description = ""
    provider = None
    model = None
    reasoning_effort = None
    enabled = True
    config_dir = None
    agent_md_path = None
    skills: list = []

    def __init__(self, gate):
        self._gate = gate

    def load_plugin_config(self):
        return self._gate


def test_runner_resolves_the_gate_once_at_build(monkeypatch):
    from ziro.runtime import runner as R

    gate = PluginConfig(enabled=True, allow=("cc/x",))
    prof = _FakeProfile(gate)
    calls = []
    orig = prof.load_plugin_config
    prof.load_plugin_config = lambda: (calls.append(1), orig())[1]  # type: ignore[method-assign]

    resolved = R._resolve_plugin_gate(prof)
    assert resolved == gate
    assert len(calls) == 1


def test_resolve_plugin_gate_tolerates_a_profile_without_the_method():
    """A third-party duck-typed profile predating this feature must not crash."""
    from ziro.runtime import runner as R

    class _Old:
        pass

    assert R._resolve_plugin_gate(_Old()) is None


def test_resolve_plugin_gate_fails_soft_on_a_raising_loader():
    from ziro.runtime import runner as R

    class _Broken:
        def load_plugin_config(self):
            raise RuntimeError("boom")

    assert R._resolve_plugin_gate(_Broken()) is None


def test_build_config_carries_the_gate(monkeypatch):
    from ziro.runtime.runner import TurnRunner

    gate = PluginConfig(enabled=True, allow=("cc/x",))
    r = object.__new__(TurnRunner)  # bypass __init__ (no LLM/store needed)
    r.thread_id = "t1"
    r.user_id = "u"
    r.profile = _FakeProfile(gate)
    r.flavour = None
    r.active_provider = "openrouter"
    r.plugin_gate = gate

    cfg = TurnRunner._build_config(r)
    assert cfg["configurable"]["plugin_gate"] == gate
    # Existing keys untouched
    assert cfg["configurable"]["thread_id"] == "t1"
    assert cfg["configurable"]["flavour"] is None
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/test_plugin_config_seams.py -v`
Expected: FAIL — `AttributeError: module 'ziro.runtime.runner' has no attribute '_resolve_plugin_gate'`

- [ ] **Step 3: Add the resolver helper**

In `packages/ziro-core/src/ziro/runtime/runner.py`, add at module level (near the other module-level helpers such as `_flavour_safe_agent_id`):

```python
def _resolve_plugin_gate(profile) -> "PluginConfig | None":
    """This agent's plugin policy gate, or None (no gating) when the profile
    predates the feature or its loader fails. Best-effort like every other plugin
    seam: a gate error must never break a build."""
    loader = getattr(profile, "load_plugin_config", None)
    if loader is None:
        return None
    try:
        return loader()
    except Exception:  # noqa: BLE001 — plugin policy must never break the build
        return None
```

Add to the `TYPE_CHECKING` block of `runner.py`:

```python
    from ziro.spec import PluginConfig
```

- [ ] **Step 4: Resolve the gate at build**

In `TurnRunner.__init__`, immediately after `self.attach_cfg = self.profile.load_attachment_config()` (`:212`), add:

```python
        # plugin-config: the plugin policy ceiling for this agent, resolved ONCE
        # here and threaded into every RunnableConfig (configurable["plugin_gate"])
        # so each surfacing seam filters the thread's active set through it.
        self.plugin_gate = _resolve_plugin_gate(self.profile)
```

In `switch_agent`, immediately after the existing `self.attach_cfg = self.profile.load_attachment_config()` (`:544`), add:

```python
        self.plugin_gate = _resolve_plugin_gate(self.profile)
```

- [ ] **Step 5: Thread the gate into `configurable`**

In `_build_config` (`:235-263`), add one key to the `configurable` dict, after `"provider": self.active_provider,`:

```python
                # plugin-config: the policy ceiling every surfacing seam filters
                # the thread's active plugin set through (active_ids_from_configurable).
                # None ⇒ no gating (today's behavior).
                "plugin_gate": self.plugin_gate,
```

- [ ] **Step 6: Gate the two MCP seams**

In `_rebuild` (`:343-354`), change the `merge_plugin_mcp_servers` call to pass the gate:

```python
        mcp_cfg = merge_plugin_mcp_servers(
            self.profile.load_mcp_config(), headless=not self.interactive,
            active_ids=effective_active_ids(self.thread_id, gate=self.plugin_gate))
```

In `_resync_plugin_mcp` (`:591-612`), change:

```python
        active = effective_active_ids(self.thread_id, gate=getattr(self, "plugin_gate", None))
```

- [ ] **Step 7: Run tests to verify they pass**

Run: `uv run pytest tests/test_plugin_config_seams.py -v`
Expected: PASS (4 tests)

- [ ] **Step 8: Verify the runner suite is green**

Run: `uv run pytest tests/ -k "runner or turn or mcp_scope" -q`
Expected: PASS

- [ ] **Step 9: Commit**

```bash
git add packages/ziro-core/src/ziro/runtime/runner.py tests/test_plugin_config_seams.py
git commit -m "feat(plugins): TurnRunner resolves the plugin gate once and threads it"
```

---

### Task 6: Gate the hooks seam at fold time

**Files:**
- Modify: `packages/ziro-core/src/ziro/graph/graph.py:331-342`
- Test: `tests/test_plugin_config_seams.py` (extend)

**Interfaces:**
- Consumes: `_resolve_plugin_gate` semantics (Task 5 — but graph.py has `profile` in scope directly); `apply_plugin_gate(ids, gate)` (Task 4).
- Produces: gate-denied plugins' `HookSpec`s are never folded into `HooksConfig`, so they are never registered.

**Why fold-time, not runtime:** see "Deviations" above — `HookContext.config` is a flat 3-key dict rebuilt at 7 sites, one of which (`graph/interrupts.py:99`) passes `config={}`, so a runtime gate would fail open for notification hooks. The gate is static per build, so filtering at the fold is equivalent and airtight. `Hook.invoke`'s existing per-thread `plugin_id` gate is unchanged and still handles thread overlays.

- [ ] **Step 1: Write the failing test**

Append to `tests/test_plugin_config_seams.py`:

```python
def test_hooks_fold_honors_the_gate(monkeypatch):
    """A gate-denied plugin's hooks are never folded into HooksConfig."""
    import ziro.plugins.discovery as disc
    from ziro.graph.graph import _fold_plugin_hooks
    from ziro.hooks.models import HookEvent, HooksConfig, HookSpec

    specs = [
        HookSpec(name="alpha:UserPromptSubmit:0", event=HookEvent.pre_turn,
                 shell="echo hi", plugin_id="cc/alpha"),
        HookSpec(name="beta:UserPromptSubmit:0", event=HookEvent.pre_turn,
                 shell="echo hi", plugin_id="cc/beta"),
    ]
    monkeypatch.setattr(disc, "enabled_plugin_hook_specs", lambda **kw: specs)

    base = HooksConfig(hooks=[])
    out = _fold_plugin_hooks(base, PluginConfig(enabled=True, allow=("cc/alpha",)),
                             headless=False)
    assert [h.plugin_id for h in out.hooks] == ["cc/alpha"]


def test_hooks_fold_master_off_folds_nothing(monkeypatch):
    import ziro.plugins.discovery as disc
    from ziro.graph.graph import _fold_plugin_hooks
    from ziro.hooks.models import HookEvent, HooksConfig, HookSpec

    monkeypatch.setattr(disc, "enabled_plugin_hook_specs", lambda **kw: [
        HookSpec(name="a:X:0", event=HookEvent.pre_turn, shell="x", plugin_id="cc/a")])
    out = _fold_plugin_hooks(HooksConfig(hooks=[]), PluginConfig(enabled=False),
                             headless=False)
    assert out.hooks == []


def test_hooks_fold_no_gate_is_todays_behavior(monkeypatch):
    import ziro.plugins.discovery as disc
    from ziro.graph.graph import _fold_plugin_hooks
    from ziro.hooks.models import HookEvent, HooksConfig, HookSpec

    specs = [HookSpec(name="a:X:0", event=HookEvent.pre_turn, shell="x", plugin_id="cc/a")]
    monkeypatch.setattr(disc, "enabled_plugin_hook_specs", lambda **kw: specs)
    out = _fold_plugin_hooks(HooksConfig(hooks=[]), None, headless=False)
    assert [h.plugin_id for h in out.hooks] == ["cc/a"]


def test_hooks_fold_never_raises(monkeypatch):
    import ziro.plugins.discovery as disc
    from ziro.graph.graph import _fold_plugin_hooks
    from ziro.hooks.models import HooksConfig

    def _boom(**kw):
        raise RuntimeError("registry exploded")

    monkeypatch.setattr(disc, "enabled_plugin_hook_specs", _boom)
    base = HooksConfig(hooks=[])
    assert _fold_plugin_hooks(base, None, headless=False) is base
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/test_plugin_config_seams.py -k hooks_fold -v`
Expected: FAIL — `ImportError: cannot import name '_fold_plugin_hooks' from 'ziro.graph.graph'`

- [ ] **Step 3: Extract + gate the fold**

In `packages/ziro-core/src/ziro/graph/graph.py`, add at module level:

```python
def _fold_plugin_hooks(hooks_cfg, gate, *, headless: bool):
    """Fold enabled plugins' CC hooks into ``hooks_cfg``, filtered by the plugin
    policy ``gate``.

    Gated HERE rather than in ``Hook.invoke`` because ``HookContext.config`` is a
    flat, hand-picked subset rebuilt at 7 sites (one of which passes ``{}``), so a
    runtime gate would fail open for notification hooks. The gate is static per
    build, so a gate-denied plugin's hooks are simply never registered. The
    per-thread ``plugin_id`` gate in ``Hook.invoke`` is unaffected and still applies.

    Never raises — plugin surfacing must never break the build.
    """
    try:
        from ziro.plugins.discovery import (
            apply_plugin_gate,
            enabled_plugin_hook_specs,
            get_registry,
        )

        get_registry()  # ensure the registry is built so plugin hooks surface
        plugin_hooks = enabled_plugin_hook_specs(headless=headless)
        if not plugin_hooks:
            return hooks_cfg
        ids = {h.plugin_id for h in plugin_hooks if h.plugin_id}
        permitted = apply_plugin_gate(ids, gate)
        plugin_hooks = [h for h in plugin_hooks if h.plugin_id in permitted]
        if not plugin_hooks:
            return hooks_cfg
        return hooks_cfg.model_copy(update={"hooks": [*hooks_cfg.hooks, *plugin_hooks]})
    except Exception:  # noqa: BLE001 — plugin surfacing must never break the build
        return hooks_cfg
```

Replace the inline block at `:331-342` with:

```python
    if register_interrupt_runner:
        hooks_cfg = _fold_plugin_hooks(
            hooks_cfg, _resolve_plugin_gate(profile), headless=headless)
    runner = HookRunner(HookRegistry.from_config(hooks_cfg))
```

Import the resolver at the top of the `build_graph` body (or module level):

```python
from ziro.runtime.runner import _resolve_plugin_gate
```

**If that import is circular** (`runtime.runner` imports `graph.graph`), instead move `_resolve_plugin_gate` into `packages/ziro-core/src/ziro/plugins/discovery.py` and import it from there in BOTH `graph.py` and `runner.py`. Verify with:

Run: `uv run python -c "import ziro.graph.graph"`
Expected: no `ImportError` / no circular-import traceback. If it fails, do the move and update Task 5's import.

- [ ] **Step 4: Run tests to verify they pass**

Run: `uv run pytest tests/test_plugin_config_seams.py -v`
Expected: PASS (8 tests)

- [ ] **Step 5: Verify the hooks suite is green**

Run: `uv run pytest tests/ -k "hook" -q`
Expected: PASS — `test_plugin_hooks.py` and `test_plugin_hook_gate.py` unchanged

- [ ] **Step 6: Commit**

```bash
git add packages/ziro-core/src/ziro/graph/graph.py tests/test_plugin_config_seams.py
git commit -m "feat(plugins): gate plugin hooks at fold time in build_graph"
```

---

### Task 7: Macro seam + `/plugins enable` refusal

**Files:**
- Modify: `app/commands/prompt_macros.py:90-116` (`make_prompt_command`)
- Modify: `app/commands/builtins.py:1013-1029` (`/plugins enable|disable`)
- Modify: `app/tui/app.py:793-816` (`_apply_plugin_toggle`)
- Test: `tests/test_plugin_config_seams.py` (extend)

**Interfaces:**
- Consumes: `effective_active_ids(tid, *, gate=)` (Task 4); `apply_plugin_gate(ids, gate)` (Task 4); `TurnRunner.plugin_gate` (Task 5).
- Produces: `app.commands.prompt_macros._session_gate(session) -> PluginConfig | None` — the gate for a slash-command dispatch, read off the session or its runner.
- Produces: `app.commands.prompt_macros.plugin_gate_denies(plugin_id, gate) -> bool` — shared by the macro seam and both `/plugins` handlers.

- [ ] **Step 1: Write the failing test**

Append to `tests/test_plugin_config_seams.py`:

```python
def test_session_gate_reads_the_runner(monkeypatch):
    from app.commands.prompt_macros import _session_gate

    gate = PluginConfig(enabled=True, allow=("cc/x",))

    class _S:
        pass

    s = _S()
    s.runner = type("R", (), {"plugin_gate": gate})()
    assert _session_gate(s) == gate


def test_session_gate_prefers_a_direct_attribute():
    from app.commands.prompt_macros import _session_gate

    gate = PluginConfig(enabled=False)
    s = type("S", (), {"plugin_gate": gate})()
    assert _session_gate(s) == gate


def test_session_gate_is_none_when_absent():
    from app.commands.prompt_macros import _session_gate

    assert _session_gate(type("S", (), {})()) is None


def test_plugin_gate_denies():
    from app.commands.prompt_macros import plugin_gate_denies

    assert plugin_gate_denies("cc/x", PluginConfig(enabled=False)) is True
    assert plugin_gate_denies("cc/x", PluginConfig(enabled=True, allow=("cc/y",))) is True
    assert plugin_gate_denies("cc/x", PluginConfig(enabled=True, deny=("cc/x",))) is True
    assert plugin_gate_denies("cc/x", PluginConfig(enabled=True, allow=("cc/*",))) is False
    assert plugin_gate_denies("cc/x", None) is False


def test_macro_declines_when_gate_denies(monkeypatch, capsys):
    from rich.console import Console

    from app.commands.prompt_macros import make_prompt_command

    cmd = make_prompt_command("x:go", "do $ARGUMENTS", "d", "cc/x")

    class _S:
        thread_id = "t1"
        plugin_gate = PluginConfig(enabled=False)
        pending_human = None

    s = _S()
    console = Console(record=True, width=100)
    cmd.handler(s, "args", console)
    assert s.pending_human is None  # no turn queued
    assert "not active" in console.export_text()
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/test_plugin_config_seams.py -k "session_gate or gate_denies or macro_declines" -v`
Expected: FAIL — `ImportError: cannot import name '_session_gate' from 'app.commands.prompt_macros'`

- [ ] **Step 3: Add the helpers to `prompt_macros.py`**

In `app/commands/prompt_macros.py`, add at module level:

```python
def _session_gate(session) -> "PluginConfig | None":
    """This session's plugin policy gate. A slash-command dispatch has no
    ``RunnableConfig``, so read it off the session (TUI shim) or its runner
    (``TurnRunner.plugin_gate``). None ⇒ no gating."""
    gate = getattr(session, "plugin_gate", None)
    if gate is not None:
        return gate
    return getattr(getattr(session, "runner", None), "plugin_gate", None)


def plugin_gate_denies(plugin_id: str, gate: "PluginConfig | None") -> bool:
    """Whether ``gate`` forbids ``plugin_id`` outright (policy, not the per-thread
    toggle). Shared by the macro seam and the ``/plugins enable|disable`` handlers."""
    from ziro.plugins.discovery import apply_plugin_gate

    return not apply_plugin_gate({plugin_id}, gate)
```

- [ ] **Step 4: Pass the gate at the macro seam**

In `make_prompt_command`'s `_handler` (`prompt_macros.py:100-110`), change:

```python
        if plugin_id not in effective_active_ids(
            getattr(session, "thread_id", None), gate=_session_gate(session)
        ):
```

- [ ] **Step 5: Refuse a gate-denied `/plugins enable` in the REPL handler**

In `app/commands/builtins.py`, inside the `if sub in ("enable", "disable"):` block, immediately after the `known` check (`:1020-1023`) and before `set_thread_plugin`:

```python
        from app.commands.prompt_macros import _session_gate, plugin_gate_denies

        gate = _session_gate(session)
        if want and plugin_gate_denies(rest, gate):
            # Refuse loudly (plugin-config): policy denies it, so writing a thread
            # override would be a lie — the seams would ignore it anyway.
            console.print(
                f"[red]Plugin '{rest}' is denied by this project's plugin policy "
                f"(plugin_config.yaml).[/red] [dim]No thread override written.[/dim]"
            )
            return CommandResult()
```

- [ ] **Step 6: Refuse a gate-denied toggle in the TUI handler**

In `app/tui/app.py`'s `_apply_plugin_toggle` (`:793-816`), immediately after the `tid is None` guard and before `set_thread_plugin`:

```python
        if enable:
            from app.commands.prompt_macros import plugin_gate_denies

            gate = getattr(self.runner, "plugin_gate", None)
            if plugin_gate_denies(plugin_id, gate):
                self.notify(
                    f"'{plugin_id}' is denied by this project's plugin policy "
                    f"(plugin_config.yaml).",
                    severity="error",
                )
                return
```

- [ ] **Step 7: Run tests to verify they pass**

Run: `uv run pytest tests/test_plugin_config_seams.py -v`
Expected: PASS (13 tests)

- [ ] **Step 8: Verify the command + macro suites are green**

Run: `uv run pytest tests/ -k "macro or command or plugin_panel" -q`
Expected: PASS

- [ ] **Step 9: Commit**

```bash
git add app/commands/prompt_macros.py app/commands/builtins.py app/tui/app.py tests/test_plugin_config_seams.py
git commit -m "feat(plugins): gate prompt macros + refuse gate-denied /plugins enable"
```

---

### Task 8: `preapproved_marketplaces` auto-register

**Files:**
- Modify: `packages/ziro-core/src/ziro/plugins/marketplace.py` (append after `list_marketplaces`, `:98`)
- Modify: `packages/ziro-core/src/ziro/runtime/runner.py` (call from `__init__`, after the gate resolves)
- Test: `tests/test_plugin_config_seams.py` (extend)

**Interfaces:**
- Consumes: `PluginConfig.preapproved_marketplaces` (Task 1); `add_marketplace(name, source, ref=None) -> None` (existing, upsert/idempotent).
- Produces: `ziro.plugins.marketplace.register_preapproved(gate: PluginConfig | None) -> int` — registers each origin, returns the count registered.

**Discovery-only (decision 3):** this auto-registers a *fetch origin* so `ziro plugin install market:plugin` resolves without a manual `marketplace add`. It does NOT skip the consent manifest and does NOT grant trust — `install` still stages → renders the manifest → requires an explicit decision. Never let this touch `trust.py`.

- [ ] **Step 1: Write the failing test**

Append to `tests/test_plugin_config_seams.py`:

```python
def test_register_preapproved_registers_each_origin(tmp_path, monkeypatch):
    monkeypatch.setenv("ZIRO_HOME", str(tmp_path / "home"))
    from ziro.plugins.marketplace import list_marketplaces, register_preapproved

    gate = PluginConfig(preapproved_marketplaces=(
        "https://github.com/acme/ziro-marketplace",
        "https://github.com/other/market",
    ))
    assert register_preapproved(gate) == 2
    markets = list_marketplaces()
    assert "ziro-marketplace" in markets
    assert markets["ziro-marketplace"]["source"] == "https://github.com/acme/ziro-marketplace"
    assert "market" in markets


def test_register_preapproved_is_idempotent(tmp_path, monkeypatch):
    monkeypatch.setenv("ZIRO_HOME", str(tmp_path / "home"))
    from ziro.plugins.marketplace import list_marketplaces, register_preapproved

    gate = PluginConfig(preapproved_marketplaces=("https://github.com/acme/m",))
    register_preapproved(gate)
    register_preapproved(gate)
    assert len(list_marketplaces()) == 1


def test_register_preapproved_no_gate_is_a_noop(tmp_path, monkeypatch):
    monkeypatch.setenv("ZIRO_HOME", str(tmp_path / "home"))
    from ziro.plugins.marketplace import list_marketplaces, register_preapproved

    assert register_preapproved(None) == 0
    assert register_preapproved(PluginConfig()) == 0
    assert list_marketplaces() == {}


def test_register_preapproved_never_raises(tmp_path, monkeypatch):
    monkeypatch.setenv("ZIRO_HOME", str(tmp_path / "home"))
    import ziro.plugins.marketplace as M

    def _boom(*a, **kw):
        raise OSError("disk full")

    monkeypatch.setattr(M, "add_marketplace", _boom)
    assert M.register_preapproved(PluginConfig(preapproved_marketplaces=("x",))) == 0


def test_register_preapproved_does_not_grant_trust(tmp_path, monkeypatch):
    """Decision 3: preapproved marketplaces are discovery-only."""
    monkeypatch.setenv("ZIRO_HOME", str(tmp_path / "home"))
    from ziro.core import trust
    from ziro.plugins.marketplace import register_preapproved

    register_preapproved(PluginConfig(preapproved_marketplaces=(
        "https://github.com/acme/ziro-marketplace",)))
    # Nothing was written to the trust ledger.
    assert not trust.is_plugin_trusted("acme/anything", tmp_path)
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/test_plugin_config_seams.py -k preapproved -v`
Expected: FAIL — `ImportError: cannot import name 'register_preapproved' from 'ziro.plugins.marketplace'`

- [ ] **Step 3: Implement `register_preapproved`**

In `packages/ziro-core/src/ziro/plugins/marketplace.py`, append after `list_marketplaces` (`:98`):

```python
def _market_name_from_source(source: str) -> str:
    """A registry name for a preapproved origin: the last path segment, minus a
    trailing ``.git``. ``https://github.com/acme/ziro-marketplace`` → ``ziro-marketplace``."""
    name = source.rstrip("/").rsplit("/", 1)[-1]
    return name[:-4] if name.endswith(".git") else name


def register_preapproved(gate) -> int:
    """Auto-register a ``PluginConfig``'s ``preapproved_marketplaces`` as fetch
    origins. Returns how many were registered.

    **Discovery-only** (plugin-config decision 3): this registers *where plugins may
    be fetched from*, nothing more. It does NOT skip the consent manifest and does
    NOT grant trust — ``install`` still stages, renders the manifest, and requires an
    explicit human decision. Auto-trust was rejected precisely because it would chain
    ``.ziro/plugin_config.yaml`` in a trusted folder → remote URL → arbitrary shell
    execution with no human in the loop.

    ``add_marketplace`` is an idempotent upsert, so this is safe to call every build.
    Never raises (marketplace tolerance).
    """
    if gate is None or not getattr(gate, "preapproved_marketplaces", ()):
        return 0
    n = 0
    for source in gate.preapproved_marketplaces:
        try:
            add_marketplace(_market_name_from_source(str(source)), str(source))
            n += 1
        except Exception:  # noqa: BLE001 — a bad origin never breaks a build
            continue
    return n
```

- [ ] **Step 4: Call it from `TurnRunner.__init__`**

In `packages/ziro-core/src/ziro/runtime/runner.py`, immediately after `self.plugin_gate = _resolve_plugin_gate(self.profile)` (added in Task 5 Step 4):

```python
        # plugin-config: register any preapproved marketplaces as fetch origins.
        # Discovery-only — consent + trust are untouched. Best-effort.
        try:
            from ziro.plugins.marketplace import register_preapproved

            register_preapproved(self.plugin_gate)
        except Exception:  # noqa: BLE001 — never break a build on a marketplace
            pass
```

- [ ] **Step 5: Run tests to verify they pass**

Run: `uv run pytest tests/test_plugin_config_seams.py -v`
Expected: PASS (18 tests)

- [ ] **Step 6: Verify the marketplace suite is green**

Run: `uv run pytest tests/test_plugin_marketplace.py -q`
Expected: PASS

- [ ] **Step 7: Commit**

```bash
git add packages/ziro-core/src/ziro/plugins/marketplace.py packages/ziro-core/src/ziro/runtime/runner.py tests/test_plugin_config_seams.py
git commit -m "feat(plugins): auto-register preapproved_marketplaces (discovery-only)"
```

---

### Task 9: Seam coverage, regression proof, and docs

**Files:**
- Test: `tests/test_plugin_config_seams.py` (extend — skills + subagents seams)
- Modify: `CLAUDE.md` (Track J plugins section + Key Modules table)

**Interfaces:**
- Consumes: everything from Tasks 1-8.

- [ ] **Step 1: Write the two remaining seam tests**

Append to `tests/test_plugin_config_seams.py`:

```python
# --- seam coverage: skills + subagents honor a master-off gate ----------------


def test_skills_seam_honors_master_off(monkeypatch):
    """A gate-denied plugin's skills are dropped from search results."""
    import ziro.plugins.discovery as disc
    from ziro.rag.retriever import _filter_plugin_skills

    monkeypatch.setattr(disc, "plugin_skill_owners", lambda: {"pskill": "cc/x"})
    monkeypatch.setattr(disc, "effective_active_ids",
                        lambda tid, gate=None: set() if gate and gate.enabled is False
                        else {"cc/x"})

    class _Doc:
        def __init__(self, name):
            self.metadata = {"skill_name": name}

    docs = [_Doc("pskill"), _Doc("native")]

    off = {"configurable": {"thread_id": "t1", "plugin_gate": PluginConfig(enabled=False)}}
    kept = _filter_plugin_skills(docs, off)
    assert [d.metadata["skill_name"] for d in kept] == ["native"]

    on = {"configurable": {"thread_id": "t1", "plugin_gate": PluginConfig(enabled=True)}}
    kept = _filter_plugin_skills(docs, on)
    assert [d.metadata["skill_name"] for d in kept] == ["pskill", "native"]


def test_subagents_seam_honors_master_off(monkeypatch):
    """A gate-denied plugin's subagent is refused at spawn."""
    import ziro.plugins.discovery as disc
    from ziro.subagents.tool import _plugin_gate as seam

    monkeypatch.setattr(disc, "plugin_subagent_owners", lambda: {"x:scout": "cc/x"})
    monkeypatch.setattr(disc, "effective_active_ids",
                        lambda tid, gate=None: set() if gate and gate.enabled is False
                        else {"cc/x"})

    off = {"configurable": {"thread_id": "t1", "plugin_gate": PluginConfig(enabled=False)}}
    assert "not active" in (seam("x:scout", off) or "")

    on = {"configurable": {"thread_id": "t1", "plugin_gate": PluginConfig(enabled=True)}}
    assert seam("x:scout", on) is None

    # A native subagent is never gated.
    assert seam("scout", off) is None


# --- regression: no plugin_config.yaml anywhere ⇒ today's behavior ------------


def test_no_config_anywhere_yields_todays_active_set(monkeypatch):
    import ziro.plugins.discovery as disc
    from ziro.plugins.models import Plugin
    from ziro.plugins.registry import PluginRegistry

    reg = PluginRegistry()
    for pid in ("cc/alpha", "cc/beta"):
        reg.add(Plugin(id=pid, name=pid.split("/")[-1]))
    monkeypatch.setattr(disc, "_REGISTRY", reg)
    monkeypatch.setattr(disc, "get_registry", lambda: reg)
    monkeypatch.setattr(disc, "load_enabled_state", lambda: {"cc/beta": False})
    monkeypatch.setattr(disc, "thread_plugin_overrides", lambda tid: {})

    # An AgentProfile with no plugin_config.yaml resolves to all-unset.
    from ziro.spec import PluginConfig as PC

    ungated = disc.effective_active_ids("t1")
    gated_by_unset = disc.effective_active_ids("t1", gate=PC())
    assert ungated == gated_by_unset == {"cc/alpha"}
```

- [ ] **Step 2: Run the full seam suite**

Run: `uv run pytest tests/test_plugin_config_seams.py -v`
Expected: PASS (21 tests)

- [ ] **Step 3: Run the whole plugin + spec suite for regressions**

Run: `uv run pytest tests/ -k "plugin or spec or profile or trust or hook or macro" -q`
Expected: PASS, zero failures

- [ ] **Step 4: Type check**

Run: `uv run mypy .`
Expected: no new errors introduced by these files (pre-existing errors elsewhere are acceptable — compare against `git stash && uv run mypy . && git stash pop` if unsure)

- [ ] **Step 5: Run the full test suite**

Run: `uv run pytest -q -x`
Expected: PASS. Known-flaky exceptions (see project memory): `launch_sync` env-fail, the pageup Pilot flake, and `test_config` needing a real `OPENROUTER_API_KEY`. If one of those three fails, re-run it alone to confirm it is the known flake and not a regression.

- [ ] **Step 6: Document in `CLAUDE.md`**

In the **"Plugins — Track J"** section, append this bullet after the "Thread-scoped activation" bullet:

```markdown
- **Plugin policy (`plugin_config.yaml`)** — activation (thread override → global
  default → installed-on) now resolves under a POLICY gate: `PluginConfig`
  (`ziro/spec.py`, frozen dataclass — `enabled: bool | None`, `allow`/`deny` globs
  matched with F06 semantics, `preapproved_marketplaces`). **Config is a gate; state
  stays state** — `plugin_config.yaml` says what is *permitted*, `plugins_state.json`
  + thread overrides keep saying what is *currently on*; a thread override can narrow
  within the gate but never widen past it. `AgentProfile.load_plugin_config()`
  resolves the file through `_resolve` (per-agent dir → project `.ziro` → `~/.ziro`;
  **no bundled file ships** — a bundled copy would win every lookup and defeat
  SDK-default-off), and `plugin_config.yaml` joins `DANGEROUS_PROJECT_FILES` so an
  untrusted project layer is skipped wholesale. Enforcement is one filter stage in
  `effective_active_ids(thread_id, *, gate=None)` (`apply_plugin_gate`), which every
  runtime seam funnels through; `TurnRunner` resolves the gate once at build and
  threads it as `configurable["plugin_gate"]`. The hooks seam is gated at **fold
  time** (`graph.py::_fold_plugin_hooks`) instead, because `HookContext.config` is a
  flat hand-picked dict rebuilt at 7 sites (one passing `{}`) — a runtime gate would
  fail open there. A malformed `plugin_config.yaml` **fails closed**
  (`PluginConfig(enabled=False)` + a loud warning) — the file existing means the
  author meant to constrain something. `preapproved_marketplaces` is
  **discovery-only**: it auto-registers fetch origins (`marketplace.register_preapproved`),
  never skips the consent manifest, never grants trust.
- **SDK is hermetic** — `create_agent` surfaces **zero** plugins by default
  (`SpecProfile.load_plugin_config()` → `PluginConfig(enabled=False)` when
  `spec.plugins is None`), so the same script behaves identically on two machines.
  Opt in with `create_agent(plugins=...)`: `True` (all installed), `["cc/x"]` (an
  allowlist), `False` (none), or a full `PluginConfig`. Normalizes to
  `AgentSpec.plugins: PluginConfig | None` the same way `tools=` normalizes to
  `ToolConfig`.
```

In the **Key Modules** table, add these rows after the `ziro/spec.py` row:

```markdown
| `ziro/plugins/discovery.py` | `apply_plugin_gate(ids, gate)` + `effective_active_ids(tid, *, gate=)` — the plugin activation walk and its policy filter |
| `ziro/plugins/marketplace.py` | `register_preapproved(gate)` — auto-register `preapproved_marketplaces` fetch origins (discovery-only; no consent skip, no trust) |
```

Update the `ziro/spec.py` row to mention the new type:

```markdown
| `ziro/spec.py` | Phase 3: `AgentSpec`/`ToolConfig`/`Guardrails`/`PluginConfig` — the frozen object tree `create_agent` builds and `ziro.profiles.load` parses YAML into |
```

Add to the **Planning docs** paragraph:

```markdown
See `docs/superpowers/specs/2026-07-14-plugin-config-design.md` and
`docs/superpowers/plans/2026-07-14-plugin-config.md` for the plugin policy gate.
```

- [ ] **Step 7: Mark the spec as implemented**

In `docs/superpowers/specs/2026-07-14-plugin-config-design.md`, change line 4:

```markdown
**Status:** implemented (see `docs/superpowers/plans/2026-07-14-plugin-config.md`)
```

- [ ] **Step 8: Commit**

```bash
git add tests/test_plugin_config_seams.py CLAUDE.md docs/superpowers/specs/2026-07-14-plugin-config-design.md
git commit -m "test(plugins): seam coverage + regression proof for the plugin gate; docs"
```

---

## Self-Review

**Spec coverage:**

| Spec requirement | Task |
|---|---|
| `PluginConfig` type in `ziro/spec.py`, 4 fields, unset≠false | 1 |
| `plugin_config.yaml` file format | 1 |
| Malformed → fail closed + loud warning | 1 |
| `AgentProfile.load_plugin_config()` via `_resolve` | 2 |
| Layer chain (per-agent → project → user → bundled) | 2 |
| No bundled `plugin_config.yaml` | 1 (Step 6 verifies) |
| Trust: `DANGEROUS_PROJECT_FILES` membership | 2 |
| `AgentSpec.plugins` field | 3 |
| `create_agent(plugins=)` + 5 shorthand forms | 3 |
| `SpecProfile.load_plugin_config()` → SDK default off | 3 |
| `effective_active_ids(..., gate=)` filter stage | 4 |
| enabled=False → ∅ / allow → intersect / deny → subtract | 4 |
| Unknown ids ignored silently | 4 |
| Subagent inheritance short-circuits | 4 |
| `configurable["plugin_gate"]`, resolved once at build | 5 |
| Seam: MCP | 5 |
| Seam: hooks | 6 |
| Seam: skills | 4 (mechanism) + 9 (test) |
| Seam: subagents | 4 (mechanism) + 9 (test) |
| Seam: macros | 7 |
| Gate-denied `/plugins enable` refused loudly | 7 |
| `preapproved_marketplaces` discovery-only | 8 |
| Testing: gate resolution / filter matrix / SDK default / trust / seam coverage / regression / isolation | 1-9 |

No gaps. Out-of-scope items (retiring `plugins_state.json`, `meta.yaml plugins:`, marketplace trust delegation) are correctly absent.

**Placeholder scan:** none — every code step carries complete code; every test step carries real assertions; every run step has an exact command and expected output.

**Type consistency:** `PluginConfig(enabled, allow, deny, preapproved_marketplaces)` is used identically in Tasks 1-9. `apply_plugin_gate(ids, gate)`, `effective_active_ids(tid, *, gate=None)`, `_resolve_plugin_gate(profile)`, `_fold_plugin_hooks(hooks_cfg, gate, *, headless)`, `_session_gate(session)`, `plugin_gate_denies(plugin_id, gate)`, `register_preapproved(gate)` — each defined once and called with matching arity everywhere.

**Known risk flagged for the implementer:** Task 6 Step 3 has a conditional branch for a possible circular import (`graph.graph` ↔ `runtime.runner`). It carries the exact verification command and the exact fallback (move `_resolve_plugin_gate` into `plugins/discovery.py`, import from both). If the fallback is taken, Task 5's import line changes accordingly.
