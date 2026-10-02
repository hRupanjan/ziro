# Config JSON Schemas, PR 3 (`meta`, `persona`, `RegistrySpec`) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** The `meta` and `persona` sections and `agents/registry.yaml` are read through Pydantic models, and their published schemas flag a misspelled key instead of accepting anything.

**Architecture:** `ziro/core/agent_models.py` holds `MetaConfig`, `PersonaConfig` and `RegistrySpec`, with `BeforeValidator` coercions that reproduce what the dict readers did. The loaders in `agent_profiles.py`, `config.py` and `ziro/profiles/` validate through `validate_lenient`, so a bad value falls back to its default with a `ziro.config` warning. `AgentSettings.meta` / `.persona` and the `registry` schema switch from open placeholders to the models, and the committed schemas are regenerated.

**Tech Stack:** Python 3.11, Pydantic 2.13, PyYAML, stdlib `logging`, pytest, jsonschema (test only).

**Spec:** `docs/superpowers/specs/2026-10-01-config-json-schemas-design.md` (this plan is rollout PR 3 of 6; sections 1 and 3 of the spec).

## Global Constraints

- Invariant: every config that loads today loads to the same values afterwards. The only intended differences are inputs that crashed or produced a wrong type before; they are listed under "Intentional differences" below and nowhere else.
- Coercion: where the dict code read a value through `bool(x)` or `x or None`, the field gets a `BeforeValidator` with the same coercion.
- New loaders never raise on bad content. Whole file malformed (not a mapping, YAML error) gives defaults; an invalid field falls back to its default. Warnings go only through `logging.getLogger("ziro.config")`, never stdout or stderr (loaders can run on the graph background thread).
- `load_retry_config` is NOT changed (the spec leaves loaders that already use a model alone). It still raises on an invalid `retry` value.
- Do not change the encoding any existing file is read with. `meta.yaml` and `registry.yaml` are opened with the locale default today and stay that way; `settings.yaml` stays UTF-8.
- Runtime models stay `extra="ignore"`. Only the published schema is closed.
- `v1` is additive-only. Typing a previously open section is allowed because every key a loader reads is in its model.
- After changing a config model run `uv run --no-sync ziro schema --write` and commit the result.
- ziro-core (`packages/ziro-core/src/ziro/`) never imports `app`.
- No em-dashes in user-facing text (Field descriptions are editor hover text; `tests/test_config_schemas.py` fails on one).
- Keep `uv run --no-sync mypy .` green. Use `uv run --no-sync` for every command; plain `uv sync` prunes the local venv. Run pytest serially or with `-n 4` at most, never `-n auto`.

### Intentional differences

| Input | Before | After |
|---|---|---|
| `name: 2024` (YAML int) | `profile.name == 2024`, crashes on `.casefold()` in `get_agent_profile` | `"2024"` |
| `name: null`, `name: ''`, `name: 0`, `name: false` | `None` / `''` / `0` / `False` (crash or blank name) | folder name |
| `description: null` | `None` | `""` |
| `meta.yaml` or `registry.yaml` that is a list or has a YAML syntax error | exception while enumerating agents (launch picker dies) | defaults plus a warning |
| `settings.yaml` with a YAML syntax error | exception while enumerating agents | agents enumerate (meta from other layers or defaults); loading any section still raises as today |
| `registry.yaml` `default: null` or a non-string | passed through, crashes later | `"default"` |
| `soul_prompt: null` | `None.strip()` crash | `""` |
| `fallback_messages: []` | `random.choice([])` crash | built-in fallback text |
| `fallback_messages: ""` | empty reply | built-in fallback text |

## Review Focus

1. **A `settings.yaml` with a YAML syntax error in one agent's folder.** Expected: the launch picker still lists every agent; nothing is printed. Pinned in Task 2 (`test_broken_settings_yaml_still_enumerates`).
2. **`reasoning_effort: off` written unquoted.** PyYAML reads it as `False`. Expected: unset (`None`), exactly as today, and the hover text tells the user to quote it. Pinned in Task 1 (`test_meta_coercions_match_dict_reads`).
3. **`enabled: "false"` (a quoted string).** Expected: still truthy, because `bool("false")` was the old read. Pinned in Task 1 (same test).
4. **A bad `meta.retry` value.** Expected: profile building logs nothing about `retry` (it does not own it), and `load_retry_config` raises as before. Pinned in Task 2 (`test_bad_retry_is_left_to_load_retry_config`).
5. **A project layer that overrides only `persona.intro`.** Expected: `system_prompt`, `soul_prompt` and `fallback_messages` still come from the bundled layer; the model must not blank them with defaults. Pinned in Task 3 (`test_partial_persona_override_inherits`).

---

## File structure

| Path | Responsibility |
|---|---|
| `packages/ziro-core/src/ziro/core/agent_models.py` (create) | `MetaConfig`, `PersonaConfig`, `RegistrySpec`, `parse_meta` |
| `packages/ziro-core/src/ziro/core/agent_profiles.py` (modify) | `_read_yaml`, `_meta_at`; `_profile_from_meta`, `_read_manifest`, `default_agent_id`, `AgentProfile.load_agent_config` use the models |
| `packages/ziro-core/src/ziro/core/config.py:154` (modify) | `load_agent_config` returns `PersonaConfig` |
| `packages/ziro-core/src/ziro/profiles/__init__.py` (modify) | `_FolderProfile` meta and persona, `from_profile` |
| `packages/ziro-core/src/ziro/profiles/spec_profile.py:77` (modify) | `SpecProfile.load_agent_config` returns `PersonaConfig` |
| `packages/ziro-core/src/ziro/graph/graph.py:107-125`, `graph/nodes.py:338-503` (modify) | Persona read by attribute |
| `packages/ziro-core/src/ziro/schemas/settings.py`, `schemas/build.py` (modify) | `meta`, `persona`, `registry` typed |
| `apps/web/public/schemas/v1/*.json` (regenerate) | Published schemas |
| `AGENTS.md` (modify) | One sentence on the typed sections |
| `tests/test_agent_models.py`, `tests/test_agent_meta_loader.py`, `tests/test_agent_persona_loader.py` (create) | New tests |
| `tests/test_config.py`, `tests/test_nodes.py`, `tests/test_spec_profile.py`, `tests/test_subagent_md.py`, `tests/test_profiles_loader.py`, `tests/test_schemas_build.py` (modify) | Follow the new return type and schema set |

`manage_agents._read_manifest` / `_read_meta` and `init._meta_dict` stay plain dicts on purpose: they read a file, change one key and write it back, and a model round-trip would drop unknown keys and write defaults into the file.

