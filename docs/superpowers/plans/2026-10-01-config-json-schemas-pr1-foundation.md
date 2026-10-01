# Config JSON Schemas, PR 1 (Foundation) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Generate JSON Schemas for Ziro's YAML config from the existing Pydantic models, commit them under `apps/web/public/schemas/v1/`, keep them in sync with a drift test, serve them from ziro-agent.com, and map them in VS Code for contributors.

**Architecture:** A new import-light package `ziro/schemas/` in ziro-core holds the version constants, a post-processing pass (`finalize_schema`) and the builder (`build_schemas`) that assembles root `AgentSettings` / `LayerSettings` models from the existing section models. Sections with no model yet publish as open `{"type": "object"}` placeholders that later PRs tighten additively. A thin `ziro schema` command in `app/cli/` adds the TUI theme schema and writes or checks the committed files. The Next.js site serves them as static files.

**Tech Stack:** Python 3.11, Pydantic 2.13 (`model_json_schema`), `jsonschema` 4.26 + `referencing` (tests only), argparse, Next.js 16 (`next.config.ts` headers).

**Spec:** `docs/superpowers/specs/2026-10-01-config-json-schemas-design.md` (this plan is rollout PR 1 of 6; PRs 2 to 6 get their own plans).

## Global Constraints

- Schema version constant `SCHEMA_VERSION = "v1"`; base URL `https://ziro-agent.com/schemas/v1`. Defined once in `ziro/schemas/finalize.py`.
- `$schema` is `https://json-schema.org/draft/2020-12/schema`; `$id` is the file's public URL.
- Generate with `model_json_schema(mode="validation")`.
- `additionalProperties: false` in the published schema only; runtime models stay `extra="ignore"`. The pass never overwrites an existing `additionalProperties`.
- No section is required in either settings schema.
- Committed JSON in `apps/web/public/schemas/v1/` is the only copy. Output is deterministic: `sort_keys=True`, 2-space indent, `ensure_ascii=False`, trailing `\n`, LF line endings.
- `v1` changes are additive only (new optional fields, new sections, widened enums, description changes).
- ziro-core (`packages/ziro-core/src/ziro/`) never imports `app`.
- The Vercel build runs no Python.
- No em-dashes in user-facing text (CLI output, README, schema titles/descriptions).
- Keep `uv run mypy .` green; no new declared `Any` beyond the `JsonSchema = dict[str, Any]` alias for raw JSON.
- `app/<subsystem>` import paths alias to `ziro`; edit files under `packages/ziro-core/src/ziro/`. `app/cli/`, `app/tui/`, `app/main.py` are genuinely under `app/`.

## Review Focus

1. **Guardrail backend entry without `type:`.** The loader defaults it to `openai` (`guardrails/policy_loader.py`), so the schema must accept it; the raw Pydantic output rejects it as matching several variants. Pinned in Task 1 (`test_backend_without_type_validates`) and Task 2 (bundled files validate).
2. **Empty section or empty split file** (`shell:` with no value, or an empty `shell_policy.yaml`, both load as `null`). Must validate. Pinned in Task 2 (`test_null_section_validates`, `test_wrapper_accepts_empty_file`).
3. **Windows CRLF checkout** makes a byte-for-byte drift check fail falsely. Expected: no false drift. Pinned in Task 3 (`test_check_ignores_crlf`) and Task 4 (`.gitattributes`).
4. **`ziro schema --write` from a pip install** (no `apps/web/public`). Expected: clear message, exit 2, nothing written. Pinned in Task 3 (`test_write_outside_checkout_fails_cleanly`).
5. **Placeholder sections must accept any mapping** (`meta`, `persona`, `tools`, `mcp`, `plugins`, `security`, `skills`), so PR 1 flags nothing a user already writes there. Pinned in Task 2 (`test_placeholder_sections_accept_any_keys`).

---

## File structure

| Path | Responsibility |
|---|---|
| `packages/ziro-core/src/ziro/schemas/__init__.py` (create) | Package docstring (versioning rule); re-exports constants only, so importing it stays cheap |
| `packages/ziro-core/src/ziro/schemas/finalize.py` (create) | Constants, `schema_url`, `finalize_schema`, `render_schema` |
| `packages/ziro-core/src/ziro/schemas/settings.py` (create) | Root models `AgentSettings`, `LayerSettings` |
| `packages/ziro-core/src/ziro/schemas/build.py` (create) | `build_schemas`, default-variant patch, section wrappers |
| `app/tui/theme.py` (modify) | `theme_schema()` placeholder |
| `app/cli/schema.py` (create) | `ziro schema --write / --check / --out` |
| `app/main.py` (modify, ~line 801) | Route `schema` subcommand |
| `apps/web/public/schemas/v1/**` (generate) | Published schemas |
| `.gitattributes` (modify) | LF for published schemas |
| `pyproject.toml` (modify) | `jsonschema` dev dependency |
| `apps/web/next.config.ts`, `apps/web/README.md` (modify) | Serving headers, docs |
| `.vscode/settings.json`, `CONTRIBUTING.md`, `AGENTS.md` (modify) | Editor mapping, contributor docs, agent map |
| `tests/test_schemas_finalize.py`, `tests/test_schemas_build.py`, `tests/test_schema_cli.py`, `tests/test_config_schemas.py` (create) | Tests |

---

### Task 1: Version constants and the finalize pass

**Files:**
- Create: `packages/ziro-core/src/ziro/schemas/__init__.py`
- Create: `packages/ziro-core/src/ziro/schemas/finalize.py`
- Test: `tests/test_schemas_finalize.py`
- Modify: `pyproject.toml` (dev group)

**Interfaces:**
- Produces:
  - `SCHEMA_VERSION: str = "v1"`, `SCHEMA_BASE_URL: str`, `DRAFT: str`
  - `JsonSchema = dict[str, Any]`
  - `schema_url(name: str) -> str` (e.g. `schema_url("sections/shell")`)
  - `finalize_schema(schema: JsonSchema, *, name: str, title: str, description: str | None = None) -> JsonSchema` (returns a deep copy)
  - `apply_default_variant(schema: JsonSchema, *, prop: str, value: str) -> JsonSchema` (returns a deep copy)
  - `render_schema(schema: JsonSchema) -> str`

