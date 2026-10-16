# Embeddable sources for skills and subagents: design

Status: approved in conversation 2026-10-10 (sections 1-4); revised 2026-10-11
after review round 1 (opencode `mimo-v2.6-pro`, "rework") and round 2
("approve with changes"); pending written-spec review.
Branch: `spec/embeddable-sources`.

## 1. Goal

Make `ziro-core` usable as a central chat engine that any host application
embeds, with the host deciding which skills and subagents each agent sees.
Today both are discovered from process-wide state (cwd walk-up, `ZIRO_HOME`,
`ZIRO_WORKSPACE`, the global plugin registry, a module-level skills index), and
`create_agent` has no way to pass them in.

### Requirements

1. **Per-agent.** Many agents with different skill and subagent sets run side
   by side in one process without sharing or thrashing state.
2. **Remote sources.** Skills and subagents can come from disk, from memory,
   or from a LangGraph `BaseStore` (DB-backed).
3. **Hybrid discovery.** Small skill libraries are listed in the system prompt
   (deepagents style); large ones fall back to search. Opt-in (see 4.1).
4. **Explicit set.** When the host passes sources, that is the full set.
   Ambient layers are included only on purpose via `ZiroDefaults()`.
5. **Live refresh.** A source change (disk edit, DB write) is picked up lazily
   on the next turn, without rebuilding the agent (limits in 4.5).
6. **Same mechanism for subagents.** One source can supply both skills and
   subagent definitions (a "bundle").
7. **No behaviour change by default.** Omitting every new argument reproduces
   today's prompt, tool binding and discovery exactly, for the CLI and for
   `create_agent`.

### Success criteria

1. Two agents in one process with disjoint `skills=` each see only their own
   skills in catalog and search; building or refreshing one never invalidates
   the other's cache.
2. Two parents in one process with different sources that both define child
   `helper` each spawn their own `helper` (no shared compiled child graph).
   Two parents that share one `SubagentLibrary` but have disjoint `skills=`
   spawn children that see disjoint skills.
3. An agent built with `sources=[StoreSource(store, ("acme", "skills"))]`
   lists a skill and a subagent written to the store, and sees a skill added
   after build on its next turn.
4. An agent built with no new arguments has a byte-identical system prompt and
   identical core tool names to master, for the CLI default profile and for a
   bare `create_agent()`.
5. A parent whose effective F06 verdict for `shell:run_shell` is `ask` spawns
   a child that declares `run_shell` without that tool bound, for every source
   kind including `ZiroDefaults`. A read-only ask-gated tool (e.g. an MCP
   tool under `mcp_default_ask`) is still passed through.
6. A CLI background job recovered after a simulated restart still runs.
7. `mypy .` stays green; no new `Any`.

### Non-goals

- A pluggable filesystem backend for `read_file`/`write_file`.
- Executing skill scripts. Sources are text.
- Persisting host sources across process restarts.
- MCP servers or hooks via sources.
- New `settings.yaml` fields. v1 knobs are constructor arguments (see 2.3);
  no `ziro schema --write` or `config_doctor/effects.py` work.

## 2. Components and public API

### 2.1 `ziro.sources` (new package)

```python
class Source(Protocol):
    id: str                                    # diagnostics and catalog provenance
    def files(self, prefix: str) -> list[str]  # relative posix paths under prefix
    def read(self, path: str) -> str
    def version(self) -> str                   # fingerprint; a change triggers rebuild
```

**Layout.** Libraries read two prefixes from every source:

```
skills/<id>/SKILL.md          # plus references/, scripts/, sibling files
agents/<id>.agent.md
```

Ziro plugins ship `agents/*.md` with namespaced ids (`<plugin>:<agent>`,
`core/agent_profiles.py:704-707`); that shape is handled inside `ZiroDefaults`
only, not by the generic layout.

**Implementations:**

