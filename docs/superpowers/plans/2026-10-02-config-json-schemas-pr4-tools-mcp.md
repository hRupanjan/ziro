# Config JSON Schemas, PR 4 (`tools`, `mcp` selector, `mcp` catalog) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** The per-agent `tools` and `mcp` sections and the layer-root `mcp.servers` catalog are read through Pydantic models, and their published schemas flag a misspelled key, including one inside an MCP server entry.

**Architecture:** `ToolPolicy` joins `ziro/core/agent_models.py`. `ziro/tools/mcp_models.py` gains the server-entry models (a union discriminated on `transport`), `McpSelector` (per-agent) and `McpCatalog` (layer root), plus `server_dicts()`, which turns validated entries back into the plain dicts the MCP runtime (client, manager, plugin merge, SDK) already consumes. `load_tool_policy()` returns `ToolPolicy`; `load_mcp_config()` returns `McpSelector`; `resolve_agent_mcp()` and `load_mcp_catalog()` keep returning dicts. Every config value goes through `validate_lenient`; the runtime MCP shape does not change.

**Tech Stack:** Python 3.11, Pydantic 2.13, PyYAML, stdlib `logging`, pytest, jsonschema (test only).

**Spec:** `docs/superpowers/specs/2026-10-01-config-json-schemas-design.md` (rollout PR 4 of 6; sections 1 "Dynamic maps" and 3).

## Global Constraints

- Invariant: every config that loads today loads to the same values afterwards. The only intended differences are listed under "Intentional differences" and nowhere else.
- YAML syntax errors in `tools` / `mcp` files keep raising, as today. Unlike persona (PR 3), skipping a broken layer here could loosen policy: a project `deny` or `denylist` would vanish and a lower layer's server or tool would come back.
- Invalid values fall back to their default with a `ziro.config` warning (`validate_lenient`). Warnings never go to stdout or stderr.
- Restrictive lists (`tools.denylist`, server `allowlist`, selector `deny`) also accept a single string as a one-item list and `null` as empty. Dropping a bad restrictive list would widen access, so it is coerced, never dropped.
- An MCP server entry whose `auth` is present but invalid is removed whole, with a warning (fail closed). It must never connect without the auth it asked for.
- The runtime server shape stays a plain `dict`: `server_dicts()` dumps with `exclude_unset=True`, so a model default is never written into an entry (a partial layer overlay stays partial).
- `${VAR}` interpolation runs before validation, exactly where it runs today, and still covers only `args`, `url`, `env`, `headers`, `command`.
- `AgentSpec.mcp_servers` (public SDK type `dict[str, dict]`) does not change.
- Runtime models stay `extra="ignore"`; only the published schema is closed. `v1` additive-only. After changing a model run `uv run --no-sync ziro schema --write` and commit.
- ziro-core never imports `app`. No em-dashes in user-facing text (Field descriptions included).
- Keep `uv run --no-sync mypy .` green. Use `uv run --no-sync` for every command. pytest serially or `-n 4` at most.

### Intentional differences

| Input | Before | After |
|---|---|---|
| `tools.core_tools: null`, `search_k: null`, `max_active: "x"` | crash at graph build | default (`[]`, `5`, `20`) plus a warning |
| `tools.search_k: "5"`, a budget `"5"` | crash (str vs int) | `5` |
| `tools.denylist: web_fetch` (one string) | a set of characters, so nothing denied | `["web_fetch"]` |
| server `allowlist: search` (one string) | a set of characters, so zero tools exposed | `["search"]` |
| selector `deny: github*` (one string) | iterated per character, so nothing denied | `["github*"]` |
| server entry that is not a mapping, or `transport: grpc` | `McpManager` crashes building its status table | entry removed plus a warning |
| server `env` / `headers` value that is not a string (`PORT: 8080`) | spawn or request crash | that value removed plus a warning |
| server `auth` with any invalid field (`scopes: x`, no `client_id`) | connect error at connect time | server removed at load, plus a warning |
| server `auth` that is not OAuth (`{type: bearer, token: t}`) | auth ignored, connected with headers only | server removed at load, plus a warning |
| server `auth` without `type` (`{client_id: c}`) | auth ignored, connected unauthenticated | treated as OAuth (`type: oauth` written into the entry) |
| restrictive list with non-string items or a mapping (`allowlist: [1]`, `{search: true}`, `5`) | a set of those items/keys, or a crash | items as strings / mapping keys (still fails closed; nothing is dropped) |
| stdio `args` with a number (`["--port", 8080]`) or one string | server skipped at connect | `["--port", "8080"]` / `["--flag"]` |
| stdio `args` that is a mapping or null | server skipped at connect | server removed at load, plus a warning |
| selector `enable: "*"` (one string) | iterated per character (`*` matched every server) | `["*"]` (same match) |
| an unknown key inside a server entry | carried in the dict, never read | dropped (the schema flags it) |

## Review Focus

1. **A project layer that only overlays `servers: {github-pat: {enabled: false}}`** onto a bundled full entry. Expected: the merged entry validates at runtime, keeps the bundled `url` / `headers`, and the overlay file alone is accepted by the published schema. Pinned in Task 3 (`test_partial_server_overlay_keeps_lower_layer`) and Task 4 (`test_server_overlay_without_transport_validates`).
2. **`auth:` present but missing `client_id`.** Expected: the server is not connected at all (removed, warning), never connected unauthenticated. Pinned in Task 1 (`test_invalid_auth_removes_server`).
3. **`allowlist: search` as a bare string.** Expected: only `search` is exposed, not every tool. Pinned in Task 1 (`test_restrictive_lists_accept_one_string`).
4. **`timeout_s: ${MCP_TIMEOUT}` and `enabled: ${GH_ON}`.** Expected: the schema accepts the token; at runtime `enabled` stays truthy and `timeout_s` resolves exactly as today. Pinned in Task 1 (`test_env_tokens_pass_through`) and Task 4 (`test_env_token_in_non_string_field`).
5. **`tools.denylist: null`.** Expected: empty, no warning (it was valid before). Pinned in Task 1 (`test_tool_policy_coercions`).

---

## File structure

| Path | Responsibility |
|---|---|
| `packages/ziro-core/src/ziro/core/agent_models.py` (modify) | `ToolPolicy`, `_StrList` |
| `packages/ziro-core/src/ziro/tools/mcp_models.py` (modify) | `StdioServer`, `SseServer`, `HttpServer`, `WebsocketServer`, `McpServerSpec`, `McpSelector`, `McpCatalog`, `validate_mcp`, `server_dicts` |
| `packages/ziro-core/src/ziro/core/config.py:173-241` (modify) | `load_mcp_config` returns `McpSelector`; `load_tool_policy` returns `ToolPolicy` |
| `packages/ziro-core/src/ziro/core/agent_profiles.py:314-340` (modify) | `load_tool_policy` / `load_mcp_config` types; agent.md branch |
| `packages/ziro-core/src/ziro/tools/mcp_catalog.py` (modify) | catalog and resolver on the models |
| `packages/ziro-core/src/ziro/tools/mcp_client.py:266-270` (modify) | default-path load returns runtime dicts |
| `packages/ziro-core/src/ziro/profiles/__init__.py`, `profiles/spec_profile.py` (modify) | folder and SDK profiles |
| `packages/ziro-core/src/ziro/graph/graph.py:319-424`, `subagents/orchestrator.py:129-141`, `subagents/tool.py:54`, `runtime/runner.py:611`, `app/commands/session.py:325` (modify) | `ToolPolicy` by attribute |
| `app/commands/builtins.py:929`, `app/commands/session.py:399,529`, `queue/worker.py:245` (modify) | see Task 3 Step 6 |
| `packages/ziro-core/src/ziro/schemas/settings.py`, `schemas/build.py` (modify) | typed `tools`, `mcp` (agent and layer) |
| `apps/web/public/schemas/v1/*.json` (regenerate) | published schemas |
| `AGENTS.md` (modify) | the typed-sections sentence |
| `tests/test_tool_mcp_models.py`, `tests/test_tool_policy_loader.py`, `tests/test_mcp_loader.py` (create) | new tests |
| about 15 existing test files (modify) | fakes return the models (Task 2 Step 6, Task 3 Step 8) |

