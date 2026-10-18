# Claude Code plugin parity: fix list

**Goal:** a Claude Code plugin installed under `~/.claude/plugins` (or into a ziro
plugin root) behaves in ziro the way it behaves in Claude Code, within ziro's
trust model. Nothing here relaxes the existing gates: shell hooks and stdio MCP
stay inert until trusted, and stay force-inert under `ZIRO_STRICT_SECURITY` or
headless.

**Design spec:** `docs/superpowers/specs/2026-10-02-plugins-cc-parity-design.md`

> **Precedence (2026-10-18).** Spec section 13 (decisions D33 to D60) and section 14
> (cross-PR interface contract) override this fix list wherever they differ. Every
> "fetch the docs before coding", "confirm at PR start" or "decided at PR start" note
> below is closed there; the unattended run does not re-read the Claude Code docs.
> Task-level steps live in `docs/superpowers/plans/2026-10-18-plugins-cc-pr<N>-*.md`;
> the run order and rules live in `2026-10-18-plugins-cc-runbook.md`.
(decisions D1 to D32, contracts, branch workflow). This plan is the fix-level detail.

**Reference spec:** `https://code.claude.com/docs/en/plugins-reference` (manifest,
components, env vars, layout) and `https://code.claude.com/docs/en/plugin-marketplaces`
(entries, sources). Read 2026-10-02.

