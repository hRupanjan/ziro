# Embeddable Sources Plan B (new behaviour) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Ship rollout steps 3-6 of the embeddable-sources spec: the spawn-time permission ceiling, host `sources`/`skills`/`agents` arguments with non-legacy skill discovery over the context channel, durable host jobs via `Agent.submit`, and the embedding docs.

**Architecture:** A pure `ceiling_withheld` verdict (new `ziro/subagents/ceiling.py`) runs once per spawn inside `run_subagent` and strips mutating tools from the rights a child may inherit. `SkillLibrary.context_snapshot` renders a frozen `SkillsSnapshot` that the C2 `skills` provider maps onto a `ContextSnapshot`; skill tools enforce the per-turn pin stored in `state["context"]["skills"]["ids"]`. Host queue jobs carry a `host_handle` into a process-local binding map in `ziro/queue/host_jobs.py`.

**Tech Stack:** Python 3.11, LangGraph, LangChain tools, pydantic, pytest (async tests run through the `tests/conftest.py` hook, no marker), mypy.

**Spec:** `docs/superpowers/specs/2026-10-10-embeddable-sources-design.md` (sections 2.3, 3, 3.2, 4, 5.3, 6, 7 steps 3-6; success criteria 3, 5, 6). Context provider contract: `docs/superpowers/specs/2026-10-16-context-channel-design.md` 2.1, 2.1.1, 3.3.

**Preconditions:** Plan A, C1, C2 and C3 are merged on this branch. Paths below are `packages/ziro-core/src/ziro/...` (engine) and `packages/ziro-cli/src/ziro_cli/...` (CLI). Tests live in the repo-root `tests/` (there is no `packages/ziro-core/tests`). Line numbers are as of `b1c5104` and will have drifted after Plan A/C2; locate code by the named symbol.

## Consumes from Plan A

Verbatim against `docs/superpowers/plans/2026-10-16-embeddable-sources-plan-a.md` ("Surface handed to Plan B" and Tasks 3-9). Plan A is authoritative; if merged code differs, follow the code.

