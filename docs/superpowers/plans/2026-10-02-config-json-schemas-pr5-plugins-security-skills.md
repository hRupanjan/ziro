# Config JSON Schemas, PR 5 (`plugins`, `security`, `skills`) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** The per-agent `plugins` gate and the layer-root `security` and `skills` sections are read through Pydantic models, their published schemas flag a misspelled key, and a broken agent config can no longer open the plugin gate.

**Architecture:** `PluginsSection` (validation and schema only) joins `ziro/spec.py` beside the public frozen `PluginConfig` dataclass, which stays the runtime type. `load_plugin_config` validates strictly through the model and keeps failing closed as a whole; its warning moves from `warnings.warn` (stderr) to the `ziro.config` logger. `SecurityConfig` and `SkillsConfig` join `ziro/core/resources.py` and are validated leniently from the merged layer sections. `LayerSettings.security` / `.skills` and `AgentSettings.plugins` switch from open placeholders to the models.

**Tech Stack:** Python 3.11, Pydantic 2.13, PyYAML, stdlib `logging`, pytest, jsonschema (test only).

**Spec:** `docs/superpowers/specs/2026-10-01-config-json-schemas-design.md` (rollout PR 5 of 6; sections 1 and 3).

## Global Constraints

- Invariant: every config that loads today loads to the same values afterwards, except the rows under "Intentional differences".
- `plugins` fails closed **as a whole**: any invalid field, unknown key, non-mapping or unreadable file gives `PluginConfig(enabled=False)` (zero plugins) plus one warning. Never a per-field fallback: dropping `allow` or `deny` widens the plugin set. (Owner decision 2026-10-02; this is the "gate itself is invalid" case of the spec table.)
- Loader warnings go only to `logging.getLogger("ziro.config")`, never `warnings.warn`, stdout or stderr: `load_plugin_config` runs during the graph build on the TUI's background thread and in background jobs.
- `PluginConfig` (frozen dataclass, public SDK type in `ziro/spec.py`) does not change. `PluginsSection` exists for validation and the schema.
- `security.fs_deny_paths` only ever extends the floor; every value shape becomes strings and nothing is dropped (a dropped entry would shrink the deny set). An untrusted project layer still contributes (extend-only, unchanged).
- `skills.ref_extensions`: `null` or a missing key means the defaults (unchanged); one string is a one-item list (owner decision) and any other shape becomes strings, so a written value can only narrow the list, never fall back to the wider defaults. The untrusted-project skip is unchanged.
- YAML syntax errors in a layer-root `settings.yaml` keep raising from `_layer_section` (unchanged; out of scope).
- Runtime models stay `extra="ignore"` except `PluginsSection`, which keeps today's unknown-key rejection (`extra="forbid"`): an unknown key in a plugin gate is a typo that must fail closed.
- `v1` additive-only. After a model change run `uv run --no-sync ziro schema --write` and commit.
- ziro-core never imports `app`. No em-dashes in user-facing text. Keep `uv run --no-sync mypy .` green. `uv run --no-sync` for every command; pytest serially or `-n 4` at most.

### Intentional differences

| Input | Before | After |
|---|---|---|
| YAML syntax error anywhere in an agent's `settings.yaml` (any section) | plugin gate resolves to `None`: every installed plugin surfaces, `deny` ignored | `PluginConfig(enabled=False)`: zero plugins, plus a warning |
| a profile whose `load_plugin_config` raises | gate `None` (permissive) | gate `PluginConfig(enabled=False)` |
| any invalid plugin config | `warnings.warn` (stderr, once per location) | one `ziro.config` warning (tui.log under the TUI); still zero plugins |
| `security.fs_deny_paths: "*.secret"` (one string) | ignored | `["*.secret"]` added to the floor |
| `security.fs_deny_paths: {a: 1}` (mapping) | ignored | its keys added to the floor |
| `skills.ref_extensions: md` (one string) | ignored, defaults apply | only `.md` (narrower) |
| `skills.ref_extensions: {md: true}` or a number | ignored, defaults apply | the keys / the value as text (narrower) |

## Review Focus

