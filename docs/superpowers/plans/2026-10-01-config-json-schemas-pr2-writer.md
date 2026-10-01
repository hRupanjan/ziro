# Config JSON Schemas, PR 2 (Lenient Validation, Shared Writer, Modelines) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Every config YAML Ziro writes, and every bundled config file, starts with a `yaml-language-server` modeline pointing at its published schema, and a `validate_lenient` helper is ready for the loader migrations in PRs 3 to 6.

**Architecture:** `ziro/schemas/lenient.py` adds `validate_lenient`, which drops only the deepest invalid key per pass and logs through the `ziro.config` logger. `ziro/core/settings_io.py` gains `schema_for(path)` and `dump_config(doc, schema, ...)`. All six config writers (settings_io, capability manager, `ziro init`, `ziro agents`) go through it, and a grep test stops new writers from bypassing it. The bundled config files get their modeline once, and a test keeps them correct.

**Tech Stack:** Python 3.11, Pydantic 2.13, PyYAML, stdlib `logging`, pytest.

**Spec:** `docs/superpowers/specs/2026-10-01-config-json-schemas-design.md` (this plan is rollout PR 2 of 6; sections 3 and 4 of the spec).

## Global Constraints

- Modeline text: `# yaml-language-server: $schema=<url>`, where `<url>` comes from `ziro.schemas.finalize.schema_url(name)`. Never spell `v1` or the base URL anywhere else.
- `validate_lenient` warnings go only through `logging.getLogger("ziro.config")`, never stdout or stderr (loaders can run on the graph background thread). Message shape: `ignoring invalid <source>.<path>: <reason>`.
- Runtime models stay `extra="ignore"`. This PR does not switch any loader to `validate_lenient`; PRs 3 to 6 do.
- Do not change how any existing file is read. Writers of `meta.yaml`, `registry.yaml` and split policy files keep ASCII output (`allow_unicode=False`), because several readers open those files without `encoding="utf-8"` (`core/config.py:150`, `core/agent_profiles.py:488/517/569`, `profiles/__init__.py:59`, `app/cli/manage_agents.py:58/83`). `settings.yaml` keeps writing UTF-8 as today.
- ziro-core (`packages/ziro-core/src/ziro/`) never imports `app`.
- No em-dashes in user-facing text (log messages, CLI output, YAML comments written to user files).
- Keep `uv run --no-sync mypy .` green. Use `uv run --no-sync` for every command; plain `uv sync` prunes the local venv.

## Review Focus

1. **Non-ASCII values in `meta.yaml` on Windows.** `ziro agents` writes a name like `Café`; readers open it as cp1252. Expected: output stays ASCII-escaped and parses back to `Café`. Pinned in Task 3 (`test_manage_agents_meta_stays_ascii`).
2. **A file with no published schema** (`schema_for` returns `None`). Expected: written normally, with no modeline and no crash. Pinned in Task 2 (`test_dump_config_without_schema`).
3. **A split policy file at the layer root** (capability manager `project-default` scope writes `<layer>/guardrails_policy.yaml`). Expected: modeline for `sections/guardrails`. Pinned in Task 2 (`test_schema_for` parametrize case).
4. **`validate_lenient` given a non-mapping** (a list, a string, a YAML scalar). Expected: defaults, one warning, no exception. Pinned in Task 1 (`test_non_mapping_gives_defaults`).
5. **An invalid field inside a discriminated union entry.** Pydantic puts the union tag in the error `loc`, and that tag is not a key in the data. Expected: drop only the bad field and keep the entry. Pinned in Task 1 (`test_union_tag_in_loc_is_skipped`).

---

## File structure

| Path | Responsibility |
|---|---|
| `packages/ziro-core/src/ziro/schemas/lenient.py` (create) | `validate_lenient`, `MAX_PASSES`, the `ziro.config` logger |
| `packages/ziro-core/src/ziro/schemas/__init__.py` (modify) | Re-export `validate_lenient` |
| `packages/ziro-core/src/ziro/core/settings_io.py` (modify) | `MODELINE_PREFIX`, `schema_for`, `dump_config`; `write_section` / `fold_agent_dir` use it |
| `packages/ziro-core/src/ziro/capabilities/manager.py:352-366` (modify) | `_write_yaml` uses `dump_config`; dead ruamel branch removed |
| `app/cli/init.py:29-45` (modify) | `_write_meta`, `_write_registry`, `_merge_policy_yaml` use `dump_config` |
| `app/cli/manage_agents.py:63-66, 88-90` (modify) | `_write_manifest`, `_write_meta` use `dump_config` |
| 19 bundled YAML files (modify) | Modeline as first line |
| `AGENTS.md` (modify) | One sentence on the shared writer |
| `tests/test_schemas_lenient.py`, `tests/test_config_writer.py`, `tests/test_config_writers.py`, `tests/test_bundled_modelines.py` (create) | Tests |

---

### Task 1: `validate_lenient`

