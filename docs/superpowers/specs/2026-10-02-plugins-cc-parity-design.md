# Claude Code plugin parity

Design. Written 2026-10-02 on `feat/plugins-cc-parity` (the integration branch for
this work, see section 9). Decisions D1 to D104 agreed (D33 to D104 closed 2026-10-18 for the unattended run, section 13) with the user 2026-10-02;
re-verified against the branch after the 2026-10-18 `master` merge (`6e6b520`). Fix-level detail lives in the companion plan
`docs/superpowers/plans/2026-10-02-plugins-cc-parity.md`; this spec fixes the
decisions, architecture and contracts that plan relies on.

Builds on Track J (F32 to F42, PR #43) and the plugin gate (#117). Reference spec:
`https://code.claude.com/docs/en/plugins-reference` and
`https://code.claude.com/docs/en/plugin-marketplaces`, read 2026-10-02.

## Goal

A Claude Code plugin behaves in Ziro the way it behaves in Claude Code, within
Ziro's trust model. Today Ziro reads the default plugin layout only, so plugins
that use the manifest, path variables, Claude Code hook output, or agent tool
restrictions load partly, load wrong, or load nothing.

Success, measured with `python scripts/plugins_cc_scan.py` against the 56 plugins
installed on the dev machine (baseline counts in the plan):

- Every component a plugin declares, by default layout or by manifest, is imported or
  shows a visible import error. Nothing is silently dropped.
- `${CLAUDE_PLUGIN_ROOT}`, `${CLAUDE_PLUGIN_DATA}`, `${CLAUDE_PROJECT_DIR}` resolve in
  every field the spec lists.
- A trusted plugin hook's decision and context take effect as they do in Claude Code.
- A plugin agent gets the tools its `tools:` list grants (mapped to Ziro names,
  capped by the parent's rights), or inherits the parent's rights when `tools:` is absent.
- No relaxation of trust: code-running components stay inert until trusted, and
  force-inert under `ZIRO_STRICT_SECURITY` or headless.
- Plugin LSP servers run and feed diagnostics into the session (pyright, typescript,
  csharp plugins installed locally).

## Non-goals

- Channels and mod `types`: parsed and reported, not run.
- Plugin evals (D26).
- Claude.ai / Cowork distribution rules, Anthropic directory listing fields.
- `prompt` and `agent` hook types in the first pass (none in local use).
- Writing Claude Code's own state files (`installed_plugins.json`, `settings.json`).
  Ziro reads them, never writes them.

## Decisions

| # | Decision | Choice |
|---|---|---|
| D1 | Integration model | One integration branch `feat/plugins-cc-parity`. Every PR targets it and is squash-merged. Exactly one PR lands on `master`: the final one, after all PRs are merged into the branch. `master` may be merged into the branch deliberately (done once, 2026-10-18, `6e6b520`); otherwise remaining conflicts are resolved in the final PR (section 9). |
| D2 | Where parsing lives | A new pure module `ziro/plugins/manifest.py` owns every spec rule (component keys, path rules, merge semantics). `import_claude_code.py` becomes a thin caller. The validator (PR 7) reuses it in strict mode. |
| D3 | Error handling | Import never raises. Every rejected path or entry becomes a string in `Plugin.import_errors`, worded like Claude Code's messages, shown in `/plugins info`, `ziro plugin info`, and the validator. |
| D4 | Variable substitution | One helper `ziro/plugins/vars.py::expand_plugin_vars`, applied at load time to Markdown bodies and at config-translation time to MCP and hook fields. Unknown `${...}` is left as is. Paths rendered with forward slashes. |
| D5 | Plugin data dir | Always Ziro-owned: `<USER_ROOT>/plugins/data/<sanitised-id>/`, for CC-installed and Ziro-installed plugins alike. Never Claude Code's folder, so the two tools never write the same files. Created lazily, removed on uninstall unless `keep_data`. |
| D6 | CC tool names | One bidirectional table `ziro/plugins/tool_map.py::CC_TOOL_MAP`. Used for agent `tools:` (A1), command `allowed-tools` (C2), hook matchers and hook stdin (H3). Unknown CC tool names map to nothing (fail closed). |
| D7 | Agent tools | Plugin agent `tools:` (comma string or list) maps through `CC_TOOL_MAP` into `core_tools`; `disallowedTools` subtracts. No `tools:` inherits the parent's rights, as in Claude Code. **Tools are handed over only when the plugin is trusted** (`trust.plugin_dangerous_allowed`); an untrusted plugin's agent spawns with no tools (prompt-only, today's behavior). The existing child ceilings stay the enforcement point, unchanged: `resolve_child_allowed` (request intersected with parent rights), then `subagents/ceiling.py::ceiling_withheld` (a HITL-gated parent's mutating tools withheld), then `registry.view`. |
| D8 | Model aliases | Map to Ziro's model tiers on the active provider: `opus` -> `planning`, `sonnet` -> `execution`, `haiku` -> `fast_execution`, via the existing tier tokens (`${PLANNING_MODEL}` etc., `ziro/llm/model_tiers.py::resolve_model_token`; tier names in `ziro/state/env_store.py::MODEL_TIERS`). `inherit`, a missing value, or an unknown value means no override. A full model id (`claude-...`) maps to the tier of its family. Provider always comes from the active provider, so the pair rule holds. Applies to agent and command `model`. |
| D9 | Hook output | Specs with `stdin="claude_code"` parse stdout with a Claude Code translator into `HookDecision`; native specs keep today's parser. Ziro policy is the ceiling: a hook `allow` never overrides a Ziro deny. |
| D10 | Hook context | `HookDecision` gains `context: str`; `session_start` and `pre_turn` outcomes inject it into the model context. Cap is **per hook**; the default is set in PR 3 from measured output of real trusted plugin hooks, not guessed. Never printed. |
| D11 | Shell blocks in commands | Trusted plugin: `` !`cmd` `` and ` ```! ` blocks run during expansion through `shell:run_shell` and the normal shell approval prompt, labelled with a `plugin command` chip. Untrusted plugin: stripped, as today. |
| D12 | Sensitive `userConfig` | `keyring` becomes a hard dependency of `ziro-core`; sensitive values live in the OS credential store only. A missing backend (headless Linux) refuses to store and leaves the value unset. Never plaintext. |
| D13 | Claude Code state | Read only plugin keys (`enabledPlugins`, `pluginConfigs`, `extraKnownMarketplaces`, `strictKnownMarketplaces`) from CC's user, project and local settings files (local > project > user), read-only, as defaults. Nothing else from CC settings is read. Ziro's own state wins once written. |
| D14 | Install id | Accept both `plugin@market` (Claude Code) and `market:plugin` (current). |
| D15 | Trust hash | Exclude `.git/` and `.mcpb-cache/`. Silent one-time migration: a trusted plugin whose old-algorithm hash still matches is re-recorded with the new hash; a mismatch revokes as usual. |
| D16 | Extras in scope | `bin/`, monitors, output styles, `.mcpb`/`.dxt` bundles, themes and LSP servers are all built in this project (PR 6, PR 8). |
| D17 | LSP | Ziro gains an LSP client (section 8b, PR 8). Plugin LSP servers are `process_spawn`, trust-gated. |
| D18 | `command` plugin source | Ask first: show the exact command, require a yes, then the normal consent manifest. Always refused when headless or under `ZIRO_STRICT_SECURITY`. |
| D19 | Validator | Standalone `ziro plugin validate` only; no `ziro config doctor` integration. |
| D20 | Hook cap granularity | Per hook (see D10). |
| D21 | Workflows | Not run. `workflows/*.js` and the `workflows` manifest key are parsed and listed in `/plugins info` with the import note `workflows are not supported in Ziro`. A JS workflow runtime is a separate project, started only if a real plugin needs it (decided 2026-10-18). |
| D22 | `ws` MCP | Maps to Ziro's `websocket` transport (live round-trip verified 2026-10-18). A plugin `ws` server with `headers` is refused with an import error: the SDK websocket client cannot send headers, and connecting unauthenticated is worse than not connecting. Kept as is (option b, 2026-10-18): no custom websocket transport. Known risk: `mcp` 2.x removed `mcp.client.websocket` entirely (verified on 2.3.0), so Ziro's whole `websocket` transport breaks at that upgrade; handled by whoever does the bump. |
| D23 | `--plugin-dir` | Session-only load of a plugin folder for testing (PR 7, L2). Trust still applies, keyed by content hash. |
| D24 | Org marketplaces | `extraKnownMarketplaces` offered for registration with one consent prompt (never headless); `strictKnownMarketplaces` enforced on add and install (PR 5, K8). |
| D25 | Auto-update | Marketplaces and plugins, public and private, update in the background, throttled, version pins honored, tokens never persisted; an update that changes a trusted plugin's hash needs re-consent before its code runs again (PR 5, K9). |
| D26 | Plugin evals | Out of scope (`experimental.evals`, `claude plugin eval`). |
| D27 | Code hooks | `create_agent(hooks=[...])` also takes Python callables (`Hook(event, matcher, fn)`, sync or async), not only dotted-path `HookSpec`s. Same decision verbs. Built in PR 3. |
| D28 | Events channel | `agent.events`: every lifecycle event is published to host subscribers, through `subscribe(fn, ...)` and `async for ev in agent.events.stream(...)`. One channel carries native, code and plugin hook activity. Built in PR 3. |
| D29 | Deciding subscribers | A subscriber may decide (`subscribe(fn, decide=True)`): the graph waits for its verdict, bounded by a per-subscriber timeout; timeout or error falls back to its `on_error` (default `allow`). Default subscribers only observe and never block a turn. |
| D30 | Order | Code hooks and deciding subscribers run before plugin hooks; a deny stops the chain. A `priority` field for cases where a plugin hook must run first is deferred (section 12). Ziro permission policy stays the ceiling. |
| D31 | `headersHelper` | Supported for plugin `http`/`sse` servers with CC semantics; trust-gated as `shell_exec`; fails closed (plan V5). |
| D32 | Skills under `#` | Plugin skills run from the `#` plugin palette as `#<plugin>:<skill>`, hidden when `user-invocable: false`; `/` unchanged (plan C0). |

## 1. Architecture

```
~/.claude/plugins/installed_plugins.json      <proj>/.ziro/plugins, ~/.ziro/plugins
                 \                                  /
                  discovery.discover_plugins (unchanged entry point)
                                  |
                  import_claude_code(plugin_dir, source, scope)
                                  |
               manifest.load_manifest(plugin_dir) -> RawManifest
               manifest.resolve_components(plugin_dir, RawManifest, entry=None)
                    -> list[PluginComponent], import_errors
                                  |
                              Plugin (model, extended)
                                  |
     +-----------------+----------+-----------+-----------------+
  skills roots        agents               commands         MCP / hooks
  owner map           agent_profiles       prompt_macros    discovery._cc_mcp_to_server
  sources/defaults    (AgentDefinition)    + vars           discovery.enabled_plugin_hook_specs
  + vars              + tool_map, vars                      + vars, tool_map
                      subagents/ceiling                     hooks.callables (CC translator)
                                                            context/ `hooks` provider
```

New modules, all under `ziro/plugins/`, import-light (stdlib, pydantic, yaml), no
graph imports:

| Module | Owns |
|---|---|
| `manifest.py` | manifest load, component key resolution, path rules, merge semantics, marketplace-entry merge (`strict`) |
| `vars.py` | `expand_plugin_vars`, `plugin_data_dir`, id sanitising |
| `tool_map.py` | `CC_TOOL_MAP`, `cc_to_ziro(names)`, `ziro_to_cc(name)`, `cc_tool_input(name, args)` |
| `user_config.py` (PR 4) | schema parse, storage, lookup |

## 2. Data model (`ziro/plugins/models.py`)

Additive only. Existing fields keep meaning; `id` stays the namespacing key.

```python
ComponentKind = Literal["skill", "agent", "command", "hook", "mcp_server",
                        "lsp_server", "output_style", "monitor"]

class Plugin(BaseModel):
    ...existing...
    display_name: str = ""
    author: str = ""            # author.name when the manifest gives an object
    author_email: str = ""
    author_url: str = ""
    license: str = ""
    keywords: list[str] = []
    repository: str = ""
    default_enabled: bool = True
    dependencies: list[PluginDependency] = []
    user_config_schema: dict[str, UserConfigOption] = {}
    settings: dict[str, str] = {}         # agent, subagentStatusLine only
    has_bin: bool = False
    import_errors: list[str] = []
```

`PluginComponent.payload` gains, by kind:

| Kind | New payload keys |
|---|---|
| skill | `root` (the directory that holds `<name>/`, or the skill dir itself), `origin` |
| agent | `origin` |
| command | `argument_hint`, `model`, `allowed_tools`, `disable_model_invocation`, `origin` (`default`, `manifest-path`, `manifest-map`) |
| hook | `hook_type`, `args` (exec form), `timeout`, `shell`, `origin` |
| mcp_server | `origin` (file name or `plugin.json`) |

`HookDecision` (in `ziro/hooks/models.py`) gains `context: str = ""`; `HookOutcome`
gains `context_text: str = ""` (concatenated in hook order). Defaults keep every
native hook byte-identical.

## 3. Manifest resolution (`manifest.py`)

### 3.1 Component keys

Implements the spec table exactly:

| Key | Shapes | With the default location |
|---|---|---|
| `skills` | path, list of paths, `"."` | adds to `skills/` |
| `commands` | path, list of paths (file or dir), object map `name -> {source or content, description, argumentHint, model, allowedTools}` | replaces `commands/` |
| `agents` | path, list of `.md` file paths | replaces `agents/` |
| `hooks` | `.json` path (with `hooks` wrapper), inline event map, list of either | merges after `hooks/hooks.json` |
| `mcpServers` | `.json` path, inline map, `.mcpb`/`.dxt` path or URL, list | merges after `.mcp.json`, later name wins |
| `lspServers` | `.json` path, inline map, list | merges after `.lsp.json` (parsed, not run) |
| `outputStyles` | path, list | replaces `output-styles/` (parsed, see X2) |
| `experimental.monitors` | `.json` path or inline list | default `monitors/monitors.json` (parsed, see X4) |

A default folder ignored because its replacing key is set produces the import note
`Default <folder>/ folder is ignored because the manifest sets "<key>"`, unless the key
points inside that folder.

### 3.2 Path rules

`resolve_path(plugin_dir, rel, *, key) -> Path | None`:

1. Must start with `./` (exceptions: `skills: "."`, `mcpServers` https bundle URL).
2. The rest passes `ziro/sources/base.py::check_rel_path` (no `..` or empty segment,
   no absolute path, backslash or drive colon). That check is lexical only, hence 3.
3. `(plugin_dir / rel).resolve()` must be inside `plugin_dir.resolve()` (catches symlinks).
4. Must exist.

Failure appends `<key> path escapes plugin directory: <rel>` or
`<key> path not found: <rel>` and skips the entry.

### 3.3 Tolerances kept from today

- No manifest: default layout, name from the install key or directory.
- `.mcp.json` without the `mcpServers` wrapper is accepted when every top-level
  value is an object with `command` or `url` (playwright ships this; Claude Code
  loads it).
- Nested `agents/` and `commands/` subfolders: recursive scan; the relative path
  joined with `:` is the component name. Separator confirmed against the components
  page before coding.
- Plugin with a root `SKILL.md`, no `skills/`, no `skills` key: one skill. Single-skill
  dirs (this case, and a declared dir that holds `SKILL.md`) surface through an explicit
  `skill_id -> dir` map consulted by `sources/defaults.py::ZiroDefaults` and the skill
  loader, never by exposing the parent dir as a root (that would surface undeclared
  siblings).

### 3.4 Marketplace entry merge (PR 5)

`resolve_components(plugin_dir, manifest, entry=...)` applies `strict` exactly as the
spec states: no manifest means the entry is the manifest; `strict` true appends entry
components and replaces hook matchers per event; `strict: false` with entry components
is a conflict and the plugin loads with only an import error. Precedence: entry wins
`defaultEnabled` and `displayName`, manifest wins `version`.

## 4. Variables (`vars.py`)

```python
def expand_plugin_vars(text: str, *, plugin_root: Path, plugin_id: str,
                       project_dir: Path | None, user_config: Mapping[str, str] | None = None,
                       allow_sensitive: bool = False) -> str
def plugin_data_dir(plugin_id: str) -> Path   # D5, <USER_ROOT>/plugins/data/<id>, lazy mkdir
```

| Target | Fields expanded | Env exported |
|---|---|---|
| Skill, agent, command Markdown | body | n/a |
| MCP stdio | `command`, `args`, `env` | `CLAUDE_PLUGIN_ROOT`, `CLAUDE_PLUGIN_DATA` |
| MCP http/sse | `url`, `headers` | n/a |
| Hook command | `command`, `args` | `CLAUDE_PLUGIN_ROOT`, `CLAUDE_PLUGIN_DATA`, `CLAUDE_PROJECT_DIR`, `CLAUDE_PLUGIN_OPTION_<KEY>` |

`${user_config.KEY}` (PR 4) expands in MCP config, exec-form hook `args`, and Markdown
(non-sensitive only; sensitive becomes `<sensitive:KEY>`). It is rejected, with an
import error, in shell-form hook commands and monitor commands.

Markdown expansion runs at the read site per kind: plugin-origin skill bodies in
`sources/defaults.py::ZiroDefaults.read()` (plus any separate body read in
`rag/retriever.py::load_skill_ref` and `context/skills.py`), the persona body of the
`AgentDefinition` built for plugin-origin entries of `_subagent_md_entries`, and
`enabled_plugin_command_specs`. Native skills and agents are never expanded.

## 5. Agents and commands

### 5.1 Current defect (verified in code while writing this spec)

`AgentProfile.load_tool_policy` builds `core_tools` from
`_fm_list(fm, "tools") + _fm_list(fm, "namespaces")`. `_fm_list` returns `[]` for a
non-list value, and Claude Code writes `tools: Glob, Grep, Read` as a comma string, so
the request is empty (re-verified 2026-10-18; before the merge the string was split
into characters, same outcome).
The orchestrator then builds the child on `registry.view(requested & parent_rights)`
(`subagents/orchestrator.py::resolve_child_allowed`, `get_child_graph`), so the child
gets an empty registry: no core tools and nothing to discover. A plugin agent with no
`tools:` key also requests nothing and gets nothing, where Claude Code means "inherit
everything". Net effect: every plugin agent spawns toolless.

There is no permission-widening gap: the view is the ceiling and deferred search runs
against it. The fix must keep it that way.

### 5.2 Fix (D6, D7)

- Plugin agents only (native `*.agent.md` unchanged): parse `tools` as comma string or
  list, map with `cc_to_ziro`, drop unknown names, subtract `disallowedTools`. Result
  is `core_tools`.
- `tools:` absent: request the parent's full rights. Mechanism: a sentinel on the
  plugin profile (`inherit_tools=True`) that `resolve_child_allowed` treats as
  "request = parent_rights". Native agents never set it.
- `mcp__<server>__<tool>` names map to the plugin's namespaced MCP tool.
- Trust gate: when the owning plugin is not trusted, the plugin profile requests no
  tools at all (today's toolless behavior), whatever `tools:` says.
- Enforcement unchanged: `resolve_child_allowed` intersection, `ceiling_withheld`,
  `registry.view`. A HITL-gated parent still cannot hand a child more than it holds,
  and an inheriting child under such a parent still loses `shell:*` and `fs_write:*`.
- The parse lives in a plugin-only branch; `_fm_list` stays as is for native agents.

### 5.3 Model (D8)

`subagent_profile` (`core/agent_profiles.py`) stops copying `model` raw for
plugin-origin agents. It rewrites the value to a tier token, and the existing subagent model path resolves the token against the active
provider:

| Claude Code `model` | Written as | Resolves to |
|---|---|---|
| `opus`, `claude-opus-*` | `${PLANNING_MODEL}` | `<PROVIDER>_PLANNING_MODEL`, else `<PROVIDER>_MODEL` |
| `sonnet`, `claude-sonnet-*` | `${EXECUTION_MODEL}` | `<PROVIDER>_EXECUTION_MODEL`, else `<PROVIDER>_MODEL` |
| `haiku`, `claude-haiku-*` | `${FAST_EXECUTION_MODEL}` | `<PROVIDER>_FAST_EXECUTION_MODEL`, else `<PROVIDER>_MODEL` |
| `inherit`, missing, anything else | `None` | parent's pair |

`provider` stays `None` (active provider), so model and provider resolve as one pair.
The alias table lives in `ziro/plugins/model_map.py`, keyed by `MODEL_TIERS` names so a
renamed tier fails at import.

### 5.4 Commands

Object-map commands register like file commands. `argument-hint` feeds slash
suggestions. `allowed-tools` is parsed, mapped, shown in `/plugins info`, and recorded
as a `permission_widen` grant in the consent manifest; it auto-approves nothing (Ziro
has no per-macro permission scope; out of scope here). `model` uses the D8 table.

### 5.5 Shell blocks (D11)

- Untrusted plugin: blocks stripped as today (`discovery._strip_shell_blocks`).
- Trusted plugin: at expansion time, each block runs in order through
  `shell:run_shell` with the same HITL approval as a model-issued shell call. The
  approval prompt shows a `plugin command` chip plus the plugin id. Output replaces
  the block in the expanded prompt (Claude Code semantics). A denied or failed block
  aborts the macro with a visible message; the turn does not start.
- `$ARGUMENTS` inside a block is shell-quoted before substitution.
- Expansion runs on the UI side before the turn starts, so the approval prompt is a
  normal modal, not a graph-thread interrupt. It completes before submit, so the
  graph's `expand_refs` node sees the final text; `@` in block output is escaped
  (output is data, not a user reference), confirmed at PR 2.

## 6. Hooks

### 6.1 Translator (D9)

`hooks/callables.py::_cc_decision(event, proc) -> HookDecision`, used when
`spec.stdin == "claude_code"`:

| Claude Code output | Ziro decision |
|---|---|
| exit 0, no JSON | allow; stdout becomes `context` for SessionStart and UserPromptSubmit |
| exit 2 | deny with stderr; for Stop/SubagentStop: continue the turn with stderr fed back |
| `continue: false` | interrupt with `stopReason` |
| `decision: "block"` | deny with `reason` (event-specific meaning as above) |
| `hookSpecificOutput.permissionDecision` | `deny` deny, `ask` interrupt into HITL, `allow` allow (never past a Ziro deny) |
| `hookSpecificOutput.updatedInput` | modify `tool_args` |
| `additionalContext`, `systemMessage` | `context` |
| other exit code | `spec.on_error` (plugins: allow) |

Field list frozen as read on 2026-10-18 (D42 to D51, D78, D79).

A Stop hook that forces continuation routes back to `agent` before `output_guard`
and `memory_post`, so background memory extraction (#148) runs only on the real end
of a turn.

### 6.2 Context injection (D10)

`graph/nodes.py::agent_node` currently fires `session_start` and `pre_turn` and
discards the result. Since #147 the seam AGENTS.md uses is the context channel
(`ziro/context/`): providers snapshot into the `context` node, which runs before
`agent`. So the two hook events move out of `agent_node` into a `hooks`
`ContextProvider` (ordered after `agents_md`) that runs them and returns
`context_text` as its snapshot; firing them in `agent_node` would land the text one
turn late. A `UserPromptSubmit` block from that provider must still stop the turn
before the model call (existing interrupt path). Whether the channel's diff-on-version
rule or a per-turn re-send matches CC best is closed by D47. Cap: per hook (D20), truncation
marked. PR 3 first measures every trusted local plugin hook's output per event (seen
in this session: caveman about 2 KB, ponytail about 4 KB, claude-mem about 8 KB,
remember about 10 KB, which Claude Code itself truncated) and sets the default from
that; the knob is `hooks.max_context_chars_per_hook`. Runs on the graph background thread, so it returns
data only and never writes stdout or stderr.

### 6.3 Matchers and stdin (D6)

For Claude Code specs: the Ziro tool name maps to its CC name with `ziro_to_cc`; the
matcher is a full-match regex (`*` or empty means all). The stdin carries the CC name,
a CC-shaped `tool_input` (`cc_tool_input`), and the common fields `session_id`
(thread id), `cwd`, `hook_event_name`, `permission_mode`, plus per-event fields
(`prompt`, `source`, `stop_hook_active`). Tools with no CC equivalent keep the Ziro
name and match only `*`.

SessionStart `source` (`startup`, `resume`, `clear`, `compact`) is computed at the
call site and matched against the entry matcher.

### 6.4 Coverage

Event map extended only where Ziro has a real equivalent (candidates:
`PostToolUseFailure`, `PermissionRequest`, `SubagentStart`); others stay skipped with
an import note. Exec form (`args`) runs argv directly with per-argument expansion.
`http` hooks POST the stdin JSON under the same trust gate. Hook `timeout` and
`shell: "powershell"` honored.

### 6.5 Code hooks and the events channel (D27 to D30)

```python
agent = create_agent(hooks=[Hook(HookEvent.pre_tool, matcher="shell:*", fn=guard)])
off = agent.events.subscribe(audit, events={HookEvent.post_tool})           # observe
agent.events.subscribe(approve, events={HookEvent.pre_tool}, decide=True,   # decide
                       timeout_s=5.0, on_error="deny")
async for ev in agent.events.stream(events={HookEvent.post_turn}): ...
```

- **Payload:** typed `LifecycleEvent` (frozen): `event`, `thread_id`, `agent_id`,
  `depth`, `parent_id`, `tool_name`, redacted `tool_args`, `result_preview`,
  `decision` (verb, reason, decided by `native|code|subscriber|plugin:<id>`), `ts`.
  Deciding subscribers receive the pre-decision event and return `HookDecision | None`.
- **Coverage:** every `HookEvent`, published whether or not any hook is registered;
  the runner's no-op fast path skips only hook invocation, never publication when a
  subscriber exists. Subagent events reach the parent's channel tagged `depth` and
  `parent_id`.
- **Chain per event:** code hooks, then deciding subscribers (registration order),
  then plugin hooks, then native YAML hooks keep their current slot ahead of plugins.
  Observers are notified after the final decision.
- **Threading:** the graph runs on a background thread. Observers are delivered
  through a thread-safe bounded queue onto the host's loop (drops counted on
  `agent.events.dropped`); the graph never waits on them. A deciding subscriber is
  awaited from the graph thread with `run_coroutine_threadsafe(...).result(timeout)`
  on the host loop (sync `fn` runs inline); it must not be the loop that is driving
  the turn, which the channel detects and refuses at subscribe time. No stdout or
  stderr from the graph thread.
- **Unsubscribe:** `subscribe` returns a callable; `stream()` unsubscribes on exit.
- **Security:** a subscriber `allow` never overrides a Ziro permission deny. Args are
  redacted with the same redactor the TUI tool cards use.

## 7. User config, dependencies, defaults (PR 4)

- `userConfig`: strict schema parse; non-sensitive values in
  `<USER_ROOT>/plugins/config.json`, sensitive in the OS credential store via
  `keyring` (D12, hard dependency); CC `pluginConfigs` read as
  defaults (D13). Prompt on enable in TUI, REPL, and `ziro plugin config <id>`.
  Headless never prompts; a component that needs a missing required value stays off
  with an import note.
- `dependencies`: resolved in `effective_active_ids` before the gate. Enabling a
  plugin enables its deps; a missing dep keeps the dependent off. The gate still wins.
- `defaultEnabled`: replaces the hardcoded `True` fallback in `effective_active_ids`;
  CC `enabledPlugins` (D13) sits between Ziro global state and `defaultEnabled`.
  Order: thread override, Ziro global state, CC `enabledPlugins`, `defaultEnabled`.
- `settings.agent`: sets the active persona while the plugin is on, only when it names
  a surfaced plugin agent.

## 8. Marketplace and installer (PR 5)

Sources: add `url`, `git-subdir`, `archive` (https, size cap, zip-slip guard), `npm`,
and `command` per D18 (ask first: exact command shown, explicit yes, then consent;
refused headless or strict). `ref` and `sha` on every git kind (sha uses a non-shallow fetch).
Install ids per D14. Entry merge per section 3.4 (entry `hooks` inline only; a
marketplace-root entry listing `skills` loads only those). Org settings per D24,
auto-update per D25. Reserved official marketplace names
refused on add. Trust hash per D15. Manifest `version` pins updates.

## 8a. Extras (PR 6)

All trust-gated where they run code; all inert when untrusted or strict.

- **`bin/`**: while the plugin is active for the thread and trusted, its `bin/` is
  prepended to `PATH` in the per-call env of `shell:run_shell` (not process-wide).
- **Monitors**: each entry runs as a durable background shell (reuse the background
  execution machinery), interactive sessions only. Output lines become notifications
  through the UI store, never stdout. `when: on-skill-invoke:<skill>` starts it on the
  first `load_skill_ref` of that plugin skill.
- **Output styles**: `output-styles/*.md` (frontmatter + body) surface as selectable
  styles; the body is appended to the persona prompt while selected. Mapping onto
  flavours or a separate `/output-style` command: closed by D54 (`/output-style`).
- **`.mcpb`/`.dxt` bundles**: extracted to `<plugin>/.mcpb-cache/` (zip-slip guard,
  size cap), bundle manifest translated to a server config, then handled like any
  plugin MCP server. A URL bundle downloads once; its hash joins the trust hash.
- **Themes**: CC theme JSON translated into Ziro `PaletteModel` where the keys map;
  unmapped keys reported as import notes.
- **Workflows**: parsed and listed, not run (D21).

## 8b. LSP client (PR 8)

New subsystem `ziro/lsp/`. Plugin `lspServers` / `.lsp.json` configs (strict schema,
section 3.1) become servers; each is `process_spawn`, so it runs only for trusted,
active plugins.

- **Lifecycle**: lazy start on the first file touched whose extension is in
  `extensionToLanguage`; `initialize` with `initializationOptions`, then
  `workspace/didChangeConfiguration` with `settings`; `startupTimeout`,
  `shutdownTimeout`, `restartOnCrash`, `maxRestarts` honored. Stdio transport only
  (Claude Code runs `socket` as stdio too). One server per (plugin, server, workspace).
- **Document sync**: after a successful write/edit tool call (`post_tool`), send
  `didOpen`/`didChange` for the file, wait for `publishDiagnostics` with a short bound.
- **Diagnostics into context** (`diagnostics: true`, default): errors and warnings for
  the edited file are appended to that tool result, capped, so the model sees them on
  the next round. No stdout from the graph thread.
- **Threading**: servers live on a dedicated asyncio loop thread (like MCP), never the
  TUI thread.
- **UI**: `/lsp` lists servers, state, restart count; TUI side pane shows a badge.
- **Dependencies**: closed by D57 (`lsprotocol` types plus a small Ziro client); options were `lsprotocol` types + a small
  JSON-RPC client, or `pygls`'s client; recorded in the PR 8 plan.

## 9. Branch and PR workflow (stacked, decided 2026-10-18)

- **Integration branch:** `feat/plugins-cc-parity` (pushed to `origin`), created
  from `master` @ `542a0f1`, with `master` @ `2c34c55` merged in on 2026-10-18
  (`6e6b520`, intentional). It carries this spec, the plan, the per-PR implementation
  plans, the runbook and `scripts/plugins_cc_scan.py`.
- **Stacked PRs.** The unattended run builds eight PRs as a stack, each branch cut
  from the previous one:

  | PR | Branch | Branches from and PR base |
  |---|---|---|
  | 1 | `feat/plugins-cc-1-manifest` | `feat/plugins-cc-parity` |
  | 2 | `feat/plugins-cc-2-agents-commands` | PR 1 branch |
  | 3 | `feat/plugins-cc-3-hooks` | PR 2 branch |
  | 4 | `feat/plugins-cc-4-user-config` | PR 3 branch |
  | 5 | `feat/plugins-cc-5-marketplace` | PR 4 branch |
  | 6 | `feat/plugins-cc-6-extras` | PR 5 branch |
  | 7 | `feat/plugins-cc-7-validator` | PR 6 branch |
  | 8 | `feat/plugins-cc-8-lsp` | PR 7 branch |

  The run pushes each branch and opens its PR with `gh pr create --base <PR base>`.
  It never merges a PR, never pushes to `feat/plugins-cc-parity`, never touches
  `master`, never force-pushes.
- **Merging (user, after review):** bottom-up, squash. After PR k is squash-merged
  into `feat/plugins-cc-parity`, retarget PR k+1 to `feat/plugins-cc-parity` and
  rebase it with `git rebase --onto feat/plugins-cc-parity <PR k branch> <PR k+1
  branch>` (its old base still holds PR k's unsquashed commits).
- **Syncing with `master`:** only as a deliberate merge into the integration branch,
  decided by the user; done once on 2026-10-18.
- **Finish:** exactly one PR from `feat/plugins-cc-parity` to `master`, after PR 1 to
  8 are merged into it. Nothing else from this project lands on `master`.
- **Per PR gates:** TDD; `uv run mypy .` green; full suite `-n 4` (never `-n auto`);
  impact scan before and after against the server's real `~/.claude/plugins`, counts in the PR body;
  AGENTS.md "Plugins" section updated; no em-dashes in user-facing text; ASCII-only
  console output.

## 10. Testing

- Unit tests per manifest shape and path rule, built from tmp fixture plugins, never
  the real `~/.claude` (keep the conftest empty-registry seed; pass
  `claude_code_dir=` explicitly).
- Golden fixtures copied in shape (not content) from real plugins: caveman (manifest
  hooks), playwright (flat `.mcp.json`), telegram (root var in MCP args),
  feature-dev (agent `tools:` + `model:`), desktop-commander (inline MCP, extra skills).
- Security tests: path traversal and symlink escape rejected; read-only plugin agent's
  child registry holds only its mapped tools; inherit never exceeds parent rights; hook `allow` cannot
  override a Ziro deny; untrusted plugin still runs no hook and spawns no stdio MCP;
  `${user_config.*}` in a shell-form hook is refused.
- Threading: context injection test asserts nothing is written to stdout or stderr.

## 11. Risks

| Risk | Mitigation |
|---|---|
| Inheriting parent rights gives plugin agents more tools than today (today: none) | capped by parent rights, same ceiling as native agents; spawn still gated per thread |
| Hook context bloats every turn (caveman, claude-mem inject large text) | per-hook cap from measured data (D10); `/plugins disable` per thread |
| Translator misreads a hook and blocks turns | plugin hooks keep `on_error="allow"`; deny only on explicit exit 2 / block fields |
| Separate data dir: a plugin installed in both tools installs its dependencies twice and keeps separate state | accepted (D5); isolation preferred over sharing |
| Conflict resolution against `master` | deliberate merges into the branch (D1), the rest in the final PR; keep changes inside `ziro/plugins/`, `hooks/`, new `lsp/` to shrink the surface. Since the 2026-10-18 merge the plan also touches `sources/defaults.py`, `subagents/`, `context/` and `graph/nodes.py`, which `master` is actively changing |
| LSP servers are long-lived processes per workspace | trust-gated, lazy start, `shutdownTimeout`, shut down with the session |
| Trust rehash migration revokes trust unexpectedly | migrate only when the old-algorithm hash still matches |
| Spec drift (Claude Code ships fast) | re-read the reference at each PR start; validator warns on unknown fields |

## 12. Open items

None. Every item that was "decided at PR start" is closed in section 13, and section
14 fixes the cross-PR interfaces. The runner does not re-read the Claude Code docs:
the facts below are frozen as read on 2026-10-18. Where section 13 or 14 disagrees
with earlier wording in this spec or the plan, sections 13 and 14 win.

Explicit non-goals (decided, not deferred): JS workflows runtime (D21), plugin
evals (D26), mods and `types`, channels runtime, `agent` hook type, CC managed and
server-managed settings, claude.ai synced plugins (`@synced`), seed directories
(`CLAUDE_CODE_PLUGIN_SEED_DIR`), plugin relevance suggestions, the redaction seam (own project), hook `priority`
(D30, add when a plugin needs it), a CC-format transcript file.

## 13. Decisions closed 2026-10-18 (D33 to D60)

### 13.1 Skills and commands

| # | Decision |
|---|---|
| D33 | **Skill and command frontmatter** (G2). Commands take the same frontmatter as skills (CC). Honored: `name` (replaces the last name segment), `description`, `when_to_use` (appended to the description for search and catalog, combined cap 1,536 chars), `argument-hint` (shown in the `#` palette), `arguments` (names for `$name`), `disable-model-invocation: true` (never offered to the model: excluded from `search_skills`, the skills catalog and `load_skill_ref`; `#` still runs it), `user-invocable: false` (hidden from `#`; the model can still load it), `allowed-tools` (mapped through `CC_TOOL_MAP`, shown in `/plugins info`, recorded as a `permission_widen` consent grant, auto-approves nothing), `disallowed-tools`, `model` (tier map, D8), `effort` (D41), `context: fork` with `agent` and `background`, `hooks` (with `once`), `shell` (`bash` or `powershell` for shell blocks). Parsed and ignored silently: `metadata`, `license`, `compatibility`. Parsed and ignored with an import note: `paths` (Ziro has no file-activity signal to gate on). |
| D34 | **Inline vs fork.** A skill runs inline (its body becomes the turn prompt when run from `#`, or a tool result when the model loads it) unless `context: fork`. Inline runs ignore `model`, `effort` and `disallowed-tools` (Ziro has no per-skill tool or model scope inside a turn); `/plugins info` says so. `context: fork` runs the substituted body as a subagent task through the existing spawn path: `agent` names the child (a plugin or native subagent id; absent means the generic child built from the parent profile), `model` and `effort` apply to that child, `disallowed-tools` subtracts from the child's request, the spawn ceilings apply, `background: false` waits for the result, default `true` runs it as a background subagent. |
| D35 | **Skill hooks.** A skill's `hooks` register when the skill first runs in a thread and stay for that thread; `once: true` removes a hook after its first success. Trust-gated like plugin hooks (inert when untrusted). Allowed events: the plugin hook set (D42). |
| D36 | **Substitutions** in skill and command bodies: `$ARGUMENTS` (all args; when no placeholder consumes them they are appended as `ARGUMENTS: <value>`), `$ARGUMENTS[N]`, `$N`, `$name` (from `arguments`, positional), `${CLAUDE_SKILL_DIR}`, `${CLAUDE_SESSION_ID}` (thread id), `${CLAUDE_EFFORT}` (effective effort or empty), `${CLAUDE_PROJECT_DIR}`, `${CLAUDE_PLUGIN_ROOT}`, `${CLAUDE_PLUGIN_DATA}`; a backslash before `$` escapes it. Arguments split shell-style (`shlex.split`, POSIX mode; on a parse error the whole string is one argument). |
| D37 | **`#` palette naming and clashes** (replaces the C0 clash rule). Plugin skills appear as `#<plugin>:<name>`; commands as `#<plugin>:<file>` with subfolders as extra `:` segments (`commands/db/migrate.md` is `#<plugin>:db:migrate`). A frontmatter `name` that already starts with the plugin prefix is not prefixed again. When a skill and a command of one plugin resolve to the same name, the **skill wins** (CC: skills supersede commands) and the command gets the import note `command "<name>" is shadowed by a skill of the same name`. |
| D38 | **Shell blocks in skills** follow D11 (trusted plugin only, `shell:run_shell` with approval and the `plugin command` chip; untrusted stripped) and use the frontmatter `shell`. Every `@` in block output is escaped as `\@` before `expand_refs` sees the text: output is data, not a reference. |

### 13.2 Agents

| # | Decision |
|---|---|
| D39 | **Plugin agent naming:** `<plugin>:<subfolders...>:<name>`, with `name` from frontmatter or the file stem; files listed by the manifest `agents` key load without subfolder segments. |
| D40 | **Plugin agent frontmatter.** Honored: `name`, `description`, `tools`, `disallowedTools`, `model` (`opus` and `fable` to `planning`, `sonnet` to `execution`, `haiku` to `fast_execution`, full ids by family, `inherit` or unknown means no override), `effort` (D41), `maxTurns` (the child's `hard_tool_round_budget`), `skills` (preloaded into the child's first turn, first 32 names), `background: true` (forces a background spawn), `color` (TUI badge, one of the CC eight), `omitClaudeMd: true` (the child skips the `agents_md` context provider). Ignored for plugin agents, never honored (CC rule): `permissionMode`, `hooks`, `mcpServers`, `initialPrompt`. Ignored with an import note: `isolation`, `memory`, `autoCompactWindow`, `experimental`. Frontmatter that fails to parse: the agent still loads, named after the file, description `Agent from <plugin> plugin`, every field ignored. In `tools`, `Agent` and `Task` (any form, parentheses ignored) map to `subagent:*`; `AskUserQuestion`, `EnterPlanMode`, `ExitPlanMode`, `ScheduleWakeup` and `Workflow` are always dropped. |
| D41 | **Effort map** (CC to Ziro `VALID_REASONING_EFFORTS`): `low` to `low`, `medium` to `medium`; `high`, `xhigh`, `max` to `high`; anything else means no override. |

### 13.3 Hooks (supersedes plan H1 to H6 where they differ)

| # | Decision |
|---|---|
| D42 | **Event map.** `SessionStart` to `session_start`; `UserPromptSubmit` to `pre_turn`; `PreToolUse` to `pre_tool`; `PostToolUse` to `post_tool` (successful results only); `PostToolUseFailure` to `post_tool` (error results only); `Stop` to `post_turn`; `SubagentStart` to a new `HookEvent.subagent_start`; `SubagentStop` to `subagent_stop`; `PreCompact` to `pre_compact`; `PostCompact` to a new `HookEvent.post_compact`; `Notification` to `notification`; `SessionEnd` to `session_end`; `PermissionRequest` to a new `HookEvent.permission_request`, fired before a HITL approval prompt, whose `decision.behavior` `allow` or `deny` answers the prompt (a Ziro deny policy still wins). Every other CC event is skipped with the import note `hook event <Event> is not supported in Ziro` (D78 adds 11 more events; D80 lists the 9 that stay unsupported). |
| D43 | **Matcher semantics (CC, exact):** `*`, empty or absent matches all; a matcher made only of letters, digits, `_`, `-`, space, `,` and `|` is an exact name or a `|`/`,` separated list; anything else is an unanchored regex (`re.search`). Tool events match the CC tool name from `ziro_to_cc`; MCP tools as `mcp__<server>__<tool>`, plugin MCP servers as `mcp__plugin_<plugin>_<server>__<tool>`. SessionStart sources: `startup`, `resume`, `clear`, `compact`. PreCompact and PostCompact: `manual` or `auto`. SubagentStart and SubagentStop: the agent id. Notification: the CC type (`permission_prompt` for a HITL prompt). Events without matcher support ignore the matcher. |
| D44 | **Exit codes and output (CC table).** Exit 2 blocks on `PreToolUse`, `UserPromptSubmit`, `PreCompact`, and on `Stop`/`SubagentStop` continues the conversation with stderr fed back; on `PostToolUse`/`PostToolUseFailure` stderr is fed to the model without blocking; on `SessionStart`, `SubagentStart`, `SessionEnd`, `PostCompact` stderr is shown to the user only; ignored on `PermissionRequest` and `Notification`. Other non-zero exits are non-blocking errors with a `<hook name> hook error` notice. JSON is parsed only when the whole stdout is one JSON object. Top level: `continue: false` stops the turn with `stopReason`; `systemMessage` is a user-visible notice; `decision: "block"` with `reason`; `suppressOutput` and `terminalSequence` ignored. `hookSpecificOutput`: PreToolUse `permissionDecision` `allow`/`deny`/`ask`/`defer` (`defer` means no verdict, Ziro policy decides) with `permissionDecisionReason`, `updatedInput`, `additionalContext`; PostToolUse `updatedToolOutput` and `additionalContext`; PermissionRequest `decision.behavior` and `decision.updatedInput`; SessionStart, SubagentStart, Stop, SubagentStop `additionalContext`; SessionStart `initialUserMessage`, `watchPaths`, `sessionTitle`, `reloadSkills` ignored. |
| D45 | **Plain stdout becomes context** only for `SessionStart` and `UserPromptSubmit`. |
| D46 | **Context cap** (closes D10 and D20): 10,000 characters per field per hook (`additionalContext`, `systemMessage`, plain stdout), CC's fixed value. Over the cap, the full text is written to `<USER_ROOT>/sessions/<thread_id>/hook-output/<hook-name>-<n>.txt` and replaced by that path plus the first 2,000 characters. Knob `hooks.max_context_chars_per_hook`, default 10000. |
| D47 | **Re-send rule:** CC injects hook context every time the hook fires. The `hooks` context provider uses `session_start` text once per thread (stable version) and `pre_turn` text every turn (its version includes the turn index), so the channel's diff never suppresses a per-turn hook. |
| D48 | **Handler types:** `command` (shell form and exec form `args`); `http` (POST the stdin JSON; `headers` expand `$VAR`/`${VAR}` only for names listed in `allowedEnvVars`; empty 2xx is success, a 2xx JSON body uses the output schema, non-2xx or a connection failure is non-blocking); `mcp_tool` (calls a connected MCP tool; `server` is `plugin:<plugin>:<server>` or a Ziro server name; string values in `input` expand `${tool_input.<field>}` paths; the result reads like stdout; `isError` is non-blocking); `prompt` (the `fast_execution` tier on the active provider, `$ARGUMENTS` replaced by the stdin JSON, expects a JSON decision, default timeout 30 s). `agent` type: import note, not run. All are trust-gated: `command`, `prompt`, `mcp_tool` as `shell_exec`, `http` as network. |
| D49 | **Handler fields:** `timeout` in seconds (defaults 600 for command, http and mcp_tool; 30 on `UserPromptSubmit` and for `prompt`); `shell` (`bash` or `powershell`; default bash, powershell on Windows when bash is absent; ignored with `args`); `async` (fire and forget, result ignored); `onFailure` (`continue` default; `block` makes a non-zero exit block); `statusMessage` (shown as a notice while it runs); `once` (skill hooks only); `if` (one permission rule; supported forms `Tool` and `Tool(glob)`, matched on the CC tool name and its primary argument, other forms get an import note and the hook is skipped). `asyncRewake`: import note, treated as `async`. |
| D50 | **Execution:** all matching CC hooks of one event run concurrently (thread pool, each with its own timeout); results merge in declaration order: any deny wins, the last `updatedInput`/`updatedToolOutput` wins, contexts concatenate in order. Identical handlers (same plugin, same command and args) run once. Chain order per D30. |
| D51 | **Stdin common fields:** `session_id` (thread id), `cwd`, `hook_event_name`, `permission_mode` (Ziro mode preset `passthrough` to `default`, `readonly` to `plan`, `confirm` to `default`, `auto` to `acceptEdits`), `effort` as `{"level": ...}` when set, `agent_id` and `agent_type` inside subagents, `tool_name`/`tool_input`/`tool_use_id` on tool events, `prompt` on `UserPromptSubmit`, `source` on `SessionStart`, `stop_hook_active` on `Stop`/`SubagentStop`. `transcript_path`, `prompt_id` and `scratchpad_dir` are omitted (Ziro writes no CC transcript). |

### 13.4 MCP, LSP, extras

| # | Decision |
|---|---|
| D52 | **`headersHelper` 401/403 retry:** implemented through the existing `mcp_manager` reconnect (`reconnect(server_name)`): on a 401 or 403 tool error from a server that has a helper, re-run the helper, reconnect that server, retry the call once. |
| D53 | **`bin/`** (corrects plan X1): the trusted, active plugin's `bin/` is **appended** to `PATH` in the per-call env of `shell:run_shell`, after the user's entries, so a plugin cannot shadow system commands (CC). |
| D54 | **Output styles** (closes X2): a builtin `/output-style [name]` command (TUI and REPL; `-p` takes `--output-style <name>`). Plugin styles are `<plugin>:<name>` from `output-styles/*.md` (frontmatter `name`, `description`, `keep-coding-instructions`, `force-for-plugin`). The selected style's body is appended to the main agent's system prompt, never to subagents. `keep-coding-instructions` is parsed and ignored (Ziro's persona prompt has no separable coding section; `/plugins info` says so). `force-for-plugin: true` applies the style while that plugin is active; the first loaded plugin wins. The selection persists per workspace in Ziro state. |
| D55 | **Themes** (closes X5): CC theme JSON `{name, base, overrides}` becomes a read-only Ziro theme `<plugin>:<slug>` in `/theme`. `base` `dark` or `light` picks the matching built-in Ziro palette as the starting point; overrides map onto the eight `PaletteModel` slots with a fixed table in `ziro_cli/tui/cc_theme.py` (`claude` to `primary`, `error` to `error`, `text` to `foreground`, `background` to `background`, `secondaryText` and `subtle` to `muted`, `border` to `secondary`); other keys become import notes. |
| D56 | **Monitors** (closes X4): started per thread when a trusted plugin is active in an interactive session (TUI or REPL, never `-p` or headless): `when: "always"` at the thread's first turn, `on-skill-invoke:<skill>` on that plugin skill's first run. Each runs through the durable background shell machinery in the session cwd, with path variables expanded (never `${user_config.*}`, no `CLAUDE_PLUGIN_OPTION_*`). Each output line is a notification: delivered to the model as a turn notice on its next turn (batched, capped at 4,000 chars per turn) and shown in the TUI. Stopped at session end; disabling a plugin mid-session does not stop a running monitor (CC). |
| D57 | **LSP** (closes the PR 8 library choice): `lsprotocol` types plus a small Ziro async JSON-RPC stdio client in `ziro/lsp/` (new hard dependency `lsprotocol` in `ziro-core`). Header cap 64 KiB, body cap 32 MiB; non-protocol stdout disconnects the server and counts as a crash. One server per extension: the first registered server owns it, the others get the note `LSP server "<name>" is not used for <ext> files`. A missing binary gets the note `Executable not found in $PATH: "<binary>"`. Diagnostics after a successful write or edit tool: `didOpen` (first time) or `didChange` with the full text, then `didSave`; wait up to 2,000 ms for `publishDiagnostics` on that URI; append errors and warnings (at most 20 items and 4,000 chars) as `LSP diagnostics:` lines to the tool result. Plus a read-only `lsp` tool namespace (CC's `LSP` tool): `lsp:definition`, `lsp:references`, `lsp:hover`, `lsp:document_symbols`, `lsp:workspace_symbols`, `lsp:implementation`, `lsp:call_hierarchy` (incoming and outgoing); position tools take `(file, line, character)`, `workspace_symbols` takes `query`; results are compact text; an error result when no server can start for the file. `CC_TOOL_MAP` maps `LSP` to `lsp:*`. |

### 13.5 Marketplace, install, settings

| # | Decision |
|---|---|
| D58 | **CC settings reader** (closes K7 and K8): `enabledPlugins`, `pluginConfigs`, `extraKnownMarketplaces` (alias `additionalMarketplaces`), `strictKnownMarketplaces` (alias `allowedMarketplaces`), `blockedMarketplaces`, read from `~/.claude/settings.json`, `<project>/.claude/settings.json` and `<project>/.claude/settings.local.json`; precedence local over project over user, merged key by key; the canonical key wins over its alias. Project `extraKnownMarketplaces` apply only when the Ziro workspace is trusted (`core/trust.py::is_trusted`). Allowlist and blocklist matching follow CC exactly: exact `github`/`git`/`url`/`file`/`directory` entries (`ref` and `path` must match or be absent on both sides), `github` owner wildcard `org/*`, `hostPattern` and `pathPattern` regex entries, `skills-dir`; the blocklist is checked first and canonicalizes git URLs. Enforced on add, install, update, auto-update, and at session start for installed plugins, with the messages `Marketplace "<name>" is not in the allowed marketplace list` and `Marketplace "<name>" is blocked by enterprise policy`. |
| D59 | **Auto-update** (closes K9; replaces its token wording): per-marketplace `autoUpdate`, resolved from the CC settings entry, then Ziro's marketplace record, then the default: on for `claude-plugins-official`, off for every other marketplace (CC default). Toggle: `ziro plugin marketplace auto-update <name> on|off` and the `/plugins` panel. Runs in interactive sessions only, once per session, at a random delay of up to 10 minutes after the first message, on a background thread (no stdout). Off when `ZIRO_DISABLE_PLUGIN_AUTOUPDATE=1` or any of CC's `DISABLE_AUTOUPDATER`, `DISABLE_UPDATES`, `CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC` is set, unless `FORCE_AUTOUPDATE_PLUGINS=1`. Private repos: git runs non-interactively (`GIT_TERMINAL_PROMPT=0`, `GCM_INTERACTIVE=never`, `GIT_SSH_COMMAND` with `-o BatchMode=yes`) with the user's credential helpers and ssh-agent; Ziro reads no tokens itself. A GitHub `owner/repo` clones over SSH when `ssh -T git@github.com` succeeds, else HTTPS; `ZIRO_PLUGIN_PREFER_HTTPS=1` or CC's `CLAUDE_CODE_PLUGIN_PREFER_HTTPS=1` skips the probe. A failed check keeps the existing checkout. A finished update notifies `Plugin updated: <name>. Run /reload-plugins to apply`; the running session keeps the loaded version. An update that changes a trusted plugin's hash needs re-consent before its code runs again (D15). Plugins whose marketplace entry declares `headersHelper` are skipped by auto-update. |
| D60 | **Install details:** version = manifest `version`, else entry `version`, else the 12-char commit sha (git kinds; `git-subdir` adds a hash of the path), the 12-char archive sha256, or `unknown` (local, npm). `--plugin-dir <path>` (a directory or a `.zip`, repeatable; also `ZIRO_PLUGIN_DIRS`, separated by `:` on POSIX and `;` on Windows) loads `<name>@inline` for the session and replaces an installed plugin with the same manifest name (logged); `"<name>@inline": false` in any settings disables it. Marketplace `renames` honored (chain followed, `null` means removed) with one notice; `forceRemoveDeletedPlugins` honored. Archive sources: `sha256` pin honored, entry `headers` sent, 256 MiB, 120 s, at most 5 https-only redirects, never to loopback, link-local or metadata hosts; extraction caps 100,000 entries, 512 MiB per file, 1 GiB total, ratio 50. A `url` marketplace's `marketplace.json` is capped at 5 MiB and 10 s. An entry `headersHelper` is ask-first (same flow as the `command` source, D18) and runs only on a single-plugin install or update. Dependencies: semver ranges resolve against `<plugin>--v<version>` git tags; a cross-marketplace dependency installs only when the dependent's marketplace lists the other in `allowCrossMarketplaceDependenciesOn`. Plugin Node packages: see D93. Previous version directories get an orphan marker and are removed 14 days later. Plugin directories with `.claude-plugin/plugin.json` under `~/.claude/skills/`, `<project>/.claude/skills/`, `~/.ziro/skills/` and `<project>/.ziro/skills/` load as `<name>@skills-dir` (PR 1). |

### 13.6 Found in the 2026-10-18 re-scan

| # | Decision |
|---|---|
| D61 | **Root `plugin.json` is not a manifest** (CC reads only `.claude-plugin/plugin.json`). Eight `dotnet-*` plugins ship one; they load by the default layout (their `skills/`), and the importer adds the note `plugin.json at the plugin root is ignored; the manifest belongs in .claude-plugin/plugin.json`. The validator reports the same text as a warning. |
| D62 | **Marketplace entry as manifest for Claude Code installs, in PR 1** (moves this part of K3 forward). For a CC-installed plugin, discovery reads its entry from `~/.claude/plugins/marketplaces/<marketplace>/.claude-plugin/marketplace.json` (the entry whose `name` is the install key's plugin part) and passes it as `entry=` to `resolve_components`, which applies the full `strict` rules of section 3.4 (no manifest: the entry is the manifest; `strict` true: entry components append, entry hook matchers replace per event; `strict: false` with entry components and a manifest: conflict). `scientific-skills` (no manifest, `strict: false`, entry `skills` list) depends on it. PR 5 reuses the same code for Ziro installs and adds the marketplace-root `skills` rule. A missing or unreadable marketplace file means no entry, never an error. |

### 13.7 Reconciled after the per-PR plans (2026-10-18)

These settle conflicts between the eight plans and between the spec and the code.
They override sections 1 to 13.6 and the fix list.

| # | Decision |
|---|---|
| D63 | **Reserved plugin names** stay a validator error (CC's own validator rule). Ziro still loads such plugins, as CC does. PR 7's acceptance over the real install lists them by name as the only allowed error class on a plugin CC loads. |
| D64 | **Ids for session and skills-dir plugins.** Registry ids keep Ziro's `<prefix>/<name>` form: `inline/<name>` for `--plugin-dir`, `skills-dir/<name>` for skills-dir plugins; the scope stays `user` (no `session` scope). `<name>@inline` and `<name>@skills-dir` are only the keys used in settings files and log lines. |
| D65 | **Trust command.** PR 2 owns `/plugins trust <id>`, `/plugins untrust <id>`, `ziro plugin trust <id>` and `ziro plugin untrust <id>` for any discovered plugin (Claude Code installed, Ziro installed, `inline`, `skills-dir`): it shows the consent manifest and records `trust.record_plugin_trust` keyed by content hash. PR 7 adds no trust command of its own and uses PR 2's. `/plugins confirm` keeps its staged-install meaning. |
| D66 | **"Headless" means no human can answer.** It follows the code: `TurnRunner._plugins_headless()` (queue jobs and other unattended runs). `-p` is treated like the TUI for plugin trust (existing TUI parity). One run-config key `plugins_headless: bool` carries it; `TurnRunner`, `ChatSession` and the subagent orchestrator set it explicitly, a missing key means headless (inert). `run_subagent` derives a child's headless value from the parent's config key and copies the key into the child config; `SpawnContext` carries no headless field (it is built once, before per-turn config exists). Monitors use their own `monitors` key, set only by the TUI launcher and `ChatSession` (never `-p`, queue or SDK). Every earlier "inert when headless" in the spec uses this meaning. |
| D67 | **`pluginConfigs`** is read from the user CC settings file only (`~/.claude/settings.json`, or `$CLAUDE_CONFIG_DIR/settings.json`), never project or local files, so a cloned repo cannot inject values (CC behavior). Corrects D58 for this key only. The CC user dir honors `CLAUDE_CONFIG_DIR` everywhere, including `discover_plugins`. |
| D68 | **`strict: false` conflicts** only when the manifest's component values differ from the entry's; an equal copy (CC writes the entry into the cached `plugin.json`) loads normally. |
| D69 | **Fork scope.** `context: fork` forks only when the skill runs from `#`. When the model loads a fork skill (`load_skill_ref`, `load_skill`), it runs inline and `/plugins info` notes `context: fork applies only when run from #`. Amends D34. |
| D70 | **Shell in plugin agents** follows the native subagent rules unchanged: a mapped `Bash` reaches the child only through `resolve_child_allowed`, the spawn ceiling, and the child's own permission policy. Where a native child would be denied shell, a plugin child is too. Recorded as a known limitation versus CC in `/plugins info` and AGENTS.md. |
| D71 | **Argument numbering.** CC's 0-based `$0`/`$ARGUMENTS[0]` applies to plugin skills and commands only. The existing `$1`-first `prompt_macros.expand_template` (only plugin commands used it) is kept unchanged with its tests as legacy; plugin invocables use the new 0-based substitution. |
| D72 | **LSP placement.** The LSP manager runs on its own `ziro-lsp` loop thread (MCP does not; the spec's "like MCP" was wrong). The diagnostics step is a direct awaited call in `make_dynamic_tool_node` right after the `post_tool` hook, not a hook. Success of a write or edit is read from the tool result text prefix. `requestTimeout` is a CC key and PR 1's strict LSP key set includes it. |
| D73 | **LSP user config.** PR 8 expands LSP `command`, `args`, `env`, `workspaceFolder` with PR 4's `get_values(plugin_id, include_sensitive=True)` and `expand_plugin_vars(..., allow_sensitive=True)`, and skips a server PR 4's `component_blocked` reports. |
| D74 | **Themes** appear in the `/settings` theme picker (`/theme` is retired). A `base: "light"` theme starts from a new built-in light palette. |
| D75 | **Hook sources that Ziro cannot produce.** SessionStart `source` is `startup`, `resume` or `compact` (there is no `/clear`); PreCompact and PostCompact `trigger` is always `auto` (no manual compaction). |
| D76 | **Names.** The existing `ziro/hooks/registry.py::Hook` is renamed `BuiltHook` so `Hook` in `hooks/models.py` is the code hook. `marketplace_allowed` is implemented in PR 4; PR 5 wires it in. PR 2's tool map maps `LSP` to `lsp:*`. |
| D77 | **Section 14 is extended** by the public names each plan's "Interfaces" blocks introduce. A plan that consumes a name introduced by an earlier plan uses that plan's exact spelling; the earlier plan is authoritative. |

### 13.7b Reconciled after review (2026-10-18)

| # | Decision |
|---|---|
| D81 | **Bundles of Claude Code installs** extract under `<USER_ROOT>/plugins/data/<sanitised-id>/mcpb-cache/`, never inside `~/.claude/plugins/...` (D5 isolation; Ziro never writes Claude Code's files). Ziro-installed plugins keep `<plugin>/.mcpb-cache/`. |
| D82 | **LSP `diagnostics`** is a CC LSP key (default `true`) and is in PR 1's strict LSP key set; `false` turns off the diagnostics append for that server only. |
| D83 | **LSP user config values** use PR 4's `code_values` (declared but unset optional keys become `""`, as for MCP), not `get_values`; amends D73. |
| D84 | **`gh` auth:** plans never construct a token (`GH_TOKEN=$(gh auth token ...)` is not used); the operator provides auth before the run (runbook Preconditions). |
| D85 | **`CLAUDE_CONFIG_DIR`** is honored by every Ziro path that reads Claude Code's directory, including `scripts/plugins_cc_scan.py` and the runbook preconditions. |

### 13.8 Hook scope extended (2026-10-18, user decision)

| # | Decision |
|---|---|
| D78 | **24 of CC's 33 hook events.** D42's 13 plus these 11, each on an existing Ziro seam (PR 3). CC stdin, matcher and output semantics as listed; unlisted CC fields are omitted. |
| D79 | **Handler types per event (CC matrix).** `command`, `http`, `mcp_tool`, `prompt` on: `PreToolUse`, `PostToolUse`, `PostToolUseFailure`, `PostToolBatch`, `PermissionDenied`, `Stop`, `SubagentStop`, `TaskCreated`, `TaskCompleted`, `UserPromptSubmit`, `UserPromptExpansion`, `PermissionRequest`. `command`, `http`, `mcp_tool` only on: `Notification`, `PreCompact`, `PostCompact`, `PreModelSwitch`, `PostModelSwitch`, `SessionEnd`, `StopFailure`, `SubagentStart`, `InstructionsLoaded`, `MessageDisplay`. `command` and `mcp_tool` only on `SessionStart`; `command` only on `Setup`. A handler of an unsupported type for its event is skipped with the note `<type> hooks are not supported on <Event>`. The `agent` type is never run: note `agent hooks are not run in Ziro; use a prompt hook for a model decision` (amends D48). |
| D80 | **Still unsupported (9):** `TeammateIdle`, `WorktreeCreate`, `WorktreeRemove`, `DirectoryAdded`, `CwdChanged`, `FileChanged`, `ConfigChange`, `Elicitation`, `ElicitationResult` (each needs a Ziro feature that does not exist). Note per D42. SessionStart `watchPaths` stays ignored. Hooks in CC settings files are never imported (D58). |

**The 11 new events (D78):**

| CC event | Ziro seam and semantics |
|---|---|
| `Setup` | New `HookEvent.setup`. Trigger `init`: once per plugin version, on the first interactive session in which the plugin is active (recorded in plugin state). Trigger `maintenance`: after `ziro plugin update <id>` completes. Stdin `trigger`. Matcher on `trigger`. `command` only; output and exit code discarded; never blocks. `CLAUDE_ENV_FILE` not provided (note on first use). |
| `UserPromptExpansion` | New `HookEvent.prompt_expansion`, fired when a `#` plugin command or skill expands, before the turn starts (PR 2 expansion seam). Stdin `expansion_type: "slash_command"`, `command_name` (`<plugin>:<name>`), `command_args`, `command_source: "plugin"`, `prompt` (expanded text). Matcher on `command_name`. Exit 2 or `decision: "block"` cancels the turn with `reason`/stderr shown to the user; `additionalContext` is added to that turn. |
| `PermissionDenied` | New `HookEvent.permission_denied`, fired when Ziro's own permission policy or mode denies a tool call without a human prompt (the CC "auto-mode denial" equivalent; not for hook blocks or a user saying no). Stdin `tool_name`, `tool_input`, `tool_use_id`, `reason`, `mcp_server` for MCP tools. Matcher on tool name. `hookSpecificOutput.retry: true` appends `The hook allows a retry of this call.` to the denial result; the denial itself stands. |
| `PostToolBatch` | New `HookEvent.post_tool_batch`, fired once after every tool call of one model round has finished in `make_dynamic_tool_node`, before the next model call. Stdin `tool_calls: [{tool_name, tool_input, tool_use_id, tool_response}]` (CC names; `tool_response` is the result text). No matcher. `additionalContext` injected once before the next model call; `decision: "block"`, `continue: false` or exit 2 ends the turn before the next model call with the reason as a notice. |
| `MessageDisplay` | New `HookEvent.message_display`, fired once per final assistant answer after it finished streaming (CC's non-interactive form: `index: 0`, `final: true`, the whole answer in `delta`, plus `turn_id`, `message_id`). No matcher. `hookSpecificOutput.displayContent` replaces only what the TUI/REPL/`-p` prints; state, checkpoint and the model keep the original. 10 s default timeout; failure shows the original. |
| `TaskCreated` | New `HookEvent.task_created`, fired per todo item a `tasks:` tool call creates. Stdin `task_id`, `task_subject` (item text), `task_description` (when present), `agent_id` inside subagents. No matcher. Exit 2 or `decision: "block"` rejects the item: it is not added and stderr/`reason` goes back in the tool result. `continue: false` ignored. |
| `TaskCompleted` | New `HookEvent.task_completed`, fired when a todo item changes to completed. Same stdin as `TaskCreated`. Exit 2 or `decision: "block"` keeps the item incomplete, stderr/`reason` to the model in the tool result. `continue: false` ignored. |
| `StopFailure` | New `HookEvent.stop_failure`, fired when a turn ends because the model call failed after Ziro's retries and failover. Stdin `error` (CC type mapped from the provider error: HTTP 429 `rate_limit`, 529/overloaded `overloaded`, 401/403 `authentication_failed`, 400 `invalid_request`, 404 model `model_not_found`, 5xx `server_error`, length stop `max_output_tokens`, else `unknown`), `error_details`, `last_assistant_message` (the error text shown). Matcher on `error`. Notification only; output and exit code ignored. |
| `InstructionsLoaded` | New `HookEvent.instructions_loaded`, fired when the `agents_md` context provider loads an AGENTS.md file. Stdin `file_path`, `memory_type` (`Project` for workspace files, `User` for user-level), `load_reason` (`session_start` on first load, `compact` after compaction). Matcher on `load_reason`. Runs async, observability only; output ignored. |
| `PreModelSwitch` | New `HookEvent.pre_model_switch`, fired for a user-requested `/model` change (picker or command) before it applies. Stdin `from_model`, `to_model`, `requested_model`, `source` (`command` or `picker`), `context_tokens` (last usage total, else 0), `prompt_cache_warm: false`, `cache_ttl: "5m"`, `estimated_cache_write_usd: 0`, `pricing: "default"`. Matcher on the target model id with any `[1m]` suffix removed. Exit 2, `decision: "block"` or `permissionDecision: "deny"` refuses the switch with the reason; `ask` shows a confirm prompt; `allow` proceeds. |
| `PostModelSwitch` | New `HookEvent.post_model_switch`, fired after the session model changed: user switch (`source` as above), provider failover (`auto`), thread resume restoring a model (`resume`). Same stdin and matcher. Plain stdout or `additionalContext` is delivered once with the next model request through the `hooks` context provider. Cannot block. |

### 13.9 User review of D33 to D85 (2026-10-19)

| # | Decision |
|---|---|
| D86 | **One skill and command frontmatter parser for everything** (amends D33). `plugins/frontmatter.py` becomes `ziro/skills/frontmatter.py` (re-exported from `ziro.plugins.frontmatter` for the section 14 name) and is used for Ziro's own skills, plugin skills and plugin commands alike. Three layers: (1) the Agent Skills open standard core: `name` (1 to 64 chars, lowercase letters, digits, single hyphens, no leading or trailing hyphen), `description` (1 to 1,024 chars), optional `license`, `compatibility` (up to 500 chars), `metadata` (string to string map), `allowed-tools` (experimental); (2) Claude Code's optional extensions (D33 list); (3) unknown keys ignored. Where the two standards differ, both forms are accepted: `allowed-tools` as a space-separated string (open standard), a comma-separated string or a YAML list (CC); a `name` that differs from its folder name is accepted (CC override) and is a validator warning, as is any open-standard rule violation. Native Ziro skills keep their current behavior for fields they already use; the new fields apply to them too (for example `disable-model-invocation`, `user-invocable`, `when_to_use`). |
| D87 | **`#` runs apply skill `model`, `effort` and `disallowed-tools` to that whole turn** (amends D34). A skill run from `#` starts the turn, so the turn runs with the mapped tier model on the active provider, the mapped effort, and the tools minus `disallowed-tools`. A skill the model loads mid-turn still ignores them, with the D34 note. |
| D88 | **Effort levels `xhigh` and `max` join Ziro's levels** (amends D41). `VALID_REASONING_EFFORTS` becomes `high`, `medium`, `low`, `off`, `xhigh`, `max`, empty. CC values map one to one. Each provider adapter declares `supported_efforts(model) -> frozenset[str]`; a requested level above what the model supports is lowered to the highest supported level at or below it (`max` to `xhigh` to `high`), logged once per model. If the provider still rejects the effort at call time, the existing rejected-capability path (`mark_rejected`, as for media) records it for that model and the call is retried one level lower. Owner: PR 2 (config value set, adapters, model_map). |
| D89 | **Transcript gap recorded** (D51). Ziro does not write a CC transcript file and sends no `transcript_path`. Affected plugins on the dev machine (they mention `transcript_path`): `hookify`, `plugin-dev`, `ralph-loop`, `remember`, `skill-creator`, `customaize-agent`, `reflexion`, `langfuse-observability`. A best-way design is a future brainstorm, not part of this run. |
| D90 | **Output styles and themes stay in scope as decided** (D54, D55). Themes are a non-goal for CC parity value but are kept because they are cheap. |
| D91 | **`/theme` is a dedicated command** (replaces D74). PR 6 restores `/theme` (removes it from `RETIRED_COMMANDS`), lists built-in and plugin themes (`<plugin>:<slug>`), applies the choice; the `/settings` picker shows the same list. A `base: "light"` theme starts from a new built-in light palette. |
| D92 | **Ziro's own official marketplace list** (D59 follow-up) is a future item: a Ziro-maintained list that may differ from CC's. Until then D59's rule stands. |
| D93 | **Node packages are installed for Ziro-installed plugins** (replaces the D60 non-goal). PR 5 implements CC's restricted install exactly: runs only when the plugin root has `package.json` and a supported lockfile (`bun.lock` for Bun; `npm-shrinkwrap.json` or `package-lock.json` for npm, in that order); every dependency must be a registry package pinned to an exact version with `https` download links (or the user's default registry); runs in a separate folder holding only the dependency list, then moves `node_modules` into the plugin dir; `--ignore-scripts`; frozen lockfile; skipped when `package.json` and the lockfile list different dependencies, when npm `overrides` or Bun `patchedDependencies` are set, for `bun.lockb`, `yarn.lock`, `pnpm-lock.yaml`, an npm `lockfileVersion` other than 2 or 3, or a `bun.lock` `lockfileVersion` above 2; 60 s timeout; runs at install, at update to a new version, and when an enabled plugin's version dir lacks `node_modules`; only for trusted plugins; the package manager comes from `PATH`. Skipped or failed installs keep the plugin loaded with the note `dependencies not installed`. Claude Code installs need nothing (CC already installed packages in its cache). |
| D94 | **`agent_shell` setting** (extends D70). `plugin_config.yaml` gains `agent_shell: list[str]` (plugin ids or `"*"`, default empty). For a listed, trusted plugin, its agents may receive `shell:run_shell` when their `tools` request it or they inherit, checked against the parent's permission rules: the spawn ceiling still withholds it under a parent that would ask before shell, because a child cannot show an approval prompt. Enabling it is recorded as a `permission_widen` consent grant. Owner: PR 2. |
| D95 | **One argument standard** (replaces D71). CC's 0-based `$0`, `$ARGUMENTS[N]`, `$name` everywhere. The old `$1`-first `prompt_macros.expand_template` is removed and its three positional tests are rewritten to the new numbering. |
| D96 | **`/clear` and `/compact` commands** (amends D75). PR 3 adds `/clear` (starts a fresh conversation in the same session and workspace, fires `SessionEnd` with reason `clear` for the old thread and `SessionStart` with source `clear` for the new one) and `/compact [instructions]` (manual compaction now, optional instructions passed to the summarizer, fires `PreCompact`/`PostCompact` with trigger `manual`). `RETIRED_COMMANDS["clear"]` is removed; `/thread new` keeps working. |
| D97 | **LSP tools are original scope** (D57). |
| D98 | **Config profiles** (D85 follow-up): named Ziro profiles (one binary, separate config folders such as a `chat` flavour folder and a `development` flavour folder, optionally paired with a `CLAUDE_CONFIG_DIR`) are a separate project to brainstorm. `ZIRO_HOME` already gives one folder per launch. |
| D99 | **Two more plugin agent fields mapped** (amends D40). `autoCompactWindow` (integer tokens) sets the child's compaction window: the child profile's compaction trigger uses it in place of the model window. `memory: user|project|local` gives the child Ziro's memory tools on its own agent scope: `user` maps to the agent's user-level scope, `project` and `local` to the agent's scope for the current workspace (Ziro memory has no separate "local, not shared" layer, so `local` behaves like `project`). Only `isolation` and `experimental` (CC's `cacheTtl`, no Ziro equivalent) stay notes. Owner: PR 2. |
| D100 | **Ziro's own hooks: opt-in parallel** (D50 follow-up). `HookSpec` gains `parallel: bool = False`. Hooks of one event marked `parallel: true` run concurrently as one group at the position of the first of them, merged with the CC rules (any deny wins, the last `modify` in declaration order wins, contexts concatenate); unmarked hooks keep today's sequential chain with `modify` folding and first-deny stop. Code hooks (`Hook`) take the same flag. Owner: PR 3. |
| D101 | **Monitor wake, opt-in** (D56 follow-up). `plugin_config.yaml` gains `monitor_wake: bool = False`. Off: monitor lines reach the model on the next turn (D56). On: in the TUI, a monitor line arriving while idle starts a turn with the batched lines as a notice, and lines arriving during a turn are queued to the turn boundary (the same mechanism as `subagent_policy.auto_reinvoke` for finished background subagents); the REPL never starts a turn by itself. Wake-started turns are batched at most once per 30 s per monitor. `/clear` does not stop monitors (they are session-level, as in CC). Owner: PR 6. |
| D102 | **Vendor-specific lists live in one bundled data file**, `packages/ziro-core/src/ziro/plugins/data/vendor_policy.yaml`, loaded by `ziro/plugins/vendor_policy.py::load_vendor_policy() -> VendorPolicy` (cached). Contents with CC's values as defaults: `reserved_plugin_names` (error prefixes `claude-`, `anthropic-`, `anthropics-`, `cc-plugin-`; error exact names `claude`, `anthropic`, `anthropics`, `claude-code`, `claude-mods`; the `official` beside `claude`/`anthropic` rule; warning whole words `claude`, `anthropic`, `anthropics`), `reserved_marketplace_names` (CC's official names, accepted only from the `anthropics` GitHub org), `official_marketplaces` (`claude-plugins-official` with source `github:anthropics/claude-plugins-official`, auto-update default on; `knowledge-work-plugins` and `first-party-plugins` default off). No other code hardcodes these. A Ziro official list (D92) later adds entries to this file. Owner: PR 5 creates it; PR 7 consumes it for plugin name rules. |
| D103 | **`node_modules/` is excluded from the plugin trust hash** (with `.git/` and `.mcpb-cache/`, D15). The packages are fully determined by `package.json` and the lockfile, which stay hashed, and D93 installs them without scripts; hashing them would make every trust check walk the whole tree and would untrust a plugin when its packages are installed or repaired. Owner: PR 5. |
| D104 | **Accepted consequences recorded:** a `#` run with skill overrides (D87) rebuilds the graph for that turn and restores it after (no per-turn model seam exists); effort support is a static per-provider table plus the learned fallback (no per-model data exists); `/clear` sends SessionEnd reason `clear`, teardown sends `other` (CC's `logout` and `prompt_input_exit` have no Ziro equivalent); `validate_open_standard` has no folder argument, so PR 7 owns the name-versus-folder warning. |

## 14. Cross-PR interface contract

Every plan uses these names. A plan may add private helpers but must not rename or
re-shape these. Paths are under `packages/ziro-core/src/ziro/` unless noted.

| Module | Public names | Owner PR |
|---|---|---|
| `plugins/manifest.py` | `RawManifest` (pydantic, `extra="allow"`); `load_manifest(plugin_dir: Path) -> tuple[RawManifest \| None, list[str]]`; `resolve_components(plugin_dir: Path, manifest: RawManifest \| None, *, plugin_name: str, entry: dict \| None = None) -> tuple[list[PluginComponent], list[str]]`; `resolve_path(plugin_dir: Path, rel: str, *, key: str, errors: list[str]) -> Path \| None` | 1 |
| `plugins/vars.py` | `expand_plugin_vars(text: str, *, plugin_root: Path, plugin_id: str, project_dir: Path \| None, user_config: Mapping[str, str] \| None = None, allow_sensitive: bool = False, extra: Mapping[str, str] \| None = None) -> str`; `plugin_data_dir(plugin_id: str) -> Path`; `sanitize_plugin_id(plugin_id: str) -> str` | 1 |
| `plugins/models.py` | `Plugin` fields of section 2 plus `origin: Literal["marketplace", "inline", "skills-dir", "claude-code"]`; `ComponentKind` adds `lsp_server`, `output_style`, `monitor`, `theme`, `workflow`; payload keys of section 2 | 1 |
| `plugins/frontmatter.py` | `SkillFrontmatter`, `AgentFrontmatter` (pydantic, lenient); `parse_skill_frontmatter(fm: Mapping[str, object]) -> SkillFrontmatter`; `parse_agent_frontmatter(fm: Mapping[str, object]) -> AgentFrontmatter`; `substitute_arguments(body: str, args: str, *, names: Sequence[str]) -> str` | 2 |
| `plugins/tool_map.py` | `CC_TOOL_MAP: dict[str, tuple[str, ...]]`; `cc_to_ziro(names: Iterable[str]) -> list[str]`; `ziro_to_cc(name: str) -> str \| None`; `cc_tool_input(ziro_name: str, args: Mapping[str, object]) -> dict[str, object]`; `ziro_tool_args(cc_name: str, tool_input: Mapping[str, object]) -> dict[str, object]` | 2 |
| `plugins/model_map.py` | `cc_model_to_token(value: str \| None) -> str \| None`; `cc_effort_to_ziro(value: str \| None) -> str \| None` | 2 |
| `hooks/cc.py` | `CC_EVENT_MAP`; `cc_decision(event: HookEvent, result: CcHookResult) -> HookDecision`; `cc_stdin(event: HookEvent, ctx: HookContext) -> dict[str, object]`; `match_cc_matcher(matcher: str \| None, value: str) -> bool` | 3 |
| `hooks/events.py` and `hooks/models.py` | `LifecycleEvent`, `EventChannel` (D27 to D30); `Hook`; `HONORED_VERBS` | 3 |
| `context/providers.py` | `HooksContextProvider` (key `hooks`) | 3 |
| `plugins/cc_settings.py` | `CCSettings` (frozen); `load_cc_settings(project_dir: Path \| None) -> CCSettings`; `marketplace_allowed(source: Mapping[str, object], settings: CCSettings) -> tuple[bool, str]` | 4 (reader), 5 (policy use) |
| `plugins/user_config.py` | `UserConfigOption`; `parse_user_config(raw: object) -> tuple[dict[str, UserConfigOption], list[str]]`; `get_values(plugin_id: str, *, include_sensitive: bool) -> dict[str, str]`; `set_value(plugin_id: str, key: str, value: str) -> None` | 4 |
| `plugins/autoupdate.py` | `schedule_auto_update(*, interactive: bool) -> None`; `run_auto_update_once() -> list[str]` | 5 |
| `lsp/` | `LspManager` with `ensure_for(path: Path)`, `diagnostics_after_edit(path: Path) -> str`, `shutdown()`; `make_lsp_tools(manager: LspManager) -> list[BaseTool]` | 8 |

`Plugin.import_errors` holds every note named in sections 3 to 13, worded exactly as
given there.