---

### Task 1: The models

**Files:**
- Create: `packages/ziro-core/src/ziro/core/agent_models.py`
- Test: `tests/test_agent_models.py`

**Interfaces:**
- Consumes: `ziro.schemas.lenient.validate_lenient(model, data, *, source) -> M`; `ziro.core.retry.RetryConfig`.
- Produces:
  - `MetaConfig(name: str | None = None, description: str = "", enabled: bool = True, model: str | None = None, provider: str | None = None, reasoning_effort: str | None = None, retry: RetryConfig | None = None)`
  - `PersonaConfig(intro: str = "", system_prompt: str = "", soul_prompt: str = "", fallback_messages: list[str] | str | None = None)`
  - `RegistrySpec(default: str = "default")`
  - `parse_meta(data: object, *, source: str) -> MetaConfig` (lenient; ignores the `retry` key)

- [ ] **Step 1: Write the failing test**

Create `tests/test_agent_models.py`:

```python
"""MetaConfig / PersonaConfig / RegistrySpec: coercions equal to the old dict reads."""
from __future__ import annotations

import logging

import pytest

from ziro.core.agent_models import MetaConfig, PersonaConfig, RegistrySpec, parse_meta
from ziro.schemas.lenient import validate_lenient


def _messages(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [r.getMessage() for r in caplog.records if r.name == "ziro.config"]


def _old_meta(meta: dict) -> dict:
    """The dict reads `_profile_from_meta` did before the model (minus `name`,
    whose folder-name default is applied by the caller)."""
    return {
        "enabled": bool(meta.get("enabled", True)),
        "model": meta.get("model") or None,
        "provider": meta.get("provider") or None,
        "reasoning_effort": meta.get("reasoning_effort") or None,
    }


@pytest.mark.parametrize(
    "meta",
    [
        {},
        {"enabled": False},
        {"enabled": "false"},  # a quoted string was always truthy
        {"enabled": 0},
        {"enabled": None},
        {"model": "", "provider": None},
        {"model": "${PLANNING_MODEL}", "provider": "openrouter"},
        {"reasoning_effort": False},  # unquoted `off` in YAML
        {"reasoning_effort": "high"},
        {"unknown_key": 1},
    ],
)
def test_meta_coercions_match_dict_reads(meta: dict, caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.WARNING, logger="ziro.config"):
        got = parse_meta(meta, source="settings.yaml[meta]")
    assert got.model_dump(include=set(_old_meta(meta))) == _old_meta(meta)
    assert _messages(caplog) == []


def test_meta_defaults() -> None:
    m = MetaConfig()
    assert (m.name, m.description, m.enabled, m.retry) == (None, "", True, None)


def test_meta_text_coercions() -> None:
    m = parse_meta({"name": 2024, "description": None}, source="s")
    assert (m.name, m.description) == ("2024", "")
    assert parse_meta({"name": None}, source="s").name is None


def test_meta_invalid_field_falls_back(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.WARNING, logger="ziro.config"):
        m = parse_meta({"name": ["a"], "model": "m"}, source="settings.yaml[meta]")
    assert (m.name, m.model) == (None, "m")
    assert _messages(caplog) == ["ignoring invalid settings.yaml[meta].name: Input should be a valid string"]


def test_parse_meta_non_mapping(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.WARNING, logger="ziro.config"):
        assert parse_meta(["x"], source="meta.yaml") == MetaConfig()
    assert len(_messages(caplog)) == 1


def test_parse_meta_leaves_retry_alone(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.WARNING, logger="ziro.config"):
        m = parse_meta({"name": "A", "retry": {"max_attempts": 0}}, source="s")
    assert m.retry is None and m.name == "A"
    assert _messages(caplog) == []


def test_meta_model_types_retry() -> None:
    # The field exists for the published schema.
    assert MetaConfig(retry={"max_attempts": 5}).retry.max_attempts == 5  # type: ignore[arg-type,union-attr]


def test_persona_coercions() -> None:
    p = validate_lenient(
        PersonaConfig, {"intro": None, "system_prompt": 5, "soul_prompt": "s"}, source="p"
    )
    assert (p.intro, p.system_prompt, p.soul_prompt, p.fallback_messages) == ("", "5", "s", None)


@pytest.mark.parametrize("value", [["a", "b"], "one", None])
def test_persona_fallback_shapes(value: object) -> None:
    assert PersonaConfig(fallback_messages=value).fallback_messages == value  # type: ignore[arg-type]


def test_persona_bad_fallback_item_dropped(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.WARNING, logger="ziro.config"):
        p = validate_lenient(PersonaConfig, {"fallback_messages": [1, "ok"]}, source="p")
    assert p.fallback_messages == ["ok"]
    assert len(_messages(caplog)) == 1


def test_registry() -> None:
    assert RegistrySpec().default == "default"
    assert validate_lenient(RegistrySpec, {"default": "coder"}, source="r").default == "coder"
    assert validate_lenient(RegistrySpec, {"default": None}, source="r").default == "default"
    assert validate_lenient(RegistrySpec, ["x"], source="r").default == "default"
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run --no-sync pytest tests/test_agent_models.py -q`
Expected: FAIL with `ModuleNotFoundError: No module named 'ziro.core.agent_models'`

(A draft of the Step 3 file may already be in the working tree, uncommitted, from before this plan was written. If so the tests pass here; diff the file against Step 3 and carry on.)

- [ ] **Step 3: Write the implementation**

Create `packages/ziro-core/src/ziro/core/agent_models.py`:

```python
"""Models for an agent's identity config: the ``meta`` and ``persona`` sections
of ``agents/<id>/settings.yaml`` (legacy ``meta.yaml`` / ``agent_config.yaml``)
and the ``agents/registry.yaml`` manifest.

These replaced plain-dict reads, so the coercions below reproduce what the dict
code did (``bool(x)``, ``x or None``, a null read as unset). Loaders validate
through ``validate_lenient``: an invalid value falls back to its default with a
``ziro.config`` warning instead of failing the load.

Design: docs/superpowers/specs/2026-10-01-config-json-schemas-design.md (section 3)
"""
from __future__ import annotations

from typing import Annotated

from pydantic import BaseModel, BeforeValidator, Field

from ziro.core.retry import RetryConfig
from ziro.schemas.lenient import validate_lenient


def _scalar_to_str(value: object) -> object:
    # YAML reads ``name: 2024`` as an int; the dict loaders used it as text.
    return str(value) if isinstance(value, (int, float)) else value


def _text(value: object) -> object:
    return "" if value is None else _scalar_to_str(value)


def _optional(value: object) -> object:
    # The dict loaders read these as ``value or None``.
    return _scalar_to_str(value) if value else None


_Text = Annotated[str, BeforeValidator(_text)]
_OptionalText = Annotated[str | None, BeforeValidator(_optional)]
# ``bool(x)``, not pydantic's parse: the string "false" has always been truthy.
_Truthy = Annotated[bool, BeforeValidator(bool)]


class MetaConfig(BaseModel):
    """An agent's ``meta`` section: identity, on/off switch and LLM selection."""

    name: _OptionalText = Field(
        None, description="Display name. Defaults to the agent's folder name."
    )
    description: _Text = Field("", description="One line shown in the agent picker.")
    enabled: _Truthy = Field(
        True, description="A disabled agent is hidden from the picker and cannot be selected."
    )
    model: _OptionalText = Field(
        None,
        description="Model id, or a tier token such as ${PLANNING_MODEL}. "
        "Unset uses the provider's default model from the environment.",
    )
    provider: _OptionalText = Field(
        None, description="LLM provider id. Unset uses ZIRO_LLM_PROVIDER, else openrouter."
    )
    reasoning_effort: _OptionalText = Field(
        None,
        description='high, medium, low or "off". Quote "off": bare off is YAML false and '
        "reads as unset. Unset uses the environment default.",
    )
    retry: RetryConfig | None = Field(
        None, description="Retry policy for this agent's provider calls."
    )


class PersonaConfig(BaseModel):
    """An agent's ``persona`` section: the prompt text that gives it a voice."""

    intro: _Text = Field("", description="Opening identity line of the system prompt.")
    system_prompt: _Text = Field(
        "", description="Instructions appended to the system prompt under 'Additional Instructions'."
    )
    soul_prompt: _Text = Field("", description="Short description of the agent's character.")
    fallback_messages: list[str] | str | None = Field(
        None,
        description="Reply used when the model returns nothing. One is picked at random from a list.",
    )


class RegistrySpec(BaseModel):
    """The ``agents/registry.yaml`` manifest."""

    default: str = Field(
        "default",
        description="Agent id used when none is named. If that agent is disabled, "
        "the first enabled agent is used.",
    )


def parse_meta(data: object, *, source: str) -> MetaConfig:
    """Lenient ``MetaConfig`` from a raw meta mapping. ``retry`` is left out: it is
    loaded by ``load_retry_config``, which raises on a bad value, so a warning
    here must not claim it was ignored."""
    if isinstance(data, dict):
        data = {k: v for k, v in data.items() if k != "retry"}
    return validate_lenient(MetaConfig, data, source=source)
```

- [ ] **Step 4: Run tests and mypy**

Run: `uv run --no-sync pytest tests/test_agent_models.py -q`
Expected: PASS

Run: `uv run --no-sync mypy packages/ziro-core/src/ziro/core/agent_models.py tests/test_agent_models.py`
Expected: `Success: no issues found`

- [ ] **Step 5: Commit**

```bash
git add packages/ziro-core/src/ziro/core/agent_models.py tests/test_agent_models.py
git commit -m "feat(config): MetaConfig, PersonaConfig and RegistrySpec models"
```

---

### Task 2: `meta` and `registry.yaml` loaders

**Files:**
- Modify: `packages/ziro-core/src/ziro/core/agent_profiles.py` (imports; `_read_manifest` to `_build_layered_profile`, currently lines 482-572)
- Modify: `packages/ziro-core/src/ziro/profiles/__init__.py:52-67` (`_FolderProfile.__init__`)
- Test: `tests/test_agent_meta_loader.py`

**Interfaces:**
- Consumes: `parse_meta`, `RegistrySpec` (Task 1); `validate_lenient`, and `logger` from `ziro.schemas.lenient`.
- Produces (all in `ziro.core.agent_profiles`):
  - `_read_yaml(path: Path, encoding: str | None = None) -> object` (parsed YAML, or `None` plus a warning when unreadable)
  - `_meta_at(agent_dir: Path) -> dict` (replaces `_merge_settings_meta`, which is deleted; it has no other caller)
  - `_read_manifest() -> RegistrySpec` (was `-> dict`)
  - `default_agent_id() -> str`, `_load_profile_dir(agent_dir) -> AgentProfile`, `_profile_from_meta(agent_id, meta: dict, config_dir) -> AgentProfile` keep their signatures.

- [ ] **Step 1: Write the characterization test and run it against the old loader**

Create `tests/test_agent_meta_loader.py` with only this first block:

```python
"""meta / registry.yaml loaders: same values as the dict readers, never raising."""
from __future__ import annotations

import logging
from pathlib import Path

import pytest
import yaml

from ziro.core import agent_profiles as ap

BUNDLED = sorted(p.parent for p in ap.AGENTS_DIR.glob("*/settings.yaml"))


def _messages(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [r.getMessage() for r in caplog.records if r.name == "ziro.config"]


def _old_fields(agent_id: str, meta: dict) -> tuple:
    """What `_profile_from_meta` produced from a raw meta dict before the model."""
    return (
        meta.get("name", agent_id),
        meta.get("description", ""),
        bool(meta.get("enabled", True)),
        meta.get("model") or None,
        meta.get("provider") or None,
        meta.get("reasoning_effort") or None,
    )


def _fields(p: ap.AgentProfile) -> tuple:
    return (p.name, p.description, p.enabled, p.model, p.provider, p.reasoning_effort)


@pytest.mark.parametrize("agent_dir", BUNDLED, ids=lambda d: d.name)
def test_bundled_meta_characterization(agent_dir: Path) -> None:
    raw = yaml.safe_load((agent_dir / "settings.yaml").read_text(encoding="utf-8"))["meta"]
    assert _fields(ap._load_profile_dir(agent_dir)) == _old_fields(agent_dir.name, raw)


@pytest.mark.parametrize(
    "meta",
    [
        {},
        {"name": "A", "description": "d", "enabled": False, "model": "m", "provider": "anthropic"},
        {"enabled": "false"},
        {"enabled": 0, "model": "", "reasoning_effort": False},
        {"reasoning_effort": "low", "unknown": 1},
    ],
)
def test_odd_but_valid_meta_characterization(tmp_path: Path, meta: dict) -> None:
    agent_dir = tmp_path / "odd"
    agent_dir.mkdir()
    (agent_dir / "meta.yaml").write_text(yaml.safe_dump(meta), encoding="utf-8")
    assert _fields(ap._load_profile_dir(agent_dir)) == _old_fields("odd", meta)


def test_settings_meta_wins_over_meta_yaml(tmp_path: Path) -> None:
    agent_dir = tmp_path / "a"
    agent_dir.mkdir()
    (agent_dir / "meta.yaml").write_text("name: Old\nmodel: m1\n", encoding="utf-8")
    (agent_dir / "settings.yaml").write_text("meta:\n  name: New\n", encoding="utf-8")
    p = ap._load_profile_dir(agent_dir)
    assert (p.name, p.model) == ("New", "m1")


def test_bundled_registry_characterization() -> None:
    raw = yaml.safe_load((ap.AGENTS_DIR / "registry.yaml").read_text(encoding="utf-8"))
    assert raw["default"] == "default"
```