| Class | Backing | `version()` |
|---|---|---|
| `DirectorySource(path, layout="bundle")` | directory on disk. `layout="skills"` maps the root to `skills/`, `layout="agents"` maps it to `agents/` (used by the shorthands, 2.3) | stat sweep via `skills_fingerprint` (`skills/loader.py:95-108`) |
| `MappingSource(files: Mapping[str, str])` | in-memory dict, path to text; copied at construction, immutable | content hash computed once at construction |
| `StoreSource(store, namespace, ttl=5.0)` | LangGraph `BaseStore` (contract 2.1.1) | hash of sorted `(key, updated_at)` pairs, cached for `ttl` seconds |
| `ZiroDefaults(plugins=True)` | today's ambient chain, order **project `.ziro` > `~/.ziro` > bundled > enabled plugins** (native shadows plugin, `core/skills_catalog.py:70-72`) | combined fingerprint of those roots |

`MappingSource` is immutable on purpose: hosts that need mutation build a new
agent or use `StoreSource`.

#### 2.1.1 `StoreSource` contract

- `namespace`: a host-chosen `tuple[str, ...]`; the source owns everything
  under it.
- Key: the relative posix path, e.g. `skills/pdf/SKILL.md`,
  `agents/helper.agent.md`.
- Value: `{"text": "<file contents>"}`. Items whose value lacks a `str` `text`
  are skipped with a diagnostic.
- `files(prefix)`: `store.search(namespace, limit=100, offset=n)` looped until
  a short page, filtered by key prefix. `search` matches sub-namespaces too,
  which is intended: the source owns everything under `namespace`.
- `version()`: hash of sorted `(SearchItem.key, SearchItem.updated_at)` over
  the same listing.
- Host helper: `StoreSource.put(store, namespace, path, text)` writes one file
  with the right shape (validates the path per 5.1).

### 2.2 Typed libraries

One pair per agent instance; no module-level state.

```python
@dataclass(frozen=True)
class SkillMeta:
    skill_id: str
    name: str
    description: str
    source_id: str
    origin: str            # "bundled" | "workspace" | "plugin" | "host"
    plugin: str | None     # short plugin name when origin == "plugin"
    path: Path | None      # on-disk SKILL.md for DirectorySource/ZiroDefaults, else None

@dataclass(frozen=True)
class SkillHit:            # ziro-owned search result, no langchain types in the API
    skill_id: str
    text: str
    score: float
```