- [ ] **Step 1: Add `jsonschema` to the dev group**

In `pyproject.toml`, `[dependency-groups] dev`, add after `"pytest-cov>=7.0,<7.2",`:

```toml
    "jsonschema>=4.23,<5",
```

Run: `uv sync`
Expected: completes; `uv run python -c "import jsonschema, referencing"` exits 0.

- [ ] **Step 2: Write the failing tests**

Create `tests/test_schemas_finalize.py`:

```python
"""finalize_schema / apply_default_variant / render_schema (config JSON Schemas)."""
from __future__ import annotations

import json
from typing import Annotated, Literal

import jsonschema
from pydantic import BaseModel, Field

from ziro.schemas.finalize import (
    DRAFT,
    SCHEMA_BASE_URL,
    SCHEMA_VERSION,
    apply_default_variant,
    finalize_schema,
    render_schema,
    schema_url,
)


class _Inner(BaseModel):
    x: int = 1


class _Outer(BaseModel):
    """Outer doc."""

    inner: _Inner = _Inner()
    named: dict[str, _Inner] = {}
    free: dict[str, str] = {}


def _validator(schema: dict) -> jsonschema.Draft202012Validator:
    return jsonschema.Draft202012Validator(schema)


def test_constants_and_url() -> None:
    assert SCHEMA_VERSION == "v1"
    assert SCHEMA_BASE_URL == "https://ziro-agent.com/schemas/v1"
    assert schema_url("sections/shell") == "https://ziro-agent.com/schemas/v1/sections/shell.schema.json"


def test_header_fields() -> None:
    s = finalize_schema(_Outer.model_json_schema(), name="outer", title="Outer", description="Doc")
    assert s["$schema"] == DRAFT
    assert s["$id"] == schema_url("outer")
    assert s["title"] == "Outer"
    assert s["description"] == "Doc"


def test_unknown_key_rejected_at_every_model_level() -> None:
    s = finalize_schema(_Outer.model_json_schema(), name="outer", title="Outer")
    v = _validator(s)
    assert v.is_valid({"inner": {"x": 2}})
    assert not v.is_valid({"innr": {}})
    assert not v.is_valid({"inner": {"y": 2}})


def test_named_map_keeps_typed_values() -> None:
    s = finalize_schema(_Outer.model_json_schema(), name="outer", title="Outer")
    v = _validator(s)
    assert v.is_valid({"named": {"anything": {"x": 3}}})
    assert not v.is_valid({"named": {"anything": {"typo": 3}}})
    assert v.is_valid({"free": {"ANY_KEY": "v"}})
    assert not v.is_valid({"free": {"ANY_KEY": 3}})


def test_input_not_mutated() -> None:
    raw = _Outer.model_json_schema()
    before = json.dumps(raw, sort_keys=True)
    finalize_schema(raw, name="outer", title="Outer")
    assert json.dumps(raw, sort_keys=True) == before


def test_open_marker_skips_closing() -> None:
    raw = {"type": "object", "properties": {"a": {"type": "string"}}, "x-ziro-open": True}
    s = finalize_schema(raw, name="o", title="O")
    assert "additionalProperties" not in s
    assert _validator(s).is_valid({"a": "x", "b": 1})


class _OpenAI(BaseModel):
    type: Literal["openai"] = "openai"
    model: str = "m"


class _Presidio(BaseModel):
    type: Literal["presidio"] = "presidio"
    language: str = "en"


class _Backends(BaseModel):
    # Same shape as guardrails PolicyConfig.backends: a discriminated union whose
    # loader fills in type=openai when it is omitted.
    backends: dict[str, Annotated[_OpenAI | _Presidio, Field(discriminator="type")]] = {}


def test_backend_without_type_validates() -> None:
    s = finalize_schema(
        apply_default_variant(_Backends.model_json_schema(mode="validation"), prop="type", value="openai"),
        name="h",
        title="H",
    )
    v = _validator(s)
    assert v.is_valid({"backends": {"x": {"model": "m"}}})
    assert v.is_valid({"backends": {"x": {"type": "presidio", "language": "de"}}})
    assert not v.is_valid({"backends": {"x": {"type": "presidio", "model": "m"}}})
    assert not v.is_valid({"backends": {"x": {"modle": "m"}}})


def test_render_is_deterministic_lf() -> None:
    out = render_schema({"b": 1, "a": "é"})
    assert out == '{\n  "a": "é",\n  "b": 1\n}\n'
```

- [ ] **Step 3: Run the tests to verify they fail**

Run: `uv run pytest tests/test_schemas_finalize.py -v`
Expected: FAIL at collection with `ModuleNotFoundError: No module named 'ziro.schemas'`.

- [ ] **Step 4: Implement the package**

Create `packages/ziro-core/src/ziro/schemas/__init__.py`:

```python
"""JSON Schemas for Ziro's user-facing YAML config, generated from the models.

The published files live in ``apps/web/public/schemas/<version>/`` and are served
at ``https://ziro-agent.com/schemas/<version>/``. They are generated, never
hand-edited: run ``ziro schema --write`` after changing a config model, and the
drift test (``tests/test_config_schemas.py``) fails until you do.

Versioning rule. Within ``v1`` only additive changes are allowed: new optional
fields, new sections, widened enums, description changes. Removing or renaming
a key, narrowing a type or enum, or making a field required means a new ``v2/``
directory, and ``v1/`` stays published unchanged.

This package is import-light on purpose (constants only); the builder that
imports every section model is ``ziro.schemas.build``.

Design: docs/superpowers/specs/2026-10-01-config-json-schemas-design.md
"""
from __future__ import annotations

from ziro.schemas.finalize import SCHEMA_BASE_URL, SCHEMA_VERSION, schema_url

__all__ = ["SCHEMA_BASE_URL", "SCHEMA_VERSION", "schema_url"]
```

