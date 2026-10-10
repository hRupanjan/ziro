# Embeddable sources for skills and subagents: design

Status: approved in conversation 2026-10-10 (sections 1-4), pending written-spec review.
Branch: `spec/embeddable-sources` (spec); implementation branch TBD by the plan.

## 1. Goal

Make `ziro-core` usable as a central chat engine that any host application
embeds, with the host deciding which skills and subagents each agent sees.
Today both are discovered from process-wide state (cwd walk-up, `ZIRO_HOME`,
`ZIRO_WORKSPACE`, the global plugin registry, a module-level skills index), and
`create_agent` has no way to pass them in.

### Requirements (from the brainstorm)

1. **Per-agent.** Many agents with different skill and subagent sets run side
   by side in one process without sharing or thrashing state.
2. **Remote sources.** Skills and subagents can come from disk, from memory,
   or from a LangGraph `BaseStore` (DB-backed), not only from directories.
3. **Hybrid discovery.** Small skill libraries are listed in the system prompt
   (deepagents style); large ones fall back to search. The host can force
   either.
4. **Explicit set.** When the host passes sources, that is the full set.
   Ambient layers (bundled, `~/.ziro`, project `.ziro`, plugins) are included
   only on purpose via `ZiroDefaults()`.
5. **Live refresh.** A source change (disk edit, DB write) is picked up lazily
   on the next use, without rebuilding the agent.
6. **Same mechanism for subagents.** One source can supply both skills and
   subagent definitions (a "bundle", the same shape plugins already ship).
7. **No CLI change.** Omitting the new arguments reproduces today's behaviour
   exactly; `ziro-cli` keeps working untouched.

### Success criteria

1. Two agents built in one process with disjoint `skills=` dirs each see only
   their own skills in catalog and search, and neither rebuilds the other's
   index.
2. An agent built with `sources=[StoreSource(store, ns)]` lists a skill and a
   subagent written to the store, and sees a skill added to the store after
   build on its next turn.
3. An agent built with no new arguments has a byte-identical system prompt and
   tool set to today's for the same profile.
4. A subagent defined in a host source that asks for `run_shell` cannot be
   spawned by a HITL-gated parent.
5. `mypy .` stays green; no new `Any`.

### Non-goals

- A pluggable filesystem backend for `read_file`/`write_file` (deepagents
  approach B). Sources serve skills and subagent definitions only.
- Executing skill scripts. Sources are text; running anything stays the shell
  tool's job.
- Persisting host sources across process restarts. Hosts re-supply them.
- Remote MCP server definitions or hooks via sources (possible later, out of
  scope here).

## 2. Components and public API

### 2.1 `ziro.sources` (new package)

```python
class Source(Protocol):
    id: str                                    # used in diagnostics and catalog provenance
    def files(self, prefix: str) -> list[str]  # relative posix paths under prefix
    def read(self, path: str) -> str
    def version(self) -> str                   # cheap fingerprint; a change triggers rebuild
```

Implementations:

| Class | Backing | `version()` |
|---|---|---|
| `DirectorySource(path)` | a directory on disk | mtime/size fingerprint (reuses `skills_fingerprint`) |
| `MappingSource(files: Mapping[str, str])` | in-memory dict of path to text | hash of contents |
| `StoreSource(store, namespace)` | LangGraph `BaseStore`, key = relative path, value via `create_file_data`-compatible shape | max `updated_at` plus key count |
| `ZiroDefaults(plugins: bool = True)` | today's ambient chain: project `.ziro` > `~/.ziro` > enabled plugins > bundled | combined fingerprint of those roots |

Layout inside any source (bundle shape, same as plugins):

```
skills/<id>/SKILL.md          # plus references/, scripts/, sibling files
agents/<id>.agent.md
```

### 2.2 Typed libraries

One of each per agent instance; no module-level state.

- `SkillLibrary(sources: Sequence[Source])`
  - `catalog() -> list[SkillMeta]` (id, name, description, source id)
  - `search(query, k) -> list[Document]` (BM25, built lazily)
  - `read(skill_id, rel_path) -> str`
  - `scoped(ids) -> SkillLibrary` (filtered view, shares the parent cache)
  - `version() -> str`, `diagnostics() -> list[Diagnostic]`
- `SubagentLibrary(sources: Sequence[Source], specs: Sequence[AgentSpec])`
  - `catalog() -> list[AgentMeta]`
  - `profile(agent_id) -> AgentProfile`
  - `diagnostics() -> list[Diagnostic]`
  - code-defined `specs` win over file definitions with the same id.

Duplicate ids: the first source in order wins; the catalog records the
winning source id. Each library holds its own lock and cache keyed by the
combined `version()` of its sources.

### 2.3 `create_agent` additions