Run: `uv run --no-sync pytest tests/test_agent_meta_loader.py -q`
Expected: PASS (this is the "before" run; the loader is still the dict code).

- [ ] **Step 2: Add the failing tests for the new behaviour**

Append to `tests/test_agent_meta_loader.py`:

```python
def _layer(monkeypatch: pytest.MonkeyPatch, layer: Path) -> None:
    monkeypatch.setattr(ap, "resolve_config_layers", lambda: [layer])


def test_text_coercions(tmp_path: Path) -> None:
    agent_dir = tmp_path / "a"
    agent_dir.mkdir()
    (agent_dir / "meta.yaml").write_text("name: 2024\ndescription:\n", encoding="utf-8")
    p = ap._load_profile_dir(agent_dir)
    assert (p.name, p.description) == ("2024", "")
    (agent_dir / "meta.yaml").write_text("name:\n", encoding="utf-8")
    assert ap._load_profile_dir(agent_dir).name == "a"


@pytest.mark.parametrize("body", ["- a\n- b\n", "name: [unclosed\n"], ids=["list", "yaml-error"])
def test_malformed_meta_yaml_gives_defaults(
    tmp_path: Path, body: str, caplog: pytest.LogCaptureFixture
) -> None:
    agent_dir = tmp_path / "a"
    agent_dir.mkdir()
    (agent_dir / "meta.yaml").write_text(body, encoding="utf-8")
    with caplog.at_level(logging.WARNING, logger="ziro.config"):
        p = ap._load_profile_dir(agent_dir)
    assert _fields(p) == ("a", "", True, None, None, None)


def test_invalid_field_falls_back_with_warning(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    agent_dir = tmp_path / "a"
    agent_dir.mkdir()
    (agent_dir / "settings.yaml").write_text("meta:\n  name: [x]\n  model: m\n", encoding="utf-8")
    with caplog.at_level(logging.WARNING, logger="ziro.config"):
        p = ap._load_profile_dir(agent_dir)
    assert (p.name, p.model) == ("a", "m")
    assert any("settings.yaml[meta].name" in m for m in _messages(caplog))


def test_broken_settings_yaml_still_enumerates(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
    caplog: pytest.LogCaptureFixture,
) -> None:
    (tmp_path / "agents" / "good").mkdir(parents=True)
    (tmp_path / "agents" / "good" / "settings.yaml").write_text("meta:\n  name: Good\n", encoding="utf-8")
    (tmp_path / "agents" / "bad").mkdir()
    (tmp_path / "agents" / "bad" / "settings.yaml").write_text("meta: [unclosed\n", encoding="utf-8")
    _layer(monkeypatch, tmp_path)
    with caplog.at_level(logging.WARNING, logger="ziro.config"):
        names = {p.agent_id: p.name for p in ap.all_agent_profiles()}
    assert names == {"good": "Good", "bad": "bad"}
    assert len(_messages(caplog)) == 1
    out = capsys.readouterr()
    assert (out.out, out.err) == ("", "")


def test_layered_meta_higher_layer_overrides(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    low, high = tmp_path / "low", tmp_path / "high"
    for layer, body in ((low, "meta:\n  name: Low\n  model: m1\n"), (high, "meta:\n  name: High\n")):
        (layer / "agents" / "a").mkdir(parents=True)
        (layer / "agents" / "a" / "settings.yaml").write_text(body, encoding="utf-8")
    monkeypatch.setattr(ap, "resolve_config_layers", lambda: [high, low])
    p = ap._build_layered_profile("a")
    assert (p.name, p.model, p.config_dir) == ("High", "m1", high / "agents" / "a")


def test_bad_retry_is_left_to_load_retry_config(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    from pydantic import ValidationError

    agent_dir = tmp_path / "a"
    agent_dir.mkdir()
    (agent_dir / "settings.yaml").write_text(
        "meta:\n  name: A\n  retry:\n    max_attempts: 0\n", encoding="utf-8"
    )
    with caplog.at_level(logging.WARNING, logger="ziro.config"):
        p = ap._load_profile_dir(agent_dir)
    assert p.name == "A" and _messages(caplog) == []
    with pytest.raises(ValidationError):
        p.load_retry_config()


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        ("default: coder\n", "coder"),
        ("", "default"),
        ("default:\n", "default"),
        ("default: 7\n", "default"),
        ("- a\n", "default"),
        ("default: [unclosed\n", "default"),
        ("default: coder\nextra: 1\n", "coder"),
    ],
)
def test_registry_loader(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, body: str, expected: str
) -> None:
    (tmp_path / "agents").mkdir()
    (tmp_path / "agents" / "registry.yaml").write_text(body, encoding="utf-8")
    _layer(monkeypatch, tmp_path)
    assert ap.default_agent_id() == expected


def test_registry_missing_everywhere(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _layer(monkeypatch, tmp_path)
    assert ap.default_agent_id() == "default"


def test_folder_profile_meta(tmp_path: Path) -> None:
    from ziro.profiles import _FolderProfile

    folder = tmp_path / "mine"
    folder.mkdir()
    (folder / "meta.yaml").write_text("name: 7\nenabled: 0\nmodel: ''\n", encoding="utf-8")
    p = _FolderProfile(folder)
    assert (p.name, p.description, p.enabled, p.model, p.provider) == ("7", "", False, None, None)
    (folder / "meta.yaml").write_text("- a\n", encoding="utf-8")
    assert _FolderProfile(folder).name == "mine"
```

Run: `uv run --no-sync pytest tests/test_agent_meta_loader.py -q`
Expected: the Step 1 tests PASS; the new ones FAIL (`2024 != '2024'`, `yaml.scanner.ScannerError`, `AttributeError: 'list' object has no attribute ...`).