---

### Task 1: The models

**Files:**
- Modify: `packages/ziro-core/src/ziro/core/agent_models.py`
- Modify: `packages/ziro-core/src/ziro/tools/mcp_models.py`
- Test: `tests/test_tool_mcp_models.py`

**Interfaces:**
- Consumes: `validate_lenient`, `logger` (`ziro.schemas.lenient`); `OAuthConfig` (already in `mcp_models.py`).
- Produces:
  - `ToolPolicy(core_tools: list[str] = [], search_k: int = 5, max_active: int = 20, denylist: list[str] = [], soft_tool_round_budget: int | None = None, hard_tool_round_budget: int | None = None)` in `ziro.core.agent_models`
  - `_StrList` in `ziro.core.agent_models`: `Annotated[list[str], BeforeValidator]` mapping `None` to `[]` and a `str` to `[str]`
  - In `ziro.tools.mcp_models`: `McpServerSpec` (discriminated union of `StdioServer | SseServer | HttpServer | WebsocketServer`, missing `transport` read as `stdio`), `McpSelector(enable: list[str] | None = None, deny: list[str] = [], servers: dict[str, McpServerSpec] = {})`, `McpCatalog(servers: dict[str, McpServerSpec] = {})`, `validate_mcp(model: type[M], data: object, *, source: str) -> M`, `server_dicts(servers: dict[str, McpServerSpec]) -> dict[str, dict[str, object]]`

- [ ] **Step 1: Write the failing test**

Create `tests/test_tool_mcp_models.py`:

```python
"""ToolPolicy / MCP server models: coercions equal to the old dict reads."""
from __future__ import annotations

import logging

import pytest

from ziro.core.agent_models import ToolPolicy
from ziro.schemas.lenient import validate_lenient
from ziro.tools.mcp_models import McpCatalog, McpSelector, server_dicts, validate_mcp


def _messages(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [r.getMessage() for r in caplog.records if r.name == "ziro.config"]


def test_tool_policy_defaults() -> None:
    p = ToolPolicy()
    assert (p.core_tools, p.search_k, p.max_active, p.denylist) == ([], 5, 20, [])
    assert (p.soft_tool_round_budget, p.hard_tool_round_budget) == (None, None)


def test_tool_policy_coercions(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.WARNING, logger="ziro.config"):
        p = validate_lenient(
            ToolPolicy,
            {"search_k": "7", "denylist": None, "soft_tool_round_budget": "3", "x": 1},
            source="t",
        )
    assert (p.search_k, p.denylist, p.soft_tool_round_budget) == (7, [], 3)
    assert _messages(caplog) == []


def test_tool_policy_invalid_falls_back(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.WARNING, logger="ziro.config"):
        p = validate_lenient(ToolPolicy, {"core_tools": None, "max_active": "x"}, source="t")
    assert (p.core_tools, p.max_active) == ([], 20)
    assert len(_messages(caplog)) == 2


def test_restrictive_lists_accept_one_string() -> None:
    assert validate_lenient(ToolPolicy, {"denylist": "web_fetch"}, source="t").denylist == ["web_fetch"]
    sel = validate_mcp(
        McpSelector,
        {"deny": "gh*", "servers": {"s": {"command": "c", "allowlist": "search"}}},
        source="m",
    )
    assert sel.deny == ["gh*"]
    assert server_dicts(sel.servers)["s"]["allowlist"] == ["search"]


def test_missing_transport_is_stdio() -> None:
    sel = validate_mcp(McpSelector, {"servers": {"s": {"command": "npx", "args": ["x"]}}}, source="m")
    assert server_dicts(sel.servers) == {"s": {"transport": "stdio", "command": "npx", "args": ["x"]}}


def test_dump_keeps_only_what_was_written() -> None:
    raw = {"servers": {"g": {"transport": "streamable_http", "url": "u", "headers": {"A": "b"}}}}
    sel = validate_mcp(McpSelector, raw, source="m")
    assert server_dicts(sel.servers) == raw["servers"]


def test_partial_entry_stays_partial() -> None:
    # A layer overlay that only flips `enabled` must not gain defaults.
    sel = validate_mcp(McpSelector, {"servers": {"g": {"enabled": False}}}, source="m")
    assert server_dicts(sel.servers) == {"g": {"transport": "stdio", "enabled": False}}


@pytest.mark.parametrize(("value", "expected"), [(False, False), (0, True), ("false", True), (None, True)])
def test_enabled_matches_is_not_false(value: object, expected: bool) -> None:
    sel = validate_mcp(McpSelector, {"servers": {"s": {"command": "c", "enabled": value}}}, source="m")
    assert server_dicts(sel.servers)["s"]["enabled"] is expected


def test_env_tokens_pass_through() -> None:
    sel = validate_mcp(
        McpSelector,
        {"servers": {"s": {"command": "c", "timeout_s": "${T}", "enabled": "${ON}"}}},
        source="m",
    )
    d = server_dicts(sel.servers)["s"]
    assert (d["timeout_s"], d["enabled"]) == ("${T}", True)


def test_timeout_number_kept() -> None:
    sel = validate_mcp(McpSelector, {"servers": {"s": {"command": "c", "timeout_s": 30}}}, source="m")
    assert server_dicts(sel.servers)["s"]["timeout_s"] == 30


def test_bad_value_inside_entry_drops_only_that_value(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.WARNING, logger="ziro.config"):
        sel = validate_mcp(
            McpSelector,
            {"servers": {"s": {"transport": "sse", "url": "u", "headers": {"A": 1, "B": "ok"}}}},
            source="settings.yaml[mcp]",
        )
    assert server_dicts(sel.servers)["s"] == {"transport": "sse", "url": "u", "headers": {"B": "ok"}}
    assert len(_messages(caplog)) == 1


@pytest.mark.parametrize("entry", [["not", "a", "map"], {"transport": "grpc", "url": "u"}])
def test_bad_entry_removed(entry: object, caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.WARNING, logger="ziro.config"):
        sel = validate_mcp(
            McpSelector, {"servers": {"bad": entry, "ok": {"command": "c"}}}, source="m"
        )
    assert set(sel.servers) == {"ok"}
    assert len(_messages(caplog)) == 1


@pytest.mark.parametrize(
    "entry",
    [
        {"transport": "sse", "url": "u", "auth": {"type": "oauth"}},  # no client_id
        {"transport": "sse", "url": "u", "auth": "token"},
        {"command": "c", "auth": {"type": "oauth", "client_id": "x"}},  # stdio has no auth
    ],
)
def test_invalid_auth_removes_server(entry: dict, caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.WARNING, logger="ziro.config"):
        sel = validate_mcp(McpSelector, {"servers": {"s": entry}}, source="m")
    assert sel.servers == {}
    assert any("auth" in m for m in _messages(caplog))


def test_valid_auth_kept() -> None:
    entry = {"transport": "streamable_http", "url": "u", "auth": {"type": "oauth", "client_id": "x"}}
    sel = validate_mcp(McpSelector, {"servers": {"s": entry}}, source="m")
    assert server_dicts(sel.servers)["s"]["auth"] == {"type": "oauth", "client_id": "x"}


def test_selector_and_catalog_defaults() -> None:
    assert McpSelector() == validate_mcp(McpSelector, None, source="m")
    assert (McpSelector().enable, McpSelector().deny) == (None, [])
    assert McpCatalog().servers == {}
    assert validate_mcp(McpSelector, ["x"], source="m") == McpSelector()
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run --no-sync pytest tests/test_tool_mcp_models.py -q`
Expected: FAIL with `ImportError: cannot import name 'ToolPolicy'`

