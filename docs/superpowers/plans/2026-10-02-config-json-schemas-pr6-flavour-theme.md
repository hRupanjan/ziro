# Config JSON Schemas, PR 6 (`FlavourSpec`, `PaletteModel`) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** `flavours/<name>/flavour.yaml` and `tui/themes/*.yaml` load through Pydantic models, and their published schemas flag a misspelled key, including a misspelled overlay filename or a typo inside a flavour policy overlay. This is the last rollout PR: afterwards no published schema is an open placeholder.

**Architecture:** `FlavourSpec` (in `ziro/core/flavours.py`) validates the manifest leniently and `load_flavour` builds the unchanged frozen `FlavourManifest` from it. Overlay values (`policies`, `shared_policies`) stay raw dicts. They are pruned of invalid values lazily, one section model at a time, by `prune_overlay`, at the three places an overlay is used: `flavour_overrides` (in-memory merge), `apply_flavour` and `ziro init` (both write it to the project layer). Pruning uses a new `prune_invalid` in `ziro/schemas/lenient.py`, which returns the cleaned dict instead of a model, so no defaults are ever materialized. `PaletteModel` (in `app/tui/theme.py`) validates a theme; an invalid colour falls back to the built-in Ziro value. `build.py` publishes the flavour schema with one property per `SECTION_MAP` filename referencing the agent schema; `theme_schema()` publishes `PaletteModel`.

**Tech Stack:** Python 3.11, Pydantic 2.13, PyYAML, Textual (`Color.parse`), stdlib `logging`, pytest, jsonschema (test only).

**Spec:** `docs/superpowers/specs/2026-10-01-config-json-schemas-design.md` (rollout PR 6 of 6; section 1 "Dynamic maps" and section 3 per-file table rows for `flavour.yaml` and themes).

## Global Constraints