1. **A broken `shell:` section in an agent's `settings.yaml` with `plugins: {deny: [cc/*]}` in the same file.** Expected: zero plugins, never every plugin. Pinned in Task 2 (`test_yaml_error_in_settings_fails_closed`).
2. **`plugins: {enabled: true, allow: [1]}`.** Expected: zero plugins plus a warning, not "allow everything". Pinned in Task 1 (`test_invalid_field_fails_closed_whole`).
3. **Loader warnings off the console.** Expected: an invalid plugin file writes nothing to stderr; the warning is on `ziro.config`. Pinned in Task 1 (`test_warning_is_logged_not_printed`).
4. **`security.fs_deny_paths: [".env", 7]`.** Expected: both entries (as strings) in the floor; nothing dropped. Pinned in Task 3 (`test_security_coercions`).
5. **An untrusted project layer with `skills.ref_extensions: [".exe"]`.** Expected: still ignored (unchanged trust skip). Pinned by the existing `tests/test_rag_tools.py` untrusted case; Task 3 re-runs it.

---

## File structure

| Path | Responsibility |
|---|---|
| `packages/ziro-core/src/ziro/spec.py` (modify) | `PluginsSection` |
| `packages/ziro-core/src/ziro/core/config.py:372-448` (modify) | `load_plugin_config` validates through `PluginsSection`, logs via `ziro.config` |
| `packages/ziro-core/src/ziro/core/agent_profiles.py` (`load_plugin_config`) (modify) | unreadable section fails closed |
| `packages/ziro-core/src/ziro/plugins/discovery.py:471-488` (modify) | a raising loader fails closed |
| `packages/ziro-core/src/ziro/core/resources.py` (modify) | `SecurityConfig`, `SkillsConfig`; `fs_deny_floor`, `skill_ref_extensions` use them |
| `packages/ziro-core/src/ziro/schemas/settings.py` (modify) | typed `plugins`, `security`, `skills` |
| `apps/web/public/schemas/v1/*.json` (regenerate) | published schemas |
| `AGENTS.md` (modify) | the typed-sections sentence; the plugin-gate fail-closed note |
| `tests/test_plugin_section.py`, `tests/test_layer_sections.py` (create) | new tests |
| `tests/test_plugin_config.py`, `tests/test_plugin_config_seams.py`, `tests/test_schemas_build.py` (modify) | follow the new warning channel and fail-closed gate |

---

### Task 1: `PluginsSection` and the plugin loader

**Files:**
- Modify: `packages/ziro-core/src/ziro/spec.py`
- Modify: `packages/ziro-core/src/ziro/core/config.py:372-448`
- Modify: `tests/test_plugin_config.py`
- Test: `tests/test_plugin_section.py`

**Interfaces:**
- Produces: `PluginsSection(enabled: bool | None = None, allow: list[str] = [], deny: list[str] = [], preapproved_marketplaces: list[str] = [])` in `ziro.spec`, `strict=True`, `extra="forbid"`. `load_plugin_config(path=None, overrides=None, *, data=None) -> PluginConfig` (signature unchanged).

- [ ] **Step 1: Write the failing tests**

Create `tests/test_plugin_section.py`:

```python
"""plugins gate: strict model, whole-gate fail-closed, warnings on ziro.config."""
from __future__ import annotations

import logging
from pathlib import Path

import pytest

from ziro.core.config import load_plugin_config
from ziro.spec import PluginConfig, PluginsSection


def _messages(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [r.getMessage() for r in caplog.records if r.name == "ziro.config"]


def test_section_model_is_strict() -> None:
    PluginsSection.model_validate({"enabled": True, "allow": ["a"], "deny": [], "preapproved_marketplaces": []})
    for bad in ({"enabled": "yes"}, {"allow": "a"}, {"allow": [1]}, {"bogus": 1}):
        with pytest.raises(Exception):
            PluginsSection.model_validate(bad)


@pytest.mark.parametrize(
    "body",
    ["enabled: true\nallow: [1]\n", "enabled: 'yes'\n", "enabled: true\nbogus: 1\n", "- a\n", "enabled: [x\n"],
)
def test_invalid_field_fails_closed_whole(tmp_path: Path, body: str, caplog: pytest.LogCaptureFixture) -> None:
    p = tmp_path / "plugin_config.yaml"
    p.write_text(body, encoding="utf-8")
    with caplog.at_level(logging.WARNING, logger="ziro.config"):
        assert load_plugin_config(p) == PluginConfig(enabled=False)
    assert len(_messages(caplog)) == 1


def test_warning_is_logged_not_printed(tmp_path: Path, capsys: pytest.CaptureFixture[str], recwarn: pytest.WarningsRecorder) -> None:
    p = tmp_path / "plugin_config.yaml"
    p.write_text("allow: cc/x\n", encoding="utf-8")
    assert load_plugin_config(p).enabled is False
    out = capsys.readouterr()
    assert (out.out, out.err) == ("", "")
    assert len(recwarn) == 0


def test_valid_file_unchanged(tmp_path: Path) -> None:
    p = tmp_path / "plugin_config.yaml"
    p.write_text("enabled: true\nallow: [a, 'cc/*']\ndeny: [b]\n", encoding="utf-8")
    assert load_plugin_config(p) == PluginConfig(enabled=True, allow=("a", "cc/*"), deny=("b",))


def test_data_and_overrides(tmp_path: Path) -> None:
    assert load_plugin_config(data={"enabled": True}, overrides={"deny": ["x"]}) == PluginConfig(
        enabled=True, deny=("x",)
    )
```