- [ ] **Step 3: Switch the loaders in `agent_profiles.py`**

Add these imports after the `ziro.core.paths` import block (around line 61). The logger is reused from `lenient`, so no `import logging` is needed:

```python
from ziro.core.agent_models import RegistrySpec, parse_meta
from ziro.schemas.lenient import logger as _config_log
from ziro.schemas.lenient import validate_lenient
```

Replace `_read_manifest` and `default_agent_id` (lines 482-494):

```python
def _read_yaml(path: Path, encoding: str | None = None) -> object:
    """Parsed YAML, or ``None`` with a ``ziro.config`` warning when the file
    cannot be read or parsed. ``encoding=None`` keeps the locale default that
    ``meta.yaml`` and ``registry.yaml`` have always been read with."""
    try:
        return yaml.safe_load(path.read_text(encoding=encoding))
    except (OSError, ValueError, yaml.YAMLError) as exc:  # ValueError: a decode error
        _config_log.warning("ignoring %s: %s", path, exc)
        return None


def _read_manifest() -> RegistrySpec:
    """The default-agent manifest, resolved most-specific-first across layers so a
    project (or user) can pick its own default agent. A malformed file reads as
    the defaults, like a missing one."""
    for layer in resolve_config_layers():
        mp = _agents_root(layer) / "registry.yaml"
        if mp.exists():
            return validate_lenient(RegistrySpec, _read_yaml(mp), source="registry.yaml")
    return RegistrySpec()


def default_agent_id() -> str:
    return _read_manifest().default
```

Replace `_load_profile_dir`, `_merge_settings_meta` and `_profile_from_meta` (lines 511-545):

```python
def _load_profile_dir(agent_dir: Path) -> AgentProfile:
    """Build a profile from a single agent dir (no layering) — used directly by
    tests and internally by the layered builder for the single-layer case."""
    return _profile_from_meta(agent_dir.name, _meta_at(agent_dir), config_dir=agent_dir)


def _meta_at(agent_dir: Path) -> dict:
    """One agent dir's raw meta: ``meta.yaml`` overlaid by the ``settings.yaml``
    ``meta:`` section (settings.yaml is the consolidated source, so it wins). A
    file that is unreadable or not a mapping contributes nothing."""
    meta: dict = {}
    mp = agent_dir / "meta.yaml"
    if mp.exists():
        loaded = _read_yaml(mp)
        if isinstance(loaded, dict):
            meta.update(loaded)
    sp = agent_dir / "settings.yaml"
    if sp.exists():
        doc = _read_yaml(sp, encoding="utf-8")
        if isinstance(doc, dict) and isinstance(doc.get("meta"), dict):
            meta.update(doc["meta"])
    return meta


def _profile_from_meta(agent_id: str, meta: dict, config_dir: Path) -> AgentProfile:
    m = parse_meta(meta, source=f"agents/{agent_id}/settings.yaml[meta]")
    return AgentProfile(
        agent_id=agent_id,
        name=m.name or agent_id,
        description=m.description,
        config_dir=config_dir,
        enabled=m.enabled,
        model=m.model,
        provider=m.provider,
        reasoning_effort=m.reasoning_effort,
    )
```

In `_build_layered_profile`, replace the merge loop (lines 565-571) with:

```python
    meta: dict = {}
    for d in reversed(dirs):  # lowest layer first; higher layers override
        meta.update(_meta_at(d))
```

- [ ] **Step 4: Switch `_FolderProfile.__init__` in `profiles/__init__.py`**

Replace the meta block (from `meta: dict = {}` through `self.reasoning_effort = ...`):

```python
        from ziro.core.agent_models import parse_meta

        raw: object = None
        meta_path = folder / "meta.yaml"
        if meta_path.exists():
            with meta_path.open() as f:
                raw = yaml.safe_load(f)
        meta = parse_meta(raw, source=str(meta_path))
        self.agent_id = folder.name
        self.name = meta.name or folder.name
        self.description = meta.description
        self.enabled = meta.enabled
        self.model = meta.model
        self.provider = meta.provider
        self.reasoning_effort = meta.reasoning_effort
```

- [ ] **Step 5: Run tests and mypy**

Run: `uv run --no-sync pytest tests/test_agent_meta_loader.py tests/test_agent_profiles.py tests/test_agent_profile_provider.py tests/test_thinking.py tests/test_init.py tests/test_launch_sync.py tests/test_profiles_loader.py tests/test_settings_dual_read.py tests/test_config_layers.py tests/test_retry.py -q`
Expected: PASS

Run: `uv run --no-sync mypy .`
Expected: `Success: no issues found`

- [ ] **Step 6: Commit**

```bash
git add packages/ziro-core/src/ziro/core/agent_profiles.py packages/ziro-core/src/ziro/profiles/__init__.py tests/test_agent_meta_loader.py
git commit -m "feat(config): read agent meta and registry.yaml through their models"
```

---

### Task 3: `persona` loader

**Files:**
- Modify: `packages/ziro-core/src/ziro/core/config.py:9-10, 154-155`
- Modify: `packages/ziro-core/src/ziro/core/agent_profiles.py:275-293` (`AgentProfile.load_agent_config`)
- Modify: `packages/ziro-core/src/ziro/profiles/__init__.py:72-75, 166-175`
- Modify: `packages/ziro-core/src/ziro/profiles/spec_profile.py:77-88`
- Modify: `packages/ziro-core/src/ziro/graph/graph.py:113-125`, `packages/ziro-core/src/ziro/graph/nodes.py:341-344, 392, 496-499`
- Modify: `tests/test_config.py:8-38`, `tests/test_nodes.py:33-34`, `tests/test_spec_profile.py:50-57`, `tests/test_subagent_md.py:128-130, 170`, `tests/test_profiles_loader.py:36-44`
- Test: `tests/test_agent_persona_loader.py`

**Interfaces:**
- Consumes: `PersonaConfig` (Task 1); `_config_log`, `validate_lenient` imports added to `agent_profiles.py` in Task 2.
- Produces: `load_agent_config()` returns `PersonaConfig` on all four providers: `ziro.core.config.load_agent_config(path=None, *, data=None)`, `AgentProfile.load_agent_config()`, `_FolderProfile.load_agent_config()`, `SpecProfile.load_agent_config()`. Callers read `.intro`, `.system_prompt`, `.soul_prompt` (always `str`, `""` when unset) and `.fallback_messages` (`None` when unset).

- [ ] **Step 1: Write the characterization test and run it against the old loader**

