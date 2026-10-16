# Context Channel C1 (interfaces) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add the context and memory provider interfaces, the async helper, the scope resolver and the default `ZiroMemoryProvider` (workspace-keyed, layered `agent` scope), thread `workspace` into child, queue and scenario configs, and route reflection through the resolver so it uses the same scope as reads (flavour bug fix).

**Architecture:** Pure types live in `ziro.memory.provider` and `ziro.context.types`. `ziro.memory.scopes.resolve_scopes` turns a run config into `Scope`s from config keys only. `ZiroMemoryProvider` maps scopes onto today's stores (`MemoryStore` namespaces, `project_memory` files) with a sync core (`*_sync`) and `async` wrappers via `asyncio.to_thread`. Until C2/C3 replace them, the agent node's memory block and the `save_memory` tool call the sync core, so reads, writes and reflection agree from this plan on.

**Tech Stack:** Python 3.11/3.12, LangGraph `BaseStore` / `InMemoryStore`, pydantic v2, pytest (plain `async def test_*` runs via `tests/conftest.py`), mypy, uv.

**Spec:** `docs/superpowers/specs/2026-10-16-context-channel-design.md` (2.1 types, 2.2, 2.3, 2.4, 2.5, 2.6 `MemoryConfig` fields, 5.1 Memory bullets, 5.2 row C1; both review appendices and the design-change appendix override earlier wording).

**Preconditions:** sources Plan A is merged on this branch (`ziro.sources.ProfileLike`, `subagent_profile`, `_child_profile`, golden test `tests/test_embeddable_sources_golden.py`). Paths: `ziro/<x>` = `packages/ziro-core/src/ziro/<x>`, `ziro_cli/<x>` = `packages/ziro-cli/src/ziro_cli/<x>`. Tests live in repo-root `tests/`. Line numbers are as of `dcca679` and drift after Plan A; locate code by the named symbol. Before Task 1, record in the nightly log the "C1 start commit" (`git rev-parse HEAD`) and the "C1 start doctor code" (`uv run ziro config doctor --json > /dev/null; echo $?`); C1-C4 doctor gates compare against that code.

## Global Constraints

- No em-dashes in user-facing text (tool results, docstrings the model sees, schema descriptions, errors).
- Never write stdout or stderr from the graph background thread. New engine code logs with loguru `from loguru import logger` (the CLI redirects it to a file), never `print`, never stdlib `logging` without a handler (its last-resort handler writes to stderr).
- `RunnableConfig` injects only when annotated exactly `RunnableConfig`; `| None` silently disables it. Tool params stay `config: Annotated[RunnableConfig, InjectedToolArg]`. Tests pass config as the second `invoke` argument.
- Provider and model resolve as one pair, never independently (`MemoryConfig.extract_model` is one `ModelRef`).
- A subagent evaluates its own permission policy, so a HITL-gated parent must not allow a shell-capable or write-capable child. Nothing here widens a child's rights.
- Keep `uv run mypy .` green; no new declared `Any`; replace a declared `Any` you touch with the concrete type.
- UI snapshot tests are Linux-only. C1 changes no UI.
- `ziro-core` never imports `ziro_cli`.
- Spec values: reserved segments `_user`, `_ws`; keyed namespace `("memory", user_id, "_ws", workspace_key, flavour-or-agent)`; legacy `("memory", user_id, flavour-or-agent)`; user `("memory", user_id, "_user")`; ids `agent:<key>`, `user:<key>`, `project:<name>`; legacy title = first 80 chars, description = first 200 chars; dedup threshold stays `MemoryConfig.dedup_threshold` (0.88); new `MemoryConfig` fields `extract=False`, `extract_every_k=3`, `extract_model=None`, `scopes=None`, `write_scopes=None`, `max_body_chars=4000`; existing defaults unchanged (`top_n=12`, `reflect_every_k=6`, `reflect_record_threshold=20`, `max_index_tokens=2000`).
- Tests: `uv run pytest <paths> -q -p no:cacheprovider`; full suite `uv run pytest tests -q -n 4 -m "not e2e" -p no:cacheprovider` (never `-n auto`). Plan A's golden test must stay green after every task.
- Commits: one per task, conventional message ending with the line `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`. Never push, never open a PR. Tick the task's checkboxes and include this plan file in the commit.

## Decisions made where the spec is open