**Files:**
- Create: `packages/ziro-core/src/ziro/schemas/lenient.py`
- Modify: `packages/ziro-core/src/ziro/schemas/__init__.py`
- Test: `tests/test_schemas_lenient.py`

**Interfaces:**
- Produces:
  - `validate_lenient(model: type[M], data: object, *, source: str) -> M` where `M` is bound to `pydantic.BaseModel`. Precondition: `model()` with no arguments is valid (every config model has defaults).
  - `MAX_PASSES: int = 50` (module attribute, read at call time so tests can lower it)
  - `logger = logging.getLogger("ziro.config")`, carrying a `logging.NullHandler`
  - Re-exported as `ziro.schemas.validate_lenient`

- [ ] **Step 1: Write the failing tests**

Create `tests/test_schemas_lenient.py`:

```python
"""validate_lenient: keep every valid value, drop only invalid ones, never raise."""
from __future__ import annotations

import logging
from typing import Annotated, Literal

import pytest
from pydantic import BaseModel, Field, model_validator

from ziro.schemas import lenient
from ziro.schemas.lenient import validate_lenient


class _Retry(BaseModel):
    max_attempts: int = 3
    base_delay: float = 1.0


class _Meta(BaseModel):
    name: str = "x"
    retry: _Retry = _Retry()
    tags: list[int] = []


class _Checked(BaseModel):
    lo: int = 0
    hi: int = 10

    @model_validator(mode="after")
    def _order(self) -> "_Checked":
        if self.lo > self.hi:
            raise ValueError("lo must be <= hi")
        return self


class _OpenAI(BaseModel):
    type: Literal["openai"] = "openai"
    model: str = "m"


class _Presidio(BaseModel):
    type: Literal["presidio"] = "presidio"
    language: str = "en"


class _Backends(BaseModel):
    backends: dict[str, Annotated[_OpenAI | _Presidio, Field(discriminator="type")]] = {}


def _messages(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [r.getMessage() for r in caplog.records if r.name == "ziro.config"]


def test_valid_input_is_kept() -> None:
    m = validate_lenient(_Meta, {"name": "n", "retry": {"max_attempts": 5}}, source="s")
    assert (m.name, m.retry.max_attempts) == ("n", 5)


def test_lax_coercion_still_applies(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.WARNING, logger="ziro.config"):
        m = validate_lenient(_Meta, {"retry": {"max_attempts": "8"}}, source="s")
    assert m.retry.max_attempts == 8
    assert _messages(caplog) == []


def test_drops_only_the_deepest_invalid_key(caplog: pytest.LogCaptureFixture) -> None:
    data = {"name": "n", "retry": {"max_attempts": "lots", "base_delay": 2.5}}
    with caplog.at_level(logging.WARNING, logger="ziro.config"):
        m = validate_lenient(_Meta, data, source="settings.yaml[meta]")
    assert m.name == "n"
    assert m.retry.base_delay == 2.5
    assert m.retry.max_attempts == 3
    msgs = _messages(caplog)
    assert len(msgs) == 1
    assert msgs[0].startswith("ignoring invalid settings.yaml[meta].retry.max_attempts: ")


def test_drops_a_bad_list_item(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.WARNING, logger="ziro.config"):
        m = validate_lenient(_Meta, {"tags": [1, "x", 3]}, source="s")
    assert m.tags == [1, 3]
    assert _messages(caplog)[0].startswith("ignoring invalid s.tags[1]: ")


def test_several_invalid_fields_each_fall_back() -> None:
    m = validate_lenient(_Meta, {"name": 5, "retry": {"max_attempts": "x"}, "tags": [2]}, source="s")
    assert (m.name, m.retry.max_attempts, m.tags) == ("x", 3, [2])


def test_union_tag_in_loc_is_skipped() -> None:
    # The error loc is ("backends", "pii", "presidio", "language"); "presidio" is
    # the union tag, not a key, so only "language" is dropped.
    data = {"backends": {"pii": {"type": "presidio", "language": 5}, "judge": {"type": "openai", "model": "g"}}}
    m = validate_lenient(_Backends, data, source="s")
    assert isinstance(m.backends["pii"], _Presidio)
    assert m.backends["pii"].language == "en"
    assert isinstance(m.backends["judge"], _OpenAI)
    assert m.backends["judge"].model == "g"


def test_model_level_error_gives_defaults(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.WARNING, logger="ziro.config"):
        m = validate_lenient(_Checked, {"lo": 5, "hi": 1}, source="s")
    assert (m.lo, m.hi) == (0, 10)
    assert _messages(caplog) == ["ignoring s: still invalid after dropping fields, using defaults"]


@pytest.mark.parametrize("data", [["a"], "text", 3])
def test_non_mapping_gives_defaults(data: object, caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.WARNING, logger="ziro.config"):
        m = validate_lenient(_Meta, data, source="s")
    assert m == _Meta()
    assert _messages(caplog) == [f"ignoring s: expected a mapping, got {type(data).__name__}"]


def test_none_gives_defaults_quietly(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.WARNING, logger="ziro.config"):
        assert validate_lenient(_Meta, None, source="s") == _Meta()
    assert _messages(caplog) == []


def test_pass_bound(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    monkeypatch.setattr(lenient, "MAX_PASSES", 2)
    with caplog.at_level(logging.WARNING, logger="ziro.config"):
        m = validate_lenient(_Meta, {"name": "n", "tags": ["a", "b", "c"]}, source="s")
    assert m == _Meta()
    assert _messages(caplog)[-1] == "ignoring s: still invalid after dropping fields, using defaults"


def test_input_not_mutated() -> None:
    data = {"retry": {"max_attempts": "lots"}}
    validate_lenient(_Meta, data, source="s")
    assert data == {"retry": {"max_attempts": "lots"}}


def test_logger_never_falls_back_to_stderr() -> None:
    # Without a handler of its own, Python's last-resort handler prints warnings
    # to stderr, which must never happen from the graph thread.
    log = logging.getLogger("ziro.config")
    assert any(isinstance(h, logging.NullHandler) for h in log.handlers)
    assert log.propagate


def test_reexported() -> None:
    import ziro.schemas

    assert ziro.schemas.validate_lenient is validate_lenient
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `uv run --no-sync pytest tests/test_schemas_lenient.py -q`
Expected: collection error, `ImportError: cannot import name 'lenient' from 'ziro.schemas'`.

- [ ] **Step 3: Implement**

Create `packages/ziro-core/src/ziro/schemas/lenient.py`:

```python
"""Lenient validation for config loaders.

A config that loads today must keep loading after its loader switches to a
model. ``validate_lenient`` keeps every valid value and drops only what fails:
one key per pass, the deepest one the error points at, so a bad
``meta.retry.max_attempts`` loses that value and keeps the rest of ``retry``.
It never raises.

Design: docs/superpowers/specs/2026-10-01-config-json-schemas-design.md (section 3)
"""
from __future__ import annotations