Create `packages/ziro-core/src/ziro/schemas/finalize.py`:

```python
"""Post-processing shared by every published config schema.

``finalize_schema`` adds the header fields and closes every model object
(``additionalProperties: false``) so a misspelled key is flagged in the editor.
Runtime models keep pydantic's ``extra="ignore"``; only the published schema is
strict.
"""
from __future__ import annotations

import copy
import json
from typing import Any

SCHEMA_VERSION = "v1"
SCHEMA_BASE_URL = f"https://ziro-agent.com/schemas/{SCHEMA_VERSION}"
DRAFT = "https://json-schema.org/draft/2020-12/schema"

# Raw JSON Schema documents are untyped JSON by nature.
JsonSchema = dict[str, Any]

# A model can opt out of closing with json_schema_extra={"x-ziro-open": True}.
OPEN_MARKER = "x-ziro-open"


def schema_url(name: str) -> str:
    """Public URL of a published schema, e.g. ``sections/shell``."""
    return f"{SCHEMA_BASE_URL}/{name}.schema.json"


def _close_objects(node: object) -> None:
    # Close an object only when it came from a model (it has ``properties``) and
    # says nothing about extra keys yet. ``dict[str, X]`` fields already carry an
    # ``additionalProperties`` schema for their values, which must be kept.
    if isinstance(node, dict):
        if (
            node.get("type") == "object"
            and "properties" in node
            and "additionalProperties" not in node
            and not node.get(OPEN_MARKER)
        ):
            node["additionalProperties"] = False
        for value in node.values():
            _close_objects(value)
    elif isinstance(node, list):
        for item in node:
            _close_objects(item)


def finalize_schema(
    schema: JsonSchema, *, name: str, title: str, description: str | None = None
) -> JsonSchema:
    """A closed copy of ``schema`` with ``$schema``, ``$id``, ``title`` and
    (optionally) ``description`` set."""
    out = copy.deepcopy(schema)
    _close_objects(out)
    out["$schema"] = DRAFT
    out["$id"] = schema_url(name)
    out["title"] = title
    if description:
        out["description"] = description
    return out


def _default_variant(node: object, prop: str, value: str) -> object:
    if isinstance(node, list):
        return [_default_variant(item, prop, value) for item in node]
    if not isinstance(node, dict):
        return node
    rebuilt = {k: _default_variant(v, prop, value) for k, v in node.items()}
    disc = rebuilt.get("discriminator")
    mapping = disc.get("mapping") if isinstance(disc, dict) else None
    if isinstance(disc, dict) and disc.get("propertyName") == prop and isinstance(mapping, dict) and value in mapping:
        return {
            "if": {"not": {"required": [prop]}},
            "then": {"$ref": mapping[value]},
            "else": rebuilt,
        }
    return rebuilt


def apply_default_variant(schema: JsonSchema, *, prop: str, value: str) -> JsonSchema:
    """Make a discriminated union accept entries that omit the discriminator,
    validating them as the ``value`` variant. Mirrors loaders that fill in a
    default discriminator before validation."""
    out = _default_variant(copy.deepcopy(schema), prop, value)
    assert isinstance(out, dict)
    return out


def render_schema(schema: JsonSchema) -> str:
    """Deterministic text for a committed schema file (LF, trailing newline)."""
    return json.dumps(schema, indent=2, sort_keys=True, ensure_ascii=False) + "\n"
```

- [ ] **Step 5: Run the tests to verify they pass**

Run: `uv run pytest tests/test_schemas_finalize.py -v`
Expected: all PASS.

- [ ] **Step 6: Type-check**

Run: `uv run mypy .`
Expected: `Success: no issues found`.

- [ ] **Step 7: Commit**

```bash
git add pyproject.toml uv.lock packages/ziro-core/src/ziro/schemas tests/test_schemas_finalize.py
git commit -m "feat(schemas): version constants and the finalize pass for config schemas"
```

---

### Task 2: Root settings models and `build_schemas`

**Files:**
- Create: `packages/ziro-core/src/ziro/schemas/settings.py`
- Create: `packages/ziro-core/src/ziro/schemas/build.py`
- Test: `tests/test_schemas_build.py`
- Modify: `docs/superpowers/specs/2026-10-01-config-json-schemas-design.md` (wrapper `$ref` target, PR 1 placeholders)

**Interfaces:**
- Consumes: `finalize_schema`, `apply_default_variant`, `schema_url`, `DRAFT`, `JsonSchema` (Task 1); `SECTION_MAP` from `ziro.core.settings_io`.
- Produces:
  - `AgentSettings(BaseModel)` with one optional field per `SECTION_MAP` value
  - `LayerSettings(BaseModel)` with `resources`, `security`, `skills`, `mcp`
  - `build_schemas() -> dict[str, JsonSchema]`, keys: `agent-settings`, `layer-settings`, `flavour`, `registry`, and `sections/<section>` for every `SECTION_MAP` section. Keys are paths relative to the version dir, without `.schema.json`.

- [ ] **Step 1: Write the failing tests**

Create `tests/test_schemas_build.py`:

```python
"""build_schemas: the published config schema set (rollout PR 1)."""
from __future__ import annotations

from pathlib import Path

import jsonschema
import pytest
import yaml
from referencing import Registry, Resource

from ziro.core.settings_io import SECTION_MAP
from ziro.schemas.build import build_schemas
from ziro.schemas.finalize import schema_url
from ziro.schemas.settings import AgentSettings, LayerSettings

ZIRO = Path(__file__).resolve().parents[1] / "packages" / "ziro-core" / "src" / "ziro"
PLACEHOLDER_SECTIONS = ["meta", "persona", "tools", "mcp", "plugins"]


@pytest.fixture(scope="module")
def schemas() -> dict[str, dict]:
    return build_schemas()


def _validator(schemas: dict[str, dict], name: str) -> jsonschema.Draft202012Validator:
    registry = Registry().with_resources(
        (s["$id"], Resource.from_contents(s)) for s in schemas.values()
    )
    return jsonschema.Draft202012Validator(schemas[name], registry=registry)


def test_agent_settings_has_every_section() -> None:
    assert set(AgentSettings.model_fields) == set(SECTION_MAP.values())


def test_layer_settings_sections() -> None:
    assert set(LayerSettings.model_fields) == {"resources", "security", "skills", "mcp"}


def test_schema_set(schemas: dict[str, dict]) -> None:
    expected = {"agent-settings", "layer-settings", "flavour", "registry"}
    expected |= {f"sections/{s}" for s in SECTION_MAP.values()}
    assert set(schemas) == expected
    for name, s in schemas.items():
        assert s["$id"] == schema_url(name)


def test_no_section_required(schemas: dict[str, dict]) -> None:
    assert "required" not in schemas["agent-settings"]
    assert "required" not in schemas["layer-settings"]
    v = _validator(schemas, "agent-settings")
    assert v.is_valid({})


@pytest.mark.parametrize(
    "path", sorted((ZIRO / "agents").glob("*/settings.yaml")), ids=lambda p: p.parent.name
)
def test_bundled_agent_settings_validate(schemas: dict[str, dict], path: Path) -> None:
    doc = yaml.safe_load(path.read_text(encoding="utf-8"))
    errors = [f"{list(e.absolute_path)}: {e.message}" for e in _validator(schemas, "agent-settings").iter_errors(doc)]
    assert errors == []


def test_typo_in_typed_section_rejected(schemas: dict[str, dict]) -> None:
    v = _validator(schemas, "agent-settings")
    assert v.is_valid({"shell": {"enabled": True}})
    assert not v.is_valid({"shell": {"enabeld": True}})
    assert not v.is_valid({"shel": {}})


def test_null_section_validates(schemas: dict[str, dict]) -> None:
    assert _validator(schemas, "agent-settings").is_valid({"shell": None, "meta": None})


def test_placeholder_sections_accept_any_keys(schemas: dict[str, dict]) -> None:
    v = _validator(schemas, "agent-settings")
    for section in PLACEHOLDER_SECTIONS:
        assert v.is_valid({section: {"anything": {"nested": [1, "x"]}}}), section
    lv = _validator(schemas, "layer-settings")
    for section in ["security", "skills", "mcp"]:
        assert lv.is_valid({section: {"anything": 1}}), section


def test_layer_resources_typed(schemas: dict[str, dict]) -> None:
    v = _validator(schemas, "layer-settings")
    assert v.is_valid({"resources": {}})
    assert not v.is_valid({"resources": {"subagnts": {}}})


def test_guardrail_backend_without_type(schemas: dict[str, dict]) -> None:
    v = _validator(schemas, "agent-settings")
    assert v.is_valid({"guardrails": {"backends": {"judge": {"model": "m"}}}})


def test_wrapper_validates_split_file(schemas: dict[str, dict]) -> None:
    v = _validator(schemas, "sections/permissions")
    assert v.is_valid({"enabled": True})
    assert not v.is_valid({"enabeld": True})


def test_wrapper_accepts_empty_file(schemas: dict[str, dict]) -> None:
    assert _validator(schemas, "sections/shell").is_valid(None)


def test_bundled_split_file_validates(schemas: dict[str, dict]) -> None:
    path = Path(__file__).resolve().parents[1] / ".ziro" / "agents" / "default" / "agents_md_policy.yaml"
    doc = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert list(_validator(schemas, "sections/agents_md").iter_errors(doc)) == []


def test_placeholder_files_are_open(schemas: dict[str, dict]) -> None:
    for name in ["flavour", "registry"]:
        assert _validator(schemas, name).is_valid({"anything": 1}), name
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `uv run pytest tests/test_schemas_build.py -v`
Expected: FAIL at collection with `ModuleNotFoundError: No module named 'ziro.schemas.build'`.

- [ ] **Step 3: Implement the root models**

Create `packages/ziro-core/src/ziro/schemas/settings.py`:

```python
"""Root models for the two kinds of ``settings.yaml``.

They exist to generate the published schemas. Each field reuses the model its
loader already validates with; sections still read as plain dicts are typed
``dict[str, Any]`` until their own models land (spec rollout PRs 3 to 6), which
publishes them as open objects so ``v1`` can only grow stricter additively.
"""
from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict

from ziro.agents_md import AgentsMdConfig
from ziro.clarify.models import ClarifyConfig
from ziro.compaction.models import CompactionConfig
from ziro.core.resources import ResourcesConfig
from ziro.fs.models import FsConfig
from ziro.guardrails.models import PolicyConfig
from ziro.handoff.models import HandoffConfig
from ziro.hooks.models import HooksConfig
from ziro.io.attachments import AttachmentConfig
from ziro.memory.models import MemoryConfig
from ziro.modes.models import ModesConfig
from ziro.permissions.models import PermissionPolicy
from ziro.queue.models import QueueConfig
from ziro.subagents.models import SpawnPolicy
from ziro.tools.shell_models import ShellConfig
from ziro.voice.models import VoiceConfig
from ziro.webfetch.models import WebFetchConfig
from ziro.websearch.models import WebSearchConfig


class AgentSettings(BaseModel):
    """One agent's config: <layer>/agents/<id>/settings.yaml. Every section is
    optional; a layer may override just one of them."""

    model_config = ConfigDict(title="Ziro agent settings")

    meta: dict[str, Any] | None = None
    persona: dict[str, Any] | None = None
    tools: dict[str, Any] | None = None
    mcp: dict[str, Any] | None = None
    guardrails: PolicyConfig | None = None
    compaction: CompactionConfig | None = None
    attachments: AttachmentConfig | None = None
    hooks: HooksConfig | None = None
    permissions: PermissionPolicy | None = None
    modes: ModesConfig | None = None
    handoff: HandoffConfig | None = None
    memory: MemoryConfig | None = None
    subagents: SpawnPolicy | None = None
    webfetch: WebFetchConfig | None = None
    websearch: WebSearchConfig | None = None
    clarify: ClarifyConfig | None = None
    agents_md: AgentsMdConfig | None = None
    fs: FsConfig | None = None
    plugins: dict[str, Any] | None = None
    shell: ShellConfig | None = None
    voice: VoiceConfig | None = None
    queue: QueueConfig | None = None