Create `tests/test_agent_persona_loader.py` with only this first block. `_get` reads a dict or a model, so the same test runs before and after the switch:

```python
"""persona loader: same effective values as the dict reader, never raising."""
from __future__ import annotations

import logging
from pathlib import Path

import pytest

from ziro.core import agent_profiles as ap

KEYS = ("intro", "system_prompt", "soul_prompt", "fallback_messages")
BUNDLED = sorted(p.parent.name for p in ap.AGENTS_DIR.glob("*/settings.yaml"))


def _get(cfg: object, key: str) -> object:
    value = cfg.get(key) if isinstance(cfg, dict) else getattr(cfg, key)
    return value or None  # every consumer treats "", [] and unset alike


@pytest.mark.parametrize("agent_id", BUNDLED)
def test_bundled_persona_characterization(agent_id: str) -> None:
    profile = ap._load_profile_dir(ap.AGENTS_DIR / agent_id)
    raw = profile._section("persona") or {}
    cfg = profile.load_agent_config()
    assert {k: _get(cfg, k) for k in KEYS} == {k: raw.get(k) or None for k in KEYS}


def test_subagent_md_persona_characterization() -> None:
    cfg = ap.get_subagent_profile("scout").load_agent_config()
    assert _get(cfg, "system_prompt")
    assert _get(cfg, "intro") is None
```

Run: `uv run --no-sync pytest tests/test_agent_persona_loader.py -q`
Expected: PASS (the "before" run).

- [ ] **Step 2: Add the failing tests for the new behaviour**

Append to `tests/test_agent_persona_loader.py`:

```python
from ziro.core.agent_models import PersonaConfig  # noqa: E402


def _messages(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [r.getMessage() for r in caplog.records if r.name == "ziro.config"]


def _profile(agent_dir: Path) -> ap.AgentProfile:
    return ap.AgentProfile(agent_id=agent_dir.name, name="n", description="", config_dir=agent_dir)


def test_returns_model_with_defaults(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ap, "resolve_config_layers", lambda: [])
    assert _profile(tmp_path).load_agent_config() == PersonaConfig()


def test_partial_persona_override_inherits(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    low, high = tmp_path / "low" / "agents" / "a", tmp_path / "high" / "agents" / "a"
    low.mkdir(parents=True)
    high.mkdir(parents=True)
    (low / "settings.yaml").write_text(
        "persona:\n  intro: LOW\n  system_prompt: SYS\n  fallback_messages: [fb]\n", encoding="utf-8"
    )
    (high / "settings.yaml").write_text("persona:\n  intro: HIGH\n", encoding="utf-8")
    monkeypatch.setattr(ap, "resolve_config_layers", lambda: [tmp_path / "high", tmp_path / "low"])
    cfg = _profile(high).load_agent_config()
    assert (cfg.intro, cfg.system_prompt, cfg.fallback_messages) == ("HIGH", "SYS", ["fb"])


def test_legacy_agent_config_yaml(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ap, "resolve_config_layers", lambda: [])
    (tmp_path / "agent_config.yaml").write_text("system_prompt: FROM_SPLIT\nsoul_prompt:\n", encoding="utf-8")
    cfg = _profile(tmp_path).load_agent_config()
    assert (cfg.system_prompt, cfg.soul_prompt) == ("FROM_SPLIT", "")


def test_invalid_field_falls_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr(ap, "resolve_config_layers", lambda: [])
    (tmp_path / "settings.yaml").write_text(
        "persona:\n  intro: {a: 1}\n  system_prompt: KEEP\n", encoding="utf-8"
    )
    with caplog.at_level(logging.WARNING, logger="ziro.config"):
        cfg = _profile(tmp_path).load_agent_config()
    assert (cfg.intro, cfg.system_prompt) == ("", "KEEP")
    assert any("settings.yaml[persona].intro" in m for m in _messages(caplog))


def test_yaml_error_gives_defaults(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr(ap, "resolve_config_layers", lambda: [])
    (tmp_path / "agent_config.yaml").write_text("system_prompt: [unclosed\n", encoding="utf-8")
    with caplog.at_level(logging.WARNING, logger="ziro.config"):
        assert _profile(tmp_path).load_agent_config() == PersonaConfig()
    assert len(_messages(caplog)) == 1


def test_config_loader_path_and_yaml_error(tmp_path: Path) -> None:
    from ziro.core.config import load_agent_config

    good = tmp_path / "agent_config.yaml"
    good.write_text("intro: I\n", encoding="utf-8")
    assert load_agent_config(good).intro == "I"
    assert load_agent_config(tmp_path / "missing.yaml") == PersonaConfig()
    good.write_text("intro: [unclosed\n", encoding="utf-8")
    assert load_agent_config(good) == PersonaConfig()
    good.write_text("- a\n", encoding="utf-8")
    assert load_agent_config(good) == PersonaConfig()


def test_spec_profile_persona() -> None:
    from ziro.profiles.spec_profile import SpecProfile
    from ziro.spec import AgentSpec

    assert SpecProfile(AgentSpec()).load_agent_config() == PersonaConfig()
```

Run: `uv run --no-sync pytest tests/test_agent_persona_loader.py -q`
Expected: the Step 1 tests PASS; the new ones FAIL (`{} != PersonaConfig(...)`, `AttributeError: 'dict' object has no attribute 'intro'`, `yaml.scanner.ScannerError`).

- [ ] **Step 3: `config.load_agent_config`**

In `packages/ziro-core/src/ziro/core/config.py`, add to the existing `if TYPE_CHECKING:` block (line 9):

```python
    from ziro.core.agent_models import PersonaConfig
```

Replace `load_agent_config` (lines 154-155):

```python
def load_agent_config(
    path: str | Path | None = None, *, data: dict | None = None
) -> "PersonaConfig":
    """Persona (``agent_config.yaml`` or a ``settings.yaml`` ``persona`` section).
    Never raises on content: a missing or malformed file gives the defaults and
    an invalid field falls back to its default, with a ``ziro.config`` warning."""
    from ziro.core.agent_models import PersonaConfig
    from ziro.schemas.lenient import logger, validate_lenient

    raw: object
    try:
        raw = _load_yaml_or_data(path, "agent_config.yaml", data)
    except yaml.YAMLError as exc:
        logger.warning("ignoring %s: %s", path or "agent_config.yaml", exc)
        raw = None
    return validate_lenient(PersonaConfig, raw, source="settings.yaml[persona]")
```

- [ ] **Step 4: `AgentProfile.load_agent_config`**