import copy
import logging
from collections.abc import Mapping
from typing import TypeVar

from pydantic import BaseModel, ValidationError

M = TypeVar("M", bound=BaseModel)

logger = logging.getLogger("ziro.config")
# A library logger with no handler falls back to Python's last-resort handler,
# which prints to stderr. Loaders run on the graph thread, where stderr writes
# froze the TUI once; the TUI and headless runs attach real handlers to the root.
logger.addHandler(logging.NullHandler())

# Bound on validate/drop rounds, so a pathological input cannot loop for long.
MAX_PASSES = 50

_Path = list[str | int]


def _format(path: _Path) -> str:
    out = ""
    for seg in path:
        if isinstance(seg, int):
            out += f"[{seg}]"
        else:
            out += f".{seg}" if out else seg
    return out


def _drop(data: dict, loc: tuple[str | int, ...]) -> _Path | None:
    """Delete the deepest key or list item on ``loc`` that exists in ``data`` and
    return its path. Segments that are not in the data (pydantic's union tags,
    a missing required field) are skipped. ``None`` when nothing on ``loc``
    exists, e.g. a model-level validator error with an empty ``loc``."""
    node: object = data
    walked: _Path = []
    target: tuple[dict | list, str | int] | None = None
    for seg in loc:
        if isinstance(node, dict) and seg in node:
            target = (node, seg)
            node = node[seg]
            walked.append(seg)
        elif isinstance(node, list) and isinstance(seg, int) and 0 <= seg < len(node):
            target = (node, seg)
            node = node[seg]
            walked.append(seg)
    if target is None:
        return None
    parent, key = target
    if isinstance(parent, list) and isinstance(key, int):
        del parent[key]
    elif isinstance(parent, dict):
        del parent[key]
    return walked


def validate_lenient(model: type[M], data: object, *, source: str) -> M:
    """Validate ``data`` into ``model``, dropping invalid values instead of
    raising. ``source`` names the file or section in warnings, e.g.
    ``settings.yaml[meta]``. ``None`` gives the defaults quietly; a non-mapping
    or an input that stays invalid gives the defaults with a warning."""
    if data is None:
        return model()
    if not isinstance(data, Mapping):
        logger.warning("ignoring %s: expected a mapping, got %s", source, type(data).__name__)
        return model()
    work = copy.deepcopy(dict(data))
    for _ in range(MAX_PASSES):
        try:
            return model.model_validate(work)
        except ValidationError as exc:
            error = exc.errors()[0]
            dropped = _drop(work, tuple(error["loc"]))
            if dropped is None:
                break
            logger.warning("ignoring invalid %s.%s: %s", source, _format(dropped), error["msg"])
    logger.warning("ignoring %s: still invalid after dropping fields, using defaults", source)
    return model()
```

In `packages/ziro-core/src/ziro/schemas/__init__.py`, replace the import and `__all__` lines:

```python
from ziro.schemas.finalize import SCHEMA_BASE_URL, SCHEMA_VERSION, schema_url

