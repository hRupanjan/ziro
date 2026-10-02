# `ziro config doctor` Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** `ziro config doctor` lists every problem in every config file Ziro reads, with file, line, what is wrong and what Ziro does about it, and exits 1 on any error.

**Architecture:** A read-only engine in ziro-core (`ziro/config_doctor/`) finds the files across the config layers, validates each with the same Pydantic models the loaders use (strict about unknown keys via Pydantic 2.13's validate-time `extra="forbid"`), maps each Pydantic error to a YAML line via `yaml.compose` node marks, and attaches a runtime-effect text from a small table. A thin `app/cli/config.py` adds the theme check (themes live in `app/`), renders the report or JSON, and sets the exit code.

**Tech Stack:** Python 3.11, Pydantic 2.13 (`TypeAdapter.validate_python(..., extra="forbid")`), PyYAML (`yaml.compose`), loguru, argparse, pytest.

**Spec:** `docs/superpowers/specs/2026-10-02-config-doctor-design.md`

## Global Constraints

- Read-only: never write a file, never record or revoke trust (only `trust.is_trusted` via `_untrusted_project_ziro`).
- Prints only the report on stdout. Nothing on stderr: stdlib logging and loguru are silenced while checking.
- No new runtime dependency (no `jsonschema`), no network.
- Exit 0 when clean or warnings only, 1 on any error, 2 on usage errors.
- Whatever the runtime accepts is not flagged: one-string lists, `${VAR}` tokens, a missing MCP `transport`, a guardrails backend without `type`.
- ziro-core never imports `app`. No em-dashes in user-facing text (messages, effect texts, help).
- Keep `uv run --no-sync mypy .` green. `uv run --no-sync` for every command; pytest serially or `-n 4` at most.

## Review Focus

1. **An empty config file** (`settings.yaml` with only a comment). Expected: no issue. Pinned in Task 3 (`test_empty_file_is_fine`).
2. **A file that is not UTF-8.** Expected: one "cannot read" error, no crash. Pinned in Task 3 (`test_unreadable_file`).
3. **A YAML mapping with a non-string key** (`1: x`). Expected: line lookup does not crash. Pinned in Task 2 (`test_resolve_non_string_key`).
4. **Run outside any project** (no `.ziro/` up the tree). Expected: user and bundled layers checked, exit 0. Pinned in Task 4 (`test_outside_a_project`).
5. **A validator that logs** (subagents `max_parallel` above `max_background` logs a loguru warning). Expected: nothing on stderr. Pinned in Task 3 (`test_nothing_on_stderr`).

---

## File structure

| Path | Responsibility |
|---|---|
| `packages/ziro-core/src/ziro/core/config.py:530-557` (modify) | `load_modes_config` warns via `ziro.config`, not stderr |
| `packages/ziro-core/src/ziro/config_doctor/__init__.py` (create) | `run_doctor`, public re-exports |
| `.../config_doctor/report.py` (create) | `Issue`, `Report` |
| `.../config_doctor/locate.py` (create) | `Parsed`, `parse`, `error_line`, `resolve` |
| `.../config_doctor/validate.py` (create) | `Problem`, `strict_problems`, `with_backend_types` |
| `.../config_doctor/effects.py` (create) | effect texts and the per-section table |
| `.../config_doctor/discover.py` (create) | `ConfigFile`, `discover` |
| `.../config_doctor/checks.py` (create) | one check per file kind, cross-file checks |
| `app/cli/config.py` (create) | argparse, theme check, renderer |
| `app/main.py` (modify) | `ziro config` dispatch |
| `AGENTS.md` (modify) | command line + one sentence |
| `tests/test_modes_config_logging.py`, `tests/test_config_doctor_core.py`, `tests/test_config_doctor.py`, `tests/test_config_doctor_cli.py` (create) | tests |

---

### Task 1: `load_modes_config` off stderr

**Files:**
- Modify: `packages/ziro-core/src/ziro/core/config.py:530-557`
- Test: `tests/test_modes_config_logging.py`

- [ ] **Step 1: Failing test**

```python
"""load_modes_config reports a bad modes section on ziro.config, never stderr."""
from __future__ import annotations

import logging
from pathlib import Path

import pytest

from ziro.core.config import load_modes_config


def test_invalid_data_logs_not_prints(capsys: pytest.CaptureFixture[str], caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.WARNING, logger="ziro.config"):
        cfg = load_modes_config(data={"enabled": [1]})
    assert cfg.enabled is False
    assert capsys.readouterr().err == ""
    assert any("modes" in r.getMessage() for r in caplog.records if r.name == "ziro.config")


def test_malformed_file_logs_not_prints(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    p = tmp_path / "modes_policy.yaml"
    p.write_text("modes: [unclosed\n", encoding="utf-8")
    assert load_modes_config(p).enabled is False
    assert capsys.readouterr().err == ""
```

Run: `uv run --no-sync pytest tests/test_modes_config_logging.py -q`
Expected: FAIL (`[ziro] ignoring malformed ...` on stderr).

- [ ] **Step 2: Fix**

In `load_modes_config`, replace both

```python
            print(f"[ziro] ignoring malformed {source}: {e}", file=sys.stderr)
```

and

```python
        print(f"[ziro] ignoring malformed {source}: {e}", file=sys.stderr)
```

with a `ziro.config` warning (add `from ziro.schemas.lenient import logger as config_log` as a local import at the top of the function):

```python
            config_log.warning("ignoring malformed %s: %s", source, e)
```

(and the same, one indent level less, for the second). Remove `import sys` from `config.py` only if nothing else uses it (`grep -n "sys\." packages/ziro-core/src/ziro/core/config.py`).

- [ ] **Step 3: Run tests and mypy, commit**

Run: `uv run --no-sync pytest tests/test_modes_config_logging.py tests/test_modes_runner.py -q` → PASS (check `grep -rln "ignoring malformed" tests` first; a test that asserted the stderr text must now assert the log record instead). `uv run --no-sync mypy .` → clean.

```bash
git add packages/ziro-core/src/ziro/core/config.py tests/test_modes_config_logging.py
git commit -m "fix(config): an invalid modes section warns via ziro.config, not stderr"
```

---

### Task 2: Report, line lookup, strict validation

**Files:**
- Create: `packages/ziro-core/src/ziro/config_doctor/report.py`, `locate.py`, `validate.py`, `__init__.py` (re-exports only for now)
- Test: `tests/test_config_doctor_core.py`

**Interfaces:**
- Produces:
  - `Issue(file: str, line: int | None, layer: str, severity: Literal["error", "warning"], path: str, message: str, effect: str)` (frozen dataclass)
  - `Report(files_checked: int = 0, issues: list[Issue] = [])` with `errors`, `warnings`, `has_errors` properties and `to_json() -> dict[str, object]`
  - `Parsed(data: object, root: yaml.Node | None)`; `parse(text: str) -> Parsed` (raises `yaml.YAMLError`); `error_line(exc: yaml.YAMLError) -> int | None`; `resolve(parsed: Parsed, loc: Sequence[str | int]) -> tuple[int | None, str]`
  - `Problem(loc: tuple[str | int, ...], unknown_key: bool, message: str)`; `strict_problems(model: type, data: object) -> list[Problem]`; `with_backend_types(guardrails: object) -> object`

- [ ] **Step 1: Failing tests**

```python
"""config_doctor building blocks: report, line lookup, strict validation."""
from __future__ import annotations

import pytest
import yaml

from ziro.config_doctor.locate import error_line, parse, resolve
from ziro.config_doctor.report import Issue, Report
from ziro.config_doctor.validate import strict_problems, with_backend_types
from ziro.schemas.settings import AgentSettings
from ziro.tools.shell_models import ShellConfig

DOC = "meta:\n  name: A\nshell:\n  enabeld: true\n  timeout_s: soon\nmcp:\n  servers:\n    g:\n      transport: sse\n      ulr: x\n"


def test_report_counts_and_json() -> None:
    r = Report(files_checked=3, issues=[
        Issue("f", 1, "project", "error", "a", "m", "e"),
        Issue("f", 2, "project", "warning", "b", "m", "e"),
    ])
    assert (r.errors, r.warnings, r.has_errors) == (1, 1, True)
    j = r.to_json()
    assert (j["files_checked"], j["errors"], j["warnings"]) == (3, 1, 1)
    assert j["issues"][0] == {"file": "f", "line": 1, "layer": "project", "severity": "error",
                              "path": "a", "message": "m", "effect": "e"}
    assert Report().has_errors is False


def test_strict_flags_unknown_keys_at_every_depth() -> None:
    probs = strict_problems(AgentSettings, yaml.safe_load(DOC))
    locs = {(p.loc, p.unknown_key) for p in probs}
    assert (("shell", "enabeld"), True) in locs
    assert (("shell", "timeout_s"), False) in locs
    assert any(p.unknown_key and p.loc[-1] == "ulr" for p in probs)


def test_strict_reports_value_and_input() -> None:
    (p,) = [p for p in strict_problems(ShellConfig, {"timeout_s": "soon"})]
    assert p.loc == ("timeout_s",) and "'soon'" in p.message


def test_runtime_accepted_inputs_not_flagged() -> None:
    doc = {
        "tools": {"denylist": "web:web_fetch"},
        "mcp": {"servers": {"s": {"command": "npx", "timeout_s": "${T}"}}},
        "guardrails": with_backend_types({"backends": {"r": {"detect_base64": False}, "j": {"model": "m"}}}),
    }
    assert strict_problems(AgentSettings, doc) == []


def test_backend_without_type_judged_by_loader_default() -> None:
    g = with_backend_types({"backends": {"x": {"nonsense": 1}}})
    assert g["backends"]["x"]["type"] == "openai"  # type: ignore[index]


def test_resolve_lines_and_paths() -> None:
    parsed = parse(DOC)
    assert resolve(parsed, ("shell", "enabeld")) == (4, "shell.enabeld")
    assert resolve(parsed, ("shell", "timeout_s")) == (5, "shell.timeout_s")
    # union tag segments that are not keys are skipped
    assert resolve(parsed, ("mcp", "servers", "g", "sse", "ulr")) == (10, "mcp.servers.g.ulr")
    assert resolve(parsed, ()) == (1, "")


def test_resolve_list_items() -> None:
    parsed = parse("tools:\n  core_tools:\n    - a\n    - 5\n")
    assert resolve(parsed, ("tools", "core_tools", 1)) == (4, "tools.core_tools[1]")


def test_resolve_non_string_key() -> None:
    parsed = parse("1: x\nshell: {}\n")
    assert resolve(parsed, (1,)) == (1, "1")


def test_error_line() -> None:
    with pytest.raises(yaml.YAMLError) as exc:
        parse("a: 1\nb: [x\n")
    assert error_line(exc.value) == 3
```

Run: `uv run --no-sync pytest tests/test_config_doctor_core.py -q` → FAIL (`ModuleNotFoundError: ziro.config_doctor`).

If `test_error_line` reports 2 instead of 3, check `exc.problem_mark` vs `context_mark` for an unclosed flow sequence and pin the line PyYAML reports (the end of input); do not change `error_line`'s preference order to make the test pass.

- [ ] **Step 2: `report.py`**

```python
"""What ``ziro config doctor`` found."""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Literal

Severity = Literal["error", "warning"]


@dataclass(frozen=True)
class Issue:
    """One problem. ``line`` is 1-based (None when unknown); ``path`` is the dotted
    key inside the file (``""`` for the whole file); ``effect`` is what Ziro does
    about it at runtime."""

    file: str
    line: int | None
    layer: str
    severity: Severity
    path: str
    message: str
    effect: str


@dataclass
class Report:
    files_checked: int = 0
    issues: list[Issue] = field(default_factory=list)

    @property
    def errors(self) -> int:
        return sum(i.severity == "error" for i in self.issues)

    @property
    def warnings(self) -> int:
        return sum(i.severity == "warning" for i in self.issues)

    @property
    def has_errors(self) -> bool:
        return self.errors > 0

    def to_json(self) -> dict[str, object]:
        return {
            "files_checked": self.files_checked,
            "errors": self.errors,
            "warnings": self.warnings,
            "issues": [asdict(i) for i in self.issues],
        }
```

- [ ] **Step 3: `locate.py`**

```python
"""Parse a config file keeping YAML node positions, and map a validation error
location back to a line."""
from __future__ import annotations

from collections.abc import Sequence
from typing import NamedTuple

import yaml
from yaml.nodes import MappingNode, Node, SequenceNode

from ziro.schemas.lenient import _format


class Parsed(NamedTuple):
    data: object
    root: Node | None


def parse(text: str) -> Parsed:
    """Raises ``yaml.YAMLError`` on a syntax error."""
    return Parsed(yaml.safe_load(text), yaml.compose(text, Loader=yaml.SafeLoader))


def error_line(exc: yaml.YAMLError) -> int | None:
    mark = getattr(exc, "problem_mark", None) or getattr(exc, "context_mark", None)
    return mark.line + 1 if mark is not None else None


def resolve(parsed: Parsed, loc: Sequence[str | int]) -> tuple[int | None, str]:
    """``(line, dotted path)`` for a validation error location. Segments that are
    not in the data (a pydantic union tag, a missing field) are skipped, so the
    line is the deepest part of the location that the file actually contains."""
    node: Node | None = parsed.root
    value: object = parsed.data
    line = node.start_mark.line + 1 if node is not None else None
    walked: list[str | int] = []
    for seg in loc:
        if isinstance(value, dict) and seg in value:
            value = value[seg]
            nxt: Node | None = None
            if isinstance(node, MappingNode):
                for key_node, value_node in node.value:
                    if key_node.value == str(seg):
                        line, nxt = key_node.start_mark.line + 1, value_node
                        break
            node = nxt
            walked.append(seg)
        elif isinstance(value, list) and isinstance(seg, int) and 0 <= seg < len(value):
            value = value[seg]
            if isinstance(node, SequenceNode) and seg < len(node.value):
                node = node.value[seg]
                line = node.start_mark.line + 1
            else:
                node = None
            walked.append(seg)
    return line, _format(walked)
```

- [ ] **Step 4: `validate.py`**

```python
"""Strict validation of one config document: every problem, unknown keys included,
with the loaders' own coercions still applied."""
from __future__ import annotations

import typing
from collections.abc import Mapping
from typing import NamedTuple

from pydantic import TypeAdapter, ValidationError


class Problem(NamedTuple):
    loc: tuple[str | int, ...]
    unknown_key: bool
    message: str


def _short(value: object) -> str:
    text = repr(value)
    return text if len(text) <= 40 else text[:37] + "..."


def strict_problems(model: type, data: object) -> list[Problem]:
    """Every validation problem of ``data`` against ``model``, with unknown keys
    forbidden at every depth (runtime models ignore them; that is what the
    doctor reports)."""
    try:
        TypeAdapter(model).validate_python(data, extra="forbid")
    except ValidationError as exc:
        out: list[Problem] = []
        for err in exc.errors():
            loc = tuple(err["loc"])
            if err["type"] == "extra_forbidden":
                out.append(Problem(loc, True, "unknown key"))
                continue
            inp = err.get("input")
            got = "" if isinstance(inp, (dict, list)) else f", got {_short(inp)}"
            out.append(Problem(loc, False, f"{err['msg']}{got}"))
        return out
    except Exception as exc:  # noqa: BLE001 - a validator raising e.g. TypeError
        return [Problem((), False, str(exc))]
    return []


def _backend_tags() -> list[str]:
    from ziro.guardrails.models import AnyBackendConfig

    union = typing.get_args(AnyBackendConfig)[0]
    return [str(cls.model_fields["type"].default) for cls in typing.get_args(union)]


def with_backend_types(guardrails: object) -> object:
    """A copy of a guardrails section where a backend without ``type`` gets the
    first variant it fits (a layer overlay may leave ``type`` to a lower layer,
    as the published schema allows), else ``openai``, the loader's default, so
    its errors are reported against what the loader would use."""
    if not isinstance(guardrails, Mapping) or not isinstance(guardrails.get("backends"), Mapping):
        return guardrails
    from ziro.guardrails.models import AnyBackendConfig

    adapter: TypeAdapter[object] = TypeAdapter(AnyBackendConfig)

    def fits(cfg: dict) -> bool:
        try:
            adapter.validate_python(cfg, extra="forbid")
        except Exception:  # noqa: BLE001
            return False
        return True

    backends: dict = {}
    for name, cfg in guardrails["backends"].items():
        if isinstance(cfg, Mapping) and "type" not in cfg:
            tag = next((t for t in _backend_tags() if fits({**cfg, "type": t})), "openai")
            cfg = {**cfg, "type": tag}
        backends[name] = cfg
    return {**guardrails, "backends": backends}
```

- [ ] **Step 5: `__init__.py` (re-exports; `run_doctor` lands in Task 3)**

```python
"""``ziro config doctor``: find and explain problems in Ziro's config files.

Read-only. Validates every config file Ziro reads with the same models the
loaders use, strict about unknown keys, and says what the runtime does about
each problem.

Design: docs/superpowers/specs/2026-10-02-config-doctor-design.md
"""
from __future__ import annotations

from ziro.config_doctor.locate import Parsed, error_line, parse, resolve
from ziro.config_doctor.report import Issue, Report
from ziro.config_doctor.validate import Problem, strict_problems, with_backend_types

__all__ = [
    "Issue", "Parsed", "Problem", "Report",
    "error_line", "parse", "resolve", "strict_problems", "with_backend_types",
]
```

- [ ] **Step 6: Run tests and mypy, commit**

Run: `uv run --no-sync pytest tests/test_config_doctor_core.py -q` → PASS. `uv run --no-sync mypy .` → clean.

```bash
git add packages/ziro-core/src/ziro/config_doctor tests/test_config_doctor_core.py
git commit -m "feat(config): doctor building blocks: report, line lookup, strict validation"
```

---

### Task 3: Discovery, checks, `run_doctor`

**Files:**
- Create: `packages/ziro-core/src/ziro/config_doctor/effects.py`, `discover.py`, `checks.py`
- Modify: `packages/ziro-core/src/ziro/config_doctor/__init__.py` (add `run_doctor`)
- Test: `tests/test_config_doctor.py`

**Interfaces:**
- Consumes: Task 2's `Issue`, `Report`, `Parsed`, `parse`, `error_line`, `resolve`, `strict_problems`, `with_backend_types`; `SECTION_MAP` (`ziro.core.settings_io`); `section_model` (`ziro.schemas.sections`); `AgentSettings`, `LayerSettings` (`ziro.schemas.settings`); `RegistrySpec` (`ziro.core.agent_models`); `FlavourSpec` (`ziro.core.flavours`); `_unusable` (`ziro.tools.mcp_models`); `_agents_root`, `_flavours_root`, `_untrusted_project_ziro` (`ziro.core.agent_profiles`); `DANGEROUS_SECTIONS`, `DANGEROUS_PROJECT_FILES` (`ziro.core.trust`); `validate_lenient`.
- Produces: `ConfigFile(kind, path, layer, section=None, untrusted=False, shadowed=False)`; `discover() -> tuple[list[ConfigFile], set[str]]`; `run_doctor(*, extra_checks: Iterable[Callable[[], tuple[int, list[Issue]]]] = ()) -> Report`.

- [ ] **Step 1: Failing tests**

Create `tests/test_config_doctor.py`:

```python
"""run_doctor over real config layers built in tmp dirs."""
from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from ziro.config_doctor import Issue, run_doctor
from ziro.config_doctor import effects as E


def _project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, files: dict[str, str]) -> Path:
    root = tmp_path / "proj"
    for rel, body in files.items():
        p = root / ".ziro" / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(body.encode("utf-8") if isinstance(body, str) else body)
    monkeypatch.setenv("ZIRO_PROJECT", str(root))
    monkeypatch.delenv("ZIRO_WORKSPACE", raising=False)
    return root


def _mine(root: Path) -> list[Issue]:
    return [i for i in run_doctor().issues if Path(i.file).is_relative_to(root)]


def _by_path(issues: list[Issue]) -> dict[str, Issue]:
    return {i.path: i for i in issues}


def test_bundled_and_repo_config_clean(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("ZIRO_PROJECT", raising=False)
    monkeypatch.delenv("ZIRO_WORKSPACE", raising=False)
    report = run_doctor()
    assert report.issues == [], [(i.file, i.path, i.message) for i in report.issues]
    assert report.files_checked > 20


def test_agent_settings_problems(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = _project(tmp_path, monkeypatch, {"agents/a/settings.yaml": (
        "meta:\n  name: [x]\n  retry:\n    max_attempts: 0\n"
        "shell:\n  enabeld: true\n  timeout_s: soon\n"
        "plugins:\n  enabeld: true\n"
        "modes:\n  enabled: [1]\n"
        "shel: {}\n"
    )})
    # plugins is a dangerous section, so the untrusted tmp project also warns; errors only here.
    got = _by_path([i for i in _mine(root) if i.severity == "error"])
    assert got["meta.name"].effect == E.DEFAULT_USED and got["meta.name"].line == 2
    assert got["meta.retry.max_attempts"].effect == E.FAILS
    assert (got["shell.enabeld"].message, got["shell.enabeld"].effect, got["shell.enabeld"].line) == ("unknown key", E.IGNORED, 6)
    assert got["shell.timeout_s"].effect == E.FAILS and "'soon'" in got["shell.timeout_s"].message
    assert got["plugins.enabeld"].effect == E.PLUGINS_OFF
    assert got["modes.enabled"].effect == E.MODES_OFF
    assert (got["shel"].message, got["shel"].effect) == ("unknown section", E.IGNORED)
    assert all(i.severity == "error" and i.layer == "project" for i in got.values())


def test_yaml_error(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = _project(tmp_path, monkeypatch, {"agents/a/settings.yaml": "meta:\n  name: A\nshell: [x\n"})
    (i,) = _mine(root)
    assert i.message.startswith("YAML syntax error") and i.effect == E.AGENT_YAML and i.line is not None


def test_empty_file_is_fine(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = _project(tmp_path, monkeypatch, {"agents/a/settings.yaml": "# nothing yet\n"})
    assert _mine(root) == []


def test_unreadable_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = _project(tmp_path, monkeypatch, {"agents/a/settings.yaml": b"meta:\n  name: \xff\xfe\n"})  # type: ignore[dict-item]
    (i,) = _mine(root)
    assert i.message.startswith("cannot read")


def test_mcp_problems(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = _project(tmp_path, monkeypatch, {"agents/a/settings.yaml": (
        "mcp:\n  servers:\n"
        "    bad:\n      transport: sse\n      url: u\n      auth: {type: oauth}\n"
        "    typo:\n      transport: sse\n      ulr: u\n"
        "    fine:\n      command: npx\n      timeout_s: ${T}\n"
    )})
    got = _by_path([i for i in _mine(root) if i.severity == "error"])
    assert got["mcp.servers.bad"].effect == E.SERVER_UNUSED
    assert got["mcp.servers.typo.ulr"].effect == E.IGNORED
    assert not any(p.startswith("mcp.servers.fine") for p in got)


def test_runtime_accepted_inputs_not_flagged(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = _project(tmp_path, monkeypatch, {"agents/a/settings.yaml": (
        "tools:\n  denylist: web:web_fetch\n"
        "guardrails:\n  backends:\n    regex_injection:\n      detect_base64: false\n"
    )})
    assert _mine(root) == []


def test_split_file_and_shadowing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = _project(tmp_path, monkeypatch, {
        "agents/a/settings.yaml": "shell:\n  enabled: true\n",
        "agents/a/shell_policy.yaml": "enabeld: true\n",
        "agents/b/websearch_policy.yaml": "enabled: [1]\n",
    })
    issues = _mine(root)
    split = [i for i in issues if i.file.endswith("shell_policy.yaml")]
    assert {(i.severity, i.path) for i in split} == {("error", "enabeld"), ("warning", "")}
    assert any(i.effect == E.SHADOWED for i in split)
    ws = [i for i in issues if i.file.endswith("websearch_policy.yaml")]
    assert [(i.path, i.effect) for i in ws] == [("enabled", E.FAILS)]


def test_layer_settings(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = _project(tmp_path, monkeypatch, {"settings.yaml": (
        "resources:\n  subagents:\n    max_parallel: x\n"
        "security:\n  fs_deny_path: [a]\n"
        "skils: {}\n"
    )})
    got = _by_path(_mine(root))
    assert got["resources.subagents.max_parallel"].effect == E.RESOURCES_FAIL
    assert got["security.fs_deny_path"].effect == E.IGNORED
    assert got["skils"].message == "unknown section"


def test_registry(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = _project(tmp_path, monkeypatch, {"agents/registry.yaml": "default: nope\n"})
    (i,) = _mine(root)
    assert (i.severity, i.path, i.effect) == ("warning", "default", E.REGISTRY_FALLBACK)
    root2 = _project(tmp_path / "two", monkeypatch, {"agents/registry.yaml": "default: 7\n"})
    errs = [i for i in _mine(root2) if i.severity == "error"]
    assert [(i.path, i.effect) for i in errs] == [("default", E.REGISTRY_DEFAULT)]


def test_flavour(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = _project(tmp_path, monkeypatch, {"flavours/f/flavour.yaml": (
        "nmae: f\nagents: [default, ghost]\n"
        "shared_policies:\n  shel_policy.yaml: {enabled: true}\n  shell_policy.yaml: {timeout_s: soon}\n"
    )})
    got = _by_path(_mine(root))
    assert got["nmae"].effect == E.IGNORED
    assert got["shared_policies.shel_policy.yaml"].effect == E.OVERLAY_IGNORED
    assert got["shared_policies.shell_policy.yaml.timeout_s"].effect == E.OVERLAY_VALUE
    assert (got["agents"].severity, got["agents"].effect) == ("warning", E.FLAVOUR_AGENT)


def test_untrusted_project_warns(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = _project(tmp_path, monkeypatch, {
        "agents/a/settings.yaml": "permissions:\n  default_action: allow\n",
        "agents/a/hooks.yaml": "hooks: []\n",
    })
    warn = [i for i in _mine(root) if i.severity == "warning"]
    assert {i.effect for i in warn} == {E.UNTRUSTED} and len(warn) == 2


def test_read_only(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = _project(tmp_path, monkeypatch, {"agents/a/settings.yaml": "shell:\n  enabeld: true\n"})

    def tree() -> dict[str, str]:
        return {str(p): hashlib.sha256(p.read_bytes()).hexdigest() for p in tmp_path.rglob("*") if p.is_file()}

    before = tree()
    run_doctor()
    assert tree() == before


def test_nothing_on_stderr(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capfd: pytest.CaptureFixture[str]) -> None:
    _project(tmp_path, monkeypatch, {
        "agents/a/settings.yaml": "subagents:\n  max_parallel: 9\n  max_background: 1\nmodes:\n  enabled: [1]\n",
        "settings.yaml": "resources:\n  subagents:\n    max_parallel: 9\n    max_background: 1\n",
    })
    run_doctor()
    out = capfd.readouterr()
    assert (out.out, out.err) == ("", "")
```

Run: `uv run --no-sync pytest tests/test_config_doctor.py -q` → FAIL (`ImportError: cannot import name 'run_doctor'`).

`ZIRO_HOME` is already a per-test tmp dir (autouse fixture in `tests/conftest.py`), so the user layer is empty and the project is untrusted in every test.

- [ ] **Step 2: `effects.py`**

```python
"""What Ziro does at runtime about each kind of problem. Derived from the
loaders as of 2026-10-02 (see the spec's effect table); keep in step with them."""
from __future__ import annotations

IGNORED = "Ignored."
DEFAULT_USED = "Ignored; the default is used."
FAILS = "This agent's config fails to load."
PLUGINS_OFF = "Plugins are disabled for this agent."
MODES_OFF = "Execution modes are disabled for this agent."
SERVER_UNUSED = "This server is not used."
FILE_IGNORED = "File ignored."
AGENT_YAML = (
    "meta and persona use lower layers or defaults, plugins are disabled, "
    "and every other section of this agent fails to load."
)
LAYER_YAML = "Host settings (resources, security, skills, MCP catalog) fail to load."
RESOURCES_FAIL = "Host resource settings fail to load."
REGISTRY_DEFAULT = "Ignored; the default agent is 'default'."
REGISTRY_FALLBACK = "The first enabled agent is used instead."
FLAVOUR_YAML = "The flavour loads with defaults."
FLAVOUR_AGENT = "Not shown in this flavour."
OVERLAY_IGNORED = "Overlay ignored."
OVERLAY_VALUE = "Ignored; the agent's own value applies."
UNTRUSTED = "Ignored until this project is trusted."
SHADOWED = "Not read: settings.yaml in the same folder defines this section."
THEME_SKIPPED = "Theme skipped."
THEME_COLOUR = "The built-in Ziro colour is used for this slot."

# Sections whose loaders drop an invalid value instead of raising.
_LENIENT = frozenset({"meta", "persona", "tools", "mcp"})


def section_effect(section: str, inner: tuple[str | int, ...], *, unknown_key: bool) -> str:
    """Effect of a problem in an agent section. ``inner`` is the location inside it."""
    if section == "plugins":
        return PLUGINS_OFF  # strict, unknown keys rejected: the gate fails closed
    if unknown_key:
        return IGNORED
    if section == "meta" and inner[:1] == ("retry",):
        return FAILS  # load_retry_config still raises
    if section in _LENIENT:
        return DEFAULT_USED
    if section == "modes":
        return MODES_OFF
    return FAILS


def split_yaml_effect(section: str) -> str:
    if section in ("meta", "persona"):
        return "Ignored; lower layers or defaults are used."
    if section == "plugins":
        return PLUGINS_OFF
    return FAILS


def layer_effect(section: str, *, unknown_key: bool) -> str:
    if unknown_key:
        return IGNORED
    return RESOURCES_FAIL if section == "resources" else DEFAULT_USED
```

Before writing it, re-read each loader in `core/config.py`, `guardrails/policy_loader.py`, `core/resources.py`, `core/agent_profiles.py` and confirm the table: lenient = `meta` (except `retry`), `persona`, `tools`, `mcp`; `plugins` fails closed; `modes` disables; every other agent section and layer `resources` raise; layer `security`, `skills`, `mcp` are lenient. If any differs, fix the table and record a ruling.

- [ ] **Step 3: `discover.py`**

```python
"""Find every config file Ziro reads, across the layers, most specific first."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Literal

import yaml

from ziro.core.settings_io import SECTION_MAP

Kind = Literal["layer", "agent", "split", "registry", "flavour"]


@dataclass(frozen=True)
class ConfigFile:
    kind: Kind
    path: Path
    layer: str  # "project" | "user" | "bundled"
    section: str | None = None  # split files
    untrusted: bool = False  # in a project layer that is not trusted
    shadowed: bool = False  # split file whose section the same folder's settings.yaml defines


def _sections_in(path: Path) -> set[str]:
    try:
        doc = yaml.safe_load(path.read_text(encoding="utf-8")) if path.is_file() else None
    except (OSError, ValueError, yaml.YAMLError):
        return set()
    return {k for k, v in doc.items() if isinstance(v, dict)} if isinstance(doc, dict) else set()


def discover() -> tuple[list[ConfigFile], set[str]]:
    """``(files, agent ids)``. Agent ids are every agent folder in any layer,
    the same set ``all_agent_profiles`` enumerates."""
    from ziro.core.agent_profiles import _agents_root, _flavours_root, _untrusted_project_ziro
    from ziro.core.paths import PACKAGE_ROOT, project_config_dir, resolve_config_layers

    untrusted = _untrusted_project_ziro()
    project = project_config_dir()
    files: list[ConfigFile] = []
    agents: set[str] = set()
    for layer in resolve_config_layers():
        if layer == PACKAGE_ROOT:
            name = "bundled"
        elif project is not None and layer.resolve() == project.resolve():
            name = "project"
        else:
            name = "user"
        risky = untrusted is not None and layer.resolve() == untrusted.resolve()

        def add(kind: Kind, path: Path, section: str | None = None, shadowed: bool = False) -> None:
            if path.is_file():
                files.append(ConfigFile(kind, path, name, section, risky, shadowed))

        add("layer", layer / "settings.yaml")
        for fname, section in sorted(SECTION_MAP.items()):
            add("split", layer / fname, section)
        aroot = _agents_root(layer)
        add("registry", aroot / "registry.yaml")
        if aroot.is_dir():
            for d in sorted(aroot.iterdir()):
                if not d.is_dir() or d.name.startswith((".", "_")):
                    continue
                agents.add(d.name)
                defined = _sections_in(d / "settings.yaml")
                add("agent", d / "settings.yaml")
                for fname, section in sorted(SECTION_MAP.items()):
                    add("split", d / fname, section, shadowed=section in defined)
        froot = _flavours_root(layer)
        if froot.is_dir():
            for d in sorted(froot.iterdir()):
                add("flavour", d / "flavour.yaml")
    return files, agents
```

- [ ] **Step 4: `checks.py`**

```python
"""One check per kind of config file, plus the cross-file checks."""
from __future__ import annotations

import copy
from collections.abc import Callable, Sequence

import yaml

from ziro.config_doctor import effects as E
from ziro.config_doctor.discover import ConfigFile
from ziro.config_doctor.locate import Parsed, error_line, parse, resolve
from ziro.config_doctor.report import Issue, Severity
from ziro.config_doctor.validate import strict_problems, with_backend_types


def _issue(f: ConfigFile, parsed: Parsed | None, loc: Sequence[str | int], severity: Severity,
           message: str, effect: str) -> Issue:
    line, path = resolve(parsed, loc) if parsed is not None else (None, "")
    return Issue(str(f.path), line, f.layer, severity, path, message, effect)


def _load(f: ConfigFile, yaml_effect: str, not_mapping: str) -> tuple[Parsed | None, list[Issue]]:
    """``(parsed, [])`` for a usable mapping or an empty file (``parsed.data`` None),
    ``(None, [issue])`` otherwise."""
    try:
        parsed = parse(f.path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:  # ValueError: not UTF-8
        return None, [Issue(str(f.path), None, f.layer, "error", "", f"cannot read: {exc}", yaml_effect)]
    except yaml.YAMLError as exc:
        problem = getattr(exc, "problem", None) or str(exc)
        return None, [Issue(str(f.path), error_line(exc), f.layer, "error", "", f"YAML syntax error: {problem}", yaml_effect)]
    if parsed.data is not None and not isinstance(parsed.data, dict):
        msg = f"expected a mapping, got {type(parsed.data).__name__}"
        return None, [Issue(str(f.path), 1, f.layer, "error", "", msg, not_mapping)]
    return parsed, []


def _drop_unusable_servers(f: ConfigFile, parsed: Parsed, doc: dict, prefix: tuple[str, ...]) -> list[Issue]:
    """Report MCP servers the loader removes whole, and remove them from ``doc``
    (a copy) so their fields are not reported again."""
    from ziro.tools.mcp_models import _unusable

    node: object = doc
    for key in prefix:
        node = node.get(key) if isinstance(node, dict) else None
    servers = node.get("servers") if isinstance(node, dict) else None
    if not isinstance(servers, dict):
        return []
    out: list[Issue] = []
    for name in list(servers):
        entry = servers[name]
        reason = _unusable(entry) if isinstance(entry, dict) else None
        if reason:
            out.append(_issue(f, parsed, (*prefix, "servers", name), "error", reason, E.SERVER_UNUSED))
            del servers[name]
    return out


def check_agent(f: ConfigFile, agents: set[str]) -> list[Issue]:
    from ziro.core.trust import DANGEROUS_SECTIONS
    from ziro.schemas.settings import AgentSettings

    parsed, issues = _load(f, E.AGENT_YAML, E.FILE_IGNORED)
    if parsed is None or parsed.data is None:
        return issues
    doc = copy.deepcopy(parsed.data)
    assert isinstance(doc, dict)
    issues += _drop_unusable_servers(f, parsed, doc, ("mcp",))
    if "guardrails" in doc:
        doc["guardrails"] = with_backend_types(doc["guardrails"])
    for p in strict_problems(AgentSettings, doc):
        section = str(p.loc[0]) if p.loc else ""
        if len(p.loc) == 1 and p.unknown_key:
            issues.append(_issue(f, parsed, p.loc, "error", "unknown section", E.IGNORED))
        else:
            effect = E.section_effect(section, p.loc[1:], unknown_key=p.unknown_key)
            issues.append(_issue(f, parsed, p.loc, "error", p.message, effect))
    if f.untrusted:
        for section in sorted(DANGEROUS_SECTIONS & set(doc)):
            issues.append(_issue(f, parsed, (section,), "warning",
                                 f"{section} in an untrusted project", E.UNTRUSTED))
    return issues


def check_split(f: ConfigFile, agents: set[str]) -> list[Issue]:
    from ziro.core.trust import DANGEROUS_PROJECT_FILES
    from ziro.schemas.sections import section_model

    assert f.section is not None
    not_mapping = E.PLUGINS_OFF if f.section == "plugins" else E.FILE_IGNORED
    parsed, issues = _load(f, E.split_yaml_effect(f.section), not_mapping)
    if parsed is not None and parsed.data is not None:
        data = copy.deepcopy(parsed.data)
        assert isinstance(data, dict)
        if f.section == "mcp":
            issues += _drop_unusable_servers(f, parsed, data, ())
        checked = with_backend_types(data) if f.section == "guardrails" else data
        for p in strict_problems(section_model(f.section), checked):
            effect = E.section_effect(f.section, p.loc, unknown_key=p.unknown_key)
            issues.append(_issue(f, parsed, p.loc, "error", p.message, effect))
    if f.shadowed:
        issues.append(Issue(str(f.path), None, f.layer, "warning", "",
                            f"settings.yaml in this folder has a {f.section} section", E.SHADOWED))
    if f.untrusted and f.path.name in DANGEROUS_PROJECT_FILES | {"hooks.yaml"}:
        issues.append(Issue(str(f.path), None, f.layer, "warning", "",
                            f"{f.path.name} in an untrusted project", E.UNTRUSTED))
    return issues


def check_layer(f: ConfigFile, agents: set[str]) -> list[Issue]:
    from ziro.schemas.settings import LayerSettings

    parsed, issues = _load(f, E.LAYER_YAML, E.FILE_IGNORED)
    if parsed is None or parsed.data is None:
        return issues
    doc = copy.deepcopy(parsed.data)
    assert isinstance(doc, dict)
    issues += _drop_unusable_servers(f, parsed, doc, ("mcp",))
    for p in strict_problems(LayerSettings, doc):
        section = str(p.loc[0]) if p.loc else ""
        if len(p.loc) == 1 and p.unknown_key:
            issues.append(_issue(f, parsed, p.loc, "error", "unknown section", E.IGNORED))
        else:
            issues.append(_issue(f, parsed, p.loc, "error", p.message,
                                 E.layer_effect(section, unknown_key=p.unknown_key)))
    if f.untrusted:
        for section in ("mcp", "skills"):
            if section in doc:
                issues.append(_issue(f, parsed, (section,), "warning",
                                     f"{section} in an untrusted project", E.UNTRUSTED))
    return issues


def check_registry(f: ConfigFile, agents: set[str]) -> list[Issue]:
    from ziro.core.agent_models import RegistrySpec

    parsed, issues = _load(f, E.REGISTRY_DEFAULT, E.REGISTRY_DEFAULT)
    if parsed is None or parsed.data is None:
        return issues
    for p in strict_problems(RegistrySpec, parsed.data):
        effect = E.IGNORED if p.unknown_key else E.REGISTRY_DEFAULT
        issues.append(_issue(f, parsed, p.loc, "error", p.message, effect))
    return issues


def check_flavour(f: ConfigFile, agents: set[str]) -> list[Issue]:
    from ziro.core.flavours import FlavourSpec
    from ziro.core.settings_io import SECTION_MAP
    from ziro.schemas.lenient import validate_lenient
    from ziro.schemas.sections import section_model

    parsed, issues = _load(f, E.FLAVOUR_YAML, E.FLAVOUR_YAML)
    if parsed is None or parsed.data is None:
        return issues
    data = parsed.data
    assert isinstance(data, dict)
    for p in strict_problems(FlavourSpec, data):
        issues.append(_issue(f, parsed, p.loc, "error", p.message,
                             E.IGNORED if p.unknown_key else E.DEFAULT_USED))
    for group in ("policies", "shared_policies"):
        overlays = data.get(group)
        if not isinstance(overlays, dict):
            continue
        for key, patch in overlays.items():
            fname = str(key).rpartition("/")[2]
            if str(key).count("/") > 1 or fname not in SECTION_MAP:
                issues.append(_issue(f, parsed, (group, key), "error", "unknown policy file", E.OVERLAY_IGNORED))
            elif not isinstance(patch, dict):
                issues.append(_issue(f, parsed, (group, key), "error", "expected a mapping", E.OVERLAY_IGNORED))
            else:
                section = SECTION_MAP[fname]
                checked = with_backend_types(patch) if section == "guardrails" else patch
                for p in strict_problems(section_model(section), checked):
                    issues.append(_issue(f, parsed, (group, key, *p.loc), "error", p.message, E.OVERLAY_VALUE))
    spec = validate_lenient(FlavourSpec, data, source=str(f.path))
    missing = [a for a in spec.agents if a not in agents]
    if missing:
        issues.append(_issue(f, parsed, ("agents",), "warning",
                             f"no such agent: {', '.join(missing)}", E.FLAVOUR_AGENT))
    if (spec.default_agent or "default") not in agents:
        issues.append(_issue(f, parsed, ("default_agent",), "warning",
                             f"no such agent: {spec.default_agent or 'default'}", E.FLAVOUR_AGENT))
    return issues


def check_registry_default(f: ConfigFile, agents: set[str]) -> list[Issue]:
    """The effective registry (the most specific one) names an existing agent."""
    from ziro.core.agent_models import RegistrySpec
    from ziro.schemas.lenient import validate_lenient

    try:
        parsed = parse(f.path.read_text(encoding="utf-8"))
    except (OSError, ValueError, yaml.YAMLError):
        return []
    spec = validate_lenient(RegistrySpec, parsed.data, source=str(f.path))
    if spec.default in agents:
        return []
    return [_issue(f, parsed, ("default",), "warning",
                   f"no such agent: {spec.default}", E.REGISTRY_FALLBACK)]


CHECKS: dict[str, Callable[[ConfigFile, set[str]], list[Issue]]] = {
    "agent": check_agent,
    "split": check_split,
    "layer": check_layer,
    "registry": check_registry,
    "flavour": check_flavour,
}
```

- [ ] **Step 5: `run_doctor`**

Add to `__init__.py` (and `"run_doctor"` to `__all__`):

```python
import contextlib
import logging
from collections.abc import Callable, Iterable, Iterator


@contextlib.contextmanager
def _quiet() -> Iterator[None]:
    # Validators log (loguru and stdlib) while the doctor checks; the report is
    # the only output.
    from loguru import logger as loguru_logger

    logging.disable(logging.CRITICAL)
    loguru_logger.disable("ziro")
    try:
        yield
    finally:
        logging.disable(logging.NOTSET)
        loguru_logger.enable("ziro")


def run_doctor(*, extra_checks: Iterable[Callable[[], tuple[int, list[Issue]]]] = ()) -> Report:
    """Check every config file Ziro reads. ``extra_checks`` each return
    ``(files checked, issues)`` (the CLI adds themes, which live in ``app/``)."""
    from ziro.config_doctor.checks import CHECKS, check_registry_default
    from ziro.config_doctor.discover import discover

    with _quiet():
        files, agents = discover()
        report = Report(files_checked=len(files))
        for f in files:
            report.issues += CHECKS[f.kind](f, agents)
        registry = next((f for f in files if f.kind == "registry"), None)
        if registry is not None:
            report.issues += check_registry_default(registry, agents)
        for check in extra_checks:
            count, issues = check()
            report.files_checked += count
            report.issues += issues
    return report
```

- [ ] **Step 6: Run tests and mypy, commit**

Run: `uv run --no-sync pytest tests/test_config_doctor.py tests/test_config_doctor_core.py -q` → PASS. `uv run --no-sync mypy .` → clean.

If `test_bundled_and_repo_config_clean` reports issues, read each: a real problem in a bundled file is a finding (fix the file, record it in the ledger); a false positive means the check disagrees with the runtime (fix the check, add a test for that input).

```bash
git add packages/ziro-core/src/ziro/config_doctor tests/test_config_doctor.py
git commit -m "feat(config): config doctor engine: discovery, checks and runtime effects"
```

---

### Task 4: `ziro config doctor` CLI and themes

**Files:**
- Create: `app/cli/config.py`
- Modify: `app/main.py` (dispatch, next to `schema`)
- Modify: `AGENTS.md`
- Test: `tests/test_config_doctor_cli.py`

**Interfaces:**
- Consumes: `run_doctor`, `Issue`, `Report`, `parse`, `error_line`, `resolve`, `strict_problems` (`ziro.config_doctor`); `PaletteModel`, `_SLOTS`, `BUNDLED_THEMES`, `HOME_THEMES`, `PROJECT_ROOT` (`app.tui.theme`).
- Produces: `main(argv: list[str] | None = None) -> int`; `check_themes() -> tuple[int, list[Issue]]`; `render(report: Report) -> str`.

- [ ] **Step 1: Failing tests**

```python
"""`ziro config doctor` command."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.cli import config as cli
from ziro.config_doctor import effects as E


def _project(tmp_path: Path, files: dict[str, str]) -> Path:
    root = tmp_path / "proj"
    (root / ".ziro").mkdir(parents=True)
    for rel, body in files.items():
        p = root / ".ziro" / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(body, encoding="utf-8")
    return root


def test_usage(capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main([]) == 2


def test_clean_project_exits_0(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    root = _project(tmp_path, {})
    assert cli.main(["doctor", "--project", str(root)]) == 0
    assert "no problems found" in capsys.readouterr().out


def test_errors_exit_1_and_render(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    root = _project(tmp_path, {"agents/a/settings.yaml": "shell:\n  enabeld: true\n"})
    assert cli.main(["doctor", "--project", str(root)]) == 1
    out = capsys.readouterr().out
    assert "settings.yaml  (project)" in out
    assert "error   line 2  shell.enabeld: unknown key. Ignored." in out
    assert "1 error" in out


def test_warnings_only_exit_0(tmp_path: Path) -> None:
    root = _project(tmp_path, {"agents/registry.yaml": "default: ghost\n"})
    assert cli.main(["doctor", "--project", str(root)]) == 0


def test_json(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    root = _project(tmp_path, {"agents/a/settings.yaml": "shell:\n  enabeld: true\n"})
    cli.main(["doctor", "--json", "--project", str(root)])
    j = json.loads(capsys.readouterr().out)
    assert j["errors"] == 1 and j["issues"][0]["path"] == "shell.enabeld"
    assert set(j["issues"][0]) == {"file", "line", "layer", "severity", "path", "message", "effect"}


def test_relative_project_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _project(tmp_path, {})
    monkeypatch.chdir(tmp_path)
    assert cli.main(["doctor", "--project", "proj"]) == 0


def test_project_without_ziro_dir(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["doctor", "--project", str(tmp_path)]) == 2
    assert ".ziro" in capsys.readouterr().err


def test_outside_a_project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("ZIRO_PROJECT", raising=False)
    monkeypatch.delenv("ZIRO_WORKSPACE", raising=False)
    assert cli.main(["doctor"]) == 0


SLOTS = "".join(f"{s}: '#000000'\n" for s in ("background", "surface", "panel", "foreground",
                                               "primary", "secondary", "muted", "error"))


def test_themes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import app.tui.theme as T

    home = tmp_path / "themes"
    home.mkdir()
    (home / "ok.yaml").write_text(SLOTS, encoding="utf-8")
    (home / "colour.yaml").write_text(SLOTS.replace("primary: '#000000'", "primary: nope"), encoding="utf-8")
    (home / "missing.yaml").write_text("name: m\n", encoding="utf-8")
    (home / "typo.yaml").write_text(SLOTS + "primry: '#fff'\n", encoding="utf-8")
    monkeypatch.setattr(T, "HOME_THEMES", home)
    count, issues = cli.check_themes()
    mine = {(Path(i.file).name, i.path, i.effect) for i in issues if Path(i.file).parent == home}
    assert ("colour.yaml", "primary", E.THEME_COLOUR) in mine
    assert ("missing.yaml", "background", E.THEME_SKIPPED) in mine
    assert ("typo.yaml", "primry", E.IGNORED) in mine
    assert not any(n == "ok.yaml" for n, _, _ in mine)
    assert count >= 4


def test_bundled_themes_clean() -> None:
    _, issues = cli.check_themes()
    import app.tui.theme as T

    assert [i for i in issues if Path(i.file).parent == T.BUNDLED_THEMES] == []


def test_main_dispatch(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    import app.main as m

    root = _project(tmp_path, {})
    monkeypatch.setattr("sys.argv", ["ziro", "config", "doctor", "--project", str(root)])
    with pytest.raises(SystemExit) as exc:
        m.main()
    assert exc.value.code == 0
```

Run: `uv run --no-sync pytest tests/test_config_doctor_cli.py -q` → FAIL (`ModuleNotFoundError: app.cli.config`).

- [ ] **Step 2: `app/cli/config.py`**

```python
"""``ziro config doctor``: find and explain problems in Ziro's config files.

The engine is ``ziro.config_doctor``; this adds the theme check (themes live in
``app/``), the report renderer and the exit code (0 clean or warnings only,
1 on any error, 2 on a usage error).
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from ziro.config_doctor import Issue, Report, error_line, parse, resolve, run_doctor, strict_problems
from ziro.config_doctor import effects as E


def _theme_issues(path: Path, layer: str) -> list[Issue]:
    from app.tui.theme import _SLOTS, PaletteModel
    import yaml

    def issue(line: int | None, where: str, message: str, effect: str) -> Issue:
        return Issue(str(path), line, layer, "error", where, message, effect)

    try:
        parsed = parse(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return [issue(None, "", f"cannot read: {exc}", E.THEME_SKIPPED)]
    except yaml.YAMLError as exc:
        return [issue(error_line(exc), "", f"YAML syntax error: {getattr(exc, 'problem', None) or exc}", E.THEME_SKIPPED)]
    data = parsed.data or {}
    if not isinstance(data, dict):
        return [issue(1, "", f"expected a mapping, got {type(data).__name__}", E.THEME_SKIPPED)]
    missing = [s for s in _SLOTS if not data.get(s)]
    if missing:
        return [issue(None, s, "missing colour slot", E.THEME_SKIPPED) for s in missing]
    out: list[Issue] = []
    for p in strict_problems(PaletteModel, data):
        line, where = resolve(parsed, p.loc)
        slot = p.loc[0] if p.loc else ""
        effect = E.IGNORED if p.unknown_key else (E.THEME_COLOUR if slot in _SLOTS else E.DEFAULT_USED)
        out.append(issue(line, where, p.message, effect))
    return out


def check_themes() -> tuple[int, list[Issue]]:
    import app.tui.theme as T

    count, issues = 0, []
    for root, layer in ((T.BUNDLED_THEMES, "bundled"), (T.PROJECT_ROOT / "themes", "project"), (T.HOME_THEMES, "user")):
        if not root.is_dir():
            continue
        for f in sorted(root.glob("*.yaml")):
            count += 1
            issues += _theme_issues(f, layer)
    return count, issues


def _display(path: str) -> str:
    p = Path(path)
    for base, label in ((Path.cwd(), ""), (Path.home(), "~/")):
        try:
            return label + p.relative_to(base).as_posix()
        except ValueError:
            continue
    return p.as_posix()


def render(report: Report) -> str:
    lines: list[str] = []
    order = {"error": 0, "warning": 1}
    files: dict[str, list[Issue]] = {}
    for i in report.issues:
        files.setdefault(i.file, []).append(i)
    for file, issues in files.items():
        lines.append(f"{_display(file)}  ({issues[0].layer})")
        for i in sorted(issues, key=lambda i: (order[i.severity], i.line or 0)):
            where = f"line {i.line}" if i.line else "file"
            subject = f"{i.path}: " if i.path else ""
            lines.append(f"  {i.severity:<7} {where:<7} {subject}{i.message}. {i.effect}")
    if not report.issues:
        lines.append(f"{report.files_checked} files checked: no problems found.")
    else:
        e, w = report.errors, report.warnings
        lines.append("")
        lines.append(
            f"{report.files_checked} files checked: {e} error{'s' if e != 1 else ''}, "
            f"{w} warning{'s' if w != 1 else ''}."
        )
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="ziro config", description="Check Ziro's config files.")
    sub = parser.add_subparsers(dest="command")
    doctor = sub.add_parser("doctor", help="find problems in every config file Ziro reads")
    doctor.add_argument("--json", action="store_true", help="print the report as JSON")
    doctor.add_argument("--project", type=Path, help="check the project at this directory")
    args = parser.parse_args(argv)
    if args.command != "doctor":
        parser.print_usage(sys.stderr)
        return 2
    if args.project is not None:
        project = args.project.resolve()
        if not (project / ".ziro").is_dir():
            print(f"{project} has no .ziro folder (run `ziro init` there first).", file=sys.stderr)
            return 2
        os.environ["ZIRO_PROJECT"] = os.environ["ZIRO_WORKSPACE"] = str(project)
    report = run_doctor(extra_checks=[check_themes])
    print(json.dumps(report.to_json(), indent=2) if args.json else render(report))
    return 1 if report.has_errors else 0
```

Note `--project` sets the variables for the rest of the process; tests that call `main` with `--project` must not leak them. Add an autouse fixture at the top of the test file:

```python
@pytest.fixture(autouse=True)
def _restore_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for var in ("ZIRO_PROJECT", "ZIRO_WORKSPACE"):
        monkeypatch.delenv(var, raising=False)
```

(monkeypatch restores the original values after each test, including ones `main` set.)

- [ ] **Step 3: Dispatch**

In `app/main.py`, after the `schema` branch:

```python
    if argv and argv[0] == "config":
        from app.cli.config import main as config_main

        raise SystemExit(config_main(argv[1:]))
```

Check how the `schema` branch is written and mirror it exactly (import placement, `SystemExit`).

- [ ] **Step 4: Docs**

`AGENTS.md`, in the Commands block after the `ziro upgrade` line:

```
ziro config doctor [--json] [--project DIR]   # every problem in every config file Ziro reads (exit 1 on errors)
```

and in the "Config JSON Schemas" bullet, at its end: "`ziro config doctor` (`ziro/config_doctor/`) validates every config file with the same models, strict about unknown keys, and states each problem's runtime effect; its effect table (`effects.py`) must change with the loaders."

- [ ] **Step 5: Full verification and commit**

Run: `uv run --no-sync pytest tests/test_config_doctor_cli.py tests/test_config_doctor.py tests/test_config_doctor_core.py -q` → PASS.
Run: `uv run --no-sync pytest tests -q --ignore=tests/e2e -n 4` → PASS. `uv run --no-sync mypy .` → clean.
Run by hand: `uv run --no-sync ziro config doctor` (repo root) → `no problems found`, exit 0; with a typo added to a scratch project → the issue and exit 1.

```bash
git add app/cli/config.py app/main.py AGENTS.md tests/test_config_doctor_cli.py
git commit -m "feat(cli): ziro config doctor"
```