In `packages/ziro-core/src/ziro/core/agent_profiles.py`, extend the Task 2 import to `from ziro.core.agent_models import PersonaConfig, RegistrySpec, parse_meta`, and replace the method (lines 275-293):

```python
    def load_agent_config(self) -> PersonaConfig:
        """Persona. A single-file ``*.agent.md`` (subagent format) takes
        precedence: its Markdown body becomes ``system_prompt`` and its frontmatter
        ``soul`` becomes ``soul_prompt``. Otherwise the ``persona`` section (or the
        split ``agent_config.yaml``). Never raises on content."""
        if self.agent_md_path is not None:
            from ziro.core.agent_md import parse_agent_md

            frontmatter, body = parse_agent_md(self.agent_md_path)
            soul = frontmatter.get("soul")
            return validate_lenient(
                PersonaConfig,
                {
                    "system_prompt": body,
                    "soul_prompt": str(soul) if soul else "",
                    "fallback_messages": frontmatter.get("fallback_messages") or None,
                },
                source=self.agent_md_path.name,
            )
        from ziro.core.config import load_agent_config

        try:
            return self._cfg("persona", "agent_config.yaml", load_agent_config)
        except yaml.YAMLError as exc:
            _config_log.warning("ignoring persona of agent %s: %s", self.agent_id, exc)
            return PersonaConfig()
```

- [ ] **Step 5: `_FolderProfile`, `from_profile`, `SpecProfile`**

`packages/ziro-core/src/ziro/profiles/__init__.py`, `_FolderProfile.load_agent_config` (line 72): change the return annotation to `"PersonaConfig"` and add `from ziro.core.agent_models import PersonaConfig` to that file's `if TYPE_CHECKING:` block. The body is unchanged.

Same file, in `from_profile` (lines 172-175):

```python
        system_prompt=cfg.system_prompt or None,
        soul_prompt=cfg.soul_prompt or None,
        intro=cfg.intro or None,
        fallback_messages=tuple(cfg.fallback_messages or []),
```

`packages/ziro-core/src/ziro/profiles/spec_profile.py`, replace `load_agent_config` (lines 77-88) and add `from ziro.core.agent_models import PersonaConfig` to the module imports:

```python
    def load_agent_config(self) -> PersonaConfig:
        s = self.spec
        return PersonaConfig(
            system_prompt=s.system_prompt or "",
            soul_prompt=s.soul_prompt or "",
            intro=s.intro or "",
            fallback_messages=list(s.fallback_messages) or None,
        )
```

- [ ] **Step 6: Consumers in `graph.py` and `nodes.py`**

`packages/ziro-core/src/ziro/graph/graph.py`:

```python
            intro=(agent_cfg.intro or DEFAULT_INTRO).strip(),
```
```python
            soul_prompt=agent_cfg.soul_prompt.strip(),
```
```python
        custom = agent_cfg.system_prompt
```

`packages/ziro-core/src/ziro/graph/nodes.py`:

```python
        soul = compose_soul(
            agent_cfg.soul_prompt, active_flavour(), bool(cfg.get("flavour"))
        )
        intro = (agent_cfg.intro or DEFAULT_INTRO).strip()
```
```python
        custom = agent_cfg.system_prompt
```
```python
            fallback_messages = agent_cfg.fallback_messages or [
                "I encountered an error processing your request. Please try again."
            ]
```

Leave the `isinstance(fallback_messages, list)` branch below it as is.

- [ ] **Step 7: Update the existing tests to the model**

`tests/test_config.py`, the three `load_agent_config` tests: assert `result.system_prompt == "You are a pirate. Respond only in pirate speak."`; `result == PersonaConfig()` (import `from ziro.core.agent_models import PersonaConfig` inside the test, after the `importlib.reload`); `result.system_prompt == ""`.

`tests/test_nodes.py:33-34`:

```python
    if agent_config is not None:
        from ziro.core.agent_models import PersonaConfig

        persona = PersonaConfig(**agent_config)
        profile.load_agent_config = lambda: persona  # type: ignore[method-assign]
```

`tests/test_spec_profile.py:53-57`:

```python
    cfg = p.load_agent_config()
    assert (cfg.system_prompt, cfg.soul_prompt, cfg.intro, cfg.fallback_messages) == (
        "SP", "SOUL", "INTRO", ["fb1"],
    )
    empty = _sp(AgentSpec()).load_agent_config()
    assert (empty.system_prompt, empty.fallback_messages) == ("", None)
```

`tests/test_subagent_md.py:129-130` and `:170`: `cfg.system_prompt == "Persona body."`, `cfg.soul_prompt.strip() == "soul text"`, `p.load_agent_config().system_prompt.startswith("You are Probe")`.

`tests/test_profiles_loader.py:38-44`:

```python
    for key in ("system_prompt", "soul_prompt", "intro"):
        assert getattr(spec_cfg, key) == getattr(real_cfg, key), key
    assert list(spec_cfg.fallback_messages or []) == list(real_cfg.fallback_messages or [])
```

- [ ] **Step 8: Add the empty-fallback test to `tests/test_nodes.py`**

Add after `test_agent_node_falls_back_after_last_returned_error` (it already drives the empty-reply path):

```python
@pytest.mark.parametrize(
    ("configured", "expected"),
    [
        ([], "I encountered an error processing your request. Please try again."),
        ("", "I encountered an error processing your request. Please try again."),
        ("just one", "just one"),
        (["only"], "only"),
    ],
)
def test_agent_node_fallback_message_shapes(monkeypatch, tmp_path, configured, expected):
    from langchain_core.messages import AIMessage

    monkeypatch.chdir(tmp_path)
    import ziro.graph.nodes as nodes_mod

    monkeypatch.setattr(nodes_mod.time, "sleep", lambda s: None)
    node, fake_llm = _make_node(
        nodes_mod, tmp_path, agent_config={"fallback_messages": configured}
    )
    fake_llm.invoke.return_value = AIMessage(
        content="", response_metadata={"finish_reason": "error"}
    )
    out = node({"messages": [HumanMessage(content="hello")], "active_tools": []}, _make_config())

    assert out["messages"][-1].content == expected
```

Add `import pytest` to the file's imports if it is not there.

- [ ] **Step 9: Run tests and mypy**

Run: `uv run --no-sync pytest tests/test_agent_persona_loader.py tests/test_config.py tests/test_nodes.py tests/test_spec_profile.py tests/test_subagent_md.py tests/test_profiles_loader.py tests/test_flavour_persona.py tests/test_subagents.py tests/test_graph_router.py -q`
Expected: PASS

