# Open Standards & Plugins — Design

**Date:** 2026-07-10
**Status:** Design approved; implementation plan pending.
**Track:** J — Open Standards & Plugins
**Features:** F30–F38

## 1. Goal

Make Ziro interoperable with the open agent ecosystem so it can **install and run
plugins built for Claude Code (and, later, other harnesses)** from a
marketplace, and consume the common open instruction/skill formats.

**v1 must-have standards:**
- **AGENTS.md** — project-instruction markdown (agents.md; Codex/Cursor).
- **Claude Code plugin schema** — `.claude-plugin/plugin.json` + `marketplace.json`
  + component layout (`commands/`, `agents/`, `skills/`, `hooks/`, `.mcp.json`),
  reused **verbatim** so existing Claude Code marketplaces "just work."
- **Anthropic Agent Skills (SKILL.md)** — the skill format Ziro already partially uses.

**Primary deliverable:** a **full marketplace install flow** — register a
marketplace (git/local), search it, install/update/remove a plugin, with all of
its components (skills, agents, MCP servers, commands, hooks) wired into the
running agent.

**Deferred (not v1):** Codex/other-harness formats; a central hosted Ziro
registry; publishing Ziro's own agents/skills as standard plugins (export
adapter — the model is shaped for it, F38).

## 2. Guiding principle