- `SkillLibrary(sources, *, ref_extensions=DEFAULT_REF_EXTENSIONS, max_file_bytes=262_144, max_entries=500)`
  - `catalog() -> list[SkillMeta]`, sorted by `skill_id`
  - `search(query, k) -> list[SkillHit]` (BM25, built lazily)
  - `read(skill_id, rel_path) -> str`
  - `scoped(ids) -> SkillLibrary` (filtered view sharing the parent's cache)
  - `version() -> str`, `diagnostics() -> list[Diagnostic]`
- `SubagentLibrary(sources, specs=(), *, max_entries=500)`
  - `catalog() -> list[AgentMeta]` (id, description, source_id)
  - `profile(agent_id) -> ProfileLike`
  - `version() -> str`, `diagnostics() -> list[Diagnostic]`
  - code-defined `specs` win over file definitions with the same id.

`max_entries` counts skills (or agent definitions) per source, not files.
`ZiroDefaults` libraries take `ref_extensions` from today's
`skill_ref_extensions()` (`core/resources.py`); host libraries never read
ambient settings.

Duplicate ids: first source in order wins; the catalog records the winning
`source_id`. Subagents add one rule on top: a code-defined `AgentSpec` beats
any file or text definition with the same id, whatever source order says,
because a spec passed in code is the host's most explicit statement.

**Identity and retention.** Each library gets a monotonic `token: int` at
construction (process counter, never reused). Caches key on `token`, never on
`id()`. `scoped(ids)` views are memoized per `(token, frozenset(ids))` and get
their own token, so a scoped view and its parent never collide in a cache.

**Legacy adapters** (for 2.4 only, not part of the embedding API):
`SkillLibrary.index() -> BM25Index[Document]` returns the chunk index the
library already builds for `search`, and `stats() -> dict` returns
`{"skills", "chunks", "roots"}`.

**`ProfileLike` and text-backed definitions.** `AgentProfile` today reads
persona and tool policy from `agent_md_path` on disk (`core/agent_profiles.py:161,
289-296, 315-329`), which a store or mapping definition does not have.
Changes:
- `parse_agent_md` gains a text entry point, `parse_agent_md_text(text)`; the
  path version wraps it.
- New `AgentDefinition(frontmatter: dict[str, object], body: str, source_id: str)`.
- `AgentProfile` gains `definition: AgentDefinition | None`; when set, persona
  and tool policy come from it instead of `agent_md_path`. `agent_md_path`
  stays for CLI display.
- `profile()` returns `ProfileLike`, the duck-type `SpecProfile` already
  satisfies (`profiles/spec_profile.py:58-61`), so code-defined specs and
  file/text definitions share one return type.

### 2.3 `create_agent` additions

```python
create_agent(
    sources=[DirectorySource("./bundle"), ZiroDefaults()],   # feeds both libraries
    skills=["./more-skills"],              # str | Path only -> DirectorySource(layout="skills")
    agents=[AgentSpec(...), "./agents"],   # AgentSpec | str | Path -> layout="agents"
    subagents=SpawnPolicy(...),            # unchanged: policy / allowlist
    skill_discovery="legacy",              # "legacy" | "auto" | "catalog" | "search"
    skill_catalog_limits=(30, 6000),       # (max skills, max rendered chars) for "auto"
)
```

- `Source` objects go only in `sources=`; the shorthands accept paths (and
  `AgentSpec` for `agents=`).
- Order: `sources` first, then `skills`, then `agents`, each in given order.
- Default: when `sources`, `skills` and `agents` are all `None`, the agent gets
  `[ZiroDefaults()]`.
- `AgentSpec` gains the same fields; the new kwargs join the spec-or-kwargs
  exclusivity tuple (`agent.py:449-456`).
- A `DirectorySource` path that does not exist raises `ValueError` here.

### 2.4 Back-compat of existing globals

These keep their signatures and are re-implemented over libraries:

| Function | New implementation |
|---|---|
| `skills_index()`, `reindex_skills(force)` | `index()` / `stats()` of the process-wide `ZiroDefaults` `SkillLibrary` |
| `skills_index(roots=)`, `reindex_skills(roots=)` | same adapters on a throwaway `SkillLibrary` over `DirectorySource`s for those roots |
| `list_skills()`, `list_skills(skills_dir, scope=)` | `catalog()` of the default (or throwaway) library, converted to `SkillInfo`. Both are disk-backed, so `SkillMeta.path` is always set here; the converter asserts it |
| `skill_roots()`, `combined_skill_roots()` | unchanged; `ZiroDefaults` is built on them |
| `all_subagent_profiles()`, `get_subagent_profile()`, `list_subagent_profiles()` | process-wide `ZiroDefaults` `SubagentLibrary`, materializing full `AgentProfile`s |

`/skills`, `/reload-skills`, plugin hot-load and `manage_agents.py:128` keep
working unchanged.

## 3. Data flow

The profile is the carrier. Both build paths pass one to
`build_graph(profile=...)` and `register_subagent_tools(registry, ctx, profile)`.
`SpecProfile` and `AgentProfile` gain `skill_library`, `subagent_library` and
`skill_discovery`. `SpecProfile` builds them from the new arguments;
`AgentProfile` uses the shared `ZiroDefaults` pair and `"legacy"`.

```
create_agent(sources, skills, agents)
  └─ SpecProfile{skill_library, subagent_library, skill_discovery}
       ├─ build_local_registry(profile) ─ make_skill_tools()        # library-free tool objects
       ├─ build_graph(profile) ─ agent node ─ system prompt (section 4)
       │     run config: configurable["skill_library"] = profile.skill_library
       └─ SpawnContext{..., subagents, skills, ceiling}              # ceiling: 5.3
            └─ orchestrator: ctx.subagents.profile(id)
                 ├─ permission ceiling applied here (5.3)
                 └─ child run config:
                      configurable["skill_library"] =
                          child spec's own library, if declared
                          else parent library .scoped(child.skills)   (memoized view)
                      subagent_library = parent's (max_depth still gates grandchildren)
```

**Late binding of skill tools.** Skill tools are built once and hold no
library. Each call reads `configurable["skill_library"]` from its injected
`RunnableConfig` (annotated exactly `RunnableConfig`, per the AGENTS.md
injection invariant) and falls back to the `ZiroDefaults` library when absent.
Because the tool objects are library-free, a child's `registry.view(allowed)`
(`subagents/orchestrator.py:176`, sharing `_tools` per `tools/registry.py:205`)
is correct as is: the child's scope comes from its run config, not from its
tool objects. This replaces today's `configurable.scoped_skills` filtering
(`rag/retriever.py:355-363, 417-421`) with the same per-call mechanism.

### 3.1 Call sites that move

| Today | After |
|---|---|
| `rag/retriever.py` skill tools via `skills_index()`, `_resolve_skill_root`, `_scoped_skills` | `make_skill_tools()`, late-bound (section 3); `search_rag` stays in `make_rag_tools()` |
| `rag/retriever.py:278-324` `_filter_plugin_skills`, `_skill_plugin_blocked` | kept, applied by `make_skill_tools` to `origin == "plugin"` entries only |
| `skills/loader.py:125-129` `_default_roots()` via `combined_skill_roots()` | backs `ZiroDefaults` only |
| `core/skills_catalog.py:139-174` `list_skills`, `_plugin_skill_roots` | wrapper per 2.4 |
| `subagents/orchestrator.py:174, 201, 336, 361` `get_subagent_profile` / `list_subagent_profiles` | `ctx.subagents.profile(id)` / `.catalog()` |
| `subagents/orchestrator.py:80` `_GRAPH_CACHE` key `(agent_id, rights_fp, provider, model, effort)` | key gains `(subagent_library.token, subagent_library.version())`; `rights_fp` is the ceiling-filtered rights (5.3). Skill library is **not** in the key: it is late-bound through run config, so one compiled child graph serves any skill scope. The cache becomes an LRU bounded at 64 entries; on a `version()` change, entries with the same `(agent_id, token)` and an older version are evicted. Each entry strongly holds its library, so a token can never outlive its object. `reset_subagent_cache()` unchanged |
| `subagents/tool.py:41-59` `_enumerate_children` | `ctx.subagents.catalog()` |
| `subagents/tool.py:74-92` `_plugin_gate` | kept, applied to plugin-origin children only |
| `plugins/discovery.py` `plugin_skill_owners`, `plugin_subagent_owners`, `enabled_plugin_agent_specs` | used inside `ZiroDefaults` only |
| `graph/graph.py:350` fallback `build_local_registry` inside `build_graph`; `ziro_cli/cli/run_scenarios.py:132` profile-less call | profile-less calls get the `ZiroDefaults` pair |
| `queue/worker.py:212, 233` profile + registry rebuild per job | split paths, 3.2 |
| `configurable.scoped_skills` | tools no longer read it (filtering is the scoped library in `configurable["skill_library"]`). It stays as the subagent marker for `permissions/mode.py:70` (key presence) and the scoped-skills prompt line (`graph/nodes.py:426-435`) |

### 3.2 Background queue

Jobs are durable and crash-recoverable (`queue/worker.py:79-95, 127-145`).
Two resolution paths:

- **Config jobs** (no handle; the CLI, `chat_once --submit`): unchanged,
  `get_agent_profile(agent_id)` per job. Recovery after restart works as today.
- **Host jobs** (agent built with any of `sources`/`skills`/`agents`):
  - Submit: `Agent.submit(prompt, *, thread=None) -> str` (job id). It mints
    `host_handle = f"host-{uuid4().hex}"`, registers the agent's
    `(SkillLibrary, SubagentLibrary, ProfileLike, llm)` in a process-local map
    under that handle, then calls `WorkerPool.submit`.
  - Record: `QueuedJob` gains `host_handle: str | None = None`, carried by
    `to_value` / `from_value`; old records without it read as `None`.
  - Run: `WorkerPool._run_one` (`queue/worker.py:212, 233`) uses the mapped
    profile, llm and libraries instead of `get_agent_profile` /
    `get_agent_llm` / `build_local_registry(profile=...)` when
    `host_handle` is set.
  - Lifetime: the map holds a **strong** reference until the job reaches
    `DONE`, `ERROR` or `REJECTED` (including the queue-full rejection in
    `WorkerPool.submit`, `queue/worker.py:141-147`), then drops it.
  - Recovery: a recovered host job whose handle is absent (process restarted)
    fails with `"host sources unavailable after restart"`; it never falls
    back to `ZiroDefaults`.

### 3.3 Concurrency and refresh cadence

- Each library has its own lock and cache. The `ZiroDefaults` pair is shared
  by agents that use it, as the single index is today.
- `version()` is checked **at most once per turn per library**, at turn start
  (prompt build); tool calls within the turn reuse that result. Sources may
  cache further (`StoreSource.ttl`).
- **Last good snapshot.** Per source, the library keeps the last successful
  `(version, parsed catalog)`. If `version()` or `files()` raises, the library
  serves that snapshot and logs a warning; with none, the source contributes
  nothing and a diagnostic is recorded. File contents are read on demand; a
  failing `read()` returns a tool-error string.

## 4. Prompt and tools

### 4.1 Discovery modes (`skill_discovery`)

| Mode | What the model is told (via the context channel, 4.3) | Skill tools |
|---|---|---|
| `legacy` (default) | nothing new; today's `BASE_SYSTEM` byte for byte | today's: registered under `rag`, core-bound only if the profile's tool policy lists them |
| `catalog` | the catalog: `- <id>: <description>` per skill, sorted by id, descriptions cut to 200 chars | core-bound `search_skills`, `load_skill`, `load_skill_ref` |
| `search` | one line: "N skills available; call search_skills before producing any artifact" | same three |
| `auto` | `catalog` when the catalog has ≤ `skill_catalog_limits[0]` skills and renders to ≤ `[1]` chars, else `search` | same three |

In non-legacy modes the three skill tools are **always** bound, whatever the
mode resolves to and even while the library is empty, so the tool schema never
changes when `auto` flips or skills come and go. Only the context-channel text
changes; an empty library is announced as "no skills available". `auto` is
re-evaluated when `version()` changes.

The CLI stays on `legacy`. Moving it to `auto` is a separate later change with
its own reviewed golden prompt diff.

### 4.2 Tools

- `load_skill(skill_id)` (new): full `SKILL.md` plus the reference list that
  `search_skills` appends today.
- `search_skills`, `load_skill_ref`: unchanged contracts, backed by the bound
  library. In non-legacy modes they are core-bound, which also closes today's
  gap where `create_agent` agents reach skill tools only through `load_tools`
  (`graph/graph.py:369-376`).

### 4.3 Catalog delivery: the context channel, not `BASE_SYSTEM`

The catalog is **not** placed in the system prompt. `BASE_SYSTEM` is rebuilt
on every model call today (`graph/nodes.py:355-425`), so a catalog there could
change between two steps of one turn and would invalidate the prompt cache for
the whole history on every change.

Instead the catalog is delivered by the **context channel**, a separate
subsystem specified in `2026-10-16-context-channel-design.md` (Claude Code /
Codex style: static system prompt, a session-start context message, and
change messages appended only at turn start). This spec only defines what the
skills side hands to it:

- `SkillLibrary.context_snapshot(view, mode, limits, active_plugin_ids) -> SkillsSnapshot`,
  a frozen value: `version`, resolved mode, the rendered text (4.1 table),
  and the set of skill ids. Rendered from the run-config library, so a scoped
  child gets its own view.
- `SkillsSnapshot.diff(previous) -> str | None`: change text ("skills added:
  x; removed: y", or the full text if the mode flipped), `None` when nothing
  changed.
- **Turn pinning.** The context channel takes one snapshot per user turn, at
  the turn's first model call, and stores its version in graph state. Skill
  tools for the rest of the turn resolve against that pinned snapshot:
  `load_skill(x)` for an id in the snapshot that has since been removed
  returns "skill 'x' was removed after this turn started"; a skill added
  mid-turn appears from the next turn. So nothing changes mid-turn.

Non-legacy `BASE_SYSTEM` is built once per agent with neutral skills wording
("Skills are listed in the skills context; load one with load_skill before
producing an artifact"). It does not depend on the resolved mode, because the
tool set is fixed (4.1).

**Dependency.** `catalog`, `search` and `auto` ship only once the context
channel exists (Plan B step 4 waits for it). Plan A and `legacy` have no
dependency on it.

### 4.4 Scoping and plugin toggles

A scoped child sees only its filtered view in catalog and search. Per-thread
disabled plugin skills are dropped from the snapshot (4.3) and from tool results
(today's `_filter_plugin_skills` semantics), applying only to `origin ==
"plugin"` entries.

### 4.5 Subagent menu and live refresh

The spawn tool's menu is rendered when the tool is built
(`subagents/tool.py:96`) and stays frozen for that graph, keeping the tool
schema stable. Definitions added later are spawnable by name (resolved live
through `ctx.subagents.profile(id)`); the menu picks them up on the next graph
build. Skills refresh at turn boundaries (3.3).

The menu's `[tools: ...]` hint (`subagents/tool.py:41-59`) lists each child's
declared tools and marks those the ceiling would withhold under the parent's
mode at build time as `(withheld)`. The authoritative check still runs at
spawn (5.3), since mode and grants can change after build.

## 5. Errors, security, trust

### 5.1 Paths and caps

- All reads go through `library.read(id, rel)`, which rejects absolute paths,
  `..`, backslashes, drive letters and empty segments before calling a source.
  `StoreSource.put` applies the same check.
- Ids must match the existing `_safe_name` pattern.
- `DirectorySource` checks the resolved real path stays inside its root
  (today's `load_skill_ref` symlink check).
- The extension allowlist is the library's `ref_extensions` (2.2).
- Files over `max_file_bytes` (256 KB) are truncated with a marker. This is
  new for the CLI too: `load_skill_ref` has no cap today
  (`rag/retriever.py:448-450`).
- Entries over `max_entries` per source are skipped with a diagnostic.

### 5.2 Failures

| Case | Behaviour |
|---|---|
| `DirectorySource` path missing at `create_agent` | `ValueError` (fail fast) |
| malformed frontmatter / unparsable `*.agent.md` | skip entry, record in `diagnostics()`; never raise mid-turn |
| source raises at runtime | last good snapshot (3.3), warning logged |
| unknown id in `load_skill` / spawn | tool-error string listing the nearest ids |
| host job recovered without live handle | job fails explicitly (3.2) |

Logging uses `logging` only; never stdout/stderr (libraries run on the graph
background thread).

### 5.3 Permission ceiling (new enforcement)

Today nothing in code stops an approval-gated parent from spawning a
shell-capable child: `resolve_child_allowed` intersects tool *rights* only
(`subagents/orchestrator.py:131-144`) and the HITL invariant is config
discipline (`allowed_children` in `agents/default/settings.yaml`). This spec
adds enforcement:

- **Where:** in the orchestrator at spawn (`run_subagent` / `get_child_graph`),
  which receives the parent's `state` and `config`. Not in `SubagentLibrary`,
  which has no parent context.
- **Plumbing:** `SpawnContext` (`subagents/orchestrator.py:58-72`) gains
  `ceiling: SpawnCeiling`, built where the parent graph is built, holding the
  parent's `PermissionPolicy`, `ModesConfig | None`, `mutating_globs`
  (`ModesConfig.mutating_globs`, default `("fs_write:*", "shell:*")`,
  `modes/models.py:33`) and agent id. Today these exist only as closures in the
  tool node (`graph/nodes.py:703-705, 804`).
- **Verdict:** for each tool `q` the child would bind,
  `apply_mode(policy, resolve_spec(config, modes_config), q, registry.source_of(q),
  set(state["tool_permissions"]), load_durable_grants(ctx.store, user, agent),
  mutating_globs)` (`permissions/mode.py:29-31`, `permissions/store.py:15`).
  Durable grants are included so an allow-always is honoured; `source` is
  passed so MCP tools get `mcp_default_ask`.
- **Rule (mutating surface only):** a tool is withheld when it matches
  `mutating_globs` or the policy's `dangerous_default_deny`
  (`permissions/models.py:39`) **and** its verdict is `ask` or `deny`.
  Read-only ask-gated tools (MCP under `mcp_default_ask`, playwright, etc.)
  pass through, where the child's own policy still gates them. This is
  exactly the HITL invariant from AGENTS.md: an approval-gated parent never
  yields a shell-capable or write-capable child.
- **Reporting:** the spawn result lists withheld tools
  (`"tools withheld by parent ceiling: ..."`) and the event is logged.
- **Dynamic:** evaluated per spawn, so a parent in `auto` mode (which lifts
  `ask`) can grant more than the same parent in default mode.
- **Scope:** every source, `ZiroDefaults` included. Shipped children
  (`agents/.subagents/*.agent.md`) declare no mutating tool their shipped
  parents ask about, so CLI behaviour is unchanged; a golden test pins that.
- **Not configurable.** `SpawnPolicy.inherit_permissions`
  (`subagents/models.py:65`, read nowhere today) does not disable it; the
  field is documented as a no-op and left for a later cleanup.
- The child's graph cache key (3.1) includes the ceiling-filtered rights
  fingerprint, so differently-gated spawns never share a compiled child.

### 5.4 Trust provenance

- **Host sources are trusted by provenance**: whoever can write a host
  directory, mapping or store namespace defines skills and subagents. The
  ceiling (5.3) is the containment for subagents from any source.
- **The F19b project trust gate has nothing to drop in a source.** It ignores
  `DANGEROUS_PROJECT_FILES` (`permissions.yaml`, `mcp_servers.yaml`,
  `hooks.yaml`, `plugin_config.yaml`; `core/trust.py:31-35`) from an untrusted
  project `.ziro`. Sources only ever read `skills/**` and `agents/*.agent.md`,
  never those files, so no source type, `ZiroDefaults` included, can pick
  them up. No new gate is added.
- **Subagent definitions from untrusted roots** are not dropped (today they
  load from an untrusted project `.ziro`, `core/agent_profiles.py:315-329`,
  and that stays the same for `ZiroDefaults`). The ceiling (5.3) is what
  contains them, for every source.
- **Model and provider** in a child definition resolve as one pair, never
  independently.
- **Skill scripts** are text only; never executed or materialized by the
  library.

### 5.5 Prompt injection

Skill content is authored by whoever controls the source, the same exposure as
today. The 200-char description cut bounds the always-on catalog.

## 6. Testing

Unit (`packages/ziro-core/tests`):

- Each `Source`: `files`, `read`, `version` changes on edit (`StoreSource`
  respects `ttl`); traversal and absolute-path rejection; `StoreSource.put`
  shape; `DirectorySource` layouts.
- `SkillLibrary`: first-source-wins, `scoped()`, lazy rebuild once per turn,
  last-good snapshot when a source raises, diagnostics, caps,
  `ref_extensions` isolation from ambient settings.
- `SubagentLibrary`: spec beats file, text-backed `AgentDefinition` persona and
  tool policy, model/provider pair resolution.
- Isolation: two agents, disjoint `skills=`; two parents, same child id,
  disjoint sources (graph cache key); two parents sharing one
  `SubagentLibrary` with disjoint `skills=` (late binding: children see
  disjoint skills from one cached child graph).
- Graph cache: LRU bound, eviction on `version()` change, token never reused.
- Ceiling: HITL parent plus shell child withheld at spawn for host source and
  for `ZiroDefaults`; `auto`-mode parent allows it; durable allow-always
  grant allows it; read-only MCP ask-gated tool passes; withheld tools
  reported and marked in the spawn menu. Golden test: shipped parent/child
  pairs lose no tools.
- Modes: `auto` thresholds; empty library still binds the three tools and
  renders "no skills available"; snapshot text byte-stable for a fixed
  `(version, plugins, mode)`; `diff()` returns `None` when unchanged and the
  added/removed ids otherwise; re-resolution on growth.
- Turn pinning: a skill removed mid-turn gives the "removed after this turn
  started" error; a skill added mid-turn is absent until the next turn.
- Golden back-compat: system prompt (both `BASE_SYSTEM.format` call sites)
  and core tool names for the CLI default profile and bare `create_agent()`,
  compared against a fixture recorded from master and committed in step 1
  (not a live diff against master); must be identical.
- Queue: `Agent.submit` host job runs via handle; handle dropped on `DONE`,
  `ERROR` and `REJECTED`; recovered host job fails explicitly; old job records
  without `host_handle` load; CLI job recovered after restart still runs.
- Back-compat wrappers: `skills_index(roots=)`, `list_skills(skills_dir)`,
  `all_subagent_profiles()` return today's types and contents.

Integration: `create_agent(sources=[StoreSource(InMemoryStore(), ns)],
skill_discovery="auto")`; write a skill after build; the next turn's catalog
includes it (fake LLM, no network).

Existing suites (`/skills`, `/reload-skills`, subagent scoping, plugin skill
gating) stay green unchanged.

## 7. Rollout

Each step is a separate commit with the suite and `mypy .` green. The steps
split into **two implementation plans** under this one spec:

**Plan A, behaviour-preserving (steps 1-2).** Success criteria 1, 2, 4, 7.
Nothing user-visible changes.

1. Golden fixture recorded from master. `ziro.sources`, libraries (tokens,
   legacy adapters), `AgentDefinition`/`parse_agent_md_text`; `ZiroDefaults`
   as the only user; globals re-implemented per 2.4.
2. Late-bound skill tools and orchestrator call sites moved (3.1); graph
   cache key, LRU and eviction.

**Plan B, new behaviour (steps 3-6).** Success criteria 3, 5, 6.

3. Permission ceiling at spawn (5.3), `SpawnCeiling`, menu marking.
4. `create_agent`/`AgentSpec` arguments, discovery modes, `load_skill`,
   `SkillsSnapshot`, turn pinning, neutral non-legacy `BASE_SYSTEM` wording.
   **Blocked on the context channel** (4.3); steps 3 and 5 are not, and can
   land first.
5. Queue split paths and `Agent.submit` (3.2).
6. Docs: `docs/subagents.md`, the code-first agent config docs, and the
   `configuring-ziro-agents` skill gain an "Embedding ziro-core" section.

## 8. Open questions

None blocking. Defaults (30 skills / 6000 chars, 256 KB, 500 entries,
`StoreSource.ttl=5s`) are constructor arguments and can be tuned after real
use.

## Appendix: review round 1 disposition

| Finding | Disposition |
|---|---|
| B1 back-compat vs default mode | `legacy` default (4.1); criterion 4 kept |
| B2 `StoreSource` contract | defined (2.1.1) |
| M1 child graph cache | key includes library identity + version (3.1) |
| M2 ceiling placement | at spawn, F06-aware, all sources (5.3) |
| M3 queue durability | split paths, strong ref until terminal (3.2) |
| M4 text-backed profiles | `AgentDefinition`, `ProfileLike` (2.2) |
| M5 trust gate | provenance documented (5.4); gate mechanism superseded by round 2 N7 |
| M6 layout vs shorthand | `DirectorySource(layout=)` (2.1) |
| m1-m12, nits | fixed inline (2.1, 2.2, 2.4, 3.1, 3.3, 4.1-4.5, 5.1, non-goals) |

## Appendix: review round 2 disposition

| Finding | Disposition |
|---|---|
| N1 child skill wiring | late binding via `configurable["skill_library"]` (section 3); criterion 2 extended |
| N2 block cache key | key adds token, mode, limits; rendered from the run-config library (4.3) |
| N3 ceiling inputs and plumbing | `apply_mode` with durable grants and source; `SpawnCeiling` on `SpawnContext`; mutating surface only (5.3) |
| N4 cache growth, `id()` reuse | monotonic library token, LRU 64, eviction on version change, entries hold their library (2.2, 3.1) |
| N5 menu vs ceiling | withheld tools marked in the menu (4.5) |
| N6 wrapper return types | `index()` / `stats()` legacy adapters; disk-backed `path` asserted (2.2, 2.4) |
| N7 trust gate mechanism | stated: sources never read gated files; ceiling contains definitions (5.4) |
| N8 host submit path | `Agent.submit`, `QueuedJob.host_handle` (3.2) |
| N9 format call sites | superseded: no `{skills_block}`, `BASE_SYSTEM` untouched by skills (4.3) |
| N10-N14 | fixed inline (2.1.1, 2.2, 3.2, 4.3, 4.5, 6) |

## Appendix: design change 2026-10-16

User review question: a catalog in `BASE_SYSTEM` can change between two model
calls of one turn, since the system prompt is rebuilt on every call. Decision:
drop `{skills_block}`; deliver the catalog through a separate context-channel
subsystem (own spec) with per-turn snapshot pinning; bind a fixed skill tool
set in non-legacy modes so the schema never changes. N2 (block cache key) is
replaced by `SkillsSnapshot`.
| Plan split | two plans under one spec (7) |