**Baseline:** master @ `2c34c55`, merged into the branch as `6e6b520` on 2026-10-18
(originally `542a0f1`; the merge brought in F48, the sources library and the
context channel, #141 to #149). Code: `packages/ziro-core/src/ziro/plugins/`
(`adapters/import_claude_code.py`, `discovery.py`, `marketplace.py`, `installer.py`,
`models.py`), `ziro/core/trust.py`, `ziro/hooks/callables.py`,
`ziro/core/agent_profiles.py`, `ziro/sources/defaults.py`, `ziro/subagents/ceiling.py`,
`ziro/context/`, `packages/ziro-cli/src/ziro_cli/commands/prompt_macros.py`.

**Re-verified 2026-10-18 against `6e6b520`:** `ziro/plugins/` and `hooks/callables.py`
are unchanged in substance since `542a0f1`, so M1-M6, V2, V3, H1, H3-H6, V4, D1, D2,
K2-K7 stand as written. A1, A2, V1, M1 (surfacing), H2 and C4 were rewritten below
for the moved read sites.

## Impact evidence

Scanned (`python scripts/plugins_cc_scan.py`) the 56 plugins (58 on the 2026-10-18 re-scan) in this machine's `~/.claude/plugins/installed_plugins.json`
(2026-10-02). Counts are plugins affected; the fix IDs are below.

| Finding | Plugins | Fix |
|---|---:|---|
| `author` is an object, imported as a dict repr string | 43 | M2 |
| `${CLAUDE_PLUGIN_ROOT}` in skill/agent/command Markdown, never substituted | 10 | V1 |
| Command frontmatter `allowed-tools` ignored | 9 | C2 |
| Agent `model: sonnet/opus/haiku/inherit` passed through raw | 8 | A2 |
| Agent `tools:` comma string char-split, plugin agents spawn with zero tools | 5 (all agents affected) | A1 |
| Manifest `skills` key ignored (extra skill dirs not scanned) | 4 | M1 |
| Manifest `lspServers` / `.lsp.json` | 3 | X3 |
| Manifest `hooks` key ignored (caveman, ponytail: whole hook set lost) | 2 | M1 |
| `${CLAUDE_PLUGIN_ROOT}` in `.mcp.json` stdio args (telegram, fakechat) | 2 | V2 |
| `.mcp.json` as a flat server map, no `mcpServers` wrapper (playwright) | 1 | M3 |
| Manifest `mcpServers` inline (desktop-commander) | 1 | M1 |
| Manifest `userConfig` (langfuse-observability) | 1 | U1 |
| Hook matchers naming CC tools (`Bash`, `Read`, `Edit\|Write\|...`) | 6 entries | H3 |
| Hook events used: Stop 6, SessionStart 6, UserPromptSubmit 5, PostToolUse 5, PreToolUse 3, SessionEnd 3, SubagentStop 1, Setup 1 | | H1, H4 |
| Hook types used: `command` only (38) | | H5 is spec-only |

Plugin evals (`experimental.evals`, `claude plugin eval`) are out of scope (G9,
2026-10-18). Not seen locally but in the spec (ship later, or on demand): `bin/`, `settings.json`,
`dependencies`, `defaultEnabled`, `outputStyles`, monitors, channels, themes,
workflows, `.mcpb` bundles, `git-subdir`/`npm`/`archive` sources, `strict` entries.

## PR plan

| PR | Fixes | Risk | Why this order |
|---|---|---|---|
| PR 1 manifest parser | M1-M6, V1, V2, V3, V5 | low, pure parse + string substitution | unblocks the most real plugins, no runtime behavior change elsewhere |
| PR 2 agent and command frontmatter | A1-A4, C0-C4 | medium | plugin agents are toolless today |
| PR 3 hook parity, code hooks, events channel | H1-H7, V4 | high, touches shared hook runner | biggest behavior surface; needs PR 1's env vars |
| PR 4 user config + dependencies + defaults | U1-U3, D1, D2, S1 | medium, needs TUI prompts | low local demand (1 plugin) |
| PR 5 marketplace and installer | K1-K10 | medium | only matters for installs through ziro |
| PR 6 extras | X1-X7 | medium | in scope (D16); needs PR 2 for shell runs |
| PR 7 validator and `--plugin-dir` | L1, L2 | low | rides on PR 1's parser |
| PR 8 LSP client | X3 | high, new subsystem | in scope (D17); 3 local LSP plugins |

All PRs target `feat/plugins-cc-parity` and are squash-merged. Only the final PR,
after PR 1 to 8 are merged, goes to `master` (spec D1, section 9).

Each PR: TDD, `mypy .` green, full suite serial or `-n 4` (never `-n auto`), e2e
check against the real installed set, ASCII-only console output, no em-dashes in
user-facing text, AGENTS.md "Plugins" section updated.

---

## PR 1: manifest parser (`import_claude_code.py`, `discovery.py`)

### M1. Honor manifest component keys

**Problem.** `import_claude_code()` scans only the default locations
(`skills/*/SKILL.md`, `agents/*.md`, `commands/*.md`, `hooks/hooks.json`,
`.mcp.json`). The manifest keys `skills`, `commands`, `agents`, `hooks`,
`mcpServers` are never read.

**Spec semantics (must match exactly):**

| Key | Accepts | Combines with default |
|---|---|---|
| `skills` | path or array of paths; each a dir of `<name>/SKILL.md` folders or a dir holding `SKILL.md`; `"."`/`"./"` = root | **adds** to `skills/` |
| `commands` | path, array of paths (flat `.md` files or dirs), or object map `name -> {source\|content, description, argumentHint, model, allowedTools}` | **replaces** `commands/` |
| `agents` | path or array of `.md` file paths (dirs rejected) | **replaces** `agents/` |
| `hooks` | `.json` path (file has `{"hooks": {...}}` wrapper), inline event map (no wrapper), or array of either | **merges** with `hooks/hooks.json` (default first) |
| `mcpServers` | `.json` path (a `mcpServers` map), inline map, `.mcpb`/`.dxt` path or URL, or array | **merges** with `.mcp.json`, later name replaces earlier |

**Fix.**
- Add `_as_list(value) -> list[str | dict]` and `_resolve_component_path(plugin_dir, rel) -> Path | None`
  (see M5 for containment).
- `_skills(plugin_dir, manifest)`: default `skills/` plus every declared dir; a dir
  that holds `SKILL.md` directly is one skill named after the dir (or frontmatter `name`).
- `_commands(plugin_dir, manifest)`: if `commands` set, use only it. Path entries:
  file or dir (dir scanned recursively, see M4). Object-map entries: `source` reads
  the file, `content` is the body; carry `description`, `argumentHint`, `model`,
  `allowedTools` into `payload`. An entry with both or neither of `source`/`content`
  is skipped (recorded as an import error, see M6).
- `_agents(plugin_dir, manifest)`: if `agents` set, use only those files.
- `_hooks(plugin_dir, manifest)`: load `hooks/hooks.json`, then each declared shape in
  order; a `.json` file without the `hooks` wrapper is rejected (spec), inline map is
  used as-is. Component `path` = the file it came from, or `"plugin.json"` for inline.
- `_mcp_servers(plugin_dir, manifest)`: load `.mcp.json`, then each declared shape;
  build a `dict[name, cfg]` so later wins, then emit components. `.mcpb`/`.dxt`
  entries: record import error "MCP bundles not supported" (X6), do not crash.
- `PluginComponent.payload["origin"]` notes `default` vs `manifest` (for `/plugins info`
  and the validator).

**Also fix the surfacing side, which hardcodes `skills/`:**
`discovery.enabled_plugin_skill_roots()` and `plugin_skill_owners()` look only at
`base / "skills"`. Change both to derive roots from the skill components
(`Path(comp.path).parent.parent` for `<root>/<name>/SKILL.md`). Consumers of those
roots: `sources/defaults.py::ZiroDefaults` (skill reads, origin, file listing) and
`rag/retriever.py` (per-thread plugin skill filter).

Single-skill dirs (a declared dir that holds `SKILL.md` itself, and X7's root
`SKILL.md`): `ZiroDefaults` assumes `<root>/<skill_id>/SKILL.md` in `_skill_root`,
`files()` and `local_path()`, and `skills/loader.py` scans the same shape. Using the
parent dir as the root is wrong (it would also surface undeclared sibling skills,
and for a root `SKILL.md` the parent is the plugin cache). Add one explicit mode:
`enabled_plugin_skill_dirs() -> dict[skill_id, Path]` for single-skill dirs, consulted
by `ZiroDefaults._skill_root`/`files`/`local_path` and the loader next to the
`<root>/<id>/` roots. Keep the path-escape check in `local_path` relative to the
skill dir. Tests in `tests/test_sources_*` for both layouts.

**Tests** (`tests/test_plugin_import_manifest.py`, new): one fixture plugin per row
of the table above, plus: `commands` set means `commands/` ignored; `skills` set means
`skills/` still scanned; hooks file without wrapper rejected; mcp later-name-wins;
caveman-shaped manifest (`"hooks": "./hooks/..."`) yields its hooks.

**Acceptance.** caveman, ponytail hooks import; langchain-skills, mattpocock-skills,
ui-ux-pro-max, desktop-commander skills surface in `/skills`; desktop-commander inline
MCP server appears in `merge_plugin_mcp_servers` output (gated, stdio).

### M2. Full manifest metadata

**Problem.** `author` is `{name, email, url}` in 43 of 56 plugins; `str(dict)` stores
`"{'name': ...}"`. `displayName`, `license`, `keywords`, `repository` are dropped.

**Fix.** `models.Plugin`: add `display_name: str = ""`, `license: str = ""`,
`keywords: list[str]`, `repository: str = ""`, `author_email: str = ""`,
`author_url: str = ""`. `author` keeps the name string (object -> `name`, string -> as is).
Show `display_name or name` in `PluginPanel` and `ziro plugin list|info`. Keep
namespacing on `id` (unchanged rule: never namespace by manifest `name`).

`homepage` must parse as a URL; otherwise the plugin loads nothing and gets the import
error `homepage is not a valid URL` (CC fails the load). A `CLAUDE.md` at the plugin
root is never loaded as context (validator warns, L1).

**Tests.** author object, author string, author missing; bad homepage; displayName shown in panel
row (non-snapshot unit test on the row builder).

### M3. `.mcp.json` without the `mcpServers` wrapper

**Problem.** playwright ships `{"playwright": {"command": "npx", ...}}`; `_mcp_servers`
requires `data["mcpServers"]` and imports nothing.

**Fix.** If `mcpServers` absent and every value is a dict containing `command` or
`url`, treat the top-level object as the server map. Same rule for manifest-referenced
`.json` files.

**Test.** flat map imports; a non-server top-level object (e.g. `{"version": 1}`) does not.

### M4. Nested `agents/` and `commands/` subfolders

**Problem.** `glob("*.md")` misses subfolders; CC makes the subfolder part of the
name (`agents/review/security.md` -> `review:security`, per the components page).

**Fix.** `rglob("*.md")`; name = posix relative path without suffix, `/` -> `:`.
Namespaced id becomes `<plugin>:<sub>:<name>`. Verify the exact separator against
`https://code.claude.com/docs/en/plugins/components#agents` before coding.

**Test.** nested agent and nested command ids.

### M5. Path rules (containment, `./` prefix, existence)

**Problem.** Manifest paths are not read today, so no containment exists. Once M1
lands, a manifest can name `../../somewhere`.

**Fix.** `_resolve_component_path` resolves against the plugin root, rejects anything
that does not start with `./` (except `skills: "."` and https bundle URLs), then runs
the remainder through `ziro/sources/base.py::check_rel_path` (rejects `..`, empty
segments, absolute paths, backslashes, drive colons), then rejects a resolved path
outside the root (`Path.resolve()` + `is_relative_to`, handles symlinks;
`check_rel_path` is lexical only), rejects missing paths. Catch `UnsafePathError`. Rejections become import errors (M6),
never exceptions.

**Tests.** traversal, symlink escape (skip on Windows without symlink privilege),
missing path, bare `commands/foo.md` without `./`.

### M6. Import errors are visible, not silent

**Problem.** Every malformed piece returns `[]` silently; users cannot see why a
plugin is empty.

**Fix.** `Plugin.import_errors: list[str]`. Each rejected path/entry appends a short
ASCII message mirroring CC wording (`commands path escapes plugin directory: <p>`,
`agents path not found: <p>`, `Default commands/ folder is ignored because the
manifest sets "commands"`). Surface in `/plugins info <id>` and `ziro plugin info`.
Stays non-fatal.

**Test.** each error message appears for its trigger.

### V1. Substitute path variables in Markdown content

**Problem.** 10 plugins (sadd, sdd, fpf, customaize-agent, ...) reference
`${CLAUDE_PLUGIN_ROOT}` in skill, agent or command bodies so the model can call
bundled scripts or read bundled files. ziro hands the literal string to the model.

**Fix.** One helper `plugins/vars.py::expand_plugin_vars(text, *, plugin_root,
plugin_data, project_dir, user_config=None)` replacing `${CLAUDE_PLUGIN_ROOT}`,
`${CLAUDE_PLUGIN_DATA}`, `${CLAUDE_PROJECT_DIR}` (and `${user_config.KEY}` once PR 4
lands, non-sensitive only, sensitive -> placeholder). Paths rendered with forward
slashes on Windows (spec). Apply at:
- skill body reads for plugin-owned skills: `sources/defaults.py::ZiroDefaults.read()`
  when `skill_origin()` is `"plugin"` (the owner gives the plugin id). Also check
  `rag/retriever.py::load_skill_ref` and the context channel `skills` provider
  (`context/skills.py`) for their own body reads; all must see expanded text,
- plugin agent bodies: the `AgentDefinition` built for `"plugin"` entries from
  `_subagent_md_entries` (`core/agent_profiles.py`), at the point the body becomes
  the persona prompt,
- `enabled_plugin_command_specs` template.

Unknown `${...}` left untouched.

**Tests.** each var substituted; Windows path forward-slashed; unknown var untouched;
native (non-plugin) skills never substituted.

### V2. Substitute path variables in MCP server config

**Problem.** telegram and fakechat run `bun run --cwd ${CLAUDE_PLUGIN_ROOT} ...`.
`_cc_mcp_to_server` copies args verbatim, so even a trusted server fails to start.

**Fix.** In `_cc_mcp_to_server(cfg, *, plugin_root, plugin_data)`: expand vars in
`command`, `args`, `env` (stdio) and `url`, `headers` (http/sse). Export
`CLAUDE_PLUGIN_ROOT` and `CLAUDE_PLUGIN_DATA` into the stdio env. Also carry
`headers` through for http/sse (dropped today), and map `type: "ws"` to Ziro's
`websocket` transport (verified 2026-10-18: a live round-trip through
`mcp_client._build_connection` + `MultiServerMCPClient` against a local MCP websocket
server listed and called a tool). Limits found: the SDK's `websocket_client(url)` takes
no headers, so `_build_connection` drops them, and OAuth is refused on websocket. A
plugin `ws` server **with** `headers` therefore gets the import error
`ws server <name>: headers are not supported` and stays off, rather than connecting
unauthenticated. The SDK marks its websocket transport deprecated (removal planned
in `mcp` 2.0), so re-check on every `mcp` bump.

**Tests.** telegram-shaped config resolves; headers carried for http/sse; `ws` maps to
`websocket`; `ws` with headers is refused with the import error; one live websocket
round-trip test (local starlette + `mcp.server.websocket`, marked slow).

### V5. MCP `headersHelper` (G4, spec D31)

**CC semantics** (`https://code.claude.com/docs/en/mcp`, read 2026-10-18): on an
`http`/`sse`/`ws` server, `headersHelper` is a shell command that prints a JSON object
of string headers; they override static `headers` of the same name; an `Authorization`
from it disables OAuth fallback. Runs at connect and reconnect, and again once on a
`401`/`403` tool response (reconnect, retry the call once). 10 s timeout, no caching.
Env: `CLAUDE_CODE_MCP_SERVER_NAME`, `CLAUDE_CODE_MCP_SERVER_URL`, `CLAUDE_PLUGIN_ROOT`;
for plugin servers, variables whose names contain `TOKEN`, `SECRET`, `PASSWORD`, `KEY`
or `AUTH` (any case) and `ANTHROPIC_CUSTOM_HEADERS` are stripped. Working dir: plugin
root. `${user_config.*}` is refused inside it.

**Fix.**
- Parse `headersHelper` in `_cc_mcp_to_server`; carry it as `headers_helper` on the
  Ziro server config (`tools/mcp_models.py`), with `${CLAUDE_PLUGIN_ROOT}` expanded.
- It runs a command, so it is `shell_exec`: trust-gated, inert untrusted, strict or
  headless. Untrusted: connect with static `headers` only and record the note
  `headersHelper not run (plugin not trusted)`.
- Run in `mcp_client._build_connection` before the connection dict is built (same
  place OAuth tokens are fetched), off the graph thread, output never printed.
  Invalid JSON, non-string values, non-zero exit or timeout: server fails with a
  visible error, never connects unauthenticated.
- 401/403 re-run: only if Ziro's MCP layer can reconnect a single server; check at
  PR 1 start, else record as a follow-up.
- `ws` servers: blocked by the header limit in V2 until that is resolved.

**Tests.** helper output merged over static headers; Authorization skips OAuth;
timeout and bad JSON fail closed; env stripping; untrusted plugin does not run it;
`${user_config.*}` refused.

### V3. `${CLAUDE_PLUGIN_DATA}` directory

**Problem.** Not provided anywhere. Plugins use it for `node_modules` and caches.

**Fix.** `plugins/vars.py::plugin_data_dir(plugin_id) -> Path` returns
`<USER_ROOT>/plugins/data/<id>/` for every plugin, CC-installed or not (spec D5:
separate from Claude Code's folder). Id sanitised like CC (non `[A-Za-z0-9_-]` -> `-`).
Create lazily on first expansion. Remove on `installer.remove` unless `keep_data=True`
(mirrors `--keep-data`).

**Tests.** id sanitising; lazy creation; removal on uninstall; kept with keep_data.

---

## PR 2: agent and command frontmatter

### A1. Agent `tools` / `disallowedTools`

**Problem.** `AgentProfile.load_tool_policy` (`core/agent_profiles.py`) builds
`core_tools` from `_fm_list(fm, "tools") + _fm_list(fm, "namespaces")`. `_fm_list`
returns `[]` for anything that is not a YAML list, and Claude Code writes
`tools: Glob, Grep, Read` as a comma string, so the request is empty (before the
merge it was split into characters; same outcome). The child is built on
`registry.view(requested & parent_rights)` (`subagents/orchestrator.py`), so it gets
an empty registry. Agents with no `tools:` also request nothing. Every plugin agent
spawns toolless. No permission-widening gap exists (the view is the ceiling); keep it
that way. See spec section 5.

Since the merge there are two ceilings, both must stay in force:
`resolve_child_allowed` (request intersected with parent rights) and
`subagents/ceiling.py::ceiling_withheld`, which strips mutating tools
(`fs_write:*`, `shell:*` by default) a HITL-gated parent may not hand down.

**Fix.**
- `plugins/tool_map.py`: `CC_TOOL_MAP: dict[str, list[str]]` from CC tool names to Ziro
  qualified names/namespaces, e.g. `Read -> fs:read_file`, `Glob -> fs:glob`,
  `Grep -> fs:grep`, `LS -> fs:ls`, `Write -> fs_write:write_file`,
  `Edit/MultiEdit -> fs_write:edit_file`, `Bash/PowerShell -> shell:run_shell`,
  `WebFetch/WebSearch -> web:*`, `Task/Agent -> subagent:*`, `TodoWrite -> todo:*`,
  `NotebookEdit -> (none)`. Confirm every Ziro name against the tool registry when
  coding (only `shell:run_shell`, `fs_write:write_file`, `subagent:*` were verified).
  `mcp__<server>__<tool>` maps to the namespaced plugin MCP tool name.
- Plugin agents only (entries with origin `"plugin"` in `_subagent_md_entries`):
  parse `tools` as comma string or list, map, drop unknowns, subtract
  `disallowedTools`; result is `core_tools`. Do it in a plugin-specific branch of
  `load_tool_policy` (or a plugin helper it calls), not by changing `_fm_list`, which
  native agents and `subagent_profile` also use.
- `tools` absent: `inherit_tools=True` on the plugin profile; `resolve_child_allowed`
  treats it as request = parent rights. The spawn ceiling still applies afterwards.
- Trust gate (spec D7): untrusted plugin -> the profile requests no tools at all,
  whatever `tools:` says (today's toolless behavior). The owner comes from
  `plugin_subagent_owners()`, as in `subagents/tool.py::_plugin_gate`.
- Enforcement unchanged (intersection, `ceiling_withheld`, `registry.view`).
- `_enumerate_children` (spawn menu) must show the same tool surface the spawn gets.

**Tests.** untrusted plugin agent gets no tools; feature-dev-shaped agent gets exactly its mapped read tools; unknown tool
dropped; `disallowedTools` wins; absent `tools` inherits parent rights and never
exceeds them; inheriting under a HITL-gated parent still loses `shell:*` and
`fs_write:*` (ceiling); native `.agent.md` behavior unchanged.

### A2. Agent `model` aliases

**Problem.** `model: sonnet|opus|haiku|inherit` (8 plugins) is stored as a ziro model
id. It is resolved without a provider, breaking the "provider and model resolve as
one pair" invariant.

**Fix (spec D8).** Map to Ziro model tiers via the existing tier tokens
(`ziro/llm/model_tiers.py`): `opus`/`claude-opus-*` -> `${PLANNING_MODEL}`,
`sonnet`/`claude-sonnet-*` -> `${EXECUTION_MODEL}`, `haiku`/`claude-haiku-*` ->
`${FAST_EXECUTION_MODEL}`; `inherit`, missing, unknown -> `None`. `provider` stays
`None` (active provider) so the pair rule holds. Table in `plugins/model_map.py`,
keyed by `MODEL_TIERS` (`ziro/state/env_store.py`). Rewrite site: `subagent_profile`
reads `model=_fm_str(frontmatter, "model")` (`core/agent_profiles.py`); apply the
mapping there for plugin-origin agents only (the old `_load_plugin_subagent_md` is
gone).

**Tests.** each alias resolves to the active provider's tier env var; tier env unset
falls back to `<PROVIDER>_MODEL`; inherit/unknown -> None; full ids map by family.

### A3. Other agent frontmatter

Map or explicitly ignore, with one test each: `color` (TUI badge, optional),
`skills` (already read), `permissionMode`, `maxTurns`, `isolation`, `memory`,
`hooks`, `mcpServers` in agent frontmatter. Fetch the current list from
`https://code.claude.com/docs/en/sub-agents` first. Anything security-relevant
(`permissionMode: bypassPermissions`) must be ignored for plugin agents, never honored.

### A4. `${CLAUDE_PLUGIN_ROOT}` in agent prompts

Covered by V1; add an agent-specific test here.

### C0. Plugin skills in the `#` palette (G1, spec D32)

`#` runs plugin commands only (`ziro_cli/commands/registry.py`), and today only
`commands/*.md` reach it (`enabled_plugin_command_specs` keeps `kind == "command"`).
Register every plugin skill there too, as `#<plugin>:<skill>` (CC: `/<plugin>:<skill>`;
name from frontmatter `name` or the dir; no double prefix if `name` already starts
with the plugin name). Running it loads the skill body as the turn's prompt, with
`$ARGUMENTS` substituted. Hidden when frontmatter `user-invocable: false`. A command
and a skill with the same name: the skill wins (spec D37). Nothing is added to the `/` view. Skill frontmatter per spec D33 to D36.

**Tests.** skill appears under `#`; `user-invocable: false` hides it; name clash rule;
activation still gated per thread.

### C1. Commands from the manifest object map

Consumes M1's payload: `content` commands and `source` commands register the same way
as file commands in `register_plugin_prompt_commands`.

### C2. `allowed-tools` / `allowedTools`

**Problem.** 9 plugins set it. ziro ignores it.

**Fix.** CC semantics: tools the command may use without prompting. ziro has no
per-macro permission scope today. Minimal parity: parse, map through `CC_TOOL_MAP`,
show in `/plugins info`. Do not auto-approve anything (a third-party file widening
permissions is a `permission_widen` grant, so record it as one in the consent
manifest). Real per-turn scoping is a separate design.

### C3. `argument-hint`, `description`, `model`, `disable-model-invocation`

`argument-hint`: show in slash suggestions. `model`: per-turn model override, same
tier mapping as A2 (skip if ziro cannot override per turn, note it in `/plugins info`).
`disable-model-invocation`: relevant once commands double as skills; parse and store.

### C4. Shell-exec commands

**Decision (spec D11, section 5.5).** Untrusted plugin: strip, as today. Trusted
plugin: run each block at expansion time through `shell:run_shell` and the normal shell
approval prompt, with a `plugin command` chip and the plugin id. Output replaces the
block. Denied or failed block aborts the macro visibly; the turn does not start.
`$ARGUMENTS` shell-quoted inside blocks. Expansion runs UI-side before the turn, so
approval is a normal modal. It must finish before the message is submitted, so the
graph's `expand_refs` node (`graph/refs_node.py`) sees the final text; block output
containing `@path` is therefore treated as an `@` reference. Decide at PR 2 whether
to escape `@` in block output (recommended: escape, output is data, not user intent).

**Tests.** untrusted strips; trusted runs and substitutes output; approval prompt
carries the chip; deny aborts; quoting of `$ARGUMENTS`.

---

## PR 3: hook parity (`ziro/hooks/callables.py`, `discovery.py`)

### H1. Claude Code hook output schema

**Problem.** `_run_shell` reads stdout as `HookDecision(**json)` (ziro's
`verb/reason/payload`). CC hooks print CC's schema, which raises inside the try and
falls back to `allow`. Every decision a plugin hook makes is lost.

**Fix.** When `spec.stdin == "claude_code"`, parse stdout with a CC translator:
- exit 2: block. stderr is the reason (already done). For `Stop`/`SubagentStop`,
  exit 2 means "keep going" with stderr fed back, not deny.
- JSON `continue: false` -> `interrupt` with `stopReason`.
- `decision: "block"` + `reason` -> deny (PreToolUse, PostToolUse feedback,
  UserPromptSubmit blocks the prompt, Stop forces continuation).
- `hookSpecificOutput.permissionDecision: allow|deny|ask` (PreToolUse):
  `deny` -> deny; `ask` -> interrupt into the HITL flow; `allow` -> allow, but never
  bypass a ziro deny policy (ziro policy is the ceiling).
- `hookSpecificOutput.updatedInput` -> `modify` with `tool_args`.
- `hookSpecificOutput.additionalContext` and `systemMessage` -> context injection (H2).
- `suppressOutput` -> ignore.
Fetch exact field list from `https://code.claude.com/docs/en/hooks` before coding.

`Stop` "keep going" vs memory extraction (#148): `post_turn` fires in `agent_node` on
a final reply, before `output_guard` and `memory_post`. A Stop hook that forces
continuation must route back to `agent` instead of ending the turn, so `memory_post`
runs only on the real end of turn. Test that extraction does not
run on a continued turn.

**Tests.** one per field, both exit-code and JSON paths.

### H2. Context injection for SessionStart and UserPromptSubmit

**Problem.** For these events CC adds plain stdout (exit 0) and `additionalContext`
to the model context. caveman, ponytail, remember, claude-mem all depend on it.
`HookDecision` has nowhere to carry it.

**Fix.** Add `HookDecision.context: str = ""` and accumulate in `HookOutcome`. The
injection seam is now the context channel (`ziro/context/`, #147): built-in
providers `agents_md`, `mode`, `memory`, `todos`, rendered by the `context` node,
which runs **before** `agent` (`graph.add_edge("context", "agent")`). Today
`session_start` and `pre_turn` fire inside `agent_node` (`graph/nodes.py`, the two
`runner.run` calls near the top) and their outcome is discarded, so output produced
there is too late for this turn's context block.

Plan: add a `hooks` `ContextProvider` (key `hooks`, ordered after `agents_md`) whose
`snapshot(turn)` runs the `session_start` (first turn only) and `pre_turn` hooks and
returns their `context_text`, then remove those two `runner.run` calls from
`agent_node` so they fire once. `TurnContext.user_message` feeds the CC `prompt`
field. The provider's `version` is a hash of the text, so the channel's diff rule
re-sends only on change (matches CC, which injects every turn; confirm the diff
behavior is acceptable for per-turn hooks like caveman, else set `version` per
turn). Native hooks that only act (no context) behave as before. Ordering vs
`expand_refs` and `input_guard` (both upstream of `context`) unchanged. Cap per
hook (D20): `hooks.max_context_chars_per_hook`, default set from measurement.

**Threading constraint.** Hooks run on the graph background thread: never print the
output, only return it (AGENTS.md: no stdout/stderr from the bg thread).

**Tests.** stdout text injected on session_start; JSON additionalContext on pre_turn;
size cap; hooks fire exactly once per turn after the move out of `agent_node`; a
`UserPromptSubmit` block stops the turn before the model call (the provider must be
able to end the turn, not only add text: route a deny to the existing interrupt
path).

### H3. Tool-name matcher translation

**Problem.** Matchers are CC tool names / regex (`Bash`, `Edit|Write|MultiEdit`);
ziro matches with fnmatch over ziro names (`shell:run_shell`), so tool hooks never
fire. The stdin `tool_name` is also the ziro name, so scripts that branch on
`"Bash"` misbehave even when they run.

**Fix.** For `stdin == "claude_code"` specs: translate the ziro tool name to its CC
name with the reverse of `CC_TOOL_MAP` (PR 2), then match the CC matcher with CC semantics (spec D43: exact name or `|`/`,` list
for plain matchers, else unanchored regex). Send the CC name and a
CC-shaped `tool_input` (`command` for Bash, `file_path`/`content` for Write, ...) on
stdin. Tools without a CC equivalent: send the ziro name, match only `*`.

**Tests.** `Bash` matches shell tool; `Edit|Write` regex; MCP tool as
`mcp__<server>__<tool>`; unknown tool only matches `*`.

### H4. Event coverage and non-tool matchers

**Problem.** `Setup` and newer CC events are skipped. SessionStart matchers
(`startup|resume|clear|compact`) are ignored because ziro matches only tool events.

**Fix.** Map SessionStart source: ziro session start -> `startup`, resumed thread
-> `resume`, `/clear` -> `clear`, post-compaction -> `compact`; pass `source` on stdin
and filter on it. Fetch the current event list from the hooks reference and add a row
per event to `_CC_TO_ZIRO_EVENT` that has a real ziro equivalent; the rest stay
skipped with an import note (M6). Candidates: `PostToolUseFailure`,
`PermissionRequest` (HITL raise), `SubagentStart`.

### H5. Non-`command` hook types and exec form

**Problem.** `type: "prompt" | "agent" | "http"` and exec form (`args` list) import with
an empty command and are skipped silently.

**Fix.** Exec form: run argv directly (no bash), expand vars per argument; this is the
spec's recommended safe form. `http`: POST the CC stdin JSON, same output parsing,
same trust gate (network grant). `prompt`/`agent`: run through the model; defer,
record import note. Local usage is `command` only, so H5 is low priority.

### H6. Hook stdin completeness

Add the CC common fields: `session_id` (thread id), `transcript_path` (if ziro has a
transcript file, else omit), `permission_mode`, `prompt` (UserPromptSubmit),
`stop_hook_active`, `source` (SessionStart), `agent_type` where relevant.

### V4. Hook env vars

Export `CLAUDE_PLUGIN_ROOT` (done), `CLAUDE_PLUGIN_DATA`, `CLAUDE_PROJECT_DIR`, and
`CLAUDE_PLUGIN_OPTION_<KEY>` (after PR 4). Expand `${...}` inside the command string
too (spec: "anywhere in command and args"), since non-bash hosts do not expand it.
Honor hook `timeout` (seconds) and `shell: "powershell"`.

---

### H7. Code hooks and the host events channel (spec 6.5, D27 to D30)

**Today.** `create_agent(hooks=)` (`agent.py`) takes `HooksConfig | Sequence[HookSpec]`;
a `HookSpec` names code only by dotted path (`python: "pkg.mod:callable"`).
`HookRunner.run` (`hooks/runner.py`) is synchronous on the graph thread and returns
the outcome to the caller only. `Agent.astream` emits per-turn display events
(`io/turn_stream.py::StreamEvent`), not lifecycle events. Nothing is subscribable.

**Fix.**
- `hooks/models.py`: `Hook(event, matcher="*", fn=..., name=..., on_error="allow",
  timeout_s=None)` holding a callable (excluded from YAML schema); `create_agent`
  accepts it beside `HookSpec`. `hooks/callables.py` wraps it like a `python:` hook;
  async `fn` is awaited on the host loop (same rule as deciding subscribers).
- New `hooks/events.py`: `LifecycleEvent` (frozen dataclass), `EventChannel` with
  `subscribe(fn, *, events=None, matcher="*", decide=False, timeout_s=5.0,
  on_error="allow") -> Callable[[], None]`, `stream(*, events=None, maxsize=1000)`
  (async iterator), `dropped` counter.
- `HookRunner.run` becomes the single publisher: run the chain (code hooks,
  deciding subscribers, plugin hooks per D30, native kept in place), then publish the
  final outcome to observers. Fast path: no hooks and no subscribers -> unchanged.
- `Agent.events` exposes the channel; child graphs share the parent's channel with
  `depth`/`parent_id` set by the orchestrator.
- Detect "deciding subscriber on the loop driving the turn" at subscribe time and
  raise (would deadlock).
- **Verb matrix.** Today only `pre_tool` (deny, modify args, interrupt as deny) and
  `post_tool` (modify result) act on a decision; every other call site in
  `graph/nodes.py` discards it. Add `hooks/models.py::HONORED_VERBS:
  dict[HookEvent, frozenset[verb]]` as the single source of truth, filled from what
  PR 3 actually wires (H1/H2 add `pre_turn` deny + context, `session_start` context,
  `post_turn` continue for Stop). `subscribe(decide=True)` and `Hook(...)` on an event
  whose set is only `allow` raise at registration; a returned verb outside the set is
  logged once and treated as `allow`. `pre_model`/`post_model` stay notify-only here
  (message rewriting is the redaction project's call).

**Tests.** callable hook denies/modifies; async callable; observer gets every event
in order and never blocks (slow observer, turn latency unchanged); bounded queue
drops and counts; deciding subscriber denies; timeout -> `on_error`; subscriber
`allow` cannot beat a permission deny; code hook runs before a plugin hook and a code
deny skips it; subagent events tagged; `stream()` unsubscribes on exit; nothing
written to stdout/stderr from the graph thread; same-loop deciding subscribe raises. Registration on a notify-only event raises; an
unhonored verb is treated as allow.

---

## PR 4: user config, dependencies, defaults

### U1. `userConfig`

**Problem.** langfuse-observability declares it; nothing prompts, nothing stores,
references stay literal.

**Fix.**
- Parse into `Plugin.user_config_schema` (strict: unknown option key -> import error).
- Storage: non-sensitive in `<USER_ROOT>/plugins/config.json` keyed by plugin id;
  sensitive via `keyring` (spec D12: hard dependency of `ziro-core`); a missing OS
  backend refuses to store and leaves the value unset (never plaintext). For CC-installed plugins, optionally read CC's `pluginConfigs` from
  `~/.claude/settings.json` (read-only) so values configured in CC carry over.
- Prompt: on enable (TUI modal, REPL prompt, `ziro plugin config <id>` CLI). Headless:
  no prompt, missing required -> components needing them stay off.
- Substitution: `${user_config.KEY}` in MCP config, exec-form hook args, skill/agent
  content (non-sensitive only); `CLAUDE_PLUGIN_OPTION_<KEY>` env for hooks.
  Reject `${user_config.*}` in shell-form hook commands (spec).
- Types: string (options, multiple), number (min/max), boolean, directory, file.

### U2. `channels`

Parse and record; ziro has no channel surface. Import note only.

### U3. `/plugins config` row view

List options per plugin in `/plugins info` and allow edit (non-sensitive).

### D1. `dependencies`

Entries: `"name"`, `"name@market"`, `{name, marketplace, version}`. Bare name resolves
against the plugin's own marketplace. Enabling a plugin enables its deps in the same
scope; a missing dep -> plugin stays inert with an import note. Apply in
`effective_active_ids` before the gate (the gate still wins: a denied dep keeps the
dependent off).

### D2. `defaultEnabled`

`effective_active_ids` falls back to `plugin.default_enabled` instead of hardcoded
`True` when neither thread override nor global state is set. Marketplace entry value
overrides the manifest (K3).

### S1. Plugin `settings.json` / `settings`

Only `agent` and `subagentStatusLine` apply in CC. `agent` = default main agent while
the plugin is on. Map to ziro's active persona if it resolves to a plugin agent; else
ignore with a note. Root `settings.json` beats the manifest key.

---

## PR 5: marketplace and installer

### K1. Plugin source types
Add `url` (any git host), `git-subdir` (`url` + `path`, sparse or full clone then
copy subdir), `archive` (https zip, size cap, zip-slip guard), `npm` (`npm pack`,
needs npm on PATH, else error). `command` source (spec D18): show the exact command,
require an explicit yes, run, then the normal consent manifest; refused headless or
under `ZIRO_STRICT_SECURITY`. Support `ref` and `sha` on every git kind; `sha` needs a non-shallow fetch
(known gap in memory: shallow clone breaks sha pinning).

### K2. Install id format
Accept `plugin@market` (CC) alongside `market:plugin`. Keep both forever (scripts).

### K3. Marketplace entry as manifest (`strict`)
No `plugin.json`: entry is the manifest. `plugin.json` + `strict` unset/true: append
entry `commands/agents/skills/outputStyles/themes`, entry hook matchers replace the
manifest's per event. `strict: false` + entry components: conflict, plugin fails with
`Plugin <name> has conflicting manifests`. Precedence: entry `defaultEnabled` and
`displayName` win; manifest `version` wins; `enabledPlugins` key uses entry name,
namespacing uses manifest name.

### K4. Marketplace metadata
Parse `owner`, `metadata`, top-level `description`; reserved official names refused
on `marketplace add` (`claude-plugins-official`, etc.).

### K5. Content hash excludes `.git`
`trust.plugin_content_hash` hashes `.git/`, so every `update` re-consents. Skip VCS
dirs and `.mcpb-cache/`. Changes every stored hash once: silent migration (spec
D15), re-record trusted plugins whose old-algorithm hash still matches; mismatch
revokes as usual.

### K6. Version pinning and update semantics
Manifest `version` set: `update` is a no-op until the version string changes (CC
semantics). Unset: track the ref head.

### K7. Read CC plugin settings (spec D13, in scope)
Read only the plugin keys, never anything else, from Claude Code's settings files:
`enabledPlugins`, `pluginConfigs`, `extraKnownMarketplaces`, `strictKnownMarketplaces`.
Files: `~/.claude/settings.json` (user), `<project>/.claude/settings.json` (project),
`<project>/.claude/settings.local.json` (local); precedence local > project > user.
Read-only. For CC-installed plugins, `enabledPlugins` seeds the default so a plugin
disabled in CC is not silently on in Ziro; Ziro state still wins once written.
One reader module (`plugins/cc_settings.py`) used by K7, K8, U1, D2.

### K8. Org marketplace settings (G7)
- `extraKnownMarketplaces` (from CC settings per K7, or Ziro's own config key): each
  entry is offered for registration. Interactive: one consent prompt listing the
  marketplaces to add. Headless or strict: not added, import note.
- `strictKnownMarketplaces`: when set, `marketplace add` and installs from any
  marketplace not on the list are refused (`Marketplace <name> is not allowed by
  strictKnownMarketplaces`). Enforced in `marketplace.py` and `installer.py`.
- Exact entry shapes fetched from `https://code.claude.com/docs/en/plugins/org` at
  PR 5 start.

### K9. Auto-update, public and private (G8)
- Marketplaces and installed plugins update automatically: after the first message of an interactive session (random delay up to 10 min, spec D59), in the
  background (never on the graph thread, never stdout), once per session, per-marketplace `autoUpdate` (default on only for
  `claude-plugins-official`, spec D59). Manual `ziro plugin update` unchanged.
- Respects K6: a pinned `version` updates only when the version string changes.
- Private repos: non-interactive git with the user's credential helpers and ssh-agent;
  Ziro reads no tokens itself (spec D59).
- An update changes the content hash, so a trusted plugin with code-running parts
  needs re-consent (D15); until then its dangerous components stay inert and the UI
  shows `update pending trust`.
- Failure (offline, auth) keeps the installed version and records a note; never blocks
  startup.

### K10. Marketplace entry rules (G10)
- Entry `hooks` load only as an inline object; a path or array in an entry gets the
  import error `hooks not yet supported in a marketplace entry` (CC wording).
- An entry whose `source` is the marketplace root and lists `skills` loads only those
  subdirectories; the default `skills/` is not scanned.

---

## PR 6: extras (in scope, spec D16 and section 8a)

- **X1 `bin/`**: append the plugin's `bin/` to PATH (after the user's entries, spec D53) for `shell:run_shell` while the
  plugin is active for the thread. Dangerous (`shell_exec` grant), trust-gated.
  Watch: the shell tool resolves bash once; PATH must be per-call env.
- **X2 output styles**: `output-styles/*.md` surface as selectable styles appended to
  the persona prompt; flavour mapping vs `/output-style` decided at PR 6 start.
- **X3 LSP servers**: moved to PR 8 (below).
- **X4 monitors**: background process per monitor, interactive only, trust-gated;
  could reuse durable background shells. Output must go through the UI store, never
  stdout (bg thread rule).
- **X5 themes**: CC theme JSON translated to Ziro `PaletteModel` (`ziro_cli/tui/theme.py`) where keys map;
  unmapped keys as import notes. **Workflows** (D21): parse `workflows/` and the
  `workflows` key (replaces the default), list scripts in `/plugins info`, import
  note `workflows are not supported in Ziro`. Not run.
- **X6 `.mcpb`/`.dxt` bundles**: extract to `<plugin>/.mcpb-cache/`, read manifest.
- **X7 root `SKILL.md`**: plugin with only a root `SKILL.md` and no `skills/` loads
  as one skill (folds into M1 if cheap).

## PR 7: validator

### L1. `ziro plugin validate <dir>`
Reuse the PR 1 parser in a strict mode that collects `import_errors` plus spec
warnings (unknown top-level field, non-kebab name, missing version/description/author,
unquoted `${CLAUDE_PLUGIN_ROOT}` in shell-form hooks, a root `CLAUDE.md`). Also:
- **Name rules:** non-empty, no spaces, `@`, `:`, path separators, control or bidi
  characters. Reserved (error): starts with `claude-`, `anthropic-`, `anthropics-`,
  `cc-plugin-`; is `claude`, `anthropic`, `anthropics`, `claude-code`, `claude-mods`;
  `official` beside `claude`/`anthropic`. Warning: `claude`/`anthropic`/`anthropics`
  as a whole word elsewhere. Case-insensitive, separator runs collapsed. CC messages
  verbatim.
- **MCP checks (G11):** error on an entry the loader would drop, a
  `${user_config.KEY}` naming an undeclared option, a remote `url` that is not an
  absolute URL; warning on `http://` or `ws://` to a non-loopback host and on a
  header value that looks like a literal credential.
- Validates a marketplace dir too (`marketplace.json`, entry names, `..` in sources). Exit codes:
0 pass, 1 errors, `--strict` turns warnings into failures. Standalone only (spec
D19), no `ziro config doctor` integration.

### L2. `--plugin-dir <path>` (G5)
`ziro --plugin-dir <path>` (repeatable; TUI, REPL and `-p`) loads a plugin folder for
that session only: not installed, not written to plugin state, scope `session`, id
`<name>@inline` (spec D60). Wins over an installed plugin with the same name for that session.
Trust is not skipped: code-running components still need consent, keyed by content
hash, so editing the plugin asks again. `/reload-plugins` re-reads it. Use case:
plugin authors testing before publishing.

---

## PR 8: LSP client (spec D17, section 8b)

### X3. Plugin LSP servers
New `ziro/lsp/`: strict `lspServers` / `.lsp.json` parse (PR 1 already reads them),
trust-gated `process_spawn`, lazy start per extension, stdio JSON-RPC on a dedicated
loop thread, `didOpen`/`didChange` after write/edit tools, `publishDiagnostics`
appended (capped) to the tool result, restart policy per config, `requestTimeout` (default 60000 ms), `/lsp` command and
TUI badge. Client library chosen at PR 8 start (`lsprotocol` + small client, or
`pygls`). Acceptance: pyright-lsp plugin, trusted, reports a type error in a Python
file the agent just edited, within the same turn.

---

## Cross-cutting rules for every PR

- Never raise out of import/discovery; record `import_errors` instead.
- Trust gate unchanged: anything that runs code (hooks, stdio MCP, `bin/`, monitors,
  exec commands) stays inert until `trust.plugin_dangerous_allowed`.
- New substitution/parsing helpers live in `ziro/plugins/`, not in callers.
- Re-run the impact scan (`python scripts/plugins_cc_scan.py`) after each PR and record the before/after
  counts in the PR body.
- Tests must not scan the real `~/.claude`: keep the conftest empty-registry seed;
  pass `claude_code_dir=` explicitly.

## Decisions (agreed 2026-10-02, see spec D1 to D20)

- Data dir: always Ziro-owned (D5).
- Trusted plugin command shell blocks run through the shell approval prompt with a
  `plugin command` chip (D11).
- Model aliases map to `planning` / `execution` / `fast_execution` tiers (D8).
- `keyring` is a hard dependency (D12).
- CC `enabledPlugins` / `pluginConfigs` read as defaults (D13).
- Silent trust hash migration (D15).
- Plugin agent tools only when the plugin is trusted (D7).
- Hook context cap per hook, default measured in PR 3 (D10, D20).
- All extras in scope, LSP as PR 8 (D16, D17).
- `command` source: ask first (D18).
- Validator standalone (D19).
- `create_agent(hooks=)` takes callables; `agent.events` channel with observing and
  deciding subscribers; code hooks before plugin hooks, `priority` deferred (D27-D30).
- One final PR to `master`, squash-merge into the branch. `master` may be merged into
  the branch deliberately (done once, 2026-10-18); child PRs then rebase on the new
  tip (D1).

Workflows: parsed and listed, not run; runtime is a later project if needed (D21).
