# Embeddable sources for skills and subagents: design

Status: approved in conversation 2026-10-10 (sections 1-4); revised 2026-10-11
after review round 1 (opencode `mimo-v2.6-pro`, verdict "rework"); pending
written-spec review.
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
3. An agent built with `sources=[StoreSource(store, ("acme", "skills"))]`
   lists a skill and a subagent written to the store, and sees a skill added
   after build on its next turn.
4. An agent built with no new arguments has a byte-identical system prompt and
   identical core tool names to master, for the CLI default profile and for a
   bare `create_agent()`.
5. A parent whose effective F06 verdict for `shell:run_shell` is `ask` spawns
   a child that declares `run_shell` without that tool bound, for every source
   kind including `ZiroDefaults`.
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
- `files(prefix)`: `store.search(namespace, limit=...)` paginated, filtered by
  key prefix.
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
`source_id`.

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
| `skills_index()`, `reindex_skills(force)` | process-wide `ZiroDefaults` `SkillLibrary` |
| `skills_index(roots=)`, `reindex_skills(roots=)` | throwaway `SkillLibrary` over `DirectorySource`s for those roots |
| `list_skills()`, `list_skills(skills_dir, scope=)` | `catalog()` of the default (or throwaway) library, converted to `SkillInfo` (`path` from `SkillMeta.path`) |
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
       ├─ build_local_registry(profile) ─ make_skill_tools(profile.skill_library)
       ├─ build_graph(profile) ─ agent node ─ system prompt (section 4)
       └─ SpawnContext{..., subagents=profile.subagent_library, skills=profile.skill_library}
            └─ orchestrator: ctx.subagents.profile(id)
                 ├─ permission ceiling applied here (5.3)
                 └─ child profile:
                      skill_library = child spec's own sources, if declared
                                      else parent library .scoped(child.skills)
                      subagent_library = parent's (max_depth still gates grandchildren)