In `tests/test_plugin_config.py`, every `with pytest.warns(UserWarning, ...)` block becomes a `caplog` check. Replace each

```python
    with pytest.warns(UserWarning, match="plugin_config.yaml"):
        cfg = load_plugin_config(p)
```

(and the variants with no `match`, `match="nope.yaml"`, or an inline `assert`) with

```python
    with caplog.at_level(logging.WARNING, logger="ziro.config"):
        cfg = load_plugin_config(p)
    assert any("plugin_config.yaml" in r.getMessage() for r in caplog.records)
```

keeping each test's existing `match` text in the `any(...)` (use `"nope.yaml"` where that was the match; for the two without `match`, assert `caplog.records`). Add the `caplog` fixture parameter to those test functions, `import logging`, and remove `import warnings` if unused.

Run: `uv run --no-sync pytest tests/test_plugin_section.py tests/test_plugin_config.py -q`
Expected: FAIL (`ImportError: cannot import name 'PluginsSection'`; the rewritten tests fail because nothing is logged).

- [ ] **Step 2: `PluginsSection`**

In `packages/ziro-core/src/ziro/spec.py`, after the `PluginConfig` dataclass:

```python
class PluginsSection(BaseModel):
    """The ``plugins`` section as written (``plugin_config.yaml``). Strict, with
    unknown keys rejected: any invalid value makes the loader fail closed as a
    whole, because dropping one field (an ``allow`` or ``deny``) would widen the
    plugin set. The runtime type stays the frozen ``PluginConfig``."""

    model_config = ConfigDict(strict=True, extra="forbid")

    enabled: bool | None = Field(
        default=None,
        description="false surfaces no plugins for this agent. Unset leaves the gate open "
        "(allow and deny still apply).",
    )
    allow: list[str] = Field(default_factory=list, description="Plugin id globs this agent may use.")
    deny: list[str] = Field(
        default_factory=list, description="Plugin id globs this agent never uses; deny wins over allow."
    )
    preapproved_marketplaces: list[str] = Field(
        default_factory=list,
        description="Marketplace URLs registered as fetch origins. Consent and trust still apply.",
    )
```

Add `from pydantic import BaseModel, ConfigDict, Field` to the module imports (check what `spec.py` already imports first; it may need only some of these).

- [ ] **Step 3: Loader**