- Invariant: every config that loads today loads to the same values afterwards, except the rows under "Intentional differences".
- `load_flavour` never raises (unchanged): a malformed file degrades, `name` from the folder.
- `FlavourManifest` (frozen dataclass) keeps its fields and types. Overlays stay **raw dicts**, never `model_dump()` output (spec section 1: an overlay is partial, and defaults would override the agent's own settings).
- `load_flavour` must stay light: it runs from the launch flavour picker (`app/onboarding/flow.py`). It may import `ziro.core.agent_models` / `ziro.schemas.lenient` / `ziro.core.settings_io` (pydantic only). It must not import `ziro.schemas.settings`, `ziro.schemas.build` or any section model module (`ziro.compaction` alone pulls langgraph, about 1.4 s). Section models are imported one at a time, only when an overlay for that section is pruned.
- `load_palette` keeps raising `ValueError` on a missing slot (discovery skips that theme, unchanged). An invalid colour value falls back to the `BUILTIN_ZIRO` value for that slot with a warning.
- Warnings go only to `logging.getLogger("ziro.config")` (via `validate_lenient` / `prune_invalid`), never stdout/stderr.
- `v1` additive-only. After a model change run `uv run --no-sync ziro schema --write` and commit.
- ziro-core never imports `app`. No em-dashes in user-facing text. Keep `uv run --no-sync mypy .` green. `uv run --no-sync` for every command; pytest serially or `-n 4` at most.

### Intentional differences

| Input | Before | After |
|---|---|---|
| `description: null` in `flavour.yaml` | the text `"None"` | `""` |
| `agents: default` (one string) | `("d","e","f",...)`, so no agent matched | `("default",)` |
| `agents: [coder, 7]` | `("coder", 7)`; `7` never matched an agent id | `("coder", "7")` |
| `policies` / `shared_policies` that is not a mapping | crash in `dict(...)` or a char-keyed dict | `{}` plus a warning |
| an overlay entry that is not a mapping (`shell_policy.yaml: true`) | skipped by `flavour_overrides` (`or {}`), crash in `apply_flavour` iteration | dropped at load plus a warning |
| an overlay for an unknown filename (`shared_policies: {shel_policy.yaml: ...}`) | silently unused; `apply_flavour` wrote a junk split file | dropped at load plus a warning |
| an invalid value inside an overlay (`shell_policy.yaml: {timeout_s: soon}`) | `ValidationError` at graph build for every member agent | that key dropped plus a warning; the rest of the overlay applies |
| a theme slot with an unparseable colour (`primary: 12` or `primary: nope`) | theme loads, then fails to apply (Textual parse) | that slot uses the built-in Ziro colour plus a warning |
| a theme colour Textual renders but Rich cannot (`#abc`, `#aabbcc80`, `rgba(...)`, `ansi_red`, `transparent`) | TUI fine; the plain REPL crashed at startup | that slot uses the built-in Ziro colour plus a warning |
| an overlay value whose pruning empties a list or mapping (`permissions.yaml: {deny: [5]}`) | `ValidationError` at load | the key is dropped, so the agent's own value stands (an empty list would replace it) |
| an overlay key with more than one `/` (`a/b/shell_policy.yaml`) | never used | dropped at load plus a warning |

## Review Focus

1. **A partial overlay (`shared_policies: {shell_policy.yaml: {enabled: true}}`).** Expected: the in-memory overrides are exactly `{"enabled": True}`, no defaults from `ShellConfig` added. Pinned in Task 2 (`test_overlay_stays_partial`).
2. **A partial overlay that fails a cross-field check on its own** (`meta`-style or `RetryConfig`-style model validators judge the overlay against defaults). Expected: the overlay is kept, not dropped; the merged config is validated by the real loader later. Pinned in Task 1 (`test_prune_keeps_data_on_model_level_error`).
3. **Launch picker import weight.** Expected: `import ziro.core.flavours` plus `all_flavours()` loads no section model module and not `ziro.core.config`. Pinned in Task 2 (`test_flavour_loading_stays_light`, subprocess).
4. **The bare-filename `policies` key** (`policies: {guardrails_policy.yaml: {...}}`, applied to the default agent by `apply_flavour`). Expected: accepted by the loader and the schema. Pinned in Task 2 and Task 4.
5. **A theme with one bad colour.** Expected: the theme is still offered, with only that slot replaced. Pinned in Task 3 (`test_bad_colour_falls_back`).

---

## File structure

| Path | Responsibility |
|---|---|
| `packages/ziro-core/src/ziro/schemas/lenient.py` (modify) | `prune_invalid` |
| `packages/ziro-core/src/ziro/schemas/sections.py` (create) | `section_model(section)`: lazy import of one section model |
| `packages/ziro-core/src/ziro/core/flavours.py` (modify) | `FlavourSpec`, `prune_overlay`; `load_flavour` via the model |
| `packages/ziro-core/src/ziro/core/flavour_runtime.py` (modify) | `flavour_overrides` prunes |
| `packages/ziro-core/src/ziro/core/flavour_apply.py`, `app/cli/init.py` (modify) | prune before writing |
| `app/tui/theme.py` (modify) | `PaletteModel`; `load_palette` via the model; `theme_schema()` |
| `packages/ziro-core/src/ziro/schemas/build.py` (modify) | flavour schema |
| `apps/web/public/schemas/v1/flavour.schema.json`, `theme.schema.json` (regenerate) | published schemas |
| `AGENTS.md`, the spec (modify) | no open placeholders left |
| `tests/test_schemas_lenient.py`, `tests/test_flavour_spec.py`, `tests/test_theme_model.py`, `tests/test_schemas_build.py` | tests |

---

### Task 1: `prune_invalid` and `section_model`

**Files:**
- Modify: `packages/ziro-core/src/ziro/schemas/lenient.py`
- Create: `packages/ziro-core/src/ziro/schemas/sections.py`
- Test: `tests/test_schemas_lenient.py` (append), `tests/test_schema_sections.py` (create)

**Interfaces:**
- Produces: `prune_invalid(model: type[BaseModel], data: Mapping, *, source: str) -> dict` (a deep copy with each invalid value removed, one warning per removal; stops and returns what it has on an error it cannot locate; never raises). `section_model(section: str) -> type[BaseModel]` (`KeyError` for an unknown section).

- [ ] **Step 1: Failing tests**

Append to `tests/test_schemas_lenient.py` (reuse its existing imports and `_messages` helper; add `from pydantic import BaseModel, model_validator` if missing):

```python
def test_prune_returns_raw_dict_without_defaults(caplog: pytest.LogCaptureFixture) -> None:
    from ziro.schemas.lenient import prune_invalid
    from ziro.tools.shell_models import ShellConfig

    with caplog.at_level(logging.WARNING, logger="ziro.config"):
        out = prune_invalid(ShellConfig, {"enabled": True, "timeout_s": "soon"}, source="f[shell]")
    assert out == {"enabled": True}
    assert len(_messages(caplog)) == 1


def test_prune_keeps_data_on_model_level_error() -> None:
    from ziro.schemas.lenient import prune_invalid

    class _Band(BaseModel):
        low: int = 1
        high: int = 2

        @model_validator(mode="after")
        def _order(self) -> "_Band":
            if self.low > self.high:
                raise ValueError("low > high")
            return self

    # Alone it fails against the default `high`; merged with the agent's own value it may not.
    assert prune_invalid(_Band, {"low": 5}, source="s") == {"low": 5}


def test_prune_does_not_mutate_input() -> None:
    from ziro.schemas.lenient import prune_invalid
    from ziro.tools.shell_models import ShellConfig

    data = {"timeout_s": "soon"}
    prune_invalid(ShellConfig, data, source="s")
    assert data == {"timeout_s": "soon"}
```

Create `tests/test_schema_sections.py`:

```python
"""section_model: one lazily imported model per settings.yaml section."""
from __future__ import annotations

import typing

import pytest

from ziro.core.settings_io import SECTION_MAP
from ziro.schemas.sections import section_model
from ziro.schemas.settings import AgentSettings


@pytest.mark.parametrize("section", sorted(SECTION_MAP.values()))
def test_matches_agent_settings(section: str) -> None:
    annotation = AgentSettings.model_fields[section].annotation
    expected = next(a for a in typing.get_args(annotation) if a is not type(None))
    assert section_model(section) is expected


def test_unknown_section() -> None:
    with pytest.raises(KeyError):
        section_model("nope")
```

Run: `uv run --no-sync pytest tests/test_schemas_lenient.py tests/test_schema_sections.py -q`
Expected: FAIL (`ImportError` for `prune_invalid` / `ziro.schemas.sections`).

- [ ] **Step 2: `prune_invalid`**

In `lenient.py`, add after `validate_lenient`:

```python
def prune_invalid(model: type[BaseModel], data: Mapping, *, source: str) -> dict:
    """A copy of ``data`` with each value ``model`` rejects removed, for a partial
    overlay that must stay partial (no defaults filled in). One warning per
    removed value. An error that names no key in the data (a model-level check,
    which judged the overlay against defaults it will never be merged with) ends
    pruning and keeps the rest: the merged config is validated by its own loader."""
    work = copy.deepcopy(dict(data))
    for _ in range(MAX_PASSES):
        try:
            model.model_validate(work)
            return work
        except ValidationError as exc:
            error = exc.errors()[0]
            dropped = _drop(work, tuple(error["loc"]))
            if dropped is None:
                return work
            logger.warning("ignoring invalid %s.%s: %s", source, _format(dropped), error["msg"])
        except Exception:  # noqa: BLE001 - same as validate_lenient: never raise
            return work
    return work
```

- [ ] **Step 3: `section_model`**

Create `packages/ziro-core/src/ziro/schemas/sections.py`:

```python
"""Each settings.yaml section's model, imported on demand.

``ziro.schemas.settings`` imports every section model (about 1.4 s, langgraph
included), too heavy for the launch flavour picker. This imports only the one
asked for. ``tests/test_schema_sections.py`` keeps the table equal to
``AgentSettings``.
"""
from __future__ import annotations

import importlib

from pydantic import BaseModel

_MODELS: dict[str, str] = {
    "meta": "ziro.core.agent_models:MetaConfig",
    "persona": "ziro.core.agent_models:PersonaConfig",
    "tools": "ziro.core.agent_models:ToolPolicy",
    "mcp": "ziro.tools.mcp_models:McpSelector",
    "guardrails": "ziro.guardrails.models:PolicyConfig",
    "compaction": "ziro.compaction.models:CompactionConfig",
    "attachments": "ziro.io.attachments:AttachmentConfig",
    "hooks": "ziro.hooks.models:HooksConfig",
    "permissions": "ziro.permissions.models:PermissionPolicy",
    "modes": "ziro.modes.models:ModesConfig",
    "handoff": "ziro.handoff.models:HandoffConfig",
    "memory": "ziro.memory.models:MemoryConfig",
    "subagents": "ziro.subagents.models:SpawnPolicy",
    "webfetch": "ziro.webfetch.models:WebFetchConfig",
    "websearch": "ziro.websearch.models:WebSearchConfig",
    "clarify": "ziro.clarify.models:ClarifyConfig",
    "agents_md": "ziro.agents_md:AgentsMdConfig",
    "fs": "ziro.fs.models:FsConfig",
    "plugins": "ziro.spec:PluginsSection",
    "shell": "ziro.tools.shell_models:ShellConfig",
    "voice": "ziro.voice.models:VoiceConfig",
    "queue": "ziro.queue.models:QueueConfig",
}


def section_model(section: str) -> type[BaseModel]:
    """The model for one section, e.g. ``shell`` -> ``ShellConfig``."""
    module, _, name = _MODELS[section].partition(":")
    model = getattr(importlib.import_module(module), name)
    assert isinstance(model, type) and issubclass(model, BaseModel)
    return model
```

Verify each import path against `ziro/schemas/settings.py` before running; the test fails on any mismatch.

- [ ] **Step 4: Run tests and mypy, commit**

Run: `uv run --no-sync pytest tests/test_schemas_lenient.py tests/test_schema_sections.py -q` → PASS. `uv run --no-sync mypy .` → clean.

```bash
git add packages/ziro-core/src/ziro/schemas tests/test_schemas_lenient.py tests/test_schema_sections.py
git commit -m "feat(schemas): prune_invalid for partial overlays, lazy section_model lookup"
```

---

### Task 2: `FlavourSpec`, `load_flavour`, overlay pruning

**Files:**
- Modify: `packages/ziro-core/src/ziro/core/flavours.py`, `core/flavour_runtime.py`, `core/flavour_apply.py`, `app/cli/init.py`
- Test: `tests/test_flavour_spec.py`

**Interfaces:**
- Consumes: `prune_invalid`, `section_model` (Task 1); `_StrList`, `_OptionalText` (`ziro.core.agent_models`); `SECTION_MAP` (`ziro.core.settings_io`).
- Produces: `FlavourSpec` (fields below); `prune_overlay(filename: str, patch: object, *, source: str) -> dict`; `load_flavour` unchanged signature.

- [ ] **Step 1: Characterization test, run against the old loader**

Create `tests/test_flavour_spec.py`:

```python
"""flavour.yaml loader: same values as the dict reader; overlays stay raw and partial."""
from __future__ import annotations

import logging
from pathlib import Path

import pytest
import yaml

from ziro.core.flavours import load_flavour
from ziro.core.paths import BUNDLED_FLAVOURS_DIR

BUNDLED = sorted(BUNDLED_FLAVOURS_DIR.glob("*/flavour.yaml"))


def _old(path: Path) -> dict:
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    return {
        "name": str(data.get("name") or path.parent.name),
        "description": str(data.get("description", "")),
        "default_agent": str(data.get("default_agent") or "default"),
        "agents": tuple(data.get("agents", []) or ()),
        "capabilities": tuple(data.get("capabilities", []) or ()),
        "policies": dict(data.get("policies", {}) or {}),
        "shared_policies": dict(data.get("shared_policies", {}) or {}),
        "model": data.get("model") or None,
        "provider": data.get("provider") or None,
        "reasoning_effort": data.get("reasoning_effort") or None,
    }


def _new(path: Path) -> dict:
    m = load_flavour(path)
    return {k: getattr(m, k) for k in _old(path)}


@pytest.mark.parametrize("path", BUNDLED, ids=lambda p: p.parent.name)
def test_bundled_characterization(path: Path) -> None:
    assert _new(path) == _old(path)


ODD = [
    "name: x\n",
    "default_agent:\nagents: [a, b]\ncapabilities: [shell]\n",
    "model: m\nprovider: openrouter\nreasoning_effort: low\n",
    "policies:\n  guardrails_policy.yaml: {enable_input_guard: false}\n",  # bare filename
    "shared_policies:\n  shell_policy.yaml: {enabled: true, mode: host, unknown: 1}\n",
]


@pytest.mark.parametrize("body", ODD)
def test_odd_but_valid(tmp_path: Path, body: str) -> None:
    d = tmp_path / "f"
    d.mkdir()
    (d / "flavour.yaml").write_text(body, encoding="utf-8")
    assert _new(d / "flavour.yaml") == _old(d / "flavour.yaml")
```

Run: `uv run --no-sync pytest tests/test_flavour_spec.py -q`
Expected: PASS (the "before" run).

- [ ] **Step 2: New-behaviour tests**

Append:

```python
def _messages(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [r.getMessage() for r in caplog.records if r.name == "ziro.config"]


def _write(tmp_path: Path, body: str) -> Path:
    d = tmp_path / "f"
    d.mkdir(exist_ok=True)
    p = d / "flavour.yaml"
    p.write_text(body, encoding="utf-8")
    return p


def test_coercions(tmp_path: Path) -> None:
    m = load_flavour(_write(tmp_path, "description:\nagents: default\ncapabilities: [shell, 7]\n"))
    assert (m.description, m.agents, m.capabilities) == ("", ("default",), ("shell", "7"))


def test_malformed_still_degrades(tmp_path: Path) -> None:
    for body in (": : not yaml : :\n", "- a\n", "policies: [x]\nshared_policies: 3\n"):
        m = load_flavour(_write(tmp_path, body))
        assert (m.name, m.default_agent, m.policies, m.shared_policies) == ("f", "default", {}, {})


def test_bad_overlay_entries_dropped(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    body = (
        "shared_policies:\n  shel_policy.yaml: {enabled: true}\n  shell_policy.yaml: true\n"
        "  voice_policy.yaml: {enabled: false}\n"
        "policies:\n  coder/webfetch_polcy.yaml: {enabled: false}\n  coder/webfetch_policy.yaml: {enabled: false}\n"
    )
    with caplog.at_level(logging.WARNING, logger="ziro.config"):
        m = load_flavour(_write(tmp_path, body))
    assert m.shared_policies == {"voice_policy.yaml": {"enabled": False}}
    assert m.policies == {"coder/webfetch_policy.yaml": {"enabled": False}}
    assert len(_messages(caplog)) == 3


def test_overlay_stays_partial() -> None:
    from ziro.core import flavour_runtime as fr
    from ziro.core.flavours import FlavourManifest

    fr.set_active_flavour(
        FlavourManifest(name="f", description="", default_agent="d",
                        shared_policies={"shell_policy.yaml": {"enabled": True}})
    )
    try:
        assert fr.flavour_overrides("d", "shell_policy.yaml") == {"enabled": True}
    finally:
        fr.set_active_flavour(None)


def test_invalid_overlay_value_pruned(caplog: pytest.LogCaptureFixture) -> None:
    from ziro.core import flavour_runtime as fr
    from ziro.core.flavours import FlavourManifest

    fr.set_active_flavour(
        FlavourManifest(
            name="f", description="", default_agent="d",
            shared_policies={"shell_policy.yaml": {"enabled": True, "timeout_s": "soon"}},
            policies={"d/shell_policy.yaml": {"mode": "host"}},
        )
    )
    try:
        with caplog.at_level(logging.WARNING, logger="ziro.config"):
            out = fr.flavour_overrides("d", "shell_policy.yaml")
        assert out == {"enabled": True, "mode": "host"}
        assert len(_messages(caplog)) == 1
    finally:
        fr.set_active_flavour(None)


def test_prune_overlay_for_writes() -> None:
    from ziro.core.flavours import prune_overlay

    assert prune_overlay("shell_policy.yaml", {"timeout_s": "soon", "enabled": True}, source="s") == {"enabled": True}
    assert prune_overlay("shel_policy.yaml", {"enabled": True}, source="s") == {}
    assert prune_overlay("shell_policy.yaml", True, source="s") == {}


def test_flavour_loading_stays_light() -> None:
    import subprocess
    import sys

    code = (
        "import sys\n"
        "from ziro.core.agent_profiles import all_flavours\n"
        "all_flavours()\n"
        "heavy = [m for m in ('ziro.core.config', 'ziro.schemas.settings', 'ziro.compaction', "
        "'ziro.tools.shell_models', 'langgraph') if m in sys.modules]\n"
        "print(heavy)\n"
    )
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=120)
    assert out.stdout.strip() == "[]", out.stdout + out.stderr
```

Before writing it, check whether `ziro.core.agent_profiles` already imports any of those names today (`uv run --no-sync python -c "import sys, ziro.core.agent_profiles as a; a.all_flavours(); print([m for m in ('ziro.core.config','ziro.schemas.settings','ziro.compaction','ziro.tools.shell_models','langgraph') if m in sys.modules])"`). If the baseline is not `[]`, assert that the set does not grow instead, and record that in the ledger.

Run: `uv run --no-sync pytest tests/test_flavour_spec.py -q`
Expected: the new tests FAIL except `test_overlay_stays_partial` and possibly `test_flavour_loading_stays_light` (both pin unchanged behaviour).

- [ ] **Step 3: `FlavourSpec` and `load_flavour`**

In `flavours.py`, add imports `from typing import Any`, `from pydantic import BaseModel, BeforeValidator, Field`, `from typing import Annotated`, `from ziro.core.agent_models import _OptionalText, _StrList`, `from ziro.schemas.lenient import logger, prune_invalid, validate_lenient` (all light), then:

```python
def _text(value: object) -> object:
    return "" if value is None else str(value)


def _overlays(value: object) -> object:
    return {} if value is None else value


_Overlays = Annotated[dict[str, Any], BeforeValidator(_overlays)]


class FlavourSpec(BaseModel):
    """``flavours/<name>/flavour.yaml``. Overlays are validated per section at
    use (``prune_overlay``) and kept as written, never filled with defaults."""

    name: _OptionalText = Field(default=None, description="Flavour id. Defaults to the folder name.")
    description: Annotated[str, BeforeValidator(_text)] = Field(
        default="", description="One line shown in the flavour picker."
    )
    default_agent: _OptionalText = Field(
        default=None, description="Agent selected when the flavour starts. Defaults to default."
    )
    agents: _StrList = Field(default_factory=list, description="Agent ids this flavour shows.")
    capabilities: _StrList = Field(
        default_factory=list, description="Capabilities ensured when the flavour is applied."
    )
    policies: _Overlays = Field(
        default_factory=dict,
        description="Per-agent overlays keyed <agent_id>/<file>.yaml (a bare <file>.yaml applies "
        "to default_agent). They win over shared_policies.",
    )
    shared_policies: _Overlays = Field(
        default_factory=dict, description="Overlays for every member agent, keyed <file>.yaml."
    )
    model: _OptionalText = Field(default=None, description="Model the flavour switches to.")
    provider: _OptionalText = Field(default=None, description="Provider for model.")
    reasoning_effort: _OptionalText = Field(default=None, description="Reasoning effort the flavour sets.")


def _overlay_file(key: str) -> str:
    return key.rpartition("/")[2]


def prune_overlay(filename: str, patch: object, *, source: str) -> dict:
    """``patch`` minus every value its section's model rejects, still partial.
    ``{}`` for a non-mapping or an unknown filename."""
    from ziro.core.settings_io import SECTION_MAP

    section = SECTION_MAP.get(filename)
    if section is None or not isinstance(patch, dict):
        return {}
    from ziro.schemas.sections import section_model

    return prune_invalid(section_model(section), patch, source=source)


def _clean_overlays(raw: dict, *, source: str) -> dict:
    """Drop entries that are not a mapping or name an unknown file; values are
    pruned later, at use, so loading stays light."""
    from ziro.core.settings_io import SECTION_MAP

    out: dict = {}
    for key, patch in raw.items():
        if _overlay_file(str(key)) not in SECTION_MAP:
            logger.warning("ignoring %s.%s: unknown policy file", source, key)
        elif not isinstance(patch, dict):
            logger.warning("ignoring %s.%s: expected a mapping", source, key)
        else:
            out[str(key)] = patch
    return out
```

Replace the body of `load_flavour` from `data: dict = {}` through the `return FlavourManifest(...)` with:

```python
    raw: object = None
    try:
        with path.open(encoding="utf-8") as f:
            raw = yaml.safe_load(f)
    except (OSError, ValueError, yaml.YAMLError) as exc:
        logger.warning("ignoring %s: %s", path, exc)
    spec = validate_lenient(FlavourSpec, raw, source=str(path))
    name = spec.name or path.parent.name
    persona = ""
    # (keep the existing persona.md block unchanged)
    return FlavourManifest(
        name=name,
        description=spec.description,
        default_agent=spec.default_agent or "default",
        agents=tuple(spec.agents),
        capabilities=tuple(spec.capabilities),
        policies=_clean_overlays(spec.policies, source=f"{path}[policies]"),
        shared_policies=_clean_overlays(spec.shared_policies, source=f"{path}[shared_policies]"),
        persona=persona,
        model=spec.model,
        provider=spec.provider,
        reasoning_effort=spec.reasoning_effort,
        source_layer=source_layer,
    )
```

Keep the existing `persona.md` try/except block exactly where `persona = ""` stands. Update the module docstring's last sentence to "Parsing degrades, never raises, like ``parse_agent_md``; invalid values fall back with a ``ziro.config`` warning."

`validate_lenient` of a `policies: [x]` value drops the key, so it becomes `{}`; a non-mapping file gives the defaults. Both match the old degrade path.

- [ ] **Step 4: Prune at use**

`flavour_runtime.py`, `flavour_overrides`:

```python
    from ziro.core.flavours import prune_overlay

    shared = prune_overlay(filename, manifest.shared_policies.get(filename) or {},
                           source=f"flavour {manifest.name} shared_policies.{filename}")
    key = f"{agent_id}/{filename}"
    per_agent = prune_overlay(filename, manifest.policies.get(key) or {},
                              source=f"flavour {manifest.name} policies.{key}")
    return {**shared, **per_agent}
```

Update its docstring: values a section model rejects are dropped with a warning; the overlay stays partial. (This module stays config-free: `prune_overlay` imports only the one section model, lazily, and `flavour_overrides` only runs inside a policy loader.)

`flavour_apply.py`, in the policy loop, after the bare-filename branch:

```python
        from ziro.core.flavours import prune_overlay

        patch = prune_overlay(policy_file, patch, source=f"flavour {manifest.name} policies.{target}")
        for key, value in patch.items():
            manager.apply_policy_override(agent_id, policy_file, key, value)
```

(replacing the `if isinstance(patch, dict): for ...` block).

`app/cli/init.py`, in the `for target_key, patch in manifest.policies.items():` loop, replace `if not isinstance(patch, dict): continue` with:

```python
            from ziro.core.flavours import prune_overlay

            patch = prune_overlay(policy_file, patch, source=f"flavour {manifest.name} policies.{target_key}")
            if not patch:
                continue
```

- [ ] **Step 5: Run tests and mypy, commit**

Run: `uv run --no-sync pytest tests/test_flavour_spec.py tests/test_flavours.py tests/test_flavour_overlay.py tests/test_flavour_runtime.py tests/test_flavour_persona.py tests/test_init.py tests/test_onboarding_flow.py -q -n 4` → PASS. `uv run --no-sync mypy .` → clean.

```bash
git add packages/ziro-core/src/ziro app/cli/init.py tests/test_flavour_spec.py
git commit -m "feat(config): load flavour.yaml through FlavourSpec; prune overlays at use"
```

---

### Task 3: `PaletteModel` and `load_palette`

**Files:**
- Modify: `app/tui/theme.py`
- Test: `tests/test_theme_model.py`

**Interfaces:**
- Produces: `PaletteModel` (`name`, `label`: optional text; the eight slots: `str | None`, each a parseable colour); `load_palette(path) -> Palette` (signature and missing-slot `ValueError` unchanged).

- [ ] **Step 1: Failing tests**

Create `tests/test_theme_model.py`:

```python
"""Theme files load through PaletteModel."""
from __future__ import annotations

import logging
from pathlib import Path

import pytest

from app.tui.theme import BUILTIN_ZIRO, BUNDLED_THEMES, load_palette

SLOTS = "background: '#000'\nsurface: '#111'\npanel: '#222'\nforeground: '#eee'\nprimary: '#f00'\nsecondary: '#0f0'\nmuted: '#666'\nerror: '#f33'\n"


@pytest.mark.parametrize("path", sorted(BUNDLED_THEMES.glob("*.yaml")), ids=lambda p: p.stem)
def test_bundled_unchanged(path: Path) -> None:
    import yaml

    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    p = load_palette(path)
    assert (p.name, p.label) == (str(data.get("name") or path.stem), str(data.get("label") or p.name.title()))
    assert p.primary == data["primary"] and p.background == data["background"]


def test_bad_colour_falls_back(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    f = tmp_path / "x.yaml"
    f.write_text(SLOTS.replace("'#f00'", "nope").replace("'#666'", "12"), encoding="utf-8")
    with caplog.at_level(logging.WARNING, logger="ziro.config"):
        p = load_palette(f)
    assert (p.primary, p.muted, p.secondary) == (BUILTIN_ZIRO.primary, BUILTIN_ZIRO.muted, "#0f0")
    assert len([r for r in caplog.records if r.name == "ziro.config"]) == 2


def test_missing_slot_still_raises(tmp_path: Path) -> None:
    f = tmp_path / "x.yaml"
    f.write_text("name: x\nprimary: '#fff'\n", encoding="utf-8")
    with pytest.raises(ValueError):
        load_palette(f)


def test_label_defaults(tmp_path: Path) -> None:
    f = tmp_path / "my_theme.yaml"
    f.write_text(SLOTS, encoding="utf-8")
    assert (load_palette(f).name, load_palette(f).label) == ("my_theme", "My_Theme")
```

Run: `uv run --no-sync pytest tests/test_theme_model.py -q`
Expected: `test_bad_colour_falls_back` FAILS; the rest pass (they pin unchanged behaviour).

- [ ] **Step 2: Model and loader**

In `theme.py`, add (after `BUILTIN_CARBON`):

```python
def _colour(value: object) -> object:
    from textual.color import Color

    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError("expected a colour such as '#C4F03C'")
    Color.parse(value)  # raises on anything Textual cannot render
    return value


_Colour = Annotated[str | None, BeforeValidator(_colour)]


class PaletteModel(BaseModel):
    """``tui/themes/<name>.yaml``: a name, a label and eight colour slots."""

    model_config = ConfigDict(json_schema_extra={"required": list(_SLOTS)})

    name: str | None = Field(default=None, description="Theme id for /theme. Defaults to the file name.")
    label: str | None = Field(default=None, description="Display name. Defaults to the name, title-cased.")
    background: _Colour = Field(default=None, description="App background.")
    surface: _Colour = Field(default=None, description="Modals, the input box, tables.")
    panel: _Colour = Field(default=None, description="Side pane and footer.")
    foreground: _Colour = Field(default=None, description="Body text.")
    primary: _Colour = Field(default=None, description="The accent: focus borders, the agent name.")
    secondary: _Colour = Field(default=None, description="Hairlines, section rules, detail text.")
    muted: _Colour = Field(default=None, description="Meta text, done items.")
    error: _Colour = Field(default=None, description="Errors.")
```

with `from typing import Annotated` and `from pydantic import BaseModel, BeforeValidator, ConfigDict, Field` added to the imports. (`Color.parse` raises `ColorParseError`; check it subclasses `ValueError` so pydantic reports it as a validation error. If not, catch it and raise `ValueError`.)

Replace `load_palette`'s body:

```python
    from ziro.schemas.lenient import validate_lenient

    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    if not isinstance(data, dict):
        raise ValueError(f"theme {path.name} is not a mapping")
    missing = [s for s in _SLOTS if not data.get(s)]
    if missing:
        raise ValueError(f"theme {path.name} missing slots: {', '.join(missing)}")
    m = validate_lenient(PaletteModel, data, source=path.name)
    name = str(m.name or path.stem)
    slots = {s: getattr(m, s) or getattr(BUILTIN_ZIRO, s) for s in _SLOTS}
    return Palette(name=name, label=str(m.label or name.title()), **slots)
```

(A non-mapping file used to raise `AttributeError` on `.get`; it now raises `ValueError`; `_scan` catches both, so discovery is unchanged.)

- [ ] **Step 3: Run tests and mypy, commit**

Run: `uv run --no-sync pytest tests/test_theme_model.py tests/test_themes.py -q` → PASS (snapshot tests skip off Linux). `uv run --no-sync mypy .` → clean.

```bash
git add app/tui/theme.py tests/test_theme_model.py
git commit -m "feat(tui): load themes through PaletteModel; a bad colour falls back"
```

---

### Task 4: Publish the flavour and theme schemas

**Files:**
- Modify: `packages/ziro-core/src/ziro/schemas/build.py`, `app/tui/theme.py` (`theme_schema`)
- Modify: `tests/test_schemas_build.py`
- Regenerate: `apps/web/public/schemas/v1/flavour.schema.json`, `theme.schema.json`
- Modify: `AGENTS.md`, `docs/superpowers/specs/2026-10-01-config-json-schemas-design.md`

**Interfaces:**
- Consumes: `FlavourSpec`, `PaletteModel`, `SECTION_MAP`, `schema_url`, `finalize_schema`.

- [ ] **Step 1: Failing tests**

In `tests/test_schemas_build.py`: delete `test_placeholder_files_are_open`. Add:

```python
def test_flavour_typed(schemas: dict[str, dict]) -> None:
    v = _validator(schemas, "flavour")
    assert v.is_valid({"name": "x", "agents": ["a"], "shared_policies": {"shell_policy.yaml": {"enabled": True}}})
    assert v.is_valid({"policies": {"coder/webfetch_policy.yaml": {"enabled": False}}})
    assert v.is_valid({"policies": {"guardrails_policy.yaml": {"enable_input_guard": False}}})  # bare file
    assert not v.is_valid({"nmae": "x"})
    assert not v.is_valid({"shared_policies": {"shel_policy.yaml": {}}})
    assert not v.is_valid({"policies": {"coder/webfetch_polcy.yaml": {}}})
    assert not v.is_valid({"shared_policies": {"shell_policy.yaml": {"enabeld": True}}})


@pytest.mark.parametrize(
    "path", sorted((ZIRO / "flavours").glob("*/flavour.yaml")), ids=lambda p: p.parent.name
)
def test_bundled_flavours_validate(schemas: dict[str, dict], path: Path) -> None:
    doc = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert [e.message for e in _validator(schemas, "flavour").iter_errors(doc)] == []


def test_theme_typed() -> None:
    import jsonschema

    from app.tui.theme import BUNDLED_THEMES, theme_schema

    s = theme_schema()
    for f in sorted(BUNDLED_THEMES.glob("*.yaml")):
        assert jsonschema.Draft202012Validator(s).is_valid(yaml.safe_load(f.read_text(encoding="utf-8"))), f.name
    assert not jsonschema.Draft202012Validator(s).is_valid({"name": "x", "primry": "#fff"})
    assert not jsonschema.Draft202012Validator(s).is_valid({"name": "x"})  # slots required
```

Run: `uv run --no-sync pytest tests/test_schemas_build.py -q` → the new tests FAIL.

- [ ] **Step 2: Flavour schema**

`build.py`: import `FlavourSpec` from `ziro.core.flavours`, then add:

```python
def _overlay_ref(section: str) -> JsonSchema:
    # The same definition the agent schema uses for that section (nullable, partial).
    return {"$ref": f"{schema_url('agent-settings')}#/properties/{section}"}


def _flavour_schema() -> JsonSchema:
    raw = FlavourSpec.model_json_schema(mode="validation")
    by_file = sorted(SECTION_MAP.items())
    raw["properties"]["shared_policies"] = {
        **{k: v for k, v in raw["properties"]["shared_policies"].items() if k in ("description", "title")},
        "type": "object",
        "properties": {fname: _overlay_ref(section) for fname, section in by_file},
        "additionalProperties": False,
    }
    raw["properties"]["policies"] = {
        **{k: v for k, v in raw["properties"]["policies"].items() if k in ("description", "title")},
        "type": "object",
        "patternProperties": {
            f"^([^/]+/)?{re.escape(fname)}$": _overlay_ref(section) for fname, section in by_file
        },
        "additionalProperties": False,
    }
    return finalize_schema(
        raw, name="flavour", title="Ziro flavour", description="A flavour manifest: flavours/<name>/flavour.yaml."
    )
```

with `import re`. Replace the `"flavour": _open(...)` entry with `"flavour": _flavour_schema(),`. Delete `_open` if now unused.

Check the `finalize_schema` strictness pass does not add `additionalProperties: false` inside the overlay `$ref` targets (they are refs, not inline objects) and that `"type": "object"` with `patternProperties` and no `properties` is left alone by `_close_objects` (it closes only objects that have `properties`; the policies object sets `additionalProperties` itself).

- [ ] **Step 3: Theme schema**

`theme_schema()` in `app/tui/theme.py`:

```python
def theme_schema() -> dict[str, Any]:
    """Published schema for ``tui/themes/*.yaml``."""
    from ziro.schemas.finalize import finalize_schema

    return finalize_schema(
        PaletteModel.model_json_schema(mode="validation"),
        name="theme",
        title="Ziro TUI theme",
        description="A TUI colour palette: tui/themes/<name>.yaml.",
    )
```

- [ ] **Step 4: Regenerate and verify**

Run: `uv run --no-sync ziro schema --write`; `git status --short apps/web/public/schemas`
Expected: only `flavour.schema.json` and `theme.schema.json` modified.

Run: `uv run --no-sync pytest tests/test_schemas_build.py tests/test_config_schemas.py tests/test_schema_cli.py tests/test_bundled_modelines.py tests/test_schemas_finalize.py -q` → PASS.

- [ ] **Step 5: Docs**

`AGENTS.md`, "Config JSON Schemas" bullet: replace "Flavours and themes are still open placeholders." with "Flavour overlays stay raw dicts, pruned per section at use (`prune_overlay`); themes load through `PaletteModel`. No published schema is an open placeholder."

Spec, section 5 "Rollout", after item 6 add: "All six shipped by 2026-10-02 (#113 to #117, then this PR). The follow-up `ziro config check` command (validate every config file against the published schemas) is its own PR."

- [ ] **Step 6: Full verification and commit**

Run: `uv run --no-sync pytest tests -q --ignore=tests/e2e -n 4` → PASS. `uv run --no-sync mypy .` → clean. `uv run --no-sync ziro schema --check` → exit 0.

```bash
git add packages/ziro-core/src/ziro/schemas app/tui/theme.py apps/web/public/schemas tests/test_schemas_build.py AGENTS.md docs/superpowers/specs/2026-10-01-config-json-schemas-design.md
git commit -m "feat(schemas): publish typed flavour and theme schemas"
```