```

### 3.1 Call sites that move

| Today | After |
|---|---|
| `rag/retriever.py` skill tools via `skills_index()`, `_resolve_skill_root`, `_scoped_skills` | `make_skill_tools(library)`; `search_rag` stays in `make_rag_tools()` |
| `rag/retriever.py:278-324` `_filter_plugin_skills`, `_skill_plugin_blocked` | kept, applied by `make_skill_tools` to `origin == "plugin"` entries only |
| `skills/loader.py:125-129` `_default_roots()` via `combined_skill_roots()` | backs `ZiroDefaults` only |
| `core/skills_catalog.py:139-174` `list_skills`, `_plugin_skill_roots` | wrapper per 2.4 |
| `subagents/orchestrator.py:174, 201, 336, 361` `get_subagent_profile` / `list_subagent_profiles` | `ctx.subagents.profile(id)` / `.catalog()` |
| `subagents/orchestrator.py:80` `_GRAPH_CACHE` key `(agent_id, rights_fp, provider, model, effort)` | key gains `(id(subagent_library), subagent_library.version())`; `reset_subagent_cache()` unchanged |
| `subagents/tool.py:41-59` `_enumerate_children` | `ctx.subagents.catalog()` |
| `subagents/tool.py:74-92` `_plugin_gate` | kept, applied to plugin-origin children only |
| `plugins/discovery.py` `plugin_skill_owners`, `plugin_subagent_owners`, `enabled_plugin_agent_specs` | used inside `ZiroDefaults` only |
| `graph/graph.py:350` fallback `build_local_registry` inside `build_graph`; `ziro_cli/cli/run_scenarios.py:132` profile-less call | profile-less calls get the `ZiroDefaults` pair |
| `queue/worker.py:212, 233` profile + registry rebuild per job | split paths, 3.2 |
| `configurable.scoped_skills` | tools no longer read it (filtering is the scoped library). It stays as the subagent marker for `permissions/mode.py:70` (key presence) and the scoped-skills prompt line (`graph/nodes.py:426-435`) |

### 3.2 Background queue

Jobs are durable and crash-recoverable (`queue/worker.py:79-95, 127-145`).
Two resolution paths:

- **Config jobs** (no handle; the CLI, `chat_once --submit`): unchanged,
  `get_agent_profile(agent_id)` per job. Recovery after restart works as today.
- **Host jobs** (agent built with any of `sources`/`skills`/`agents`): the job
  record carries a `host_handle: str`. A process-local map
  `{host_handle: (SkillLibrary, SubagentLibrary, ProfileLike)}` holds a
  **strong** reference from submit until the job reaches a terminal state,
  then drops it. A recovered host job whose handle is absent (process
  restarted) fails with `"host sources unavailable after restart"`; it never
  falls back to `ZiroDefaults`.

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

| Mode | Prompt | Skill tools |
|---|---|---|
| `legacy` (default) | today's `BASE_SYSTEM` byte for byte, no skills block | today's: registered under `rag`, core-bound only if the profile's tool policy lists them |
| `catalog` | skills block + catalog wording | core-bound `load_skill`, `load_skill_ref` |
| `search` | one line + search wording | core-bound `search_skills`, `load_skill`, `load_skill_ref` |
| `auto` | `catalog` when the catalog has ≤ `skill_catalog_limits[0]` skills and renders to ≤ `[1]` chars, else `search` | as resolved |

In any non-legacy mode an empty library resolves to **none**: no skills block,
no skill tools, and the "Skills first" text omitted. `none` is derived, not a
value the host passes. `auto` is re-evaluated when `version()` changes.

The CLI stays on `legacy`. Moving it to `auto` is a separate later change with
its own reviewed golden prompt diff.

### 4.2 Tools

- `load_skill(skill_id)` (new): full `SKILL.md` plus the reference list that
  `search_skills` appends today.
- `search_skills`, `load_skill_ref`: unchanged contracts, backed by the bound
  library. In non-legacy modes they are core-bound, which also closes today's
  gap where `create_agent` agents reach skill tools only through `load_tools`
  (`graph/graph.py:369-376`).

### 4.3 Prompt assembly and cache stability

`BASE_SYSTEM` (`graph/nodes.py`) formats per-turn content in place:
`{project_instructions}` (line 90) and `{memories}` (line 93). Changes, all
no-ops under `legacy`:

- New `{skills_block}` placeholder placed **before** `{project_instructions}`,
  so it sits in the stable prefix ahead of per-turn churn. Under `legacy` and
  `none` it renders as the empty string and the template is arranged so the
  output is byte-identical to today (checked by the golden test).
- The core-tools bullets (lines 71-74) and the "Skills first" paragraph
  (line 83) become mode-aware: `legacy` keeps today's text, `catalog`
  mentions `load_skill` and not `search_skills`, `search` mentions both,
  `none` drops skill tools and the paragraph.
- The rendered block is cached on `(library.version(), active_plugin_ids)`,
  so it is stable for a given library version and thread plugin state; a
  plugin toggle or a source change costs one prefix-cache miss.
- `base_system_tokens` (`graph/graph.py:105-128`) adds the block's token
  estimate so compaction triggers stay accurate.

### 4.4 Scoping and plugin toggles

A scoped child sees only its filtered view in catalog and search. Per-thread
disabled plugin skills are dropped at prompt build and from tool results
(today's `_filter_plugin_skills` semantics), applying only to `origin ==
"plugin"` entries.

### 4.5 Subagent menu and live refresh

The spawn tool's menu is rendered when the tool is built
(`subagents/tool.py:96`) and stays frozen for that graph, keeping the tool
schema stable. Definitions added later are spawnable by name (resolved live
through `ctx.subagents.profile(id)`); the menu picks them up on the next graph
build. Skills refresh fully live per 3.3.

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
  where the parent's profile, mode and thread grants are known. Not in
  `SubagentLibrary`, which has no parent context.
- **Rule:** for each tool the child would bind, compute the parent's effective
  F06 verdict under its current mode overlay and `state["tool_permissions"]`
  grants. If the verdict is `ask` or `deny`, the tool is removed from the
  child's view. The spawn result reports removed tools
  (`"tools withheld by parent ceiling: ..."`) and the event is logged.
- **Dynamic:** evaluated per spawn, so a parent in `auto` mode (which lifts
  `ask`) can grant more than the same parent in default mode.
- **Scope:** every source, `ZiroDefaults` included. CLI behaviour changes only
  where config already violated the invariant.
- **Not configurable.** `SpawnPolicy.inherit_permissions`
  (`subagents/models.py:65`, read nowhere today) does not disable it; the
  field is documented as a no-op and left for a later cleanup.
- The child's graph cache key (3.1) includes the ceiling-filtered rights
  fingerprint, so differently-gated spawns never share a compiled child.

### 5.4 Trust provenance

- **Host sources are trusted by provenance**: whoever can write a host
  directory, mapping or store namespace defines skills and subagents. The
  ceiling (5.3) is the containment for subagents from any source.
- **`DirectorySource` re-applies the project trust gate** when its root
  resolves inside an untrusted project `.ziro` (`_untrusted_project_ziro`,
  `core/agent_profiles.py:120-131`), so a host pointing at an untrusted
  checkout gets today's gating.
- Today's gate drops dangerous config files (`core/trust.py:33`) but never
  covered subagent frontmatter tool surfaces (`core/agent_profiles.py:315-329`);
  the ceiling now covers that gap for all sources.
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
  disjoint sources (graph cache key).
- Ceiling: HITL parent plus shell child withheld at spawn for host source and
  for `ZiroDefaults`; `auto`-mode parent allows it; withheld tools reported.
- Modes: `auto` thresholds, `none` on empty library, catalog byte-stable for a
  fixed `(version, plugins)`, re-resolution on growth.
- Golden back-compat: master vs branch system prompt and core tool names, for
  the CLI default profile and bare `create_agent()`; must be identical.
- Queue: host job runs via handle; recovered host job fails explicitly; CLI
  job recovered after restart still runs.
- Back-compat wrappers: `skills_index(roots=)`, `list_skills(skills_dir)`,
  `all_subagent_profiles()` return today's types and contents.

Integration: `create_agent(sources=[StoreSource(InMemoryStore(), ns)],
skill_discovery="auto")`; write a skill after build; the next turn's catalog
includes it (fake LLM, no network).

Existing suites (`/skills`, `/reload-skills`, subagent scoping, plugin skill
gating) stay green unchanged.

## 7. Rollout

Each step is a separate commit with the suite and `mypy .` green.

1. `ziro.sources`, libraries, `AgentDefinition`/`parse_agent_md_text`;
   `ZiroDefaults` as the only user; globals re-implemented per 2.4. Golden
   test added and passing.
2. Skill tools and orchestrator call sites moved (3.1), graph cache key.
3. Permission ceiling at spawn (5.3).
4. `create_agent`/`AgentSpec` arguments, discovery modes, `load_skill`,
   `{skills_block}` placeholder, mode-aware prompt text.
5. Queue split paths (3.2).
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
| M5 trust gate | `DirectorySource` re-applies it; provenance documented (5.4) |
| M6 layout vs shorthand | `DirectorySource(layout=)` (2.1) |
| m1-m12, nits | fixed inline (2.1, 2.2, 2.4, 3.1, 3.3, 4.1-4.5, 5.1, non-goals) |
