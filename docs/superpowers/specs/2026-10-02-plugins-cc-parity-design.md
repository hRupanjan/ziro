# Claude Code plugin parity

Design. Written 2026-10-02 on `feat/plugins-cc-parity` (the integration branch for
this work, see section 9). Decisions D1 to D32 agreed with the user 2026-10-02;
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

Field list re-checked against `https://code.claude.com/docs/en/hooks` at PR 3 start.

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
rule or a per-turn re-send matches CC best is confirmed at PR 3 start. Cap: per hook (D20), truncation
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
  flavours or a separate `/output-style` command is decided at PR 6 start.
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
- **Dependencies**: decide at PR 8 start between `lsprotocol` types + a small
  JSON-RPC client, or `pygls`'s client; recorded in the PR 8 plan.

## 9. Branch and PR workflow

- **Integration branch:** `feat/plugins-cc-parity` (pushed to `origin`), created
  from `master` @ `542a0f1`, with `master` @ `2c34c55` merged in on 2026-10-18
  (`6e6b520`, intentional), worktree `.claude/worktrees/plugins-cc-parity`. It
  carries this spec, the plan, and `scripts/plugins_cc_scan.py`.
- **Each PR** branches from the integration branch tip
  (`feat/plugins-cc-<n>-<slug>`, e.g. `feat/plugins-cc-1-manifest`) and targets the
  integration branch, not `master`.
- **Order** (dependencies in brackets): PR 1 manifest; PR 2 agents and commands [1];
  PR 3 hooks [1, 2 for `tool_map`]; PR 4 user config [1, 3]; PR 5 marketplace [1];
  PR 6 extras [1, 2 for D11 shell runs]; PR 7 validator [1]; PR 8 LSP [1]. PR 5, 6, 7,
  8 can run in parallel after PR 1.
- **Merging into the branch:** squash-merge every child PR.
- **Syncing with `master`:** only as a deliberate merge into the branch (never a
  rebase, never a force-push), decided by the user; done once on 2026-10-18. Child PRs
  rebase on the integration branch tip only, including after such a merge.
- **Finish:** exactly one PR from `feat/plugins-cc-parity` to `master`, opened after
  PR 1 to 8 are all merged into the branch. Conflicts with `master` are resolved once,
  in that PR. Nothing else from this project lands on `master`.
- **Per PR gates:** TDD; `mypy .` green; full suite serial or `-n 4`; e2e scan before
  and after, counts in the PR body; AGENTS.md "Plugins" section updated; no em-dashes
  in user-facing text; ASCII-only console output.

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

- **Output style surface** (flavour vs `/output-style`): decided at PR 6 start.
- **LSP client library**: decided at PR 8 start.
- **Hook context cap default**: measured in PR 3.
- **Skill frontmatter** (G2): which fields to honor is a separate discussion before
  PR 2.
- **Hook `priority` field** (D30): deferred until a plugin hook needs to run before
  host code.
- **Hook context re-send rule** (channel diff vs every turn): decided at PR 3 start.
- **`@` in command shell output** (escape vs pass through to `expand_refs`):
  confirmed at PR 2 start, recommended escape.