- [ ] **Step 3: `ToolPolicy`**

In `packages/ziro-core/src/ziro/core/agent_models.py`, change the docstring's first sentence to cover tools:

```python
"""Models for an agent's identity and tool config: the ``meta``, ``persona`` and
``tools`` sections of ``agents/<id>/settings.yaml`` (legacy ``meta.yaml`` /
``agent_config.yaml`` / ``tool_policy.yaml``) and the ``agents/registry.yaml``
manifest.
```

Add after `_Truthy`:

```python
def _str_list(value: object) -> object:
    # A restrictive list given as one string means that one entry. Before the
    # model it was iterated per character, which denied nothing.
    if value is None:
        return []
    return [value] if isinstance(value, str) else value


_StrList = Annotated[list[str], BeforeValidator(_str_list)]
```

Add after `PersonaConfig`:

```python
class ToolPolicy(BaseModel):
    """An agent's ``tools`` section: what is bound every turn and how discovery behaves."""

    core_tools: list[str] = Field(
        default_factory=list,
        description="Tools bound every turn: qualified names (rag:search_rag) or a whole "
        "namespace (rag or rag:*).",
    )
    search_k: int = Field(default=5, description="Results returned by search_tools.")
    max_active: int = Field(
        default=20, description="Most tools loaded at once; the oldest is unloaded first."
    )
    denylist: _StrList = Field(
        default_factory=list, description="Qualified tool names that discovery never offers."
    )
    soft_tool_round_budget: int | None = Field(
        default=None, description="Tool rounds in one turn before the agent is nudged to wrap up."
    )
    hard_tool_round_budget: int | None = Field(
        default=None, description="Tool rounds in one turn after which tools are withheld."
    )
```

- [ ] **Step 4: MCP models**

In `packages/ziro-core/src/ziro/tools/mcp_models.py`, replace the import block with:

```python
from __future__ import annotations

import copy
from collections.abc import Mapping
from typing import Annotated, Literal, TypeVar, Union

from pydantic import BaseModel, BeforeValidator, Field, StringConstraints, ValidationError

from ziro.core.agent_models import _StrList
from ziro.schemas.lenient import logger, validate_lenient
```

and append to the end of the file:

```python
# ``${VAR}`` is interpolated by the loader, so a non-string field may hold one.
EnvToken = Annotated[str, StringConstraints(pattern=r"^\$\{[A-Za-z_][A-Za-z0-9_]*\}$")]


def _is_not_false(value: object) -> bool:
    # The runtime reads ``enabled`` as ``value is not False``: 0 and "false" are on.
    return value is not False


class _ServerBase(BaseModel):
    enabled: Annotated[bool | EnvToken, BeforeValidator(_is_not_false)] = Field(
        default=True, description="false skips this server."
    )
    timeout_s: float | EnvToken | None = Field(
        default=None, description="Per-call timeout in seconds. Invalid or unset uses the default."
    )
    allowlist: _StrList | None = Field(
        default=None, description="Only these tool names from the server are exposed."
    )


class StdioServer(_ServerBase):
    transport: Literal["stdio"] = "stdio"
    command: str | None = Field(default=None, description="Executable to spawn.")
    args: list[str] = Field(default_factory=list, description="Arguments for command.")
    env: dict[str, str] = Field(
        default_factory=dict, description="Extra environment variables for the process."
    )


class _RemoteServer(_ServerBase):
    url: str | None = Field(default=None, description="Server endpoint.")
    headers: dict[str, str] = Field(default_factory=dict, description="HTTP headers sent on every request.")
    auth: OAuthConfig | None = Field(default=None, description="OAuth settings for this server.")


class SseServer(_RemoteServer):
    transport: Literal["sse"]


class HttpServer(_RemoteServer):
    transport: Literal["streamable_http"]


class WebsocketServer(_ServerBase):
    transport: Literal["websocket"]
    url: str | None = Field(default=None, description="Server endpoint.")


def _default_transport(value: object) -> object:
    # A missing transport has always meant stdio.
    if isinstance(value, Mapping) and "transport" not in value:
        return {**value, "transport": "stdio"}
    return value


McpServerSpec = Annotated[
    Union[StdioServer, SseServer, HttpServer, WebsocketServer],
    Field(discriminator="transport"),
    BeforeValidator(_default_transport),
]


class McpSelector(BaseModel):
    """An agent's ``mcp`` section: which catalog servers it uses, plus private ones."""

    enable: list[str] | None = Field(
        default=None, description="Globs over catalog server ids. Unset uses no catalog server."
    )
    deny: _StrList = Field(default_factory=list, description="Globs over catalog server ids to skip.")
    servers: dict[str, McpServerSpec] = Field(
        default_factory=dict, description="Servers private to this agent; they win an id clash."
    )


class McpCatalog(BaseModel):
    """The layer-root ``mcp`` section: servers any agent can enable by id."""

    servers: dict[str, McpServerSpec] = Field(
        default_factory=dict, description="Server definitions keyed by id."
    )


M = TypeVar("M", McpSelector, McpCatalog)


def _auth_ok(entry: Mapping[str, object]) -> bool:
    # OAuth exists only on sse / streamable_http, and the whole block must be
    # valid: a partly valid auth is not trusted to authenticate.
    if entry.get("transport", "stdio") not in ("sse", "streamable_http"):
        return False
    try:
        OAuthConfig.model_validate(entry["auth"])
    except ValidationError:
        return False
    return True


def validate_mcp(model: type[M], data: object, *, source: str) -> M:
    """``validate_lenient`` for an MCP section, failing closed on auth: a server
    whose ``auth`` was written but is not valid is removed whole, so it never
    connects without the auth it asked for. ``auth: null`` counts as unset."""
    if isinstance(data, Mapping) and isinstance(data.get("servers"), Mapping):
        data = copy.deepcopy(dict(data))
        servers = data["servers"]
        for name, entry in list(servers.items()):
            if isinstance(entry, Mapping) and entry.get("auth") is not None and not _auth_ok(entry):
                logger.warning("ignoring %s.servers.%s: invalid auth, server not used", source, name)
                del servers[name]
    return validate_lenient(model, data, source=source)


def server_dicts(servers: Mapping[str, BaseModel]) -> dict[str, dict[str, object]]:
    """The plain dicts the MCP runtime consumes, holding only what the config set
    (plus the default ``transport``), so a partial layer overlay stays partial."""
    return {name: spec.model_dump(exclude_unset=True) for name, spec in servers.items()}
```

Note: `_default_transport` marks `transport` as set, so `server_dicts` always includes it; consumers default it to `stdio` anyway. `server_dicts` takes `Mapping[str, BaseModel]` because `McpServerSpec` is an `Annotated` union alias, which mypy cannot use as a value type argument for `model_dump`.

- [ ] **Step 5: Run tests and mypy**

Run: `uv run --no-sync pytest tests/test_tool_mcp_models.py tests/test_agent_models.py -q`
Expected: PASS

Run: `uv run --no-sync mypy packages/ziro-core/src/ziro/core/agent_models.py packages/ziro-core/src/ziro/tools/mcp_models.py tests/test_tool_mcp_models.py`
Expected: `Success: no issues found`

If `import ziro.tools.mcp_models` now creates a cycle (`agent_models` imports nothing from tools, so it should not), stop and report it.