class LayerSettings(BaseModel):
    """Host-level config shared by every agent in a layer: <layer>/settings.yaml."""

    model_config = ConfigDict(title="Ziro layer settings")

    resources: ResourcesConfig | None = None
    security: dict[str, Any] | None = None
    skills: dict[str, Any] | None = None
    mcp: dict[str, Any] | None = None
```

- [ ] **Step 4: Implement the builder**

Create `packages/ziro-core/src/ziro/schemas/build.py`:

```python
"""Build every published config schema except the TUI theme (that model lives in
``app/`` and is added by ``ziro schema``)."""
from __future__ import annotations

from ziro.core.settings_io import SECTION_MAP
from ziro.schemas.finalize import (
    DRAFT,
    JsonSchema,
    apply_default_variant,
    finalize_schema,
    schema_url,
)
from ziro.schemas.settings import AgentSettings, LayerSettings

# The guardrails loader fills in ``type: openai`` for a backend that omits it,
# so the schema must accept that too.
_GUARDRAIL_DEFAULT_BACKEND = "openai"


def _section_wrapper(section: str, filename: str) -> JsonSchema:
    # A legacy split file holds one section's body. Point at that property of the
    # agent schema (a cross-file $ref every validator resolves). The property is
    # nullable, which is right: an empty file loads as null.
    return {
        "$schema": DRAFT,
        "$id": schema_url(f"sections/{section}"),
        "title": f"Ziro {filename}",
        "description": f"Legacy split file for the '{section}' section of settings.yaml.",
        "$ref": f"{schema_url('agent-settings')}#/properties/{section}",
    }


def _open(name: str, title: str, description: str) -> JsonSchema:
    # Published before its model exists, so the URL is stable; later PRs tighten
    # it additively.
    return finalize_schema({"type": "object"}, name=name, title=title, description=description)


def build_schemas() -> dict[str, JsonSchema]:
    """Every core schema, keyed by its path under the version directory without
    ``.schema.json`` (``agent-settings``, ``sections/shell``, ...)."""
    agent_raw = apply_default_variant(
        AgentSettings.model_json_schema(mode="validation"),
        prop="type",
        value=_GUARDRAIL_DEFAULT_BACKEND,
    )
    out: dict[str, JsonSchema] = {
        "agent-settings": finalize_schema(
            agent_raw,
            name="agent-settings",
            title="Ziro agent settings",
            description="One agent's config: <layer>/agents/<id>/settings.yaml.",
        ),
        "layer-settings": finalize_schema(
            LayerSettings.model_json_schema(mode="validation"),
            name="layer-settings",
            title="Ziro layer settings",
            description="Host-level config shared by every agent in a layer: <layer>/settings.yaml.",
        ),
        "flavour": _open("flavour", "Ziro flavour", "A flavour manifest: flavours/<name>/flavour.yaml."),
        "registry": _open("registry", "Ziro agent registry", "The agent manifest: agents/registry.yaml."),
    }
    for filename, section in sorted(SECTION_MAP.items(), key=lambda kv: kv[1]):
        out[f"sections/{section}"] = _section_wrapper(section, filename)
    return out
