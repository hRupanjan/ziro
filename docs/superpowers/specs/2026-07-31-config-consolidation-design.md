# Config consolidation: one settings.yaml + top-level resource tier

Design + phased plan. Locked with the user 2026-07-31. Supersedes the
per-file config layout for agents and introduces an app/instance resource tier.

## Status (2026-08-01)

Phases 0-4 **shipped** on `feature/consolidated-settings` (TDD, each phase a
commit, suite green + mypy clean throughout):

- **Phase 0** - `AgentProfile._load_settings`/`._section`, `trust.DANGEROUS_SECTIONS`,
  `core/resources.py` (`ResourcesConfig` + `load_resources_config`).
- **Phase 1** - every loader takes `data=`; `AgentProfile._cfg` dual-read (section
  wins, legacy file fallback); `meta:` from settings drives profile fields.
- **Phase 2a** - subagent fan-out + job pool read `resources.*` (instance wins,
  per-agent fallback) via `subagent_caps`/`job_setting`.
- **Phase 2b** - fs security floor (`SENSITIVE_DENY_DEFAULTS` +
  `effective_fs_deny_paths`, non-removable); scratch + bg-shell GC lift.
- **Phase 3** - `core/settings_io.py` (`write_section`, `fold_agent_dir`) +
  `ziro migrate-config`.
- **Phase 4** - shared MCP catalog (`tools/mcp_catalog.py`,
  `resolve_agent_mcp`), per-agent `mcp` demoted to a selector.
- **Bundled conversion** - `_section` upgraded to **per-layer** dual-read (each
  layer contributes its settings.yaml section OR its split file, deep-merged
  project > user > bundled); all 9 bundled agents folded to a single
  `settings.yaml` (they now lead by example). Consequence: a partial split-file
  override now deep-merges instead of replacing wholesale - security-safer (a
  project cannot drop a guardrail by omission) and fixes a latent
  `capability add` reset. `read_policy_value` reads via `_section` so a capability
  reports the effective value. `ShellConfig.max_background` still per-agent.

**Deferred (intentional, non-urgent under dual-read):**

- **Live-writer rewire** onto `write_section` (capabilities manager, flavour_apply,
  init, manage_agents). Their split-file writes still work via dual-read and
  `migrate-config` folds them; this is cleanup, not correctness.
- **retry -> defaults.llm** relocation (lowest value; env + per-agent `meta.retry`
  already work).
- **Phase 5 (drop legacy readers)** stays next-release, so the dual-read safety
  net remains through the transition window.
- **Connection-pool reuse across mid-thread agent switch** (the MCP stretch) - the
  definition-sharing win shipped; session reuse is a later optimization.
- **`ShellConfig.max_background`** (concurrent bg-shell cap) left per-agent; a
  candidate for `resources.background_shells` later.

## Problem

Today an agent is configured by up to **22 independent YAML files** under
`ziro/agents/<id>/` (`meta.yaml`, `tool_policy.yaml`, `permissions.yaml`,
`shell_policy.yaml`, `subagent_policy.yaml`, ...). Each is resolved one at a
time by the single helper `AgentProfile._resolve(filename)`
(`ziro/core/agent_profiles.py:136`) and parsed by a matching `load_*` in
`ziro/core/config.py`. Two problems:

1. **File-per-concern multiplies surfaces that must agree.** Adding an agent
   means juggling a dozen files; "which knob lives where" is folklore.
2. **Resource/concurrency knobs are owned at the wrong tier.** Subagent fan-out
   (`SpawnPolicy.max_parallel` / `max_background`) and the job pool
   (`QueueConfig.workers` / `max_depth` / `inflight_max_depth`) bound **host
   resources**, not persona behaviour, yet they live per-agent. A ziro thread can
   switch agents mid-conversation, so whichever policy fans out first pins the
   semaphore (`_thread_sem`, `orchestrator.py:553`), and `SpawnPolicy` needs a
   `_clamp_parallel` validator (`subagents/models.py:79`) purely because two
   related knobs sit in files that can disagree. "Which value wins" is
   unanswerable by construction.

## Goals

- One `settings.yaml` per agent, sections optional. Section presence carries the
  same meaning file presence does today (opt-in for the default-OFF subsystems,
  override-of-default for the rest).
- A **top-level (app/instance) tier** owning host-resource knobs, so parallel
  jobs and parallel subagents are set once per workspace, not per persona.
- Hierarchical layered scopes: **project overrides user**, per key; but sensitive
  global properties (host caps, the trust-gated sections) cannot be raised or
  injected by a project layer.
- Zero behaviour change for existing installs during the transition (dual-read).