- [ ] **Step 6: Commit**

```bash
git add packages/ziro-core/src/ziro/core/agent_models.py packages/ziro-core/src/ziro/tools/mcp_models.py tests/test_tool_mcp_models.py
git commit -m "feat(config): ToolPolicy and MCP server, selector and catalog models"
```

---

### Task 2: `tools` loader and its consumers

**Files:**
- Modify: `packages/ziro-core/src/ziro/core/config.py:233-241`
- Modify: `packages/ziro-core/src/ziro/core/agent_profiles.py:314-335` (`load_tool_policy`)
- Modify: `packages/ziro-core/src/ziro/profiles/__init__.py` (`_FolderProfile.load_tool_policy`, `from_profile`)
- Modify: `packages/ziro-core/src/ziro/profiles/spec_profile.py:87-98`
- Modify: `packages/ziro-core/src/ziro/graph/graph.py:369, 397-399, 423-424`
- Modify: `packages/ziro-core/src/ziro/subagents/orchestrator.py:129-141`, `subagents/tool.py:54`, `runtime/runner.py:611`, `app/commands/session.py:325`
- Test: `tests/test_tool_policy_loader.py`

**Interfaces:**
- Consumes: `ToolPolicy` (Task 1); `validate_lenient`.
- Produces: `load_tool_policy()` returns `ToolPolicy` on `ziro.core.config`, `AgentProfile`, `_FolderProfile`, `SpecProfile`. `resolve_child_allowed(registry, child_policy: ToolPolicy, parent_rights) -> set[str]`.

- [ ] **Step 1: Characterization test, run against the old loader**

Create `tests/test_tool_policy_loader.py` with only this block. `_get` reads a dict or a model so it runs before and after:

```python
"""tools loader: same values as the dict reader."""
from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from ziro.core import agent_profiles as ap

KEYS = ("core_tools", "search_k", "max_active", "denylist", "soft_tool_round_budget", "hard_tool_round_budget")
BUNDLED = sorted(p.parent.name for p in ap.AGENTS_DIR.glob("*/settings.yaml"))
SUBAGENTS = sorted(p.name.removesuffix(".agent.md") for p in ap.SUBAGENTS_DIR.glob("*.agent.md"))


def _get(policy: object, key: str) -> object:
    return policy.get(key) if isinstance(policy, dict) else getattr(policy, key)


@pytest.mark.parametrize("agent_id", BUNDLED)
def test_bundled_tool_policy_characterization(agent_id: str) -> None:
    profile = ap._load_profile_dir(ap.AGENTS_DIR / agent_id)
    raw = profile._section("tools") or {}
    expected = {
        "core_tools": raw.get("core_tools", []),
        "search_k": raw.get("search_k", 5),
        "max_active": raw.get("max_active", 20),
        "denylist": raw.get("denylist", []),
        "soft_tool_round_budget": raw.get("soft_tool_round_budget"),
        "hard_tool_round_budget": raw.get("hard_tool_round_budget"),
    }
    pol = profile.load_tool_policy()
    assert {k: _get(pol, k) for k in KEYS} == expected


@pytest.mark.parametrize("sub_id", SUBAGENTS)
def test_subagent_md_tool_policy_characterization(sub_id: str) -> None:
    from ziro.core.agent_md import parse_agent_md

    profile = ap.get_subagent_profile(sub_id)
    fm, _ = parse_agent_md(profile.agent_md_path)
    pol = profile.load_tool_policy()
    assert _get(pol, "core_tools") == list(fm.get("tools", []) or []) + list(fm.get("namespaces", []) or [])
    assert _get(pol, "search_k") == int(fm.get("search_k", 5))
    assert _get(pol, "denylist") == list(fm.get("denylist", []) or [])


@pytest.mark.parametrize(
    "raw",
    [
        {},
        {"core_tools": ["rag", "fs:*"], "search_k": 3, "max_active": 9, "denylist": ["a:b"]},
        {"soft_tool_round_budget": 10, "hard_tool_round_budget": 20, "unknown": 1},
        {"denylist": []},
    ],
)
def test_odd_but_valid_tool_policy(tmp_path: Path, raw: dict) -> None:
    from ziro.core.config import load_tool_policy

    f = tmp_path / "tool_policy.yaml"
    f.write_text(yaml.safe_dump(raw), encoding="utf-8")
    pol = load_tool_policy(f)
    defaults = {"core_tools": [], "search_k": 5, "max_active": 20, "denylist": [],
                "soft_tool_round_budget": None, "hard_tool_round_budget": None}
    assert {k: _get(pol, k) for k in KEYS} == {**defaults, **{k: v for k, v in raw.items() if k in KEYS}}
```

Run: `uv run --no-sync pytest tests/test_tool_policy_loader.py -q`
Expected: PASS (the "before" run).

- [ ] **Step 2: New-behaviour tests**

Append:

```python
import logging  # noqa: E402

from ziro.core.agent_models import ToolPolicy  # noqa: E402


def test_returns_model(tmp_path: Path) -> None:
    from ziro.core.config import load_tool_policy

    assert load_tool_policy(tmp_path / "missing.yaml") == ToolPolicy()


def test_invalid_values_fall_back(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    from ziro.core.config import load_tool_policy

    f = tmp_path / "tool_policy.yaml"
    f.write_text("core_tools:\nsearch_k: '7'\ndenylist: web:web_fetch\n", encoding="utf-8")
    with caplog.at_level(logging.WARNING, logger="ziro.config"):
        pol = load_tool_policy(f)
    assert (pol.core_tools, pol.search_k, pol.denylist) == ([], 7, ["web:web_fetch"])


def test_yaml_error_still_raises(tmp_path: Path) -> None:
    from ziro.core.config import load_tool_policy

    f = tmp_path / "tool_policy.yaml"
    f.write_text("core_tools: [unclosed\n", encoding="utf-8")
    with pytest.raises(yaml.YAMLError):
        load_tool_policy(f)


def test_agent_md_bad_search_k_falls_back(tmp_path: Path) -> None:
    md = tmp_path / "probe.agent.md"
    md.write_text("---\nname: Probe\ntools: [rag:search_rag]\nsearch_k: lots\n---\nBody\n", encoding="utf-8")
    profile = ap._load_subagent_md(md)
    pol = profile.load_tool_policy()
    assert (pol.core_tools, pol.search_k) == (["rag:search_rag"], 5)


def test_resolve_child_allowed_takes_model() -> None:
    from ziro.subagents.orchestrator import resolve_child_allowed
    from ziro.tools.registry import ToolRegistry

    allowed = resolve_child_allowed(ToolRegistry(), ToolPolicy(core_tools=["a:b"]), {"a:b", "c:d"})
    assert allowed == {"a:b"}
```

Run: `uv run --no-sync pytest tests/test_tool_policy_loader.py -q`
Expected: the Step 1 tests PASS; `test_returns_model`, `test_invalid_values_fall_back`, `test_agent_md_bad_search_k_falls_back`, `test_resolve_child_allowed_takes_model` FAIL. `test_yaml_error_still_raises` passes before and after (it pins the Global Constraint).

Check `ToolRegistry.expand(["a:b"])` returns `["a:b"]` for an unknown name before relying on the last test; if it drops unknown names, register a stub tool `a:b` first, using the same pattern as `tests/test_subagents.py:222-240`.

- [ ] **Step 3: `config.load_tool_policy`**

Add `from ziro.core.agent_models import ToolPolicy` to the `if TYPE_CHECKING:` block of `config.py` (next to `PersonaConfig`) and replace `load_tool_policy`:

```python
def load_tool_policy(
    path: str | Path | None = None, *, data: dict | None = None
) -> "ToolPolicy":
    """``tool_policy.yaml`` or a ``settings.yaml`` ``tools`` section. An invalid
    value falls back to its default with a ``ziro.config`` warning; a YAML syntax
    error still raises (skipping a broken layer could drop its ``denylist``)."""
    from ziro.core.agent_models import ToolPolicy
    from ziro.schemas.lenient import validate_lenient

    raw = _load_yaml_or_data(path, "tool_policy.yaml", data)
    return validate_lenient(ToolPolicy, raw, source="settings.yaml[tools]")
```

- [ ] **Step 4: `AgentProfile`, `_FolderProfile`, `SpecProfile`**

`agent_profiles.py`: add `ToolPolicy` to the `from ziro.core.agent_models import ...` line and replace `load_tool_policy`:

```python
    def load_tool_policy(self) -> ToolPolicy:
        """Tool policy. A subagent ``*.agent.md`` declares its allowed surface in
        frontmatter via ``tools`` (qualified names and/or ``ns:*``) and/or
        ``namespaces`` (bare namespace names); both feed ``core_tools`` and are
        expanded against the registry at bind time. Otherwise the ``tools`` section."""
        if self.agent_md_path is not None:
            from ziro.core.agent_md import parse_agent_md

            fm, _ = parse_agent_md(self.agent_md_path)
            raw = {
                k: fm[k]
                for k in ("search_k", "max_active", "denylist", "soft_tool_round_budget", "hard_tool_round_budget")
                if k in fm
            }
            raw["core_tools"] = list(fm.get("tools", []) or []) + list(fm.get("namespaces", []) or [])
            return validate_lenient(ToolPolicy, raw, source=self.agent_md_path.name)
        from ziro.core.config import load_tool_policy

        return self._cfg("tools", "tool_policy.yaml", load_tool_policy)
```

Check the old agent.md branch: it read `denylist` through `list(... or [])` and `search_k`/`max_active` through `int(...)`; `_StrList` and lax `int` reproduce both for every value that did not crash.

`profiles/__init__.py`: add `ToolPolicy` to the `TYPE_CHECKING` import (beside `PersonaConfig`); `_FolderProfile.load_tool_policy` annotation becomes `-> "ToolPolicy"` (body unchanged); in `from_profile`:

```python
        tools=ToolConfig(
            core=tuple(pol.core_tools),
            search_k=pol.search_k,
            max_active=pol.max_active,
            denylist=tuple(pol.denylist),
        ),
```

`spec_profile.py`: import `ToolPolicy` beside `PersonaConfig` and:

```python
    def load_tool_policy(self) -> ToolPolicy:
        t = self.spec.tools
        core = [
            entry if isinstance(entry, str) else f"{CUSTOM_NAMESPACE}:{entry.name}"
            for entry in t.core
        ]
        return ToolPolicy(
            core_tools=core, search_k=t.search_k, max_active=t.max_active, denylist=list(t.denylist)
        )
```

- [ ] **Step 5: Consumers**

`graph/graph.py`: `_core_names = list(policy.core_tools)`; in `make_meta_tools(...)`: `search_k=policy.search_k, max_active=policy.max_active, denylist=policy.denylist`; in `make_agent_node(...)`: `soft_budget=policy.soft_tool_round_budget, hard_budget=policy.hard_tool_round_budget`.

`subagents/orchestrator.py`: add `from ziro.core.agent_models import ToolPolicy` under the module's `if TYPE_CHECKING:` block (create one if absent), change the parameter to `child_policy: "ToolPolicy",` and the body line to `child_requested = set(registry.expand(list(child_policy.core_tools)))`.

`subagents/tool.py:54`: `tools = [t.split(":")[-1] for t in p.load_tool_policy().core_tools]`.

`runtime/runner.py:611` and `app/commands/session.py:325`: `parent_core=list(self.profile.load_tool_policy().core_tools),`.

- [ ] **Step 6: Existing tests and fakes**

Every fake whose `load_tool_policy` returns a dict now returns the model. Replace exactly:

| File:line | New body |
|---|---|
| `tests/test_commands.py:766` | `lambda: ToolPolicy(core_tools=["a"])` |
| `tests/test_commands.py:852` | `lambda: ToolPolicy()` |
| `tests/test_plugin_config_seams.py:525` | `lambda: ToolPolicy()` |
| `tests/test_subagents.py:98` | `lambda self: ToolPolicy()` |
| `tests/test_modes_runner.py:56`, `tests/test_runner.py:90`, `tests/test_session_coupling.py:143`, `tests/test_thinking.py:342`, `tests/test_workspace_in_config.py:38` | return `ToolPolicy(...)` with the same field values the dict had |

Each file gets `from ziro.core.agent_models import ToolPolicy`. Then:

- `tests/test_subagents.py:222-240`: pass `ToolPolicy(core_tools=[...])` instead of `{"core_tools": [...]}`.
- `tests/test_profiles_loader.py:23-27`: compare `getattr(spec_pol, key) == getattr(real_pol, key)`.
- `tests/test_settings_dual_read.py:47-48`: `C.load_tool_policy(data=cfg).search_k == 5`; the equality line stays (models compare by value).
- `tests/test_spec_profile.py:63,74`, `tests/test_subagent_md.py:132,168`, `tests/test_tool_round_budget.py:7-15,150`, `tests/test_clarify.py:232-248`: subscripts become attributes (`pol["core_tools"]` to `pol.core_tools`, `pol.get("soft_tool_round_budget")` to `pol.soft_tool_round_budget`).

Then run `grep -rn "load_tool_policy()\[\|load_tool_policy().get(\|policy\[\"\|pol\[\"\|pol.get(" packages/ziro-core/src app tests --include=*.py` and fix any hit that reads a `ToolPolicy`.

- [ ] **Step 7: Run tests and mypy**

Run: `uv run --no-sync pytest tests/test_tool_policy_loader.py tests/test_tool_mcp_models.py tests/test_commands.py tests/test_plugin_config_seams.py tests/test_subagents.py tests/test_modes_runner.py tests/test_runner.py tests/test_session_coupling.py tests/test_thinking.py tests/test_workspace_in_config.py tests/test_profiles_loader.py tests/test_settings_dual_read.py tests/test_spec_profile.py tests/test_subagent_md.py tests/test_tool_round_budget.py tests/test_clarify.py tests/test_graph_router.py -q`
Expected: PASS

Run: `uv run --no-sync mypy .`
Expected: `Success: no issues found`

- [ ] **Step 8: Commit**

```bash
git add packages/ziro-core/src/ziro app tests
git commit -m "feat(config): load the tools section through ToolPolicy"
```

---

### Task 3: `mcp` loaders (selector, catalog) and their consumers

**Files:**
- Modify: `packages/ziro-core/src/ziro/core/config.py:173-230`
- Modify: `packages/ziro-core/src/ziro/core/agent_profiles.py:337-340`
- Modify: `packages/ziro-core/src/ziro/tools/mcp_catalog.py`
- Modify: `packages/ziro-core/src/ziro/tools/mcp_client.py:266-270`
- Modify: `packages/ziro-core/src/ziro/profiles/__init__.py` (`_FolderProfile.load_mcp_config`, `from_profile`), `profiles/spec_profile.py:156-157`
- Modify: `app/commands/builtins.py:929`, `app/commands/session.py:399,529`, `packages/ziro-core/src/ziro/queue/worker.py:245`
- Test: `tests/test_mcp_loader.py`

**Interfaces:**
- Consumes: `McpSelector`, `McpCatalog`, `validate_mcp`, `server_dicts` (Task 1).
- Produces: `load_mcp_config(path=None, *, data=None) -> McpSelector` (config and every profile); `load_mcp_catalog() -> dict[str, dict]` and `resolve_agent_mcp(profile) -> dict` keep their return shapes, now built from validated entries.