__all__ = ["SCHEMA_BASE_URL", "SCHEMA_VERSION", "schema_url"]
```

with:

```python
from ziro.schemas.finalize import SCHEMA_BASE_URL, SCHEMA_VERSION, schema_url
from ziro.schemas.lenient import validate_lenient

__all__ = ["SCHEMA_BASE_URL", "SCHEMA_VERSION", "schema_url", "validate_lenient"]
```

and in its docstring replace the sentence `This package is import-light on purpose (constants only); the builder that imports every section model is ``ziro.schemas.build``.` with:

```
This package is import-light on purpose (constants and ``validate_lenient``,
which needs only pydantic); the builder that imports every section model is
``ziro.schemas.build``.
```

- [ ] **Step 4: Run the tests to verify they pass**

Run: `uv run --no-sync pytest tests/test_schemas_lenient.py -q`
Expected: all pass.

- [ ] **Step 5: Type-check and commit**

Run: `uv run --no-sync mypy .`
Expected: `Success: no issues found`.

```bash
git add packages/ziro-core/src/ziro/schemas tests/test_schemas_lenient.py
git commit -m "feat(schemas): validate_lenient drops only invalid config values"
```

---

### Task 2: `schema_for` and `dump_config` in settings_io

**Files:**
- Modify: `packages/ziro-core/src/ziro/core/settings_io.py`
- Test: `tests/test_config_writer.py`

**Interfaces:**
- Consumes: `ziro.schemas.finalize.schema_url(name: str) -> str` (PR 1).
- Produces:
  - `MODELINE_PREFIX: str = "# yaml-language-server: $schema="`
  - `schema_for(path: Path) -> str | None`: the published schema name for a config file, from its file name. `settings.yaml` under an `agents/<id>/` dir gives `agent-settings`, any other `settings.yaml` gives `layer-settings`, `registry.yaml` gives `registry`, `flavour.yaml` gives `flavour`, a `SECTION_MAP` file name gives `sections/<section>`, anything else gives `None`.
  - `dump_config(doc: dict, schema: str | None, *, note: str | None = None, allow_unicode: bool = True) -> str`: modeline line (when `schema` is set), then `# <note>` (when set), then block-style YAML.
  - `write_section` and `fold_agent_dir` write `dump_config(doc, "agent-settings")`.

- [ ] **Step 1: Write the failing tests**

Create `tests/test_config_writer.py`:

```python
"""dump_config / schema_for: the single writer for config YAML."""
from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from ziro.core.settings_io import (
    MODELINE_PREFIX,
    SECTION_MAP,
    dump_config,
    fold_agent_dir,
    schema_for,
    write_section,
)
from ziro.schemas.finalize import schema_url

PUBLISHED = Path(__file__).resolve().parents[1] / "apps" / "web" / "public" / "schemas" / "v1"


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        ("proj/.ziro/agents/coder/settings.yaml", "agent-settings"),
        ("pkg/ziro/agents/default/settings.yaml", "agent-settings"),
        ("proj/.ziro/settings.yaml", "layer-settings"),
        ("proj/.ziro/agents/registry.yaml", "registry"),
        ("pkg/ziro/flavours/chat/flavour.yaml", "flavour"),
        ("proj/.ziro/agents/coder/shell_policy.yaml", "sections/shell"),
        ("proj/.ziro/guardrails_policy.yaml", "sections/guardrails"),
        ("proj/.ziro/agents/coder/meta.yaml", "sections/meta"),
        ("proj/.ziro/agents/coder/notes.yaml", None),
    ],
)
def test_schema_for(path: str, expected: str | None) -> None:
    assert schema_for(Path(path)) == expected


def test_every_mapped_schema_is_published() -> None:
    names = {"agent-settings", "layer-settings", "registry", "flavour"}
    names |= {f"sections/{s}" for s in SECTION_MAP.values()}
    missing = [n for n in sorted(names) if not (PUBLISHED / f"{n}.schema.json").is_file()]
    assert missing == []


def test_dump_config_modeline_first() -> None:
    text = dump_config({"enabled": True}, "sections/shell")
    first, rest = text.split("\n", 1)
    assert first == MODELINE_PREFIX + schema_url("sections/shell")
    assert first == "# yaml-language-server: $schema=https://ziro-agent.com/schemas/v1/sections/shell.schema.json"
    assert yaml.safe_load(text) == {"enabled": True}
    assert not rest.startswith("#")


def test_dump_config_note_follows_modeline() -> None:
    lines = dump_config({"a": 1}, "sections/fs", note="Managed by X.").splitlines()
    assert lines[0].startswith(MODELINE_PREFIX)
    assert lines[1] == "# Managed by X."


def test_dump_config_without_schema() -> None:
    text = dump_config({"a": 1}, None)
    assert not text.startswith("#")
    assert yaml.safe_load(text) == {"a": 1}


def test_dump_config_ascii_mode() -> None:
    text = dump_config({"name": "Café"}, "sections/meta", allow_unicode=False)
    assert text.isascii()
    assert yaml.safe_load(text) == {"name": "Café"}
    assert "Café" in dump_config({"name": "Café"}, "sections/meta")


def test_dump_config_keeps_block_literals() -> None:
    text = dump_config({"prompt": "line one\nline two\n"}, None)
    assert "prompt: |" in text


def test_write_section_keeps_one_modeline(tmp_path: Path) -> None:
    agent = tmp_path / "agents" / "a"
    write_section(agent, "shell", {"enabled": True})
    write_section(agent, "tools", {"search_k": 9})
    lines = (agent / "settings.yaml").read_text(encoding="utf-8").splitlines()
    assert lines[0] == MODELINE_PREFIX + schema_url("agent-settings")
    assert sum(1 for line in lines if line.startswith(MODELINE_PREFIX)) == 1


def test_fold_writes_modeline(tmp_path: Path) -> None:
    agent = tmp_path / "agents" / "a"
    agent.mkdir(parents=True)
    (agent / "shell_policy.yaml").write_text("enabled: true\n", encoding="utf-8")
    assert fold_agent_dir(agent) == ["shell"]
    first = (agent / "settings.yaml").read_text(encoding="utf-8").splitlines()[0]
    assert first == MODELINE_PREFIX + schema_url("agent-settings")
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `uv run --no-sync pytest tests/test_config_writer.py -q`
Expected: collection error, `ImportError: cannot import name 'MODELINE_PREFIX' from 'ziro.core.settings_io'`.

- [ ] **Step 3: Implement**

In `packages/ziro-core/src/ziro/core/settings_io.py`:

Add after `import yaml`:

```python