```

- [ ] **Step 5: Run the tests to verify they pass**

Run: `uv run pytest tests/test_schemas_build.py -v`
Expected: all PASS. If a bundled `settings.yaml` fails, read the error path: fix the schema post-processing only when the runtime loader genuinely accepts that input (as with guardrail backends); if the bundled file uses a key no loader reads, report it instead of loosening the schema.

- [ ] **Step 6: Amend the spec to match**

In `docs/superpowers/specs/2026-10-01-config-json-schemas-design.md`, section 1 table, change the `sections/<section>.schema.json` row's root-model cell to:

```
wrapper: a single `$ref` to `../agent-settings.schema.json#/properties/<section>` (nullable, so an empty split file validates)
```

and change the sentence "Definitions live only in `agent-settings`." to:

```
Definitions live only in `agent-settings`. Until their models land, `flavour`, `registry` and `theme` publish as open `{"type": "object"}` placeholders, like the untyped sections.
```

- [ ] **Step 7: Type-check and commit**

Run: `uv run mypy .`
Expected: `Success: no issues found`.

```bash
git add packages/ziro-core/src/ziro/schemas tests/test_schemas_build.py docs/superpowers/specs/2026-10-01-config-json-schemas-design.md
git commit -m "feat(schemas): build agent, layer, flavour, registry and section schemas"
```

---

### Task 3: Theme placeholder and the `ziro schema` command

**Files:**
- Modify: `app/tui/theme.py` (append a function)
- Create: `app/cli/schema.py`
- Modify: `app/main.py` (subcommand router, after the `migrate-config` branch near line 807)
- Test: `tests/test_schema_cli.py`

**Interfaces:**
- Consumes: `build_schemas()` (Task 2); `finalize_schema`, `render_schema`, `SCHEMA_VERSION` (Task 1).
- Produces:
  - `app.tui.theme.theme_schema() -> dict[str, Any]`
  - `app.cli.schema.REPO_SCHEMA_DIR: Path` (`<repo>/apps/web/public/schemas`)
  - `app.cli.schema.rendered() -> dict[str, str]` (relative path like `v1/agent-settings.schema.json` to file text)
  - `app.cli.schema.write(root: Path) -> list[Path]`
  - `app.cli.schema.check(root: Path) -> list[str]` (empty means in sync)
  - `app.cli.schema.main(argv: list[str] | None = None) -> int`

- [ ] **Step 1: Write the failing tests**

Create `tests/test_schema_cli.py`:

```python
"""`ziro schema --write / --check / --out`."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

from app.cli import schema as schema_cli


def test_rendered_includes_theme_and_core() -> None:
    files = schema_cli.rendered()
    assert "v1/agent-settings.schema.json" in files
    assert "v1/theme.schema.json" in files
    assert "v1/sections/shell.schema.json" in files
    assert all(text.endswith("\n") and "\r" not in text for text in files.values())


def test_out_writes_tree(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert schema_cli.main(["--out", str(tmp_path)]) == 0
    assert (tmp_path / "v1" / "agent-settings.schema.json").is_file()
    assert (tmp_path / "v1" / "sections" / "shell.schema.json").is_file()
    assert "wrote" in capsys.readouterr().out


def test_check_clean_after_write(tmp_path: Path) -> None:
    schema_cli.write(tmp_path)
    assert schema_cli.check(tmp_path) == []


def test_check_reports_missing_changed_and_unexpected(tmp_path: Path) -> None:
    schema_cli.write(tmp_path)
    (tmp_path / "v1" / "registry.schema.json").unlink()
    (tmp_path / "v1" / "flavour.schema.json").write_text("{}\n", encoding="utf-8")
    (tmp_path / "v1" / "old.schema.json").write_text("{}\n", encoding="utf-8")
    problems = schema_cli.check(tmp_path)
    assert any("missing" in p and "registry" in p for p in problems)
    assert any("out of date" in p and "flavour" in p for p in problems)
    assert any("not generated" in p and "old" in p for p in problems)


def test_check_ignores_crlf(tmp_path: Path) -> None:
    schema_cli.write(tmp_path)
    p = tmp_path / "v1" / "registry.schema.json"
    p.write_bytes(p.read_bytes().replace(b"\n", b"\r\n"))
    assert schema_cli.check(tmp_path) == []


def test_check_exit_codes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(schema_cli, "REPO_SCHEMA_DIR", tmp_path / "public" / "schemas")
    (tmp_path / "public").mkdir()
    assert schema_cli.main(["--write"]) == 0
    assert schema_cli.main(["--check"]) == 0
    (tmp_path / "public" / "schemas" / "v1" / "registry.schema.json").write_text("{}\n", encoding="utf-8")
    assert schema_cli.main(["--check"]) == 1


def test_write_outside_checkout_fails_cleanly(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(schema_cli, "REPO_SCHEMA_DIR", tmp_path / "nope" / "schemas")
    assert schema_cli.main(["--write"]) == 2
    assert "--out" in capsys.readouterr().err
    assert not (tmp_path / "nope").exists()


def test_no_flag_prints_usage(capsys: pytest.CaptureFixture[str]) -> None:
    assert schema_cli.main([]) == 2
    assert "usage: ziro schema" in capsys.readouterr().out


def test_main_routes_subcommand(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from app import main as app_main

    monkeypatch.setattr(sys, "argv", ["ziro", "schema", "--out", str(tmp_path)])
    with pytest.raises(SystemExit) as exc:
        app_main.main()
    assert exc.value.code == 0
    assert (tmp_path / "v1" / "theme.schema.json").is_file()
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `uv run pytest tests/test_schema_cli.py -v`
Expected: FAIL at collection with `ImportError: cannot import name 'schema' from 'app.cli'`.

- [ ] **Step 3: Add the theme placeholder**

Append to `app/tui/theme.py`:

```python
def theme_schema() -> dict[str, Any]:
    """Published schema for ``tui/themes/*.yaml``. An open object until the
    palette model lands (config schemas spec, rollout PR 6)."""
    from ziro.schemas.finalize import finalize_schema

    return finalize_schema(
        {"type": "object"},
        name="theme",
        title="Ziro TUI theme",
        description="A TUI colour palette: tui/themes/<name>.yaml.",
    )
```

(`Any` is already imported in `app/tui/theme.py`; it is used at line 87.)

- [ ] **Step 4: Implement the command**

Create `app/cli/schema.py`:

```python
"""``ziro schema``: write or check the published config JSON Schemas.

``--write`` regenerates ``apps/web/public/schemas/`` in a source checkout,
``--check`` exits 1 when the committed files differ from the models, and
``--out DIR`` writes the same tree anywhere (air-gapped or SDK use).

Design: docs/superpowers/specs/2026-10-01-config-json-schemas-design.md
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

from ziro.schemas.finalize import SCHEMA_VERSION, render_schema

REPO_SCHEMA_DIR = Path(__file__).resolve().parents[2] / "apps" / "web" / "public" / "schemas"


def rendered() -> dict[str, str]:
    """Every schema's file text, keyed by its path under the schemas root."""
    from app.tui.theme import theme_schema
    from ziro.schemas.build import build_schemas

    schemas = build_schemas()
    schemas["theme"] = theme_schema()
    return {f"{SCHEMA_VERSION}/{name}.schema.json": render_schema(s) for name, s in sorted(schemas.items())}


def write(root: Path) -> list[Path]:
    """Write every schema under ``root``. Never deletes: within a version the
    published set only grows."""
    paths: list[Path] = []
    for rel, text in rendered().items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8", newline="\n")
        paths.append(path)
    return paths


def check(root: Path) -> list[str]:
    """Problems between the generated schemas and the files under ``root``;
    empty when in sync. Line endings are ignored (a Windows checkout may be CRLF)."""
    expected = rendered()
    problems: list[str] = []
    for rel, text in expected.items():
        path = root / rel
        if not path.is_file():
            problems.append(f"missing: {rel}")
        elif path.read_text(encoding="utf-8").replace("\r\n", "\n") != text:
            problems.append(f"out of date: {rel}")
    version_dir = root / SCHEMA_VERSION
    if version_dir.is_dir():
        for path in sorted(version_dir.rglob("*.json")):
            rel = path.relative_to(root).as_posix()
            if rel not in expected:
                problems.append(f"not generated (removed from the models?): {rel}")
    return problems


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        prog="ziro schema",
        description="Write or check the JSON Schemas for Ziro's YAML config.",
    )
    mode = ap.add_mutually_exclusive_group()
    mode.add_argument("--write", action="store_true", help="Regenerate apps/web/public/schemas/ (source checkout).")
    mode.add_argument("--check", action="store_true", help="Exit 1 if the committed schemas are out of date.")
    mode.add_argument("--out", metavar="DIR", help="Write the schemas under DIR instead.")
    args = ap.parse_args(argv)

    if args.out:
        paths = write(Path(args.out))
        print(f"wrote {len(paths)} schemas under {args.out}")
        return 0
    if not (args.write or args.check):
        ap.print_usage()
        return 2
    if not REPO_SCHEMA_DIR.parent.is_dir():
        print(
            f"ziro schema --write/--check need a source checkout ({REPO_SCHEMA_DIR.parent} not found). "
            "Use --out DIR to write the schemas elsewhere.",
            file=sys.stderr,
        )
        return 2
    if args.write:
        paths = write(REPO_SCHEMA_DIR)
        print(f"wrote {len(paths)} schemas under {REPO_SCHEMA_DIR}")
        return 0
    problems = check(REPO_SCHEMA_DIR)
    if problems:
        print("Config schemas are out of date:", *problems, "Run: ziro schema --write", sep="\n", file=sys.stderr)
        return 1
    print("Config schemas are up to date.")
    return 0
```

- [ ] **Step 5: Route the subcommand**

In `app/main.py`, directly after the `migrate-config` branch (the block ending `return migrate_main()`), insert:

```python
    if argv and argv[0] == "schema":
        # Write or check the published config JSON Schemas.
        from app.cli.schema import main as schema_main

        raise SystemExit(schema_main(argv[1:]))
```

- [ ] **Step 6: Run the tests to verify they pass**

Run: `uv run pytest tests/test_schema_cli.py -v`
Expected: all PASS.

- [ ] **Step 7: Type-check and commit**

Run: `uv run mypy .`
Expected: `Success: no issues found`.

```bash
git add app/tui/theme.py app/cli/schema.py app/main.py tests/test_schema_cli.py
git commit -m "feat(cli): ziro schema writes and checks the config JSON Schemas"
```

---

### Task 4: Publish the schemas and guard them with the drift test

**Files:**
- Modify: `.gitattributes`
- Generate: `apps/web/public/schemas/v1/**`
- Test: `tests/test_config_schemas.py`

**Interfaces:**
- Consumes: `app.cli.schema.check`, `REPO_SCHEMA_DIR`, `write` (Task 3).

- [ ] **Step 1: Write the failing drift test**

Create `tests/test_config_schemas.py`:

```python
"""The committed config schemas match the models (drift guard)."""
from __future__ import annotations

from app.cli import schema as schema_cli


def test_published_schemas_match_models() -> None:
    problems = schema_cli.check(schema_cli.REPO_SCHEMA_DIR)
    assert not problems, (
        "Config schemas in apps/web/public/schemas/ are out of date:\n"
        + "\n".join(problems)
        + "\nRun: ziro schema --write  (then commit the result)"
    )
```

- [ ] **Step 2: Run it to verify it fails**

Run: `uv run pytest tests/test_config_schemas.py -v`
Expected: FAIL listing `missing: v1/agent-settings.schema.json` and the other files.

- [ ] **Step 3: Pin LF for the published files**

Append to `.gitattributes`, after the `tests/__snapshots__/** -text` block:

```
# Published config schemas are generated with LF and compared by the drift test.
apps/web/public/schemas/** text eol=lf
```

- [ ] **Step 4: Generate the schemas**

Run: `uv run ziro schema --write`
Expected: `wrote 27 schemas under ...apps\web\public\schemas` (4 core + theme + 22 sections; the exact count is 5 plus the number of `SECTION_MAP` entries).

Run: `git status --short apps/web/public/schemas`
Expected: new files under `apps/web/public/schemas/v1/` and `v1/sections/` only.

- [ ] **Step 5: Run the drift test and the full schema suite**

Run: `uv run pytest tests/test_config_schemas.py tests/test_schema_cli.py tests/test_schemas_build.py tests/test_schemas_finalize.py -v`
Expected: all PASS.

Run: `uv run ziro schema --check`
Expected: `Config schemas are up to date.`, exit 0.

- [ ] **Step 6: Commit**

```bash
git add .gitattributes apps/web/public/schemas tests/test_config_schemas.py
git commit -m "feat(schemas): publish v1 config schemas with a drift test"
```

---

### Task 5: Serve the schemas from ziro-agent.com

**Files:**
- Modify: `apps/web/next.config.ts:16-29` (`headers()`)
- Modify: `apps/web/README.md` (new section after "It serves the install scripts"; layout tree; post-deploy checks)

- [ ] **Step 1: Add the headers entry**

In `apps/web/next.config.ts`, inside the array returned by `headers()`, after the install-scripts object, add:

```ts
      {
        // Config JSON Schemas for editors. yaml-language-server fetches them
        // directly; browser-based editors fetch cross-origin and need CORS.
        source: "/schemas/:path*",
        headers: [
          { key: "Content-Type", value: "application/schema+json; charset=utf-8" },
          { key: "Access-Control-Allow-Origin", value: "*" },
          { key: "Cache-Control", value: "public, max-age=300, must-revalidate" },
        ],
      },
```

- [ ] **Step 2: Type-check the web app**

Run: `pnpm --filter @ziro/web check`
Expected: exits 0 with no errors.

- [ ] **Step 3: Verify the headers locally**

Run: `pnpm --filter @ziro/web build`
Expected: build succeeds.

Start the server in the background: `pnpm --filter @ziro/web start` (port 3100), then run:

`curl -sI http://localhost:3100/schemas/v1/agent-settings.schema.json`
Expected: `HTTP/1.1 200`, `content-type: application/schema+json; charset=utf-8`, `access-control-allow-origin: *`, `cache-control: public, max-age=300, must-revalidate`.

`curl -s http://localhost:3100/schemas/v1/sections/shell.schema.json`
Expected: JSON whose `$ref` is `https://ziro-agent.com/schemas/v1/agent-settings.schema.json#/properties/shell`.

Stop the server.

- [ ] **Step 4: Document it in the web README**

In `apps/web/README.md`, insert after the "It serves the install scripts" section (before "## Analytics"):

````markdown
## It serves the config schemas

`public/schemas/` holds the JSON Schemas for Ziro's YAML config, served at
`https://ziro-agent.com/schemas/v1/`. Editors use them for completion, hover
docs and typo detection. Like the install scripts, these are the **only**
copies in the repository.

They are generated from the Pydantic models, never edited by hand. From the
repo root:

```bash
ziro schema --write   # regenerate after changing a config model
ziro schema --check   # exit 1 if the committed files are out of date
```

`tests/test_config_schemas.py` fails until the committed files match the
models, so a stale schema cannot merge. A Pydantic upgrade can change the
generated output too; regenerate and commit when it does.

Versioning: within `v1` only additive changes are allowed (new optional fields,
new sections, widened enums, description changes). Removing or renaming a key,
narrowing a type, or making a field required means a new `v2/` directory, and
`v1/` stays published unchanged, because older installs keep pointing at it.

`next.config.ts` serves them as `application/schema+json` with
`Access-Control-Allow-Origin: *`, since browser-based editors fetch schemas
cross-origin.
````

In the "## Layout" tree, change the `public/` line to:

```
└── public/                 # install scripts, config schemas, brand assets, served at /
```

and the `next.config.ts` line to:

```
├── next.config.ts          # /docs redirects + headers for the scripts and schemas
```

In "## Deploying to Vercel", add to the post-deploy `curl` block:

```bash
curl -sI https://ziro-agent.com/schemas/v1/agent-settings.schema.json | head -5   # 200, application/schema+json
```

- [ ] **Step 5: Commit**

```bash
git add apps/web/next.config.ts apps/web/README.md
git commit -m "feat(web): serve the config JSON Schemas with schema+json and CORS headers"
```

---

### Task 6: Editor mapping and project docs

**Files:**
- Modify: `.vscode/settings.json`
- Modify: `CONTRIBUTING.md` (near the `mypy .` / `pytest` command block, line ~90)
- Modify: `AGENTS.md` (after the "Consolidated config" bullet, line ~150)

- [ ] **Step 1: Map the schemas in VS Code**

In `.vscode/settings.json`, add before the closing `}` (add a comma after the previous last entry):

```jsonc

    // --- Config JSON Schemas (Red Hat YAML extension) ---
    // Point at the working-tree schemas so a field added in a branch is known
    // before it is deployed. Split-file schemas under sections/ $ref the
    // deployed agent-settings schema, so they resolve only once it is live.
    "yaml.schemas": {
        "./apps/web/public/schemas/v1/agent-settings.schema.json": [
            "packages/ziro-core/src/ziro/agents/*/settings.yaml",
            ".ziro/agents/*/settings.yaml"
        ],
        "./apps/web/public/schemas/v1/layer-settings.schema.json": [".ziro/settings.yaml"],
        "./apps/web/public/schemas/v1/flavour.schema.json": ["packages/ziro-core/src/ziro/flavours/*/flavour.yaml"],
        "./apps/web/public/schemas/v1/registry.schema.json": ["packages/ziro-core/src/ziro/agents/registry.yaml"],
        "./apps/web/public/schemas/v1/theme.schema.json": ["app/tui/themes/*.yaml"],
        "./apps/web/public/schemas/v1/sections/agents_md.schema.json": [".ziro/agents/*/agents_md_policy.yaml"]
    }