Run: `uv run --no-sync mypy .`
Expected: `Success: no issues found`

- [ ] **Step 10: Commit**

```bash
git add packages/ziro-core/src/ziro tests
git commit -m "feat(config): load the agent persona through PersonaConfig"
```

---

### Task 4: Publish the typed schemas

**Files:**
- Modify: `packages/ziro-core/src/ziro/schemas/settings.py`
- Modify: `packages/ziro-core/src/ziro/schemas/build.py:55-56`
- Modify: `tests/test_schemas_build.py`
- Regenerate: `apps/web/public/schemas/v1/agent-settings.schema.json`, `registry.schema.json`
- Modify: `AGENTS.md` (the "Config JSON Schemas" bullet)

**Interfaces:**
- Consumes: `MetaConfig`, `PersonaConfig`, `RegistrySpec` (Task 1).
- Produces: `AgentSettings.meta: MetaConfig | None`, `AgentSettings.persona: PersonaConfig | None`; `build_schemas()["registry"]` built from `RegistrySpec`.

- [ ] **Step 1: Write the failing tests**

In `tests/test_schemas_build.py`:

Change `PLACEHOLDER_SECTIONS = ["meta", "persona", "tools", "mcp", "plugins"]` to `["tools", "mcp", "plugins"]`.

Replace `test_placeholder_files_are_open` with:

```python
def test_placeholder_files_are_open(schemas: dict[str, dict]) -> None:
    assert _validator(schemas, "flavour").is_valid({"anything": 1})


def test_meta_typed(schemas: dict[str, dict]) -> None:
    v = _validator(schemas, "agent-settings")
    assert v.is_valid({"meta": {"name": "A", "enabled": True, "model": None, "retry": {"max_attempts": 2}}})
    assert not v.is_valid({"meta": {"nmae": "A"}})
    assert not v.is_valid({"meta": {"enabled": "yes"}})
    assert not v.is_valid({"meta": {"retry": {"max_atempts": 2}}})


def test_persona_typed(schemas: dict[str, dict]) -> None:
    v = _validator(schemas, "agent-settings")
    assert v.is_valid({"persona": {"intro": "i", "fallback_messages": ["a"]}})
    assert v.is_valid({"persona": {"fallback_messages": "one"}})
    assert not v.is_valid({"persona": {"sytem_prompt": "x"}})
    assert not v.is_valid({"persona": {"fallback_messages": [1]}})


def test_meta_and_persona_wrappers(schemas: dict[str, dict]) -> None:
    assert _validator(schemas, "sections/meta").is_valid({"name": "A"})
    assert not _validator(schemas, "sections/meta").is_valid({"nmae": "A"})
    assert not _validator(schemas, "sections/persona").is_valid({"sytem_prompt": "x"})


def test_registry_typed(schemas: dict[str, dict]) -> None:
    v = _validator(schemas, "registry")
    assert v.is_valid({"default": "coder"})
    assert v.is_valid({})
    assert not v.is_valid({"defualt": "coder"})
    assert not v.is_valid({"default": 7})


def test_bundled_registry_validates(schemas: dict[str, dict]) -> None:
    doc = yaml.safe_load((ZIRO / "agents" / "registry.yaml").read_text(encoding="utf-8"))
    assert list(_validator(schemas, "registry").iter_errors(doc)) == []


def test_init_meta_validates(schemas: dict[str, dict]) -> None:
    # `ziro init` writes `model: null`; a scaffolded file must not be flagged.
    from app.cli.init import _meta_dict

    assert _validator(schemas, "sections/meta").is_valid(_meta_dict("my-agent"))
```

Run: `uv run --no-sync pytest tests/test_schemas_build.py -q`
Expected: the six new tests FAIL (typos accepted by the open placeholders).

- [ ] **Step 2: Type the sections**

`packages/ziro-core/src/ziro/schemas/settings.py`: add `from ziro.core.agent_models import MetaConfig, PersonaConfig` (alphabetical, after `ziro.compaction.models`), change the two fields:

```python
    meta: MetaConfig | None = None
    persona: PersonaConfig | None = None
```

and in the module docstring change `(spec rollout PRs 3 to 6)` to `(spec rollout PRs 4 to 6)`.

`packages/ziro-core/src/ziro/schemas/build.py`: add `from ziro.core.agent_models import RegistrySpec` and replace the `"registry"` entry:

```python
        "registry": finalize_schema(
            RegistrySpec.model_json_schema(mode="validation"),
            name="registry",
            title="Ziro agent registry",
            description="The agent manifest: agents/registry.yaml.",
        ),
```

- [ ] **Step 3: Regenerate and verify**

Run: `uv run --no-sync ziro schema --write`
Expected: lists the written files; `git status --short apps/web/public/schemas` shows only `agent-settings.schema.json` and `registry.schema.json` modified.

Run: `git diff --stat apps/web/public/schemas && git diff apps/web/public/schemas/v1/registry.schema.json`
Expected: `registry.schema.json` now has `"additionalProperties": false` and a `default` property; the `agent-settings` diff touches only `meta`, `persona` and new `$defs` (`MetaConfig`, `PersonaConfig`, `RetryConfig`). Any other change means an unrelated model drifted: stop and report it.

Run: `uv run --no-sync pytest tests/test_schemas_build.py tests/test_config_schemas.py tests/test_schema_cli.py tests/test_bundled_modelines.py -q`
Expected: PASS (includes every bundled `settings.yaml` validating against the tightened schema, and the no-em-dash check on the new descriptions).

- [ ] **Step 4: Docs**

`AGENTS.md`, in the "Config JSON Schemas" bullet, after the sentence ending `fails on a writer that bypasses it.` add:

```
  `meta`, `persona` and `registry.yaml` load through models in `ziro/core/agent_models.py` via
  `validate_lenient` (bad value = default + a `ziro.config` warning, never a raise); `tools`, `mcp`,
  `plugins`, `security`, `skills`, flavours and themes are still open placeholders.
```

- [ ] **Step 5: Full verification**

Run: `uv run --no-sync pytest tests -q --ignore=tests/e2e -n 4`
Expected: PASS (snapshot tests skip off Linux)

Run: `uv run --no-sync mypy .`
Expected: `Success: no issues found`

Run: `uv run --no-sync ziro schema --check`
Expected: exit 0

- [ ] **Step 6: Commit**

```bash
git add packages/ziro-core/src/ziro/schemas apps/web/public/schemas tests/test_schemas_build.py AGENTS.md
git commit -m "feat(schemas): publish typed meta, persona and registry schemas"
```