from ziro.schemas.finalize import schema_url
```

Add after the line `_SETTINGS = "settings.yaml"`:

```python

# yaml-language-server reads this comment to find a file's schema. yaml.dump
# drops comments, so every config writer goes through dump_config to put it back.
MODELINE_PREFIX = "# yaml-language-server: $schema="
```

Replace the whole `_dump` function:

```python
def _dump(doc: dict) -> str:
    return yaml.dump(
        doc, Dumper=_BlockDumper, sort_keys=False, allow_unicode=True,
        default_flow_style=False, width=100,
    )
```

with:

```python
def schema_for(path: Path) -> str | None:
    """The published schema for a config file, named as under the schema version
    directory (``agent-settings``, ``sections/shell``), or ``None`` for a file
    with no schema. Decided by file name; a ``settings.yaml`` directly inside an
    ``agents/<id>/`` directory is per-agent, any other is a layer's."""
    name = path.name
    if name == _SETTINGS:
        return "agent-settings" if path.parent.parent.name == "agents" else "layer-settings"
    if name == "registry.yaml":
        return "registry"
    if name == "flavour.yaml":
        return "flavour"
    section = SECTION_MAP.get(name)
    return f"sections/{section}" if section else None


def dump_config(
    doc: dict, schema: str | None, *, note: str | None = None, allow_unicode: bool = True
) -> str:
    """Text for a config YAML file: the schema modeline (when ``schema`` is set),
    a ``# note`` line (when set), then block-style YAML. ``allow_unicode=False``
    escapes non-ASCII, for files whose readers do not open them as UTF-8."""
    head = f"{MODELINE_PREFIX}{schema_url(schema)}\n" if schema is not None else ""
    if note:
        head += f"# {note}\n"
    return head + yaml.dump(
        doc, Dumper=_BlockDumper, sort_keys=False, allow_unicode=allow_unicode,
        default_flow_style=False, width=100,
    )
```

In `write_section`, replace:

```python
    (d / _SETTINGS).write_text(
        _dump(doc), encoding="utf-8"
    )
```

with:

```python
    (d / _SETTINGS).write_text(dump_config(doc, "agent-settings"), encoding="utf-8")
```

In `fold_agent_dir`, make the same replacement (the second `(d / _SETTINGS).write_text(` / `_dump(doc), encoding="utf-8"` / `)` block).

In the `write_section` docstring, after `The single write-seam for config mutation.` add ` The file is rewritten through dump_config, so its schema modeline is kept.`

- [ ] **Step 4: Run the tests to verify they pass**

Run: `uv run --no-sync pytest tests/test_config_writer.py tests/test_settings_migrate.py tests/test_init.py -q`
Expected: all pass.

- [ ] **Step 5: Type-check and commit**

Run: `uv run --no-sync mypy .`
Expected: `Success: no issues found`.

```bash
git add packages/ziro-core/src/ziro/core/settings_io.py tests/test_config_writer.py
git commit -m "feat(config): dump_config writes the schema modeline for config YAML"
```

---

### Task 3: Route every config writer through `dump_config`

**Files:**
- Modify: `packages/ziro-core/src/ziro/capabilities/manager.py:352-366` (`_write_yaml`)
- Modify: `app/cli/init.py:15,29-45`
- Modify: `app/cli/manage_agents.py:63-66,88-90`
- Test: `tests/test_config_writers.py`

**Interfaces:**
- Consumes: `dump_config`, `schema_for`, `MODELINE_PREFIX` (Task 2); `schema_url` (PR 1).

- [ ] **Step 1: Write the failing tests**

Create `tests/test_config_writers.py`:

```python
"""Every config YAML writer goes through settings_io.dump_config."""
from __future__ import annotations

