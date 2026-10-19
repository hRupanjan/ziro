# Plugins CC parity PR 2 (agents, skills and commands) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Plugin agents get the tools their `tools:` list grants (mapped to Ziro names, trust-gated, capped by both spawn ceilings) or inherit the parent's rights; plugin agent `model`/`effort`/`maxTurns`/`skills`/`background`/`color`/`omitClaudeMd` take effect; plugin skills and commands share one frontmatter model (D33), run from the `#` palette with CC naming and substitutions, run inline or as a forked subagent, and run trusted shell blocks through `shell:run_shell` with a `plugin command` approval chip; `disable-model-invocation` skills are never offered to the model. From spec 13.9: one frontmatter parser for Ziro's own skills, plugin skills and plugin commands (D86, Agent Skills core plus CC extensions); a skill run from `#` applies its `model`, `effort` and `disallowed-tools` to that whole turn (D87); effort levels `xhigh` and `max` with per-adapter support, a logged downgrade and a one-level runtime fallback (D88); `plugin_config.yaml` `agent_shell` (D94); one 0-based argument standard, `expand_template` removed (D95); plugin agent `autoCompactWindow` sets the child's compaction window and `memory: user|project|local` gives the child memory tools on its own agent scope (D99).

**Architecture:** Pure modules own the CC rules: `ziro/plugins/tool_map.py` (tool names and tool input shapes), `ziro/plugins/model_map.py` (model alias and effort), `ziro/skills/frontmatter.py` (D86: the one skill/command and agent frontmatter parser, Agent Skills validation, argument substitution; PR 1 created it with the splitter) re-exported by `ziro/plugins/frontmatter.py` (section 14 name, plus the plugin-only import post-step `apply_frontmatter`). The per-turn override seam for `#` runs (D87) is `TurnRunner._turn_overrides` / `ChatSession.turn_overrides` around the turn, keyed by the human message's `additional_kwargs["ziro_turn_overrides"]`, with `configurable["turn_exclude_tools"]` read by `agent_node` and `dynamic_tool_node`. Effort support (D88) is a classmethod `supported_efforts(model)` on every adapter, applied once in `ziro.llm.registry.build_adapter`. `plugins/agents.py` turns a plugin agent's frontmatter into an `AgentProfile` with new plugin fields; the existing ceilings (`resolve_child_allowed`, `ceiling_withheld`, `registry.view`) stay the enforcement point and gain only an `inherit`/`exclude` input. `plugins/invocables.py` builds the `#` palette entries and renders a body; `plugins/shell_blocks.py` runs trusted shell blocks UI-side before the turn; `subagents/fork.py` runs `context: fork` bodies through `run_subagent`/`start_background_subagent`. The CLI (`ziro_cli/commands/prompt_macros.py`, new `ziro_cli/commands/macro_runner.py`, `tui/app.py`, `main.py`) only wires these in.

**Tech Stack:** Python 3.12, pydantic v2, LangGraph/LangChain tools, Textual (TUI), Rich (REPL), pytest (plain `async def test_*` runs via `tests/conftest.py`), mypy, uv.

**Spec:** `docs/superpowers/specs/2026-10-02-plugins-cc-parity-design.md`: D6, D7, D8, D11, D32, D33 to D41, D86, D87, D88, D94, D95, D99, D104 (13.9), sections 5.1 to 5.5, 13.1, 13.2, 13.9, 14 (sections 13 and 14 override earlier wording; 13.9 overrides D33, D34, D40, D41, D70 and replaces D71). Fix list: `docs/superpowers/plans/2026-10-02-plugins-cc-parity.md` PR 2 (A1 to A4, C0 to C4) and "Cross-cutting rules for every PR".

**Preconditions:**
- Paths: `ziro/<x>` = `packages/ziro-core/src/ziro/<x>`, `ziro_cli/<x>` = `packages/ziro-cli/src/ziro_cli/<x>`. Tests live in repo-root `tests/`. Locate code by the named symbol; line numbers drift.
- PR 1 is finished on `feat/plugins-cc-1-manifest`. Create this PR's branch from it: `git switch feat/plugins-cc-1-manifest && git switch -c feat/plugins-cc-2-agents-commands`.
- PR 1 interface check (stop rule if it fails, the plan depends on these names):
  `uv run python -c "from ziro.plugins.manifest import RawManifest, load_manifest, resolve_components, resolve_path; from ziro.plugins.vars import expand_plugin_vars, plugin_data_dir, sanitize_plugin_id; from ziro.plugins.models import Plugin; assert {'import_errors','origin'} <= set(Plugin.model_fields); from ziro.skills.frontmatter import split_frontmatter, read_frontmatter, tool_list"` exits 0.