- `Scope` carries two defaulted context fields beyond the spec's `(kind, id)`: `user_id: str = ""` and `workspace: str | None = None` (the workspace path from config). `id` is `user_id` for `user`, `workspace_key` for `project`, `flavour or agent_id` for `agent`; the workspace key of the `agent` scope is derived from `Scope.workspace`. Hosts key by `(kind, id, user_id, workspace)`.
- Ids are scope-qualified everywhere, including the `id` argument of `get`/`forget`; a prefix that does not match `scope.kind` returns `None`/`False`.
- `index` takes at most `MemoryConfig.top_n` (12) candidates per scope, in rank order, then round-robins within `budget_tokens` (chars/4 per rendered line, the `render_index` proxy). This keeps today's prompt size.
- `search` without a vector index scores by the fraction of lowercase query words present in title + description + body; zero scores are dropped.
- `maintain` consolidates the `agent` scope's layer 1 only (not `user`, not `project`).
- `resolve_scopes` includes `project` for children too (on-demand reads, as `load_project_memory` allows today; spec 3.9). Keeping project entries out of a child's index is C2's `MemoryContextProvider` job; children never write `project` (C3 write rule).
- `MemoryStore.all_records` pages `store.search` (limit 100) and keeps only items whose `namespace` equals its own: LangGraph's default `limit=10` silently capped today's reads at 10 records.
- `memory_post` (3.8) is C4; here `reflect_memory` stays the node name and becomes `async`.
- `QueuedJob.workspace` is recorded by `chat_once.submit` from `resolve_workspace_root()` (the CLI's submitting workspace).
- Embedded `create_agent`: `TurnRunner._build_config` already sets `workspace` for SDK agents too, so they are keyed by the host process workspace. Not changed here (spec 2.4 assumed it unset).

## Review Focus

1. A legacy-namespace read while keyed records exist in two workspaces must return only 3-tuple records (prefix-leak). Test: Task 6 `test_legacy_layer_has_no_prefix_leak` on a real `InMemoryStore`.
2. A cwd that is a project but a config without `workspace` must use the unkeyed namespace, never `resolve_workspace_root()`. Test: Task 4.
3. A store holding more than 10 records per namespace must index and reflect over all of them. Test: Task 5 `test_all_records_pages_past_ten`.
4. Forgetting a legacy record deletes it at its own `item.namespace`, and an inherited (layer 2) record cannot be forgotten. Test: Task 6.
5. A job recorded before this plan (no `workspace` key) must still load. Test: Task 9.

---

### Task 1: `ziro.core.aio.call` and the context types

**Files:**
- Create: `packages/ziro-core/src/ziro/core/aio.py`, `packages/ziro-core/src/ziro/context/__init__.py`, `packages/ziro-core/src/ziro/context/types.py`
- Test: `tests/test_core_aio.py`, `tests/test_context_types.py`

**Interfaces:**
- Produces:
  - `ziro.core.aio`: `async def call(fn: Callable[..., Awaitable[T] | T], *args: object) -> T`. A coroutine function is awaited on the running loop; anything else runs in `asyncio.to_thread(fn, *args)` and its result is awaited if awaitable (covers `functools.partial` of an async function).
  - `ziro.context.types` (re-exported from `ziro.context`, `__all__` = the four names):
    - `@dataclass(frozen=True) class TurnContext: config: RunnableConfig; profile: ProfileLike; user_message: str; todos: list[Todo]` (`ProfileLike` from `ziro.sources`, `Todo` from `ziro.tasks.models`; both imported under `TYPE_CHECKING` so `ziro.graph.state` can import this module without a cycle).
    - `@dataclass(frozen=True) class ContextSnapshot: key: str; version: str; text: str; ids: tuple[str, ...] | None = None` with `def diff(self, prev: "ContextSnapshot | None") -> str | None`: `None` when `prev is not None and prev.version == self.version`, else `self.text`.
    - `class ContextProvider(Protocol): key: str; order: int; async def snapshot(self, turn: TurnContext) -> ContextSnapshot | None: ...`
    - `class ContextPin(TypedDict): version: str; text: str; ids: NotRequired[list[str]]`

- [x] **Step 1: Write the failing tests**

```python
# tests/test_core_aio.py
import functools, threading
from ziro.core.aio import call

async def test_coroutine_function_runs_on_loop():
    loop_thread = threading.get_ident()
    async def f(x): return (x, threading.get_ident())
    assert await call(f, 2) == (2, loop_thread)

async def test_sync_function_runs_in_worker_thread():
    loop_thread = threading.get_ident()
    def f(x): return (x * 2, threading.get_ident())
    v, tid = await call(f, 3)
    assert v == 6 and tid != loop_thread

async def test_partial_of_async_is_awaited():
    async def f(x): return x + 1
    assert await call(functools.partial(f, 1)) == 2
```

```python
# tests/test_context_types.py
from ziro.context import ContextPin, ContextProvider, ContextSnapshot, TurnContext

def test_diff_none_when_versions_equal():
    assert ContextSnapshot("memory", "v1", "a").diff(ContextSnapshot("memory", "v1", "old")) is None

def test_diff_full_text_when_changed_or_no_prev():
    s = ContextSnapshot("memory", "v2", "new")
    assert s.diff(ContextSnapshot("memory", "v1", "old")) == "new"
    assert s.diff(None) == "new"

def test_snapshot_ids_default_none_and_frozen():
    s = ContextSnapshot("skills", "v", "t", ids=("a",))
    assert ContextSnapshot("k", "v", "t").ids is None and s.ids == ("a",)

def test_pin_shape():
    p: ContextPin = {"version": "v", "text": "t", "ids": ["a"]}
    assert set(p) == {"version", "text", "ids"}
```

- [x] **Step 2: Run** `uv run pytest tests/test_core_aio.py tests/test_context_types.py -q -p no:cacheprovider`. Expected: FAIL, `ModuleNotFoundError: No module named 'ziro.core.aio'`.
- [x] **Step 3: Implement** the interfaces above.
- [x] **Step 4: Run** the same command. Expected: PASS. Then `uv run mypy .`: `Success`.
- [x] **Step 5: Commit** `feat(context): async call helper and context provider types` (trailer).

### Task 2: Memory provider types and protocols

**Files:**
- Create: `packages/ziro-core/src/ziro/memory/provider.py`
- Test: `tests/test_memory_provider_types.py`

**Interfaces:**
- Produces (module `ziro.memory.provider`, all in `__all__`):
  - `ScopeKind = Literal["user", "project", "agent"]`; `Origin = Literal["agent", "extractor", "import"]`.
  - `@dataclass(frozen=True) class Scope: kind: ScopeKind; id: str; user_id: str = ""; workspace: str | None = None`.
  - Frozen dataclasses exactly as spec 2.2: `MemoryEntry(id, scope, title, description)`, `MemoryIndex(entries: list[MemoryEntry], version: str)`, `MemoryHit(entry, snippet, score: float)`, `MemoryItem(id, scope, title, description, body, type: str | None, salience: float, created_at: datetime, updated_at: datetime, origin: Origin)`, `MemoryDraft(title, description, body, type: str | None = None, name: str | None = None)`.
  - `@dataclass(frozen=True) class Accepted: id: str`; `Merged: into_id: str`; `Rejected: reason: str`; `SaveResult = Accepted | Merged | Rejected`.
  - `class MemoryProvider(Protocol)` with the five `async` methods of spec 2.2 (`save(..., *, origin: Origin)`), and `@runtime_checkable class MaintainableMemoryProvider(MemoryProvider, Protocol): async def maintain(self, scopes: list[Scope]) -> None`.
  - `def qualify(kind: ScopeKind, key: str) -> str` (`f"{kind}:{key}"`) and `def split_id(qid: str) -> tuple[ScopeKind, str] | None` (`None` for an unknown prefix or no colon).
  - `def render_entry(entry: MemoryEntry) -> str`: `f"- {entry.id}: {entry.description or entry.title}"`. Shared by `index` budgeting and C2's memory section.

- [x] **Step 1: Write the failing tests**

```python
from ziro.memory.provider import (Accepted, MaintainableMemoryProvider, MemoryEntry, Merged,
    Rejected, Scope, qualify, render_entry, split_id)

def test_qualified_ids_roundtrip():
    assert qualify("agent", "k1") == "agent:k1"
    assert split_id("project:pytest-flags") == ("project", "pytest-flags")
    assert split_id("bogus:x") is None and split_id("nocolon") is None

def test_render_entry_prefers_description():
    e = MemoryEntry("agent:k", Scope("agent", "coder"), "Title", "Longer description")
    assert render_entry(e) == "- agent:k: Longer description"
    assert render_entry(MemoryEntry("user:k", Scope("user", "u"), "T", "")) == "- user:k: T"

def test_maintainable_is_runtime_checkable():
    class P:
        async def index(self, scopes, budget_tokens): ...
        async def search(self, scopes, query, k): ...
        async def get(self, scope, id): ...
        async def save(self, scope, draft, *, origin): ...
        async def forget(self, scope, id): ...
        async def maintain(self, scopes): ...
    assert isinstance(P(), MaintainableMemoryProvider)

def test_save_results_are_distinct_types():
    assert {type(Accepted("a")), type(Merged("b")), type(Rejected("c"))} == {Accepted, Merged, Rejected}
```

- [x] **Step 2: Run** `uv run pytest tests/test_memory_provider_types.py -q -p no:cacheprovider`. Expected: FAIL, `ModuleNotFoundError: No module named 'ziro.memory.provider'`.
- [x] **Step 3: Implement** the interfaces above (no `Any`; `datetime` from stdlib).
- [x] **Step 4: Run** the same command. Expected: PASS. `uv run mypy .`: `Success`.
- [x] **Step 5: Commit** `feat(memory): MemoryProvider protocol and value types` (trailer).

### Task 3: `MemoryConfig` fields, schema and doctor

**Files:**
- Modify: `packages/ziro-core/src/ziro/memory/models.py` (`MemoryConfig`, new `ModelRef`), `packages/ziro-core/src/ziro/config_doctor/effects.py` (docstring date only), `apps/web/public/schemas/v1/*.schema.json` (regenerated)
- Test: `tests/test_memory_config_fields.py`

**Interfaces:**
- Produces:
  - `class ModelRef(BaseModel): provider: str | None = None; model: str` (one pair; `provider=None` means the agent's own provider).
  - `MemoryConfig` new fields, each with a `Field(description=...)` (no em-dashes): `extract: bool = False`, `extract_every_k: int = 3`, `extract_model: ModelRef | None = None`, `scopes: list[ScopeKind] | None = None` (None = all), `write_scopes: list[ScopeKind] | None = None` (None = the spec 3.7/3.9 defaults, enforced by C3), `max_body_chars: int = 4000`. `_check` adds: `extract_every_k >= 1`, `max_body_chars >= 1`. `ScopeKind` imported from `ziro.memory.provider`.

- [x] **Step 1: Write the failing tests**

```python
import pytest
from ziro.config_doctor import effects as E
from ziro.memory.models import MemoryConfig, ModelRef

def test_new_field_defaults():
    c = MemoryConfig()
    assert (c.extract, c.extract_every_k, c.extract_model, c.scopes, c.write_scopes, c.max_body_chars) == (False, 3, None, None, None, 4000)
    assert (c.top_n, c.reflect_every_k, c.reflect_record_threshold, c.max_index_tokens) == (12, 6, 20, 2000)

def test_extract_model_is_one_pair():
    c = MemoryConfig(extract_model={"provider": "anthropic", "model": "claude-x"})
    assert c.extract_model == ModelRef(provider="anthropic", model="claude-x")

def test_validators():
    with pytest.raises(ValueError): MemoryConfig(extract_every_k=0)
    with pytest.raises(ValueError): MemoryConfig(scopes=["team"])

def test_doctor_effect_for_bad_new_field_is_fails():
    # load_memory_config raises on an invalid value; the effect table already says so.
    assert E.section_effect("memory", ("extract_every_k",), unknown_key=False) == E.FAILS
```

- [x] **Step 2: Run** `uv run pytest tests/test_memory_config_fields.py -q -p no:cacheprovider`. Expected: FAIL, `AttributeError: 'MemoryConfig' object has no attribute 'extract'` (pydantic ignores the unknown kwargs today).
- [x] **Step 3: Implement** the fields; bump the `effects.py` docstring to "Derived from the loaders as of 2026-10-16" (no table change: `memory` stays a non-lenient section, so a bad value is `FAILS`). Then run `uv run ziro schema --write`.
- [x] **Step 4: Run** `uv run pytest tests/test_memory_config_fields.py tests/test_config_schemas.py tests/test_config_doctor.py tests/test_config_doctor_core.py tests/test_memory_reflection.py -q -p no:cacheprovider` and `uv run ziro schema --check`. Expected: PASS, exit 0.
- [x] **Step 5: Commit** `feat(memory): MemoryConfig extraction and scope fields` with the regenerated schemas (trailer).

### Task 4: Scope resolver and reserved segments

**Files:**
- Create: `packages/ziro-core/src/ziro/memory/scopes.py`
- Modify: `packages/ziro-core/src/ziro/core/paths.py` (new `workspace_layer_keys`), `packages/ziro-core/src/ziro/sources/` (the module defining `ProfileLike`: add `def load_memory_config(self) -> MemoryConfig`), `packages/ziro-core/src/ziro/core/agent_profiles.py` (`AgentProfile.__post_init__`), `packages/ziro-core/src/ziro/profiles/spec_profile.py` (`SpecProfile.__init__`), `packages/ziro-core/src/ziro/core/flavours.py` (`load_flavour`)
- Test: `tests/test_memory_scopes.py`

**Interfaces:**
- Produces:
  - `ziro.core.paths.workspace_layer_keys(workspace: Path) -> list[str]`: `[workspace_key(workspace)]`, plus `workspace_key(main)` when `_git_main_worktree(workspace.resolve())` returns a main repo different from it.
  - `ziro.memory.scopes`: `RESERVED_SEGMENTS: frozenset[str] = frozenset({"_user", "_ws"})`; `def check_reserved(name: str, what: str) -> None` raises `ValueError(f"{what} '{name}' is reserved for memory namespaces")`; `def agent_scope(configurable: Mapping[str, object], fallback_agent_id: str = "default") -> Scope`; `def resolve_scopes(config: RunnableConfig, profile: ProfileLike, cfg: MemoryConfig) -> list[Scope]`.
  - Resolver rules (spec 2.4): order `user`, `project`, `agent`. `user`: `Scope("user", uid, uid, None)` with `uid = configurable.get("user_id") or "default"`. `project`: only when `configurable.get("workspace")` is truthy, and `cfg.project_memory_enabled` (children included); `Scope("project", workspace_key(Path(ws)), uid, ws)`. `agent`: `Scope("agent", configurable.get("flavour") or configurable.get("agent_id") or profile.agent_id, uid, ws or None)`; `check_reserved` on that id. Then filter by `cfg.scopes` when not `None`. Never calls `resolve_workspace_root()` or `active_flavour()`.
  - `AgentProfile.__post_init__`, `SpecProfile.__init__` (on `self.agent_id`) and `load_flavour` (on the flavour name) call `check_reserved`.

- [x] **Step 1: Write the failing tests**

```python
import pytest
from ziro.memory.models import MemoryConfig
from ziro.memory.provider import Scope
from ziro.memory.scopes import agent_scope, resolve_scopes

class P: agent_id = "coder"

def cfg(**c): return {"configurable": {"user_id": "u1", "agent_id": "coder", **c}}

def test_flavour_wins_over_agent_id():
    assert agent_scope(cfg(flavour="engineering")["configurable"]).id == "engineering"

def test_full_set_order_and_ids(tmp_path):
    ws = str(tmp_path)
    from ziro.core.paths import workspace_key
    got = resolve_scopes(cfg(workspace=ws), P(), MemoryConfig())
    assert [s.kind for s in got] == ["user", "project", "agent"]
    assert got[0] == Scope("user", "u1", "u1", None)
    assert got[1] == Scope("project", workspace_key(tmp_path), "u1", ws)
    assert got[2] == Scope("agent", "coder", "u1", ws)

def test_no_workspace_is_unkeyed_even_in_a_project_cwd(tmp_path, monkeypatch):
    (tmp_path / ".ziro").mkdir(); monkeypatch.chdir(tmp_path)
    got = resolve_scopes(cfg(), P(), MemoryConfig())
    assert [s.kind for s in got] == ["user", "agent"] and got[1].workspace is None

def test_child_gets_project_scope_for_reads(tmp_path):
    from ziro.core.paths import workspace_key
    got = resolve_scopes(cfg(workspace=str(tmp_path), subagent_depth=1, agent_id="scout"), P(), MemoryConfig())
    assert [(s.kind, s.id) for s in got] == [("user", "u1"), ("project", workspace_key(tmp_path)), ("agent", "scout")]

def test_cfg_scopes_narrows(tmp_path):
    got = resolve_scopes(cfg(workspace=str(tmp_path)), P(), MemoryConfig(scopes=["agent"]))
    assert [s.kind for s in got] == ["agent"]

@pytest.mark.parametrize("name", ["_user", "_ws"])
def test_reserved_ids_rejected(name):
    from ziro.core.agent_profiles import AgentProfile
    from ziro.profiles.spec_profile import SpecProfile
    from ziro.spec import AgentSpec
    with pytest.raises(ValueError, match="reserved"): AgentProfile(agent_id=name, name=name, description="", config_dir=None)
    with pytest.raises(ValueError, match="reserved"): SpecProfile(AgentSpec(name=name))
    with pytest.raises(ValueError, match="reserved"): agent_scope({"user_id": "u", "flavour": name})

def test_worktree_layer_keys(tmp_path):
    from ziro.core.paths import workspace_key, workspace_layer_keys
    main = tmp_path / "main"; (main / ".git" / "worktrees" / "wt").mkdir(parents=True)
    wt = tmp_path / "wt"; wt.mkdir()
    (wt / ".git").write_text(f"gitdir: {main / '.git' / 'worktrees' / 'wt'}\n", encoding="utf-8")
    assert workspace_layer_keys(wt) == [workspace_key(wt), workspace_key(main)]
    assert workspace_layer_keys(main) == [workspace_key(main)]
```

Add a flavour case beside the existing flavour-loader tests: a `flavour.yaml` in a folder named `_ws` makes `load_flavour` raise `ValueError` matching `reserved`.

- [x] **Step 2: Run** `uv run pytest tests/test_memory_scopes.py -q -p no:cacheprovider`. Expected: FAIL, `ModuleNotFoundError: No module named 'ziro.memory.scopes'`.
- [x] **Step 3: Implement** the interfaces above.
- [x] **Step 4: Run** `uv run pytest tests/test_memory_scopes.py tests/test_spec_profile.py tests/test_subagent_md.py -q -p no:cacheprovider` plus every test file matching `grep -l load_flavour tests/*.py`. Expected: PASS.
- [x] **Step 5: Commit** `feat(memory): scope resolver keyed by config, reserved namespace segments` (trailer).

### Task 5: `MemoryStore` and `MemoryRecord` support

**Files:**
- Modify: `packages/ziro-core/src/ziro/memory/store.py` (`MemoryStore`), `packages/ziro-core/src/ziro/memory/models.py` (`MemoryRecord`)
- Test: `tests/test_memory_reflection.py` (append)

**Interfaces:**
- Produces:
  - `MemoryRecord` gains `title: str | None = None`, `description: str | None = None`, `type: str | None = None`; `to_value`/`from_item` carry them (missing keys read `None`). `source` keeps its strings; new writes store the `Origin` (`"agent"`/`"extractor"`/`"import"`), and readers map any other value to `"agent"`.
  - `MemoryStore.__init__(self, store, cfg, user_id, agent_id="default", *, namespace: tuple[str, ...] | None = None)`: `namespace` overrides `("memory", user_id, agent_id)`. Property `namespace -> tuple[str, ...]`.
  - `MemoryStore.upsert_record(self, rec_in: MemoryRecord) -> tuple[str, bool]` (id, merged): today's `upsert` body (lock, dedup, merge or put) using `rec_in`'s fields for a new record; `upsert(content, source="tool") -> str` wraps it.
  - `MemoryStore.all_records()`: loops `store.search(ns, limit=100, offset=n)` until a short page; keeps items with `item.namespace == ns`.

- [x] **Step 1: Write the failing tests** (append; the current test module uses `FakeStore`, so the new namespace tests use LangGraph `InMemoryStore`)

```python
def test_all_records_pages_past_ten():
    store = InMemoryStore(); mem = MemoryStore(store, MemoryConfig(), "u1", "a")
    for i in range(25):
        store.put(("memory", "u1", "a"), f"k{i}", {"content": f"fact {i}"})
    assert len(mem.all_records()) == 25

def test_all_records_ignores_sub_namespaces():
    store = InMemoryStore()
    store.put(("memory", "u1", "a"), "own", {"content": "own"})
    store.put(("memory", "u1", "a", "deeper"), "sub", {"content": "sub"})
    assert [r.id for r in MemoryStore(store, MemoryConfig(), "u1", "a").all_records()] == ["own"]

def test_namespace_override_and_upsert_record_reports_merge():
    store = InMemoryStore(); ns = ("memory", "u1", "_ws", "repo-1234abcd", "a")
    mem = MemoryStore(store, MemoryConfig(), "u1", "a", namespace=ns)
    rid, merged = mem.upsert_record(MemoryRecord(id="x", content="likes uv", title="uv", source="agent"))
    assert merged is False and store.get(ns, rid).value["title"] == "uv"
    rid2, merged2 = mem.upsert_record(MemoryRecord(id="y", content="likes uv", source="agent"))
    assert (rid2, merged2) == (rid, True)
```

- [x] **Step 2: Run** `uv run pytest tests/test_memory_reflection.py -q -p no:cacheprovider`. Expected: FAIL (`unexpected keyword argument 'namespace'`, 10 != 25).
- [x] **Step 3: Implement** the interfaces above.
- [x] **Step 4: Run** `uv run pytest tests/test_memory_reflection.py tests/test_save_memory_scope.py -q -p no:cacheprovider`. Expected: PASS.
- [x] **Step 5: Commit** `fix(memory): page store reads past ten and allow namespace override` (trailer).

### Task 6: `ZiroMemoryProvider`, `user` and layered `agent` scopes

**Files:**
- Create: `packages/ziro-core/src/ziro/memory/ziro_provider.py`
- Test: `tests/test_ziro_memory_provider.py`

**Interfaces:**
- Consumes: Tasks 2, 4, 5.
- Produces:
  - `class ZiroMemoryProvider` (satisfies `MaintainableMemoryProvider`): `__init__(self, store: BaseStore, cfg: MemoryConfig, *, reflector: ReflectFn | None = None)`. Sync core: `index_sync(scopes: list[Scope], budget_tokens: int) -> MemoryIndex`, `search_sync(scopes, query: str, k: int) -> list[MemoryHit]`, `get_sync(scope, id: str) -> MemoryItem | None`, `save_sync(scope, draft: MemoryDraft, *, origin: Origin) -> SaveResult`, `forget_sync(scope, id: str) -> bool`, `maintain_sync(scopes) -> None`, `layer_of(scope, id: str) -> Literal["own", "inherited", "legacy"] | None`, `active_count(scope: Scope) -> int` (layer 1 non-tombstoned). Each `async def` of the protocol is `return await asyncio.to_thread(self.<name>_sync, ...)`.
  - `def agent_layers(scope: Scope, cfg: MemoryConfig) -> list[tuple[str, ...]]` (most specific first): keyed (`scope.workspace` set) gives `[("memory", uid, "_ws", k0, id)]`, plus `("memory", uid, "_ws", k1, id)` when `workspace_layer_keys` has a second key and `cfg.inherit_from_parent`, plus legacy `("memory", uid, id)`; unkeyed gives `[("memory", uid, id)]` (read-write). User scope namespace: `("memory", uid, "_user")`.
  - `def memory_provider_for(profile: ProfileLike, store: BaseStore, *, reflector: ReflectFn | None = None) -> MemoryProvider`: returns `ZiroMemoryProvider(store, profile.load_memory_config(), reflector=reflector)`. C3 extends it for host providers.
  - Rules (spec 2.5): reads walk layers, first hit on a key wins; writes and dedup only in layer 1 (`MemoryStore(..., namespace=layer1).upsert_record`), so `Merged.into_id` names a layer 1 record and a duplicate of a legacy record is a new layer 1 record; `forget` finds the hit's `Item` and deletes at `item.namespace`; layer 2 refuses (`False`); empty body gives `Rejected("empty")`. Legacy mapping: `title = content[:80]`, `description = content[:200]` when the record has none. Ranking within a layer: `MemoryStore._rank`. `index` merges per-scope candidates (top `cfg.top_n` each) round-robin across scopes until `budget_tokens` (cost `len(render_entry(e)) // 4 + 1`); a scope whose next entry does not fit stops, others continue. `MemoryIndex.version` = sha1 of the joined rendered lines. `search` uses `store.search(ns, query=..., limit=k)` per layer when `getattr(store, "index_config", None)` is set (score = `item.score`), else the word-fraction score; merges layers by score, drops lower-layer hits whose key a higher layer returned, returns the top `k`; `snippet` = body `[:200]`.

- [x] **Step 1: Write the failing tests** (real `InMemoryStore`; `A = Scope("agent", "coder", "u1", str(ws_a))`, workspaces are `tmp_path` subdirs)

```python
async def test_save_in_workspace_a_invisible_in_b(): ...
    # save via A, index(B) has no entry; same for a child scope Scope("agent", "scout", "u1", ws_a) vs ws_b

async def test_legacy_records_read_everywhere_mapped_never_written():
    store.put(("memory", "u1", "coder"), "old", {"content": "x" * 300})
    e = (await prov.index([A], 2000)).entries[0]
    assert (e.id, e.title, e.description) == ("agent:old", "x" * 80, "x" * 200)
    await prov.save(A, MemoryDraft("t", "d", "new fact"), origin="agent")
    assert [i.key for i in store.search(("memory", "u1", "coder"))] == ["old"]

async def test_legacy_layer_has_no_prefix_leak():
    # keyed records a1 (in A) and b1 (in B) plus one legacy record "old"
    assert {tuple(i.namespace) for i in store.search(("memory", "u1", "coder"), limit=100)} == {("memory", "u1", "coder")}
    assert [r.id for r in MemoryStore(store, MemoryConfig(), "u1", "coder").all_records()] == ["old"]
    assert {e.id for e in (await prov.index([A], 2000)).entries} == {"agent:a1", "agent:old"}

async def test_forget_legacy_deletes_at_item_namespace(): ...   # forget(A, "agent:old") is True; gone from store
async def test_worktree_reads_main_but_cannot_forget(): ...      # worktree scope reads main's keyed record; forget -> False; layer_of -> "inherited"
async def test_unkeyed_scope_reads_and_writes_legacy_namespace(): ...  # Scope("agent","coder","u1",None) saves into ("memory","u1","coder")
async def test_flavour_isolation_and_user_scope_across_flavours(): ...
    # agent scope "research" never sees "engineering" records; Scope("user","u1","u1") entries visible from both
async def test_dedup_only_layer1():
    r1 = await prov.save(A, MemoryDraft("t", "d", "prefers uv"), origin="agent")
    r2 = await prov.save(A, MemoryDraft("t", "d", "prefers uv"), origin="agent")
    assert isinstance(r1, Accepted) and r2 == Merged(r1.id)
    store.put(("memory", "u1", "coder"), "leg", {"content": "uses ruff"})
    assert isinstance(await prov.save(A, MemoryDraft("t", "d", "uses ruff"), origin="agent"), Accepted)  # legacy dup saved as new
async def test_round_robin_index_within_budget():
    # 5 user + 5 agent records of ~40 chars, budget 30 tokens -> entries alternate user/agent and total cost <= 30
async def test_ids_qualified_and_same_key_distinct(): ...    # same key "k" in user and agent scopes -> "user:k", "agent:k"; get(A, "user:k") is None
async def test_async_methods_run_off_loop(monkeypatch):
    seen = []; real = prov.index_sync
    monkeypatch.setattr(prov, "index_sync", lambda *a: (seen.append(threading.get_ident()), real(*a))[1])
    await prov.index([A], 100)
    assert seen and seen[0] != threading.get_ident()
```

Write the elided bodies with the stated assertions; keep each test under 15 lines.

- [x] **Step 2: Run** `uv run pytest tests/test_ziro_memory_provider.py -q -p no:cacheprovider`. Expected: FAIL, `ModuleNotFoundError`.
- [x] **Step 3: Implement** the interfaces above for `user` and `agent` scopes (project in Task 7).
- [x] **Step 4: Run** the same command. Expected: PASS. `uv run mypy .`: `Success`.
- [x] **Review follow-up:** semantic search uses one bounded store query per layer and treats unembedded items as score 0; regression test uses indexed `InMemoryStore`.
- [x] **Step 5: Commit** `feat(memory): ZiroMemoryProvider with workspace-keyed agent layers` (trailer).

### Task 7: `project` scope and `maintain`

**Files:**
- Modify: `packages/ziro-core/src/ziro/memory/ziro_provider.py`
- Test: `tests/test_ziro_memory_provider.py` (append)

**Interfaces:**
- Consumes: `ziro.memory.project_memory` (`read_facts`, `write_fact`, `forget_fact`, `_slug`), all with `workspace=Path(scope.workspace)`.
- Produces: project rows: `id = "project:<fact.name>"`, `title = name`, `description = fact.description`, `type = fact.type`, `origin = "agent"`, salience 0.5, timestamps from the file mtime. `save` key = `draft.name` else today's slug rule (`content.strip().split("\n", 1)[0][:40]`), type = `draft.type or "convention"`, returns `Accepted("project:<name>")`. `forget` only for `fact.layer == 0`; `layer_of` gives `"own"` for layer 0, `"inherited"` otherwise. `maintain_sync(scopes)`: for each `agent` scope, `MemoryStore(namespace=layer 1)`; `consolidated = reflector(mem.all_records())`; `mem.apply_reflection(consolidated)`; no-op when `reflector is None`; exceptions logged with `logger.warning` and swallowed.

- [x] **Step 1: Write the failing tests**

```python
async def test_project_scope_roundtrip_and_inherited_forget_refused(tmp_path): ...
    # write_fact in main repo layer; worktree Scope("project", key, "u1", str(wt)) indexes "project:<name>",
    # forget -> False, layer_of -> "inherited"; save(name="own-fact") then forget -> True
async def test_maintain_only_touches_layer1():
    seen = []
    prov = ZiroMemoryProvider(store, MemoryConfig(), reflector=lambda recs: (seen.extend(r.id for r in recs), recs)[1])
    # records in layer 1, the worktree's main layer and legacy
    await prov.maintain([A_worktree])
    assert seen == ["own1"]                       # never sees layer 2 or 3
    assert legacy_and_main_values_unchanged(store)
```

- [x] **Step 2: Run** `uv run pytest tests/test_ziro_memory_provider.py -q -p no:cacheprovider`. Expected: FAIL on the new tests.
- [x] **Step 3: Implement.**
- [x] **Step 4: Run** `uv run pytest tests/test_ziro_memory_provider.py tests/test_project_memory.py -q -p no:cacheprovider`. Expected: PASS.
- [x] **Step 5: Commit** `feat(memory): project scope and layer-1-only maintain` (trailer).

### Task 8: Reflection, prompt block and `save_memory` through the provider

**Files:**
- Modify: `packages/ziro-core/src/ziro/memory/node.py` (`make_reflect_memory_node`), `packages/ziro-core/src/ziro/graph/graph.py` (`_build_reflect_node`), `packages/ziro-core/src/ziro/graph/nodes.py` (`make_agent_node` memory block, `make_memory_tools.save_memory`)
- Test: `tests/test_memory_reflection.py` (rewrite the three `test_node_*` tests), `tests/test_save_memory_scope.py`

**Interfaces:**
- Consumes: Tasks 4-7.
- Produces:
  - `make_reflect_memory_node(provider: MemoryProvider | None, cfg: MemoryConfig, profile: ProfileLike) -> Callable[[AgentState, RunnableConfig], Awaitable[dict[str, object]]]` (async node). Disabled (`not cfg.enabled` or `provider is None`) returns `{}`. Else `count = reflect_turn_count + 1`; `scopes = resolve_scopes(config, profile, cfg)`; due when `count % cfg.reflect_every_k == 0`, or when `provider` is a `ZiroMemoryProvider` and its `active_count(agent scope) > cfg.reflect_record_threshold`. When due and `isinstance(provider, MaintainableMemoryProvider)`: `await provider.maintain(scopes)` in `try/except Exception` (`logger.warning`). Returns `{"reflect_turn_count": count}`.
  - `_build_reflect_node(profile, store)` builds the reflector as today and returns `make_reflect_memory_node(memory_provider_for(profile, store, reflector=reflector), cfg, profile)`.
  - Agent node: `memories` = `[e.description or e.title for e in ZiroMemoryProvider(store, mem_cfg).index_sync([agent_scope(cfg, profile.agent_id)], mem_cfg.max_index_tokens).entries]`, rendered as today (`"- " + "\n- ".join(...)` or `"None yet."`). C2 deletes this block.
  - `save_memory` tool, non-project path: `ZiroMemoryProvider(store, cfg).save_sync(agent_scope(configurable), MemoryDraft(title=content[:80], description=content[:200], body=content), origin="agent")`; returns today's `f"Saved to memory: {content[:100]}"`. Project path unchanged.

- [x] **Step 1: Write the failing tests**

```python
async def test_reflection_uses_flavour_scope_like_reads():   # regression: memory/node.py built it from agent_id
    store = InMemoryStore(); ws = str(tmp_path)
    ns = ("memory", "u1", "_ws", workspace_key(tmp_path), "research")
    store.put(ns, "r1", {"content": "fact"})
    seen = []
    prov = ZiroMemoryProvider(store, MemoryConfig(reflect_every_k=1), reflector=lambda recs: (seen.extend(r.id for r in recs), recs)[1])
    node = make_reflect_memory_node(prov, MemoryConfig(reflect_every_k=1), _Prof("analyst"))
    out = await node({"reflect_turn_count": 0}, {"configurable": {"user_id": "u1", "agent_id": "analyst", "flavour": "research", "workspace": ws}})
    assert out == {"reflect_turn_count": 1} and seen == ["r1"]

async def test_node_disabled_returns_empty(): ...          # same assertions as today, awaited
async def test_node_under_cadence_counts_only_no_llm(): ... # reflect_every_k=6, threshold 100 -> {"reflect_turn_count": 1}, reflector not called
async def test_node_due_turn_invokes_reflector_and_writes(): ...  # keeps today's assertions, awaited

def test_save_memory_default_lands_in_keyed_layer(tmp_path):
    # tools = make_memory_tools(store, MemoryConfig()); save_memory.invoke({"content": "likes uv"}, {"configurable": {"user_id": "u1", "agent_id": "coder", "workspace": str(tmp_path)}})
    # -> record under ("memory", "u1", "_ws", workspace_key(tmp_path), "coder"); nothing under ("memory", "u1", "coder")
```

`_Prof(agent_id)` is a two-member stub: `agent_id` and `load_memory_config()` returning the test's `MemoryConfig`. `workspace_key` is `ziro.core.paths.workspace_key`.

`tests/test_nodes.py` has four tests that monkeypatch the removed seams `nodes_mod.load_memories` / `nodes_mod._save_memory` (`grep -n "load_memories\|_save_memory" tests/test_nodes.py`). Swap the seam to `ZiroMemoryProvider.index_sync` / `ZiroMemoryProvider.save_sync` (monkeypatch on the class, record the `Scope` argument) and keep each assertion: flavour beats agent id (`scope.id == "<flavour>"`), no flavour falls back to agent id.

Update any assertion in `tests/test_save_memory_scope.py` that read `("memory", uid, agent)` for a config carrying `workspace` to the keyed namespace (keep the assertion, change the namespace only).

- [x] **Step 2: Run** `uv run pytest tests/test_memory_reflection.py tests/test_save_memory_scope.py -q -p no:cacheprovider`. Expected: FAIL.
- [x] **Step 3: Implement** the interfaces above.
- [x] **Step 4: Run** `uv run pytest tests/test_memory_reflection.py tests/test_save_memory_scope.py tests/test_nodes.py tests/test_embeddable_sources_golden.py tests/test_create_agent.py -q -p no:cacheprovider`. Expected: PASS (golden unchanged: empty memory still renders `None yet.`).
- [x] **Step 5: Commit** `fix(memory): reflection and saves use the resolved scope (flavour bug)` (trailer).

### Task 9: Thread `workspace` into child, queue and scenario configs

**Files:**
- Modify: `packages/ziro-core/src/ziro/subagents/orchestrator.py` (`run_subagent`, the `child_config` literal), `packages/ziro-core/src/ziro/queue/models.py` (`QueuedJob`), `packages/ziro-core/src/ziro/queue/worker.py` (`WorkerPool.submit`, `WorkerPool._job_config`), `packages/ziro-cli/src/ziro_cli/cli/chat_once.py` (`submit`), `packages/ziro-cli/src/ziro_cli/cli/run_scenarios.py` (`run_scenario` config)
- Test: `tests/test_workspace_threading.py`

**Interfaces:**
- Produces: child `configurable` gets `"workspace": cfg["workspace"]` only when the parent's is truthy. `QueuedJob.workspace: str | None = None` (round-trips via `to_value` / `QueuedJob.from_item`; old records read `None`). `WorkerPool.submit(..., workspace: str | None = None)`; `_job_config` adds `"workspace": job.workspace` when not `None`. `chat_once.submit` passes `workspace=str(resolve_workspace_root())`. `run_scenario` adds `"workspace": str(resolve_workspace_root())`.

- [x] **Step 1: Write the failing tests**

```python
async def test_child_inherits_parent_workspace(monkeypatch, tmp_path):
    # reuse tests/test_subagents.py helpers: _FakeChildGraph, _spawn_ctx, _policy, _config
    cfg = _config(thread_id="p"); cfg["configurable"]["workspace"] = str(tmp_path)
    await orchestrator.run_subagent("researcher", "t", state={"subagent_runs": []}, config=cfg, spawn_ctx=_spawn_ctx(), policy=_policy())
    child = fake.calls[0][1]["configurable"]
    assert child["workspace"] == str(tmp_path)
    assert agent_scope(child).workspace == str(tmp_path)

def test_queued_job_workspace_roundtrip_and_legacy_none():
    job = QueuedJob(job_id="j", user_id="u", agent_id="a", thread_id="t", message="m", created_at="2026-01-01T00:00:00+00:00", workspace="/w")
    item = Item(value=job.to_value(), key="j", namespace=("jobs", "u"), created_at=..., updated_at=...)
    assert QueuedJob.from_item(item).workspace == "/w"
    legacy = {k: v for k, v in job.to_value().items() if k != "workspace"}
    assert QueuedJob.from_item(Item(value=legacy, ...)).workspace is None

def test_queue_job_and_interactive_turn_share_namespace(tmp_path):
    job = QueuedJob(..., workspace=str(tmp_path))
    _, rcfg = pool._job_config(job)
    interactive = {"user_id": "u1", "agent_id": job.agent_id, "flavour": None, "workspace": str(tmp_path)}
    assert agent_layers(agent_scope(rcfg["configurable"]), MemoryConfig()) == agent_layers(agent_scope(interactive), MemoryConfig())

def test_job_without_workspace_has_no_key():
    _, rcfg = pool._job_config(QueuedJob(...))
    assert "workspace" not in rcfg["configurable"]
```

(`Item` from `langgraph.store.base`, timestamps `datetime.now(timezone.utc)`; `pool` built as in `tests/test_queue.py::test_job_config_carries_flavour_and_scopes_out_of_flavour_agent`.)

- [x] **Step 2: Run** `uv run pytest tests/test_workspace_threading.py -q -p no:cacheprovider`. Expected: FAIL (`KeyError: 'workspace'`, unexpected keyword).
- [x] **Step 3: Implement.**
- [x] **Step 4: Run** `uv run pytest tests/test_workspace_threading.py tests/test_queue.py tests/test_subagents.py -q -p no:cacheprovider`. Expected: PASS.
- [x] **Step 5: Commit** `feat(memory): thread workspace into subagent, queue and scenario configs` (trailer).

### Task 10: Final gates

**Files:** none new (fixes only where a gate fails within this plan's changes); append to `docs/superpowers/plans/2026-10-16-nightly-log.md`.

- [x] **Step 1:** `uv run pytest tests -q -n 4 -m "not e2e" -p no:cacheprovider`. Expected: no failures beyond the baseline list in `.nightly/baseline-failures.txt`.
- [x] **Step 2:** `uv run mypy .`. Expected: `Success: no issues found`; `git diff <C1 start commit> -- packages | grep -n "^+.*\bAny\b"` shows no new declared `Any` (the C1 start commit is Plan A's last commit; record it in the nightly log before Task 1).
- [x] **Step 3:** `uv run ziro schema --write && git status --short apps/web/public/schemas` (expected: no changes beyond Task 3's commit) and `uv run ziro schema --check` (exit 0). `uv run pytest tests/test_config_schemas.py tests/test_config_doctor.py -q -p no:cacheprovider`: PASS.
- [x] **Step 4:** `uv run ziro config doctor --json > /dev/null; echo $?` on the bundled config. Expected: the "C1 start doctor code" from the nightly log (the new `MemoryConfig` fields validate with defaults; effects table unchanged by design, Task 3).
- [x] **Step 5:** Append the C1 entry to the nightly log (tasks, commits, the "Decisions made" list above, gate results) and commit `docs(nightly): C1 interfaces log` (trailer).