import re
from pathlib import Path

import pytest
import yaml

from ziro.core.settings_io import MODELINE_PREFIX
from ziro.schemas.finalize import schema_url

ROOT = Path(__file__).resolve().parents[1]
_DUMP = re.compile(r"\byaml\.(safe_)?dump\(")
# (file, line substring) pairs that may call yaml.dump directly: dump_config
# itself, and the subagent .md frontmatter, which is not a config file.
_ALLOWED = {
    ("packages/ziro-core/src/ziro/core/settings_io.py", "yaml.dump("),
    ("app/cli/manage_agents.py", "yaml.safe_dump(frontmatter"),
}


def _modeline(schema: str) -> str:
    return MODELINE_PREFIX + schema_url(schema)


def test_config_writers_go_through_dump_config() -> None:
    offenders = []
    for base in ("packages/ziro-core/src/ziro", "app"):
        for path in sorted((ROOT / base).rglob("*.py")):
            rel = path.relative_to(ROOT).as_posix()
            for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
                if _DUMP.search(line) and not any(rel == f and s in line for f, s in _ALLOWED):
                    offenders.append(f"{rel}:{n}: {line.strip()}")
    assert offenders == [], (
        "Write config YAML through ziro.core.settings_io.dump_config so the schema "
        "modeline survives a rewrite:\n" + "\n".join(offenders)
    )


def test_capability_policy_write(tmp_path: Path) -> None:
    from ziro.capabilities.manager import _write_yaml

    path = tmp_path / "agents" / "a" / "shell_policy.yaml"
    _write_yaml(path, {"enabled": True, "mode": "host"})
    lines = path.read_text(encoding="utf-8").splitlines()
    assert lines[0] == _modeline("sections/shell")
    assert lines[1] == "# Managed by the ziro capability manager (F21). Hand-edits are kept."
    assert yaml.safe_load(path.read_text(encoding="utf-8")) == {"enabled": True, "mode": "host"}


def test_capability_policy_rewrite_keeps_one_modeline(tmp_path: Path) -> None:
    from ziro.capabilities.manager import _read_yaml, _write_yaml

    path = tmp_path / "guardrails_policy.yaml"
    _write_yaml(path, {"enable_input_guard": False})
    _write_yaml(path, {**_read_yaml(path), "enable_output_guard": False})
    text = path.read_text(encoding="utf-8")
    assert text.count(MODELINE_PREFIX) == 1
    assert text.splitlines()[0] == _modeline("sections/guardrails")


def test_init_writes_modelines(tmp_path: Path) -> None:
    from app.cli.init import init_project

    root = init_project(tmp_path, agent_id="assistant")
    registry = (root / "agents" / "registry.yaml").read_text(encoding="utf-8")
    assert registry.splitlines()[0] == _modeline("registry")
    assert yaml.safe_load(registry) == {"default": "assistant"}
    settings = (root / "agents" / "assistant" / "settings.yaml").read_text(encoding="utf-8")
    assert settings.splitlines()[0] == _modeline("agent-settings")


def test_init_policy_merge_writes_modeline(tmp_path: Path) -> None:
    from app.cli.init import _merge_policy_yaml

    path = tmp_path / "agents" / "a" / "webfetch_policy.yaml"
    _merge_policy_yaml(path, {"enabled": False})
    _merge_policy_yaml(path, {"max_bytes": 10})
    text = path.read_text(encoding="utf-8")
    assert text.splitlines()[0] == _modeline("sections/webfetch")
    assert text.count(MODELINE_PREFIX) == 1
    assert yaml.safe_load(text) == {"enabled": False, "max_bytes": 10}


def test_manage_agents_meta_stays_ascii(tmp_path: Path) -> None:
    import app.cli.manage_agents as manage_agents

    agent = tmp_path / "agents" / "demo"
    agent.mkdir(parents=True)
    manage_agents._write_meta(agent, {"name": "Café", "enabled": True})
    raw = (agent / "meta.yaml").read_bytes()
    # Readers open meta.yaml without an explicit encoding (cp1252 on Windows),
    # so the file must stay ASCII.
    assert raw.isascii()
    assert raw.decode("ascii").splitlines()[0] == _modeline("sections/meta")
    assert manage_agents._read_meta(agent) == {"name": "Café", "enabled": True}