## Non-goals

- No graph-topology or `AgentState` change (config plumbing only).
- Not folding `registry.yaml`, `users.json`, `threads.json`, `custom_providers.json`,
  `marketplaces.json` into settings.yaml (they are registries/state, out of scope;
  `registry.yaml`'s `default:` is a candidate for a later `defaults:` block).
- MCP server *definitions* ARE in scope: they lift to a shared catalog (see
  "Shared MCP server catalog"). MCP OAuth token cache (`~/.ziro/mcp_oauth`) stays
  per-user state, unchanged.

## Decisions (locked)

| Fork | Decision |
|---|---|
| Migration | **Dual-read transition.** `settings.yaml` section wins; fall back to the legacy `<file>.yaml` when a section is absent. Convert bundled agents now; ship `ziro migrate-config`; keep legacy readers one release, then drop. Existing `~/.ziro/agents/<id>/*.yaml` keep working untouched. |
| Top-level home | **Layer-root `settings.yaml`.** One file schema at two scopes: `<layer>/settings.yaml` carries `resources:` (+ optional `defaults:`); `<layer>/agents/<id>/settings.yaml` carries the per-agent sections. Same name, resolved by scope. |
| Which knobs lift | **Fan-out + job pool** (`max_parallel`/`max_background` + `QueueConfig` pool), **plus** scratch GC, durable bg-shell GC, LLM retry, and the fs/shell security floor. All deleted from their per-agent models so no per-agent copy survives to conflict. See "Beyond fan-out + job pool". |
| Layer merge | **Hierarchical per-key: project over user over bundled**, deep-merged per section. Sensitive globals shielded (see Security). Two shapes: resource ceilings (lower-only) + security floor (extend-only). |

## Section schema (per-agent settings.yaml)

Each section key is the old file stem minus `_policy`. Body is byte-identical to
today's file body, so the existing model constructor consumes it unchanged.

```yaml
# ziro/agents/<id>/settings.yaml
meta:            {name, description, enabled, model, provider, reasoning_effort, retry: {...}}
persona:         {system_prompt, soul_prompt, ...}     # was agent_config.yaml
tools:           {core_tools, search_k, max_active, denylist, ...}  # tool_policy.yaml
mcp:             {enable: [github, "team-*"], deny: [...], servers: {...}}  # SELECTOR over the shared catalog (+ optional inline private servers); was full mcp_servers.yaml
guardrails:      {...}                                  # guardrails_policy.yaml
compaction:      {...}
attachments:     {...}
hooks:           {hooks: [...]}
permissions:     {...}
modes:           {...}
handoff:         {...}
memory:          {...}
subagents:       {enabled, allowed_children, denylist, max_depth, max_spawns_per_thread, notify_on_completion, auto_reinvoke, model_defaults}  # max_parallel/max_background REMOVED -> resources
webfetch:        {...}
websearch:       {...}
clarify:         {...}
agents_md:       {...}
fs:              {...}
plugins:         {...}                                  # plugin_config.yaml
shell:           {...}                                  # shell_policy.yaml
voice:           {...}
queue:           {enabled, result_ttl_days, ...}        # workers/max_depth/inflight REMOVED -> resources
```

Absent section -> the loader default-constructs its model, exactly as a missing
file does today. So the five default-OFF subsystems (shell, voice, queue-worker,
modes, plugins) stay off unless their section is present; the rest keep their
default-ON models.

## Top-level schema (layer-root settings.yaml)

```yaml
# <layer>/settings.yaml   (~/.ziro/settings.yaml, <project>/.ziro/settings.yaml, bundled)
resources:
  subagents:
    max_parallel: 3        # fan-out semaphore
    max_background: 4       # concurrent detached children
  jobs:                     # was QueueConfig
    workers: 2
    max_depth: 32
    inflight_max_depth: 16
    job_recursion_limit: 50
    result_ttl_days: 7
  scratch:                  # was fs_policy scratch GC (host disk, workspace-scoped)
    ttl_days: 7
    clear_on_resume: false
    max_scratch_bytes: 268435456
  background_shells:        # was shell_policy durable-bg GC (host lifecycle)
    ttl_hours: 24
    persist_default: false  # default for persist_background
mcp:                        # SHARED server catalog (definitions + tokens, one place)
  servers:
    github:   {transport: stdio, command: ..., env: {GITHUB_PAT: ${GITHUB_PAT}}}
    searxng:  {transport: streamable_http, url: ...}
security:                   # instance-wide FLOOR: agents extend, never shrink
  fs_deny_paths: [ ... ]    # shipped control-plane/secret denials, non-removable
  shell_deny: [ ... ]       # added to ShellGate DEFAULT_DENY (already extend-only)
defaults:                   # optional
  # default_agent: default          # candidate: fold registry.yaml
  # provider: openrouter            # was ZIRO_LLM_PROVIDER
  # reasoning_effort: medium        # was ZIRO_REASONING_EFFORT
  llm:
    max_retries: 2                  # was meta.retry / ZIRO_MAX_RETRIES
    retry_base_delay: 1.0           # was ZIRO_RETRY_BASE_DELAY
```

New model `ResourcesConfig` (`ziro/core/resources.py`), loaded by
`load_resources_config()`. The old `SpawnPolicy._clamp_parallel` (max_parallel <=
max_background) moves here as a `ResourcesConfig` validator, since both knobs now
live in one place: the clamp stops being a cross-file band-aid and becomes a
real single-source invariant.

### Two shapes of top-level knob: ceilings and floors

`resources:` are **ceilings** (caps a project may lower but not raise, clamped to
the user layer, see Security). `security:` is the symmetric **floor** (minimums
an agent may extend but never shrink). The floor pattern is already proven for
shell: `ShellConfig.effective_deny` returns `[*DEFAULT_DENY, *self.deny]`
(`tools/shell_models.py:140`), so shipped shell denials are non-removable today.
`fs.deny_paths` (`fs/models.py:29`) is the gap: it is a plain list default an
agent's `fs` section can **replace and shrink**. Lifting the shipped deny_paths
to `security.fs_deny_paths` and merging as `[*floor, *agent_extra]` closes that
hole, mirroring `effective_deny`. This is the exact dual of the resource ceiling:
project/agent may tighten, never loosen.

### Beyond fan-out + job pool: the other lifted knobs

Same rationale as the locked lift (host-resource or sensitive-global, not
persona), agreed 2026-07-31:

- **Scratchpad GC** (`fs_policy`: `ttl_days`, `clear_on_resume`,
  `max_scratch_bytes`, `fs/models.py:67-69`) -> `resources.scratch`. The scratch
  dir is workspace-scoped; per-agent GC is meaningless. `scratch_enabled` stays
  per-agent (a persona may forgo scratch); only the GC/quota knobs lift.
- **Durable bg-shell GC** (`shell_policy`: `bg_shell_ttl_hours`,
  `persist_background`, `shell_models.py:86-87`) -> `resources.background_shells`.
  A background PID is host-local; its TTL and persist default are lifecycle, not
  persona. Whether an agent MAY background at all stays per-agent (`shell`
  section `background: auto|always|never`).
- **LLM retry/backoff** (`RetryConfig.base_delay`/`max_delay`/max_retries,
  `core/retry.py:28`; today `meta.retry` + `ZIRO_MAX_RETRIES`/
  `ZIRO_RETRY_BASE_DELAY` env) -> `defaults.llm`. Transport infra; a per-agent
  override is noise. Env vars stay as the outermost override for back-compat.
- **Default provider / model / reasoning_effort** -> `defaults:`, subsuming the
  `ZIRO_*` env forms cleanly (env still wins as the outermost layer).

### Shared MCP server catalog

Server *definitions* + tokens are a workspace/instance resource, not persona.
Today every agent carries its own full `mcp_servers.yaml` (`load_mcp_config`,
`config.py:141`), so the same server is redefined per agent, its `${VAR}` tokens
duplicated, and there is no workspace/project home to add a server all agents
share. Plugin MCP servers, by contrast, already merge in globally
(`merge_plugin_mcp_servers`, `plugins/discovery.py:350`, folded at
`runner.py:512`, native-wins-clash, stdio trust-gated). Native definitions are
the odd tier out. Fix: lift them to a shared catalog.

- **Catalog** = the `mcp.servers` map in the **layer-root** `settings.yaml`,
  merged across layers project > user > bundled (a `${VAR}` token defined once).
  `mcp` is already a `DANGEROUS_SECTION`, so a project-layer catalog entry that
  spawns a subprocess (stdio/process-spawn) stays inert until the project is
  trusted, matching today's plugin-stdio gate. Bundled + plugin-contributed
  servers feed the same catalog.
- **Per-agent `mcp` section becomes a selector**, not definitions: `enable`/
  `deny` globs over catalog ids, plus optional inline private `servers` for the
  rare agent-owned server (back-compat with today's inline form). Effective set
  for an agent = `(catalog matched by enable, minus deny) + inline + enabled
  plugin servers`. Catalog/native still wins a plugin id clash (unchanged rule).
  Default mirrors today: an agent with no `enable` connects nothing (no surprise
  fan-out of every catalog server); `enable: ["*"]` opts into all.
- **Resolution seam is small.** `merge_plugin_mcp_servers` already assembles the
  final `{servers:{}}` handed to `McpManager`. Add a `resolve_agent_mcp(profile,
  catalog)` that expands the selector against the catalog before the plugin
  merge; the manager and `sync_servers` are untouched.
- **Stretch (same phase if cheap, else follow-up): session-scoped connection
  reuse.** `McpManager` keeps one persistent session per server but is built per
  runner with a per-agent config; an agent switch mid-thread rebuilds it. A
  catalog keyed by server id lets one subprocess/session be reused across an
  agent switch instead of respawned. The definition-sharing win lands first;
  connection-pool reuse is the deeper, optional follow-up.

### Parked (future, not this plan)

- **Always-on safety hooks** (`egress_guard`, `shell_loop_guard`,
  `verification_loop_guard`) as an instance security floor. Fits the floor model
  but hooks are trust-dangerous and the fold is complex; defer to couple with the
  hooks/trust work.

## Resolution mechanics

The win is that **all 22 models and `load_*` functions keep their signatures**.
Only the data source changes.

1. **New layered parse.** `AgentProfile._load_settings()` reads
   `agents/<id>/settings.yaml` from each layer in
   `resolve_config_layers()` order (`[project/.ziro, ~/.ziro, PACKAGE_ROOT]`,
   `paths.py:200`), parses once, caches on the profile.
2. **New section resolver.** `AgentProfile._section(name) -> dict | None`
   deep-merges that section across layers, project-over-user-over-bundled,
   applying the trust gate (below). Returns `None` if no layer defines it.
3. **Dual-read shim.** A thin wrapper each loader calls:
   ```python
   def _section_or_file(self, section: str, legacy_filename: str) -> dict | None:
       data = self._section(section)                 # settings.yaml wins
       if data is not None:
           return data
       path = self._resolve(legacy_filename)         # existing per-file walk
       return _read_yaml(path) if path.exists() else None
   ```
   Each of the 22 `load_*` swaps its `_read_yaml(self._resolve(fname))` line for
   `self._section_or_file("<section>", "<fname>")`, then constructs its model as
   before (`None` -> default construct). ~22 one-line edits + one helper.
4. **`meta` stays special.** It already merges key-wise across layers
   (`_build_layered_profile`, `agent_profiles.py:416`); the `meta:` section
   reuses that exact merge rather than the generic section deep-merge.

### Collision gotcha

`_resolve(filename)` today falls back to `<layer>/<filename>` (layer root) after
`agents/<id>/<filename>`. For `settings.yaml` that root fallback would grab the
**app** file as if it were the agent file. So the section reader must NOT reuse
that generic root fallback: read agent settings only from
`agents/<id>/settings.yaml`, app settings only from `<layer>/settings.yaml`.
Keep the two paths disjoint.

## Security / trust posture

Extends the existing gate, not a new mechanism. Today
`DANGEROUS_PROJECT_FILES = {permissions.yaml, mcp_servers.yaml, hooks.yaml,
plugin_config.yaml}` (`core/trust.py:33`) are dropped from an **untrusted**
project layer (`_resolve`, `agent_profiles.py:136`).

In the consolidated world that becomes `DANGEROUS_SECTIONS = {permissions, mcp,
hooks, plugins}`. `_section()` skips those keys from an untrusted project
`settings.yaml` while still merging the safe sections. A config edit already
drifts the content-hash and auto-revokes trust; unchanged.

Sensitive **global** properties (the user's Q4 requirement) get two protections:

- `resources:` is treated as a dangerous section for the project layer: an
  untrusted project cannot inject or raise host caps.
- Even from a **trusted** project layer, `resources:` values are **clamped to the
  user/instance ceiling**: a project may lower parallelism, never raise it above
  what `~/.ziro/settings.yaml` allows. The user layer is the ceiling; bundled is
  the floor default. This is the "project cannot modify sensitive global
  properties" invariant made concrete for resources.

## Write-side (config mutation must target settings.yaml too)

Read-side is the bulk, but several surfaces WRITE config and must learn the new
home. Each needs to write a `settings.yaml` section instead of a standalone file:

- `app/capabilities/manager.py` `_apply_policy` / `_policy_path` (F21 flips
  shell/voice/guardrails/fs_write/webfetch policy YAML).
- `ziro/core/flavour_apply.py` `apply_flavour` overrides.
- `app/cli/init.py` scaffolding (`ziro init` seeds the default agent).
- `app/cli/manage_agents.py` add/set-model/enable/disable (meta.yaml writes).

Shared writer helper `write_section(layer_root, agent_id, section, data)` so all
four route through one place; it targets the writable layer (project `.ziro` if
present, else `~/.ziro`), preserving comments via the ruamel round-trip already
used in `manager.py`.

## Phased plan

**Phase 0 - reader + models (no rewire).** `_load_settings()`, `_section()`,
`DANGEROUS_SECTIONS`, `ResourcesConfig` + `load_resources_config()`. Unit-test
the reader in isolation (layer merge, trust drop, section-absent -> None). No
loader touched yet, so suite stays green.

**Phase 1 - rewire the 22 loaders (dual-read) + convert bundled.** Swap each
`load_*` to `_section_or_file`. Fold every bundled `agents/<id>/*.yaml` into
`agents/<id>/settings.yaml`; delete the bundled split files (bundled is trusted,
we own it). Legacy readers stay for user dirs. Equivalence test: a settings.yaml
agent resolves byte-identically to the old split agent for all 22 sections.

**Phase 2 - lift resources + floor.** Delete `max_parallel`/`max_background`
from `SpawnPolicy` and `workers`/`max_depth`/`inflight_max_depth`/
`job_recursion_limit`/`result_ttl_days` from `QueueConfig`. Repoint consumers to
`ResourcesConfig`: `orchestrator.py` `_thread_sem`/`run_subagents`/
`count_background_subagents` (`:553,:439,:672`), `subagents/tool.py` caps
(`:123,:247`), the queue `WorkerPool`. Move `_clamp_parallel` onto
`ResourcesConfig`. Add the ceiling clamp + trust gate for the project
`resources:` block. This structurally dissolves the `_thread_sem` "which policy
wins" ambiguity: there is now exactly one source.

Same phase, the additional lifts (agreed 2026-07-31): move scratch GC
(`fs/models.py:67-69`) and durable bg-shell GC (`shell_models.py:86-87`) into
`resources.scratch` / `resources.background_shells`, repointing
`fs/scratch.py` `gc_sweep` + the bg-shell store GC and `shell.py:803`
`persist` resolution; keep `scratch_enabled` and per-agent `background` mode
where they are. Move retry knobs to `defaults.llm`, env still outermost.
Introduce the `security:` floor: lift the shipped `FsConfig.deny_paths` list to
`security.fs_deny_paths` and make `FsConfig` merge `[*floor, *agent_extra]`
(mirroring `ShellConfig.effective_deny`, which already floors shell); optionally
seed `security.shell_deny` folded into `effective_deny`. Floor is trust-gated
(dangerous section) and cannot be shrunk by any layer.

**Phase 3 - write-side + `ziro migrate-config`.** Shared `write_section`; rewire
the four writers. `ziro migrate-config [--path <dir>] [--dry-run]` folds a
folder's split files into `settings.yaml`, idempotent, backs up originals.
Update `AGENTS.md` (Multi-agent + flavours section) and CONTRIBUTING.

**Phase 4 - shared MCP catalog.** Add `mcp.servers` to the layer-root
`ResourcesConfig`/settings loader (or a sibling `load_mcp_catalog()`), merged
project > user > bundled with the `mcp` trust gate. Demote the per-agent `mcp`
section to a selector; add `resolve_agent_mcp(profile, catalog)` that expands
`enable`/`deny` against the catalog + inline before the existing
`merge_plugin_mcp_servers` call (`runner.py:512,820`). Manager/`sync_servers`
untouched. Convert bundled agents' inline servers into the bundled catalog +
`enable` lists. Stretch: session-scoped connection reuse keyed by server id.

**Phase 5 - drop legacy (next release).** Remove the `_section_or_file` file
fallback and the per-file `_resolve` reads once the transition window closes.
Auto-run `migrate-config` on any user dir still holding split files, once.

## Risks

- **Blast radius on read path is small** (one chokepoint) but the **write path is
  scattered** across capabilities/flavours/init/manage_agents; Phase 3 is the
  fiddly one. Mitigate with the single `write_section` seam.
- **Ceiling clamp UX**: a project asking for more parallelism than the instance
  allows should get a visible, non-fatal notice, not silent truncation (mirror
  the `_clamp_parallel` warning).
- **meta merge divergence**: keep meta on its existing key-wise merge; do not
  route it through the generic section deep-merge or first-run trust behaviour
  could shift.
- **Snapshot/equivalence coverage** must assert all 22 sections, including the
  three loaders that ship no bundled file today (`clarify`, `handoff`,
  `agents_md`).