- [ ] **Step 1: Characterization test, run against the old loader**

Create `tests/test_mcp_loader.py`:

```python
"""mcp loaders: the effective server dicts match the old dict reader."""
from __future__ import annotations

import logging
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from ziro.core import agent_profiles as ap


def _servers(cfg: object) -> dict:
    """Runtime server dicts from either the old dict or the new model."""
    if isinstance(cfg, dict):
        return cfg.get("servers", {})
    from ziro.tools.mcp_models import server_dicts

    return server_dicts(cfg.servers)  # type: ignore[attr-defined]


def _norm(servers: dict) -> dict:
    # The new loader always writes the transport; the runtime defaults it anyway.
    return {n: {"transport": "stdio", **s} for n, s in servers.items()}


@pytest.mark.parametrize("agent_id", sorted(p.parent.name for p in ap.AGENTS_DIR.glob("*/settings.yaml")))
def test_bundled_mcp_characterization(agent_id: str) -> None:
    from ziro.core.config import load_mcp_config

    profile = ap._load_profile_dir(ap.AGENTS_DIR / agent_id)
    raw = profile._section("mcp")
    expected = load_mcp_config(data=raw) if raw is not None else {"servers": {}}
    assert _norm(_servers(profile.load_mcp_config())) == _norm(_servers(expected))


ODD = [
    {"servers": {"s": {"command": "npx", "args": ["-y", "pkg"], "env": {"K": "v"}}}},
    {"servers": {"h": {"transport": "streamable_http", "url": "https://x", "headers": {"A": "b"}, "timeout_s": 15}}},
    {"servers": {"o": {"transport": "sse", "url": "u", "auth": {"type": "oauth", "client_id": "c", "scopes": ["r"]}}}},
    {"servers": {"w": {"transport": "websocket", "url": "ws://x", "enabled": False, "allowlist": ["t"]}}},
    {"enable": ["gh*"], "deny": ["gh-old"], "servers": {}},
]


@pytest.mark.parametrize("raw", ODD)
def test_odd_but_valid_mcp(tmp_path: Path, raw: dict) -> None:
    from ziro.core.config import load_mcp_config

    f = tmp_path / "mcp_servers.yaml"
    f.write_text(yaml.safe_dump(raw), encoding="utf-8")
    assert _norm(_servers(load_mcp_config(f))) == _norm(raw.get("servers", {}))
```

Run: `uv run --no-sync pytest tests/test_mcp_loader.py -q`
Expected: PASS (the "before" run). An unknown key inside a server entry is the one value difference (the new loader drops it; no consumer reads it); it is pinned after the switch by `test_unknown_server_key_dropped` below.

- [ ] **Step 2: New-behaviour tests**

Append:

```python
from ziro.tools.mcp_models import McpSelector  # noqa: E402


def test_returns_model(tmp_path: Path) -> None:
    from ziro.core.config import load_mcp_config

    assert load_mcp_config(tmp_path / "missing.yaml") == McpSelector()


def test_unknown_server_key_dropped(tmp_path: Path) -> None:
    from ziro.core.config import load_mcp_config
    from ziro.tools.mcp_models import server_dicts

    f = tmp_path / "mcp_servers.yaml"
    f.write_text("servers:\n  s: {command: c, unknown: 1}\n", encoding="utf-8")
    assert server_dicts(load_mcp_config(f).servers) == {"s": {"transport": "stdio", "command": "c"}}


def test_interpolation_before_validation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from ziro.core.config import load_mcp_config

    monkeypatch.setenv("GH_TOKEN", "secret")
    f = tmp_path / "mcp_servers.yaml"
    f.write_text(
        "servers:\n  g:\n    transport: streamable_http\n    url: https://x\n"
        "    headers: {Authorization: 'Bearer ${GH_TOKEN}'}\n",
        encoding="utf-8",
    )
    sel = load_mcp_config(f)
    assert sel.servers["g"].headers == {"Authorization": "Bearer secret"}  # type: ignore[union-attr]


def test_yaml_error_still_raises(tmp_path: Path) -> None:
    from ziro.core.config import load_mcp_config

    f = tmp_path / "mcp_servers.yaml"
    f.write_text("servers: [unclosed\n", encoding="utf-8")
    with pytest.raises(yaml.YAMLError):
        load_mcp_config(f)


def test_partial_server_overlay_keeps_lower_layer(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    low, high = tmp_path / "low" / "agents" / "a", tmp_path / "high" / "agents" / "a"
    low.mkdir(parents=True)
    high.mkdir(parents=True)
    (low / "settings.yaml").write_text(
        "mcp:\n  servers:\n    g:\n      transport: streamable_http\n      url: https://x\n"
        "      headers: {A: b}\n",
        encoding="utf-8",
    )
    (high / "settings.yaml").write_text("mcp:\n  servers:\n    g:\n      enabled: false\n", encoding="utf-8")
    monkeypatch.setattr(ap, "resolve_config_layers", lambda: [tmp_path / "high", tmp_path / "low"])
    from ziro.tools.mcp_models import server_dicts

    prof = ap.AgentProfile(agent_id="a", name="a", description="", config_dir=high)
    assert server_dicts(prof.load_mcp_config().servers)["g"] == {
        "transport": "streamable_http", "url": "https://x", "headers": {"A": "b"}, "enabled": False,
    }


def test_resolver_on_models(caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch) -> None:
    from ziro.tools import mcp_catalog

    monkeypatch.setattr(
        mcp_catalog, "load_mcp_catalog",
        lambda: {"gh": {"transport": "streamable_http", "url": "u"}, "gh-old": {"transport": "sse", "url": "o"}},
    )
    prof = SimpleNamespace(load_mcp_config=lambda: McpSelector(enable=["gh*"], deny=["gh-old"]))
    assert mcp_catalog.resolve_agent_mcp(prof) == {"servers": {"gh": {"transport": "streamable_http", "url": "u"}}}


def test_catalog_drops_bad_entry(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    from ziro.tools import mcp_catalog

    (tmp_path / "settings.yaml").write_text(
        "mcp:\n  servers:\n    ok: {command: c}\n    bad: {transport: grpc}\n", encoding="utf-8"
    )
    monkeypatch.setattr(mcp_catalog, "resolve_config_layers", lambda: [tmp_path])
    monkeypatch.setattr(mcp_catalog, "_untrusted_project_ziro", lambda: None)
    with caplog.at_level(logging.WARNING, logger="ziro.config"):
        cat = mcp_catalog.load_mcp_catalog()
    assert cat == {"ok": {"transport": "stdio", "command": "c"}}


def test_spec_profile_mcp() -> None:
    from ziro.profiles.spec_profile import SpecProfile
    from ziro.spec import AgentSpec
    from ziro.tools.mcp_models import server_dicts

    sel = SpecProfile(AgentSpec(mcp_servers={"srv": {"transport": "sse", "url": "u"}})).load_mcp_config()
    assert server_dicts(sel.servers) == {"srv": {"transport": "sse", "url": "u"}}
```

Run: `uv run --no-sync pytest tests/test_mcp_loader.py -q`
Expected: the new tests FAIL except `test_yaml_error_still_raises`.

- [ ] **Step 3: `config.load_mcp_config`**

Add `from ziro.tools.mcp_models import McpSelector` to the `TYPE_CHECKING` block. Change the signature to `-> "McpSelector"` and the docstring's first line to `"""Load mcp_servers.yaml or a settings.yaml ``mcp`` section into an ``McpSelector``.`. Replace the head and tail of the body (the interpolation in between is unchanged):