def test_manage_agents_manifest(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import app.cli.manage_agents as manage_agents

    agents = tmp_path / "agents"
    monkeypatch.setattr(manage_agents, "AGENTS_DIR", agents)
    monkeypatch.setattr(manage_agents, "MANIFEST", agents / "registry.yaml")
    manage_agents._write_manifest({"default": "coder"})
    text = (agents / "registry.yaml").read_text(encoding="utf-8")
    assert text.splitlines()[0] == _modeline("registry")
    assert manage_agents._read_manifest() == {"default": "coder"}
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `uv run --no-sync pytest tests/test_config_writers.py -q`
Expected: failures, including `test_config_writers_go_through_dump_config` listing `capabilities/manager.py`, `app/cli/init.py` (3 lines) and `app/cli/manage_agents.py` (2 lines), and the modeline assertions in the writer tests.

- [ ] **Step 3: Route the capability manager**

In `packages/ziro-core/src/ziro/capabilities/manager.py`, replace the whole `_write_yaml` function (currently lines 352-366: a `try:` that imports `ruamel.yaml` and dumps with it, then a fallback that writes `header = "# Managed by the ziro capability manager (F21). Hand-edits are kept.
"` followed by `yaml.safe_dump(data, f, sort_keys=False)`) with:

```python
def _write_yaml(path: Path, data: dict) -> None:
    # Through dump_config so the file keeps its schema modeline. ASCII output:
    # split policy files are read back without an explicit encoding.
    from ziro.core.settings_io import dump_config, schema_for

    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        dump_config(
            data,
            schema_for(path),
            note="Managed by the ziro capability manager (F21). Hand-edits are kept.",
            allow_unicode=False,
        ),
        encoding="utf-8",
    )
```

The removed ruamel branch never preserved comments: `data` always comes from `_read_yaml`, a `yaml.safe_load` that has already dropped them, and ruamel is not a dependency. Removing it gives one output format.

Keep the `import yaml` in `manager.py`: `_read_yaml` still calls `yaml.safe_load`.

- [ ] **Step 4: Route `ziro init`**

In `app/cli/init.py`, add after `from ziro.core.paths import BUNDLED_AGENTS_DIR, CONFIG_DIRNAME`:

```python
from ziro.core.settings_io import dump_config, schema_for
```

Replace `_write_meta`, `_write_registry` and the last line of `_merge_policy_yaml`:

```python
def _write_meta(path: Path, agent_id: str) -> None:
    path.write_text(
        dump_config(_meta_dict(agent_id), schema_for(path), allow_unicode=False), encoding="utf-8"
    )


def _write_registry(path: Path, agent_id: str) -> None:
    path.write_text(
        dump_config({"default": agent_id}, schema_for(path), allow_unicode=False), encoding="utf-8"
    )
```

and in `_merge_policy_yaml` replace `path.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")` with:

```python
    path.write_text(dump_config(data, schema_for(path), allow_unicode=False), encoding="utf-8")
```

`yaml` stays imported: `_merge_policy_yaml` still calls `yaml.safe_load`.

- [ ] **Step 5: Route `ziro agents`**

In `app/cli/manage_agents.py`, add after `import yaml`:

```python

from ziro.core.settings_io import dump_config, schema_for
```

(keep it above the existing `from ziro.core.agent_profiles import (` block so imports stay grouped). Replace `_write_manifest` and `_write_meta`:

```python
def _write_manifest(data: dict) -> None:
    AGENTS_DIR.mkdir(exist_ok=True)
    MANIFEST.write_text(dump_config(data, schema_for(MANIFEST), allow_unicode=False), encoding="utf-8")
```

```python
def _write_meta(agent_dir: Path, meta: dict) -> None:
    path = agent_dir / "meta.yaml"
    path.write_text(dump_config(meta, schema_for(path), allow_unicode=False), encoding="utf-8")
```

- [ ] **Step 6: Run the tests to verify they pass**

Run: `uv run --no-sync pytest tests/test_config_writers.py tests/test_config_writer.py tests/test_init.py tests/test_manage_agents_provider.py tests/test_capabilities.py tests/test_flavours.py tests/test_settings_migrate.py -q`
Expected: all pass.

- [ ] **Step 7: Type-check and commit**

Run: `uv run --no-sync mypy .`
Expected: `Success: no issues found` (if mypy reports the `ruamel` ignore as unused, that line is gone with the branch).

```bash
git add packages/ziro-core/src/ziro/capabilities/manager.py app/cli/init.py app/cli/manage_agents.py tests/test_config_writers.py
git commit -m "feat(config): route every config YAML writer through dump_config"
```

---

### Task 4: Modelines on the bundled config files

**Files:**
- Modify (first line added): `packages/ziro-core/src/ziro/agents/*/settings.yaml` (9), `packages/ziro-core/src/ziro/agents/registry.yaml`, `packages/ziro-core/src/ziro/flavours/*/flavour.yaml` (4), `app/tui/themes/*.yaml` (4), `.ziro/agents/default/agents_md_policy.yaml`
- Modify: `AGENTS.md` (the "Config JSON Schemas" bullet)
- Test: `tests/test_bundled_modelines.py`

**Interfaces:**
- Consumes: `schema_for`, `MODELINE_PREFIX` (Task 2); `schema_url` (PR 1).

- [ ] **Step 1: Write the failing test**

Create `tests/test_bundled_modelines.py`:

```python
"""Every tracked bundled config file starts with the modeline for its schema."""
from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from ziro.core.settings_io import MODELINE_PREFIX, schema_for
from ziro.schemas.finalize import schema_url

ROOT = Path(__file__).resolve().parents[1]
PUBLISHED = ROOT / "apps" / "web" / "public" / "schemas" / "v1"
_ROOTS = (
    "packages/ziro-core/src/ziro/agents/",
    "packages/ziro-core/src/ziro/flavours/",
    "app/tui/themes/",
    ".ziro/",
)


def _tracked() -> list[str]:
    out = subprocess.run(
        ["git", "ls-files", "--", "*.yaml"], cwd=ROOT, capture_output=True, text=True, check=True
    ).stdout.split()
    return sorted(p for p in out if p.startswith(_ROOTS))


def _expected(rel: str) -> str | None:
    return "theme" if rel.startswith("app/tui/themes/") else schema_for(Path(rel))


def test_bundled_set_is_found() -> None:
    assert len(_tracked()) >= 19


@pytest.mark.parametrize("rel", _tracked())
def test_bundled_file_has_modeline(rel: str) -> None:
    schema = _expected(rel)
    assert schema is not None, f"{rel} has no published schema; map it in schema_for"
    assert (PUBLISHED / f"{schema}.schema.json").is_file()
    first = (ROOT / rel).read_text(encoding="utf-8").splitlines()[0]
    assert first == MODELINE_PREFIX + schema_url(schema)
```

- [ ] **Step 2: Run it to verify it fails**

Run: `uv run --no-sync pytest tests/test_bundled_modelines.py -q`
Expected: 19 failures in `test_bundled_file_has_modeline` (first line is not the modeline); `test_bundled_set_is_found` passes.

- [ ] **Step 3: Add the modelines**

Run from the repo root:

```bash
uv run --no-sync python - <<'EOF'
import subprocess
from pathlib import Path

from ziro.core.settings_io import MODELINE_PREFIX, schema_for
from ziro.schemas.finalize import schema_url

roots = ("packages/ziro-core/src/ziro/agents/", "packages/ziro-core/src/ziro/flavours/", "app/tui/themes/", ".ziro/")
files = [p for p in subprocess.run(["git", "ls-files", "--", "*.yaml"], capture_output=True, text=True, check=True).stdout.split() if p.startswith(roots)]
for rel in sorted(files):
    schema = "theme" if rel.startswith("app/tui/themes/") else schema_for(Path(rel))
    assert schema is not None, rel
    path = Path(rel)
    text = path.read_bytes().decode("utf-8")
    nl = "\r\n" if "\r\n" in text else "\n"
    line = MODELINE_PREFIX + schema_url(schema)
    if text.startswith(MODELINE_PREFIX):
        text = text.split(nl, 1)[1]
    path.write_bytes((line + nl + text).encode("utf-8"))
    print(rel, "->", schema)
print(len(files), "files")
EOF
```

Expected: 19 lines `<file> -> <schema>`, then `19 files`.

Run: `git diff --stat`
Expected: 19 files changed, 19 insertions, 0 deletions.

Known effect: `trust.config_hash` hashes every file under `.ziro/`, so the edit to
`.ziro/agents/default/agents_md_policy.yaml` makes contributors re-confirm trust
for this repo's own project layer once. That is the trust check doing its job and
affects no user project; mention it in the PR description.

- [ ] **Step 4: Run the tests to verify they pass**

Run: `uv run --no-sync pytest tests/test_bundled_modelines.py tests/test_schemas_build.py tests/test_config_schemas.py -q`
Expected: all pass (`test_schemas_build.py` re-validates the bundled settings files with their new first line).

- [ ] **Step 5: Document the writer rule in AGENTS.md**

In `AGENTS.md`, in the "Config JSON Schemas" bullet, after `` runtime stays `extra="ignore"`.`` insert:

```
  Every config YAML writer goes through `settings_io.dump_config`, which writes the
  `yaml-language-server` modeline that `yaml.dump` would drop; `tests/test_config_writers.py`
  fails on a writer that bypasses it.
```

(keep the bullet's existing `Design:` sentence last).

- [ ] **Step 6: Full verification**

Run: `uv run --no-sync pytest tests -q --ignore=tests/e2e`
Expected: the suite passes.

Run: `uv run --no-sync mypy .`
Expected: `Success: no issues found`.

Run: `uv run --no-sync ziro schema --check`
Expected: `Config schemas are up to date.` (no model changed in this PR).

- [ ] **Step 7: Commit**

```bash
git add packages/ziro-core/src/ziro/agents packages/ziro-core/src/ziro/flavours app/tui/themes .ziro/agents/default/agents_md_policy.yaml AGENTS.md tests/test_bundled_modelines.py
git commit -m "feat(config): schema modelines on the bundled config files"
```