```

- [ ] **Step 2: Verify every mapped schema path exists**

Run:

```bash
uv run python - <<'EOF'
import re, pathlib
text = pathlib.Path(".vscode/settings.json").read_text(encoding="utf-8")
paths = re.findall(r'"(\./apps/web/public/schemas/[^"]+)"', text)
missing = [p for p in paths if not pathlib.Path(p).is_file()]
print(len(paths), "mapped;", "missing:", missing)
EOF
```

Expected: `6 mapped; missing: []`.

- [ ] **Step 3: Document for contributors**

In `CONTRIBUTING.md`, in the command block that lists `mypy .` and `pytest`, add a line after `pytest`:

```
ziro schema --write                        # regenerate config JSON Schemas after changing a config model
```

and directly after that code block add:

```markdown
Install the Red Hat YAML extension in VS Code to get completion and typo
checks in config files; `.vscode/settings.json` maps them to the schemas in
`apps/web/public/schemas/v1/`.
```

- [ ] **Step 4: Add the map entry and gotcha to AGENTS.md**

In `AGENTS.md`, insert a bullet after the "Consolidated config" bullet (the one ending `Design: docs/superpowers/specs/2026-07-31-config-consolidation-design.md`):

```markdown
- **Config JSON Schemas** (`ziro/schemas/`, `ziro schema`): generated from the config models into
  `apps/web/public/schemas/v1/` (the only copy, served at `ziro-agent.com/schemas/v1/`). After changing
  any config model run `ziro schema --write` and commit; `tests/test_config_schemas.py` fails on drift.
  `v1` is additive-only. Schema strictness (`additionalProperties: false`) is schema-side; runtime stays
  `extra="ignore"`. Design: `docs/superpowers/specs/2026-10-01-config-json-schemas-design.md`.
```

- [ ] **Step 5: Full verification**

Run: `uv run pytest -q`
Expected: the suite passes (snapshot tests self-skip on Windows).

Run: `uv run mypy .`
Expected: `Success: no issues found`.

Run: `uv run ziro schema --check`
Expected: `Config schemas are up to date.`

- [ ] **Step 6: Commit**

```bash
git add .vscode/settings.json CONTRIBUTING.md AGENTS.md
git commit -m "docs: map config schemas in VS Code and document the regenerate step"
```