```python
create_agent(
    sources=[DirectorySource("./bundle"), ZiroDefaults()],  # feeds both libraries
    skills=["./more-skills"],          # shorthand: skills-only sources rooted at the dir itself
    agents=[AgentSpec(...), "./agents"],  # shorthand: specs and/or agent-only dirs
    subagents=SpawnPolicy(...),        # unchanged: policy / allowlist
    skill_discovery="auto",            # "auto" | "catalog" | "search"
)
```

- `str`/`Path` entries in `skills=` become a `DirectorySource` whose root *is*
  the skills dir (no `skills/` prefix); same for `agents=` dirs.
- Order: `sources` first, then `skills`/`agents` shorthands, in the order given.
- Default: when `sources`, `skills` and `agents` are all `None`, the agent gets
  `[ZiroDefaults()]`, which is today's behaviour.
- `create_agent(spec=...)`: `AgentSpec` gains the same three fields plus
  `skill_discovery`, keeping the spec-or-kwargs exclusivity rule.

### 2.4 Back-compat of existing globals

`skills_index()`, `reindex_skills()`, `skill_roots()`, `list_skills()`,
`all_subagent_profiles()`, `get_subagent_profile()` keep their signatures and
become thin wrappers over one process-wide `ZiroDefaults` library pair.
`/skills`, `/reload-skills`, plugin hot-load keep working unchanged.

## 3. Data flow

The profile is the carrier. Both build paths already pass one to
`build_graph(profile=...)` and `register_subagent_tools(registry, ctx, profile)`:
`create_agent` builds a `SpecProfile`, the CLI an `AgentProfile`. Both gain
`skill_library` and `subagent_library`. `SpecProfile` builds them from the new
arguments; `AgentProfile` defaults to the shared `ZiroDefaults` pair.

```
create_agent(sources, skills, agents)
  └─ SpecProfile{skill_library, subagent_library}
       ├─ build_local_registry(profile) ─ make_skill_tools(profile.skill_library)  # closure, no global
       ├─ build_graph(profile) ─ agent node ─ system prompt (skills block, section 4)
       └─ SpawnContext{..., subagents=profile.subagent_library, skills=profile.skill_library}
            └─ orchestrator: ctx.subagents.profile(id)
                 └─ child profile:
                      skill_library = child spec's own sources, if it declared any
                                      else parent library .scoped(child.skills)
                      subagent_library = parent's (max_depth still gates grandchildren)
```

### 3.1 Call sites that move off globals

| Today | After |
|---|---|
| `rag/retriever.py` `make_rag_tools()` skill tools use `skills_index()`, `_resolve_skill_root` | `make_skill_tools(library)`; `search_rag` stays in `make_rag_tools()` |
| `subagents/orchestrator.py:174, 201, 336, 361` `get_subagent_profile` / `list_subagent_profiles` | `ctx.subagents.profile(id)` / `.catalog()` |
| `subagents/tool.py:46` lists children for the tool description | `ctx.subagents.catalog()` |
| `configurable.scoped_skills` read in tools | kept as the child filter marker; filtering done by `library.scoped(ids)` |

### 3.2 Background queue

`queue/worker.py:194` rebuilds a registry from the global profile. Host
sources live only in memory, so each built agent registers its library pair
in a process-local map `{agent_handle: (SkillLibrary, SubagentLibrary)}` (weak
references, removed when the agent is garbage collected), and a queued job
carries the handle. A missing handle (process restart, agent collected) fails
the job with an explicit error; it never falls back to `ZiroDefaults`
silently.

### 3.3 Concurrency

Each library has its own lock and cache, so concurrent agents never evict each
other. The `ZiroDefaults` pair is shared across agents that use it, as the
single index is today.

## 4. Prompt and tools

### 4.1 Mode selection (`skill_discovery`)

| Mode | When | Prompt | Tools bound (core) |
|---|---|---|---|
| `catalog` | `auto` with ≤ 30 skills **and** rendered catalog ≤ 6000 chars (both configurable), or forced | `## Skills` block: `- <id>: <description>`, sorted by id, descriptions cut to 200 chars | `load_skill`, `load_skill_ref` |
| `search` | over either limit, or forced | one line: "N skills available; call search_skills before producing any artifact" | `search_skills`, `load_skill`, `load_skill_ref` |
| none | library empty | no skills block | no skill tools |

Mode is re-evaluated when the library `version()` changes.

### 4.2 Tools

- `load_skill(skill_id)` (new): full `SKILL.md` plus the reference list that
  `search_skills` appends today.
- `search_skills(query)`, `load_skill_ref(skill_name, filename)`: unchanged
  contracts, now backed by the bound library.
- Skill tools are always core-bound when the library is non-empty. This closes
  today's gap where `create_agent` agents reach `search_skills` only through
  `load_tools`.

### 4.3 Prompt-cache stability