Ziro **already has a native equivalent of every concept** these standards
describe — slash commands, subagents (`.agent.md`), skills (`SKILL.md`), hooks
(`hooks.yaml`), MCP servers (`mcp_servers.yaml`). The work is an **adapter +
installer layer**, not new capabilities. We **read foreign formats, keep native
runtime** — the same move already used for `.agent.md` ("harness-standard
persona format").

## 3. Architecture — canonical model + adapters both ways

Chosen approach (option **C**): a normalized in-memory `Plugin` model with
adapters in three directions:

1. **Import** (CC → canonical) — parse a plugin's real files into the model.
2. **Surface** (canonical → registries) — feed the running subsystems, trust-gated.
3. **Export** (canonical → CC) — deferred (F38), but the model is shaped for it now.

Rejected alternatives:
- **A — Transpile-on-install** (write derived Ziro-native files): lossy one-way,
  re-transpile every update, native/source drift, and it fights trust.py (derived
  files must be re-policed).
- **B — Runtime adapter, no canonical model**: faithful and cheap now, but no
  forward path to publishing without rework.

C keeps the source authoritative (install = clone, update = `git pull`), makes the
consent manifest a pure *read* of the real files, and unlocks publishing later.

### 3.1 Package & modules

New package **`ziro.plugins`** (in `packages/ziro-core`, core engine capability).
Front-door installer CLI + TUI panel live in `app/` (like the MCP panel).

- `ziro/plugins/models.py` — canonical model:
  - `Plugin(id, name, version, source, description, author, homepage, components,
    trust_hash, scope, enabled)`
  - `PluginComponent(kind, name, path, payload, grants)` —
    `kind ∈ {skill, agent, command, hook, mcp_server}`
  - `PluginSource(kind, locator, ref)` — `kind ∈ {git, local, marketplace}`;
    `ref` = pinned commit/tag
  - `Marketplace(name, source, index)` — parsed from a CC `marketplace.json`
  - `Grant` — typed security fact for the consent manifest: `shell_exec`,
    `process_spawn(cmd)`, `permission_widen(scope)`, `network(host)`. This is what
    the trust gate reads.
- `ziro/plugins/registry.py` — `PluginRegistry`: enumerate installed+enabled
  plugins across scopes, hold the loaded canonical `Plugin` list, expose per-kind
  views.
- `ziro/plugins/adapters/import_claude_code.py` — CC → canonical.
- `ziro/plugins/adapters/surface.py` — canonical → registries.
- `ziro/plugins/adapters/export_claude_code.py` — canonical → CC (F38, deferred).
- `ziro/plugins/marketplace.py` — marketplace client.
- `ziro/plugins/installer.py` — install/update/remove/enable/disable.

### 3.2 Storage on disk

Keep the source verbatim; canonical model lives in memory + a cache.

- `~/.ziro/marketplaces.json` — registered marketplaces (name → git/local source).
- `~/.ziro/plugins/<marketplace>/<plugin>/` (user scope) or
  `<project>/.ziro/plugins/…` (project scope) — the plugin cloned in its
  **original CC layout**; update = `git pull`.
- `installed.json` ledger per scope —
  `plugin_id → {source, ref, scope, enabled, trust_hash, granted_components}`.
- Canonical manifest cache next to the ledger for fast enumerate without
  re-parsing every plugin.

### 3.3 Surfacing seams (no graph/state change)

`PluginRegistry` feeds existing subsystems through surface adapters — plugins
become another config layer, trust-gated per component:

| Component | Existing seam it plugs into |
|---|---|
| skill | `retriever._skill_roots` (already layered) + skills index |
| agent | `all_subagent_profiles()` gains plugin dirs |
| mcp_server | merged into `load_mcp_config` → `McpManager` |
| hook | merged into `HooksConfig` |
| command | new prompt-macro source in `app/commands` (§5) |

## 4. Component mappings

**Clean-map (near 1:1):** skill, agent, mcp_server.
- SKILL.md is already Ziro's format; the import adapter normalizes frontmatter.
- CC agent markdown ≈ Ziro `.agent.md` (frontmatter + body); adapter normalizes
  field names. Installed agents are spawn-only subagents.
- `.mcp.json` server entries → `mcp_servers.yaml` shape → `McpManager`.

### 4.1 Commands → prompt-macros (new kind)

CC slash-commands are **LLM prompt-templates** (a markdown file = a prompt, with
`$ARGUMENTS` / `$1` / `@file` / `!bash` interpolation), *not* control actions like
Ziro's pre-LLM `/` commands. So we add a **new command kind: prompt-macro**.

- `app/commands/` gains a `PromptCommand` alongside the existing control `Command`.
  Dispatch: a registered prompt-macro `/name args` expands its template (arg
  substitution) into the **user message** and runs a normal turn — it does *not*
  short-circuit the LLM.
- Namespaced `/(<plugin>:)<name>`; a control command always wins an exact-name clash.
- v1 interpolation: `$ARGUMENTS`, positional `$1..$9`, `@file` inclusion.
  `!bash` execution deferred (it is a `shell_exec` grant → trust-gated; ships with
  the hardened pass).

### 4.2 Hooks → full CC parity (requires engine hook-surface expansion)

CC `hooks.json` = event + matcher + shell command. Map CC events → Ziro
`HookEvent`. Four CC events have **no current Ziro equivalent**; F30 adds them as
real engine fire-sites (not skip+warn):

| CC event | Ziro `HookEvent` | Fire-site |
|---|---|---|
| PreToolUse | pre_tool | (exists) |
| PostToolUse | post_tool | (exists) |
| UserPromptSubmit | pre_turn | (exists) |
| Stop | post_turn | (exists) |
| SessionStart | session_start | (exists) |
| SessionEnd | **session_end** (new) | `TurnRunner.session()` teardown, before `McpManager.aclose` |
| PreCompact | **pre_compact** (new) | `make_compaction_node`, before fold/drop |
| SubagentStop | **subagent_stop** (new) | `orchestrator.run_subagent`, after child run |
| Notification | **notification** (new) | `interrupts.raise_interrupt` (agent needs human attention) |

- CC hook shell commands become Ziro shell-`HookSpec`s (matcher globs already
  supported). Every such hook carries a `shell_exec` **Grant** → inert until the
  plugin is trusted.
- `notification`/`subagent_stop`/`pre_compact` semantics are looser than CC's;
  exact fire-timing is documented at each call-site.

## 5. AGENTS.md ingestion (F31)

- **Loader** `ziro/agents_md.py` — read workspace-root `AGENTS.md` (nearest
  walk-up from cwd via `find_project_root`), size-capped like the tool-output cap,
  cached. Nested/subdir AGENTS.md = stretch (v1 = workspace root).
- **Injection** — new **"Project instructions (AGENTS.md)"** block in
  `make_agent_node`'s system prompt, ranked *after* persona/soul (identity wins)
  and *before* memories/summary. Top-level turns only (subagents skip, like
  flavour persona).
- **Config** — on by default; `agents_md_policy.yaml`
  (`enabled`, `max_tokens`, optional `fallback: [AGENTS.md, CLAUDE.md]`) following
  the existing loader symmetry. Counts against the compaction budget as fixed
  system content (already accounted).
- **Trust** — instructions-only (no exec) but a prompt-injection surface.
  Workspace `AGENTS.md` = user's own cwd content, loaded normally; an AGENTS.md
  arriving via an installed plugin is plugin content (inert unless trusted).
  Size-capped regardless.

## 6. Installer, marketplace, trust/consent

### 6.1 Marketplace client

- `~/.ziro/marketplaces.json` registry. Add/list/remove (name → git url or path).
- Fetch + parse CC `marketplace.json`; `git clone --depth 1` / `git pull`, pinned
  to `ref`; local = copy. Failures non-fatal (report, skip).
- `search(query)` / `list()` over the parsed indices.

### 6.2 Install flow

1. Resolve source (`marketplace:plugin`, raw git url, or local path).
2. Clone/copy into `<scope>/.ziro/plugins/…` at pinned ref (verbatim CC layout).
3. Import adapter → canonical `Plugin` + components + `Grant`s.
4. Build **consent manifest** (§6.3).
5. Present → require explicit approval. Headless = fail-closed (dangerous denied;
   safe-only or refuse per policy — never prompts).
6. On approval: record plugin trust, write ledger, enable.
7. Surface into registries — hot-load where the seam allows (MCP connect live,
   skills reindex, hooks re-register, prompt-commands register; agents available
   next spawn). Restart never needed for safe components.

### 6.3 Consent manifest

```
Plugin: acme/git-tools @ a1b2c3d  (github.com/acme/git-tools)
  Skills 3 · Agents 1 · Commands 4 · MCP 1 · Hooks 6
  ⚠ Grants needing trust:
     shell_exec       6 hooks run shell
     process_spawn    MCP 'git' spawns: uvx mcp-server-git
     permission_widen permissions.yaml adds allow: shell:*
  Approve?  install / safe-only / cancel
```

### 6.4 Trust integration (extend `app/core/trust.py`)

- Plugin trust record in `~/.ziro/trusted.json`, keyed by
  `plugin_id + content-hash` of the plugin tree.
- Editing any plugin file → hash changes → trust revoked → dangerous components
  go inert until re-consented (reuses the existing "config edit revokes" behavior).
- Dangerous grants (`shell_exec`, `process_spawn`, `permission_widen`) gated on
  trust. Safe components (skills, agents, http-MCP, non-`!bash` prompt-commands)
  load from any installed+enabled plugin. `ZIRO_STRICT_SECURITY` / headless →
  dangerous always inert.

### 6.5 Surfaces

- CLI: `ziro plugin {marketplace add|list|remove | search | install | update |
  remove | enable | disable | info}`.
- In-chat `/plugin …` mirror (dispatched pre-LLM like other control commands).
- TUI panel deferred (F37; mirrors F17/F23).

## 7. Error handling

- git/network failure = report + skip (non-fatal).
- Bad `plugin.json` / `marketplace.json` = skip that plugin with an error.
- Partial component failure = install the rest + report per-component.
- Unmapped/ignored items (unsupported constructs) surface explicitly — no silent
  truncation (matches the project's fs-security posture).

## 8. Testing

- **Adapters** are pure: bytes-in → canonical-out and canonical-in → config-out;
  golden-file tests against sample CC plugins/marketplaces (no network, no graph).
- **F30** hook events: a registered hook of each new event fires exactly once at
  its documented site (`session_end`, `pre_compact`, `subagent_stop`,
  `notification`); zero overhead when unconfigured.
- **Installer**: install a sample plugin → components surface; a dangerous grant
  stays inert until trust recorded; editing a file revokes trust; headless
  fail-closed; update = re-pull + re-consent-on-hash-change.
- **AGENTS.md**: block injected top-level only, size-capped, disabled via policy.
- **Marketplace**: register a local marketplace, search, install by
  `name:plugin`, pin to ref.
- `mypy .` clean; existing suite green (no graph/`AgentState` change).

## 9. Phasing — Track J

| # | Feature | Deps | Size |
|---|---|---|---|
| F30 | Hook Surface Expansion (`session_end`/`pre_compact`/`subagent_stop`/`notification`) | — | M |
| F31 | AGENTS.md Ingestion | — | S/M |
| F32 | Canonical Plugin Model + CC Import Adapter | — | L |
| F33 | Surface Adapters + Prompt-Macro Commands | F30, F32 | L |
| F34 | Installer + Trust/Consent | F32, F33 | L |
| F35 | Marketplace Client | F34 | M |
| F36 | Plugin CLI + `/plugin` commands | F34, F35 | M |
| F37 | Plugin TUI Panel *(deferred)* | F36 | M |
| F38 | Export Adapter / Publish *(deferred — goal #4)* | F32 | M |

**Waves:**
- **Wave 12:** F30 ∥ F31 ∥ F32 (independent — start together).
- **Wave 13:** F33 → F34.
- **Wave 14:** F35 → F36.
- **Wave 15 (deferred):** F37, F38.

## 10. Cross-cutting notes

- **No graph topology or `AgentState` change** — Track J adds the `ziro.plugins`
  package, re-points front doors, and adds four engine hook fire-sites (F30).
- **Layered config** — plugins are a config layer resolved through the existing
  `resolve_config_layers()` chain; project-scope plugins shadow user-scope.
- **Trust** — extends `app/core/trust.py`, the same gate that already governs
  dangerous project-layer files.
- **Publishing (F38)** and **central registry** are the two intentional forward
  seams; the canonical model exists so neither needs a rewrite.