1. `ziro.sources` re-exports (Plan A Tasks 3-7): `Source` (`@runtime_checkable`; `id`, `files(prefix)`, `read(path)`, `version()`), `LocalSource`, `Origin = Literal["bundled", "workspace", "plugin", "host"]`, `Diagnostic`, `UnsafePathError`, `check_rel_path`, `safe_id`, `next_token`, `DirectorySource`, `MappingSource`, `StoreSource`, `SkillLibrary`, `SkillMeta`, `SkillHit`, `SkillDiscovery`, `DEFAULT_REF_EXTENSIONS`, `SubagentLibrary`, `AgentMeta`, `ProfileLike`, `ZiroDefaults`, `default_skill_library`, `default_subagent_library`.
2. `DirectorySource(path: str | Path, layout: Literal["bundle", "skills", "agents"] = "bundle", *, id: str | None = None)` with attr `root: Path`; a missing root yields `files() == []` (the constructor does not raise). `MappingSource(files: Mapping[str, str], *, id: str | None = None)` (keys go through `check_rel_path`, which rejects `:`).
3. `StoreSource(store: BaseStore, namespace: tuple[str, ...], ttl: float = 5.0, *, id: str | None = None)` with `@staticmethod put(store, namespace, path: str, text: str) -> None`.
4. `SkillLibrary(sources: Sequence[Source], *, ref_extensions: frozenset[str] | Callable[[], frozenset[str]] = DEFAULT_REF_EXTENSIONS, max_file_bytes: int = 262_144, max_entries: int = 500)` in `ziro/sources/skills.py`; attrs `token: int`, `scope: frozenset[str] | None`; `catalog() -> list[SkillMeta]`, `meta(skill_id) -> SkillMeta | None`, `search(query: str, k: int) -> list[SkillHit]`, `ref_files(skill_id) -> list[str]`, `read(skill_id, rel_path) -> str` (`KeyError` for unknown/out-of-scope ids, `FileNotFoundError`, `UnsafePathError`), `scoped(ids) -> SkillLibrary`, `version() -> str`, `refresh(force: bool = False) -> bool`, `stats() -> dict[str, int]`, `index()`. `catalog`/`search`/`index`/`stats` call `refresh()` first (per-call cadence). `SkillMeta(skill_id, name, description, source_id, origin, plugin, path)`, `plugin` = short plugin name (owner id's last `/` segment).
5. `SkillDiscovery = Literal["legacy", "auto", "catalog", "search"]` defined in `ziro/sources/skills.py`.
6. `SubagentLibrary(sources: Sequence[Source], specs: Sequence[AgentSpec] = (), *, max_entries: int = 500)` in `ziro/sources/subagents.py`; `catalog(include_disabled: bool = True) -> list[AgentMeta]` (spec ids are `spec_profile._slug(spec.name)`, a spec beats a file), `profile(agent_id) -> ProfileLike`, `profiles(include_disabled: bool = True)`, `version()`, `token`.
7. `ProfileLike(Protocol)` in `ziro/sources/subagents.py`: `agent_id`, `name`, `description`, `enabled`, `model`, `provider`, `reasoning_effort`, `skills`, `load_tool_policy()`, `load_agent_config()`, `load_compaction_config()`, `load_retry_config()`. It does **not** declare `skill_library`/`subagent_library`/`skill_discovery`; Task 4 adds them plus `skill_catalog_limits`.
8. `default_skill_library() -> SkillLibrary` (`ziro/sources/skills.py`) and `default_subagent_library() -> SubagentLibrary` (`ziro/sources/subagents.py`): lazy process singletons.
9. `AgentProfile` and `SpecProfile` have `@property` `skill_library`, `subagent_library` (the default singletons) and `skill_discovery` (`"legacy"`); not dataclass fields. Task 4 makes `SpecProfile`'s return host libraries and the spec's mode.
10. `ziro/rag/retriever.py`: `make_skill_tools() -> list[BaseTool]` (`[search_skills, load_skill_ref]`); `make_rag_tools()` returns `[search_rag, *make_skill_tools()]` (registered under `rag` by the untouched `tools/bootstrap.py`); private `_skill_library(config: RunnableConfig | None) -> SkillLibrary` (`configurable["skill_library"]` if a `SkillLibrary`, else `default_skill_library()`); `_list_skill_refs(library: SkillLibrary, skill_name: str) -> list[str]`; the reference footer is built inline in `search_skills`; `_filter_plugin_skills`, `_skill_plugin_blocked` kept.
11. Nothing in Plan A sets `configurable["skill_library"]` on a top-level run (Task 4 does it in `TurnRunner._build_config`; Task 7 for host jobs).
12. `ziro/subagents/orchestrator.py`: `SpawnContext` last fields `subagents: "SubagentLibrary | None" = None`, `skills: "SkillLibrary | None" = None`; `get_child_graph(agent_id, parent_rights, *, store, checkpointer, registry, provider, model, reasoning_effort=None, subagents: "SubagentLibrary | None" = None)` with the LRU key over `rights_fp`; `_child_profile(agent_id: str, subagents: "SubagentLibrary | None") -> ProfileLike`; `_spawnable_profiles(subagents) -> list[ProfileLike]`; `_is_allowed_child(agent_id, policy, subagents: "SubagentLibrary | None" = None) -> bool`; `_child_skill_library(parent_configurable: Mapping[str, object], spawn_ctx: SpawnContext, child_profile: ProfileLike) -> SkillLibrary`; `run_subagent` holds `child_profile` and passes `spawn_ctx.subagents` to every lookup.
13. `ziro/subagents/tool.py`: `_enumerate_children(policy: SpawnPolicy, subagents: "SubagentLibrary | None" = None) -> str`; `make_subagent_tools` passes `spawn_ctx.subagents`. Both `SpawnContext(...)` sites pass `subagents=getattr(self.profile, "subagent_library", None), skills=getattr(self.profile, "skill_library", None)`.
14. Golden test `tests/test_embeddable_sources_golden.py` (fixture `tests/fixtures/embeddable_sources_golden.json`) stays green throughout Plan B and is never re-recorded.

Left to Plan B by Plan A, and where this plan does it: host libraries in `SpecProfile` and `create_agent`/`AgentSpec` args (Task 4); `configurable["skill_library"]` in `TurnRunner._build_config` (Task 4) and host jobs (Task 7); `context_snapshot` (Task 3); turn pinning and once-per-turn version checks (Task 5); ceiling (Tasks 1-2); queue (Task 7).

## Consumes from C2

Items 2-4 are not pinned by the context-channel spec; they are pinned here so the C2 plan can match them.

1. Package `ziro.context` exports `ContextProvider`, `ContextSnapshot`, `TurnContext`, `ContextPin` exactly as context spec 2.1 and 3.3.
2. `ContextSnapshot` is a frozen dataclass `(key: str, version: str, text: str, ids: tuple[str, ...] | None = None)`. The `context` node copies `snapshot.ids` into `ContextPin["ids"]` (as a list) when not `None`, rebuilds the previous value as `ContextSnapshot(key, pin["version"], pin["text"], ids=tuple(pin["ids"]) if "ids" in pin else None)`, and calls `current.diff(previous)` on the object the provider returned, so a subclass override runs.
3. The `skills` slot is `ziro/context/skills.py::SkillsContextProvider` with `key = "skills"`, `order = 30`, already in C2's built-in provider list; C2's `snapshot` returns `None`. C2 catches provider raises/timeouts and keeps the last pin (context spec 4.1), so the provider does not catch.
4. `AgentState["context"]: dict[str, ContextPin]`; the node runs at turn start with the graph's own run config, so `TurnContext.config["configurable"]["skill_library"]` is the run-config library.
5. The static system prompt is still produced by `BASE_SYSTEM.format(...)` in `ziro/graph/nodes.py` (agent node) and `ziro/graph/graph.py` (compaction `base_system_tokens`).

## Global Constraints

- No em-dashes in user-facing text (tool results, prompts, docs, error messages).
- Never write stdout or stderr from the graph background thread. All new code logs with loguru (`from loguru import logger`, which the CLI redirects to a file), like `ziro/subagents/orchestrator.py`; never stdlib `logging` (its last-resort handler writes warnings to stderr).
- `RunnableConfig` injects only when annotated exactly `RunnableConfig` (tool params use `Annotated[RunnableConfig, InjectedToolArg]`; never `| None`). Tests pass config as the second `invoke` argument.
- Provider and model resolve as one pair, never independently (host jobs reuse `TurnRunner._build_llm()`).
- A subagent evaluates its own permission policy, so a HITL-gated parent must not yield a shell-capable or write-capable child. The ceiling is fail-closed: an error loading grants means no grants, never "no ceiling".
- Keep `uv run mypy .` green; no new declared `Any`; replace any you touch with the concrete type.
- UI snapshot tests are Linux-only; regenerate only on Linux if a TUI change forces it (none expected).
- Spec values: `skill_catalog_limits=(30, 6000)`, description cut 200 chars, `mutating_globs` default `("fs_write:*", "shell:*")`, `host_handle = f"host-{uuid4().hex}"`, failure text `"host sources unavailable after restart"`.
- No new config fields: `SpawnPolicy.inherit_permissions` keeps its schema; only its inline comment changes.
- Tests: `uv run pytest <path> -q`; full suite `uv run pytest tests -q -n 4 -m "not e2e" -p no:cacheprovider` (never `-n auto`, never without `-m "not e2e"`). Test functions stay unannotated (repo style), so test fakes need not satisfy protocols under mypy.
- Before every commit run `uv run mypy .` (expected `Success: no issues found`). Commits: conventional message ending with `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`. Never push, never open a PR. Tick the task's checkboxes and include this plan file in every task commit (the explicit `git add` lists below omit it; add it).

## Review Focus

1. A depth-1 child that spawns a grandchild (its config carries `scoped_skills`, so `resolve_spec` is passthrough) must still be ceiling-filtered by the top parent's policy. Test in Task 2.
2. Skill descriptions with newlines, markdown or more than 200 chars must render as one catalog line cut to 200 chars. Test in Task 3.
3. An `auto` library that grows past the limit mid-thread flips catalog to search; the next turn must get the full search line, not an id diff. Test in Task 3.
4. A host `Agent` closed while its jobs are still queued must drop their handles; those jobs then fail explicitly and never fall back to `ZiroDefaults`. Test in Task 7.
5. A store that raises while loading durable grants at spawn must yield no grants (more withholding), never skip the ceiling. Test in Task 1.

---

### Task 0: Baseline

- [x] **Step 1:** Confirm `.nightly/baseline-failures.txt` exists (written by the runbook Setup before Plan A; `wc -l < .nightly/baseline-failures.txt`). It is the baseline for this plan: later tasks must add no failures beyond it; pre-existing ones are out of scope.

### Task 1: `SpawnCeiling` and the pure verdict

**Files:**
- Create: `packages/ziro-core/src/ziro/subagents/ceiling.py`
- Modify: `packages/ziro-core/src/ziro/subagents/orchestrator.py` (`SpawnContext`, around lines 55-73)
- Modify: `packages/ziro-core/src/ziro/runtime/runner.py` (`TurnRunner._wire_graph`, around 636-668)
- Modify: `packages/ziro-cli/src/ziro_cli/commands/session.py` (`ChatSession._bind_graph`, around 310-335)
- Test: `tests/test_spawn_ceiling.py`

**Interfaces:**
- Produces:
  - `@dataclass(frozen=True) class SpawnCeiling: policy: PermissionPolicy; modes_config: ModesConfig | None; mutating_globs: tuple[str, ...]; agent_id: str`
  - `default_spawn_ceiling() -> SpawnCeiling` (`PermissionPolicy()`, `None`, `("fs_write:*", "shell:*")`, `"default"`)
  - `build_spawn_ceiling(profile: object) -> SpawnCeiling`
  - `ceiling_withheld(ceiling: SpawnCeiling, qnames: Iterable[str], *, config: RunnableConfig, source_of: Callable[[str], str], thread_grants: set[str], durable_grants: set[str]) -> set[str]`
  - `load_parent_durable_grants(store: object, config: RunnableConfig, ceiling: SpawnCeiling) -> set[str]`
  - `SpawnContext.ceiling: SpawnCeiling = field(default_factory=default_spawn_ceiling)` (last field)

- [x] **Step 1: Write the failing tests** in `tests/test_spawn_ceiling.py`:

```python
HITL = PermissionPolicy(allow=["shell:run_shell"], ask=["shell:*", "fs_write:*"])
CFG = {"configurable": {"thread_id": "t", "user_id": "u1", "agent_id": "default"}}
def _ceil(policy=HITL, modes=None):
    return SpawnCeiling(policy=policy, modes_config=modes,
                        mutating_globs=("fs_write:*", "shell:*"), agent_id="default")
def _w(c, names, config=CFG, tg=(), dg=()):
    return ceiling_withheld(c, names, config=config,
        source_of=lambda q: "mcp" if q.startswith("github:") else "local",
        thread_grants=set(tg), durable_grants=set(dg))
AUTO = ModesConfig(enabled=True, modes=[ModeSpec(name="auto", preset="auto")])
PLAN = ModesConfig(enabled=True, modes=[ModeSpec(name="plan", preset="readonly")])

def test_hitl_parent_withholds_shell(): assert _w(_ceil(), ["shell:run_shell"]) == {"shell:run_shell"}
def test_hitl_parent_withholds_write(): assert _w(_ceil(), ["fs_write:write_file"]) == {"fs_write:write_file"}
def test_read_only_tools_pass_even_when_ask_gated():
    assert _w(_ceil(), ["github:list_issues", "fs:read_file"]) == set()
def test_auto_mode_parent_allows_mutating():
    cfg = {"configurable": {**CFG["configurable"], "mode": "auto"}}
    assert _w(_ceil(modes=AUTO), ["shell:run_shell", "fs_write:write_file"], cfg) == set()
def test_readonly_mode_withholds_even_under_allow_policy():
    cfg = {"configurable": {**CFG["configurable"], "mode": "plan"}}
    assert _w(_ceil(PermissionPolicy(), PLAN), ["fs_write:write_file"], cfg) == {"fs_write:write_file"}
def test_durable_grant_allows(): assert _w(_ceil(), ["shell:run_shell"], dg=["shell:run_shell"]) == set()
def test_thread_grant_allows(): assert _w(_ceil(), ["shell:run_shell"], tg=["shell:run_shell"]) == set()
def test_explicit_deny_withholds():
    assert _w(_ceil(PermissionPolicy(deny=["fs_write:*"])), ["fs_write:edit_file"]) == {"fs_write:edit_file"}
def test_dangerous_default_deny_outside_mutating_globs():
    p = PermissionPolicy(dangerous_default_deny=["docker:*"])
    assert _w(_ceil(p), ["docker:run"]) == {"docker:run"}
def test_allowing_parent_passes_write_but_default_denies_shell():
    assert _w(_ceil(PermissionPolicy()), ["fs_write:write_file", "shell:run_shell"]) == {"shell:run_shell"}
def test_build_spawn_ceiling_reads_profile():
    c = build_spawn_ceiling(SpecProfile(AgentSpec(permissions=HITL)))
    assert c.policy is HITL and c.mutating_globs == ("fs_write:*", "shell:*") and c.agent_id == "custom"
def test_build_spawn_ceiling_tolerates_bare_profile():
    assert build_spawn_ceiling(object()) == default_spawn_ceiling()
def test_spawn_context_defaults_to_fail_closed_ceiling():
    ctx = SpawnContext(llm=None, store=None, checkpointer=None, registry=None)
    assert _w(ctx.ceiling, ["shell:run_shell"]) == {"shell:run_shell"}
def test_load_parent_durable_grants_reads_parent_agent():
    store = InMemoryStore(); save_durable_grant(store, "u1", "default", "shell:run_shell")
    assert load_parent_durable_grants(store, CFG, _ceil()) == {"shell:run_shell"}
def test_load_parent_durable_grants_raising_store_is_empty():   # Review Focus 5
    class Boom:
        def search(self, *a, **k): raise RuntimeError("down")
    assert load_parent_durable_grants(Boom(), CFG, _ceil()) == set()
    assert _w(_ceil(), ["shell:run_shell"], dg=load_parent_durable_grants(Boom(), CFG, _ceil())) == {"shell:run_shell"}
def test_session_bind_graph_passes_ceiling(monkeypatch): ...
def test_runner_wire_graph_passes_ceiling(monkeypatch): ...
```

The two wiring tests: copy the setup of `tests/test_session_coupling.py::test_rebuild_for_model_threads_provider` (session) and build a `TurnRunner.__new__(TurnRunner)` with the attributes `_wire_graph` asserts/reads (runner); patch `ziro.subagents.orchestrator.SpawnContext` with `lambda **kw: captured.update(kw) or object()`, patch `register_subagent_tools` and the module's `build_graph` to no-ops, call `_bind_graph()` / `_wire_graph(object())`, then `assert isinstance(captured["ceiling"], SpawnCeiling)`.

- [x] **Step 2: Run** `uv run pytest tests/test_spawn_ceiling.py -q`. Expected: FAIL, `ModuleNotFoundError: ziro.subagents.ceiling`.

- [x] **Step 3: Implement** `ziro/subagents/ceiling.py`.
  - `ceiling_withheld`: `spec = resolve_spec(config, ceiling.modes_config)`; a name is withheld when it matches `ceiling.mutating_globs` or `ceiling.policy.dangerous_default_deny` (`fnmatch.fnmatchcase`) AND `apply_mode(ceiling.policy, spec, q, source_of(q), thread_grants, durable_grants, ceiling.mutating_globs).action in ("ask", "deny")`. Non-risky names are never evaluated.
  - `build_spawn_ceiling`: `getattr(profile, "load_permissions", None)` / `"load_modes_config"` (callable or fall back to `PermissionPolicy()` / `None`, the `graph.py` `_load_modes` pattern); `mutating_globs = tuple(modes_config.mutating_globs) if modes_config else ("fs_write:*", "shell:*")`; `agent_id = getattr(profile, "agent_id", "default")`. Annotate locals with concrete types.
  - `load_parent_durable_grants`: `user = cfg.get("user_id", "default")`, `agent = cfg.get("agent_id") or ceiling.agent_id` (same key the tool node reads, `graph/nodes.py` `perm_agent`); any exception or `store is None` returns `set()`.
  - Add `ceiling` to `SpawnContext`; pass `ceiling=build_spawn_ceiling(self.profile)` at both construction sites.

- [x] **Step 4: Run** `uv run pytest tests/test_spawn_ceiling.py tests/test_session_coupling.py tests/test_thinking.py tests/test_subagents.py -q`. Expected: PASS.

- [x] **Step 5: Commit**

```bash
git add packages/ziro-core/src/ziro/subagents/ceiling.py packages/ziro-core/src/ziro/subagents/orchestrator.py packages/ziro-core/src/ziro/runtime/runner.py packages/ziro-cli/src/ziro_cli/commands/session.py tests/test_spawn_ceiling.py
git commit -m "feat(subagents): add SpawnCeiling and the spawn permission verdict

Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
```

### Task 2: Enforce the ceiling at spawn, report it, mark the menu

**Files:**
- Modify: `packages/ziro-core/src/ziro/subagents/orchestrator.py` (`run_subagent`)
- Modify: `packages/ziro-core/src/ziro/subagents/models.py` (`SubagentRunResult`; `inherit_permissions` comment, line 65)
- Modify: `packages/ziro-core/src/ziro/subagents/tool.py` (`_render`, `_enumerate_children`)
- Test: `tests/test_spawn_ceiling.py` (append), any existing subagent test whose fakes break (see Step 4)

**Interfaces:**
- Consumes: Task 1 `ceiling_withheld`, `load_parent_durable_grants`, `SpawnContext.ceiling`; Plan A items 6, 12, 13.
- Produces: `SubagentRunResult.withheld: list[str] = []` (sorted); `_render` appends `"\ntools withheld by parent ceiling: " + ", ".join(result.withheld)` when non-empty, for every status; `_enumerate_children(policy: SpawnPolicy, subagents: "SubagentLibrary | None" = None, ceiling: SpawnCeiling | None = None) -> str` (new last param, `None` marks nothing) with `make_subagent_tools` passing `ceiling=spawn_ctx.ceiling`; menu entries render a withheld tool as `"<name> (withheld)"`.

- [ ] **Step 1: Write the failing tests** (append). Helpers: `REG`, a `ToolRegistry` with no-op `@tool`s `run_shell` (ns `shell`), `write_file` (`fs_write`), `read_file` (`fs`), `list_issues` (`github`, `source="mcp"`); `CHILD_MD` = frontmatter `name: shelly`, `description: runs commands`, `tools: [shell:run_shell, fs_write:write_file, fs:read_file, github:list_issues]`, body `You run commands.`; `PARENT_CORE` = those four qualified names; `ctx(ceiling, lib, store=None) = SpawnContext(llm=object(), store=store or InMemoryStore(), checkpointer=None, registry=REG, parent_core=PARENT_CORE, subagents=lib, skills=None, ceiling=ceiling)` (`skills=None` exercises Plan A's `_child_skill_library` fallback); `get_child_graph` monkeypatched to `def fake(agent_id, parent_rights, **kw): seen.append(set(parent_rights)); return _FakeChildGraph()` (copy `_FakeChildGraph` from `tests/test_subagents.py`).

```python
@pytest.mark.parametrize("kind", ["mapping", "directory", "store", "ziro_defaults"])
async def test_hitl_parent_spawn_withholds_shell_and_write(kind, tmp_path, monkeypatch):
    # mapping: MappingSource({"agents/shelly.agent.md": CHILD_MD}); directory: tmp_path/agents/shelly.agent.md;
    # store: StoreSource.put(InMemoryStore(), ("acme",), "agents/shelly.agent.md", CHILD_MD);
    # ziro_defaults: SubagentLibrary([ZiroDefaults()]) and child id "tester"
    res = await run_subagent(child_id, "go", state={}, config=CFG, spawn_ctx=ctx(_ceil(), lib), policy=SpawnPolicy())
    assert "shell:run_shell" in res.withheld and "shell:run_shell" not in seen[-1]
    if kind != "ziro_defaults":
        assert res.withheld == ["fs_write:write_file", "shell:run_shell"]
        assert {"fs:read_file", "github:list_issues"} <= seen[-1]
async def test_auto_mode_parent_child_keeps_shell(...):      # ceiling=_ceil(modes=AUTO), config mode "auto"
    assert res.withheld == [] and "shell:run_shell" in seen[-1]
async def test_durable_grant_parent_child_keeps_shell(...):  # save_durable_grant(store, "u1", "default", "shell:run_shell")
    assert "shell:run_shell" not in res.withheld
async def test_differently_gated_spawns_get_different_rights(...):  # one ctx(_ceil(HITL, AUTO)); spawn with CFG, then with mode "auto"
    assert "shell:run_shell" not in seen[0] and "shell:run_shell" in seen[1]
async def test_inherit_permissions_false_does_not_disable(...):     # SpawnPolicy(inherit_permissions=False)
    assert "shell:run_shell" in res.withheld
async def test_grandchild_spawn_is_still_filtered(...):     # Review Focus 1
    cfg = {"configurable": {**CFG["configurable"], "subagent_depth": 1, "scoped_skills": []}}
    res = await run_subagent(..., config=cfg, policy=SpawnPolicy(max_depth=2))
    assert "shell:run_shell" in res.withheld
def test_render_reports_withheld():
    r = SubagentRunResult(run_id="r", agent_id="shelly", status="completed", summary="ok",
                          withheld=["fs_write:write_file", "shell:run_shell"])
    assert _render(r).endswith("\ntools withheld by parent ceiling: fs_write:write_file, shell:run_shell")
def test_menu_marks_withheld_tools():
    menu = _enumerate_children(SpawnPolicy(), mapping_lib, _ceil())
    assert "shelly: runs commands [tools: run_shell (withheld), write_file (withheld), read_file, list_issues]" in menu
def test_shipped_parents_lose_no_child_tools_in_default_mode(tmp_path, monkeypatch):
    # ZIRO_HOME/ZIRO_WORKSPACE -> empty tmp dirs. For p in all_agent_profiles() with an enabled
    # subagent policy, registry = build_local_registry(InMemoryStore(), profile=p), and each
    # spawnable child c (denylist / allowed_children applied) of list_subagent_profiles():
    allowed = resolve_child_allowed(registry, c.load_tool_policy(), set(p.load_tool_policy().core_tools))
    assert ceiling_withheld(build_spawn_ceiling(p), allowed, config={"configurable": {}},
        source_of=registry.source_of, thread_grants=set(), durable_grants=set()) == set(), (p.agent_id, c.agent_id)
```

- [ ] **Step 2: Run** `uv run pytest tests/test_spawn_ceiling.py -q`. Expected: FAIL (`withheld` not a field; rights unfiltered).

- [ ] **Step 3: Implement.**
  - In `run_subagent`, after `parent_rights` and `child_profile` (Plan A: `_child_profile(agent_id, spawn_ctx.subagents)`) are resolved and before the candidate loop: `withheld_rights = ceiling_withheld(spawn_ctx.ceiling, parent_rights, config=config, source_of=spawn_ctx.registry.source_of, thread_grants=set(state.get("tool_permissions") or []), durable_grants=load_parent_durable_grants(spawn_ctx.store, config, spawn_ctx.ceiling))`; `ceiling_rights = parent_rights - withheld_rights`; pass `ceiling_rights` (not `parent_rights`) to `get_child_graph`, so the cache fingerprint is over ceiling-filtered rights. Only when `withheld_rights` is non-empty compute `reported = sorted(withheld_rights & resolve_child_allowed(spawn_ctx.registry, child_profile.load_tool_policy(), parent_rights))` and `logger.info("spawn {}: tools withheld by parent ceiling: {}", agent_id, ", ".join(reported))`. Set `withheld=reported` on every `SubagentRunResult` built after this point. Evaluating over `parent_rights` keeps tests with empty rights and dummy registries working; do not wrap in `try`.
  - `_enumerate_children`: when `ceiling` is not `None`, for each declared core entry `t` of each `_spawnable_profiles(subagents)` profile, `q = t if ":" in t else f"{t}:*"`; mark `(withheld)` when `ceiling_withheld(ceiling, [q], config={"configurable": {}}, source_of=lambda _q: "local", thread_grants=set(), durable_grants=set())` is non-empty. Build-time mode is the default mode (no thread).
  - `models.py:65` comment becomes `# no-op: the spawn ceiling always applies (see subagents/ceiling.py)`. No `Field` change, so no schema drift.

- [ ] **Step 4: Run** `uv run pytest tests/test_spawn_ceiling.py tests/test_subagents.py tests/test_subagent_failover.py tests/test_hooks_subagent_stop.py tests/test_background_subagents.py tests/test_plugin_subagent_gate.py tests/test_autonomous_agent_hardening.py -q`. Expected: PASS. If an existing test fails only because its fake child profile lacks `load_tool_policy` or its registry is `object()`/`None` while parent rights are non-empty, give the fake `load_tool_policy=lambda self: ToolPolicy()` and `registry=ToolRegistry()`. Never relax the ceiling to make a test pass.

- [ ] **Step 5: Commit** (`feat(subagents): enforce the permission ceiling at spawn`, same trailer), adding every touched file.

### Task 3: `SkillsSnapshot` and `SkillLibrary.context_snapshot`

**Files:**
- Create: `packages/ziro-core/src/ziro/sources/snapshot.py`
- Modify: `packages/ziro-core/src/ziro/sources/skills.py` (`SkillLibrary`), `packages/ziro-core/src/ziro/sources/__init__.py` (re-export `SkillsSnapshot`)
- Test: `tests/test_skills_snapshot.py`

**Interfaces:**
- Produces:
  - `ResolvedMode = Literal["catalog", "search"]`
  - `@dataclass(frozen=True) class SkillsSnapshot: version: str; mode: ResolvedMode; text: str; ids: frozenset[str]` with `diff(self, previous: "SkillsSnapshot | None") -> str | None` and `@staticmethod mode_of_text(text: str) -> ResolvedMode`
  - `build_skills_snapshot(library_version: str, metas: Sequence[SkillMeta], *, view: Collection[str] | None, mode: Literal["auto", "catalog", "search"], limits: tuple[int, int], active_plugin_ids: Collection[str] | None) -> SkillsSnapshot`
  - `SkillLibrary.context_snapshot(self, view: Collection[str] | None, mode: Literal["auto", "catalog", "search"], limits: tuple[int, int], active_plugin_ids: Collection[str] | None) -> SkillsSnapshot` = `build_skills_snapshot(self.version(), self.catalog(), ...)`, calling `self.version()` exactly once.

Rules (exact): filter `metas` to `view` when not `None`; drop `origin == "plugin"` metas whose `plugin` is in neither `active_plugin_ids` nor their last `/` segments (skip this filter when `active_plugin_ids is None`); catalog text = `"\n".join(f"- {m.skill_id}: {' '.join(m.description.split())[:200]}" for m sorted by skill_id)`; search text = `f"{n} skills available; call search_skills before producing any artifact"`; empty set text = `"no skills available"` in every mode; `auto` resolves to `catalog` iff `n <= limits[0]` and `len(catalog_text) <= limits[1]`; `version = sha1("\x00".join([library_version, resolved_mode, *sorted(ids)]).encode()).hexdigest()`. `diff`: `None` if `previous` has the same version; full `text` if `previous is None` or modes differ; else `parts` = `"added: " + ", ".join(sorted(added))` and/or `"removed: " + ", ".join(sorted(removed))`, returning `"skills " + "; ".join(parts)`; with no id change return `None` if texts are equal, else full text. `mode_of_text` is `"search"` iff the text matches `^\d+ skills available; call search_skills before producing any artifact$`.

- [ ] **Step 1: Write the failing tests.** `meta(id, desc="d", origin="host", plugin=None) = SkillMeta(id, id, desc, "src", origin, plugin, None)`; `snap(metas, mode="auto", view=None, limits=(30, 6000), active_plugin_ids=None) = build_skills_snapshot("v1", metas, view=view, mode=mode, limits=limits, active_plugin_ids=active_plugin_ids)`; `metasN` = N metas `s00..` with description `"d"`; `ab`, `bc`, `a` = metas with those ids.

```python
def test_catalog_lines_sorted_and_cut():
    s = snap([meta("b", "short"), meta("a", "x" * 300)], mode="catalog")
    assert s.text == "- a: " + "x" * 200 + "\n- b: short"
def test_multiline_description_is_one_line():     # Review Focus 2
    assert snap([meta("a", "line1\n\n  **line2**")], mode="catalog").text == "- a: line1 **line2**"
def test_search_mode_line():
    assert snap(metas2, mode="search").text == "2 skills available; call search_skills before producing any artifact"
def test_empty_library_says_no_skills_available():
    assert snap([], mode="auto").text == snap([], mode="search").text == "no skills available"
def test_auto_at_limits_is_catalog_and_above_is_search():
    assert snap(metas30, limits=(30, 6000)).mode == "catalog"
    assert snap(metas31, limits=(30, 6000)).mode == "search"
    assert snap(metas2, limits=(30, len(snap(metas2, mode="catalog").text) - 1)).mode == "search"
def test_snapshot_is_byte_stable():
    assert snap(metas2) == snap(metas2)
def test_plugin_toggle_changes_version_with_same_library():
    p = meta("cc:pdf", origin="plugin", plugin="x")
    on, off = snap([p], active_plugin_ids={"market/x"}), snap([p], active_plugin_ids=set())
    assert on.ids == {"cc:pdf"} and off.ids == frozenset() and on.version != off.version
def test_non_plugin_entries_ignore_toggles():
    assert snap([meta("h")], active_plugin_ids=set()).ids == {"h"}
def test_view_filters_ids(): assert snap(ab, view={"a"}).ids == {"a"}
def test_mode_flip_changes_version(): assert snap(metas2, mode="catalog").version != snap(metas2, mode="search").version
def test_diff_none_when_unchanged(): assert snap(ab).diff(snap(ab)) is None
def test_diff_added_and_removed():
    assert snap(bc).diff(snap(ab)) == "skills added: c; removed: a"
    assert snap(a).diff(snap(ab)) == "skills removed: b"
def test_diff_full_text_on_mode_flip_and_first_turn():   # Review Focus 3
    grown = snap(metas31, mode="auto"); assert grown.diff(snap(metas30, mode="auto")) == grown.text
    assert grown.diff(None) == grown.text
def test_mode_of_text():
    assert SkillsSnapshot.mode_of_text("3 skills available; call search_skills before producing any artifact") == "search"
    assert SkillsSnapshot.mode_of_text("no skills available") == "catalog"
def test_context_snapshot_uses_library_version():
    lib = SkillLibrary([MappingSource({"skills/pdf/SKILL.md": PDF_MD})])
    s = lib.context_snapshot(None, "catalog", (30, 6000), None)
    assert s.ids == {"pdf"}
    assert s.version == hashlib.sha1("\x00".join([lib.version(), "catalog", "pdf"]).encode()).hexdigest()
```

`PDF_MD = "---\nname: pdf\ndescription: Make PDFs\n---\nUse reportlab.\n"`.

- [ ] **Step 2: Run** `uv run pytest tests/test_skills_snapshot.py -q`. Expected: FAIL, `ModuleNotFoundError: ziro.sources.snapshot`.
- [ ] **Step 3: Implement** the interfaces above (`hashlib.sha1`, `re`; no I/O in `snapshot.py`).
- [ ] **Step 4: Run** the same command. Expected: PASS.
- [ ] **Step 5: Commit** (`feat(sources): skills context snapshot with diff`, trailer).

### Task 4: `create_agent` / `AgentSpec` arguments, host libraries, run-config library, neutral wording

**Files:**
- Modify: `packages/ziro-core/src/ziro/spec.py` (`AgentSpec`)
- Modify: `packages/ziro-core/src/ziro/agent.py` (`create_agent`, exclusivity tuple around 449-456; `Agent.graph`, `Agent.as_runnable`)
- Modify: `packages/ziro-core/src/ziro/profiles/spec_profile.py` (`SpecProfile.__init__` and the Plan A properties)
- Modify: `packages/ziro-core/src/ziro/core/agent_profiles.py` (`AgentProfile`: new property)
- Modify: `packages/ziro-core/src/ziro/sources/subagents.py` (`ProfileLike`)
- Modify: `packages/ziro-core/src/ziro/runtime/runner.py` (`TurnRunner._build_config`, around line 337)
- Modify: `packages/ziro-core/src/ziro/graph/nodes.py` (wording helper, `BASE_SYSTEM.format` site), `packages/ziro-core/src/ziro/graph/graph.py` (`BASE_SYSTEM.format` site in the compaction builder)
- Test: `tests/test_create_agent_sources.py`

**Interfaces:**
- Consumes: Plan A items 1-9.
- Produces:
  - `AgentSpec` fields (appended, all defaulted): `sources: tuple["Source", ...] | None = None`, `skills: tuple[str | Path, ...] | None = None`, `agents: tuple["AgentSpec | str | Path", ...] | None = None`, `skill_discovery: "SkillDiscovery" = "legacy"`, `skill_catalog_limits: tuple[int, int] = (30, 6000)`. `Source`/`SkillDiscovery` imported from `ziro.sources` under `TYPE_CHECKING` (spec.py stays torch-free).
  - `create_agent(..., sources: "Sequence[Source] | None" = None, skills: "Sequence[str | Path] | None" = None, agents: "Sequence[AgentSpec | str | Path] | None" = None, skill_discovery: "SkillDiscovery | None" = None, skill_catalog_limits: tuple[int, int] | None = None)`; `None` maps to the spec defaults; all five join `field_kwargs`.
  - `_validate_sources(spec: AgentSpec) -> None` in `agent.py`, called by `create_agent` on both the kwargs and `spec=` paths.
  - `host_sources(spec: AgentSpec) -> list[Source]` in `spec_profile.py`: `sources`, then `DirectorySource(p, layout="skills")` per `skills` path, then `DirectorySource(p, layout="agents")` per non-`AgentSpec` `agents` entry, each in given order.
  - `SpecProfile`: `__init__` sets private `_skill_library: SkillLibrary`, `_subagent_library: SubagentLibrary`; Plan A's properties `skill_library`/`subagent_library` return them and `skill_discovery` returns `spec.skill_discovery`; new property `skill_catalog_limits -> tuple[int, int]` returns `spec.skill_catalog_limits`.
  - `AgentProfile`: new `@property skill_catalog_limits -> tuple[int, int]` returning `(30, 6000)` (property, matching Plan A's style; not a dataclass field).
  - `ProfileLike` gains read-only properties `skill_library: SkillLibrary`, `subagent_library: SubagentLibrary`, `skill_discovery: SkillDiscovery`, `skill_catalog_limits: tuple[int, int]` (both profiles already satisfy them after this task).
  - `TurnRunner._build_config`: `configurable["skill_library"] = lib` when `lib = getattr(self.profile, "skill_library", None)` is a `SkillLibrary` (test doubles lack the property); `Agent.graph` and `Agent.as_runnable` add the same key to their `with_config({"configurable": {...}})`.
  - In `nodes.py`: `SKILLS_NEUTRAL_LINE = "Skills are listed in the skills context; load one with load_skill before producing an artifact."`, `LOAD_SKILL_CORE_LINE = "- load_skill: Load a skill's full instructions by id"`, `skill_discovery_wording(prompt: str, discovery: str) -> str`.

Decisions: when any of `sources`/`skills`/`agents` is not `None`, `SpecProfile` builds `SkillLibrary(host_sources(spec))` (default `ref_extensions`, even if `ZiroDefaults()` is among the sources: host libraries never read ambient settings) and `SubagentLibrary(host_sources(spec), specs=tuple(a for a in spec.agents or () if isinstance(a, AgentSpec)))`; otherwise `default_skill_library()` / `default_subagent_library()`. `SpecProfile.skills` (the scope allowlist) stays `[]`; it is unrelated to `AgentSpec.skills`. Setting the run-config key for the CLI default profile is behaviour-preserving: `_skill_library(config)` already falls back to the same default singleton. Validation messages (exact): `TypeError("sources= takes Source objects; pass directory paths via skills= or agents=")` for a `str`/`Path` in `sources`; `TypeError("skills= takes directory paths (str or Path); pass Source objects via sources=")`; `TypeError("agents= takes AgentSpec objects or directory paths (str or Path)")`; `ValueError(f"source directory does not exist: {path}")` for a shorthand path, or a `DirectorySource` in `sources` whose `.root` is not a directory (Plan A's constructor does not check); `ValueError("skill_discovery must be one of legacy, auto, catalog, search; got " + repr(v))`; `ValueError("skill_catalog_limits must be two positive ints (max skills, max chars)")`. `skill_discovery_wording`: `"legacy"` returns `prompt` unchanged; otherwise replace the single line starting with `"Skills first:"` by `SKILLS_NEUTRAL_LINE` and insert `LOAD_SKILL_CORE_LINE` after the line starting with `"- search_skills:"` (a missing anchor leaves that part unchanged). Wrap the result of both `BASE_SYSTEM.format(` call sites with it, passing `getattr(profile, "skill_discovery", "legacy")` (test doubles lack the property; the `graph.py` site sits in a `try` that would silently zero `base_system_tokens`).

- [ ] **Step 1: Write the failing tests** (autouse fixtures and `_fake_llm` copied from `tests/test_create_agent.py`; `_build` copied from `tests/test_spec_injection.py`):

```python
def test_path_in_sources_is_type_error(tmp_path):
    with pytest.raises(TypeError, match="sources= takes Source objects"): create_agent(sources=[str(tmp_path)])
def test_source_in_skills_is_type_error():
    with pytest.raises(TypeError, match="skills= takes directory paths"): create_agent(skills=[MappingSource({})])
def test_missing_directory_is_value_error(tmp_path):
    with pytest.raises(ValueError, match="does not exist"): create_agent(skills=[tmp_path / "nope"])
    with pytest.raises(ValueError, match="does not exist"): create_agent(sources=[DirectorySource(tmp_path / "nope")])
def test_new_kwargs_are_exclusive_with_spec(tmp_path):
    with pytest.raises(ValueError, match="either spec="): create_agent(spec=AgentSpec(), skill_discovery="auto")
def test_bad_discovery_and_limits():
    with pytest.raises(ValueError, match="skill_discovery must be one of"): create_agent(skill_discovery="all")
    with pytest.raises(ValueError, match="skill_catalog_limits"): create_agent(skill_catalog_limits=(0, 10))
def test_no_new_args_uses_default_pair():
    p = SpecProfile(AgentSpec())
    assert p.skill_library is default_skill_library() and p.subagent_library is default_subagent_library()
    assert p.skill_discovery == "legacy"
def test_empty_sources_is_an_explicit_empty_set():
    p = SpecProfile(AgentSpec(sources=()))
    assert p.skill_library is not default_skill_library() and p.skill_library.catalog() == []
def test_order_is_sources_then_skills_then_agents(tmp_path):   # same id "pdf" in both
    (tmp_path / "pdf").mkdir(); (tmp_path / "pdf" / "SKILL.md").write_text(PDF_MD)
    m = MappingSource({"skills/pdf/SKILL.md": PDF_MD})
    p = SpecProfile(AgentSpec(sources=(m,), skills=(tmp_path,)))
    assert [x.source_id for x in p.skill_library.catalog()] == [m.id]
def test_code_spec_child_visible_in_subagent_library():
    p = SpecProfile(AgentSpec(agents=(AgentSpec(name="helper", description="helps"),)))
    assert p.subagent_library.profile("helper").description == "helps"
def test_limits_default_on_both_profiles():
    assert SpecProfile(AgentSpec()).skill_catalog_limits == (30, 6000)
    assert get_agent_profile("default").skill_catalog_limits == (30, 6000)
def test_runner_config_carries_profile_library(tmp_path):
    m = MappingSource({"skills/pdf/SKILL.md": PDF_MD})
    agent = create_agent(llm=_fake_llm(), memory=InMemoryStore(), checkpointer=MemorySaver(), user="alice", sources=[m])
    try:
        lib = agent._runner._build_config()["configurable"]["skill_library"]
        assert lib is agent._runner.profile.skill_library and [x.skill_id for x in lib.catalog()] == ["pdf"]
        assert agent.graph.config["configurable"]["skill_library"] is lib
    finally:
        agent.close()
def test_base_system_has_wording_anchors():
    lines = BASE_SYSTEM.splitlines()
    assert any(l.startswith("Skills first:") for l in lines) and any(l.startswith("- search_skills:") for l in lines)
def test_legacy_wording_is_identity(): assert skill_discovery_wording(BASE_SYSTEM, "legacy") is BASE_SYSTEM
async def test_non_legacy_system_prompt_uses_neutral_wording(monkeypatch):
    llm = _fake_llm(); graph, _ = _build(AgentSpec(skill_discovery="catalog", sources=()), llm, monkeypatch)
    await graph.ainvoke({"messages": [HumanMessage(content="hi")]}, CFG)
    sys_text = next(m for m in llm.invoke.call_args[0][0] if isinstance(m, SystemMessage)).content
    assert SKILLS_NEUTRAL_LINE in sys_text and LOAD_SKILL_CORE_LINE in sys_text
    assert "Skills first: before producing any artifact" not in sys_text
```

- [ ] **Step 2: Run** `uv run pytest tests/test_create_agent_sources.py -q`. Expected: FAIL (`unexpected keyword argument 'sources'`).
- [ ] **Step 3: Implement** the interfaces and decisions above.
- [ ] **Step 4: Run** `uv run pytest tests/test_create_agent_sources.py tests/test_create_agent.py tests/test_spec_profile.py tests/test_agent_spec.py tests/test_spec_injection.py tests/test_sdk_surface.py tests/test_embeddable_sources_golden.py tests/test_skill_tools_late_binding.py -q`. Expected: PASS. Then `grep -c "skill_discovery_wording(" packages/ziro-core/src/ziro/graph/nodes.py packages/ziro-core/src/ziro/graph/graph.py` shows at least one call in each file.
- [ ] **Step 5: Commit** (`feat(sdk): sources, skills, agents and skill_discovery on create_agent`, trailer), adding every touched file.

### Task 5: `load_skill`, core binding, turn pinning and once-per-turn version checks

**Files:**
- Modify: `packages/ziro-core/src/ziro/rag/retriever.py` (`make_skill_tools`, `search_skills`, `load_skill_ref`, new helpers)
- Modify: `packages/ziro-core/src/ziro/sources/skills.py` (`SkillLibrary.catalog`, `search`, `stats`)
- Modify: `packages/ziro-core/src/ziro/tools/bootstrap.py` (`build_local_registry`, after the `make_rag_tools()` loop registering under `rag`)
- Modify: `packages/ziro-core/src/ziro/profiles/spec_profile.py` (`load_tool_policy`)
- Modify (seam swaps only, assertions untouched): every direct call of the `search_skills` / `load_skill_ref` tool functions gains `state={}`, because `state` becomes a required parameter: `tests/test_skill_tools_late_binding.py` (Plan A Task 8, `_t(...)(...)` calls), `tests/test_rag_tools.py` (`.func(..., config=...)` calls), and any other hit of `grep -rn "search_skills\|load_skill_ref" tests/*.py` that calls `.func(` or `.invoke(` on these two tools (for `.invoke`, add `"state": {}` to the args dict)
- Test: `tests/test_skill_tools_pinning.py`

**Interfaces:**
- Consumes: Plan A item 10 (`_skill_library`, `_list_skill_refs`, `_skill_plugin_blocked`, `make_skill_tools`), Task 4 profile properties.
- Produces in `ziro/rag/retriever.py`:
  - `resolve_skill_library(config: RunnableConfig | None) -> SkillLibrary`: public alias that returns `_skill_library(config)` (Task 6 imports it; Plan A's private name stays).
  - `SKILL_CORE_TOOLS: tuple[str, ...] = ("rag:search_skills", "rag:load_skill", "rag:load_skill_ref")`
  - `pinned_skill_ids(state: Mapping[str, object]) -> frozenset[str] | None` (reads `state["context"]["skills"]["ids"]` with `isinstance` checks; `None` when absent)
  - `pin_refusal(skill_id: str, pinned: frozenset[str] | None, current: Collection[str]) -> str | None`: `None` if `pinned is None`; `f"skill '{skill_id}' was removed after this turn started"` if in `pinned` and not in `current`; `f"skill '{skill_id}' is not available yet; it will appear next turn"` if in `current` and not in `pinned`.
  - `render_skill_refs(library: SkillLibrary, skill_id: str) -> str`: one skill's reference line exactly as `search_skills` builds it inline today (`"Available references for '<id>': ..."` plus the `load_skill_ref` hint, from `_list_skill_refs(library, skill_id)`), `""` when it has none. Extract it from `search_skills`; `search_skills` then calls it, output byte-identical (Plan A's `tests/test_rag_tools.py` proves it).
  - `make_load_skill_tool() -> BaseTool`: `load_skill(skill_id: str, state: Annotated[dict, InjectedState], config: Annotated[RunnableConfig, InjectedToolArg]) -> str`. `lib = _skill_library(config)`; `current = {m.skill_id for m in lib.catalog(refresh=pinned is None)}`. Order: `pin_refusal`, then `_skill_plugin_blocked` for `origin == "plugin"` only, then unknown id -> `f"Unknown skill '{skill_id}'. Nearest: {', '.join(near) or 'none'}."` with `near = difflib.get_close_matches(skill_id, sorted(current), n=5, cutoff=0.3)`, else `lib.read(skill_id, "SKILL.md")` plus `"

---

" + footer` when the footer is non-empty. `KeyError`/`FileNotFoundError` from `read` returns the unknown-id text.
  - `search_skills` and `load_skill_ref` gain `state: Annotated[dict, InjectedState]` (no default, like every existing `InjectedState` param in `subagents/tool.py`, `tasks/tools.py`, `tools/meta_tools.py`); with a non-`None` pin, `search_skills` drops hits whose skill id is not pinned and `load_skill_ref` returns `pin_refusal(...)` first when non-`None`.
- Once-per-turn version checks (spec 3.3, left to Plan B): `SkillLibrary.catalog(*, refresh: bool = True)`, `search(query, k, *, refresh: bool = True)`, `stats(*, refresh: bool = True)`; `refresh=False` skips the leading `refresh()` and serves the current merged state (building it once if never built). The three skill tools pass `refresh=False` whenever a pin exists (non-legacy: the provider's `context_snapshot` refreshed at turn start, Task 6), and the default `True` otherwise (legacy keeps Plan A's per-call cadence, which requirement 7 needs).
- `build_local_registry`: `if profile is not None and getattr(profile, "skill_discovery", "legacy") != "legacy": registry.register(make_load_skill_tool(), "rag")` (legacy registry stays identical). `SpecProfile.load_tool_policy`: when non-legacy, append each of `SKILL_CORE_TOOLS` not already in `core`.

- [ ] **Step 1: Write the failing tests.** `load_skill = make_load_skill_tool()`; `search_skills` and `load_skill_ref` picked by `.name` from `ziro.rag.retriever.make_skill_tools()`; `LIB = SkillLibrary([MappingSource({"skills/pdf/SKILL.md": PDF_MD, "skills/pdf/references/forms.md": "forms", "skills/new/SKILL.md": NEW_MD})])`; `cfg = {"configurable": {"skill_library": LIB}}`; `pin(*ids) = {"context": {"skills": {"version": "v", "text": "t", "ids": list(ids)}}}`; tools invoked with `tool.invoke({...args, "state": st}, cfg)`.

```python
def test_load_skill_returns_body_and_refs():
    out = load_skill.invoke({"skill_id": "pdf", "state": {}}, cfg)
    assert "Use reportlab." in out and "forms.md" in out
def test_unknown_skill_lists_nearest():
    assert load_skill.invoke({"skill_id": "pfd", "state": {}}, cfg) == "Unknown skill 'pfd'. Nearest: pdf."
def test_removed_after_turn_started():
    assert load_skill.invoke({"skill_id": "gone", "state": pin("pdf", "gone")}, cfg) == "skill 'gone' was removed after this turn started"
def test_added_mid_turn_is_not_available_yet():
    assert load_skill.invoke({"skill_id": "new", "state": pin("pdf")}, cfg) == "skill 'new' is not available yet; it will appear next turn"
def test_no_pin_means_no_pin_checks():
    assert "New skill" in load_skill.invoke({"skill_id": "new", "state": {}}, cfg)
def test_search_skills_drops_unpinned_hits():
    assert "New skill" not in search_skills.invoke({"query": "new skill", "state": pin("pdf")}, cfg)
def test_load_skill_ref_honours_pin():
    out = load_skill_ref.invoke({"skill_name": "new", "filename": "x.md", "state": pin("pdf")}, cfg)
    assert out == "skill 'new' is not available yet; it will appear next turn"
def test_non_legacy_profile_binds_three_skill_tools():
    p = SpecProfile(AgentSpec(skill_discovery="catalog", sources=()))
    reg = build_local_registry(InMemoryStore(), profile=p)
    assert set(SKILL_CORE_TOOLS) <= set(reg.expand(p.load_tool_policy().core_tools))
    assert {t.name for t in reg.get(list(SKILL_CORE_TOOLS))} == {"search_skills", "load_skill", "load_skill_ref"}
def test_pinned_tools_do_not_recheck_versions(monkeypatch):
    calls = []; real = SkillLibrary.refresh
    monkeypatch.setattr(SkillLibrary, "refresh", lambda self, force=False: calls.append(1) or real(self, force))
    LIB.catalog()  # built
    calls.clear()
    load_skill.invoke({"skill_id": "pdf", "state": pin("pdf", "new")}, cfg)
    search_skills.invoke({"query": "pdf", "state": pin("pdf", "new")}, cfg)
    assert calls == []
    load_skill.invoke({"skill_id": "pdf", "state": {}}, cfg)
    assert calls  # legacy (no pin) keeps the per-call check
def test_legacy_profile_registers_no_load_skill():
    reg = build_local_registry(InMemoryStore(), profile=SpecProfile(AgentSpec()))
    assert reg.get(["rag:load_skill"]) == []
```

`NEW_MD = "---\nname: new\ndescription: New skill\n---\nNew skill body.\n"`.

- [ ] **Step 2: Run** `uv run pytest tests/test_skill_tools_pinning.py -q`. Expected: FAIL (`load_skill` missing).
- [ ] **Step 3: Implement** the interfaces above, including the `state={}` seam swaps listed under Files.
- [ ] **Step 4: Run** `uv run pytest tests/test_skill_tools_pinning.py tests/test_plugin_skill_scope.py tests/test_skills_catalog.py tests/test_skills_loader.py tests/test_subagents.py tests/test_rag_tools.py tests/test_skill_tools_late_binding.py tests/test_skill_library.py tests/test_embeddable_sources_golden.py -q`. Expected: PASS.
- [ ] **Step 5: Commit** (`feat(skills): load_skill tool and per-turn skill pinning`, trailer).

### Task 6: The `skills` context provider and the store integration

**Files:**
- Modify: `packages/ziro-core/src/ziro/context/skills.py` (C2 slot)
- Test: `tests/test_skills_context_provider.py`

**Interfaces:**
- Consumes: C2 items 1-4; Task 3 `SkillLibrary.context_snapshot`, `SkillsSnapshot`; Task 5 `ziro.rag.retriever.resolve_skill_library` (imported inside `snapshot` to avoid an import cycle).
- Produces:
  - `@dataclass(frozen=True) class SkillsContextSnapshot(ContextSnapshot): mode: ResolvedMode = "catalog"` overriding `diff(self, prev: ContextSnapshot | None) -> str | None` by rebuilding `SkillsSnapshot(prev.version, SkillsSnapshot.mode_of_text(prev.text), prev.text, frozenset(prev.ids or ()))` (or `None`) and delegating to `SkillsSnapshot.diff`.
  - `SkillsContextProvider.snapshot(self, turn: TurnContext) -> ContextSnapshot | None`: `None` when `turn.profile.skill_discovery == "legacy"`; else `snap = await asyncio.to_thread(library.context_snapshot, cfg.get("scoped_skills") or None, mode, turn.profile.skill_catalog_limits, active)` with `library = resolve_skill_library(turn.config)` and `active = active_ids_from_configurable(cfg)` (any exception there yields `None`, meaning no plugin filter); returns `SkillsContextSnapshot(key="skills", version=snap.version, text=snap.text, ids=tuple(sorted(snap.ids)), mode=snap.mode)`.

- [ ] **Step 1: Write the failing tests** (`turn(profile, cfg)` builds a `TurnContext(config=cfg, profile=profile, user_message="hi", todos=[])`; `prof(mode)` is `SpecProfile(AgentSpec(skill_discovery=mode, sources=()))`):

```python
async def test_legacy_returns_none():
    assert await SkillsContextProvider().snapshot(turn(prof("legacy"), {"configurable": {"skill_library": LIB}})) is None
async def test_snapshot_maps_fields():
    s = await SkillsContextProvider().snapshot(turn(prof("catalog"), {"configurable": {"skill_library": LIB}}))
    want = LIB.context_snapshot(None, "catalog", (30, 6000), None)
    assert (s.key, s.version, s.text, s.ids) == ("skills", want.version, want.text, ("new", "pdf"))
async def test_scoped_child_renders_its_view():
    s = await SkillsContextProvider().snapshot(turn(prof("catalog"), {"configurable": {"skill_library": LIB.scoped({"pdf"})}}))
    assert s.ids == ("pdf",)
async def test_scoped_skills_key_filters_unscoped_library():
    s = await SkillsContextProvider().snapshot(turn(prof("catalog"), {"configurable": {"skill_library": LIB, "scoped_skills": ["pdf"]}}))
    assert s.ids == ("pdf",)
async def test_diff_against_pin_rebuilt_snapshot():
    s = await SkillsContextProvider().snapshot(turn(prof("catalog"), {"configurable": {"skill_library": LIB}}))
    prev = ContextSnapshot("skills", "old", "- pdf: Make PDFs", ids=("pdf",))
    assert s.diff(prev) == "skills added: new"
    assert s.diff(ContextSnapshot("skills", s.version, s.text, ids=s.ids)) is None
async def test_auto_flip_to_search_sends_full_text():
    s = await SkillsContextProvider().snapshot(turn(prof_limits("auto", (1, 6000)), {"configurable": {"skill_library": LIB}}))
    assert s.diff(ContextSnapshot("skills", "old", "- pdf: Make PDFs", ids=("pdf",))) == s.text == "2 skills available; call search_skills before producing any artifact"
def test_store_source_agent_lists_and_refreshes(tmp_path):   # success criterion 3
    store = InMemoryStore(); ns = ("acme", "skills")
    StoreSource.put(store, ns, "skills/acme-report/SKILL.md", "---\nname: acme-report\ndescription: Acme quarterly report\n---\nBody\n")
    StoreSource.put(store, ns, "agents/helper.agent.md", "---\nname: helper\ndescription: helps\n---\nYou help.\n")
    llm = _fake_llm()
    agent = create_agent(llm=llm, memory=InMemoryStore(), checkpointer=MemorySaver(),
                         sources=[StoreSource(store, ns, ttl=0)], skill_discovery="auto")
    try:
        agent.chat("hi", user="alice")
        assert "acme-report" in _sent_text(llm)
        spawn = agent._runner._registry.get(["subagent:spawn_subagent"])[0]
        assert "helper: helps" in spawn.description
        StoreSource.put(store, ns, "skills/acme-memo/SKILL.md", "---\nname: acme-memo\ndescription: Memo\n---\nBody\n")
        agent.chat("again")
        assert "acme-memo" in _sent_text(llm)
    finally:
        agent.close()
```

`_sent_text(llm)` joins `str(m.content)` over `llm.invoke.call_args[0][0]`; `prof_limits(mode, limits)` sets `skill_catalog_limits=limits` on the spec.

- [ ] **Step 2: Run** `uv run pytest tests/test_skills_context_provider.py -q`. Expected: FAIL (provider returns `None`).
- [ ] **Step 3: Implement** the interfaces above.
- [ ] **Step 4: Run** `uv run pytest tests/test_skills_context_provider.py tests/test_skills_snapshot.py tests/test_skill_tools_pinning.py -q` plus C2's context node test file(s) (`grep -l "context_node\|ziro.context" tests/*.py`). Expected: PASS.
- [ ] **Step 5: Commit** (`feat(context): skills provider over SkillLibrary.context_snapshot`, trailer).

### Task 7: Queue split paths and `Agent.submit`

**Files:**
- Create: `packages/ziro-core/src/ziro/queue/host_jobs.py`
- Modify: `packages/ziro-core/src/ziro/queue/models.py` (`QueuedJob`)
- Modify: `packages/ziro-core/src/ziro/queue/worker.py` (`JobRegistry.mark`, `WorkerPool.submit`, `WorkerPool._run_one`, new `WorkerPool.stop`)
- Modify: `packages/ziro-core/src/ziro/agent.py` (`Agent`)
- Test: `tests/test_queue_host_jobs.py`

**Interfaces:**
- Produces:
  - `@dataclass(frozen=True) class HostJobBinding: skill_library: SkillLibrary; subagent_library: SubagentLibrary; profile: ProfileLike; llm: "BaseChatModel"`
  - `register_host_job(binding: HostJobBinding) -> str` (mints `f"host-{uuid4().hex}"`, strong reference), `get_host_job(handle: str) -> HostJobBinding | None`, `drop_host_job(handle: str) -> None` (idempotent).
  - `QueuedJob.host_handle: str | None = None` (old records load as `None`; the spec's `from_value` is `from_item` in code).
  - `WorkerPool.submit(..., host_handle: str | None = None)` (beside C1's `workspace` kwarg); `async def WorkerPool.stop(self) -> None`: cancel every worker task, then `await asyncio.gather(*tasks, return_exceptions=True)` so no task is left pending at loop close (an unjoined cancel can print "Task was destroyed" to stderr, and C4 adds an `await` in `_run_one`'s `finally`).
  - `JobRegistry.mark`: when `status in (DONE, ERROR, REJECTED)` and `job.host_handle`, call `drop_host_job(job.host_handle)`. Every terminal path, including queue-full and recovery, goes through `mark`.
  - `_run_one`: if `job.host_handle` is set and `get_host_job` returns `None`, `mark(job, ERROR, error="host sources unavailable after restart")` and return before any build. If a binding exists, use `binding.profile` and `binding.llm` in place of `get_agent_profile` / `get_agent_llm`, `build_local_registry(self._store, profile=binding.profile)`, and set `cfg["configurable"]["skill_library"] = binding.skill_library` (nothing else sets it for a queue job); the rest (MCP, `build_graph(..., headless=True)`, interrupts) is unchanged. Config jobs are untouched.
  - `Agent.asubmit(self, prompt: str, *, thread: str | None = None) -> str`, `Agent.submit(...)` (sync via `_submit`), `Agent.job(self, job_id: str) -> "QueuedJob | None"`.

Decisions: `asubmit` opens the session, lazily builds one `WorkerPool(profile.load_queue_config(), JobRegistry(runner._store), store=runner._store, checkpointer=runner._checkpointer)` and awaits `start(user)`. `QueueConfig.enabled` is not consulted: calling `submit` is the host's opt-in. A spec-driven `Agent` (any `create_agent`) always submits a host job: a spec agent has no config identity a restart could resolve, which is a superset of the spec's "built with sources/skills/agents" condition. A YAML `Agent(agent=...)` submits a config job. `llm = runner._build_llm()` (one provider/model pair). `asubmit` passes `workspace=runner._build_config()["configurable"].get("workspace")` to `WorkerPool.submit` (C1 Task 9), so a host job keys memory by the same workspace as the agent's interactive turns (`TurnRunner._build_config` sets it); `asubmit` has opened the session, so `self._runner` exists. `Agent` records its handles; `_aclose` awaits `pool.stop()` and drops every recorded handle.

- [ ] **Step 1: Write the failing tests** (reuse `FakeStore`, `_mk_job` and the monkeypatch set from `tests/test_queue.py::test_worker_pool_build_lock_serializes_the_window`; `get_agent_profile` patched to raise in host tests):

```python
def test_queued_job_host_handle_round_trips_and_old_records_load():
    j = _mk_job(); j.host_handle = "host-x"; assert QueuedJob(**j.to_value()).host_handle == "host-x"
    v = _mk_job().to_value(); v.pop("host_handle"); assert QueuedJob(**v).host_handle is None
async def test_host_job_runs_on_bound_profile_and_llm(...):
    h = register_host_job(binding); job = await pool.submit(user_id="u1", agent_id="custom", message="m", host_handle=h)
    await pool.drain()
    assert built == [(binding.llm, binding.profile)] and reg.get("u1", job.job_id).status is JobStatus.DONE
    assert invoked_cfgs[0]["configurable"]["skill_library"] is binding.skill_library   # fake graph records its ainvoke config
    assert get_host_job(h) is None
async def test_handle_dropped_on_error(...):        # fake graph raises -> ERROR, get_host_job(h) is None
async def test_handle_dropped_on_queue_full_rejection(...):  # QueueConfig(max_depth=1), no workers started, two submits
    assert second.status is JobStatus.REJECTED and get_host_job(h2) is None and get_host_job(h1) is not None
async def test_recovered_host_job_without_handle_fails_explicitly(...):
    store.put(("jobs", "u1"), "j1", {**_mk_job(status=JobStatus.RUNNING).to_value(), "host_handle": "host-gone"})
    await pool.start("u1"); await pool.drain()
    j = reg.get("u1", "j1"); assert j.status is JobStatus.ERROR and j.error == "host sources unavailable after restart"
    assert built == []
async def test_cli_job_recovered_after_restart_still_runs(...):   # success criterion 6
    v = _mk_job(status=JobStatus.RUNNING).to_value(); v.pop("host_handle"); store.put(("jobs", "u1"), "j1", v)
    await pool.start("u1"); await pool.drain()
    assert reg.get("u1", "j1").status is JobStatus.DONE
async def test_agent_asubmit_runs_host_job(tmp_path):
    async with create_agent(llm=_fake_llm(), memory=InMemoryStore(), checkpointer=MemorySaver(), user="alice",
                            sources=[MappingSource({"skills/pdf/SKILL.md": PDF_MD})]) as agent:
        job_id = await agent.asubmit("hi"); await agent._pool.drain()
        j = agent.job(job_id); assert j.status is JobStatus.DONE and j.result == "pong"
        assert j.host_handle.startswith("host-") and get_host_job(j.host_handle) is None
        assert j.workspace == agent._runner._build_config()["configurable"].get("workspace")
async def test_agent_close_drops_pending_handles(monkeypatch):   # Review Focus 4
    async def _no_workers(self, user_id): return None
    monkeypatch.setattr(WorkerPool, "start", _no_workers)
    async with create_agent(...same args as above...) as agent:
        h = agent.job(await agent.asubmit("hi")).host_handle
        assert get_host_job(h) is not None
    assert get_host_job(h) is None
```

- [ ] **Step 2: Run** `uv run pytest tests/test_queue_host_jobs.py -q`. Expected: FAIL (`ziro.queue.host_jobs` missing).
- [ ] **Step 3: Implement** the interfaces and decisions above.
- [ ] **Step 4: Run** `uv run pytest tests/test_queue_host_jobs.py tests/test_queue.py tests/test_create_agent.py tests/test_sdk_smoke.py -q`. Expected: PASS.
- [ ] **Step 5: Commit** (`feat(queue): host jobs via Agent.submit with explicit restart failure`, trailer).

### Task 8: Docs, "Embedding ziro-core"

**Files:**
- Modify: `docs/subagents.md` (append `## Embedding ziro-core` after `## Open questions`)
- Modify: `apps/docs/reference/sdk.mdx` (append `## Embedding ziro-core` before the closing `<Note>`)
- Modify: `.claude/skills/configuring-ziro-agents/authoring-agents.md` (add `### Embedding ziro-core` at the end of `## 7. Code-first: create_agent / AgentSpec (no YAML)`)
- Modify: `.claude/skills/configuring-ziro-agents/SKILL.md` (one bullet under `### Add a subagent, a flavour, or configure Ziro from code` pointing at that section)
- Modify: `AGENTS.md` (the `HITL-boundary invariant` bullet in "Autonomous-agent security posture": add one sentence that the spawn ceiling now enforces it in code, `ziro/subagents/ceiling.py`)

Content each section must cover, in plain sentences with no em-dashes: `sources=` / `skills=` / `agents=` and their order; `ZiroDefaults()` as the only way to include ambient layers; the `StoreSource` key/value contract (`skills/<id>/SKILL.md`, `agents/<id>.agent.md`, `{"text": ...}`, `StoreSource.put`); `skill_discovery` modes and `skill_catalog_limits=(30, 6000)`; the context-channel delivery and per-turn pinning (the two refusal messages); the permission ceiling rule (mutating or dangerous tools with an `ask`/`deny` parent verdict are withheld, read-only ask-gated tools pass, `inherit_permissions` is a no-op); `Agent.submit` and the restart failure text. `docs/subagents.md` gets the ceiling subsection in full; the others link to it.

- [ ] **Step 1:** Write the sections.
- [ ] **Step 2:** Run `git diff -U0 | grep "^+" | grep "—"`. Expected: no output (no em-dash in the added text).
- [ ] **Step 3:** Run `uv run pytest tests/test_cli_readme_sync.py -q`. Expected: PASS (README untouched).
- [ ] **Step 4: Commit** (`docs: embedding ziro-core and the spawn permission ceiling`, trailer).

### Task 9: Final verification

- [ ] **Step 1:** `uv run mypy .` Expected: `Success: no issues found`. Fix any error with concrete types; no `Any`, no `type: ignore` added.
- [ ] **Step 2:** `uv run ziro schema --check` Expected: exit 0 (Plan B changes no config model). If it fails, run `uv run ziro schema --write`, confirm the diff is only from a model this plan touched, and commit it.
- [ ] **Step 3:** `uv run pytest tests/test_config_schemas.py tests/test_config_doctor.py tests/test_config_doctor_core.py -q` Expected: PASS. No `config_doctor/effects.py` change is needed (no new config fields).
- [ ] **Step 4:** `uv run pytest tests -q -n 4 -m "not e2e" -p no:cacheprovider 2>&1 | tee .nightly/plan-b-final.log; grep -E "^(FAILED|ERROR) " .nightly/plan-b-final.log | sed 's/ - .*//' | sort > .nightly/plan-b-final-failures.txt; comm -13 .nightly/baseline-failures.txt .nightly/plan-b-final-failures.txt` Expected: `comm` prints nothing (every failure is in the baseline). Snapshot tests run (Linux server); none should change.
- [ ] **Step 5:** Success criteria check: 3 = `test_store_source_agent_lists_and_refreshes`; 5 = `test_hitl_parent_spawn_withholds_shell_and_write` (all four source kinds) and `test_read_only_tools_pass_even_when_ask_gated`; 6 = `test_cli_job_recovered_after_restart_still_runs`; 7 = Step 1.
- [ ] **Step 6:** Append the Plan B entry to `docs/superpowers/plans/2026-10-16-nightly-log.md` (tasks, commits, decisions where the plan left a choice, deviations, gate results). Commit it with this plan file and any fix-ups (`chore: plan B verification fixes and log`, trailer). Do not push.