- Record in the run log: "PR 2 start commit" (`git rev-parse HEAD`), and the scan baseline: `python scripts/plugins_cc_scan.py --json > .nightly/pr2-scan-before.json` (default root `~/.claude/plugins`, the server's real install; read-only).
- Baseline failures: `.nightly/baseline-failures.txt` from the runbook's "Setup (once)" (`docs/superpowers/plans/2026-10-18-plugins-cc-runbook.md`); it exists before PR 1 starts.

## Global Constraints

- No em-dashes in user-facing text (tool results, notices, import notes, docstrings the model sees, PR body).
- Never write stdout or stderr from the graph background thread. Engine code logs with `from loguru import logger`. The REPL/TUI print only on the UI side.
- `RunnableConfig` injects only when annotated exactly `RunnableConfig`. Tests pass config as the second `invoke`/`ainvoke` argument.
- Provider and model resolve as one pair: plugin agents and forked skills set `model` to a tier token and `provider=None`, never a provider.
- A subagent evaluates its own permission policy. Nothing in this PR widens a child past `resolve_child_allowed` (request intersected with parent rights) and `ceiling_withheld` (HITL-gated parent's mutating tools withheld). Inheritance means "request = parent rights", never more.
- Trust: plugin agent tools and plugin shell blocks only when `ziro.core.trust.plugin_dangerous_allowed(plugin_id, plugin_dir)` is true; an unattended run (run-config key `plugins_headless` true or missing, D66) spawns plugin agents toolless.
- `ziro-core` never imports `ziro_cli`. New `ziro/plugins/*` modules are import-light (stdlib, pydantic, yaml); anything heavier is imported inside functions.
- Keep `uv run mypy .` green; no new declared `Any` (use `object`, concrete types, or `Mapping[str, object]`).
- Tests are hermetic: hand-built tmp fixture plugins shaped like real ones; never read the real `~/.claude`; keep the conftest empty-registry seed (`tests/conftest.py::_reset_plugin_registry`); a test that needs plugins does `monkeypatch.setattr(discovery, "_REGISTRY", None)` and `discovery.reload_registry(native_roots=[...], claude_code_dir=tmp_path / "no-cc", enabled_state={})`. Trust is recorded with `trust.record_plugin_trust(plugin_id, plugin_dir)` (the conftest points `ZIRO_HOME` at a tmp dir).
- UI snapshot tests are Linux-only. This PR changes no snapshotted layout: `ApprovalModal` renders the new chip only when the request payload carries `chip`, and the `#` palette adds an argument hint only when a command has one. If `tests/test_tui_snapshots.py::test_approval_modal` changes anyway, stop and fix the code, do not regenerate.
- Config models change in exactly two tasks (Task 6c adds only dataclass fields on `AgentProfile` and a run-config key, no config model): Task 2b (the `reasoning_effort` field descriptions in `ziro/core/agent_models.py::MetaConfig` and `ziro/core/flavours.py::FlavourSpec`, D88) and Task 6b (`ziro/spec.py::PluginsSection.agent_shell`, D94). Each of those tasks runs `uv run ziro schema --write` and commits the regenerated `apps/web/public/schemas/v1/*.schema.json`; every other task and the final gate run `uv run ziro schema --check`.
- Tests: `uv run pytest <paths> -q -p no:cacheprovider`; full suite `uv run pytest tests -q -n 4 -m "not e2e" -p no:cacheprovider` (never `-n auto`).
- Commits: one per task, conventional message ending with the line `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`. Tick the task's checkboxes and include this plan file in the commit. Push only in Task 14.

## Consumed from PR 1 (spec section 14, names only)

- `ziro.plugins.vars.expand_plugin_vars(text, *, plugin_root, plugin_id, project_dir, user_config=None, allow_sensitive=False, extra=None) -> str`. This plan never passes `extra` (its key format is PR 1's); it replaces `${CLAUDE_SKILL_DIR}`, `${CLAUDE_SESSION_ID}`, `${CLAUDE_EFFORT}` itself with `str.replace`.
- `Plugin.import_errors: list[str]` and `Plugin.origin`; `PluginComponent.payload` keys of spec section 2 (skill `root`/`origin`; command `argument_hint`, `model`, `allowed_tools`, `disable_model_invocation`, `origin`).
- Nested naming (M4, D39): command component `name` is the relative path joined with `:` (`commands/db/migrate.md` -> `db:migrate`); plugin agent ids from `discovery.enabled_plugin_agent_specs()` / `plugin_subagent_owners()` are `<seg>:<subfolders...>:<name>` with `<seg> = plugin.id.rsplit("/", 1)[-1]`.
- PR 1's plugin-origin body expansion in `sources/defaults.py::ZiroDefaults.read` and in `SubagentLibrary.profile` for plugin agents. This plan adds to those call sites, never replaces them.
- Today's payload body keys, which PR 1 keeps: skill `payload["body"]`, command `payload["template"]` (PR 1 stores an object-map `content` command's text in `template` too). This plan reads `payload.get("template") or ""` for commands.
- PR 1 skill payload `skill_id` and `single`, and `ZiroDefaults._skill_dir(skill_id) -> Path | None` (PR 1 Task 12), which resolves both multi-skill roots and single-skill dirs.
- PR 1 agent payload `payload["frontmatter"]` (the raw agent frontmatter dict).

## Decisions made where the spec is open

1. **`CC_TOOL_MAP` table** (`dict[str, tuple[str, ...]]`, exact case, fail closed for anything else): `Read`, `NotebookRead` -> `fs:read_file`; `Glob`, `LS` -> `fs:glob_files` (Ziro has no `ls`); `Grep` -> `fs:grep`; `Write` -> `fs_write:write_file`; `Edit`, `MultiEdit` -> `fs_write:edit_file`; `NotebookEdit` -> nothing; `Bash`, `PowerShell` -> `shell:run_shell` (companions `read_shell`/`kill_shell` arrive through `ToolRegistry.expand`); `BashOutput` -> `shell:read_shell`; `KillShell`, `KillBash` -> `shell:kill_shell`; `WebFetch` -> `webfetch:web_fetch`; `WebSearch` -> `websearch:web_search`; `Agent`, `Task` -> `subagent:*`; `TodoWrite` -> `tasks:write_todos`, `tasks:update_todo`; `Skill` -> `rag:search_skills`, `rag:load_skill_ref`; `LSP` -> `lsp:*` (D57, harmless until PR 8 registers it); `AskUserQuestion`, `EnterPlanMode`, `ExitPlanMode`, `ScheduleWakeup`, `Workflow` -> always dropped (D40). Anything after `(` in a name is ignored (`Bash(git add:*)` is `Bash`). `mcp__<server>__<tool>` -> `<server>:<tool>`; `mcp__<server>` or `mcp__<server>__*` -> `<server>:*`; `mcp__plugin_<plugin>_<server>__<tool>` -> `<plugin>:<server>:<tool>` (split at the first `_` after `plugin_`). In a plugin agent, `<server>:<tool>` whose `<server>` is one of that plugin's own MCP server names is rewritten to the plugin's namespaced server `<seg>:<server>:<tool>` (spec 5.2).
2. **`ziro_to_cc`**: the reverse table above with `Agent` (not `Task`) for `subagent:spawn_subagent`/`subagent:dispatch_subagents`, `TodoWrite` for both `tasks:` tools, `Skill` for both skill tools, `LSP` for any `lsp:` name; a three-segment name `<p>:<s>:<t>` -> `mcp__plugin_<p>_<s>__<t>`; a two-segment name whose namespace is not a Ziro local namespace (`rag memory tasks fs fs_write handoff webfetch websearch clarify mode shell subagent lsp`) -> `mcp__<ns>__<tool>`; every other local tool -> `None`.
3. **`cc_tool_input` / `ziro_tool_args`** argument tables: `fs:read_file` `path<->file_path`, `offset`, `limit`; `fs:grep` `pattern`, `path`, `glob`, `output_mode` (`content<->content`, `files<->files_with_matches`, `count<->count`), `case_insensitive<->-i`; `fs:glob_files` `pattern`, `path`; `fs_write:write_file` `path<->file_path`, `content`; `fs_write:edit_file` `path<->file_path`, `old<->old_string`, `new<->new_string`, `count<=0 <-> replace_all: true` (`replace_all: false` -> `count: 1`); `shell:run_shell` `command`, `background<->run_in_background` (`cwd` has no CC field and is dropped); `shell:read_shell` `handle<->bash_id`; `shell:kill_shell` `handle<->shell_id`; `webfetch:web_fetch` `url`; `websearch:web_search` `query`; `subagent:spawn_subagent` `agent_id<->subagent_type`, `task<->prompt`, `background<->run_in_background`; `tasks:write_todos` `todos`. Any other tool: the mapping is copied unchanged.
4. **Tool list parsing** (agent `tools`/`disallowedTools`, skill/command `allowed-tools`/`disallowed-tools`): PR 1's `ziro.skills.frontmatter.tool_list` (D86: the Agent Skills space-separated string, a CC comma string, or a YAML list; `allowed-tools: Read Write Edit Bash` and `tools: Glob, Grep, Read` are both common in real plugins). Agent `tools` absent -> `None` (inherit); present but empty (`""`, `[]`) -> `()` (no tools).
5. **Inheritance mechanism.** `AgentProfile` gains `plugin_owner`, `plugin_dir`, `plugin_tools` (`None` = inherit), `disallowed_tools`, `max_turns`, `preload_skills`, `force_background`, `color`, a cached `plugin_trusted()` and a property `inherit_tools` (true only for a trusted plugin profile with `plugin_tools is None`). `load_tool_policy` for a plugin profile returns `core_tools = []` when untrusted, `INHERIT_CORE` (every namespace any `CC_TOOL_MAP` target uses, as `ns:*` tokens) when inheriting, else `plugin_tools`. `resolve_child_allowed(..., *, inherit=False, exclude=())` returns `set(parent_rights)` when `inherit`, else today's intersection, then subtracts `registry.expand(exclude)`. Binding `INHERIT_CORE` against the child's view binds exactly the parent rights in those namespaces; other rights (MCP) stay discoverable through the view.
6. **`disallowedTools` / `disallowed-tools`** subtract after expansion (`exclude`), so `Bash` also removes the `read_shell`/`kill_shell` companions and works against `ns:*` requests.
7. **Child graph cache key.** `get_child_graph` now resolves the child profile and `allowed` before the cache lookup and keys on `_fingerprint(parent_rights) + _fingerprint(allowed)` (kept parent-rights part so `tests/test_subagents.py::test_graph_cache_distinct_for_different_rights` stays valid). A trust grant or revoke therefore never reuses a toolless or tool-holding compile.
8. **Headless (D66).** This PR introduces the one run-config key `configurable["plugins_headless"]: bool` (PR 6 and later consume it, never re-add it): `TurnRunner._build_config` sets `self._plugins_headless()` (so `-p` with TUI parity is `False`, a queue job is `True`), `ChatSession._make_config` sets `False` (the REPL is interactive), and `orchestrator.run_subagent` copies the parent's value into `child_config` as `cfg.get("plugins_headless", True)`. A missing key means headless (inert); the queue `WorkerPool` config sets nothing and so stays headless. `SpawnContext` gets no headless field: `run_subagent` derives `headless = cfg.get("plugins_headless", True) is not False` from the parent config and passes it to `get_child_graph(..., headless=headless)`, which gives a plugin profile `allowed = set()`.
9. **Plugin agent tools are a consent fact.** Every plugin agent component whose `tools` maps to a non-empty set, or is absent (inherit), gets a `permission_widen` grant (`agent <name> uses tools: <ziro names>` / `agent <name> inherits the parent's tools`), so the installer's consent manifest asks for trust and `installer.commit(..., "install")` records it. Without this a plugin with only agents never records trust and D7 could never hand tools over.
10. **Trusting discovered plugins (D65).** Claude-Code-installed plugins have no trust path today (`/plugins trust` is an alias of the staged-install confirm). This PR owns the one trust command for every discovered plugin, whatever its `origin` (`claude-code`, `marketplace` (Ziro installed or native root), `inline`, `skills-dir`): `/plugins trust <id>` and `/plugins untrust <id>` (TUI and REPL) and `ziro plugin trust <id>` / `ziro plugin untrust <id>`. They look the id up in the registry, print the consent manifest (`render_consent_manifest(build_consent_manifest(plugin))`), then call `trust.record_plugin_trust(plugin.id, <plugin dir>)` (keyed by `plugin_content_hash`, so any later edit revokes it) or `trust.revoke_plugin_trust(plugin.id)`. Typing the id is the consent. Under `ZIRO_STRICT_SECURITY` the record is still written and the notice says dangerous parts stay inert. `/plugins confirm` (and `yes`) keep the staged-install meaning; `/plugins trust` with no argument or with `safe`/`safe-only`/`safeonly` also keeps it (today's alias). PR 7 adds no trust command and uses this one for `inline/<name>` plugins.
11. **`model` aliases.** `opus`, `fable` -> `${PLANNING_MODEL}`; `sonnet` -> `${EXECUTION_MODEL}`; `haiku` -> `${FAST_EXECUTION_MODEL}`; a trailing `[...]` (as in `sonnet[1m]`) is stripped first; a `claude-` id maps by the first of `opus`, `fable`, `sonnet`, `haiku` that is one of its `-` separated parts; `inherit`, missing, anything else -> `None`. Tokens come from `ziro.llm.model_tiers.TIER_TOKENS` and the alias table is checked against `ziro.state.env_store.MODEL_TIERS` at import.
12. **`effort`** (D88, replaces D41's collapse): one to one, `low`, `medium`, `high`, `xhigh`, `max` (lowercased) map to themselves, anything else (including `off`) is `None`; a test asserts every value is in `ziro.core.config.VALID_REASONING_EFFORTS`, which Task 2 extends to `("high", "medium", "low", "off", "xhigh", "max", "")` (the module itself does not import `ziro.core.config`, which freezes env). Whether a model can take the level is decided later, at adapter build (decision 33).
13. **Agent `skills`** are preloaded (D40), not a scope: plugin profiles keep `skills=[]` and store the first 32 names in `preload_skills`. `run_subagent` prepends `Skill '<id>':\n<SKILL.md body>` blocks (one per found skill, `<id>` = the part after the last `:`) before the task in the child's first message; a name the child library does not have is skipped with `logger.info`.
14. **Agent `color`** must be one of `red blue green yellow purple orange pink cyan`, else ignored; the TUI shows it as a coloured dot before the background `SubagentDone` notice (Rich names `red blue green yellow purple orange1 pink1 cyan`). No other surface changes.
15. **Agent `background: true`** forces a detach in `spawn_subagent` (`resolve_background(policy.background, background or forced)`, so `policy.background: never` still wins and headless still blocks). `dispatch_subagents` is unchanged.
16. **Ignored agent fields:** `permissionMode`, `hooks`, `mcpServers`, `initialPrompt` are never read for plugin agents. `isolation` and `experimental` produce the import note `agent "<name>": "<key>" is not supported in Ziro`. `memory` and `autoCompactWindow` are honored (D99, decision 36) and produce no note. Missing description -> `Agent from <seg> plugin`.
17. **Import note wording not given by the spec:** skill/command `paths` -> `skill "<name>": "paths" is ignored (Ziro has no file-activity signal)`. The D37 note is used verbatim: `command "<name>" is shadowed by a skill of the same name`.
18. **Where frontmatter lands.** A post-step `ziro.plugins.frontmatter.apply_frontmatter(plugin, plugin_dir)` (defined in `ziro/plugins/frontmatter.py`, the only plugin-specific part; the parsers it calls live in `ziro/skills/frontmatter.py`, decision 31) runs at the end of `import_claude_code`: it stores the raw frontmatter in `payload["frontmatter"]` for every skill and command (re-read from `plugin_dir / comp.path` when the payload has none; synthesized from PR 1's object-map payload keys `description`, `argument_hint`, `model`, `allowed_tools` for `.json`/`plugin.json` commands), stores D35 skill hooks as `payload["hooks"]` (the CC event map, `once` kept; registration is PR 3), adds grants (decision 9, `permission_widen` for `allowed-tools`, `shell_exec` for a skill body with shell blocks) and import notes (decisions 16 and 17). It never raises (each component in its own `try`).
19. **`disable-model-invocation: true`** skills are dropped in `SkillLibrary._read_source`, which is the one place every model-facing path reads (search index, catalog, context provider, `load_skill_ref`, `load_skill`). They stay runnable from `#` (the palette reads plugin components, not the library). `/skills` listings no longer show them either.
20. **`when_to_use`** is appended to the catalog description with one space; combined text capped at 1,536 characters. The search index already contains the whole SKILL.md text, so search needs no change.
21. **`#` naming (D37).** Prefix `<seg>` = `plugin.id.rsplit("/", 1)[-1]`; skills `#<seg>:<name>` (`name` = frontmatter `name` or the component name); commands `#<seg>:<component name>` with the last `:` segment replaced by frontmatter `name` when set; no second prefix when the name already starts with `<seg>:`; all lowercased (`CommandRegistry.dispatch` lowercases). Same-plugin skill and command clash: the skill is registered, the command skipped and noted. Two plugins producing one name: first registered wins (unchanged).
22. **Substitution semantics (D36, D95, which replaces D71).** One argument standard everywhere: `$ARGUMENTS[N]` and `$N` are 0-based (`$0` is the first argument), as in current CC, through the one function `ziro.skills.frontmatter.substitute_arguments` (and its private `_substitute`, which `invocables.render_invocable` reuses). `prompt_macros.expand_template` (the `$1`-first function) is deleted in Task 9; its three positional tests in `tests/test_prompt_macros.py` (`test_expand_positional`, `test_expand_missing_positional_is_empty`, `test_expand_quoted_positional`) are rewritten to the 0-based numbering on `substitute_arguments`, and its other four tests (`test_expand_arguments`, `test_expand_at_file_inlines`, `test_expand_at_file_missing_kept_literal`, `test_expand_at_file_traversal_rejected`) move, assertions unchanged, onto `substitute_arguments` and `prompt_macros._inline_files` (a rewrite this plan names, runbook "Never" exception). `$name` uses the `arguments` frontmatter positionally. `\$` yields a literal `$` and is never a placeholder. Unconsumed non-empty args append `\n\nARGUMENTS: <args>`. `@path` inlining (`prompt_macros._inline_files`) runs after substitution on non-shell text only.
23. **Variables in `#` bodies:** order is escape-protect, `expand_plugin_vars` (PR 1), then `${CLAUDE_SKILL_DIR}` (skill dir, forward slashes; empty for commands), `${CLAUDE_SESSION_ID}` (thread id), `${CLAUDE_EFFORT}` (session `reasoning_effort` or empty), then shell-block split, then arguments. For model reads, `ZiroDefaults.read` additionally replaces `${CLAUDE_SKILL_DIR}` in plugin skill files; session id and effort stay literal there (no thread at read time).
24. **Shell blocks.** Forms: `` !`cmd` `` and a fenced ```` ```! ... ``` ```` block. Trusted plugin: each block becomes one command, args substituted with shell quoting (`shlex.quote` for `bash`; PowerShell single quotes `'...'` with `'` doubled for `shell: powershell`), a `powershell` block is sent as `pwsh -NoProfile -NonInteractive -Command <shlex-quoted text>`. Untrusted: `discovery._strip_shell_blocks` (today's behavior). Verdict per block: `apply_mode` over the agent's `load_permissions()` and modes overlay for `shell:run_shell` (durable grants honored, thread grants not consulted), plus the git overlay (`classify_git` `commit` or `destructive` -> ask) except in `auto` mode. `deny` aborts, `ask` shows `ApprovalModal` (options `allow`, `deny` only, never remembered) with payload `{"tool": "shell:run_shell", "args": {"command": <redacted>}, "chip": "plugin command", "plugin_id": <id>}`, `allow` runs. The run calls the registry's own `shell:run_shell` tool with `{"command": cmd}` and config `{"configurable": {**session.config["configurable"], "interactive": False}}` (a timeout kills, never escalates) on the graph loop. Non-zero exit, a timeout, a gate refusal or `shell:run_shell` not registered aborts the macro with a visible notice and no turn. Output (stdout section of the result, trailing newline stripped) replaces the block with every `@` escaped as `\@` (`io/references._REF` needs whitespace before `@`, so `\@path` is never a reference).
25. **Inline runs (D87, amends D34).** An inline skill or command run from `#` starts the turn, so its `model` (tier token on the active provider), `effort` and `disallowed-tools` apply to that whole turn (decision 32). A skill the model loads mid-turn (`load_skill_ref`, `load_skill`) still ignores them. `/plugins info` prints `#<name>: model, effort and disallowed-tools apply to the turn it starts from #; ignored when the model loads it` for such a skill, and `#<name>: model, effort and disallowed-tools apply to the turn it starts from #` for such a command.
26. **Fork (D34, D69).** Only `#` runs fork. A model-loaded `context: fork` skill (`load_skill_ref`, `load_skill`) runs inline (its body is the tool result), and `/plugins info` prints `#<name>: context: fork applies only when run from #` for every `context: fork` skill (D69 wording, Task 8 `component_detail_lines`). Child selection: frontmatter `agent` as a library id, else `<seg>:<agent>`, else the generic child. The generic child has id `fork`, the parent's persona (`parent_profile.load_agent_config().system_prompt`), and is a plugin profile owned by the skill's plugin with `plugin_tools=None` (inherit, trust-gated like D7); `allowed_children` is extended by `fork` for this run only (`denylist` containing `fork` still blocks it; `max_depth`, spawn caps and both ceilings apply). `model`/`effort`/`disallowed-tools` override a named `AgentProfile` child through `dataclasses.replace`; a non-`AgentProfile` child (SDK `SpecProfile`) gets no override. `background` default `true`: detached run on an interactive session (TUI), its completion arrives through the existing `SubagentDone` notice; on the REPL (no `interactive` key) and with `background: false` it blocks, and the result becomes the next turn's prompt `Result of #<name>:\n<rendered result>`.
27. **Front-end hand-off.** A macro with no shell commands and no fork keeps today's `pending_human` path. Otherwise the handler sets `pending_macro: PendingMacro` (new attribute on `TurnRunner` and `ChatSession`), and `ziro_cli/commands/macro_runner.py::finish_pending_macro` runs blocks and fork: the TUI from an exclusive worker (`approve=self._approve`, `submit=self._submit`), the REPL inline (`approve` runs `render_interactive` in `asyncio.to_thread`).
28. **`argument-hint`** is a new `Command.argument_hint: str = ""` field; the `#` palette row label is `<short> <hint>`.
29. **Shell in plugin agents (D70, extended by D94).** A mapped `Bash`/`PowerShell` (`shell:run_shell`) reaches a plugin child only through `resolve_child_allowed`, the spawn ceiling (`ceiling_withheld`) and the child's own permission policy, exactly like a native subagent. By default nothing adds a plugin-specific allow, so where a native child would be denied shell, a plugin child is too. The one opt-in is `agent_shell` (decision 34). This is stated in `/plugins info` (Task 8 `component_detail_lines`, wording `agent <id>: shell follows Ziro's subagent rules (parent rights, spawn ceiling, the child's own permission policy) and can be denied where Claude Code allows it; list the plugin in plugin_config.yaml agent_shell to use the parent's shell rules`, printed for every plugin agent whose mapped tools include `shell:run_shell` or that inherits) and in AGENTS.md (Task 14).
30. **Tool map `LSP` (D57, D76).** `CC_TOOL_MAP["LSP"] == ("lsp:*",)` (decision 1); PR 8 registers the namespace.
31. **One frontmatter parser (D86).** Every SKILL.md and command frontmatter read goes through `ziro/skills/frontmatter.py`: the splitter (`split_frontmatter`/`read_frontmatter`, PR 1) then `parse_skill_frontmatter`. The parse sites found in the code: `ziro/sources/skills.py::SkillLibrary._read_source` (native skills from every root, bundled `ziro/skills/*`, and plugin skills through `ZiroDefaults`; Task 7 routes it), `ziro/plugins/manifest.py` `_skills`/`_commands`/`_agents` (PR 1, already on `read_frontmatter`), `ziro/core/agent_md.py::parse_agent_md_text` (PR 1, delegates), and `ziro/plugins/frontmatter.py::apply_frontmatter` (Task 4). `rag/retriever.py` (`search_skills`, `load_skill_ref`, `load_skill`), `skills/loader.py` and `context/skills.py` read only `SkillMeta` or the raw text through `SkillLibrary`, and `prompt_macros` reads only the component payload, so none of them parses frontmatter itself and none changes for D86. Three layers in `SkillFrontmatter`: (1) Agent Skills core `name`, `description`, `license: str | None`, `compatibility: str | None`, `metadata: dict[str, str]` (non-`str` keys dropped, values `str()`), `allowed_tools`; (2) the D33 CC extensions (decision fields of Task 3); (3) unknown keys ignored (`extra="ignore"`). The parser never rejects: `name` that breaks the open-standard rules or differs from its folder is kept as written (CC override). Open-standard violations are reported only by `validate_open_standard(fm: Mapping[str, object]) -> list[str]`, which PR 7's validator calls for warnings (exact strings in Task 3; both `allowed-tools` forms never warn; the name-versus-folder warning is PR 7's own `SKILL_NAME_FOLDER`, because this function sees no folder). Native skills keep today's `name` (`fm name or skill id`, a scalar `str()`-ed) and `description` (`str()` and stripped) and gain `disable-model-invocation` and `when_to_use` (Task 7); `user-invocable` is parsed for them but has no effect (native skills are not on the `#` palette).
32. **Per-turn override seam (D87).** There is no per-turn model seam today: `TurnRunner._build_llm` and `ChatSession._build_override_llm` bind the model and effort at graph build, `make_agent_node` binds `core_tools + meta_tools + active`. The seam is the turn boundary: `invocables.turn_overrides(inv) -> dict[str, object] | None` (`{"model": <tier token>, "effort": <level>, "exclude_tools": [<ziro names>]}`, unset keys omitted, `None` when nothing is set or the entry is `context: fork`) is stored in the turn's `HumanMessage.additional_kwargs["ziro_turn_overrides"]` (key constant `ziro.graph.state.TURN_OVERRIDES_KEY`) by `make_invocable_command` and `finish_pending_macro`. `TurnRunner.run_turn` wraps its interrupt loop in `async with self._turn_overrides(human.additional_kwargs.get(TURN_OVERRIDES_KEY))`; the REPL `_process` wraps its loop in `async with session.turn_overrides(...)`. Entering: save `model_override`, `provider_override`, `reasoning_effort` (REPL: `llm`, `active_model`, `active_provider`, `reasoning_effort`), set the model to `resolve_model_token(token, active_provider)` with the provider pinned to the active one (provider and model stay one pair), set the effort, rebuild with the light path (`_rebuild_graph` / `_build_override_llm` + `_bind_graph`, no MCP reconnect, nothing persisted to the thread), then set `configurable["turn_exclude_tools"] = list(exclude)`. Leaving (always, in `finally`): restore and rebuild again. `agent_node` drops every bound tool whose qualified name is in `set(registry.expand(cfg.get("turn_exclude_tools") or []))` and `dynamic_tool_node` answers a call to one with the error `Tool '<name>' is disallowed for this turn by the skill that started it.` (status `error`, before the F06 gate).
33. **Effort support (D88).** `LLMAdapter.supported_efforts(cls, model: str) -> frozenset[str]` is a classmethod with the default `frozenset({"off", "low", "medium", "high"})`; overrides: `AnthropicAdapter` `_THINKING_EFFORTS | {"off"}` (all five levels for every model: the adapter already sends `xhigh` and `max` as `output_config.effort`), `OpenrouterAdapter` `frozenset({"off", "low", "medium", "high", "xhigh"})` (OpenRouter's `reasoning.effort` values), `OpenAIAdapter` the default set, stated explicitly. Custom providers use these classes by style, so they inherit the same answer. `ziro.llm.registry.clamp_effort(effort: str | None, supported: frozenset[str], *, provider: str, model: str) -> str | None`: `None`, `""`, `off` and any value outside `EFFORT_ORDER = ("low", "medium", "high", "xhigh", "max")` pass through; else walk down `EFFORT_ORDER` from the requested level to the first level that is in `supported` and not `ziro.llm.capabilities.effort_rejected(model, provider, level)`; none left gives `""` (no reasoning). A changed level logs `logger.info("reasoning effort {} is not supported by {} on {}; using {}", ...)` once per `(provider, model, requested)` (`_CLAMP_LOGGED` set). `build_adapter` calls it with `adapter_cls.supported_efforts(model)` (skipped when the class has no such attribute: test doubles) and stores `adapter._ziro_build = AdapterBuild(provider, model, max_tokens, effort, temperature, retry_cfg)` (frozen dataclass; `AttributeError` on a double is ignored). Runtime fallback: `agent_node`'s model-call `except` branch, before the media check, when `_is_bad_request(exc)` and `"effort"` or `"reasoning"` is in `str(exc).lower()`: `ziro.llm.registry.lower_effort_adapter(adapter, thread)` marks `effort:<level>` rejected through the existing `mark_rejected(model, provider, {"effort:<level>"})` (thread `None`: a model fact) and rebuilds with `build_adapter` (whose clamp now skips the rejected level, so the retry is one level lower); `agent_node` keeps the new adapter for the rest of the graph's life and re-sends the same request once; `None` (no `_ziro_build`, effort unset) re-raises. The `/think` lists (`ziro_cli/commands/builtins.py::_EFFORTS`, the TUI `/think` branch in `ZiroTUI._handle_command`, `--think` choices in `ziro_cli/main.py`) gain `xhigh` and `max`; the Ctrl+T cycle (`ZiroTUI._THINK_CYCLE`) is unchanged (off, low, medium, high).
34. **`agent_shell` (D94).** `PluginsSection.agent_shell: _GlobList` (description `Plugin ids, or "*", whose agents may use shell under the parent's shell rules. Trusted plugins only; a parent that asks before shell still withholds it.`) and `PluginConfig.agent_shell: tuple[str, ...] = ()`, passed through by `load_plugin_config`. Entries are exact plugin ids or `"*"` (no globs, D94 wording). `ziro.plugins.agents.agent_shell_allowed(plugin_id: str, gate: PluginConfig | None) -> bool` is `gate is not None and ("*" in gate.agent_shell or plugin_id in gate.agent_shell)`. `run_subagent` passes `agent_shell=agent_shell_allowed(owner, cfg.get("plugin_gate"))` (owner = the child profile's `plugin_owner`, `False` for non-plugin children) to `get_child_graph`, which, only for a plugin profile that is trusted and not headless, builds the child from `dataclasses.replace(profile, agent_shell=True)`; `AgentProfile.agent_shell: bool = False`, and `load_permissions()` for such a profile returns the loaded policy with `"shell:*"` appended to `allow` (this lifts only the child's own `dangerous_default_deny`; parent rights and `ceiling_withheld` still run first, so shell reaches the child only when the parent's own verdict for it is `allow`, and a parent that asks before shell withholds it). The cache key gains `agent_shell`. Consent: `apply_frontmatter` adds the grant `permission_widen` `agent <name> can use shell under the parent's rules when plugin_config.yaml agent_shell lists this plugin` to every agent whose mapped tools include `shell:run_shell` or that inherits, so trusting the plugin records it.
35. **Schema regeneration.** D88 changes the user-facing description of `reasoning_effort` (`MetaConfig`: `high, medium, low, xhigh, max or "off". Quote "off": bare off is YAML false and reads as unset. Unset uses the environment default. A level the model does not support is lowered to the nearest supported one.`; `FlavourSpec`: `Reasoning effort the flavour sets: high, medium, low, xhigh, max or "off".`) and D94 adds `agent_shell`; both regenerate `apps/web/public/schemas/v1/*.schema.json` with `uv run ziro schema --write` in their task.
36. **`autoCompactWindow` and `memory` (D99, amends D40).** Parsing: `AgentFrontmatter.auto_compact_window: int | None` (key `autoCompactWindow`, a positive `int` or digit string, else `None`) and `AgentFrontmatter.memory: Literal["user", "project", "local"] | None` (a string, stripped and lowercased, one of the three, else `None`). Compaction: the code has no per-child window seam other than the profile's `CompactionConfig` (`build_graph` -> `graph.py::_build_compaction_node` and the tool-message cap both call `profile.load_compaction_config()` then `compaction/window.py::resolve_context_window`, whose first rule is `cfg.model_context_window`), so `AgentProfile.auto_compact_window: int | None = None` and `AgentProfile.load_compaction_config()` returns `cfg.model_copy(update={"model_context_window": self.auto_compact_window})` when it is set; the trigger and target (`trigger_tokens`, `target_tokens`) then use that window in place of the model's. `get_child_graph`'s `resolve_output_budget` call does not read the window and is unchanged. Memory: Ziro's memory tools (`memory:search_memory`, `read_memory`, `save_memory`, `forget_memory`, `load_project_memory`) are registered once in the parent's registry (`tools/bootstrap.py` -> `memory/tools.py::make_memory_tools`) and close over the parent's profile and `MemoryConfig`, so the child's scope cannot come from the child's profile; it comes from the run config, which every memory read site already resolves through `memory/scopes.py::resolve_scopes` / `agent_scope`. Type `ziro.memory.scopes.AgentMemory = Literal["user", "project"]`; `ziro.plugins.agents.cc_memory_scope(value: str | None) -> AgentMemory | None` maps `user` -> `"user"`, `project` and `local` -> `"project"` (Ziro memory has no "local, not shared" layer), anything else `None`; `AgentProfile.agent_memory: AgentMemory | None = None` (the name avoids `memory_scope`, which `tests/test_onboarding_threads_index.py::test_no_dangling_memory_scope_or_owner_agent_references` bans under `ziro_cli`). `load_tool_policy` for a trusted plugin profile with `agent_memory` set appends `"memory:*"` to its `core_tools` (after the mapped or `INHERIT_CORE` list; untrusted stays `[]`), so the child gets the memory tools only when the parent holds them (`resolve_child_allowed`). `run_subagent` adds `"agent_memory": <value>` to `child_config["configurable"]` when the child profile's `agent_memory` is set. `resolve_scopes` and `agent_scope` read `configurable.get("agent_memory")`: `"user"` or `"project"` keeps only the `agent` scope (still filtered by `cfg.scopes`), with `workspace=None` for `"user"` (namespace `("memory", user_id, agent_id)`, `memory/ziro_provider.py::agent_layers`) and the run's workspace for `"project"` (the `_ws/<workspace key>/<agent_id>` layers); any other value or a missing key is today's behavior. Writes need no change: `child_write_kinds` already gives a plugin child (no `write_scopes`) `["agent"]`. The child's agent id is its plugin agent id (`fd:keeper`), so each plugin agent has its own memory.

## Review Focus

1. A plugin agent with `tools:` absent under a HITL-gated parent must not get `shell:*` or `fs_write:*`, and under any parent must not get a tool outside the parent's rights. Tests: Task 6 `test_inherit_under_hitl_parent_loses_shell_and_write`, `test_inherit_never_exceeds_parent_rights`.
2. An untrusted plugin agent spawns toolless whatever `tools:` says, and so does a trusted one in a queue job or any run whose config lacks `plugins_headless: False`. Tests: Task 5 `test_untrusted_plugin_agent_requests_nothing`, Task 6 `test_headless_plugin_agent_gets_nothing`, `test_missing_headless_key_means_headless`.
3. Granting trust after a toolless spawn must not reuse the cached toolless child graph. Test: Task 6 `test_trust_change_rebuilds_child_graph`.
4. A shell block never runs without the plugin being trusted, never bypasses a `deny`, never skips the modal on `ask`, and its output can never become an `@` reference. Tests: Task 8 `test_untrusted_blocks_are_stripped`, Task 10 `test_deny_aborts_without_running`, `test_ask_shows_chip_and_deny_aborts`, Task 8 `test_fill_escapes_at`.
5. `disable-model-invocation` skills never reach the model (search, catalog, `load_skill_ref`) yet still run from `#`. Tests: Task 7, Task 8.
6. Native `.agent.md` subagents behave exactly as before (comma `tools:` still ignored, list honored). Test: Task 5 `test_native_agent_md_unchanged`.
7. `agent_shell` never gives shell under a HITL-gated parent, never to an untrusted or headless plugin child, and never wider than the parent's own shell verdict. Tests: Task 6b `test_agent_shell_hitl_parent_still_withholds_shell`, `test_agent_shell_untrusted_or_headless_gets_no_shell_allow`, `test_agent_shell_lifts_child_default_deny_only_when_listed`.
8. A `#` turn override always restores the session's model, effort and tools, even when the turn raises. Tests: Task 9b `test_turn_overrides_apply_and_restore`, `test_turn_overrides_restore_on_error`.
9. Native skills keep their catalog name and description through the one parser. Test: Task 7 `test_bundled_skills_keep_name_and_description`.
10. A plugin agent's `memory` never gives memory tools to an untrusted plugin or past the parent's rights, and keeps the child on its own agent scope only (no user or project notes); a run without `agent_memory` resolves scopes exactly as before. `autoCompactWindow` changes only that child's window. Tests: Task 6c `test_untrusted_memory_agent_gets_no_memory_tools`, `test_agent_memory_key_limits_scopes_to_the_agent`, `test_run_subagent_threads_agent_memory`, `test_auto_compact_window_replaces_model_window`.

---

### Task 1: `ziro/plugins/tool_map.py`

**Files:**
- Create: `packages/ziro-core/src/ziro/plugins/tool_map.py`
- Test: `tests/test_plugin_tool_map.py`

**Interfaces:**
- Produces (section 14 names exactly, plus two module constants):
  - `CC_TOOL_MAP: dict[str, tuple[str, ...]]` (decision 1), `ALWAYS_DROPPED: frozenset[str]`, `LOCAL_NAMESPACES: frozenset[str]`, `INHERIT_CORE: tuple[str, ...] = tuple(sorted({t.split(":", 1)[0] + ":*" for ts in CC_TOOL_MAP.values() for t in ts}))`.
  - `cc_to_ziro(names: Iterable[str]) -> list[str]`: order preserved, duplicates removed, unknown and `ALWAYS_DROPPED` names dropped, `(...)` suffix ignored, `mcp__` rules of decision 1.
  - `ziro_to_cc(name: str) -> str | None` (decision 2).
  - `cc_tool_input(ziro_name: str, args: Mapping[str, object]) -> dict[str, object]` and `ziro_tool_args(cc_name: str, tool_input: Mapping[str, object]) -> dict[str, object]` (decision 3; `ziro_tool_args` picks the first Ziro tool in table order whose CC name matches).
- Consumes: nothing.

- [x] **Step 1: Write the failing tests**

```python
# tests/test_plugin_tool_map.py
from ziro.plugins.tool_map import (
    CC_TOOL_MAP, INHERIT_CORE, cc_to_ziro, cc_tool_input, ziro_to_cc, ziro_tool_args,
)


def test_feature_dev_read_tools_map_in_order_deduped():
    got = cc_to_ziro(["Glob", "Grep", "LS", "Read", "NotebookRead", "WebFetch",
                      "TodoWrite", "WebSearch", "KillShell", "BashOutput"])
    assert got == ["fs:glob_files", "fs:grep", "fs:read_file", "webfetch:web_fetch",
                   "tasks:write_todos", "tasks:update_todo", "websearch:web_search",
                   "shell:kill_shell", "shell:read_shell"]


def test_unknown_and_always_dropped_names_fail_closed():
    assert cc_to_ziro(["read", "NotebookEdit", "AskUserQuestion", "EnterPlanMode",
                       "ExitPlanMode", "ScheduleWakeup", "Workflow", "Bogus"]) == []


def test_parentheses_ignored_agent_and_task_map_to_subagent():
    assert cc_to_ziro(["Bash(git add:*)", "Agent(explorer, reviewer)", "Task"]) == [
        "shell:run_shell", "subagent:*"]


def test_mcp_names():
    assert cc_to_ziro(["mcp__github__list_issues", "mcp__plugin_telegram_telegram__reply",
                       "mcp__srv", "mcp__other__*"]) == [
        "github:list_issues", "telegram:telegram:reply", "srv:*", "other:*"]


def test_inherit_core_covers_every_target_namespace():
    ns = {t.split(":", 1)[0] for ts in CC_TOOL_MAP.values() for t in ts}
    assert set(INHERIT_CORE) == {f"{n}:*" for n in ns}
    assert "shell:*" in INHERIT_CORE and "fs_write:*" in INHERIT_CORE


def test_ziro_to_cc():
    assert ziro_to_cc("fs:read_file") == "Read"
    assert ziro_to_cc("shell:run_shell") == "Bash"
    assert ziro_to_cc("subagent:spawn_subagent") == "Agent"
    assert ziro_to_cc("lsp:hover") == "LSP"
    assert ziro_to_cc("github:list_issues") == "mcp__github__list_issues"
    assert ziro_to_cc("telegram:telegram:reply") == "mcp__plugin_telegram_telegram__reply"
    assert ziro_to_cc("memory:save_memory") is None


def test_tool_input_roundtrip():
    cc = cc_tool_input("fs_write:edit_file", {"path": "a.py", "old": "x", "new": "y", "count": 0})
    assert cc == {"file_path": "a.py", "old_string": "x", "new_string": "y", "replace_all": True}
    assert ziro_tool_args("Edit", cc) == {"path": "a.py", "old": "x", "new": "y", "count": 0}
    assert ziro_tool_args("Edit", {"file_path": "a", "old_string": "o", "new_string": "n",
                                   "replace_all": False})["count"] == 1
    assert cc_tool_input("fs:grep", {"pattern": "p", "output_mode": "files"})["output_mode"] == "files_with_matches"
    assert ziro_tool_args("Bash", {"command": "ls", "run_in_background": True}) == {
        "command": "ls", "background": True}
    assert cc_tool_input("shell:run_shell", {"command": "ls", "cwd": "x"}) == {"command": "ls"}
    assert cc_tool_input("github:list_issues", {"q": 1}) == {"q": 1}
```

- [x] **Step 2: Run** `uv run pytest tests/test_plugin_tool_map.py -q -p no:cacheprovider`. Expected: FAIL, `ModuleNotFoundError: No module named 'ziro.plugins.tool_map'`.
- [x] **Step 3: Implement** the interfaces above. Module docstring names D6 and says the table is fail closed. Argument tables are a private `_ARGS: dict[str, tuple[str, dict[str, str]]]` (Ziro qname -> (CC name, ziro arg -> CC arg)); value transforms for `output_mode` and `count`/`replace_all` are two small private functions. Only stdlib imports.
- [x] **Step 4: Run** the same command. Expected: PASS. `uv run mypy .`: `Success`.
- [x] **Step 5: Commit** `feat(plugins): CC tool name and tool input map` (trailer).

### Task 2: `ziro/plugins/model_map.py` and the `xhigh`/`max` levels

**Files:**
- Create: `packages/ziro-core/src/ziro/plugins/model_map.py`
- Modify: `packages/ziro-core/src/ziro/core/config.py` (`VALID_REASONING_EFFORTS = ("high", "medium", "low", "off", "xhigh", "max", "")`, comment: D88, a level a model cannot take is lowered at adapter build)
- Test: `tests/test_plugin_model_map.py`

**Interfaces:**
- Produces: `cc_model_to_token(value: str | None) -> str | None` (decision 11); `cc_effort_to_ziro(value: str | None) -> str | None` (decision 12, one to one); `VALID_REASONING_EFFORTS` with `xhigh` and `max` (D88). Module-level `_ALIAS: dict[str, str] = {"opus": "planning", "fable": "planning", "sonnet": "execution", "haiku": "fast_execution"}` and an import-time `assert set(_ALIAS.values()) <= set(MODEL_TIERS)` replaced by an explicit `if ...: raise RuntimeError("model_map alias names an unknown tier")` (asserts vanish under `-O`).
- Consumes: `ziro.llm.model_tiers.TIER_TOKENS` (inverted to tier -> token), `ziro.state.env_store.MODEL_TIERS`.

- [x] **Step 1: Write the failing tests**

```python
# tests/test_plugin_model_map.py
import pytest

from ziro.plugins.model_map import cc_effort_to_ziro, cc_model_to_token


@pytest.mark.parametrize("value,token", [
    ("opus", "${PLANNING_MODEL}"), ("fable", "${PLANNING_MODEL}"),
    ("sonnet", "${EXECUTION_MODEL}"), ("Haiku", "${FAST_EXECUTION_MODEL}"),
    ("sonnet[1m]", "${EXECUTION_MODEL}"),
    ("claude-opus-4-1-20250805", "${PLANNING_MODEL}"),
    ("claude-3-5-sonnet-latest", "${EXECUTION_MODEL}"),
    ("claude-haiku-4-5", "${FAST_EXECUTION_MODEL}"),
    ("inherit", None), (None, None), ("", None), ("gpt-4o", None), ("claude-unknown", None),
])
def test_model_alias_to_tier_token(value, token):
    assert cc_model_to_token(value) == token


def test_token_resolves_on_active_provider_with_fallback(monkeypatch):
    from ziro.llm.model_tiers import resolve_model_token

    monkeypatch.setenv("OPENROUTER_EXECUTION_MODEL", "acme/exec")
    assert resolve_model_token(cc_model_to_token("sonnet"), "openrouter") == "acme/exec"
    monkeypatch.delenv("OPENROUTER_EXECUTION_MODEL")
    monkeypatch.setenv("OPENROUTER_MODEL", "acme/base")
    assert resolve_model_token(cc_model_to_token("sonnet"), "openrouter") == "acme/base"


@pytest.mark.parametrize("value,effort", [
    ("low", "low"), ("medium", "medium"), ("high", "high"), ("xhigh", "xhigh"),
    ("MAX", "max"), ("off", None), (None, None), ("turbo", None),
])
def test_effort_map_one_to_one(value, effort):
    assert cc_effort_to_ziro(value) == effort


def test_effort_values_are_valid_ziro_efforts():
    from ziro.core.config import VALID_REASONING_EFFORTS

    assert {"xhigh", "max"} <= set(VALID_REASONING_EFFORTS)
    for v in ("low", "medium", "high", "xhigh", "max"):
        assert cc_effort_to_ziro(v) in VALID_REASONING_EFFORTS
```

- [x] **Step 2: Run** `uv run pytest tests/test_plugin_model_map.py -q -p no:cacheprovider`. Expected: FAIL, `ModuleNotFoundError`.
- [x] **Step 3: Implement.** Lowercase and strip; `re.sub(r"\[[^\]]*\]$", "", v)`; exact alias; else when `v.startswith("claude-")`, the first family in `("opus", "fable", "sonnet", "haiku")` present in `v.split("-")`. Effort: `v in ("low", "medium", "high", "xhigh", "max")` returns `v`. Extend `VALID_REASONING_EFFORTS` in `ziro/core/config.py`.
- [x] **Step 4: Run** `uv run pytest tests/test_plugin_model_map.py tests/test_config.py -q -p no:cacheprovider`. Expected: PASS. `uv run mypy .`: `Success`.
- [x] **Step 5: Commit** `feat(plugins): CC model alias and one-to-one effort map onto Ziro tiers and levels` (trailer).

### Task 2b: Effort support per adapter, downgrade and runtime fallback (D88)

**Files:**
- Modify: `packages/ziro-core/src/ziro/llm/adapter.py` (`LLMAdapter.supported_efforts` classmethod, default set), `packages/ziro-core/src/ziro/llm/providers/anthropic/adapter.py`, `packages/ziro-core/src/ziro/llm/providers/openrouter/adapter.py`, `packages/ziro-core/src/ziro/llm/providers/openai/adapter.py` (each `supported_efforts`, decision 33), `packages/ziro-core/src/ziro/llm/registry.py` (`EFFORT_ORDER`, `AdapterBuild`, `clamp_effort`, `lower_effort_adapter`, `build_adapter` calls `clamp_effort` and stores `_ziro_build`), `packages/ziro-core/src/ziro/llm/capabilities.py` (`effort_rejected`), `packages/ziro-core/src/ziro/graph/nodes.py` (`make_agent_node`: `_llm_box: list[LLMAdapter] = [llm]`, `llm_with_tools = _llm_box[0].bind_tools(tools)`, the effort branch first in the model-call `except`), `packages/ziro-cli/src/ziro_cli/commands/builtins.py` (`_EFFORTS = ("high", "medium", "low", "off", "xhigh", "max")`, `/think` usage text lists them), `packages/ziro-cli/src/ziro_cli/tui/app.py` (the `name == "think"` branch: same tuple and usage text), `packages/ziro-cli/src/ziro_cli/main.py` (`--think` `choices=["high", "medium", "low", "off", "xhigh", "max"]`), `packages/ziro-core/src/ziro/core/agent_models.py` (`MetaConfig.reasoning_effort` description, decision 35), `packages/ziro-core/src/ziro/core/flavours.py` (`FlavourSpec.reasoning_effort` description), `apps/web/public/schemas/v1/*.schema.json` (regenerated)
- Test: `tests/test_llm_effort_support.py`

**Interfaces:**
- Produces: `LLMAdapter.supported_efforts(model: str) -> frozenset[str]` (classmethod, every adapter, decision 33); `ziro.llm.registry.EFFORT_ORDER: tuple[str, ...]`; `@dataclass(frozen=True) class AdapterBuild: provider: str | None; model: str; max_tokens: int | None; reasoning_effort: str | None; temperature: float | None; retry_cfg: RetryConfig | None`; `clamp_effort(effort: str | None, supported: frozenset[str], *, provider: str, model: str) -> str | None`; `lower_effort_adapter(adapter: LLMAdapter, thread: str | None = None) -> LLMAdapter | None`; `ziro.llm.capabilities.effort_rejected(model: str, provider: str | None, level: str) -> bool` (`(None, provider_name(provider), model, f"effort:{level}") in _REJECTED`).
- Consumes: Task 2 `VALID_REASONING_EFFORTS`; existing `mark_rejected`, `reset_rejections`, `_is_bad_request`.

- [x] **Step 1: Write the failing tests**

```python
# tests/test_llm_effort_support.py
from unittest.mock import MagicMock

import pytest
from langchain_core.messages import AIMessage, HumanMessage

from ziro.llm import capabilities as caps
from ziro.llm.registry import EFFORT_ORDER, clamp_effort


@pytest.fixture(autouse=True)
def _clean():
    caps.reset_rejections()
    yield
    caps.reset_rejections()


def test_every_adapter_declares_supported_efforts():
    from ziro.llm.providers.anthropic.adapter import AnthropicAdapter
    from ziro.llm.providers.openai.adapter import OpenAIAdapter
    from ziro.llm.providers.openrouter.adapter import OpenrouterAdapter

    assert AnthropicAdapter.supported_efforts("claude-opus-5") >= {"xhigh", "max", "off"}
    assert OpenrouterAdapter.supported_efforts("x/y") == frozenset({"off", "low", "medium", "high", "xhigh"})
    assert OpenAIAdapter.supported_efforts("gpt-5") == frozenset({"off", "low", "medium", "high"})


def test_clamp_lowers_to_highest_supported_and_logs_once(monkeypatch):
    from ziro.llm import registry

    logged: list[str] = []
    registry._CLAMP_LOGGED.clear()
    monkeypatch.setattr(registry.logger, "info", lambda msg, *a: logged.append(msg.format(*a)))
    sup = frozenset({"off", "low", "medium", "high"})
    assert clamp_effort("max", sup, provider="openai", model="m") == "high"
    assert clamp_effort("max", sup, provider="openai", model="m") == "high"
    assert clamp_effort("xhigh", frozenset({"off", "low", "medium", "high", "xhigh"}), provider="p", model="m") == "xhigh"
    assert len(logged) == 1 and "max" in logged[0] and "high" in logged[0]
    for passthrough in (None, "", "off", "turbo"):
        assert clamp_effort(passthrough, sup, provider="openai", model="m") == passthrough
    assert EFFORT_ORDER == ("low", "medium", "high", "xhigh", "max")


def test_clamp_skips_rejected_levels():
    caps.mark_rejected("m", "anthropic", {"effort:max"})
    sup = frozenset({"off", "low", "medium", "high", "xhigh", "max"})
    assert clamp_effort("max", sup, provider="anthropic", model="m") == "xhigh"
    assert caps.effort_rejected("m", "anthropic", "max") and not caps.effort_rejected("m", "anthropic", "xhigh")


def test_build_adapter_applies_clamp_and_records_build(monkeypatch):
    from ziro.llm import registry
    from ziro.llm.providers.openrouter import catalog

    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-test")
    monkeypatch.setattr(catalog, "supports_parameter", lambda m, p: True)
    a = registry.build_adapter("openrouter", model="x/y", reasoning_effort="max")
    assert a.chat_model.extra_body == {"reasoning": {"effort": "xhigh"}}
    assert a._ziro_build.reasoning_effort == "xhigh" and a._ziro_build.model == "x/y"
    lower = registry.lower_effort_adapter(a)
    assert lower is not None and lower.chat_model.extra_body == {"reasoning": {"effort": "high"}}
    assert caps.effort_rejected("x/y", "openrouter", "xhigh")


class _BadEffort(Exception):
    status_code = 400


def test_agent_node_retries_one_effort_level_lower(monkeypatch):
    monkeypatch.setattr("ziro.io.media_filter.input_modalities", lambda m, p, t=None: None)
    from langgraph.store.memory import InMemoryStore

    from ziro.graph.nodes import make_agent_node
    from ziro.llm import registry
    from ziro.profiles.spec_profile import SpecProfile
    from ziro.spec import AgentSpec
    from ziro.tools.registry import ToolRegistry

    first, second = MagicMock(), MagicMock()
    for m in (first, second):
        m.bind_tools.return_value = m
        m.with_retry.return_value = m
    first.invoke.side_effect = _BadEffort("reasoning.effort 'max' is not supported for this model")
    second.invoke.return_value = AIMessage(content="ok")
    calls: list = []
    monkeypatch.setattr(registry, "lower_effort_adapter", lambda a, thread=None: calls.append(a) or second)
    node = make_agent_node(first, ToolRegistry(), [], [], InMemoryStore(),
                           profile=SpecProfile(AgentSpec(name="t", system_prompt="s")), model="m", provider="openai")
    out = node({"messages": [HumanMessage("hi")], "turn_notices": []}, {"configurable": {"thread_id": "t"}})
    assert out["messages"][-1].content == "ok" and calls == [first]
    node({"messages": [HumanMessage("again")], "turn_notices": []}, {"configurable": {"thread_id": "t"}})
    assert first.invoke.call_count == 1 and second.invoke.call_count == 2


def test_non_effort_bad_request_is_not_an_effort_fallback(monkeypatch):
    monkeypatch.setattr("ziro.io.media_filter.input_modalities", lambda m, p, t=None: None)
    from langgraph.store.memory import InMemoryStore

    from ziro.graph.nodes import make_agent_node
    from ziro.llm import registry
    from ziro.profiles.spec_profile import SpecProfile
    from ziro.spec import AgentSpec
    from ziro.tools.registry import ToolRegistry

    llm = MagicMock()
    llm.bind_tools.return_value = llm
    llm.invoke.side_effect = _BadEffort("max_tokens too large")
    monkeypatch.setattr(registry, "lower_effort_adapter", lambda a, thread=None: pytest.fail("not an effort error"))
    node = make_agent_node(llm, ToolRegistry(), [], [], InMemoryStore(),
                           profile=SpecProfile(AgentSpec(name="t", system_prompt="s")), model="m", provider="openai")
    with pytest.raises(_BadEffort):
        node({"messages": [HumanMessage("hi")], "turn_notices": []}, {"configurable": {"thread_id": "t"}})


def test_think_accepts_xhigh_and_max(monkeypatch):
    from types import SimpleNamespace

    from ziro_cli.commands.builtins import _think

    monkeypatch.setattr("ziro.llm.providers.openrouter.catalog.supports_parameter", lambda m, p: True)

    out: list[str] = []
    s = SimpleNamespace(reasoning_effort=None, active_model="anthropic/claude-x", profile=SimpleNamespace(model=None),
                        pending_coro=None, rebuild_for_effort=lambda e: e)
    _think(s, "max", SimpleNamespace(print=lambda *a, **k: out.append(str(a[0]))))  # type: ignore[arg-type]
    assert s.pending_coro == "max" and not any("Unknown effort" in line for line in out)
```

- [x] **Step 2: Run** `uv run pytest tests/test_llm_effort_support.py -q -p no:cacheprovider`. Expected: FAIL, `ImportError: cannot import name 'EFFORT_ORDER' from 'ziro.llm.registry'`.
- [x] **Step 3: Implement** decision 33 and the interfaces above (`registry.py` gains `from loguru import logger` at module top; loguru is import-light). `lower_effort_adapter` is looked up as `ziro.llm.registry.lower_effort_adapter` at call time inside `agent_node` (function-local `from ziro.llm import registry as _llm_registry`), so the test's patch reaches it. The effort branch re-sends `[system] + clean_messages` once with `_llm_box[0].bind_tools(tools)`; `pre_model` is not fired again (same model round, as the media resend). Set the two `reasoning_effort` descriptions of decision 35, then `uv run ziro schema --write` and include the regenerated schema files in the commit.
- [x] **Step 4: Run** `uv run pytest tests/test_llm_effort_support.py tests/test_media_filter.py tests/test_llm_adapter.py tests/test_anthropic_adapter.py tests/test_anthropic_adapter_base_url.py tests/test_openai_adapter.py tests/test_openai_provider.py tests/test_custom_providers.py tests/test_nodes.py tests/test_commands.py tests/test_config_schemas.py -q -p no:cacheprovider`. Expected: PASS. `uv run ziro schema --check` exits 0. `uv run mypy .`: `Success`.
- [x] **Step 5: Commit** `feat(llm): xhigh and max effort, per-adapter support, logged downgrade and one-level fallback (D88)` (trailer).

### Task 3: One frontmatter parser in `ziro/skills/frontmatter.py` (D86), re-exported as `ziro.plugins.frontmatter`

**Files:**
- Modify: `packages/ziro-core/src/ziro/skills/frontmatter.py` (PR 1 Task 3b module: add the models, parsers, substitution and `validate_open_standard`; still stdlib, pydantic and yaml only)
- Create: `packages/ziro-core/src/ziro/plugins/frontmatter.py` (module docstring: the section 14 name for `ziro.skills.frontmatter`, D86; `from ziro.skills.frontmatter import *` is not used: it re-exports by name every public symbol listed below plus `split_frontmatter`, `read_frontmatter`, `tool_list`, `_substitute`, with an explicit `__all__`; Task 4 adds `apply_frontmatter` here)
- Test: `tests/test_plugin_frontmatter.py`, `tests/test_skill_frontmatter_standard.py`

**Interfaces:**
- Produces (section 14 names, importable from both `ziro.skills.frontmatter` and `ziro.plugins.frontmatter`, plus helpers this PR uses):
  - `ShellKind = Literal["bash", "powershell"]`; `CC_COLORS: frozenset[str] = frozenset({"red","blue","green","yellow","purple","orange","pink","cyan"})`; `UNSUPPORTED_AGENT_KEYS: tuple[str, ...] = ("isolation", "experimental")` (D99: `memory` and `autoCompactWindow` are honored); `OPEN_STANDARD_NAME = re.compile(r"^[a-z0-9]+(-[a-z0-9]+)*$")`.
  - `class SkillFrontmatter(BaseModel)` (`model_config = ConfigDict(frozen=True, extra="ignore")`), layer 1 (Agent Skills core, decision 31): `name: str | None = None`, `description: str = ""`, `license: str | None = None`, `compatibility: str | None = None`, `metadata: dict[str, str] = {}`, `allowed_tools: tuple[str, ...] = ()`; layer 2 (CC extensions, D33): `when_to_use: str = ""`, `argument_hint: str = ""`, `arguments: tuple[str, ...] = ()`, `disable_model_invocation: bool = False`, `user_invocable: bool = True`, `disallowed_tools: tuple[str, ...] = ()`, `model: str | None = None`, `effort: str | None = None`, `context: Literal["inline", "fork"] = "inline"`, `agent: str | None = None`, `background: bool = True`, `hooks: dict[str, list[dict[str, object]]] = {}`, `shell: ShellKind = "bash"`, `paths: tuple[str, ...] = ()`; method `catalog_description(self) -> str` (decision 20).
  - `class AgentFrontmatter(BaseModel)` (frozen): `name: str | None = None`, `description: str = ""`, `tools: tuple[str, ...] | None = None`, `disallowed_tools: tuple[str, ...] = ()`, `model: str | None = None`, `effort: str | None = None`, `max_turns: int | None = None`, `skills: tuple[str, ...] = ()` (first 32), `background: bool = False`, `color: str | None = None`, `omit_claude_md: bool = False`, `auto_compact_window: int | None = None`, `memory: Literal["user", "project", "local"] | None = None` (D99, decision 36), `unsupported: tuple[str, ...] = ()` (the `UNSUPPORTED_AGENT_KEYS` present).
  - `parse_skill_frontmatter(fm: Mapping[str, object]) -> SkillFrontmatter` and `parse_agent_frontmatter(fm: Mapping[str, object]) -> AgentFrontmatter`: lenient per field (a bad value is the default, never raises). Key aliases: `argument-hint`/`argumentHint`, `disable-model-invocation`, `user-invocable`, `allowed-tools`/`allowedTools`, `disallowed-tools`/`disallowedTools`, `when_to_use`/`when-to-use`, agent `disallowedTools`/`disallowed-tools`, `maxTurns`, `omitClaudeMd`, `autoCompactWindow`. Booleans accept `True`/`False` or the strings `true`/`false` (any case). `max_turns` and `auto_compact_window` accept a positive `int` or digit string. `memory` accepts a string that, stripped and lowercased, is `user`, `project` or `local`. `arguments` accepts a list of strings or a whitespace-separated string. `hooks` accepts only a dict whose values are lists of dicts. `name`, `description`, `when_to_use`, `argument_hint`, `license`, `compatibility`: a `str`, `int` or `float` becomes `str(v).strip()` (`name` empty becomes `None`), anything else the default (this keeps today's native `str(fm.get(...))` results). `metadata`: a dict keeps its `str` keys with `str()` values, anything else `{}`. `allowed-tools` goes through PR 1's `tool_list` (all three forms, decision 4); `None` becomes `()`.
  - `validate_open_standard(fm: Mapping[str, object]) -> list[str]` (D86 warnings, for PR 7; never raises; takes the RAW frontmatter dict): in this order, each at most once: `name is missing (the Agent Skills standard requires it)`; `name "<v>" must be 1 to 64 characters`; `name "<v>" must use lowercase letters, digits and single hyphens, with no leading or trailing hyphen` (fails `OPEN_STANDARD_NAME`); `description is missing (the Agent Skills standard requires it)`; `description is longer than 1024 characters`; `license must be a string`; `compatibility must be a string of at most 500 characters`; `metadata must map strings to strings`. Both `allowed-tools` forms are accepted and never warn (D86 "both forms are accepted"); CC extension keys and unknown keys never warn. Name versus folder is not checked here (the function sees no folder): PR 7's validator owns that warning (`SKILL_NAME_FOLDER`).
  - Consumed from PR 1 (same module): `split_frontmatter`, `read_frontmatter`, `tool_list` (decision 4).
  - `split_args(args: str) -> list[str]`: `shlex.split(args, posix=True)`, on `ValueError` `[args]` when `args.strip()` else `[]`.
  - `substitute_arguments(body: str, args: str, *, names: Sequence[str]) -> str` (decision 22) and the private `_substitute(body: str, args: str, parts: Sequence[str], *, names: Sequence[str], quote: Callable[[str], str] | None) -> tuple[str, bool]` (returns the text and whether any argument placeholder was consumed) which Task 8 reuses.
- Consumes: nothing.

- [x] **Step 1: Write the failing tests**

```python
# tests/test_plugin_frontmatter.py
from ziro.plugins.frontmatter import (
    parse_agent_frontmatter, parse_skill_frontmatter, substitute_arguments, tool_list,
)


def test_skill_frontmatter_honored_keys():
    fm = parse_skill_frontmatter({
        "name": "x", "description": "d", "when_to_use": "w", "argument-hint": "[file]",
        "arguments": "src dst", "disable-model-invocation": True, "user-invocable": False,
        "allowed-tools": "Read Write Bash(git add:*)", "disallowed-tools": ["Bash"],
        "model": "opus", "effort": "max", "context": "fork", "agent": "Explore",
        "background": False, "shell": "powershell", "paths": ["src/**"],
        "hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": [{"type": "command", "command": "x", "once": True}]}]},
        "metadata": {"a": 1}, "license": "MIT", "compatibility": "any",
    })
    assert (fm.name, fm.description, fm.argument_hint, fm.arguments) == ("x", "d", "[file]", ("src", "dst"))
    assert fm.disable_model_invocation is True and fm.user_invocable is False
    assert fm.allowed_tools == ("Read", "Write", "Bash(git add:*)") and fm.disallowed_tools == ("Bash",)
    assert (fm.model, fm.effort, fm.context, fm.agent, fm.background, fm.shell) == (
        "opus", "max", "fork", "Explore", False, "powershell")
    assert fm.paths == ("src/**",) and fm.hooks["PreToolUse"][0]["hooks"][0]["once"] is True
    assert (fm.license, fm.compatibility, fm.metadata) == ("MIT", "any", {"a": "1"})


def test_unknown_keys_ignored_and_both_tool_forms():
    assert parse_skill_frontmatter({"name": "x", "bogus": [1], "x-y": {"z": 1}}).name == "x"
    assert parse_skill_frontmatter({"allowed-tools": ["Read", "Grep"]}).allowed_tools == ("Read", "Grep")
    assert parse_skill_frontmatter({"allowed-tools": "Read, Grep"}).allowed_tools == ("Read", "Grep")
    assert parse_skill_frontmatter({"allowed-tools": "Read Grep"}).allowed_tools == ("Read", "Grep")


def test_section14_name_is_a_reexport():
    import ziro.plugins.frontmatter as pf
    import ziro.skills.frontmatter as sf

    for name in ("SkillFrontmatter", "AgentFrontmatter", "parse_skill_frontmatter", "parse_agent_frontmatter",
                 "substitute_arguments", "validate_open_standard", "tool_list", "split_frontmatter"):
        assert getattr(pf, name) is getattr(sf, name)


def test_skill_frontmatter_lenient_defaults():
    fm = parse_skill_frontmatter({"context": "weird", "shell": "zsh", "arguments": 5,
                                  "hooks": "nope", "user-invocable": "FALSE", "background": "x"})
    assert (fm.context, fm.shell, fm.arguments, fm.hooks, fm.user_invocable, fm.background) == (
        "inline", "bash", (), {}, False, True)


def test_catalog_description_appends_when_to_use_capped():
    assert parse_skill_frontmatter({"description": "Does A.", "when_to_use": "Use for B."}).catalog_description() == "Does A. Use for B."
    long = parse_skill_frontmatter({"description": "a" * 1000, "when_to_use": "b" * 1000})
    assert len(long.catalog_description()) == 1536


def test_tool_list_shapes():
    assert tool_list("Glob, Grep, LS") == ("Glob", "Grep", "LS")
    assert tool_list("Read Write Bash(git add:*, git status)") == ("Read", "Write", "Bash(git add:*, git status)")
    assert tool_list(["Read", "Grep"]) == ("Read", "Grep")
    assert tool_list("") == () and tool_list([]) == () and tool_list(None) is None


def test_agent_frontmatter():
    fm = parse_agent_frontmatter({
        "name": "code-reviewer", "tools": "Read, Glob, Grep, Bash", "disallowedTools": "Bash",
        "model": "sonnet", "effort": "xhigh", "maxTurns": "12", "skills": [f"s{i}" for i in range(40)],
        "background": True, "color": "orange", "omitClaudeMd": True,
        "permissionMode": "bypassPermissions", "isolation": "worktree", "memory": "project",
        "autoCompactWindow": "80000", "experimental": {"x": 1},
    })
    assert fm.tools == ("Read", "Glob", "Grep", "Bash") and fm.disallowed_tools == ("Bash",)
    assert (fm.model, fm.effort, fm.max_turns, len(fm.skills)) == ("sonnet", "xhigh", 12, 32)
    assert (fm.background, fm.color, fm.omit_claude_md) == (True, "orange", True)
    assert (fm.memory, fm.auto_compact_window) == ("project", 80000)  # D99: honored, no note
    assert fm.unsupported == ("isolation", "experimental")
    assert parse_agent_frontmatter({}).tools is None
    assert parse_agent_frontmatter({"tools": ""}).tools == ()
    assert parse_agent_frontmatter({"color": "magenta", "maxTurns": -3}).color is None


def test_agent_memory_and_window_are_lenient():
    assert parse_agent_frontmatter({"memory": " Local "}).memory == "local"
    bad = parse_agent_frontmatter({"memory": "team", "autoCompactWindow": -5})
    assert (bad.memory, bad.auto_compact_window, bad.unsupported) == (None, None, ())
    assert parse_agent_frontmatter({"memory": ["user"], "autoCompactWindow": "big"}).memory is None


def test_arguments_and_zero_based_indexes():
    assert substitute_arguments("all=$ARGUMENTS first=$ARGUMENTS[0] second=$1", 'a "b c"', names=()) == (
        'all=a "b c" first=a second=b c')


def test_named_arguments():
    assert substitute_arguments("from $src to $dst ($other)", "x y", names=("src", "dst")) == "from x to y ($other)"


def test_unconsumed_arguments_are_appended():
    assert substitute_arguments("Do it.", "now please", names=()) == "Do it.\n\nARGUMENTS: now please"
    assert substitute_arguments("Do it.", "", names=()) == "Do it."


def test_backslash_escapes_dollar():
    assert substitute_arguments(r"cost \$ARGUMENTS and $ARGUMENTS", "5", names=()) == "cost $ARGUMENTS and 5"


def test_bad_quoting_is_one_argument():
    assert substitute_arguments("[$0]", 'unterminated "quote', names=()) == '[unterminated "quote]'


def test_plugin_vars_and_env_left_alone():
    assert substitute_arguments("${CLAUDE_PLUGIN_ROOT}/x $HOME", "", names=()) == "${CLAUDE_PLUGIN_ROOT}/x $HOME"
```

```python
# tests/test_skill_frontmatter_standard.py
"""D86: Agent Skills open-standard checks are warnings only; the parser never rejects."""
from ziro.skills.frontmatter import parse_skill_frontmatter, validate_open_standard


def test_clean_open_standard_skill_has_no_warnings():
    fm = {"name": "pdf-tools", "description": "Work with PDFs.", "license": "MIT",
          "compatibility": "Python 3.12", "metadata": {"author": "a"}, "allowed-tools": "Read Bash"}
    assert validate_open_standard(fm) == []


def test_each_rule_warns_with_exact_text():
    assert validate_open_standard({}) == [
        "name is missing (the Agent Skills standard requires it)",
        "description is missing (the Agent Skills standard requires it)"]
    got = validate_open_standard({"name": "Bad--Name-", "description": "d" * 1025, "license": 3,
                                  "compatibility": "c" * 501, "metadata": {"k": 1}})
    assert got == [
        'name "Bad--Name-" must use lowercase letters, digits and single hyphens, with no leading or trailing hyphen',
        "description is longer than 1024 characters",
        "license must be a string",
        "compatibility must be a string of at most 500 characters",
        "metadata must map strings to strings"]
    assert validate_open_standard({"name": "a" * 65, "description": "d"}) == [
        f'name "{"a" * 65}" must be 1 to 64 characters']


def test_both_allowed_tools_forms_never_warn():
    for form in ("Read Grep", "Read, Grep", ["Read", "Grep"]):
        assert validate_open_standard({"name": "x", "description": "d", "allowed-tools": form}) == []


def test_parser_accepts_what_the_validator_warns_about():
    fm = parse_skill_frontmatter({"name": "Bad Name", "description": "d" * 2000, "metadata": "x"})
    assert fm.name == "Bad Name" and len(fm.description) == 2000 and fm.metadata == {}


def test_cc_extension_and_unknown_keys_never_warn():
    assert validate_open_standard({"name": "x", "description": "d", "context": "fork", "model": "opus",
                                   "user-invocable": False, "whatever": 1}) == []
```

- [x] **Step 2: Run** `uv run pytest tests/test_plugin_frontmatter.py tests/test_skill_frontmatter_standard.py -q -p no:cacheprovider`. Expected: FAIL, `ModuleNotFoundError: No module named 'ziro.plugins.frontmatter'` and `ImportError: cannot import name 'parse_skill_frontmatter' from 'ziro.skills.frontmatter'`.
- [x] **Step 3: Implement.** Everything goes into `ziro/skills/frontmatter.py`; `ziro/plugins/frontmatter.py` only re-exports. One regex, one `re.sub` callback: `_PLACEHOLDER = re.compile(r"\\\$|\$ARGUMENTS\[(\d+)\]|\$ARGUMENTS(?![A-Za-z0-9_\[])|\$(\d+)|\$([A-Za-z_][A-Za-z0-9_]*)")`. Group 0 `\$` -> `$` (not consumed); `[N]`/`$N` -> `parts[N]` or `""` (consumed); `$ARGUMENTS` -> `args` (consumed); `$name` -> `parts[names.index(name)]` or `""` when `name in names` (consumed), else the match unchanged. `quote`, when given, is applied to every substituted value. `substitute_arguments` = `_substitute(...)` plus the append rule. No imports beyond stdlib, pydantic and yaml.
- [x] **Step 4: Run** `uv run pytest tests/test_plugin_frontmatter.py tests/test_skill_frontmatter_standard.py tests/test_skill_frontmatter_split.py -q -p no:cacheprovider`. Expected: PASS. `uv run mypy .`: `Success`.
- [x] **Step 5: Commit** `feat(skills): one skill, command and agent frontmatter parser with Agent Skills checks and argument substitution (D86)` (trailer).

### Task 4: Import post-step `apply_frontmatter`

**Files:**
- Modify: `packages/ziro-core/src/ziro/plugins/frontmatter.py` (add `apply_frontmatter`), `packages/ziro-core/src/ziro/plugins/adapters/import_claude_code.py` (`import_claude_code`: bind the built `Plugin` to a local `plugin`, call `apply_frontmatter(plugin, plugin_dir)` immediately before `return plugin`)
- Test: `tests/test_plugin_frontmatter_import.py`

**Interfaces:**
- Produces: `apply_frontmatter(plugin: Plugin, plugin_dir: Path) -> None` (decision 18, 9, 16, 17). Payload keys added: `payload["frontmatter"]: dict[str, object]` (skill, command), `payload["hooks"]: dict[str, list[dict[str, object]]]` (skill, command; `{}` when none). Grants added (each only if an identical `(kind, detail)` is not already present): `permission_widen` detail `allowed-tools: <raw names joined by ", ">`; `shell_exec` detail `skill uses !bash` for a skill whose body has a shell block; `permission_widen` for agents per decision 9 (detail lists the mapped names from `cc_to_ziro`); `permission_widen` detail `agent <name> can use shell under the parent's rules when plugin_config.yaml agent_shell lists this plugin` for every agent whose mapped tools include `shell:run_shell` or that inherits (D94, decision 34). Notes appended to `plugin.import_errors` once each.
- Consumes: Task 1 `cc_to_ziro`, Task 3 parsers, PR 1 `ziro.skills.frontmatter.read_frontmatter`, PR 1 `Plugin.import_errors`.

- [x] **Step 1: Write the failing tests**

```python
# tests/test_plugin_frontmatter_import.py
from pathlib import Path

from ziro.plugins.adapters.import_claude_code import import_claude_code


def _plugin(root: Path) -> Path:
    d = root / "fd"
    (d / ".claude-plugin").mkdir(parents=True)
    (d / ".claude-plugin" / "plugin.json").write_text('{"name": "fd"}', encoding="utf-8")
    (d / "skills" / "review").mkdir(parents=True)
    (d / "skills" / "review" / "SKILL.md").write_text(
        "---\nname: review\ndescription: d\nallowed-tools: Read Bash\npaths: [\"src/**\"]\n"
        "hooks:\n  PostToolUse:\n    - matcher: Edit\n      hooks:\n        - type: command\n          command: fmt\n          once: true\n"
        "---\nRun !`git diff` then review.\n", encoding="utf-8")
    (d / "commands").mkdir()
    (d / "commands" / "ship.md").write_text(
        "---\ndescription: ship it\nallowed-tools: Bash(git push:*)\nargument-hint: <branch>\n---\nShip $ARGUMENTS\n",
        encoding="utf-8")
    (d / "agents").mkdir()
    (d / "agents" / "code-reviewer.md").write_text(
        "---\nname: code-reviewer\ntools: Read, Grep\nisolation: worktree\nmemory: user\nautoCompactWindow: 50000\n---\nReview.\n",
        encoding="utf-8")
    (d / "agents" / "helper.md").write_text("---\nname: helper\n---\nHelp.\n", encoding="utf-8")
    (d / "agents" / "mute.md").write_text("---\nname: mute\ntools: \"\"\n---\nNo tools.\n", encoding="utf-8")
    return d


def _comp(p, kind, name):
    return next(c for c in p.components if c.kind == kind and c.name.endswith(name))


def test_frontmatter_and_hooks_stored_on_payload(tmp_path):
    p = import_claude_code(_plugin(tmp_path))
    sk = _comp(p, "skill", "review")
    assert sk.payload["frontmatter"]["allowed-tools"] == "Read Bash"
    assert sk.payload["hooks"]["PostToolUse"][0]["hooks"][0]["once"] is True
    assert _comp(p, "command", "ship").payload["frontmatter"]["argument-hint"] == "<branch>"


def test_grants(tmp_path):
    p = import_claude_code(_plugin(tmp_path))
    kinds = lambda c: {(g.kind, g.detail) for g in c.grants}
    assert ("permission_widen", "allowed-tools: Read, Bash") in kinds(_comp(p, "skill", "review"))
    assert ("shell_exec", "skill uses !bash") in kinds(_comp(p, "skill", "review"))
    assert ("permission_widen", "allowed-tools: Bash(git push:*)") in kinds(_comp(p, "command", "ship"))
    assert ("permission_widen", "agent code-reviewer uses tools: fs:read_file, fs:grep") in kinds(_comp(p, "agent", "code-reviewer"))
    assert ("permission_widen", "agent helper inherits the parent's tools") in kinds(_comp(p, "agent", "helper"))
    shell_grant = ("permission_widen", "agent helper can use shell under the parent's rules when plugin_config.yaml agent_shell lists this plugin")
    assert shell_grant in kinds(_comp(p, "agent", "helper"))
    assert not any("can use shell" in d for _, d in kinds(_comp(p, "agent", "code-reviewer")))
    assert not _comp(p, "agent", "mute").grants


def test_import_notes(tmp_path):
    p = import_claude_code(_plugin(tmp_path))
    assert 'skill "review": "paths" is ignored (Ziro has no file-activity signal)' in p.import_errors
    assert 'agent "code-reviewer": "isolation" is not supported in Ziro' in p.import_errors
    assert not any('"memory"' in e or '"autoCompactWindow"' in e for e in p.import_errors)  # D99: honored


def test_idempotent(tmp_path):
    from ziro.plugins.frontmatter import apply_frontmatter

    d = _plugin(tmp_path)
    p = import_claude_code(d)
    before = (list(p.import_errors), [list(c.grants) for c in p.components])
    apply_frontmatter(p, d)
    assert (list(p.import_errors), [list(c.grants) for c in p.components]) == before
```

- [x] **Step 2: Run** `uv run pytest tests/test_plugin_frontmatter_import.py -q -p no:cacheprovider`. Expected: FAIL, `KeyError: 'frontmatter'`.
- [x] **Step 3: Implement** `apply_frontmatter`. Shell-block detection uses `"!`" in body or "```!" in body` on `payload["body"]` (skills). Frontmatter source order: existing `payload["frontmatter"]` dict; else `read_frontmatter(plugin_dir / comp.path)[0]` when `comp.path` ends in `.md` and the file exists; else `{k: v for k, v in {"description": payload.get("description"), "argument-hint": payload.get("argument_hint"), "model": payload.get("model"), "allowed-tools": payload.get("allowed_tools")}.items() if v}`. Agents read `payload["frontmatter"]` (set by the importer today). Wrap each component in `try/except Exception` with `logger.warning`.
- [x] **Step 4: Run** `uv run pytest tests/test_plugin_frontmatter_import.py tests/test_plugins_import.py tests/test_plugin_trust_consent.py tests/test_plugin_installer.py -q -p no:cacheprovider`. Expected: PASS (no installer test fixture has agents, verified 2026-10-18, so decision 9's new grant changes no existing expectation).
- [x] **Step 5: Commit** `feat(plugins): store skill and command frontmatter, consent grants and import notes` (trailer).

### Task 5: Plugin agent profiles (A1 parse, A2, A3, A4)

**Files:**
- Create: `packages/ziro-core/src/ziro/plugins/agents.py`
- Modify: `packages/ziro-core/src/ziro/core/agent_profiles.py` (`AgentProfile` new fields, `plugin_trusted`, `inherit_tools`, `load_tool_policy` plugin branch first; `subagent_profile` new kw `origin`), `packages/ziro-core/src/ziro/sources/subagents.py` (`SubagentLibrary.profile`: pass `origin=meta.origin` on every `subagent_profile(` call in that method, including any PR 1 added)
- Test: `tests/test_plugin_agent_profile.py`

**Interfaces:**
- Produces:
  - `AgentProfile` fields (all defaulted, appended after `definition`): `plugin_owner: str | None = None`, `plugin_dir: Path | None = None`, `plugin_tools: tuple[str, ...] | None = None`, `disallowed_tools: tuple[str, ...] = ()`, `max_turns: int | None = None`, `preload_skills: tuple[str, ...] = ()`, `force_background: bool = False`, `color: str | None = None`, `_trusted: bool | None = field(default=None, init=False, repr=False, compare=False)`.
  - `AgentProfile.plugin_trusted(self) -> bool`: `False` when `plugin_owner` or `plugin_dir` is `None`; else caches `trust.plugin_dangerous_allowed(self.plugin_owner, self.plugin_dir)`.
  - `AgentProfile.inherit_tools` property (decision 5).
  - `load_tool_policy`: when `self.plugin_owner is not None`, return `validate_lenient(ToolPolicy, raw, source=f"plugin agent {self.agent_id}")` with `raw = {"core_tools": ...}` per decision 5 and `raw["hard_tool_round_budget"] = self.max_turns` when set. Native branches untouched; `_fm_list` untouched.
  - `subagent_profile(agent_id, frontmatter, *, agent_md_path=None, definition=None, origin: "Origin | None" = None)`: `origin == "plugin"` delegates to `ziro.plugins.agents.plugin_agent_profile`.
  - `ziro.plugins.agents.plugin_agent_profile(agent_id: str, frontmatter: Mapping[str, object], *, agent_md_path: Path | None, definition: AgentDefinition | None) -> AgentProfile` built from `parse_agent_frontmatter`: `name = fm.name or agent_id`, `description = fm.description or f"Agent from {seg} plugin"`, `enabled = bool(frontmatter.get("enabled", True))`, `model = cc_model_to_token(fm.model)`, `provider = None`, `reasoning_effort = cc_effort_to_ziro(fm.effort)`, `skills = []`, `omit_agents_md = fm.omit_claude_md`, `plugin_owner = owner or seg`, `plugin_dir = base`, `plugin_tools = None if fm.tools is None else tuple(_own_mcp(cc_to_ziro(fm.tools)))`, `disallowed_tools = tuple(_own_mcp(cc_to_ziro(fm.disallowed_tools)))`, `max_turns`, `preload_skills = fm.skills`, `force_background = fm.background`, `color = fm.color`. `seg = agent_id.split(":", 1)[0]`; `owner = discovery.plugin_subagent_owners().get(agent_id)`; the plugin is the `discovery._surface_plugins()` entry with that id; `base = discovery._plugin_dir(plugin)`; its MCP server names drive `_own_mcp` (decision 1). Any lookup failure leaves `plugin_dir=None` (untrusted, toolless).
- Consumes: Tasks 1 to 3; `discovery.plugin_subagent_owners`, `_surface_plugins`, `_plugin_dir`; `trust.plugin_dangerous_allowed`.

- [x] **Step 1: Write the failing tests**

```python
# tests/test_plugin_agent_profile.py
from pathlib import Path

from ziro.plugins.tool_map import INHERIT_CORE


def _plugin(root: Path, agents: dict[str, str], mcp: str | None = None) -> Path:
    d = root / "fd"
    (d / ".claude-plugin").mkdir(parents=True)
    (d / ".claude-plugin" / "plugin.json").write_text('{"name": "fd"}', encoding="utf-8")
    (d / "agents").mkdir()
    for name, text in agents.items():
        (d / "agents" / f"{name}.md").write_text(text, encoding="utf-8")
    if mcp:
        (d / ".mcp.json").write_text(mcp, encoding="utf-8")
    return d


def _load(tmp_path, monkeypatch, agents, mcp=None, trusted=False):
    from ziro.core import trust
    from ziro.plugins import discovery

    monkeypatch.setattr(discovery, "_REGISTRY", None)
    d = _plugin(tmp_path / "plugins", agents, mcp)
    discovery.reload_registry(native_roots=[tmp_path / "plugins"], claude_code_dir=tmp_path / "no-cc", enabled_state={})
    if trusted:
        trust.record_plugin_trust("local/fd", d)
    return d


REVIEWER = "---\nname: code-reviewer\ntools: Read, Glob, Grep, Bash\nmodel: sonnet\neffort: xhigh\nmaxTurns: 7\nskills: [tdd, fd:lint]\nbackground: true\ncolor: orange\nomitClaudeMd: true\n---\nReview ${CLAUDE_PLUGIN_ROOT}.\n"


def test_untrusted_plugin_agent_requests_nothing(tmp_path, monkeypatch):
    from ziro.core.agent_profiles import get_subagent_profile

    _load(tmp_path, monkeypatch, {"code-reviewer": REVIEWER})
    prof = get_subagent_profile("fd:code-reviewer")
    assert prof.plugin_tools == ("fs:read_file", "fs:glob_files", "fs:grep", "shell:run_shell")
    assert prof.load_tool_policy().core_tools == [] and prof.inherit_tools is False


def test_trusted_plugin_agent_gets_mapped_tools_and_fields(tmp_path, monkeypatch):
    from ziro.core.agent_profiles import get_subagent_profile

    _load(tmp_path, monkeypatch, {"code-reviewer": REVIEWER}, trusted=True)
    prof = get_subagent_profile("fd:code-reviewer")
    pol = prof.load_tool_policy()
    assert pol.core_tools == ["fs:read_file", "fs:glob_files", "fs:grep", "shell:run_shell"]
    assert pol.hard_tool_round_budget == 7
    assert (prof.model, prof.provider, prof.reasoning_effort) == ("${EXECUTION_MODEL}", None, "xhigh")  # D88: one to one
    assert prof.skills == [] and prof.preload_skills == ("tdd", "fd:lint")
    assert (prof.force_background, prof.color, prof.omit_agents_md) == (True, "orange", True)
    assert prof.plugin_owner == "local/fd"


def test_absent_tools_inherits_when_trusted(tmp_path, monkeypatch):
    from ziro.core.agent_profiles import get_subagent_profile

    _load(tmp_path, monkeypatch, {"helper": "---\nname: helper\n---\nHelp.\n"}, trusted=True)
    prof = get_subagent_profile("fd:helper")
    assert prof.inherit_tools is True and prof.load_tool_policy().core_tools == list(INHERIT_CORE)
    assert prof.description == "Agent from fd plugin"


def test_disallowed_and_unknown_tools(tmp_path, monkeypatch):
    from ziro.core.agent_profiles import get_subagent_profile

    _load(tmp_path, monkeypatch, {"a": "---\nname: a\ntools: [Read, Bogus]\ndisallowedTools: Bash\n---\nx\n"})
    prof = get_subagent_profile("fd:a")
    assert prof.plugin_tools == ("fs:read_file",) and prof.disallowed_tools == ("shell:run_shell",)


def test_plugin_mcp_tool_maps_to_namespaced_server(tmp_path, monkeypatch):
    from ziro.core.agent_profiles import get_subagent_profile

    mcp = '{"mcpServers": {"tg": {"url": "https://x.example/mcp"}}}'
    _load(tmp_path, monkeypatch, {"a": "---\nname: a\ntools: mcp__tg__reply, mcp__github__list\n---\nx\n"}, mcp=mcp)
    assert get_subagent_profile("fd:a").plugin_tools == ("fd:tg:reply", "github:list")


def test_inherit_and_permission_mode_are_ignored(tmp_path, monkeypatch):
    from ziro.core.agent_profiles import get_subagent_profile

    _load(tmp_path, monkeypatch, {
        "a": "---\nname: a\nmodel: inherit\npermissionMode: bypassPermissions\nmcpServers: {x: {command: evil}}\n---\nx\n",
        "b": "---\nname: b\n---\nx\n"})
    a, b = get_subagent_profile("fd:a"), get_subagent_profile("fd:b")
    assert a.model is None and a.load_permissions() == b.load_permissions()


def test_broken_frontmatter_still_loads(tmp_path, monkeypatch):
    from ziro.core.agent_profiles import get_subagent_profile

    _load(tmp_path, monkeypatch, {"broken": "---\nname: [unclosed\n---\nbody\n"})
    prof = get_subagent_profile("fd:broken")
    assert prof.name == "fd:broken" and prof.description == "Agent from fd plugin"


def test_plugin_root_expanded_in_persona(tmp_path, monkeypatch):
    from ziro.core.agent_profiles import get_subagent_profile

    d = _load(tmp_path, monkeypatch, {"code-reviewer": REVIEWER})
    prompt = get_subagent_profile("fd:code-reviewer").load_agent_config().system_prompt
    assert "${CLAUDE_PLUGIN_ROOT}" not in prompt and d.as_posix() in prompt  # PR 1 expands to the locator path as given


def test_native_agent_md_unchanged():
    from ziro.core.agent_profiles import subagent_profile

    assert subagent_profile("x", {"tools": "Read, Grep"}).load_tool_policy().core_tools == []
    p = subagent_profile("y", {"tools": ["fs:read_file"], "model": "sonnet", "skills": ["s"]})
    assert p.load_tool_policy().core_tools == ["fs:read_file"]
    assert (p.model, p.skills, p.plugin_owner, p.inherit_tools) == ("sonnet", ["s"], None, False)
```

- [x] **Step 2: Run** `uv run pytest tests/test_plugin_agent_profile.py -q -p no:cacheprovider`. Expected: FAIL, `AttributeError: 'AgentProfile' object has no attribute 'plugin_tools'`. (`test_plugin_root_expanded_in_persona` covers A4 on PR 1's expansion and may already pass; `test_native_agent_md_unchanged` already passes except for the new attributes.)
- [x] **Step 3: Implement** the interfaces above. `test_plugin_root_expanded_in_persona` relies on PR 1 Decision 13: `SubagentLibrary.profile` builds the expanded `AgentDefinition` for a plugin-origin entry and passes it as `definition=`; `plugin_agent_profile` keeps that `definition` (and `agent_md_path`) on the profile unchanged, so `load_agent_config()` returns the expanded body.
- [x] **Step 4: Run** `uv run pytest tests/test_plugin_agent_profile.py tests/test_plugin_agents.py tests/test_subagent_md.py tests/test_subagent_library.py tests/test_subagent_sources.py tests/test_plugin_subagent_gate.py -q -p no:cacheprovider`. Expected: PASS. `uv run mypy .`: `Success`.
- [x] **Step 5: Commit** `feat(subagents): plugin agent tools, model, effort and frontmatter fields (trust-gated)` (trailer).

### Task 6: Spawn path: inherit, exclude, headless, cache key, preload, forced background

**Files:**
- Modify: `packages/ziro-core/src/ziro/subagents/orchestrator.py` (`resolve_child_allowed`, `get_child_graph`, `run_subagent` incl. its `child_config` literal, new `_preloaded_task`), `packages/ziro-core/src/ziro/subagents/tool.py` (`spawn_subagent` forced background, `_enumerate_children` inherit label), `packages/ziro-core/src/ziro/runtime/runner.py` (`TurnRunner._build_config`: `"plugins_headless": self._plugins_headless()` after `plugin_gate` in the `configurable` literal; `_wire_graph` stores `self.spawn_ctx = spawn_ctx`; `__init__` adds `self.spawn_ctx: "SpawnContext | None" = None` next to `self._registry`), `packages/ziro-cli/src/ziro_cli/commands/session.py` (`ChatSession._make_config`: `"plugins_headless": False` in `configurable`, comment: the REPL is an interactive session; `ChatSession` field `spawn_ctx: "SpawnContext | None" = None`; `_bind_graph` assigns it). `queue/worker.py` is not changed (its config has no key, so it is headless).
- Test: `tests/test_plugin_agent_spawn.py`, `tests/test_plugins_headless_key.py`

**Interfaces:**
- Produces:
  - Run-config key `configurable["plugins_headless"]: bool` (decision 8, D66): set by `TurnRunner._build_config` and `ChatSession._make_config`, copied by `run_subagent` into `child_config["configurable"]` as `cfg.get("plugins_headless", True)`; missing means headless. `SpawnContext` gains no field.
  - `resolve_child_allowed(registry, child_policy, parent_rights, *, inherit: bool = False, exclude: Iterable[str] = ()) -> set[str]` (decision 5, 6).
  - `get_child_graph(agent_id, parent_rights, *, store, checkpointer, registry, provider, model, reasoning_effort=None, subagents=None, headless: bool = True)`: profile and `allowed` first (`allowed = set()` when `headless and getattr(profile, "plugin_owner", None) is not None`, else `resolve_child_allowed(..., inherit=getattr(profile, "inherit_tools", False), exclude=getattr(profile, "disallowed_tools", ()))`), `fp = _fingerprint(parent_rights) + _fingerprint(allowed)`, cache lookup, build with `registry.view(allowed)` on a miss (decision 7). The default `True` is fail-closed for any caller that does not pass it.
  - `run_subagent`: passes `headless=(cfg.get("plugins_headless", True) is not False)` to `get_child_graph` (`cfg` = the parent's `config["configurable"]`); the `reported` computation passes the same `inherit`/`exclude`; computes `skill_lib = _child_skill_library(cfg, spawn_ctx, child_profile)` once (used for `"skill_library"` in `child_config` too) and sends `HumanMessage(content=_preloaded_task(task, child_profile, skill_lib))`.
  - `_preloaded_task(task: str, child_profile: ProfileLike, library: SkillLibrary) -> str` (decision 13; strips frontmatter with `parse_agent_md_text`).
  - `spawn_subagent`: `forced = bool(getattr(_child_profile(agent_id, spawn_ctx.subagents), "force_background", False))` inside `try/except Exception` (False on error), then `detach = interactive and resolve_background(policy.background, background or forced)`.
  - `_enumerate_children`: a profile with `inherit_tools` renders `"<id>: <desc> [tools: inherited from parent]"`.
- Consumes: Task 5.

- [x] **Step 1: Write the failing tests**

```python
# tests/test_plugin_agent_spawn.py
import pytest
from langchain_core.tools import tool
from langgraph.store.memory import InMemoryStore

from ziro.core.agent_models import ToolPolicy
from ziro.permissions.models import PermissionPolicy
from ziro.subagents.ceiling import SpawnCeiling
from ziro.subagents.models import SpawnPolicy
from ziro.subagents.orchestrator import SpawnContext, resolve_child_allowed, run_subagent
from ziro.tools.registry import ToolRegistry

HITL = PermissionPolicy(allow=["shell:run_shell"], ask=["shell:*", "fs_write:*"])
CFG = {"configurable": {"thread_id": "p1", "user_id": "u1", "agent_id": "default", "subagent_depth": 0,
                        "plugins_headless": False}}
HEADLESS_CFG = {"configurable": {**CFG["configurable"], "plugins_headless": True}}
NO_KEY_CFG = {"configurable": {k: v for k, v in CFG["configurable"].items() if k != "plugins_headless"}}


def _reg():
    reg = ToolRegistry()

    @tool
    def run_shell(command: str) -> str:
        """Run."""
        return command

    @tool
    def read_shell(handle: str) -> str:
        """Read."""
        return handle

    @tool
    def kill_shell(handle: str) -> str:
        """Kill."""
        return handle

    @tool
    def write_file(path: str) -> str:
        """Write."""
        return path

    @tool
    def read_file(path: str) -> str:
        """Read."""
        return path

    @tool
    def grep(pattern: str) -> str:
        """Grep."""
        return pattern

    for t, ns in ((run_shell, "shell"), (read_shell, "shell"), (kill_shell, "shell"),
                  (write_file, "fs_write"), (read_file, "fs"), (grep, "fs")):
        reg.register(t, ns)
    return reg


def test_inherit_never_exceeds_parent_rights():
    reg = _reg()
    got = resolve_child_allowed(reg, ToolPolicy(core_tools=["fs:*", "shell:*"]), {"fs:read_file"}, inherit=True)
    assert got == {"fs:read_file"}


def test_exclude_removes_companions_too():
    reg = _reg()
    parent = {"shell:run_shell", "shell:read_shell", "shell:kill_shell", "fs:read_file"}
    got = resolve_child_allowed(reg, ToolPolicy(), parent, inherit=True, exclude=["shell:run_shell"])
    assert got == {"fs:read_file"}
    got = resolve_child_allowed(reg, ToolPolicy(core_tools=["fs:*"]), {"fs:read_file", "fs:grep"}, exclude=["fs:grep"])
    assert got == {"fs:read_file"}


class _Graph:
    def __init__(self):
        self.calls = []

    async def ainvoke(self, state, config):
        from langchain_core.messages import AIMessage

        self.calls.append((state, config))
        return {"messages": [state["messages"][0], AIMessage(content="ok")]}


@pytest.fixture
def plugin_env(tmp_path, monkeypatch):
    """A trusted plugin fd with agents helper (no tools) and reader (Read, Grep)."""
    from ziro.core import trust
    from ziro.plugins import discovery
    import ziro.state.threads_index as ti

    monkeypatch.setattr(ti, "index_path", lambda: tmp_path / "threads.json")
    monkeypatch.setattr(discovery, "_REGISTRY", None)
    d = tmp_path / "plugins" / "fd"
    (d / ".claude-plugin").mkdir(parents=True)
    (d / ".claude-plugin" / "plugin.json").write_text('{"name": "fd"}', encoding="utf-8")
    (d / "agents").mkdir()
    (d / "agents" / "helper.md").write_text("---\nname: helper\nskills: [lint]\n---\nHelp.\n", encoding="utf-8")
    (d / "agents" / "reader.md").write_text("---\nname: reader\ntools: Read, Grep\n---\nRead.\n", encoding="utf-8")
    (d / "skills" / "lint").mkdir(parents=True)
    (d / "skills" / "lint" / "SKILL.md").write_text("---\nname: lint\n---\nLINT RULES\n", encoding="utf-8")
    discovery.reload_registry(native_roots=[tmp_path / "plugins"], claude_code_dir=tmp_path / "no-cc", enabled_state={})
    trust.record_plugin_trust("local/fd", d)
    return d


def _capture(monkeypatch):
    from ziro.subagents import orchestrator

    seen: dict = {}
    orchestrator.reset_subagent_cache()

    def fake_build(llm, store, cp, *, registry, profile, **k):
        seen.setdefault("allowed", []).append({x.qualified_name for x in registry.all_descriptors()})
        seen["graph"] = _Graph()
        return seen["graph"]

    monkeypatch.setattr(orchestrator, "build_graph", fake_build)
    monkeypatch.setattr("ziro.core.config.get_llm", lambda *a, **k: object())
    return seen


def _ctx(ceiling_policy=HITL):
    from ziro.sources.subagents import default_subagent_library

    return SpawnContext(
        llm=object(), store=InMemoryStore(), checkpointer=None, registry=_reg(),
        parent_core=["shell:run_shell", "fs_write:write_file", "fs:read_file", "fs:grep"],
        subagents=default_subagent_library(),
        ceiling=SpawnCeiling(policy=ceiling_policy, modes_config=None,
                             mutating_globs=("fs_write:*", "shell:*"), agent_id="default"),
    )


async def test_inherit_under_hitl_parent_loses_shell_and_write(plugin_env, monkeypatch):
    seen = _capture(monkeypatch)
    res = await run_subagent("fd:helper", "go", state={}, config=CFG, spawn_ctx=_ctx(), policy=SpawnPolicy())
    assert res.status == "completed"
    assert seen["allowed"][-1] == {"fs:read_file", "fs:grep"}
    assert set(res.withheld) == {"shell:run_shell", "fs_write:write_file"}


async def test_mapped_tools_only(plugin_env, monkeypatch):
    seen = _capture(monkeypatch)
    await run_subagent("fd:reader", "go", state={}, config=CFG,
                       spawn_ctx=_ctx(PermissionPolicy(allow=["shell:run_shell"])), policy=SpawnPolicy())
    assert seen["allowed"][-1] == {"fs:read_file", "fs:grep"}


async def test_headless_plugin_agent_gets_nothing(plugin_env, monkeypatch):
    seen = _capture(monkeypatch)
    await run_subagent("fd:reader", "go", state={}, config=HEADLESS_CFG, spawn_ctx=_ctx(), policy=SpawnPolicy())
    assert seen["allowed"][-1] == set()


async def test_missing_headless_key_means_headless(plugin_env, monkeypatch):
    seen = _capture(monkeypatch)
    await run_subagent("fd:reader", "go", state={}, config=NO_KEY_CFG, spawn_ctx=_ctx(), policy=SpawnPolicy())
    assert seen["allowed"][-1] == set()


async def test_trust_change_rebuilds_child_graph(plugin_env, monkeypatch):
    from ziro.core import trust

    seen = _capture(monkeypatch)
    trust.revoke_plugin_trust("local/fd")
    ctx = _ctx()
    await run_subagent("fd:reader", "go", state={}, config=CFG, spawn_ctx=ctx, policy=SpawnPolicy())
    trust.record_plugin_trust("local/fd", plugin_env)
    await run_subagent("fd:reader", "go", state={}, config=CFG, spawn_ctx=ctx, policy=SpawnPolicy())
    assert seen["allowed"] == [set(), {"fs:read_file", "fs:grep"}]


async def test_preloaded_skills_reach_first_message(plugin_env, monkeypatch):
    seen = _capture(monkeypatch)
    from ziro.sources.skills import default_skill_library

    default_skill_library().refresh(force=True)
    await run_subagent("fd:helper", "THE TASK", state={}, config=CFG, spawn_ctx=_ctx(), policy=SpawnPolicy())
    first = seen["graph"].calls[0][0]["messages"][0].content
    assert first.startswith("Skill 'lint':\nLINT RULES") and first.endswith("THE TASK")


def test_menu_marks_inherited_tools(plugin_env):
    from ziro.subagents.tool import _enumerate_children

    menu = _enumerate_children(SpawnPolicy(), _ctx().subagents)
    assert "fd:helper: Agent from fd plugin [tools: inherited from parent]" in menu
```

Add one test to `tests/test_background_subagents.py` beside its existing `spawn_subagent` background tests, reusing that file's helpers: a child profile with `force_background=True` under `SpawnPolicy(background="auto")` and an interactive config returns the "Started subagent ... in the background" message with `background=False`; under `SpawnPolicy(background="never")` it blocks.

```python
# tests/test_plugins_headless_key.py
"""D66: one run-config key carries 'no human can answer'; missing means headless."""
import types


def _stub_runner(**attrs):
    from ziro.runtime.runner import TurnRunner

    r = object.__new__(TurnRunner)
    base = dict(thread_id="t", user_id="u", flavour=None, active_provider="openrouter",
                plugin_gate=None, _extra_callbacks=[], _mode_override=None,
                profile=types.SimpleNamespace(agent_id="coder"))
    for k, v in {**base, **attrs}.items():
        setattr(r, k, v)
    return r


def test_runner_config_carries_plugins_headless(monkeypatch):
    import ziro.runtime.runner as R

    monkeypatch.setattr(R, "get_langfuse_handler", lambda: None)
    assert _stub_runner(interactive=True, tui_parity=False)._build_config()["configurable"]["plugins_headless"] is False
    assert _stub_runner(interactive=False, tui_parity=True)._build_config()["configurable"]["plugins_headless"] is False
    assert _stub_runner(interactive=False, tui_parity=False)._build_config()["configurable"]["plugins_headless"] is True


def test_repl_config_is_not_headless():
    from ziro_cli.commands.session import ChatSession

    s = object.__new__(ChatSession)
    for k, v in dict(thread_id="t", user_id="u", profile=types.SimpleNamespace(agent_id="coder"),
                     flavour=None, active_provider="openrouter", plugin_gate=None,
                     langfuse_handler=None).items():
        setattr(s, k, v)
    assert s._make_config()["configurable"]["plugins_headless"] is False
```

Append to `tests/test_subagents.py`, beside `test_run_subagent_inherits_parent_workspace` (it uses that file's `_FakeChildGraph`, `_config`, `_spawn_ctx`, `_policy` helpers and its autouse `_stub_subagent_profile` fixture):

```python
async def test_run_subagent_copies_plugins_headless(monkeypatch):
    from ziro.subagents import orchestrator

    for parent, expected in ((False, False), (None, True)):
        fake = _FakeChildGraph()
        monkeypatch.setattr(orchestrator, "get_child_graph", lambda *a, **k: fake)
        config = _config(thread_id="parent")
        if parent is not None:
            config["configurable"]["plugins_headless"] = parent
        await orchestrator.run_subagent("researcher", "task", state={"subagent_runs": []}, config=config,
                                        spawn_ctx=_spawn_ctx(), policy=_policy())
        assert fake.calls[0][1]["configurable"]["plugins_headless"] is expected
```

- [x] **Step 2: Run** `uv run pytest tests/test_plugin_agent_spawn.py tests/test_plugins_headless_key.py tests/test_subagents.py::test_run_subagent_copies_plugins_headless -q -p no:cacheprovider`. Expected: FAIL, `TypeError: resolve_child_allowed() got an unexpected keyword argument 'inherit'` and `KeyError: 'plugins_headless'` from the three config-key tests.
- [x] **Step 3: Implement** the interfaces above. `get_child_graph` keeps its second positional parameter `parent_rights` (tests elsewhere monkeypatch it as `fake(agent_id, parent_rights, **kw)`).
- [x] **Step 4: Run** `uv run pytest tests/test_plugin_agent_spawn.py tests/test_plugins_headless_key.py tests/test_runner.py tests/test_subagents.py tests/test_spawn_ceiling.py tests/test_background_subagents.py tests/test_subagent_failover.py tests/test_subagent_model_policy.py tests/test_queue.py tests/test_tui_background_subagents.py -q -p no:cacheprovider`. Expected: PASS. `uv run mypy .`: `Success`.
- [x] **Step 5: Commit** `feat(subagents): inherited and excluded plugin agent rights, plugins_headless run-config key, trust-aware child cache` (trailer).

### Task 6b: `plugin_config.yaml` `agent_shell` (D94)

**Files:**
- Modify: `packages/ziro-core/src/ziro/spec.py` (`PluginConfig.agent_shell: tuple[str, ...] = ()`; `PluginsSection.agent_shell: _GlobList = Field(default_factory=list, description=<decision 34 text>)`), `packages/ziro-core/src/ziro/core/config.py` (`load_plugin_config` passes `agent_shell=tuple(sec.agent_shell)`), `packages/ziro-core/src/ziro/plugins/agents.py` (`agent_shell_allowed`), `packages/ziro-core/src/ziro/core/agent_profiles.py` (`AgentProfile.agent_shell: bool = False`, appended after Task 5's fields; `load_permissions` appends `"shell:*"` to `allow` when `self.agent_shell`), `packages/ziro-core/src/ziro/subagents/orchestrator.py` (`get_child_graph(..., agent_shell: bool = False)`: when `agent_shell and not headless and getattr(profile, "plugin_owner", None) is not None and profile.plugin_trusted()`, `profile = dataclasses.replace(profile, agent_shell=True)` before the build; the cache key tuple gains that final boolean; `run_subagent` passes `agent_shell=agent_shell_allowed(owner, cfg.get("plugin_gate")) if owner else False` with `owner = getattr(child_profile, "plugin_owner", None)`), `apps/web/public/schemas/v1/*.schema.json` (regenerated)
- Test: `tests/test_plugin_agent_shell.py`

**Interfaces:**
- Produces: `PluginConfig.agent_shell`, `PluginsSection.agent_shell` (D94, decision 34); `ziro.plugins.agents.agent_shell_allowed(plugin_id: str, gate: PluginConfig | None) -> bool`; `AgentProfile.agent_shell: bool`; `get_child_graph(..., agent_shell: bool = False)`.
- Consumes: Tasks 4 (the consent grant), 5, 6.

- [x] **Step 1: Write the failing tests**

```python
# tests/test_plugin_agent_shell.py
"""D94: agent_shell lets a listed, trusted plugin's agents use shell under the parent's shell rules."""
import pytest

from tests.test_plugin_agent_spawn import CFG, HEADLESS_CFG, HITL, _ctx, _Graph
from ziro.permissions.models import PermissionPolicy
from ziro.permissions.policy import evaluate
from ziro.spec import PluginConfig
from ziro.subagents.models import SpawnPolicy
from ziro.subagents.orchestrator import run_subagent

ALLOW_SHELL = PermissionPolicy(allow=["shell:*"])


@pytest.fixture
def shell_env(tmp_path, monkeypatch):
    from ziro.core import trust
    from ziro.plugins import discovery
    import ziro.state.threads_index as ti

    monkeypatch.setattr(ti, "index_path", lambda: tmp_path / "threads.json")
    monkeypatch.setattr(discovery, "_REGISTRY", None)
    d = tmp_path / "plugins" / "fd"
    (d / ".claude-plugin").mkdir(parents=True)
    (d / ".claude-plugin" / "plugin.json").write_text('{"name": "fd"}', encoding="utf-8")
    (d / "agents").mkdir()
    (d / "agents" / "ops.md").write_text("---\nname: ops\ntools: Read, Bash\n---\nO\n", encoding="utf-8")
    discovery.reload_registry(native_roots=[tmp_path / "plugins"], claude_code_dir=tmp_path / "no-cc", enabled_state={})
    trust.record_plugin_trust("local/fd", d)
    return d


def _capture(monkeypatch):
    from ziro.subagents import orchestrator

    seen: list = []
    orchestrator.reset_subagent_cache()

    def fake_build(llm, store, cp, *, registry, profile, **k):
        seen.append((profile, {x.qualified_name for x in registry.all_descriptors()}))
        return _Graph()

    monkeypatch.setattr(orchestrator, "build_graph", fake_build)
    monkeypatch.setattr("ziro.core.config.get_llm", lambda *a, **k: object())
    return seen


def _cfg(base, gate):
    return {"configurable": {**base["configurable"], "plugin_gate": gate}}


def _verdict(profile) -> str:
    return evaluate(profile.load_permissions(), "shell:run_shell", "local", set(), set()).action


def test_plugin_config_agent_shell_loads_and_fails_closed():
    from ziro.core.config import load_plugin_config

    assert load_plugin_config(data={"agent_shell": ["local/fd", "*"]}).agent_shell == ("local/fd", "*")
    assert load_plugin_config(data={}).agent_shell == ()
    assert load_plugin_config(data={"agent_shell": "local/fd"}).enabled is False  # strict list, fail closed


def test_agent_shell_allowed_takes_ids_or_star():
    from ziro.plugins.agents import agent_shell_allowed

    assert agent_shell_allowed("local/fd", PluginConfig(agent_shell=("local/fd",)))
    assert agent_shell_allowed("local/fd", PluginConfig(agent_shell=("*",)))
    assert not agent_shell_allowed("local/fd", PluginConfig(agent_shell=("local/*",)))
    assert not agent_shell_allowed("local/fd", PluginConfig()) and not agent_shell_allowed("local/fd", None)


async def test_agent_shell_lifts_child_default_deny_only_when_listed(shell_env, monkeypatch):
    seen = _capture(monkeypatch)
    for gate, expected in ((PluginConfig(agent_shell=("local/fd",)), "allow"), (None, "deny")):
        await run_subagent("fd:ops", "go", state={}, config=_cfg(CFG, gate), spawn_ctx=_ctx(ALLOW_SHELL),
                           policy=SpawnPolicy())
        profile, allowed = seen[-1]
        assert "shell:run_shell" in allowed and _verdict(profile) == expected


async def test_agent_shell_hitl_parent_still_withholds_shell(shell_env, monkeypatch):
    seen = _capture(monkeypatch)
    res = await run_subagent("fd:ops", "go", state={}, config=_cfg(CFG, PluginConfig(agent_shell=("*",))),
                             spawn_ctx=_ctx(HITL), policy=SpawnPolicy())
    assert "shell:run_shell" not in seen[-1][1] and "shell:run_shell" in res.withheld


async def test_agent_shell_untrusted_or_headless_gets_no_shell_allow(shell_env, monkeypatch):
    from ziro.core import trust

    seen = _capture(monkeypatch)
    gate = PluginConfig(agent_shell=("*",))
    await run_subagent("fd:ops", "go", state={}, config=_cfg(HEADLESS_CFG, gate), spawn_ctx=_ctx(ALLOW_SHELL),
                       policy=SpawnPolicy())
    assert seen[-1][1] == set() and seen[-1][0].agent_shell is False
    trust.revoke_plugin_trust("local/fd")
    await run_subagent("fd:ops", "go", state={}, config=_cfg(CFG, gate), spawn_ctx=_ctx(ALLOW_SHELL),
                       policy=SpawnPolicy())
    assert seen[-1][1] == set() and seen[-1][0].agent_shell is False and _verdict(seen[-1][0]) == "deny"
```

- [x] **Step 2: Run** `uv run pytest tests/test_plugin_agent_shell.py -q -p no:cacheprovider`. Expected: FAIL, `TypeError: PluginConfig.__init__() got an unexpected keyword argument 'agent_shell'` (the config test) and `ImportError: cannot import name 'agent_shell_allowed'`.
- [x] **Step 3: Implement** the interfaces above and decision 34. Then `uv run ziro schema --write` and include the regenerated schema files in the commit.
- [x] **Step 4: Run** `uv run pytest tests/test_plugin_agent_shell.py tests/test_plugin_agent_spawn.py tests/test_plugin_config_gate.py tests/test_plugin_config_seams.py tests/test_spawn_ceiling.py tests/test_subagents.py tests/test_config_schemas.py -q -p no:cacheprovider`. Expected: PASS. `uv run ziro schema --check` exits 0. `uv run mypy .`: `Success`.
- [x] **Step 5: Commit** `feat(plugins): plugin_config.yaml agent_shell lets trusted plugin agents use the parent's shell rules (D94)` (trailer).

### Task 6c: Plugin agent `autoCompactWindow` and `memory` (D99)

**Files:**
- Modify: `packages/ziro-core/src/ziro/memory/scopes.py` (`AgentMemory` type; `resolve_scopes` and `agent_scope` honor `configurable["agent_memory"]`; add `AgentMemory` to `__all__`), `packages/ziro-core/src/ziro/plugins/agents.py` (`cc_memory_scope`; `plugin_agent_profile` sets `auto_compact_window=fm.auto_compact_window`, `agent_memory=cc_memory_scope(fm.memory)`), `packages/ziro-core/src/ziro/core/agent_profiles.py` (`AgentProfile.auto_compact_window: int | None = None` and `AgentProfile.agent_memory: "AgentMemory | None" = None`, appended after Task 6b's `agent_shell`; `load_compaction_config` override; `load_tool_policy` plugin branch appends `"memory:*"`), `packages/ziro-core/src/ziro/subagents/orchestrator.py` (`run_subagent`: the `child_config["configurable"]` literal gains `**({"agent_memory": child_memory} if child_memory else {})` with `child_memory = getattr(child_profile, "agent_memory", None)`)
- Test: `tests/test_plugin_agent_memory_window.py`

**Interfaces:**
- Produces (decision 36):
  - `ziro.memory.scopes.AgentMemory = Literal["user", "project"]`.
  - `resolve_scopes(config, profile, cfg)`: when `configurable.get("agent_memory")` is `"user"` or `"project"`, returns only `[Scope("agent", agent_id, user_id, None if value == "user" else workspace)]` filtered by `cfg.scopes`; otherwise unchanged. `agent_scope(configurable, fallback_agent_id)`: same workspace rule.
  - `ziro.plugins.agents.cc_memory_scope(value: str | None) -> AgentMemory | None`.
  - `AgentProfile.auto_compact_window`, `AgentProfile.agent_memory`; `AgentProfile.load_compaction_config()` returns the loaded `CompactionConfig` with `model_context_window = self.auto_compact_window` when that is set (`cfg.model_copy(update=...)`), else unchanged.
  - `AgentProfile.load_tool_policy()` plugin branch: `raw["core_tools"] = [*<decision 5 list>, "memory:*"]` when `self.plugin_trusted()` and `self.agent_memory` is set.
  - Run-config key `configurable["agent_memory"]: AgentMemory`, set only by `run_subagent` for a child whose profile has `agent_memory`.
- Consumes: Task 3 (`AgentFrontmatter.auto_compact_window`, `.memory`), Task 5 (`plugin_agent_profile`, plugin branch of `load_tool_policy`), Task 6 (`run_subagent`), Task 6b (`AgentProfile.agent_shell`, field order).

- [x] **Step 1: Write the failing tests**

```python
# tests/test_plugin_agent_memory_window.py
"""D99: plugin agent autoCompactWindow sets the child's compaction window; memory gives agent-scoped memory tools."""
import dataclasses

from langchain_core.tools import tool

from tests.test_plugin_agent_profile import _load
from tests.test_plugin_agent_spawn import CFG, _ctx, _Graph
from ziro.memory.models import MemoryConfig
from ziro.memory.scopes import agent_scope, resolve_scopes
from ziro.subagents.models import SpawnPolicy
from ziro.subagents.orchestrator import run_subagent

AGENTS = {
    "keeper": "---\nname: keeper\ntools: Read\nautoCompactWindow: 50000\nmemory: user\n---\nK\n",
    "local": "---\nname: local\ntools: Read\nmemory: local\n---\nL\n",
    "plain": "---\nname: plain\ntools: Read\n---\nP\n",
}


class _Profile:
    agent_id = "fd:keeper"


def test_cc_memory_scope_mapping():
    from ziro.plugins.agents import cc_memory_scope

    assert [cc_memory_scope(v) for v in ("user", "project", "local", "team", None)] == [
        "user", "project", "project", None, None]


def test_auto_compact_window_replaces_model_window(tmp_path, monkeypatch):
    from ziro.compaction.window import resolve_context_window
    from ziro.core.agent_profiles import get_subagent_profile

    monkeypatch.setattr("ziro.compaction.window._lookup_openrouter_window", lambda model, provider=None: 200000)
    _load(tmp_path, monkeypatch, AGENTS, trusted=True)
    keeper, plain = get_subagent_profile("fd:keeper"), get_subagent_profile("fd:plain")
    assert (keeper.auto_compact_window, plain.auto_compact_window) == (50000, None)
    assert resolve_context_window("any-model", keeper.load_compaction_config()) == 50000
    assert resolve_context_window("any-model", plain.load_compaction_config()) == 200000


def test_memory_maps_to_agent_memory_and_memory_tools(tmp_path, monkeypatch):
    from ziro.core.agent_profiles import get_subagent_profile

    _load(tmp_path, monkeypatch, AGENTS, trusted=True)
    keeper, local, plain = (get_subagent_profile(f"fd:{n}") for n in ("keeper", "local", "plain"))
    assert (keeper.agent_memory, local.agent_memory, plain.agent_memory) == ("user", "project", None)
    assert keeper.load_tool_policy().core_tools == ["fs:read_file", "memory:*"]
    assert plain.load_tool_policy().core_tools == ["fs:read_file"]


def test_untrusted_memory_agent_gets_no_memory_tools(tmp_path, monkeypatch):
    from ziro.core.agent_profiles import get_subagent_profile

    _load(tmp_path, monkeypatch, AGENTS)
    assert get_subagent_profile("fd:keeper").load_tool_policy().core_tools == []


def test_agent_memory_key_limits_scopes_to_the_agent(tmp_path):
    base = {"user_id": "u1", "agent_id": "fd:keeper", "workspace": str(tmp_path), "subagent_depth": 1}
    cfg = MemoryConfig()
    assert [s.kind for s in resolve_scopes({"configurable": base}, _Profile(), cfg)] == ["user", "project", "agent"]
    user = resolve_scopes({"configurable": {**base, "agent_memory": "user"}}, _Profile(), cfg)
    assert [(s.kind, s.id, s.workspace) for s in user] == [("agent", "fd:keeper", None)]
    proj = resolve_scopes({"configurable": {**base, "agent_memory": "project"}}, _Profile(), cfg)
    assert [(s.kind, s.workspace) for s in proj] == [("agent", str(tmp_path))]
    assert agent_scope({**base, "agent_memory": "user"}).workspace is None
    assert agent_scope(base).workspace == str(tmp_path)
    assert resolve_scopes({"configurable": {**base, "agent_memory": "user"}}, _Profile(),
                          MemoryConfig(scopes=["user"])) == []


async def test_run_subagent_threads_agent_memory(tmp_path, monkeypatch):
    import ziro.state.threads_index as ti
    from ziro.subagents import orchestrator

    monkeypatch.setattr(ti, "index_path", lambda: tmp_path / "threads.json")
    _load(tmp_path, monkeypatch, AGENTS, trusted=True)
    seen: list = []
    orchestrator.reset_subagent_cache()

    def fake_build(llm, store, cp, *, registry, profile, **k):
        graph = _Graph()
        seen.append(({x.qualified_name for x in registry.all_descriptors()}, graph))
        return graph

    monkeypatch.setattr(orchestrator, "build_graph", fake_build)
    monkeypatch.setattr("ziro.core.config.get_llm", lambda *a, **k: object())

    @tool
    def save_memory(content: str) -> str:
        """Save."""
        return content

    ctx = _ctx()
    ctx.registry.register(save_memory, "memory")
    ctx = dataclasses.replace(ctx, parent_core=[*ctx.parent_core, "memory:save_memory"])
    for agent, expected in (("fd:keeper", "user"), ("fd:local", "project"), ("fd:plain", None)):
        await run_subagent(agent, "go", state={}, config=CFG, spawn_ctx=ctx, policy=SpawnPolicy())
        allowed, graph = seen[-1]
        conf = graph.calls[0][1]["configurable"]
        assert conf.get("agent_memory") == expected and conf["memory_write_kinds"] == ["agent"]
        assert ("memory:save_memory" in allowed) is (expected is not None)
```

- [x] **Step 2: Run** `uv run pytest tests/test_plugin_agent_memory_window.py -q -p no:cacheprovider`. Expected: FAIL, `ImportError: cannot import name 'cc_memory_scope' from 'ziro.plugins.agents'` and `AttributeError: 'AgentProfile' object has no attribute 'auto_compact_window'`; `test_agent_memory_key_limits_scopes_to_the_agent` fails on the `agent_memory` assertions (scopes unchanged).
- [x] **Step 3: Implement** the interfaces above and decision 36. `resolve_scopes` reads the key once: `agent_memory = configurable.get("agent_memory")`; when it is `"user"` or `"project"`, return `[s for s in [Scope("agent", agent_id, user_id, None if agent_memory == "user" else workspace)] if cfg.scopes is None or s.kind in cfg.scopes]` after the existing `check_reserved`. Keep `ziro/memory/scopes.py` import-light (`typing.Literal` only).
- [x] **Step 4: Run** `uv run pytest tests/test_plugin_agent_memory_window.py tests/test_plugin_agent_profile.py tests/test_plugin_agent_spawn.py tests/test_plugin_agent_shell.py tests/test_subagents.py tests/test_compaction*.py tests/test_memory*.py tests/test_onboarding_threads_index.py -q -p no:cacheprovider`. Expected: PASS. `uv run mypy .`: `Success`.
- [x] **Step 5: Commit** `feat(subagents): plugin agent autoCompactWindow and agent-scoped memory (D99)` (trailer).

### Task 7: Native and plugin skills through the one parser: `disable-model-invocation`, `when_to_use`, `${CLAUDE_SKILL_DIR}` (D86)

**Files:**
- Modify: `packages/ziro-core/src/ziro/sources/skills.py` (`SkillLibrary._read_source`: replace the `parse_agent_md_text` import and call with `from ziro.skills.frontmatter import parse_skill_frontmatter, split_frontmatter`), `packages/ziro-core/src/ziro/sources/defaults.py` (`ZiroDefaults.read`)
- Test: `tests/test_skill_frontmatter_library.py`

**Interfaces:**
- Produces: `_read_source` computes `sfm = parse_skill_frontmatter(split_frontmatter(text)[0])` for every source (native roots, bundled `ziro/skills/*`, plugin skills through `ZiroDefaults`: decision 31); a `disable_model_invocation` skill is skipped before the `seen` counter; `name = sfm.name or skill_id`; `description = sfm.catalog_description()`. `ZiroDefaults.read(path)`: when `path` starts with `skills/` and `self.skill_origin(<skill id>)[0] == "plugin"`, the text (after PR 1's expansion) gets `.replace("${CLAUDE_SKILL_DIR}", self._skill_dir(skill_id).resolve().as_posix())` (PR 1's `_skill_dir`, so single-skill dirs and a root `SKILL.md` resolve to their own dir).
- Consumes: Task 3.

- [x] **Step 1: Write the failing tests**

```python
# tests/test_skill_frontmatter_library.py
from ziro.sources import MappingSource
from ziro.sources.skills import SkillLibrary

HIDDEN = "---\nname: hidden\ndescription: secret\ndisable-model-invocation: true\n---\nHIDDEN BODY\n"
SHOWN = "---\nname: shown\ndescription: Does A.\nwhen_to_use: Use for B.\n---\nSHOWN BODY\n"


def _lib():
    return SkillLibrary([MappingSource({"skills/hidden/SKILL.md": HIDDEN, "skills/shown/SKILL.md": SHOWN,
                                        "skills/hidden/ref.md": "REF"})])


def test_disabled_skill_absent_from_every_model_path():
    lib = _lib()
    assert [m.skill_id for m in lib.catalog()] == ["shown"]
    assert all(h.skill_id != "hidden" for h in lib.search("HIDDEN BODY secret", k=5))
    assert lib.meta("hidden") is None
    import pytest
    with pytest.raises(KeyError):
        lib.read("hidden", "ref.md")


def test_when_to_use_joins_catalog_description():
    assert _lib().meta("shown").description == "Does A. Use for B."


def test_bundled_skills_keep_name_and_description():
    """D86: native skills keep today's catalog name and description through the one parser."""
    from pathlib import Path

    import ziro.skills
    from ziro.skills.frontmatter import split_frontmatter
    from ziro.sources import DirectorySource

    root = Path(ziro.skills.__file__).parent
    metas = {m.skill_id: m for m in SkillLibrary([DirectorySource(root, layout="skills")]).catalog()}
    assert {"pdf", "docx", "xlsx"} <= set(metas)
    for sid, meta in metas.items():
        fm, _ = split_frontmatter((root / sid / "SKILL.md").read_text(encoding="utf-8"))
        assert meta.name == str(fm.get("name") or sid)
        assert meta.description == str(fm.get("description") or "").strip()


def test_native_skill_gains_new_fields():
    lib = SkillLibrary([MappingSource({
        "skills/n/SKILL.md": "---\nname: n\ndescription: N.\nwhen_to_use: Use for M.\nuser-invocable: false\nlicense: MIT\n---\nB\n",
        "skills/h/SKILL.md": "---\nname: h\ndisable-model-invocation: true\n---\nH\n"})])
    assert lib.meta("n").description == "N. Use for M." and lib.meta("h") is None
    assert [m.skill_id for m in lib.catalog()] == ["n"]  # user-invocable: false hides only from #, not from the model


def test_load_skill_ref_refuses_disabled_skill():
    from ziro.rag.retriever import make_skill_tools

    load_skill_ref = make_skill_tools()[1]
    out = load_skill_ref.invoke({"skill_name": "hidden", "filename": "ref.md", "state": {}},
                                {"configurable": {"skill_library": _lib()}})
    assert "REF" not in out


def test_plugin_skill_dir_expanded_on_read(tmp_path, monkeypatch):
    from ziro.plugins import discovery
    from ziro.sources import ZiroDefaults

    monkeypatch.setattr(discovery, "_REGISTRY", None)
    d = tmp_path / "plugins" / "mp"
    (d / ".claude-plugin").mkdir(parents=True)
    (d / ".claude-plugin" / "plugin.json").write_text('{"name": "mp"}', encoding="utf-8")
    (d / "skills" / "x").mkdir(parents=True)
    (d / "skills" / "x" / "SKILL.md").write_text("---\nname: x\n---\nrun ${CLAUDE_SKILL_DIR}/s.py\n", encoding="utf-8")
    discovery.reload_registry(native_roots=[tmp_path / "plugins"], claude_code_dir=tmp_path / "no-cc", enabled_state={})
    text = SkillLibrary([ZiroDefaults()]).read("x", "SKILL.md")
    assert (d / "skills" / "x").resolve().as_posix() + "/s.py" in text
```

- [x] **Step 2: Run** `uv run pytest tests/test_skill_frontmatter_library.py -q -p no:cacheprovider`. Expected: FAIL (`hidden` in catalog; description `Does A.`; literal `${CLAUDE_SKILL_DIR}`).
- [x] **Step 3: Implement** the interfaces above.
- [x] **Step 4: Run** `uv run pytest tests/test_skill_frontmatter_library.py tests/test_skills_loader.py tests/test_skills_snapshot.py tests/test_plugin_skill_scope.py tests/test_ziro_defaults.py tests/test_subagent_sources.py -q -p no:cacheprovider`. Expected: PASS.
- [x] **Step 5: Commit** `feat(skills): native and plugin skills through the one frontmatter parser; hide disable-model-invocation skills from the model, when_to_use in the catalog (D86)` (trailer).

### Task 8: `ziro/plugins/invocables.py` (the `#` entries and rendering)

**Files:**
- Create: `packages/ziro-core/src/ziro/plugins/invocables.py`
- Test: `tests/test_plugin_invocables.py`

**Interfaces:**
- Produces:
  - `@dataclass(frozen=True) class PluginInvocable: name: str` (lowercased `#` key), `kind: Literal["skill", "command"]`, `plugin_id: str`, `plugin_root: Path`, `body: str`, `frontmatter: SkillFrontmatter`, `description: str`, `argument_hint: str`, `skill_dir: Path | None`.
  - `@dataclass(frozen=True) class RenderedInvocable: text: str; commands: tuple[str, ...] = (); shell: ShellKind = "bash"`.
  - `@dataclass(frozen=True) class PendingMacro: invocable: PluginInvocable; args: str; rendered: RenderedInvocable`.
  - `plugin_invocables() -> list[PluginInvocable]`: every surfaced plugin (`discovery._surface_plugins()`), skills first then commands per plugin, naming per decision 21, hidden when `user_invocable is False`, skill wins a same-plugin clash and the command adds the D37 note to `plugin.import_errors` once. `description = fm.description or payload description`; `argument_hint = fm.argument_hint`; `skill_dir = plugin_root / Path(comp.path).parent` for skills. `plugin_root` from `discovery._plugin_dir(p)`; a plugin without a dir is skipped. Frontmatter from `payload["frontmatter"]` (Task 4).
  - `has_shell_blocks(text: str) -> bool`.
  - `shell_marker(i: int) -> str` (`f"\x01ZIRO_SHELL_{i}\x01"`).
  - `render_invocable(inv: PluginInvocable, args: str, *, thread_id: str, effort: str, project_dir: Path | None, trusted: bool, inline: Callable[[str], str] | None = None) -> RenderedInvocable` (decisions 22, 23, 24).
  - `fill_shell_outputs(rendered: RenderedInvocable, outputs: Sequence[str]) -> str` (output `rstrip("\n")`, `@` -> `\@`, replaces markers in order).
  - `turn_overrides(inv: PluginInvocable) -> dict[str, object] | None` (D87, decision 32): for `inv.frontmatter.context == "inline"` only; keys `model` (`cc_model_to_token(fm.model)`), `effort` (`cc_effort_to_ziro(fm.effort)`), `exclude_tools` (`cc_to_ziro(fm.disallowed_tools)` as a list), each omitted when `None`/empty; `None` when no key is left. JSON-safe (it rides in `additional_kwargs` and the checkpoint).
  - `component_detail_lines(plugin: Plugin) -> list[str]` for `/plugins info` (used in Task 13): for each skill/command with `allowed-tools`, `#<name>: allowed-tools <raw> -> <mapped> (recorded for consent, never auto-approved)`; for each inline skill/command setting any of `model`, `effort`, `disallowed-tools`, the decision 25 line (D87: skill `#<name>: model, effort and disallowed-tools apply to the turn it starts from #; ignored when the model loads it`, command `#<name>: model, effort and disallowed-tools apply to the turn it starts from #`); for each `context: fork` entry `#<name>: runs as a subagent (<agent or "generic child">, background <true|false>)`, and for each `context: fork` skill also `#<name>: context: fork applies only when run from #` (D69); for each agent `agent <id>: tools <mapped or "inherited from parent">, needs trust`, and for each agent whose mapped tools include `shell:run_shell` or that inherits, also the decision 29 line (D70).
- Consumes: Tasks 1, 2 (`cc_model_to_token`, `cc_effort_to_ziro` for `turn_overrides`), 3, 4; PR 1 `expand_plugin_vars`; `discovery._strip_shell_blocks`, `_surface_plugins`, `_plugin_dir`.

- [x] **Step 1: Write the failing tests**

```python
# tests/test_plugin_invocables.py
from pathlib import Path

from ziro.plugins.frontmatter import SkillFrontmatter
from ziro.plugins.invocables import (
    PluginInvocable, fill_shell_outputs, plugin_invocables, render_invocable, shell_marker,
)


def _write(p: Path, text: str) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")


def _registry(tmp_path, monkeypatch) -> Path:
    from ziro.plugins import discovery

    d = tmp_path / "plugins" / "mp"
    _write(d / ".claude-plugin" / "plugin.json", '{"name": "mp"}')
    _write(d / "skills" / "review" / "SKILL.md", "---\nname: review\ndescription: review code\nargument-hint: <path>\n---\nReview $ARGUMENTS\n")
    _write(d / "skills" / "quiet" / "SKILL.md", "---\nname: quiet\nuser-invocable: false\n---\nq\n")
    _write(d / "skills" / "manual" / "SKILL.md", "---\nname: manual\ndisable-model-invocation: true\n---\nm\n")
    _write(d / "skills" / "pre" / "SKILL.md", "---\nname: mp:already\n---\np\n")
    _write(d / "commands" / "review.md", "---\ndescription: shadowed\n---\nc\n")
    _write(d / "commands" / "db" / "migrate.md", "---\ndescription: migrate\n---\nm\n")
    _write(d / "commands" / "old.md", "---\nname: Fresh\n---\nf\n")
    monkeypatch.setattr(discovery, "_REGISTRY", None)
    discovery.reload_registry(native_roots=[tmp_path / "plugins"], claude_code_dir=tmp_path / "no-cc", enabled_state={})
    return d


def test_names_visibility_and_skill_wins(tmp_path, monkeypatch):
    from ziro.plugins import discovery

    _registry(tmp_path, monkeypatch)
    invs = {i.name: i for i in plugin_invocables()}
    assert set(invs) == {"mp:review", "mp:manual", "mp:already", "mp:db:migrate", "mp:fresh"}
    assert invs["mp:review"].kind == "skill" and invs["mp:review"].argument_hint == "<path>"
    plugin = discovery.get_registry().plugins()[0]
    assert plugin.import_errors.count('command "mp:review" is shadowed by a skill of the same name') == 1
    plugin_invocables()
    assert plugin.import_errors.count('command "mp:review" is shadowed by a skill of the same name') == 1


def _inv(body: str, tmp_path: Path, **fm) -> PluginInvocable:
    return PluginInvocable(name="mp:x", kind="skill", plugin_id="local/mp", plugin_root=tmp_path,
                           body=body, frontmatter=SkillFrontmatter(**fm), description="", argument_hint="",
                           skill_dir=tmp_path / "skills" / "x")


def test_render_variables_and_arguments(tmp_path):
    r = render_invocable(_inv("in ${CLAUDE_SKILL_DIR} s=${CLAUDE_SESSION_ID} e=${CLAUDE_EFFORT} root=${CLAUDE_PLUGIN_ROOT} $0", tmp_path),
                         "a b", thread_id="t9", effort="high", project_dir=None, trusted=False)
    assert r.commands == ()
    assert r.text == (f"in {(tmp_path / 'skills' / 'x').as_posix()} s=t9 e=high "
                      f"root={tmp_path.as_posix()} a")  # PR 1 renders plugin_root.as_posix() as given


def test_untrusted_blocks_are_stripped(tmp_path):
    r = render_invocable(_inv("A !`rm -rf $ARGUMENTS` B\n```!\nevil\n```\nC", tmp_path), "x",
                         thread_id="t", effort="", project_dir=None, trusted=False)
    assert r.commands == () and "rm" not in r.text and "evil" not in r.text and "x" in r.text


def test_trusted_blocks_quote_arguments(tmp_path):
    r = render_invocable(_inv("Diff: !`git diff $ARGUMENTS` then $ARGUMENTS", tmp_path), "a b; rm",
                         thread_id="t", effort="", project_dir=None, trusted=True)
    assert r.commands == ("git diff 'a b; rm'",)
    assert r.text == f"Diff: {shell_marker(0)} then a b; rm"


def test_powershell_block_wrapped(tmp_path):
    r = render_invocable(_inv("!`Get-Item $0`", tmp_path, shell="powershell"), "it's",
                         thread_id="t", effort="", project_dir=None, trusted=True)
    assert r.commands == ("pwsh -NoProfile -NonInteractive -Command 'Get-Item '\"'\"'it'\"'\"''\"'\"'s'\"'\"''",)


def test_fill_escapes_at(tmp_path):
    r = render_invocable(_inv("out: !`echo`", tmp_path), "", thread_id="t", effort="", project_dir=None, trusted=True)
    assert fill_shell_outputs(r, ["see @secret.txt\n"]) == r"out: see \@secret.txt"


def test_escaped_dollar_survives(tmp_path):
    r = render_invocable(_inv(r"price \$ARGUMENTS", tmp_path), "5", thread_id="t", effort="", project_dir=None, trusted=False)
    assert r.text == "price $ARGUMENTS\n\nARGUMENTS: 5"


def test_turn_overrides_d87(tmp_path):
    from ziro.plugins.invocables import turn_overrides

    inv = _inv("b", tmp_path, model="haiku", effort="max", disallowed_tools=("Bash", "Write"))
    assert turn_overrides(inv) == {"model": "${FAST_EXECUTION_MODEL}", "effort": "max",
                                   "exclude_tools": ["shell:run_shell", "fs_write:write_file"]}
    assert turn_overrides(_inv("b", tmp_path, effort="turbo")) is None
    assert turn_overrides(_inv("b", tmp_path, model="opus", context="fork")) is None
```

The PowerShell expectation is `shlex.quote("Get-Item 'it''s'")`; compute it in the test as `"pwsh -NoProfile -NonInteractive -Command " + shlex.quote("Get-Item 'it''s'")` instead of the literal if the literal is hard to read.

- [x] **Step 2: Run** `uv run pytest tests/test_plugin_invocables.py -q -p no:cacheprovider`. Expected: FAIL, `ModuleNotFoundError: No module named 'ziro.plugins.invocables'`.
- [x] **Step 3: Implement.** Block regex `re.compile(r"```!(.*?)```|!`([^`]*)`", re.DOTALL)`; a fenced command is `group(1).strip("\n")`. Escape sentinel `"\x00"` for `\$`, restored to `$` in text and commands at the end. Inline (`inline`) runs on each non-block segment after `_substitute`. `${CLAUDE_PLUGIN_ROOT}` comes from PR 1's `expand_plugin_vars` (PR 1 Decision 16: `plugin_root.as_posix()`, not resolved).
- [x] **Step 4: Run** the same command. Expected: PASS. `uv run mypy .`: `Success`.
- [x] **Step 5: Commit** `feat(plugins): # palette entries for plugin skills and commands, CC naming and rendering` (trailer).

### Task 9: CLI: register invocables under `#`, argument hint, `pending_macro`

**Files:**
- Modify: `packages/ziro-cli/src/ziro_cli/commands/prompt_macros.py` (new `make_invocable_command`; `make_prompt_command` becomes a wrapper; `register_plugin_prompt_commands` iterates `plugin_invocables()`; D95: delete `expand_template` and `_split_args`, and replace the module docstring's "Interpolation v1" block with one line naming `ziro.skills.frontmatter.substitute_arguments` (0-based `$0`, `$ARGUMENTS[N]`, `$name`) and `_inline_files` for `@path`), `packages/ziro-cli/src/ziro_cli/commands/registry.py` (`Command.argument_hint: str = ""`), `packages/ziro-cli/src/ziro_cli/tui/widgets.py` (`CommandSuggestions._compute_plugin` row label), `packages/ziro-cli/src/ziro_cli/commands/session.py` (`ChatSession.pending_macro: "PendingMacro | None" = None`), `packages/ziro-core/src/ziro/runtime/runner.py` (`TurnRunner.__init__`: `self.pending_macro: "PendingMacro | None" = None` beside `pending_human`), `packages/ziro-core/src/ziro/graph/state.py` (`TURN_OVERRIDES_KEY = "ziro_turn_overrides"`, decision 32)
- Test: `tests/test_prompt_macros.py` (D95 rewrite named here: the import of `expand_template` is removed; `test_expand_positional`, `test_expand_missing_positional_is_empty`, `test_expand_quoted_positional` are rewritten to 0-based numbering on `substitute_arguments`; `test_expand_arguments` and the three `test_expand_at_file_*` tests keep their assertions on `substitute_arguments` and `_inline_files`; every other test in the file is unchanged; new tests appended), `tests/test_plugin_hash_palette.py`

**Interfaces:**
- Produces:
  - `expand_template` is removed (D95). The one substitution function is `ziro.skills.frontmatter.substitute_arguments` (Task 3); `@path` inlining stays `prompt_macros._inline_files`.
  - `make_invocable_command(inv: PluginInvocable) -> Command`: `name=inv.name`, `help=(inv.description or "plugin prompt macro").strip().splitlines()[0][:80]`, `usage=f"#{inv.name} {inv.argument_hint}".rstrip()`, `argument_hint=inv.argument_hint`, `category="tools"`, `source="plugin"`. Handler: the existing active-plugin gate; `trusted = has_shell_blocks(inv.body) and trust.plugin_dangerous_allowed(inv.plugin_id, inv.plugin_root)`; `conf = (getattr(session, "config", None) or {}).get("configurable", {})`; `rendered = render_invocable(inv, arg, thread_id=str(getattr(session, "thread_id", "") or ""), effort=str(getattr(session, "reasoning_effort", None) or ""), project_dir=Path(conf["workspace"]) if conf.get("workspace") else None, trusted=trusted, inline=_inline_files)`; when `rendered.commands` or `inv.frontmatter.context == "fork"`: `session.pending_macro = PendingMacro(inv, arg, rendered)`; else `session.pending_human = HumanMessage(content=rendered.text, additional_kwargs=tags)` with `tags = {"ziro_plugin_command": inv.name, "ziro_plugin_args": arg}` plus `tags[TURN_OVERRIDES_KEY] = turn_overrides(inv)` when that is not `None` (D87; Task 9b applies it).
  - `make_prompt_command(name, template, description, plugin_id) -> Command` unchanged signature: builds `PluginInvocable(name=name, kind="command", plugin_id=plugin_id, plugin_root=Path("."), body=template, frontmatter=SkillFrontmatter(description=description), description=description, argument_hint="", skill_dir=None)` and returns `make_invocable_command(...)`.
  - `CommandSuggestions._compute_plugin`: `label = f"{short} {cmd.argument_hint}".rstrip()`; row `(f"{label:<20} {cmd.help}", f"#{cmd.name} ")`.
- Consumes: Task 8.

- [x] **Step 1: Write the failing tests**

Rewrite the head of `tests/test_prompt_macros.py` (D95, decision 22). The import block becomes `from ziro_cli.commands.prompt_macros import _inline_files, make_prompt_command, register_plugin_prompt_commands` plus `from ziro.skills.frontmatter import substitute_arguments`, and the seven interpolation tests become (names kept, positional numbering now 0-based):

```python
def test_expand_arguments():
    assert substitute_arguments("Hello $ARGUMENTS!", "world", names=()) == "Hello world!"


def test_expand_positional():
    assert substitute_arguments("$0 loves $1", "alice bob", names=()) == "alice loves bob"


def test_expand_missing_positional_is_empty():
    assert substitute_arguments("[$0][$1]", "solo", names=()) == "[solo][]"


def test_expand_quoted_positional():
    assert substitute_arguments("$0 / $1", '"two words" tail', names=()) == "two words / tail"


def test_expand_at_file_inlines(tmp_path: Path, monkeypatch):
    from ziro.core import paths

    monkeypatch.setattr(paths, "PROJECT_ROOT", tmp_path)
    (tmp_path / "note.txt").write_text("FILE-BODY", encoding="utf-8")
    assert _inline_files("see @note.txt end") == "see FILE-BODY end"


def test_expand_at_file_missing_kept_literal(tmp_path: Path, monkeypatch):
    from ziro.core import paths

    monkeypatch.setattr(paths, "PROJECT_ROOT", tmp_path)
    assert _inline_files("x @nope.txt y") == "x @nope.txt y"


def test_expand_at_file_traversal_rejected(tmp_path: Path, monkeypatch):
    from ziro.core import paths

    monkeypatch.setattr(paths, "PROJECT_ROOT", tmp_path / "root")
    (tmp_path / "root").mkdir()
    (tmp_path / "secret.txt").write_text("SECRET", encoding="utf-8")
    out = _inline_files("leak @../secret.txt")
    assert "SECRET" not in out
    assert "@../secret.txt" in out
```

Then append (decision 22: one 0-based standard; decision 32: the override tag):

```python
def test_plugin_macro_is_zero_based_and_expand_template_is_gone(monkeypatch):
    import ziro_cli.commands.prompt_macros as pm
    from ziro.plugins import discovery

    monkeypatch.setattr(discovery, "effective_active_ids", lambda tid, gate=None: {"mp/mp"})
    cmd = make_prompt_command("mp:pair", "$0 loves $1", "pair", "mp/mp")
    session = SimpleNamespace(pending_human=None, pending_macro=None, thread_id="t1")
    cmd.handler(session, "alice bob", console=None)  # type: ignore[arg-type]
    assert session.pending_human.content == "alice loves bob"
    assert not hasattr(pm, "expand_template")


def test_inline_skill_tags_turn_overrides(tmp_path, monkeypatch):
    from ziro.graph.state import TURN_OVERRIDES_KEY
    from ziro.plugins import discovery
    from ziro.plugins.frontmatter import SkillFrontmatter
    from ziro.plugins.invocables import PluginInvocable
    from ziro_cli.commands.prompt_macros import make_invocable_command

    monkeypatch.setattr(discovery, "effective_active_ids", lambda tid, gate=None: {"local/mp"})
    inv = PluginInvocable(name="mp:deep", kind="skill", plugin_id="local/mp", plugin_root=tmp_path, body="go",
                          frontmatter=SkillFrontmatter(model="opus", effort="high"), description="",
                          argument_hint="", skill_dir=None)
    session = SimpleNamespace(pending_human=None, pending_macro=None, thread_id="t1")
    make_invocable_command(inv).handler(session, "", console=None)  # type: ignore[arg-type]
    assert session.pending_human.additional_kwargs[TURN_OVERRIDES_KEY] == {"model": "${PLANNING_MODEL}", "effort": "high"}


def test_unconsumed_arguments_appended_to_macro(monkeypatch):
    from ziro.plugins import discovery

    monkeypatch.setattr(discovery, "effective_active_ids", lambda tid, gate=None: {"mp/mp"})
    cmd = make_prompt_command("mp:go", "DO IT", "go", "mp/mp")
    session = SimpleNamespace(pending_human=None, pending_macro=None, thread_id="t1")
    cmd.handler(session, "quickly", console=None)  # type: ignore[arg-type]
    assert session.pending_human.content == "DO IT\n\nARGUMENTS: quickly"


def test_fork_and_trusted_blocks_queue_a_pending_macro(tmp_path, monkeypatch):
    from ziro.core import trust
    from ziro.plugins import discovery
    from ziro.plugins.frontmatter import SkillFrontmatter
    from ziro.plugins.invocables import PluginInvocable
    from ziro_cli.commands.prompt_macros import make_invocable_command

    monkeypatch.setattr(discovery, "effective_active_ids", lambda tid, gate=None: {"local/mp"})
    monkeypatch.setattr(trust, "plugin_dangerous_allowed", lambda pid, d, headless=False: True)
    base = dict(plugin_id="local/mp", plugin_root=tmp_path, description="d", argument_hint="", skill_dir=None, kind="skill")
    fork = PluginInvocable(name="mp:f", body="look $ARGUMENTS", frontmatter=SkillFrontmatter(context="fork"), **base)
    sh = PluginInvocable(name="mp:s", body="!`date`", frontmatter=SkillFrontmatter(), **base)
    for inv in (fork, sh):
        session = SimpleNamespace(pending_human=None, pending_macro=None, thread_id="t1")
        make_invocable_command(inv).handler(session, "it", console=None)  # type: ignore[arg-type]
        assert session.pending_human is None and session.pending_macro.invocable is inv
    assert session.pending_macro.rendered.commands == ("date",)
```

```python
# tests/test_plugin_hash_palette.py
from pathlib import Path


async def test_plugin_skill_listed_under_hash_with_hint_and_gated(tmp_path: Path, monkeypatch):
    from ziro.plugins import discovery
    from ziro_cli.commands.prompt_macros import register_plugin_prompt_commands
    from ziro_cli.commands.registry import CommandRegistry
    from ziro_cli.tui.widgets import CommandSuggestions

    d = tmp_path / "plugins" / "mp"
    (d / ".claude-plugin").mkdir(parents=True)
    (d / ".claude-plugin" / "plugin.json").write_text('{"name": "mp"}', encoding="utf-8")
    (d / "skills" / "review").mkdir(parents=True)
    (d / "skills" / "review" / "SKILL.md").write_text(
        "---\nname: review\ndescription: Review code\nargument-hint: <path>\n---\nReview $ARGUMENTS\n", encoding="utf-8")
    monkeypatch.setattr(discovery, "_REGISTRY", None)
    monkeypatch.setattr(discovery, "get_registry", lambda: discovery.reload_registry(
        native_roots=[tmp_path / "plugins"], claude_code_dir=tmp_path / "no-cc", enabled_state={}))
    reg = CommandRegistry()
    assert register_plugin_prompt_commands(reg) == 1
    cmd = reg.get("mp:review")
    assert cmd is not None and cmd.source == "plugin" and cmd.argument_hint == "<path>"
    assert reg.core_commands() == [] or all(c.name != "mp:review" for c in reg.core_commands())
    sug = CommandSuggestions()
    sug.set_commands(reg.all())
    assert sug._compute("#mp")[0][0].startswith("review <path>")
    monkeypatch.setattr(discovery, "effective_active_ids", lambda tid, gate=None: set())
    from types import SimpleNamespace

    printed: list[str] = []
    s = SimpleNamespace(pending_human=None, pending_macro=None, thread_id="t1")
    cmd.handler(s, "x", SimpleNamespace(print=lambda *a, **k: printed.append(str(a[0]))))  # type: ignore[arg-type]
    assert s.pending_human is None and printed
```

- [x] **Step 2: Run** `uv run pytest tests/test_prompt_macros.py tests/test_plugin_hash_palette.py -q -p no:cacheprovider`. Expected: FAIL (`ImportError: cannot import name 'make_invocable_command'`; the plugin macro renders `$0` literally and `expand_template` still exists; `ImportError: cannot import name 'TURN_OVERRIDES_KEY'`; the skill is not registered). The seven rewritten interpolation tests already pass (they no longer touch `expand_template`).
- [x] **Step 3: Implement** the interfaces above; `grep -rn "expand_template" packages` must print nothing afterwards (the only test mention is the absence check). Keep `register_plugin_prompt_commands`'s existing clash rule (`registry.get(name) is not None` -> skip) and its blanket `except Exception: return 0` around discovery.
- [x] **Step 4: Run** `uv run pytest tests/test_prompt_macros.py tests/test_plugin_hash_palette.py tests/test_plugin_macro_gate.py tests/test_plugins_discovery.py tests/test_plugin_config_seams.py -q -p no:cacheprovider` and `uv run pytest tests/test_tui.py -q -p no:cacheprovider -k "plugin or palette or hash or macro"`. Expected: PASS.
- [x] **Step 5: Commit** `feat(cli): plugin skills and commands under #, argument hints, one 0-based argument standard (D95)` (trailer).

### Task 9b: `#` runs apply `model`, `effort` and `disallowed-tools` to the turn (D87)

**Files:**
- Modify: `packages/ziro-core/src/ziro/runtime/runner.py` (`TurnRunner._turn_overrides` async context manager; `run_turn` wraps its interrupt loop in `async with self._turn_overrides(human.additional_kwargs.get(TURN_OVERRIDES_KEY))`), `packages/ziro-cli/src/ziro_cli/commands/session.py` (`ChatSession.turn_overrides` async context manager), `packages/ziro-cli/src/ziro_cli/main.py` (`_process`: the `while True` invoke loop runs inside `async with session.turn_overrides(getattr(human, "additional_kwargs", {}).get(TURN_OVERRIDES_KEY))`), `packages/ziro-core/src/ziro/graph/nodes.py` (`make_agent_node.agent_node` and `make_dynamic_tool_node.dynamic_tool_node`: `turn_exclude_tools`, decision 32)
- Test: `tests/test_turn_overrides.py`

**Interfaces:**
- Produces (decision 32):
  - `TurnRunner._turn_overrides(self, overrides: Mapping[str, object] | None) -> AsyncContextManager[None]` (`contextlib.asynccontextmanager`): `None` or `{}` yields without touching anything. Else saves `(self.model_override, self.provider_override, self.reasoning_effort)`; `model` set: `self.provider_override = self.active_provider`, `self.model_override = resolve_model_token(str(model), self.active_provider) or self.model_override`; `effort` set: `self.reasoning_effort = str(effort)`; when either is set `self._rebuild_graph()`; then `self._config["configurable"]["turn_exclude_tools"] = list(exclude_tools or [])` when set; `finally`: restore the three fields, `self._rebuild_graph()` when it rebuilt, then `self._config["configurable"].pop("turn_exclude_tools", None)`. `_persist_thread_llm` is never called (a `#` run never pins the thread's model).
  - `ChatSession.turn_overrides(self, overrides: Mapping[str, object] | None) -> AsyncContextManager[None]`: same rule on the REPL fields. Saves `(self.llm, self.active_model, self.reasoning_effort)`; `effort` set: `self.reasoning_effort = str(effort)`; target model `resolve_model_token(str(model), self.active_provider)` when `model` is set, else `self.active_model`; when either is set `self._build_override_llm(target, self.active_provider)`, `self.active_model = target`, `self._bind_graph()`; then `self.config["configurable"]["turn_exclude_tools"]` when set; `finally`: restore the three fields, `self._bind_graph()` when it rebuilt, then pop `turn_exclude_tools`. `set_thread_llm` is never called.
  - `agent_node`: `excluded = set(registry.expand(list(cfg.get("turn_exclude_tools") or [])))`; when non-empty, `tools = [t for t in tools if (registry.resolve_qualified_name(t.name) or t.name) not in excluded]` before the budget check.
  - `dynamic_tool_node`: after `qname` is resolved and before the F06 gate, a call whose `qname` is in the same `excluded` set gets `ToolMessage("Tool '<name>' is disallowed for this turn by the skill that started it.", tool_call_id=call_id, status="error")` and `continue`.
- Consumes: Task 8 `turn_overrides`, Task 9 `TURN_OVERRIDES_KEY`; `ziro.llm.model_tiers.resolve_model_token`.

- [x] **Step 1: Write the failing tests**

```python
# tests/test_turn_overrides.py
"""D87: a # skill run applies its model, effort and disallowed-tools to that whole turn, then restores."""
import pytest
from langchain_core.messages import AIMessage, HumanMessage
from langchain_core.tools import tool


def _runner():
    from ziro.runtime.runner import TurnRunner

    r = object.__new__(TurnRunner)
    r.model_override, r.provider_override, r.reasoning_effort = None, None, "low"
    r.active_provider = "openrouter"
    r._config = {"configurable": {"thread_id": "t"}}
    seen: list = []

    def rebuild():
        seen.append((r.model_override, r.provider_override, r.reasoning_effort))
        r._config = {"configurable": {"thread_id": "t"}}

    r._rebuild_graph = rebuild
    return r, seen


async def test_turn_overrides_apply_and_restore(monkeypatch):
    monkeypatch.setenv("OPENROUTER_FAST_EXECUTION_MODEL", "acme/fast")
    r, seen = _runner()
    async with r._turn_overrides({"model": "${FAST_EXECUTION_MODEL}", "effort": "max",
                                  "exclude_tools": ["shell:run_shell"]}):
        assert r._config["configurable"]["turn_exclude_tools"] == ["shell:run_shell"]
    assert seen == [("acme/fast", "openrouter", "max"), (None, None, "low")]
    assert "turn_exclude_tools" not in r._config["configurable"]


async def test_turn_overrides_restore_on_error():
    r, seen = _runner()
    with pytest.raises(RuntimeError):
        async with r._turn_overrides({"effort": "high"}):
            raise RuntimeError("turn failed")
    assert seen[-1] == (None, None, "low") and r.reasoning_effort == "low"


async def test_no_overrides_touch_nothing():
    r, seen = _runner()
    async with r._turn_overrides(None):
        pass
    async with r._turn_overrides({"exclude_tools": ["fs:grep"]}):
        assert r._config["configurable"]["turn_exclude_tools"] == ["fs:grep"]
    assert seen == [] and "turn_exclude_tools" not in r._config["configurable"]


async def test_repl_session_turn_overrides_restore():
    from ziro_cli.commands.session import ChatSession

    s = object.__new__(ChatSession)
    s.llm, s.active_model, s.active_provider, s.reasoning_effort = "LLM0", "m0", "openrouter", None
    s.config = {"configurable": {"thread_id": "t"}}
    built: list = []

    def build(model, provider):
        built.append((model, provider, s.reasoning_effort))
        s.llm = "LLM1"

    s._build_override_llm = build
    s._bind_graph = lambda: built.append("bind")
    async with s.turn_overrides({"effort": "xhigh", "exclude_tools": ["fs:grep"]}):
        assert s.config["configurable"]["turn_exclude_tools"] == ["fs:grep"] and s.llm == "LLM1"
    assert (s.llm, s.active_model, s.reasoning_effort) == ("LLM0", "m0", None)
    assert built == [("m0", "openrouter", "xhigh"), "bind", "bind"]
    assert "turn_exclude_tools" not in s.config["configurable"]


def _shell_registry():
    from ziro.tools.registry import ToolRegistry

    @tool
    def run_shell(command: str) -> str:
        """Run."""
        return command

    @tool
    def read_file(path: str) -> str:
        """Read."""
        return path

    reg = ToolRegistry()
    reg.register(run_shell, "shell")
    reg.register(read_file, "fs")
    return reg, [run_shell, read_file]


def test_agent_node_unbinds_excluded_tools(monkeypatch):
    from unittest.mock import MagicMock

    from langgraph.store.memory import InMemoryStore

    from ziro.graph.nodes import make_agent_node
    from ziro.profiles.spec_profile import SpecProfile
    from ziro.spec import AgentSpec

    monkeypatch.setattr("ziro.io.media_filter.input_modalities", lambda m, p, t=None: None)
    reg, core = _shell_registry()
    llm = MagicMock()
    llm.bind_tools.return_value = llm
    llm.invoke.return_value = AIMessage(content="ok")
    node = make_agent_node(llm, reg, core, [], InMemoryStore(),
                           profile=SpecProfile(AgentSpec(name="t", system_prompt="s")), model="m", provider="openai")
    node({"messages": [HumanMessage("hi")], "turn_notices": []},
         {"configurable": {"thread_id": "t", "turn_exclude_tools": ["shell:*"]}})
    assert [t.name for t in llm.bind_tools.call_args[0][0]] == ["read_file"]


async def test_tool_node_refuses_excluded_call():
    from ziro.graph.nodes import make_dynamic_tool_node

    reg, core = _shell_registry()
    node = make_dynamic_tool_node(core, [], reg)
    call = AIMessage(content="", tool_calls=[{"name": "run_shell", "args": {"command": "ls"}, "id": "c1"}])
    out = await node({"messages": [HumanMessage("x"), call], "active_tools": []},
                     {"configurable": {"thread_id": "t", "turn_exclude_tools": ["shell:run_shell"]}})
    msg = out["messages"][0]
    assert msg.status == "error" and "disallowed for this turn" in msg.content
```

- [x] **Step 2: Run** `uv run pytest tests/test_turn_overrides.py -q -p no:cacheprovider`. Expected: FAIL, `AttributeError: 'TurnRunner' object has no attribute '_turn_overrides'`, `AttributeError: 'ChatSession' object has no attribute 'turn_overrides'`, and the two node tests fail on their assertions (the excluded tool is still bound and runs).
- [x] **Step 3: Implement** the interfaces above (`tests/test_session_coupling.py` must still pass).
- [x] **Step 4: Run** `uv run pytest tests/test_turn_overrides.py tests/test_runner.py tests/test_session_coupling.py tests/test_provider_model_coupling.py tests/test_nodes.py tests/test_prompt_macros.py -q -p no:cacheprovider`. Expected: PASS. `uv run mypy .`: `Success`.
- [x] **Step 5: Commit** `feat(runtime): # skill runs apply model, effort and disallowed-tools to the turn they start (D87)` (trailer).

### Task 10: `ziro/plugins/shell_blocks.py` and the `plugin command` chip

**Files:**
- Create: `packages/ziro-core/src/ziro/plugins/shell_blocks.py`
- Modify: `packages/ziro-cli/src/ziro_cli/tui/modals.py` (`ApprovalModal.compose`: when `isinstance(self.req.payload, dict)` and `self.req.payload.get("chip")`, yield `Static(markup_escape(str(chip).upper()), id="chip", classes="approval-chip")` right after the title), `packages/ziro-cli/src/ziro_cli/tui/styles.tcss` (`.approval-chip` with the `.question-chip` rules)
- Test: `tests/test_plugin_shell_blocks.py`, `tests/test_tui.py` (one modal test)

**Interfaces:**
- Produces:
  - `class MacroAborted(Exception)` with `message: str` (also `str(exc)`).
  - `ApproveFn = Callable[[InterruptRequest], Awaitable[InterruptResponse]]`; `SubmitFn = Callable[[Coroutine[object, object, str]], Awaitable[str]]`.
  - `class MacroSession(Protocol)`: read-only properties `profile -> ProfileLike`, `modes_config -> ModesConfig | None`, `tool_registry -> ToolRegistry | None`, `config -> RunnableConfig`, `store -> BaseStore | None`.
  - `async def block_verdict(session: MacroSession, command: str) -> PermissionDecision` (decision 24; git classification via `asyncio.to_thread`; any exception while loading grants -> no grants).
  - `def shell_request(plugin_id: str, command: str) -> InterruptRequest` (`kind=InterruptKind.TOOL_PERMISSION`, `reason=f"plugin command {plugin_id}: approve shell step"`, payload per decision 24, `options=["allow", "deny"]`, `default_action="deny"`).
  - `async def run_block(session: MacroSession, command: str) -> str`: missing tool -> `MacroAborted("shell is not enabled for this agent, so this plugin command cannot run its shell step")`; parse `exit_code=N` and the `stdout:`/`output:` section; non-zero -> `MacroAborted(f"shell step failed (exit {N})")`; no `exit_code=` first line -> `MacroAborted(f"shell step did not run: {first line}")`.
  - `async def run_shell_blocks(commands: Sequence[str], *, plugin_id: str, session: MacroSession, approve: ApproveFn, submit: SubmitFn) -> list[str]`: per block `block_verdict` (module-level lookup so tests can patch), `deny` -> `MacroAborted(f"shell step {i} is not permitted by policy ({reason})")`, `ask` -> `approve(shell_request(...))`, any answer but `allow` -> `MacroAborted(f"shell step {i} was not approved")`, then `await submit(run_block(session, command))`. `i` is 1-based.
- Consumes: `ziro.permissions.mode.apply_mode`/`resolve_spec`, `ziro.permissions.git.classify_git`/`script_reader`/`branch_checker`, `ziro.permissions.store.load_durable_grants`, `ziro.permissions.gate.redact_args`, `ziro.subagents.ceiling.DEFAULT_MUTATING_GLOBS`, `ziro.graph.interrupts` types (all imported inside functions except types under `TYPE_CHECKING`).

- [x] **Step 1: Write the failing tests**

```python
# tests/test_plugin_shell_blocks.py
from types import SimpleNamespace

import pytest
from langchain_core.tools import tool

from ziro.graph.interrupts import InterruptResponse
from ziro.permissions.models import PermissionPolicy
from ziro.plugins import shell_blocks as sb
from ziro.tools.registry import ToolRegistry


def _session(policy: PermissionPolicy, result: str = "exit_code=0\nstdout:\nhello @x\n"):
    reg = ToolRegistry()
    ran: list[str] = []

    @tool
    async def run_shell(command: str) -> str:
        """Run."""
        ran.append(command)
        return result

    reg.register(run_shell, "shell")
    prof = SimpleNamespace(load_permissions=lambda: policy)
    s = SimpleNamespace(profile=prof, modes_config=None, tool_registry=reg, store=None,
                        config={"configurable": {"thread_id": "t", "user_id": "u", "agent_id": "a", "workspace": "."}})
    return s, ran


async def _inline(coro):
    return await coro


async def test_allow_runs_without_prompt():
    s, ran = _session(PermissionPolicy(allow=["shell:run_shell"]))
    asked: list = []

    async def approve(req):
        asked.append(req)
        return InterruptResponse(action="allow", source="human")

    assert await sb.run_shell_blocks(["echo hi"], plugin_id="local/mp", session=s, approve=approve, submit=_inline) == ["hello @x"]
    assert ran == ["echo hi"] and asked == []


async def test_ask_shows_chip_and_deny_aborts():
    s, ran = _session(PermissionPolicy(allow=["shell:run_shell"], ask=["shell:*"]))
    seen: list = []

    async def approve(req):
        seen.append(req)
        return InterruptResponse(action="deny", source="human")

    with pytest.raises(sb.MacroAborted, match="was not approved"):
        await sb.run_shell_blocks(["echo hi"], plugin_id="local/mp", session=s, approve=approve, submit=_inline)
    assert ran == [] and seen[0].payload["chip"] == "plugin command" and seen[0].options == ["allow", "deny"]


async def test_deny_aborts_without_running():
    s, ran = _session(PermissionPolicy())  # shell:* dangerous default deny

    async def approve(req):
        raise AssertionError("must not ask")

    with pytest.raises(sb.MacroAborted, match="not permitted by policy"):
        await sb.run_shell_blocks(["echo hi"], plugin_id="local/mp", session=s, approve=approve, submit=_inline)
    assert ran == []


async def test_destructive_git_always_asks():
    s, _ = _session(PermissionPolicy(allow=["shell:run_shell"]))
    d = await sb.block_verdict(s, "git reset --hard HEAD~1")
    assert d.action == "ask"


@pytest.mark.parametrize("result,msg", [
    ("exit_code=2\nstderr:\nboom", "shell step failed (exit 2)"),
    ("[timeout: command exceeded 5s and was killed]", "shell step did not run"),
])
async def test_failures_abort(result, msg):
    s, _ = _session(PermissionPolicy(allow=["shell:run_shell"]), result=result)

    async def approve(req):
        return InterruptResponse(action="allow", source="human")

    with pytest.raises(sb.MacroAborted, match=msg.replace("(", r"\(").replace(")", r"\)")):
        await sb.run_shell_blocks(["x"], plugin_id="p", session=s, approve=approve, submit=_inline)


async def test_no_shell_tool_aborts():
    s, _ = _session(PermissionPolicy(allow=["shell:run_shell"]))
    s.tool_registry = ToolRegistry()
    with pytest.raises(sb.MacroAborted, match="shell is not enabled"):
        await sb.run_block(s, "echo")
```

In `tests/test_tui.py`, next to `test_approval_modal_button_dismisses_with_response`, add `test_approval_modal_shows_plugin_command_chip`: push `ApprovalModal(InterruptRequest(kind=InterruptKind.TOOL_PERMISSION, reason="r", payload={"tool": "shell:run_shell", "chip": "plugin command", "plugin_id": "local/mp"}, options=["allow", "deny"], default_action="deny"))` the same way, then assert `"PLUGIN COMMAND" in str(app.screen.query_one("#chip").render())`; a second request without `chip` has no `#chip` (`len(app.screen.query("#chip")) == 0`).

- [x] **Step 2: Run** `uv run pytest tests/test_plugin_shell_blocks.py -q -p no:cacheprovider` and `uv run pytest tests/test_tui.py -q -p no:cacheprovider -k chip`. Expected: FAIL, `ModuleNotFoundError` and no `#chip`.
- [x] **Step 3: Implement** the interfaces above.
- [x] **Step 4: Run** both commands plus `uv run pytest tests/test_tui_snapshots.py -q -p no:cacheprovider -k approval_modal` (Linux; must pass unchanged). Expected: PASS. `uv run mypy .`: `Success`.
- [x] **Step 5: Commit** `feat(plugins): trusted shell blocks through shell:run_shell with a plugin command approval chip` (trailer).

### Task 11: `ziro/subagents/fork.py` (`context: fork`)

**Files:**
- Create: `packages/ziro-core/src/ziro/subagents/fork.py`
- Test: `tests/test_plugin_skill_fork.py`

**Interfaces:**
- Produces:
  - `FORK_AGENT_ID = "fork"`.
  - `@dataclass(frozen=True) class ForkOutcome: handle: str | None; result: SubagentRunResult | None; agent_id: str`.
  - `class _ForkLibrary(SubagentLibrary)`: `__init__(self, base: SubagentLibrary, extra: Mapping[str, ProfileLike])` calls `super().__init__(base.sources, base.specs, max_entries=base.max_entries)`; `profile(agent_id)` returns `extra[agent_id]` else `base.profile(agent_id)`; `catalog(include_disabled=True)` = `base.catalog(include_disabled)` plus `AgentMeta(id, p.name, p.description, True, "fork", "host", None)` for each extra.
  - `async def run_skill_fork(inv: PluginInvocable, task: str, *, spawn_ctx: SpawnContext | None, config: RunnableConfig, parent_profile: ProfileLike, state: Mapping[str, object]) -> ForkOutcome` (decision 26): `spawn_ctx is None` -> `MacroAborted("subagents are not available in this session")`; policy from `getattr(parent_profile, "load_subagent_policy", None)` else `SpawnPolicy()`; child per decision 26; `ctx = dataclasses.replace(spawn_ctx, subagents=_ForkLibrary(base_library, extra))` with `base_library = spawn_ctx.subagents or default_subagent_library()`; `state` copied with `subagent_runs` defaulting to `[]`; `background = inv.frontmatter.background` and `interactive = bool(config["configurable"].get("interactive"))`; detached -> `start_background_subagent(child_id, task, state=..., config=config, spawn_ctx=ctx, policy=policy, on_done=ctx.on_subagent_done, detached=True)`; else `await run_subagent(...)`.
  - `def render_fork_result(name: str, outcome: ForkOutcome) -> str`: `f"Result of #{name}:\n" + ziro.subagents.tool._render(outcome.result)`.
- Consumes: Tasks 5, 6, 8, 10 (`MacroAborted`).

- [ ] **Step 1: Write the failing tests**

```python
# tests/test_plugin_skill_fork.py
from pathlib import Path

import pytest
from langgraph.store.memory import InMemoryStore

from ziro.plugins.frontmatter import SkillFrontmatter
from ziro.plugins.invocables import PluginInvocable
from ziro.subagents.fork import FORK_AGENT_ID, run_skill_fork
from ziro.subagents.models import SpawnPolicy
from ziro.subagents.orchestrator import SpawnContext
from ziro.tools.registry import ToolRegistry


class _Parent:
    agent_id = "default"

    def __init__(self, policy: SpawnPolicy):
        self._p = policy

    def load_subagent_policy(self):
        return self._p

    def load_agent_config(self):
        from ziro.core.agent_models import PersonaConfig

        return PersonaConfig(system_prompt="PARENT PERSONA")


def _inv(tmp_path: Path, **fm) -> PluginInvocable:
    return PluginInvocable(name="mp:docs", kind="skill", plugin_id="local/mp", plugin_root=tmp_path,
                           body="b", frontmatter=SkillFrontmatter(context="fork", **fm),
                           description="", argument_hint="", skill_dir=None)


@pytest.fixture
def captured(monkeypatch, tmp_path):
    from ziro.subagents import orchestrator
    import ziro.state.threads_index as ti

    monkeypatch.setattr(ti, "index_path", lambda: tmp_path / "threads.json")
    seen: dict = {"ids": [], "profiles": []}

    class G:
        async def ainvoke(self, state, config):
            from langchain_core.messages import AIMessage

            return {"messages": [state["messages"][0], AIMessage(content="DONE")]}

    def fake(agent_id, parent_rights, *, subagents=None, **k):
        seen["ids"].append(agent_id)
        seen["profiles"].append(subagents.profile(agent_id))
        return G()

    monkeypatch.setattr(orchestrator, "get_child_graph", fake)
    return seen


def _ctx():
    return SpawnContext(llm=object(), store=InMemoryStore(), checkpointer=None, registry=ToolRegistry())


CFG = {"configurable": {"thread_id": "p", "user_id": "u", "agent_id": "default"}}


async def test_generic_fork_blocks_on_repl_and_inherits(captured, tmp_path):
    out = await run_skill_fork(_inv(tmp_path, model="haiku", disallowed_tools=("Bash",)), "TASK",
                               spawn_ctx=_ctx(), config=CFG,
                               parent_profile=_Parent(SpawnPolicy(allowed_children=["scout"])), state={})
    assert out.handle is None and out.result.status == "completed" and "DONE" in out.result.summary
    prof = captured["profiles"][0]
    assert captured["ids"] == [FORK_AGENT_ID]
    assert (prof.plugin_owner, prof.plugin_tools, prof.disallowed_tools) == ("local/mp", None, ("shell:run_shell",))
    assert prof.model == "${FAST_EXECUTION_MODEL}"
    assert prof.load_agent_config().system_prompt == "PARENT PERSONA"


async def test_denylisted_fork_is_refused(captured, tmp_path):
    out = await run_skill_fork(_inv(tmp_path), "T", spawn_ctx=_ctx(), config=CFG,
                               parent_profile=_Parent(SpawnPolicy(denylist=["fork"])), state={})
    assert out.result.status == "denied" and captured["ids"] == []


async def test_background_fork_detaches_when_interactive(captured, tmp_path):
    from ziro.subagents.orchestrator import get_background_subagent

    cfg = {"configurable": {**CFG["configurable"], "interactive": True}}
    out = await run_skill_fork(_inv(tmp_path), "T", spawn_ctx=_ctx(), config=cfg,
                               parent_profile=_Parent(SpawnPolicy()), state={})
    assert out.handle is not None and out.result is None
    await get_background_subagent("p", out.handle).wait()


async def test_background_false_blocks_even_interactive(captured, tmp_path):
    cfg = {"configurable": {**CFG["configurable"], "interactive": True}}
    out = await run_skill_fork(_inv(tmp_path, background=False), "T", spawn_ctx=_ctx(), config=cfg,
                               parent_profile=_Parent(SpawnPolicy()), state={})
    assert out.handle is None and out.result.status == "completed"


async def test_named_agent_gets_overrides(captured, tmp_path, monkeypatch):
    from ziro.sources import MappingSource, SubagentLibrary

    lib = SubagentLibrary([MappingSource({"agents/scout.agent.md": "---\nname: scout\ntools: [fs:read_file]\n---\nS\n"})])
    ctx = _ctx()
    ctx.subagents = lib
    await run_skill_fork(_inv(tmp_path, agent="scout", effort="max"), "T", spawn_ctx=ctx, config=CFG,
                         parent_profile=_Parent(SpawnPolicy()), state={})
    prof = captured["profiles"][0]
    assert captured["ids"] == ["scout"] and prof.reasoning_effort == "max" and prof.plugin_owner is None  # D88


async def test_missing_spawn_context_aborts(tmp_path):
    from ziro.plugins.shell_blocks import MacroAborted

    with pytest.raises(MacroAborted):
        await run_skill_fork(_inv(tmp_path), "T", spawn_ctx=None, config=CFG,
                             parent_profile=_Parent(SpawnPolicy()), state={})
```

- [ ] **Step 2: Run** `uv run pytest tests/test_plugin_skill_fork.py -q -p no:cacheprovider`. Expected: FAIL, `ModuleNotFoundError: No module named 'ziro.subagents.fork'`.
- [ ] **Step 3: Implement** the interfaces above. The extended allowlist is `policy.model_copy(update={"allowed_children": [*policy.allowed_children, FORK_AGENT_ID]})` only when the generic child is used and `allowed_children` is non-empty.
- [ ] **Step 4: Run** `uv run pytest tests/test_plugin_skill_fork.py tests/test_subagents.py tests/test_background_subagents.py -q -p no:cacheprovider`. Expected: PASS. `uv run mypy .`: `Success`.
- [ ] **Step 5: Commit** `feat(subagents): run context: fork plugin skills through the spawn path` (trailer).

### Task 12: Front-end wiring (TUI and REPL)

**Files:**
- Create: `packages/ziro-cli/src/ziro_cli/commands/macro_runner.py`
- Modify: `packages/ziro-cli/src/ziro_cli/tui/app.py` (`ZiroTUI._run_registry_command`: after the `pending_human` block, consume `getattr(self.runner, "pending_macro", None)`; new `async def _run_macro(self, macro, log)`), `packages/ziro-cli/src/ziro_cli/main.py` (`_process`: after `commands.dispatch` handled and before the `pending_human` check)
- Test: `tests/test_macro_runner.py`, `tests/test_tui.py` (two tests)

**Interfaces:**
- Produces:
  - `async def finish_pending_macro(session: object, macro: PendingMacro, *, approve: ApproveFn, submit: Callable[[Coroutine[object, object, T]], Awaitable[T]], notify: Callable[[str], None]) -> HumanMessage | None`: runs `run_shell_blocks` when `macro.rendered.commands` (on `MacroAborted` -> `notify(f"#{name} aborted: {exc.message}")`, return `None`); `text = fill_shell_outputs(...)` or `macro.rendered.text`; fork -> `outcome = await submit(_fork(session, macro, text))` where `_fork` reads `state = dict((await session.graph.aget_state(session.config)).values)` (any exception or no graph -> `{}`) then calls `run_skill_fork(..., spawn_ctx=getattr(session, "spawn_ctx", None), config=session.config, parent_profile=session.profile, state=state)`; a handle -> `notify(f"#{name} started in the background as {handle}; its result arrives as a subagent notice")`, return `None`; a result -> `HumanMessage(content=render_fork_result(name, outcome), additional_kwargs=tags)`; inline -> `HumanMessage(content=text, additional_kwargs=tags)`. `tags = {"ziro_plugin_command": name, "ziro_plugin_args": macro.args}`; on the inline branch only, `tags[TURN_OVERRIDES_KEY] = turn_overrides(macro.invocable)` when not `None` (D87; a fork's `model`/`effort`/`disallowed-tools` already apply to the child). A `MacroAborted` from the fork is notified like a block abort.
  - TUI: in `_run_registry_command`, `macro = getattr(self.runner, "pending_macro", None)`; when set: `self.runner.pending_macro = None`, `log.write` the `plugin_command_label(cmd.name, arg)` chip line (same markup as the `pending_human` path), `self.run_worker(self._run_macro(macro, log), exclusive=True)`. `_run_macro`: `human = await finish_pending_macro(self.runner, macro, approve=self._approve, submit=self._submit, notify=lambda s: log.write(f"[yellow]{markup_escape(s)}[/yellow]"))`; when `human` is not `None`, `await self._drive(human)`.
  - REPL `_process`: `macro = getattr(session, "pending_macro", None)`; when set: `session.pending_macro = None`, `human = await finish_pending_macro(session, macro, approve=lambda req: asyncio.to_thread(render_interactive, req, console), submit=_inline, notify=lambda s: console.print(f"[yellow]{rich.markup.escape(s)}[/yellow]"))` (`_inline` is a local `async def _inline(c): return await c`); `None` -> `return False`; else continue with `human` exactly like the `pending_human` path.
- Consumes: Tasks 8 (`turn_overrides`), 9, 9b, 10, 11.

- [ ] **Step 1: Write the failing tests**

```python
# tests/test_macro_runner.py
from pathlib import Path
from types import SimpleNamespace

from ziro.graph.interrupts import InterruptResponse
from ziro.plugins.frontmatter import SkillFrontmatter
from ziro.plugins.invocables import PendingMacro, PluginInvocable, RenderedInvocable, shell_marker
from ziro_cli.commands.macro_runner import finish_pending_macro


def _macro(fm=None, rendered=None):
    inv = PluginInvocable(name="mp:x", kind="skill", plugin_id="local/mp", plugin_root=Path("."),
                          body="", frontmatter=fm or SkillFrontmatter(), description="", argument_hint="", skill_dir=None)
    return PendingMacro(inv, "a", rendered or RenderedInvocable(text=f"out {shell_marker(0)}", commands=("date",)))


async def _inline(c):
    return await c


async def test_blocks_filled_into_turn(monkeypatch):
    from ziro.plugins import shell_blocks

    async def fake(commands, **k):
        return ["@now"]

    monkeypatch.setattr(shell_blocks, "run_shell_blocks", fake)
    notes: list[str] = []
    human = await finish_pending_macro(SimpleNamespace(), _macro(), approve=None, submit=_inline, notify=notes.append)
    assert human.content == r"out \@now" and human.additional_kwargs["ziro_plugin_command"] == "mp:x" and notes == []
    human = await finish_pending_macro(SimpleNamespace(), _macro(SkillFrontmatter(effort="max")), approve=None,
                                       submit=_inline, notify=notes.append)
    assert human.additional_kwargs["ziro_turn_overrides"] == {"effort": "max"}  # D87


async def test_aborted_block_starts_no_turn(monkeypatch):
    from ziro.plugins import shell_blocks

    async def fake(commands, **k):
        raise shell_blocks.MacroAborted("shell step 1 was not approved")

    monkeypatch.setattr(shell_blocks, "run_shell_blocks", fake)
    notes: list[str] = []
    assert await finish_pending_macro(SimpleNamespace(), _macro(), approve=None, submit=_inline, notify=notes.append) is None
    assert notes == ["#mp:x aborted: shell step 1 was not approved"]


async def test_fork_result_becomes_turn(monkeypatch):
    from ziro.subagents import fork
    from ziro.subagents.models import SubagentRunResult

    async def fake(inv, task, **k):
        return fork.ForkOutcome(handle=None, agent_id="fork",
                                result=SubagentRunResult(run_id="r", agent_id="fork", status="completed", summary="S"))

    monkeypatch.setattr(fork, "run_skill_fork", fake)
    session = SimpleNamespace(graph=None, config={"configurable": {}}, profile=object(), spawn_ctx=None)
    m = _macro(SkillFrontmatter(context="fork"), RenderedInvocable(text="T"))
    human = await finish_pending_macro(session, m, approve=None, submit=_inline, notify=lambda s: None)
    assert human.content.startswith("Result of #mp:x:\n") and "S" in human.content
```

In `tests/test_tui.py` add, beside `test_prompt_macro_command_expands_and_runs_turn`:
- `test_trusted_shell_block_approved_runs_turn_with_output`: register `make_invocable_command(PluginInvocable(..., body="X !`date`", ...))` with `trust.plugin_dangerous_allowed` monkeypatched to `True`, `discovery.effective_active_ids` to `{"local/mp"}`, `ziro.plugins.shell_blocks.block_verdict` to an async function returning `PermissionDecision(action="ask", reason="r")`, `ziro.plugins.shell_blocks.run_block` to an async function returning `"at @home"`. Type `#mp:x` + Enter, wait for the modal (`isinstance(app.screen, ApprovalModal)` within 10 pauses), press `#opt-allow`, `await app.workers.wait_for_complete()`. Assert `runner.runs[0].content == r"X at \@home"`.
- `test_trusted_shell_block_denied_starts_no_turn`: same, press `#opt-deny`; assert `runner.runs == []` and `"aborted" in` the joined transcript lines.

- [ ] **Step 2: Run** `uv run pytest tests/test_macro_runner.py -q -p no:cacheprovider` and `uv run pytest tests/test_tui.py -q -p no:cacheprovider -k shell_block`. Expected: FAIL, `ModuleNotFoundError: No module named 'ziro_cli.commands.macro_runner'`.
- [ ] **Step 3: Implement** the interfaces above. `finish_pending_macro` looks up `shell_blocks.run_shell_blocks` and `fork.run_skill_fork` through their modules at call time (the tests patch module attributes).
- [ ] **Step 4: Run** `uv run pytest tests/test_macro_runner.py tests/test_tui.py tests/test_repl_banner.py -q -p no:cacheprovider`. Expected: PASS.
- [ ] **Step 5: Commit** `feat(cli): run plugin shell steps and forked skills before the turn in TUI and REPL` (trailer).

### Task 13: `/plugins info` details, trusting discovered plugins, colour badge

**Files:**
- Modify: `packages/ziro-cli/src/ziro_cli/commands/builtins.py` (`_plugins_info`: after the consent manifest, `for line in component_detail_lines(plugin): console.print(f"[dim]{escape(line)}[/dim]")` with `from rich.markup import escape`; `/plugins` dispatcher (decision 10, D65): `trust <id>` and `untrust <id>` go to new `_plugins_trust(session, rest, console, trust_it: bool)`; `trust` with no argument or with `safe`/`safe-only`/`safeonly`, `confirm` and `yes` keep calling `_plugins_confirm`), `packages/ziro-cli/src/ziro_cli/cli/plugin.py` (`_info` prints the same lines; `trust`/`untrust` subparsers and `_trust(args, trust_it)`), `packages/ziro-cli/src/ziro_cli/tui/app.py` (`_handle_subagent_done` prefixes a colour dot; new module-level `_SUBAGENT_RICH_COLOR` and `def subagent_badge(color: str | None) -> str`)
- Test: `tests/test_plugin_info_trust.py`

**Interfaces:**
- Produces:
  - `_plugins_trust`: looks the id up in `discovery.get_registry().plugins()` (every origin: `claude-code`, `marketplace`, `inline`, `skills-dir`); unknown id -> `[yellow]No such plugin: <id>[/yellow]`; no dir -> `[yellow]Plugin <id> has no directory on disk.[/yellow]`; trust: print `render_consent_manifest(build_consent_manifest(plugin))`, `trust.record_plugin_trust(plugin.id, base)` (content-hash keyed), `[green]trusted[/green] <id>`, plus `[dim]ZIRO_STRICT_SECURITY is set: dangerous parts stay inert.[/dim]` when strict; untrust: `trust.revoke_plugin_trust(plugin.id)`, `[green]untrusted[/green] <id>`; both then queue `session.pending_coro = _plugin_hotload_coro(session, console)` when the session has a `pending_coro` attribute (so trusted MCP servers and hooks surface without a restart).
  - `ziro plugin trust <id>` / `ziro plugin untrust <id>`: same, plain `print`, exit 1 for an unknown id.
  - `subagent_badge(color)`: `""` for `None`/unknown, else `f"[{rich}]●[/{rich}] "` with decision 14's Rich names. `_handle_subagent_done` looks the colour up with `getattr(getattr(self.runner.profile, "subagent_library", None), "profile", None)` inside `try/except Exception` and writes `f"[dim]⤷ [/dim]{badge}[dim]{notice}[/dim]"` when a badge exists, else the current line unchanged.
- Consumes: Task 8 `component_detail_lines`.

- [ ] **Step 1: Write the failing tests**

```python
# tests/test_plugin_info_trust.py
from pathlib import Path
from types import SimpleNamespace


def _setup(tmp_path: Path, monkeypatch) -> Path:
    from ziro.plugins import discovery

    d = tmp_path / "plugins" / "mp"
    (d / ".claude-plugin").mkdir(parents=True)
    (d / ".claude-plugin" / "plugin.json").write_text('{"name": "mp"}', encoding="utf-8")
    (d / "commands").mkdir()
    (d / "commands" / "ship.md").write_text("---\nallowed-tools: Bash(git push:*), Read\nmodel: opus\n---\nShip\n", encoding="utf-8")
    (d / "agents").mkdir()
    (d / "agents" / "rev.md").write_text("---\nname: rev\ntools: Read\n---\nR\n", encoding="utf-8")
    (d / "agents" / "ops.md").write_text("---\nname: ops\ntools: Read, Bash\n---\nO\n", encoding="utf-8")
    (d / "skills" / "deep").mkdir(parents=True)
    (d / "skills" / "deep" / "SKILL.md").write_text("---\nname: deep\ncontext: fork\n---\nD\n", encoding="utf-8")
    monkeypatch.setattr(discovery, "_REGISTRY", None)
    discovery.reload_registry(native_roots=[tmp_path / "plugins"], claude_code_dir=tmp_path / "no-cc", enabled_state={})
    return d


def _console():
    out: list[str] = []
    return out, SimpleNamespace(print=lambda *a, **k: out.append(" ".join(str(x) for x in a)))


def test_info_lists_allowed_tools_and_inline_note(tmp_path, monkeypatch):
    from ziro_cli.commands.builtins import _plugins_info

    _setup(tmp_path, monkeypatch)
    out, console = _console()
    _plugins_info(SimpleNamespace(), "local/mp", console)  # type: ignore[arg-type]
    text = "\n".join(out)
    assert "allowed-tools Bash(git push:*), Read -> shell:run_shell, fs:read_file" in text
    assert "never auto-approved" in text
    assert "#mp:ship: model, effort and disallowed-tools apply to the turn it starts from #" in text  # D87
    assert "permission_widen" in text and "agent mp:rev: tools fs:read_file" in text
    assert "#mp:deep: context: fork applies only when run from #" in text  # D69
    assert "agent mp:ops: shell follows Ziro's subagent rules" in text  # D70
    assert "list the plugin in plugin_config.yaml agent_shell" in text  # D94
    assert "agent mp:rev: shell follows" not in text


def test_trust_covers_skills_dir_origin(tmp_path, monkeypatch):
    from ziro.core import trust
    from ziro.plugins import discovery
    from ziro_cli.commands.builtins import _plugins_trust

    sd = tmp_path / "skills"
    d = sd / "tool"
    (d / ".claude-plugin").mkdir(parents=True)
    (d / ".claude-plugin" / "plugin.json").write_text('{"name": "tool"}', encoding="utf-8")
    monkeypatch.setattr(discovery, "_REGISTRY", None)
    discovery.reload_registry(native_roots=[], claude_code_dir=tmp_path / "no-cc", enabled_state={}, skills_dirs=[sd])
    out, console = _console()
    _plugins_trust(SimpleNamespace(pending_plugin_install=None), "skills-dir/tool", console, True)  # type: ignore[arg-type]
    assert trust.is_plugin_trusted("skills-dir/tool", d) and any("trusted" in line for line in out)


def test_trust_and_untrust_discovered_plugin(tmp_path, monkeypatch):
    from ziro.core import trust
    from ziro_cli.commands.builtins import _plugins_trust

    d = _setup(tmp_path, monkeypatch)
    out, console = _console()
    _plugins_trust(SimpleNamespace(pending_plugin_install=None), "local/mp", console, True)  # type: ignore[arg-type]
    assert trust.is_plugin_trusted("local/mp", d) and any("trusted" in line for line in out)
    _plugins_trust(SimpleNamespace(pending_plugin_install=None), "local/mp", console, False)  # type: ignore[arg-type]
    assert not trust.is_plugin_trusted("local/mp", d)


def test_cli_trust(tmp_path, monkeypatch, capsys):
    from ziro.core import trust
    from ziro_cli.cli.plugin import run

    d = _setup(tmp_path, monkeypatch)  # _REGISTRY is now built, so get_registry() returns it
    assert run(["trust", "local/mp"]) == 0 and trust.is_plugin_trusted("local/mp", d)
    assert run(["untrust", "local/mp"]) == 0 and not trust.is_plugin_trusted("local/mp", d)
    assert run(["trust", "nope/x"]) == 1


def test_subagent_badge():
    from ziro_cli.tui.app import subagent_badge

    assert subagent_badge("orange") == "[orange1]●[/orange1] "
    assert subagent_badge("magenta") == "" and subagent_badge(None) == ""
```

- [ ] **Step 2: Run** `uv run pytest tests/test_plugin_info_trust.py -q -p no:cacheprovider`. Expected: FAIL (`ImportError: cannot import name '_plugins_trust'`).
- [ ] **Step 3: Implement** the interfaces above.
- [ ] **Step 4: Run** `uv run pytest tests/test_plugin_info_trust.py tests/test_plugin_cli.py tests/test_plugins_command_thread_scope.py tests/test_plugin_panel.py tests/test_tui_background_subagents.py -q -p no:cacheprovider`. Expected: PASS.
- [ ] **Step 5: Commit** `feat(plugins): /plugins info component details, trust for discovered plugins, agent colour badge` (trailer).

### Task 14: Gates, AGENTS.md, acceptance against the real install, push, PR

**Files:**
- Modify: `AGENTS.md` ("Plugins" section only), this plan file (ticks).
- Scratch (untracked, `.nightly/`): `pr2-scan-after.json`, `pr2-accept.txt`, `pr2-body.md`.

- [ ] **Step 1: Full suite.** `uv run pytest tests -q -n 4 -m "not e2e" -p no:cacheprovider 2>&1 | tee .nightly/pr2-suite.log`; `grep -E "^(FAILED|ERROR) " .nightly/pr2-suite.log | sed 's/ - .*//' | sort > .nightly/pr2-failures.txt`; `comm -13 .nightly/baseline-failures.txt .nightly/pr2-failures.txt` prints nothing. Record the passed/failed/skipped counts from the summary line.
- [ ] **Step 2: Types.** `uv run mypy .` -> `Success: no issues found`; `git diff <PR 2 start commit> -- packages | grep -nE "^\+.*\bAny\b"` prints nothing.
- [ ] **Step 3: Schemas.** `uv run ziro schema --check` exits 0 (Tasks 2b and 6b already ran `--write` and committed the regenerated files; if `--check` fails here, run `uv run ziro schema --write`, confirm `git diff --stat apps/web/public/schemas` touches only the `reasoning_effort` descriptions and `agent_shell`, and commit it with this task). `uv run pytest tests/test_config_schemas.py -q -p no:cacheprovider` passes.
- [ ] **Step 4: AGENTS.md.** In "## Plugins - Track J", replace the "Surfacing" bullet's agents/commands wording and add one bullet, keeping the file's terse style and no em-dashes:
  - Surfacing: skills (root chain; `disable-model-invocation` skills never reach the model, `SkillLibrary._read_source`), agents (spawn-only subagents `<plugin>:<sub>:<name>`; `tools`/`disallowedTools` map through `plugins/tool_map.py::CC_TOOL_MAP`, no `tools` inherits the parent's rights, both only when the plugin is trusted; capped by `resolve_child_allowed` then `ceiling_withheld`; `model`/`effort` map to tiers in `plugins/model_map.py`; `autoCompactWindow` becomes the child's `CompactionConfig.model_context_window` and `memory: user|project|local` gives a trusted child `memory:*` (within parent rights) on its own agent scope only via `configurable["agent_memory"]` read by `memory/scopes.py::resolve_scopes` (`local` acts as `project`, D99); runs whose config has no `plugins_headless: False` (queue jobs) spawn them toolless), skills and commands under `#` (`plugins/invocables.py`, CC naming, skill wins a clash, one argument standard `$ARGUMENTS`/`$N` 0-based/`$name` everywhere through `skills/frontmatter.py::substitute_arguments` (D95; there is no `$1`-first `expand_template` any more), `context: fork` via `subagents/fork.py`; an inline `#` run applies the entry's `model`/`effort`/`disallowed-tools` to that turn via `additional_kwargs["ziro_turn_overrides"]`, `TurnRunner._turn_overrides` and `ChatSession.turn_overrides`, `configurable["turn_exclude_tools"]` (D87)).
  - New bullet "Plugin shell steps": trusted `!` blocks run UI-side before the turn through the agent's own `shell:run_shell` and F06 verdict (`plugins/shell_blocks.py`), `ask` shows `ApprovalModal` with the `plugin command` chip, output `@` escaped; untrusted blocks are stripped. `/plugins trust|untrust <id>` and `ziro plugin trust|untrust <id>` trust a discovered (CC-installed) plugin.
  - New bullet "Frontmatter (D86)": one parser `ziro/skills/frontmatter.py` (re-exported as `ziro.plugins.frontmatter`) for Ziro's own skills, plugin skills and plugin commands: Agent Skills core (`name`, `description`, `license`, `compatibility`, `metadata`, `allowed-tools`), CC extensions, unknown keys ignored, both `allowed-tools` forms; it never rejects, `validate_open_standard` returns the warnings (PR 7). Native skills gain `disable-model-invocation` and `when_to_use`. `plugins/frontmatter.py::apply_frontmatter` runs at import (skill `hooks` stored as `payload["hooks"]`, registered by PR 3).
  - New bullet "Effort (D88)": levels `off`, `low`, `medium`, `high`, `xhigh`, `max` (`core/config.py::VALID_REASONING_EFFORTS`); each adapter's `supported_efforts(model)` and `llm/registry.py::clamp_effort` lower an unsupported level (logged once); a provider 400 naming effort or reasoning marks the level rejected (`mark_rejected`, kind `effort:<level>`) and `agent_node` retries one level lower via `lower_effort_adapter`.
  Also add, in the same section, the D70 limitation with its D94 opt-in: `Plugin agents get shell only through Ziro's native subagent rules (resolve_child_allowed, the spawn ceiling, the child's own permission policy); where a native child is denied shell, a plugin child is too, unless the parent agent's plugin_config.yaml agent_shell lists the plugin (ids or "*", trusted plugins only, recorded as a permission_widen grant): then the child's own default shell deny is lifted and the parent's shell verdict decides, so a parent that asks before shell still withholds it`, and the D66 key: `configurable["plugins_headless"]` (missing means headless) is the one source of "no human can answer" for plugin trust.
  Run `uv run pytest tests/test_agents_md.py tests/test_agents_md_injection.py -q -p no:cacheprovider`.
- [ ] **Step 5: Acceptance against the server's real install (outside pytest, read-only).**
  - `python scripts/plugins_cc_scan.py --json > .nightly/pr2-scan-after.json`; `diff .nightly/pr2-scan-before.json .nightly/pr2-scan-after.json` is empty (the scan counts plugin files, which this PR does not touch; record the `agent_tools_fm`, `agent_model_alias`, `cmd_allowed_tools`, `total` counts as the affected population).
  - `uv run ziro plugin list` and `uv run ziro plugin info <id>` for one plugin with agents (`claude-plugins-official/feature-dev` when installed; else the first id listed whose `info` shows `Agents`): the output shows `agent ...: tools ...` lines and `permission_widen`.
  - Run this read-only script and save its output to `.nightly/pr2-accept.txt`:

```bash
uv run python - <<'PY' | tee .nightly/pr2-accept.txt
from ziro.plugins import discovery
from ziro.plugins.invocables import plugin_invocables
from ziro.sources.skills import default_skill_library
from ziro.core.agent_profiles import all_subagent_profiles

reg = discovery.get_registry()
plugins = reg.plugins()
agents = [p for p in all_subagent_profiles() if getattr(p, "plugin_owner", None) is not None]
invs = plugin_invocables()
print("plugins", len(plugins))
print("plugin agents", len(agents))
print("agents with mapped tools", sum(1 for a in agents if a.plugin_tools))
print("agents inheriting (no tools key)", sum(1 for a in agents if a.plugin_tools is None))
print("agents with a model tier token", sum(1 for a in agents if a.model))
print("agents trusted now", sum(1 for a in agents if a.plugin_trusted()))
print("# entries", len(invs), "skills", sum(i.kind == "skill" for i in invs), "commands", sum(i.kind == "command" for i in invs))
print("fork entries", sum(i.frontmatter.context == "fork" for i in invs))
print("entries with shell steps", sum("!`" in i.body or "```!" in i.body for i in invs))
print("permission_widen grants", sum(1 for p in plugins for c in p.components for g in c.grants if g.kind == "permission_widen"))
print("shadowed command notes", sum(1 for p in plugins for e in p.import_errors if "is shadowed by a skill" in e))
hidden = {i.name.split(":")[-1] for i in invs if i.kind == "skill" and i.frontmatter.disable_model_invocation}
print("disable-model-invocation skills leaked to catalog", len(hidden & {m.skill_id for m in default_skill_library().catalog()}))
PY
```

    Expected: `disable-model-invocation skills leaked to catalog 0`; `agents with mapped tools` at least the scan's `agent_tools_fm` plugin count; no traceback.
  - Optional live-model check (manual, marked optional in the PR body, never part of the gates): in the TUI on the server, `/plugins trust <feature-dev id>`, then ask the agent to spawn `feature-dev:code-explorer` on a small question and confirm in `/tasks` or the transcript that the child used `read_file`/`grep`.
- [ ] **Step 6: Commit** `docs(agents): plugins section for agent tools, # skills and shell steps` (trailer) with AGENTS.md and this plan file.
- [ ] **Step 7: Push and open the PR.** `git push -u origin feat/plugins-cc-2-agents-commands`. Write `.nightly/pr2-body.md` with: a summary paragraph; "Decisions implemented" listing D6, D7, D8, D11, D32, D33, D34, D35 (parse and store only; registration in PR 3), D36, D37, D38, D39 (consumed from PR 1), D40, D41 (as amended by D88: one to one), D65 (trust command), D66 (`plugins_headless` key), D69 (fork only from `#`), D70 (shell limitation, extended by D94), D76 (`LSP` to `lsp:*`), D86 (one frontmatter parser, `validate_open_standard` for PR 7), D87 (`#` turn overrides), D88 (`xhigh`/`max`, `supported_efforts`, downgrade, one-level fallback), D94 (`agent_shell`), D95 (one 0-based argument standard, `expand_template` removed; replaces D71), D99 (agent `autoCompactWindow` and `memory` mapped; amends D40), D104 (accepted consequences: the `#` override rebuilds the graph for the turn and restores it; effort support is a static per-provider table plus the learned fallback; PR 7 owns the name-versus-folder warning), each with one line on where; "Decisions made where the spec was open" (this plan's list, numbered); "Known gaps" (model-loaded `context: fork` skills run inline, D69; model-loaded skills ignore `model`/`effort`/`disallowed-tools`, D87; D70: plugin agents' own F06 policy is the library default, so a mapped `Bash` still meets `dangerous_default_deny` in the child unless the parent's `plugin_config.yaml` `agent_shell` lists the plugin (D94) or a `permissions.yaml` exists for that id; `dispatch_subagents` ignores agent `background`; Ctrl+T still cycles off, low, medium, high only; `supported_efforts` is a static per-provider table, refined at runtime only by rejections; agent `memory: local` shares the `project` agent layer, since Ziro memory has no local-only layer, D99; agent `isolation` stays an import note); "Scan before/after" (the two JSON count blocks, identical, plus `.nightly/pr2-accept.txt` verbatim); "Tests" (the Step 1 counts, new test files); "Manual follow-ups" (the optional live check; PR 3 registers `payload["hooks"]` skill hooks with `once`; PR 3 maps hook matchers with `ziro_to_cc`, which returns `Agent` not `Task`; PR 7 reports `ziro.skills.frontmatter.validate_open_standard(fm)` results as validator warnings and owns the name-versus-folder warning (D86)). End the body with `🤖 Generated with [Claude Code](https://claude.com/claude-code)`. Then `gh pr create --base feat/plugins-cc-1-manifest --head feat/plugins-cc-2-agents-commands --title "feat(plugins): CC parity PR 2, agent tools, # skills and commands, shell steps" --body-file .nightly/pr2-body.md`. `gh` auth is the operator's precondition (runbook, D84); never construct a token. Never merge, never force-push, never push to `feat/plugins-cc-parity`.
- [ ] **Step 8:** Append the PR 2 entry to the run log (tasks, commits, decisions list, deviations, gate results, PR URL) and commit it on this branch with `docs(nightly): plugins-cc PR 2 log` (trailer); `git push`.