The skills block sits after the static system prompt and before per-turn
dynamic sections (memory, plan, modes). It is rendered only from the sorted
catalog, so it is byte-identical until a source's `version()` changes: live
refresh costs one cache miss per real change.

The "Skills first" paragraph in `graph/nodes.py:72-83` gets one variant per
mode (catalog: "if a listed skill matches the task or deliverable, call
load_skill first").

### 4.4 Scoping and plugin toggles

A scoped child sees only its filtered view in both catalog and search.
Per-thread disabled plugin skills (`_filter_plugin_skills`) are dropped from
the catalog at prompt build, so with `ZiroDefaults(plugins=True)` the catalog
is per thread; deterministic for a given thread and toggle set.

### 4.5 Subagent catalog

The spawn tool's description lists children from `ctx.subagents.catalog()`,
sorted and deterministic so the tool schema stays cache-stable.

## 5. Errors, security, trust

### 5.1 Paths

All reads go through `library.read(id, rel)`, which rejects absolute paths,
`..`, backslashes, drive letters and empty segments before any source is
called. Ids must match the existing `_safe_name` pattern. `DirectorySource`
additionally checks the resolved real path stays inside its root (today's
`load_skill_ref` symlink check). The `skills.ref_extensions` allowlist moves
into the library so every source gets it. Caps: 256 KB per file (truncated
with a marker), 500 entries per source (excess skipped with a diagnostic);
both configurable.

### 5.2 Failures

| Case | Behaviour |
|---|---|
| `DirectorySource` path missing at `create_agent` | raise `ValueError` (host bug, fail fast) |
| malformed frontmatter / unparsable `*.agent.md` | skip entry, record in `diagnostics()`; never raise mid-turn |
| source raises at runtime (DB down) | serve last good snapshot, log a warning; with no snapshot, empty plus diagnostic |
| unknown id in `load_skill` / spawn | tool-error string listing the nearest ids |

Logging uses `logging` only; never stdout/stderr (libraries run on the graph
background thread).

### 5.3 Subagent trust

- **Provenance.** Host-passed sources are trusted by provenance. Only
  `ZiroDefaults` keeps the project `.ziro` trust gate (`_untrusted_project_ziro`).
- **Permission ceiling, every source.** A child's tool and permission policy
  must be within the parent's ceiling; a HITL-gated parent can never spawn a
  shell-capable or write-capable child. Checked at `SubagentLibrary.profile()`
  resolution and again at spawn. A trusted source still cannot escalate.
- **Model and provider** in a child definition resolve as one pair, never
  independently.
- **Skill scripts** are text only: never executed or materialized by the
  library. A store-sourced script can only run if the agent itself writes it
  out and runs it, which needs fs-write plus shell permission.

### 5.4 Prompt injection

Skill bodies and descriptions are authored by whoever controls the source,
the same exposure as today. The 200-char catalog cut bounds what lands in the
always-on prompt.

## 6. Testing

Unit (`packages/ziro-core/tests`):

- Each `Source`: `files`, `read`, `version` changes on edit; traversal and
  absolute-path rejection; size and count caps.
- `SkillLibrary`: first-source-wins dedupe, `scoped()` filtering, lazy rebuild
  on version change, last-good snapshot when a source raises, diagnostics for
  bad frontmatter.
- `SubagentLibrary`: spec beats file, permission-ceiling rejection (HITL
  parent plus shell child), model/provider pair resolution.
- Mode selection at the thresholds; catalog rendering byte-stable across
  calls; switch to search when the library grows.
- Isolation: two agents, disjoint `skills=`, one process; assert separate
  catalogs and that building one does not invalidate the other's cache.
- Back-compat: an agent built with no new args yields the same system prompt
  and core tool names as master for the default profile (golden comparison).
- Queue: job with a live handle runs with host sources; with a dropped handle
  fails explicitly.

Integration: `create_agent` with `StoreSource` over `InMemoryStore`; write a
skill after build; the next turn's catalog includes it (fake LLM, no network).

Existing suites (`/skills`, `/reload-skills`, subagent scoping, plugin skill
gating) must stay green unchanged; that is the CLI no-change check.

## 7. Migration and rollout

1. Land `ziro.sources` plus the libraries with `ZiroDefaults` as the only
   user, globals re-implemented on top. No behaviour change; full suite plus
   golden prompt comparison gate this step.
2. Move skill tools and the orchestrator to library-backed call sites.
3. Add `create_agent` / `AgentSpec` arguments, discovery modes, `load_skill`.
4. Queue handle map.
5. Docs: `docs/subagents.md`, the code-first section of the agent config docs,
   and the `configuring-ziro-agents` skill gain an "embedding ziro-core"
   section with `sources=` examples.

Each step is a separate commit with the suite green.

## 8. Open questions

None blocking. Defaults chosen here (30 skills / 6000 chars, 256 KB, 500
entries) are configurable and can be tuned after real use.