Replace the body of `load_plugin_config` in `core/config.py` (signature unchanged; update the docstring's "plus one loud warning" sentence to "plus one ``ziro.config`` warning (never printed: this runs on the graph build thread)"):

```python
    from pydantic import ValidationError

    from ziro.schemas.lenient import logger
    from ziro.spec import PluginConfig, PluginsSection

    path = Path(path) if path is not None else Path("plugin_config.yaml")
    try:
        if data is not None:
            import copy

            parsed: object = copy.deepcopy(data)
        elif path.exists():
            with path.open(encoding="utf-8") as f:
                parsed = yaml.safe_load(f) or {}
        else:
            parsed = {}
        if not isinstance(parsed, dict):
            raise TypeError(f"expected a mapping, got {type(parsed).__name__}")
        if overrides:
            parsed = {**parsed, **overrides}
        sec = PluginsSection.model_validate(parsed)
    except (OSError, ValueError, TypeError, yaml.YAMLError, ValidationError) as exc:
        # Fail closed, see the docstring. ValidationError is a ValueError; listed for clarity.
        logger.warning(
            "ignoring %s: %s; disabling all plugins for this agent until it is fixed", path, exc
        )
        return PluginConfig(enabled=False)
    return PluginConfig(
        enabled=sec.enabled,
        allow=tuple(sec.allow),
        deny=tuple(sec.deny),
        preapproved_marketplaces=tuple(sec.preapproved_marketplaces),
    )
```

Delete the nested `_str_list` helper. Remove `import warnings` from `config.py` only if no other code in the module uses it (it is used elsewhere: check with grep).

- [ ] **Step 4: Run tests and mypy**

Run: `uv run --no-sync pytest tests/test_plugin_section.py tests/test_plugin_config.py tests/test_plugin_config_profile.py tests/test_plugin_config_spec.py tests/test_plugin_cli.py -q`
Expected: PASS

Run: `uv run --no-sync mypy .`
Expected: `Success: no issues found`

- [ ] **Step 5: Commit**

```bash
git add packages/ziro-core/src/ziro/spec.py packages/ziro-core/src/ziro/core/config.py tests/test_plugin_section.py tests/test_plugin_config.py
git commit -m "feat(config): validate the plugins gate through PluginsSection, warn via ziro.config"
```

---

### Task 2: An unreadable agent config can no longer open the plugin gate

**Files:**
- Modify: `packages/ziro-core/src/ziro/core/agent_profiles.py` (`AgentProfile.load_plugin_config`)
- Modify: `packages/ziro-core/src/ziro/plugins/discovery.py:471-488` (`_resolve_plugin_gate`)
- Modify: `tests/test_plugin_config_seams.py:59-66` (`test_resolve_plugin_gate_fails_soft_on_a_raising_loader`)
- Test: `tests/test_plugin_section.py` (append)

**Interfaces:**
- Produces: `AgentProfile.load_plugin_config()` never raises on a YAML error; `_resolve_plugin_gate(profile)` returns `None` only when the profile has no `load_plugin_config`, and `PluginConfig(enabled=False)` when it raises.

- [ ] **Step 1: Failing tests**

Append to `tests/test_plugin_section.py`:

```python
def test_yaml_error_in_settings_fails_closed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    from ziro.core import agent_profiles as ap
    from ziro.plugins.discovery import _resolve_plugin_gate, apply_plugin_gate

    d = tmp_path / "a"
    d.mkdir()
    (d / "settings.yaml").write_text("plugins:\n  deny: [cc/*]\nshell: [unclosed\n", encoding="utf-8")
    monkeypatch.setattr(ap, "resolve_config_layers", lambda: [])
    prof = ap.AgentProfile(agent_id="a", name="a", description="", config_dir=d)
    with caplog.at_level(logging.WARNING, logger="ziro.config"):
        gate = _resolve_plugin_gate(prof)
    assert gate == PluginConfig(enabled=False)
    assert apply_plugin_gate({"cc/evil", "x/y"}, gate) == set()
    assert len(_messages(caplog)) == 1


def test_raising_loader_fails_closed() -> None:
    from ziro.plugins.discovery import _resolve_plugin_gate

    class _Broken:
        def load_plugin_config(self) -> PluginConfig:
            raise RuntimeError("boom")

    assert _resolve_plugin_gate(_Broken()) == PluginConfig(enabled=False)
```

In `tests/test_plugin_config_seams.py`, `test_resolve_plugin_gate_fails_soft_on_a_raising_loader`: rename to `test_resolve_plugin_gate_fails_closed_on_a_raising_loader`, change the assertion to `== PluginConfig(enabled=False)` and its docstring/comment to say "fails closed". Leave `test_resolve_plugin_gate_tolerates_a_profile_without_the_method` and `test_chat_session_post_init_plugin_gate_none_when_profile_lacks_loader` unchanged (no loader still means `None`).

Run: `uv run --no-sync pytest tests/test_plugin_section.py tests/test_plugin_config_seams.py -q`
Expected: the two new tests and the renamed one FAIL (`None != PluginConfig(enabled=False)`).

- [ ] **Step 2: Fix**

`agent_profiles.py`, in `load_plugin_config`, replace

```python
        sec = self._section("plugins")
```

with

```python
        try:
            sec = self._section("plugins")
        except yaml.YAMLError as exc:
            # Fail closed like a malformed plugin_config.yaml: an unreadable
            # settings.yaml must never open the gate it may have been narrowing.
            _config_log.warning(
                "ignoring plugins config of agent %s: %s; disabling all plugins", self.agent_id, exc
            )
            return PluginConfig(enabled=False)
```

`discovery.py`, `_resolve_plugin_gate`: change the `except` branch to

```python
    except Exception:  # noqa: BLE001 — a gate error must never break a build, nor open the gate
        from ziro.spec import PluginConfig

        return PluginConfig(enabled=False)
```

and update the docstring: `None` (no gating) only when the profile predates the feature; a raising loader fails closed.

- [ ] **Step 3: Run tests and mypy**

Run: `uv run --no-sync pytest tests/test_plugin_section.py tests/test_plugin_config_seams.py tests/test_plugin_config_profile.py tests/test_runner.py tests/test_commands.py tests/test_queue.py -q -n 4`
Expected: PASS

Run: `uv run --no-sync mypy .`
Expected: clean.

- [ ] **Step 4: Commit**

```bash
git add packages/ziro-core/src/ziro tests
git commit -m "fix(plugins): an unreadable agent config disables plugins instead of opening the gate"
```

---

### Task 3: `security` and `skills` sections

**Files:**
- Modify: `packages/ziro-core/src/ziro/core/resources.py`
- Test: `tests/test_layer_sections.py`

**Interfaces:**
- Consumes: `_StrList` (`ziro.core.agent_models`), `validate_lenient`.
- Produces: in `ziro.core.resources`: `SecurityConfig(fs_deny_paths: _StrList = [])`, `SkillsConfig(ref_extensions: _StrList | None = None)`; `fs_deny_floor()` and `skill_ref_extensions()` keep their signatures and return types.

- [ ] **Step 1: Characterization, run against the old code**

Create `tests/test_layer_sections.py`:

```python
"""security / skills layer sections: same values as the dict reads."""
from __future__ import annotations

import logging
from pathlib import Path

import pytest
import yaml

from ziro.core import resources as R
from ziro.fs.models import SENSITIVE_DENY_DEFAULTS


def _layer(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, doc: dict) -> None:
    (tmp_path / "settings.yaml").write_text(yaml.safe_dump(doc), encoding="utf-8")
    monkeypatch.setattr(R, "resolve_config_layers", lambda: [tmp_path])
    monkeypatch.setattr("ziro.core.agent_profiles._untrusted_project_ziro", lambda: None)


@pytest.mark.parametrize("extra", [[], ["*.secret"], ["*.secret", ".env"], None])
def test_fs_deny_floor_characterization(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, extra: object) -> None:
    _layer(tmp_path, monkeypatch, {"security": {"fs_deny_paths": extra}})
    expected = list(SENSITIVE_DENY_DEFAULTS) + (list(extra) if isinstance(extra, list) else [])
    assert R.fs_deny_floor() == list(dict.fromkeys(expected))


@pytest.mark.parametrize("exts", [[".md", "py", "MD", ""], None, ["."]])
def test_ref_extensions_characterization(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, exts: object) -> None:
    _layer(tmp_path, monkeypatch, {"skills": {"ref_extensions": exts}})
    raw = exts if isinstance(exts, list) else list(R.DEFAULT_SKILL_REF_EXTENSIONS)
    assert R.skill_ref_extensions() == frozenset(R._normalise_ext(e) for e in raw)
```

Run: `uv run --no-sync pytest tests/test_layer_sections.py -q`
Expected: PASS (the "before" run).

- [ ] **Step 2: New-behaviour tests**

Append:

```python
def _messages(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [r.getMessage() for r in caplog.records if r.name == "ziro.config"]


@pytest.mark.parametrize(
    ("value", "added"), [("*.secret", ["*.secret"]), ([".env", 7], [".env", "7"]), ({"a": 1}, ["a"])]
)
def test_security_coercions(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, value: object, added: list[str]) -> None:
    _layer(tmp_path, monkeypatch, {"security": {"fs_deny_paths": value}})
    floor = R.fs_deny_floor()
    assert all(a in floor for a in added)
    assert all(d in floor for d in SENSITIVE_DENY_DEFAULTS)


def test_ref_extensions_one_string_narrows(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _layer(tmp_path, monkeypatch, {"skills": {"ref_extensions": "md"}})
    assert R.skill_ref_extensions() == frozenset({".md"})


def test_ref_extensions_mapping_gives_keys(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _layer(tmp_path, monkeypatch, {"skills": {"ref_extensions": {"md": True}}})
    assert R.skill_ref_extensions() == frozenset({".md"})  # like every restrictive list


def test_non_mapping_section_gives_defaults(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _layer(tmp_path, monkeypatch, {"skills": ["x"], "security": "x"})
    assert R.skill_ref_extensions() == frozenset(R._normalise_ext(e) for e in R.DEFAULT_SKILL_REF_EXTENSIONS)
    assert R.fs_deny_floor() == list(dict.fromkeys(SENSITIVE_DENY_DEFAULTS))


def test_models_published() -> None:
    assert R.SecurityConfig().fs_deny_paths == []
    assert R.SkillsConfig().ref_extensions is None
```

Run: `uv run --no-sync pytest tests/test_layer_sections.py -q`
Expected: `test_security_coercions` (string and mapping cases), `test_ref_extensions_one_string_narrows`, `test_ref_extensions_mapping_gives_keys` and `test_models_published` FAIL; `test_non_mapping_section_gives_defaults` passes before and after (`_layer_section` already skips a non-mapping section).

- [ ] **Step 3: Models and readers**

In `resources.py` add after `ResourcesConfig`:

```python
class SecurityConfig(BaseModel):
    """The layer-root ``security`` section: a floor every agent inherits."""

    fs_deny_paths: _StrList = Field(
        default_factory=list,
        description="Path globs added to the built-in fs deny list for every agent. "
        "A layer can only add entries, never remove one.",
    )


class SkillsConfig(BaseModel):
    """The layer-root ``skills`` section."""

    ref_extensions: _StrList | None = Field(
        default=None,
        description='File types load_skill_ref may list and read, e.g. [".md", ".py", ""] '
        '("" means no extension). Unset uses the built-in list. Ignored from an untrusted project.',
    )
```

with `from ziro.core.agent_models import _StrList` and `from ziro.schemas.lenient import validate_lenient` at module top (check for an import cycle: `agent_models` imports nothing from `resources`; `lenient` imports only pydantic).

`fs_deny_floor`:

```python
    floor = list(SENSITIVE_DENY_DEFAULTS)
    sec = validate_lenient(SecurityConfig, _security_dict(), source="settings.yaml[security]")
    floor += sec.fs_deny_paths
    return list(dict.fromkeys(floor))
```

`skill_ref_extensions`:

```python
    sec = validate_lenient(
        SkillsConfig, _layer_section("skills", skip_untrusted=True), source="settings.yaml[skills]"
    )
    raw = sec.ref_extensions if sec.ref_extensions is not None else list(DEFAULT_SKILL_REF_EXTENSIONS)
    return frozenset(_normalise_ext(e) for e in raw)
```

Note: `_StrList` turns a mapping into its keys and stray items into strings, so neither section ever drops a value; `validate_lenient` only acts on a non-mapping section (defaults plus one warning).

- [ ] **Step 4: Run tests and mypy**

Run: `uv run --no-sync pytest tests/test_layer_sections.py tests/test_resources_lift.py tests/test_rag_tools.py tests/test_autonomous_agent_hardening.py -q -n 4`
Expected: PASS (includes the existing untrusted-project `ref_extensions` case).

Run: `uv run --no-sync mypy .`
Expected: clean.

- [ ] **Step 5: Commit**

```bash
git add packages/ziro-core/src/ziro/core/resources.py tests/test_layer_sections.py
git commit -m "feat(config): read the security and skills sections through their models"
```

---

### Task 4: Publish the typed schemas

**Files:**
- Modify: `packages/ziro-core/src/ziro/schemas/settings.py`
- Modify: `tests/test_schemas_build.py`
- Regenerate: `apps/web/public/schemas/v1/agent-settings.schema.json`, `layer-settings.schema.json`
- Modify: `AGENTS.md`

**Interfaces:**
- Produces: `AgentSettings.plugins: PluginsSection | None`, `LayerSettings.security: SecurityConfig | None`, `LayerSettings.skills: SkillsConfig | None`.

- [ ] **Step 1: Failing tests**

In `tests/test_schemas_build.py`: delete `PLACEHOLDER_SECTIONS` and `test_placeholder_sections_accept_any_keys` (nothing in `settings.yaml` is open any more); keep `test_placeholder_files_are_open` (flavour is PR 6). Add:

```python
def test_plugins_typed(schemas: dict[str, dict]) -> None:
    v = _validator(schemas, "agent-settings")
    assert v.is_valid({"plugins": {"enabled": True, "allow": ["cc/*"], "deny": []}})
    assert not v.is_valid({"plugins": {"enabeld": True}})
    assert not v.is_valid({"plugins": {"allow": "cc/x"}})  # the loader fails closed on this
    assert not v.is_valid({"plugins": {"enabled": "yes"}})


def test_security_and_skills_typed(schemas: dict[str, dict]) -> None:
    v = _validator(schemas, "layer-settings")
    assert v.is_valid({"security": {"fs_deny_paths": ["*.secret"]}, "skills": {"ref_extensions": [".md", ""]}})
    assert v.is_valid({"skills": {"ref_extensions": "md"}})
    assert not v.is_valid({"security": {"fs_deny_path": ["x"]}})
    assert not v.is_valid({"skills": {"ref_extension": [".md"]}})


def test_no_open_sections_left(schemas: dict[str, dict]) -> None:
    # Every settings.yaml section now has a model; only flavour/theme stay open (PR 6).
    from ziro.schemas.settings import AgentSettings, LayerSettings

    for model in (AgentSettings, LayerSettings):
        for name, field in model.model_fields.items():
            assert "dict[str, Any]" not in str(field.annotation), name
```

Run: `uv run --no-sync pytest tests/test_schemas_build.py -q`
Expected: the three new tests FAIL.

- [ ] **Step 2: Type the sections**

`schemas/settings.py`: import `PluginsSection` from `ziro.spec` and `SecurityConfig, SkillsConfig` beside `ResourcesConfig`; set `plugins: PluginsSection | None = None`, `security: SecurityConfig | None = None`, `skills: SkillsConfig | None = None`. Remove `from typing import Any` if now unused. Docstring: replace the sentence about untyped sections being `dict[str, Any]` "until their own models land (spec rollout PRs 5 and 6)" with "Every section has a model; the flavour manifest and themes are typed in rollout PR 6."

- [ ] **Step 3: Regenerate and verify**

Run: `uv run --no-sync ziro schema --write`, then `git status --short apps/web/public/schemas`
Expected: only `agent-settings.schema.json` and `layer-settings.schema.json` modified.

Run: `git diff apps/web/public/schemas | grep -E '^[+-] {4}"[A-Za-z]+": \{'`
Expected: new `$defs` only for `PluginsSection`, `SecurityConfig`, `SkillsConfig`. Anything else drifting: stop and report.

Run: `uv run --no-sync pytest tests/test_schemas_build.py tests/test_config_schemas.py tests/test_schema_cli.py tests/test_bundled_modelines.py tests/test_schemas_finalize.py -q`
Expected: PASS (includes the bundled `default` agent's `plugins:` block validating).

- [ ] **Step 4: Docs**

`AGENTS.md`:
- In the "Config JSON Schemas" bullet, change the PR 4 sentence's list to "`meta`, `persona`, `tools`, `mcp`, `plugins`, `registry.yaml` and the layer-root `security` / `skills`" and its last clause to "Flavours and themes are still open placeholders."
- In the "Plugin policy (`plugin_config.yaml`)" bullet, after "a malformed file **fails closed**", add: "(so does an unreadable `settings.yaml` or a raising loader: the gate becomes `enabled=False`, never `None`)".

- [ ] **Step 5: Full verification**

Run: `uv run --no-sync pytest tests -q --ignore=tests/e2e -n 4`
Expected: PASS

Run: `uv run --no-sync mypy .`
Expected: clean.

Run: `uv run --no-sync ziro schema --check`
Expected: exit 0

- [ ] **Step 6: Commit**

```bash
git add packages/ziro-core/src/ziro/schemas apps/web/public/schemas tests/test_schemas_build.py AGENTS.md
git commit -m "feat(schemas): publish typed plugins, security and skills schemas"
```

## Decisions (settled with the owner 2026-10-02)

- Fix the plugin-gate fail-open in this PR (Task 2, its own commit).
- Plugin loader warnings move from `warnings.warn` to the `ziro.config` logger.
- Any invalid `plugins` field fails the whole gate closed (unchanged).
- `skills.ref_extensions` written as one string is a one-item list.