```python
    import re

    from ziro.tools.mcp_models import McpSelector, validate_mcp

    data = _load_yaml_or_data(path, "mcp_servers.yaml", data)
    if data is None:
        return McpSelector()
```

Remove `data.setdefault("servers", {})`. Change the interpolation loop guard to tolerate a non-mapping `servers` (it used to crash on `.values()`):

```python
    servers = data.get("servers") if isinstance(data, dict) else None
    for server_cfg in (servers.values() if isinstance(servers, dict) else ()):
```

and end with:

```python
    return validate_mcp(McpSelector, data, source="settings.yaml[mcp]")
```

`AgentProfile.load_mcp_config` (agent_profiles.py:337): annotation `-> "McpSelector"` with `from ziro.tools.mcp_models import McpSelector` under its `TYPE_CHECKING` block. Body unchanged.

- [ ] **Step 4: Catalog and resolver**

`tools/mcp_catalog.py`, end of `load_mcp_catalog`:

```python
    from ziro.core.config import load_mcp_config
    from ziro.tools.mcp_models import server_dicts

    return server_dicts(load_mcp_config(data={"servers": merged}).servers)
```

Note the catalog now validates through `McpSelector` (the loader's model); `McpCatalog` is the published layer-root schema. Their `servers` fields are the same type.

`resolve_agent_mcp`:

```python
def resolve_agent_mcp(profile) -> dict:
    """..."""  # docstring unchanged
    from ziro.tools.mcp_models import server_dicts

    catalog = load_mcp_catalog()
    agent = profile.load_mcp_config()
    selected: dict[str, dict] = {}
    if agent.enable:
        for cid, cfg in catalog.items():
            if any(fnmatch.fnmatch(cid, g) for g in agent.enable) and not any(
                fnmatch.fnmatch(cid, g) for g in agent.deny
            ):
                selected[cid] = cfg
    return {"servers": {**selected, **server_dicts(agent.servers)}}
```

`tools/mcp_client.py:266-268`:

```python
    if mcp_config is None:
        from ziro.core.config import load_mcp_config
        from ziro.tools.mcp_models import server_dicts

        mcp_config = {"servers": server_dicts(load_mcp_config().servers)}
```

- [ ] **Step 5: Folder and SDK profiles**

`profiles/__init__.py`: `_FolderProfile.load_mcp_config` annotation `-> "McpSelector"` (import under `TYPE_CHECKING`); in `from_profile`:

```python
        mcp_servers=server_dicts(profile.load_mcp_config().servers),
```

with `from ziro.tools.mcp_models import server_dicts` as a local import at the top of `from_profile`.

`spec_profile.py`:

```python
    def load_mcp_config(self) -> "McpSelector":
        from ziro.tools.mcp_models import McpSelector, validate_mcp

        return validate_mcp(
            McpSelector, {"servers": dict(self.spec.mcp_servers or {})}, source="AgentSpec.mcp_servers"
        )
```

(`McpSelector` under `TYPE_CHECKING`; a runtime import of `ziro.tools.mcp_models` at module top is also fine if it causes no cycle.)

- [ ] **Step 6: Callers that passed the raw config to the plugin merge (temporary shape)**

`app/commands/builtins.py:929`, `app/commands/session.py:399` and `:529`, `queue/worker.py:245` pass `prof.load_mcp_config()` to `merge_plugin_mcp_servers`, which needs the runtime dict. In this task keep today's behaviour: pass `{"servers": server_dicts(prof.load_mcp_config().servers)}`. Task 3b replaces it with the catalog-aware resolver, so the fix is one reviewable commit.

- [ ] **Step 7: Existing tests and fakes**

Every fake `load_mcp_config` returning `{}` or a dict now returns `McpSelector(...)` with the same servers (`McpSelector()` for `{}`). Files: `tests/test_commands.py:765`, `tests/test_plugin_config_seams.py:524,603,643,685`, `tests/test_modes_runner.py:59`, `tests/test_queue.py:175,250,589`, `tests/test_runner.py:93`, `tests/test_runner_thread_plugin_mcp.py:27`, `tests/test_session_thread_plugin_mcp.py:29,52,72`, `tests/test_workspace_in_config.py:41`, `tests/test_mcp_catalog.py:26` (`lambda: McpSelector.model_validate(mcp)`).

Then:
- `tests/test_mcp_catalog.py:32-64`: expected server dicts gain `"transport": "stdio"` where the input had none.
- `tests/test_mcp_config_interp.py:35-92`: `load_mcp_config(path)["servers"]["s"]` becomes `server_dicts(load_mcp_config(path).servers)["s"]`.
- `tests/test_settings_dual_read.py:56-62`: same rewrite; the equality line stays.
- `tests/test_spec_profile.py:98,106`: compare `server_dicts(p.load_mcp_config().servers)` to `{"srv": {"transport": "sse"}}` and `{}`.
- `tests/test_profiles_loader.py:33`: compare `server_dicts(...)` on both sides.

Run `grep -rn "load_mcp_config()\[\|load_mcp_config().get(\|load_mcp_config(.*)\[\"servers\"\]" packages/ziro-core/src app tests --include=*.py` and fix any remaining hit.

- [ ] **Step 8: Run tests and mypy**

Run: `uv run --no-sync pytest tests/test_mcp_loader.py tests/test_tool_mcp_models.py tests/test_mcp_catalog.py tests/test_mcp_config_interp.py tests/test_settings_dual_read.py tests/test_spec_profile.py tests/test_profiles_loader.py tests/test_commands.py tests/test_plugin_config_seams.py tests/test_modes_runner.py tests/test_queue.py tests/test_runner.py tests/test_runner_thread_plugin_mcp.py tests/test_session_thread_plugin_mcp.py tests/test_workspace_in_config.py -q`
Expected: PASS

Run: `uv run --no-sync mypy .`
Expected: `Success: no issues found`

- [ ] **Step 9: Commit**

```bash
git add packages/ziro-core/src/ziro app tests
git commit -m "feat(config): load the mcp selector and catalog through their models"
```

---

### Task 3b: Catalog-aware MCP set in the REPL, background jobs and hot-load

**Files:**
- Modify: `app/commands/builtins.py:929`, `app/commands/session.py:399,529`, `packages/ziro-core/src/ziro/queue/worker.py:245`
- Test: extend `tests/test_session_thread_plugin_mcp.py`, `tests/test_runner_thread_plugin_mcp.py` (or `tests/test_queue.py`), whichever already drives each call site with fakes

**Interfaces:**
- Consumes: `resolve_agent_mcp(profile) -> dict` (Task 3).

- [ ] **Step 1: Failing tests**

For each of the four call sites, add one test next to the existing fake-driven test that reaches it: monkeypatch `ziro.tools.mcp_catalog.load_mcp_catalog` to return `{"cat": {"transport": "sse", "url": "u"}}`, give the fake profile `load_mcp_config=lambda: McpSelector(enable=["cat"])`, run the path, and assert the server set handed to `McpManager(...)` / `sync_servers(...)` contains `"cat"`. Reuse the existing fakes' capture of that argument; if one does not capture it, capture it with a monkeypatched `McpManager` / `sync_servers` in the same style.

Run the four tests. Expected: FAIL (`"cat"` missing).

- [ ] **Step 2: Fix**

At each site replace `{"servers": server_dicts(prof.load_mcp_config().servers)}` with `resolve_agent_mcp(prof)` (`from ziro.tools.mcp_catalog import resolve_agent_mcp`, local import like `runner.py:510`). Drop the now-unused `server_dicts` import.

- [ ] **Step 3: Run and commit**

Run: the four new tests plus `tests/test_session_thread_plugin_mcp.py tests/test_runner_thread_plugin_mcp.py tests/test_queue.py tests/test_commands.py tests/test_plugin_config_seams.py -q`
Expected: PASS. Run `uv run --no-sync mypy .`: clean.

```bash
git add app packages/ziro-core/src/ziro tests
git commit -m "fix(mcp): REPL, background jobs and plugin hot-load include catalog servers"
```

---

### Task 4: Publish the typed schemas

**Files:**
- Modify: `packages/ziro-core/src/ziro/schemas/settings.py`, `schemas/build.py`
- Modify: `tests/test_schemas_build.py`
- Regenerate: `apps/web/public/schemas/v1/agent-settings.schema.json`, `layer-settings.schema.json`
- Modify: `AGENTS.md`

**Interfaces:**
- Consumes: `ToolPolicy`, `McpSelector`, `McpCatalog`.
- Produces: `AgentSettings.tools: ToolPolicy | None`, `AgentSettings.mcp: McpSelector | None`, `LayerSettings.mcp: McpCatalog | None`.

- [ ] **Step 1: Write the failing tests**

In `tests/test_schemas_build.py`: `PLACEHOLDER_SECTIONS = ["plugins"]`; in `test_placeholder_sections_accept_any_keys` change the layer loop to `for section in ["security", "skills"]:`. Add:

```python
def test_tools_typed(schemas: dict[str, dict]) -> None:
    v = _validator(schemas, "agent-settings")
    assert v.is_valid({"tools": {"core_tools": ["rag"], "denylist": "web:web_fetch"}})
    assert not v.is_valid({"tools": {"core_tool": ["rag"]}})


def test_mcp_server_entry_typed(schemas: dict[str, dict]) -> None:
    v = _validator(schemas, "agent-settings")
    ok = {"transport": "streamable_http", "url": "https://x", "headers": {"A": "b"}}
    assert v.is_valid({"mcp": {"enable": ["gh*"], "servers": {"g": ok}}})
    assert not v.is_valid({"mcp": {"servers": {"g": {**ok, "header": {}}}}})
    assert not v.is_valid({"mcp": {"servers": {"g": {"transport": "grpc"}}}})
    assert not v.is_valid({"mcp": {"servers": {"g": {"transport": "stdio", "url": "u"}}}})
    assert not v.is_valid({"mcp": {"enabel": ["x"]}})


def test_server_overlay_without_transport_validates(schemas: dict[str, dict]) -> None:
    v = _validator(schemas, "agent-settings")
    assert v.is_valid({"mcp": {"servers": {"github-pat": {"enabled": False}}}})
    assert v.is_valid({"mcp": {"servers": {"s": {"command": "npx", "args": ["-y", "x"]}}}})


def test_env_token_in_non_string_field(schemas: dict[str, dict]) -> None:
    v = _validator(schemas, "agent-settings")
    srv = {"transport": "sse", "url": "u", "timeout_s": "${MCP_TIMEOUT}", "enabled": "${GH_ON}"}
    assert v.is_valid({"mcp": {"servers": {"s": srv}}})
    assert not v.is_valid({"mcp": {"servers": {"s": {**srv, "timeout_s": "soon"}}}})


def test_layer_catalog_typed(schemas: dict[str, dict]) -> None:
    v = _validator(schemas, "layer-settings")
    assert v.is_valid({"mcp": {"servers": {"g": {"transport": "sse", "url": "u"}}}})
    assert not v.is_valid({"mcp": {"servers": {"g": {"transport": "sse", "ulr": "u"}}}})
    assert not v.is_valid({"mcp": {"enable": ["x"]}})  # a selector key at the layer root


def test_wrapper_for_split_mcp_file(schemas: dict[str, dict]) -> None:
    v = _validator(schemas, "sections/mcp")
    assert v.is_valid({"servers": {"s": {"command": "c"}}})
    assert not v.is_valid({"server": {}})
```

Run: `uv run --no-sync pytest tests/test_schemas_build.py -q`
Expected: the new tests FAIL (open placeholders accept typos).

- [ ] **Step 2: Type the sections**

`schemas/settings.py`: import `ToolPolicy` beside `MetaConfig, PersonaConfig` and `from ziro.tools.mcp_models import McpCatalog, McpSelector`; set `tools: ToolPolicy | None = None`, `mcp: McpSelector | None = None` in `AgentSettings` and `mcp: McpCatalog | None = None` in `LayerSettings`. Docstring: `(spec rollout PRs 4 to 6)` becomes `(spec rollout PRs 5 and 6)`. Remove `Any` from the typing import if nothing else uses it (`plugins`, `security`, `skills` still do, so it likely stays).

`schemas/build.py`: apply the missing-transport rule to both roots:

```python
    agent_raw = accept_missing_discriminator(
        accept_missing_discriminator(AgentSettings.model_json_schema(mode="validation"), prop="type"),
        prop="transport",
    )
```

and in the `layer-settings` entry use `accept_missing_discriminator(LayerSettings.model_json_schema(mode="validation"), prop="transport")`. Add one line to the existing comment: `# MCP servers are discriminated on ``transport``, which a file may omit (stdio, or inherited from a lower layer).`

- [ ] **Step 3: Regenerate and verify**

Run: `uv run --no-sync ziro schema --write`
Run: `git status --short apps/web/public/schemas`
Expected: only `agent-settings.schema.json` and `layer-settings.schema.json` modified.

Run: `git diff apps/web/public/schemas | grep -E '^[+-] {4}"[A-Za-z]+": \{' `
Expected: new `$defs` only for `ToolPolicy`, `McpSelector`, `McpCatalog`, the four server models and `OAuthConfig`. Any other def changing means an unrelated model drifted: stop and report.

Run: `uv run --no-sync pytest tests/test_schemas_build.py tests/test_config_schemas.py tests/test_schema_cli.py tests/test_bundled_modelines.py tests/test_schemas_finalize.py -q`
Expected: PASS (includes every bundled `settings.yaml`, with the `deepwiki` and `github-pat` servers, validating against the tightened schema).

- [ ] **Step 4: Docs**

`AGENTS.md`, the sentence added in PR 3: change it to

```
  `meta`, `persona`, `tools`, `mcp` and `registry.yaml` load through models (`ziro/core/agent_models.py`,
  `ziro/tools/mcp_models.py`) via `validate_lenient` (bad value = default + a `ziro.config` warning; an
  MCP server with invalid `auth` is dropped whole). The MCP runtime still takes plain dicts:
  `server_dicts()` converts. `plugins`, `security`, `skills`, flavours and themes are still open placeholders.
```

- [ ] **Step 5: Full verification**

Run: `uv run --no-sync pytest tests -q --ignore=tests/e2e -n 4`
Expected: PASS

Run: `uv run --no-sync mypy .`
Expected: `Success: no issues found`

Run: `uv run --no-sync ziro schema --check`
Expected: exit 0

- [ ] **Step 6: Commit**

```bash
git add packages/ziro-core/src/ziro/schemas apps/web/public/schemas tests/test_schemas_build.py AGENTS.md
git commit -m "feat(schemas): publish typed tools and mcp schemas"
```

---

## Decisions (settled with the owner 2026-10-02)

- **Catalog bypass: fix in this PR (Option A), as its own commit.** `builtins.py:929`, `session.py:399/529` and `worker.py:245` built the MCP server set from `profile.load_mcp_config()` (inline servers only), while `TurnRunner` uses `resolve_agent_mcp` (catalog plus inline). So, when a layer-root `mcp.servers` catalog exists and an agent `enable`s from it, the rich REPL and queued jobs never connected catalog servers, and a TUI `/plugins` hot-load disconnected them.
- **YAML syntax errors in `tools` / `mcp`: keep raising.**
- **A restrictive list written as one string is a one-item list.**
