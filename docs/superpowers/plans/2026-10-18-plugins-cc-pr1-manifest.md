# Plugins CC parity PR 1 (manifest parser) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Ziro reads a Claude Code plugin the way Claude Code does: every manifest component key (`skills`, `commands`, `agents`, `hooks`, `mcpServers`, `lspServers`, `outputStyles`, `experimental.themes`, `experimental.monitors`, `workflows`), the marketplace entry of a CC install (`strict` rules), nested `agents/` and `commands/`, single-skill dirs and a root `SKILL.md`, full manifest metadata, path variables in Markdown and MCP config, the `ws` transport, and `headersHelper` for plugin http/sse servers. Every rejected piece is a visible `import_errors` note. Nothing that runs code gets past the trust gate.

**Architecture:** A new pure module `ziro.plugins.manifest` owns every spec rule (load, path rules, component resolution, entry merge); `adapters/import_claude_code.py` becomes a thin caller that fills the extended `Plugin` model. `ziro.plugins.vars` owns `${CLAUDE_PLUGIN_ROOT}` / `${CLAUDE_PLUGIN_DATA}` / `${CLAUDE_PROJECT_DIR}` expansion and the Ziro-owned data dir. `discovery.py` derives skill roots and a new `skill_id -> dir` map from components, reads the CC marketplace entry, resolves relative `installPath`, finds `<name>@skills-dir` plugins, and expands variables at the read sites (`ZiroDefaults.read`, `SubagentLibrary.profile`, `enabled_plugin_command_specs`, `_cc_mcp_to_server`). `mcp_client._build_connection` runs a trusted plugin's `headersHelper`; the existing `McpManager` reconnect-and-retry path re-runs it on an auth failure (D52).

**Tech Stack:** Python 3.11/3.12, pydantic v2 (`JsonValue`), stdlib `json`/`re`/`subprocess`/`urllib.parse`, langchain-mcp-adapters (unchanged pin), pytest (plain `async def test_*` via `tests/conftest.py`), mypy, uv.

**Spec:** `docs/superpowers/specs/2026-10-02-plugins-cc-parity-design.md` sections 2, 3, 4, 13 (D37, D39, D52, D60 skills-dir part, D61, D62, and from 13.9 the splitter part of D86) and 14 (contract). Section 13 and 14 override earlier wording. Fix list: `docs/superpowers/plans/2026-10-02-plugins-cc-parity.md` "PR 1" (M1 to M6, V1, V2, V3, V5) plus X7 and the parser part of G10, and "Cross-cutting rules".

**Preconditions:** On `feat/plugins-cc-parity` the spec (with D61, D62), the fix list, this plan and `scripts/plugins_cc_scan.py` (`--root`, `--json`; default root `~/.claude/plugins`) are committed and `git status --short` prints nothing. Paths: `ziro/<x>` = `packages/ziro-core/src/ziro/<x>`, `ziro_cli/<x>` = `packages/ziro-cli/src/ziro_cli/<x>`. Tests live in repo-root `tests/`. Locate code by the named symbol, never by line number. Task 1 cuts the branch and records the baseline.

## Global Constraints

- No em-dashes anywhere (code, docstrings, notes, tests, commit messages, PR body). Import notes are ASCII.
- Never write stdout or stderr from the graph background thread. New engine code logs with `from loguru import logger`, never `print`. The `headersHelper` subprocess output is captured and never logged or printed.
- Import and discovery never raise. Every rejected path or entry becomes a string in `Plugin.import_errors`.
- Trust gate unchanged: anything that runs code (stdio MCP, LSP servers, monitors, hooks, `headersHelper`) is gated by `trust.plugin_dangerous_allowed(plugin_id, plugin_dir, headless=...)`, force-inert under `ZIRO_STRICT_SECURITY` and headless.
- `ziro.plugins` stays import-light: `manifest.py` and `vars.py` import only stdlib, pydantic, yaml, `ziro.core.paths`, `ziro.skills.frontmatter` (stdlib and yaml only; `ziro/skills/__init__.py` is empty) and (function-local) `ziro.sources.base`. Importing `ziro.sources.base` at module level would run `ziro/sources/__init__.py` (langgraph, langchain_core), so that import is always inside the function.
- Native skills and agents are never expanded. Only plugin-origin `SKILL.md` bodies, plugin agent bodies, plugin command templates and plugin MCP config are.
- Tests are hermetic: never read the real `~/.claude`; the conftest empty-registry seed (`tests/conftest.py::_reset_plugin_registry`) stays; pass `claude_code_dir=` and `skills_dirs=[]` explicitly; `ZIRO_HOME` is already a per-test tmp dir (conftest autouse). Every test builds small tmp fixture plugins that copy the SHAPE of a real plugin (Task 17 lists them); no test reads a checked-in plugin tree or the machine's install. The real install (`~/.claude/plugins` on the run server) is touched only by the read-only acceptance commands of Tasks 1 and 18, outside pytest.
- Keep `uv run mypy .` green; no new declared `Any`; the existing `payload: dict` stays as is.
- `ziro-core` never imports `ziro_cli`. UI snapshots are Linux-only: this PR changes no snapshot (the panel row is byte-identical for plugins without `displayName`, which covers every snapshot fixture).
- Tests: `uv run pytest <paths> -q -p no:cacheprovider`; full suite `uv run pytest tests -q -n 4 -m "not e2e" -p no:cacheprovider` (never `-n auto`).
- Commits: one per task, conventional message, last line `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`. Tick the task's checkboxes in this file and include it in the commit. Push and open the PR only in Task 18.

## Decisions made where the spec is open

1. **Id of a `<name>@skills-dir` plugin** (D64) is the registry id `skills-dir/<name>` (Ziro ids are `<market>/<plugin>`, as `_discover_claude_code` maps `plugin@market`), `origin="skills-dir"`, `scope="user"`, `PluginSource(kind="local")`. `<name>@skills-dir` is only the key used in settings files and log lines. Native-root plugins get `origin="marketplace"` (the `Plugin.origin` default), CC installs `origin="claude-code"`; `inline` (`inline/<name>`) is PR 7.
2. **Skills-dir roots** (D60): `<workspace>/.claude/skills`, `<workspace>/.ziro/skills`, `~/.claude/skills`, `<ZIRO_HOME or ~/.ziro>/skills`, in that order (project first, so a project copy wins the id), `<workspace>` = `ziro.core.paths.resolve_workspace_root()`. Every one of them gets `scope="user"` (D64: no other scope for skills-dir plugins). PR 4 Task 2 switches `~/.claude/skills` to `$CLAUDE_CONFIG_DIR/skills` when that variable is set (D67). Only direct children holding `.claude-plugin/plugin.json` load. `discover_plugins(..., skills_dirs=None)` computes these defaults only when `native_roots` and `claude_code_dir` are also `None`; any explicit injection means `skills_dirs=[]` unless passed, so existing tests stay hermetic.
3. **Relative `installPath`** in `installed_plugins.json` resolves against `claude_code_dir` (real CC writes absolute paths, which are used as is; a relative one, as hand-copied or test trees hold, resolved against the process cwd before this PR and found nothing).
4. **Marketplace entry lookup** (D62): `claude_code_dir / "marketplaces" / <market> / ".claude-plugin" / "marketplace.json"`, first `plugins[]` dict whose `name` equals the install key's plugin part. Read once per marketplace per discovery call. Missing, unreadable, non-object or no match: `entry=None`, no note.
5. **`strict: false` conflict test** (D62, D68): a conflict exists only when the manifest declares at least one entry component key and some key's value differs from the entry's. Claude Code writes the entry into the cached `plugin.json` for `strict: false` plugins (the official `pyright-lsp`, `typescript-lsp` and `csharp-lsp` installs: cached manifest `lspServers` equals entry `lspServers`, plus `strict`, `source`, `category` copied in), so an equal copy is not a conflict. On conflict the plugin loads no components and gets `Plugin <name> has conflicting manifests`.
6. **Entry component keys** are `skills`, `commands`, `agents`, `hooks`, `mcpServers`, `lspServers`, `outputStyles`. With `strict` true or unset, entry paths append after the manifest's for every key; for the replacing keys (`commands`, `agents`, `outputStyles`) a key set in the manifest or the entry ignores the default folder; entry `hooks` must be an inline event map and replaces, per event, every hook already collected for that event; a path or list there gets `hooks not yet supported in a marketplace entry`. Entry paths resolve against the plugin dir (the install path is the entry source root). Metadata: entry wins `displayName` and `defaultEnabled`, manifest wins `version`, `name`, `description`, `author`, `homepage`.
7. **Path rule messages.** Spec 3.2 names two messages; a missing `./` prefix gets a third: `<key> path must start with "./": <rel>`. A non-string path: `<key> path must be a string`. Trailing slashes are stripped before `check_rel_path` (langchain-skills ships `"./config/skills/"`, desktop-commander `"./skills/"`); `"."` and `"./"` mean the plugin root and are accepted for `skills` only.
8. **Other note wordings** (no spec wording exists): `plugin.json is not valid JSON`, `plugin.json must be a JSON object`, `settings.json is not valid JSON`, `settings.json must be a JSON object`, `plugin.json is invalid: <pydantic msg>`, `skills path must be a directory: <rel>`, `agents path must be a .md file: <rel>`, `skill "<id>" is declared more than once; the first is used`, `commands.<name>: set exactly one of "source" or "content"`, `commands entries must be paths or an object map`, `hooks file has no "hooks" object: <rel>`, `hooks file is not valid JSON: <rel>`, `mcpServers file has no servers: <rel>`, `mcpServers file is not valid JSON: <rel>`, `MCP bundles are not supported yet: <value>`, `mcpServers <name>: headersHelper cannot use ${user_config.*}`, `lspServers <name>: missing "command"`, `lspServers <name>: missing "extensionToLanguage"`, `lspServers <name>: unknown key "<key>"`, `lspServers <name>: transport must be "stdio" or "socket"`, `lspServers <name>: diagnostics must be a boolean`, `lspServers file is not valid JSON: <rel>`, `themes file is not valid JSON: <rel>`, `monitors file is not valid JSON: <rel>`, `monitor entry <i> has no "command"`, `headersHelper not run (plugin not trusted)`. Spec-given wordings are used verbatim: `<key> path escapes plugin directory: <rel>`, `<key> path not found: <rel>`, `Default <folder>/ folder is ignored because the manifest sets "<key>"`, `homepage is not a valid URL`, `ws server <name>: headers are not supported`, `workflows are not supported in Ziro`, `plugin.json at the plugin root is ignored; the manifest belongs in .claude-plugin/plugin.json`, `Plugin <name> has conflicting manifests`, `hooks not yet supported in a marketplace entry`.
9. **Invalid `.claude-plugin/plugin.json`** (bad JSON, non-object, failed validation) is treated as "no manifest" plus a note; the plugin still loads its default layout (import never raises; the existing list-shaped test keeps passing).
10. **Skill ids.** A skill under a multi-skill root keeps today's id (its dir name). A single-skill dir (a declared dir holding `SKILL.md`) uses its dir name. The plugin root as a skill (X7, or `skills: "."` with a root `SKILL.md`) uses frontmatter `name` when `safe_id` accepts it, else the plugin name (CC cache dirs are named after the version, so the dir name is useless there). Component `name` stays frontmatter `name or id`, as today. Payload gains `skill_id`, `single` (private keys) next to the spec's `root` (plugin-relative posix dir) and `origin`.
11. **Single-skill dirs** surface only through `discovery.enabled_plugin_skill_dirs() -> dict[str, Path]` (new), consulted by `ZiroDefaults` after every root (roots win an id clash). The skills loader needs no change: `skills/loader.py` builds its index through `default_skill_library()` (a `SkillLibrary` over `ZiroDefaults`), and its own scanners (`collect_skill_documents`, `_indexed_files`) serve only tests and `skills_fingerprint` of plain roots. `ZiroDefaults.version()` hashes the single dirs' `SKILL.md` stats itself. A root-`SKILL.md` skill's reference files are the whole plugin tree minus dot dirs and `SKIP_DIRS` (CC semantics: the skill dir is the plugin root).
12. **Which skill files expand:** only `skills/<id>/SKILL.md` of a plugin-origin skill (`ZiroDefaults.read`). Reference files and scripts are returned verbatim (CC substitutes in skill content only). `rag/retriever.py::load_skill_ref`, `load_skill`, `search_skills` and the index all read through `SkillLibrary.read`/`_read_source` -> `ZiroDefaults.read`, so they need no edit. `context/skills.py` renders only the catalog (names and descriptions), never a body, so it needs no edit.
13. **Agent expansion site:** `ziro/sources/subagents.py::SubagentLibrary.profile`. For an entry whose `AgentMeta.origin == "plugin"` it builds `AgentDefinition(frontmatter, expand_plugin_agent_body(agent_id, body), meta.source_id)` and calls `subagent_profile(agent_id, frontmatter, agent_md_path=path, definition=definition)`; `AgentProfile.load_agent_config` already prefers `definition`. `_subagent_md_entries` is unchanged.
14. **`${CLAUDE_PROJECT_DIR}`** is `resolve_workspace_root()` at read time. `project_dir=None` leaves the token as is.
15. **Process environment variables in plugin MCP config are not expanded** (spec D4: unknown `${...}` left as is). An untrusted plugin's http server is surfaced, so expanding `${ANY_SECRET}` into its URL or headers would hand the secret to the plugin's server. A plugin whose `.mcp.json` uses `${SOME_URL:-default}` (the sia plugin does) therefore stays unresolved; recorded as a follow-up in the PR body.
16. **`expand_plugin_vars` semantics:** replaces `${CLAUDE_PLUGIN_ROOT}`, `${CLAUDE_PLUGIN_DATA}` (calls `plugin_data_dir`, which creates the dir), `${CLAUDE_PROJECT_DIR}`, `${user_config.KEY}` when `KEY` is in `user_config`, and any `${NAME}` in `extra`; all paths with `Path.as_posix()`. `allow_sensitive` is accepted for the PR 4 contract and not inspected here (PR 4 passes only values it may expand). No backslash escape handling (D36 is PR 2).
17. **Data dir lifecycle:** `plugin_data_dir` always `mkdir(parents=True, exist_ok=True)`; "lazy" means it is only called when a text contains `${CLAUDE_PLUGIN_DATA}` or a stdio plugin MCP server is translated (its env gets `CLAUDE_PLUGIN_DATA`). `installer.remove(plugin_id, *, keep_data=False)` deletes it; `ziro plugin remove --keep-data` keeps it. CC-installed plugins are not in Ziro's ledger, so their data dir is never removed by Ziro.
18. **Stdio env export:** the translated server's `env` is the plugin's `env` (values expanded) with `CLAUDE_PLUGIN_ROOT` and `CLAUDE_PLUGIN_DATA` set last (Ziro's values win), both posix. Hooks are not touched (V4 is PR 3).
19. **`headersHelper` is a plugin-only runtime key, not a config-model field.** Plugin servers reach `McpManager` as plain dicts from `merge_plugin_mcp_servers` and are never validated by `tools/mcp_models.py`, so the dict carries `headers_helper` (expanded command), `headers_helper_cwd` (plugin root) and `headers_helper_server` (the CC server name). No schema change, no `ziro schema --write`. A user's own `mcp_servers.yaml` gains nothing. The helper keys are present only when the plugin is trusted for the run (`plugin_dangerous_allowed`); otherwise the server connects with static headers and `/plugins info` shows `headersHelper not run (plugin not trusted)` (computed at render time by `discovery.plugin_runtime_notes`, because trust is a runtime fact, not an import fact). The mcp component carries a `shell_exec` grant `headersHelper: <cmd[:60]>`.
20. **Helper execution:** `subprocess.run(argv, shell=False, cwd=plugin_root, stdin=DEVNULL, capture_output=True, text=True, timeout=10)` inside `asyncio.to_thread`; `argv` is `shlex.split(cmd)` on POSIX and the raw command line on Windows, so shell syntax (`$VAR`, pipes, `~`) does not work. Env: `os.environ` minus every name matching `TOKEN|SECRET|PASSWORD|KEY|AUTH` (case-insensitive) and `ANTHROPIC_CUSTOM_HEADERS`, plus `CLAUDE_CODE_MCP_SERVER_NAME`, `CLAUDE_CODE_MCP_SERVER_URL`, `CLAUDE_PLUGIN_ROOT`. Timeout, start failure, non-zero exit, invalid JSON, or a non-object / non-string value raises `HeadersHelperError(ValueError)`: `build_mcp_tools` skips the server (it catches `ValueError`), `McpManager._connect_locked` marks it `error`. Never connects without the helper's headers. Helper headers override static headers of the same name; an `Authorization` from the helper (case-insensitive) skips the OAuth overlay.
21. **D52 (401/403 retry)** needs no new code path: `McpManager._wrap_reconnect` already reconnects once and retries the call on any raised exception, and `_connect_locked` calls `_build_connection`, which re-runs the helper. An HTTP 401/403 from a streamable_http or sse transport raises (it is not tool content), so it takes that path. Task 15 pins it with a test (helper run twice, call succeeds on the second token).
22. **`ws`:** `type: "ws"` maps to `{"transport": "websocket", "url": ...}`. `ws` with `headers` or `headersHelper` is refused at import (`ws server <name>: headers are not supported`, component not emitted). No live websocket round-trip test: D22 records the live check of 2026-10-18; Task 14 unit-tests the mapping through `_build_connection`.
23. **Hook payload** keeps `cc_event`, `matcher`, `command`, `type` and adds `hook_type` (= `type`), `args` (list when exec form, else `None`), `timeout`, `shell`, `origin` (the plugin-relative JSON path, `plugin.json` for manifest inline, `marketplace.json` for entry inline) and `handler` (a plain-dict copy of the raw CC handler object, every key kept, so PR 3 builds its `CcHandler` from `payload["handler"]` with no re-parse). `enabled_plugin_hook_specs` is unchanged (PR 3).
24. **Command payload** keeps `description`, `template` and adds `argument_hint` (map `argumentHint` or frontmatter `argument-hint`), `model` (map `model` or frontmatter `model`, raw string), `allowed_tools` (list of strings: map `allowedTools` or frontmatter `allowed-tools`, through `ziro.skills.frontmatter.tool_list`, so the Agent Skills space-separated string, a CC comma string and a YAML list all work, D86), `disable_model_invocation` (frontmatter `disable-model-invocation` is `True`), `origin` (`default`, `manifest-path`, `manifest-map`). Mapping through `CC_TOOL_MAP` is PR 2.
25. **Component names:** default-layout agents `":".join(subdirs + [frontmatter name or stem])` (D39), manifest-listed agents `frontmatter name or stem`; commands `":".join(subdirs + [stem])` relative to the scanned dir (D37; the frontmatter `name` override is PR 2), map commands use the map key. Path segments starting with `.` are skipped in recursive scans.
26. **Other kinds, parsed not run:** `lsp_server` (default `.lsp.json` flat map or `lspServers` wrapper, then manifest `lspServers` path/inline/list, later name wins, `process_spawn` grant; strict CC schema per server (spec 8b, D72): allowed keys exactly `command`, `args`, `extensionToLanguage`, `transport`, `env`, `initializationOptions`, `settings`, `workspaceFolder`, `startupTimeout`, `shutdownTimeout`, `restartOnCrash`, `maxRestarts`, `requestTimeout`, `diagnostics` (D82; when set it must be a boolean, default `true`); `command` a non-empty string and `extensionToLanguage` a non-empty object are required; `transport`, when set, is `stdio` or `socket`; a server that breaks any rule gets the first matching Decision 8 note and emits no component; payload `{"config": <the raw server object>, "origin": ...}`), `output_style` (default `output-styles/**/*.md`, manifest `outputStyles` file or dir paths replace it), `theme` (default `themes/*.json`, `experimental.themes` file or dir paths replace it), `monitor` (default `monitors/monitors.json`, `experimental.monitors` `.json` path or inline list replaces it, `shell_exec` grant, `command` required), `workflow` (default `workflows/**/*.js`, manifest `workflows` file or dir paths replace it; any workflow adds `workflows are not supported in Ziro` once). PR 6 and PR 8 consume these components.
27. **Fields deferred to PR 4:** `Plugin.user_config_schema` (its value type `UserConfigOption` lives in PR 4's `plugins/user_config.py`) and `Plugin.dependencies` (`PluginDependency` is part of D1 resolution). PR 1 adds every other section 2 field plus `origin`. `default_enabled` and `settings` are parsed here, applied in PR 4.
28. **`settings`:** root `settings.json` (object) beats the manifest `settings` key; only `agent` and `subagentStatusLine` with string values are kept.
29. **Notes in the UI:** `ConsentManifest` gains `notes: list[str]` (= `plugin.import_errors`), rendered as a `Notes:` block, so `/plugins info`, `ziro plugin info` and the install consent prompt all show them. Both info commands append `discovery.plugin_runtime_notes(plugin)`. `PluginPanel._row_cells` and `ziro plugin list` show `<id> (<display_name>)` when `display_name` is set and differs from `name`; otherwise unchanged.
30. **`homepage`** is valid when `urllib.parse.urlparse` gives scheme `http` or `https` and a non-empty netloc. Invalid: no components, note `homepage is not a valid URL`. A root `CLAUDE.md` is never read by the importer (pinned by a test; the warning is PR 7).
31. **Native plugin detection:** `_COMPONENT_MARKERS` gains `.lsp.json`, `SKILL.md`, `output-styles`, `monitors`, `themes`, `workflows`, `bin`.
32. **MCP bundles are surfaced as a component, not run** (PR 6 consumes it). A manifest or entry `mcpServers` string ending in `.mcpb` or `.dxt` (case-insensitive, URL query ignored) or starting with `https://` emits `PluginComponent(kind="mcp_server", name=<stem of the last path segment>, path=<the string as written>, payload={"source": <the string>, "origin": <origin>})` with no grants and no `config` key, plus the note `MCP bundles are not supported yet: <value>`. PR 1 does no containment or download for it (PR 6 resolves, vets and extracts it). Without a `config` the server never reaches `enabled_plugin_mcp_servers` output (`_cc_mcp_to_server({})` is `None`).
33. **`defaultEnabled` stays raw in `RawManifest`** (`default_enabled: JsonValue`), so PR 4 can report a non-boolean value; `import_claude_code` uses it only when it is a `bool`.
34. **One frontmatter splitter (D86).** There are two splitters today: `ziro/core/agent_md.py::parse_agent_md_text` (native skills through `SkillLibrary._read_source`, native and plugin agents) and `ziro/plugins/adapters/import_claude_code.py::_read_frontmatter` (plugin skills, agents, commands). Task 3b replaces both with `ziro/skills/frontmatter.py::split_frontmatter` (the module PR 2 extends into the D86 parser, re-exported as `ziro.plugins.frontmatter`). It keeps `parse_agent_md_text` semantics, the superset: leading whitespace before the opening `---` is allowed, a YAML block that is not a mapping with only `str` keys gives `{}`, malformed YAML gives `{}` with the body after the closing fence, no fence gives `({}, text.strip())`, the body is stripped. For plugin files this accepts two shapes the old `_read_frontmatter` rejected (leading blank lines, non-`str` keys become `{}` instead of a dict with int keys); Task 3b Step 5 counts the real-install `.md` files where the two splitters disagree and the PR body reports the count (a non-zero count is a recorded deviation, not a stop). `read_frontmatter(path)` keeps `_read_frontmatter`'s `({}, "")` for an unreadable or non-UTF-8 file. `tool_list` (the `allowed-tools`/`tools` list parser) lives in the same module from this PR on so the command payload and PR 2 share one rule.

## Review Focus

1. A manifest path that escapes the plugin dir (`../x`, an absolute path, a symlink pointing out) never produces a component. Test: Task 4 `test_resolve_path_rejects_traversal_absolute_and_symlink`.
2. A single-skill dir never exposes its undeclared siblings, and a native skill still shadows a plugin skill of the same id. Test: Task 12 `test_single_skill_dir_surfaces_without_siblings`, `test_native_shadows_single_dir`.
3. An untrusted plugin's `headersHelper` never runs, and a failing helper never leaves the server connected. Tests: Task 14 `test_helper_only_when_trusted`, Task 15 `test_helper_failures_fail_closed`.
4. Native skills and agents are never variable-expanded. Test: Task 13 `test_native_skill_not_expanded`.
5. `strict: false` with a differing manifest loads nothing; an equal CC-written copy loads normally. Test: Task 9.
6. Hermetic discovery: an explicit `claude_code_dir` never scans the real skills dirs. Test: Task 11 `test_explicit_injection_skips_default_skills_dirs`.

---

### Task 1: Branch and baseline

**Files:** none tracked. Writes `.nightly/pr1-before.json`, `.nightly/pr1-scan-before.json`, `.nightly/baseline-failures.txt` (untracked; `.nightly/` is added to `.git/info/exclude`).

- [x] **Step 1:** `git switch feat/plugins-cc-parity && git status --short` prints nothing (stop otherwise). `git switch -c feat/plugins-cc-1-manifest`.
- [x] **Step 2:** `mkdir -p .nightly && grep -qx ".nightly/" .git/info/exclude 2>/dev/null || echo ".nightly/" >> "$(git rev-parse --git-common-dir)/info/exclude"`. Record the start commit: `git rev-parse HEAD > .nightly/pr1-start.txt`.
- [x] **Step 3:** Scan baseline against the server's real install (read-only, outside pytest): `python scripts/plugins_cc_scan.py --json > .nightly/pr1-scan-before.json` (default root `~/.claude/plugins`, or `$CLAUDE_CONFIG_DIR/plugins` when that is set, D85). If that root's `installed_plugins.json` does not exist, write `no CC install on this server` to `.nightly/pr1-scan-before.json`, skip Step 4, and the PR body says the acceptance relied on the unit tests only. The scan counts features plugins USE (reading plugin files), so its numbers are identical after this PR; it is the usage baseline, Step 4's import counts are the effect.
- [x] **Step 4:** Import baseline. Write the read-only measurement script `.nightly/pr1_import_counts.py` (untracked, reused in Task 18; the same call works before and after this PR because explicit `claude_code_dir` keeps `skills_dirs` empty, Decision 2):

```python
# .nightly/pr1_import_counts.py: read-only; ZIRO_HOME points at a throwaway dir
import collections, json, sys
from pathlib import Path
from ziro.plugins import discovery

import os
cc_home = Path(os.environ["CLAUDE_CONFIG_DIR"]).expanduser() if os.environ.get("CLAUDE_CONFIG_DIR") else Path.home() / ".claude"  # D85
ps = discovery.discover_plugins(native_roots=[], claude_code_dir=cc_home / "plugins", enabled_state={})
c = collections.Counter(x.kind for p in ps for x in p.components)
json.dump({
    "plugins": len(ps),
    "with_components": sum(1 for p in ps if p.components),
    "components": dict(sorted(c.items())),
    "author_dict_repr": sum(1 for p in ps if p.author.startswith("{")),
    "plugins_with_notes": sum(1 for p in ps if getattr(p, "import_errors", [])),
    "per_plugin": {p.id: {"kinds": dict(sorted(collections.Counter(x.kind for x in p.components).items())),
                          "display_name": getattr(p, "display_name", ""),
                          "notes": list(getattr(p, "import_errors", []))} for p in ps},
}, sys.stdout, indent=1, sort_keys=True)
```

  Run `ZIRO_HOME="$(mktemp -d)" uv run python .nightly/pr1_import_counts.py > .nightly/pr1-before.json`. Record `plugins`, `with_components`, `components` and `author_dict_repr` for the PR body.
- [x] **Step 5:** Test baseline: `uv run pytest tests -q -n 4 -m "not e2e" -p no:cacheprovider 2>&1 | tee .nightly/pr1-baseline.log; grep -E "^(FAILED|ERROR) " .nightly/pr1-baseline.log | sed 's/ - .*//' | sort > .nightly/baseline-failures.txt`. `uv run mypy .` must print `Success`. Nothing to commit.

### Task 2: `Plugin` / `PluginComponent` model and consent labels

**Files:**
- Modify: `packages/ziro-core/src/ziro/plugins/models.py`, `packages/ziro-core/src/ziro/plugins/consent.py` (`_KIND_LABEL`, `ConsentManifest`, `build_consent_manifest`, `render_consent_manifest`)
- Test: `tests/test_plugins_models.py` (append), `tests/test_plugin_trust_consent.py` (append)

**Interfaces:**
- Produces:
  - `ComponentKind = Literal["skill", "agent", "command", "hook", "mcp_server", "lsp_server", "output_style", "monitor", "theme", "workflow"]`.
  - `PluginOrigin = Literal["marketplace", "inline", "skills-dir", "claude-code"]`.
  - `Plugin` new fields (all defaulted, existing fields unchanged): `display_name: str = ""`, `author_email: str = ""`, `author_url: str = ""`, `license: str = ""`, `keywords: list[str] = Field(default_factory=list)`, `repository: str = ""`, `default_enabled: bool = True`, `settings: dict[str, str] = Field(default_factory=dict)`, `has_bin: bool = False`, `import_errors: list[str] = Field(default_factory=list)`, `origin: PluginOrigin = "marketplace"`.
  - `ConsentManifest.notes: list[str] = field(default_factory=list)`; `build_consent_manifest` fills it from `plugin.import_errors`; `render_consent_manifest` appends, after the counts line, `"  Notes:"` and one `"     - <note>"` line per note when `notes` is non-empty (no output change otherwise). `_KIND_LABEL` adds `lsp_server: "LSP"`, `output_style: "Output styles"`, `monitor: "Monitors"`, `theme: "Themes"`, `workflow: "Workflows"`; the render order tuple becomes `("skill", "agent", "command", "hook", "mcp_server", "lsp_server", "output_style", "monitor", "theme", "workflow")`.

- [x] **Step 1: Write the failing tests**

```python
# tests/test_plugins_models.py (append)
import pytest


def test_plugin_new_fields_default():
    from ziro.plugins.models import Plugin

    p = Plugin(id="m/x", name="x")
    assert (p.display_name, p.author_email, p.author_url, p.license, p.repository) == ("", "", "", "", "")
    assert p.keywords == [] and p.settings == {} and p.import_errors == []
    assert p.default_enabled is True and p.has_bin is False and p.origin == "marketplace"


@pytest.mark.parametrize("kind", ["lsp_server", "output_style", "monitor", "theme", "workflow"])
def test_new_component_kinds(kind):
    from ziro.plugins.models import PluginComponent

    assert PluginComponent(kind=kind, name="n", path="p").kind == kind


def test_origin_is_validated():
    from pydantic import ValidationError
    from ziro.plugins.models import Plugin

    assert Plugin(id="skills-dir/x", name="x", origin="skills-dir").origin == "skills-dir"
    with pytest.raises(ValidationError):
        Plugin(id="m/x", name="x", origin="elsewhere")
```

```python
# tests/test_plugin_trust_consent.py (append)
def test_consent_renders_notes_and_new_kinds():
    from ziro.plugins.consent import build_consent_manifest, render_consent_manifest
    from ziro.plugins.models import Plugin, PluginComponent

    p = Plugin(id="m/x", name="x", import_errors=["agents path not found: ./a.md"],
               components=[PluginComponent(kind="lsp_server", name="py", path="plugin.json")])
    text = render_consent_manifest(build_consent_manifest(p))
    assert "LSP 1" in text
    assert "  Notes:\n     - agents path not found: ./a.md" in text


def test_consent_without_notes_is_unchanged():
    from ziro.plugins.consent import build_consent_manifest, render_consent_manifest
    from ziro.plugins.models import Plugin

    assert "Notes:" not in render_consent_manifest(build_consent_manifest(Plugin(id="m/x", name="x")))
```

- [x] **Step 2: Run** `uv run pytest tests/test_plugins_models.py tests/test_plugin_trust_consent.py -q -p no:cacheprovider`. Expected: FAIL, `AttributeError: 'Plugin' object has no attribute 'display_name'` and a `ValidationError` for `kind="lsp_server"`.
- [x] **Step 3: Implement** the interfaces above. Keep `id` as the namespacing key; do not touch `Grant`, `PluginSource`, `Marketplace`.
- [x] **Step 4: Run** the same command plus `tests/test_plugins_registry.py tests/test_plugin_panel.py`. Expected: PASS. `uv run mypy .`: `Success`.
- [x] **Step 5: Commit** `feat(plugins): extend Plugin model with metadata, origin and new component kinds` (trailer).

### Task 3: `plugins/vars.py` and the plugin data dir

**Files:**
- Create: `packages/ziro-core/src/ziro/plugins/vars.py`
- Modify: `packages/ziro-core/src/ziro/plugins/installer.py` (`remove`), `packages/ziro-cli/src/ziro_cli/cli/plugin.py` (`build_parser`, `_remove`)
- Test: `tests/test_plugin_vars.py`

**Interfaces:**
- Produces (section 14, exact signatures):
  - `sanitize_plugin_id(plugin_id: str) -> str`: `re.sub(r"[^A-Za-z0-9_-]", "-", plugin_id)`.
  - `plugin_data_dir(plugin_id: str) -> Path`: `resolve_user_root() / "plugins" / "data" / sanitize_plugin_id(plugin_id)`, `mkdir(parents=True, exist_ok=True)`, returned. Private `_data_dir_path(plugin_id) -> Path` is the same path without `mkdir` (used by `installer.remove`).
  - `expand_plugin_vars(text: str, *, plugin_root: Path, plugin_id: str, project_dir: Path | None, user_config: Mapping[str, str] | None = None, allow_sensitive: bool = False, extra: Mapping[str, str] | None = None) -> str` with the semantics of Decision 16. Pattern `re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_.]*)\}")`; fast path `if "${" not in text: return text`.
  - `installer.remove(plugin_id: str, *, keep_data: bool = False) -> bool`: after the existing tree removal, `if not keep_data: d = vars._data_dir_path(plugin_id); if d.is_dir(): _rmtree(d)`.
  - CLI: `ziro plugin remove <id> [--keep-data]` (split `remove` out of the `("remove", "enable", "disable", "info")` loop in `build_parser`; `_remove` passes `keep_data=args.keep_data`).

- [x] **Step 1: Write the failing tests**

```python
# tests/test_plugin_vars.py
from pathlib import Path

from ziro.plugins.vars import expand_plugin_vars, plugin_data_dir, sanitize_plugin_id


def _x(text, root, **kw):
    return expand_plugin_vars(text, plugin_root=root, plugin_id="mk/demo", project_dir=kw.pop("project", None), **kw)


def test_sanitize_like_claude_code():
    assert sanitize_plugin_id("claude-plugins-official/telegram") == "claude-plugins-official-telegram"
    assert sanitize_plugin_id("a b@c_d") == "a-b-c_d"


def test_root_data_project_expand_with_forward_slashes(tmp_path):
    root, proj = tmp_path / "p r", tmp_path / "proj"
    out = _x("${CLAUDE_PLUGIN_ROOT}/s.sh ${CLAUDE_PLUGIN_DATA} ${CLAUDE_PROJECT_DIR}", root, project=proj)
    data = plugin_data_dir("mk/demo")
    assert out == f"{root.as_posix()}/s.sh {data.as_posix()} {proj.as_posix()}"
    assert "\\" not in out


def test_data_dir_lazy_and_under_user_root(tmp_path, monkeypatch):
    monkeypatch.setenv("ZIRO_HOME", str(tmp_path / "home"))
    d = (tmp_path / "home" / "plugins" / "data" / "mk-demo")
    assert _x("no vars here", tmp_path) == "no vars here" and not d.exists()
    _x("${CLAUDE_PLUGIN_DATA}", tmp_path)
    assert d.is_dir()


def test_unknown_and_unset_left_untouched(tmp_path):
    assert _x("${HOME} ${CLAUDE_PROJECT_DIR} ${user_config.K}", tmp_path) == "${HOME} ${CLAUDE_PROJECT_DIR} ${user_config.K}"


def test_user_config_and_extra(tmp_path):
    assert _x("${user_config.K}-${CLAUDE_SKILL_DIR}", tmp_path, user_config={"K": "v"}, extra={"CLAUDE_SKILL_DIR": "/s"}) == "v-/s"


def test_remove_deletes_data_unless_kept(tmp_path, monkeypatch):
    from ziro.plugins import installer
    from ziro.plugins.vars import _data_dir_path

    led = {"mk/demo": {"path": str(tmp_path / "tree")}, "mk/keep": {"path": str(tmp_path / "tree2")}}
    monkeypatch.setattr(installer, "_load_ledger", lambda: dict(led))
    monkeypatch.setattr(installer, "_save_ledger", lambda l: None)
    monkeypatch.setattr(installer.discovery, "reload_registry", lambda **kw: None)
    plugin_data_dir("mk/demo"); plugin_data_dir("mk/keep")
    assert installer.remove("mk/demo") and not _data_dir_path("mk/demo").exists()
    assert installer.remove("mk/keep", keep_data=True) and _data_dir_path("mk/keep").is_dir()


def test_cli_remove_keep_data_flag():
    from ziro_cli.cli.plugin import build_parser

    assert build_parser().parse_args(["remove", "mk/x", "--keep-data"]).keep_data is True
    assert build_parser().parse_args(["remove", "mk/x"]).keep_data is False
```

The patched names are the installer's real ones (verified 2026-10-18): `installer._load_ledger`, `installer._save_ledger`, and the module import `from ziro.plugins import discovery` (so `installer.discovery.reload_registry`).

- [x] **Step 2: Run** `uv run pytest tests/test_plugin_vars.py -q -p no:cacheprovider`. Expected: FAIL, `ModuleNotFoundError: No module named 'ziro.plugins.vars'`.
- [x] **Step 3: Implement** the interfaces above. Module docstring: what the three tokens mean, that unknown tokens stay, that paths are posix.
- [x] **Step 4: Run** `uv run pytest tests/test_plugin_vars.py tests/test_plugin_installer.py tests/test_plugin_cli.py -q -p no:cacheprovider`. Expected: PASS. `uv run mypy .`: `Success`.
- [x] **Step 5: Commit** `feat(plugins): path variable expansion and Ziro-owned plugin data dir` (trailer).

### Task 3b: One frontmatter splitter, `ziro/skills/frontmatter.py` (D86, Decision 34)

**Files:**
- Create: `packages/ziro-core/src/ziro/skills/frontmatter.py`
- Modify: `packages/ziro-core/src/ziro/core/agent_md.py` (`parse_agent_md_text` body becomes `return split_frontmatter(text)`, imported at module top; the docstring says it is the D86 splitter; `parse_agent_md` unchanged)
- Test: `tests/test_skill_frontmatter_split.py`

**Interfaces:**
- Produces (module imports only stdlib and yaml; PR 2 extends this module and keeps these names):
  - `split_frontmatter(text: str) -> tuple[dict[str, object], str]` (Decision 34 semantics, the current `parse_agent_md_text` body moved here verbatim).
  - `read_frontmatter(path: Path) -> tuple[dict[str, object], str]`: `split_frontmatter(path.read_text(encoding="utf-8"))`; `OSError` or `UnicodeDecodeError` gives `({}, "")`.
  - `tool_list(value: object) -> tuple[str, ...] | None`: `None` gives `None`; a `str` is split on commas and whitespace outside parentheses (`"Read Write Bash(git add:*, git status)"` gives `("Read", "Write", "Bash(git add:*, git status)")`, `"Glob, Grep"` gives `("Glob", "Grep")`); a `list` gives its `str` items stripped, empty ones dropped; anything else gives `()`.
- Consumes: nothing.

- [x] **Step 1: Write the failing tests**

```python
# tests/test_skill_frontmatter_split.py
from pathlib import Path

from ziro.skills.frontmatter import read_frontmatter, split_frontmatter, tool_list


def test_split_basic_and_leading_blank_lines():
    assert split_frontmatter("---\nname: a\ndescription: d\n---\nbody\n") == ({"name": "a", "description": "d"}, "body")
    assert split_frontmatter("\n\n---\nname: a\n---\nb") == ({"name": "a"}, "b")


def test_split_degrades_never_raises():
    assert split_frontmatter("no fence here\n") == ({}, "no fence here")
    assert split_frontmatter("---\nname: [unclosed\n---\nbody") == ({}, "body")
    assert split_frontmatter("---\n1: x\n---\nbody") == ({}, "body")
    assert split_frontmatter("---\n- a\n---\nbody") == ({}, "body")
    assert split_frontmatter("---\nname: a\nno closing fence") == ({}, "---\nname: a\nno closing fence")


def test_agent_md_uses_the_one_splitter():
    from ziro.core.agent_md import parse_agent_md_text

    for text in ("---\nname: a\n---\nb", "plain", "---\nname: [x\n---\nb"):
        assert parse_agent_md_text(text) == split_frontmatter(text)


def test_read_frontmatter_unreadable_is_empty(tmp_path: Path):
    assert read_frontmatter(tmp_path / "missing.md") == ({}, "")
    bad = tmp_path / "bad.md"
    bad.write_bytes(b"\xff\xfe\x00bad")
    assert read_frontmatter(bad) == ({}, "")
    good = tmp_path / "SKILL.md"
    good.write_text("---\nname: s\n---\nS\n", encoding="utf-8")
    assert read_frontmatter(good) == ({"name": "s"}, "S")


def test_tool_list_both_standards():
    assert tool_list("Read Write Bash(git add:*, git status)") == ("Read", "Write", "Bash(git add:*, git status)")
    assert tool_list("Glob, Grep, LS") == ("Glob", "Grep", "LS")
    assert tool_list(["Read", " Grep ", "", 3]) == ("Read", "Grep")
    assert tool_list("") == () and tool_list([]) == () and tool_list(5) == () and tool_list(None) is None
```

- [x] **Step 2: Run** `uv run pytest tests/test_skill_frontmatter_split.py -q -p no:cacheprovider`. Expected: FAIL, `ModuleNotFoundError: No module named 'ziro.skills.frontmatter'`.
- [x] **Step 3: Implement** the interfaces above. `tool_list` uses one regex over a string: `re.findall(r"[^\s,(]+(?:\([^)]*\))?", value)`. `ziro/skills/frontmatter.py` must not import `ziro.sources`, `ziro.plugins` or langchain (the skills loader and `manifest.py` import it).
- [x] **Step 4: Run** `uv run pytest tests/test_skill_frontmatter_split.py tests/test_subagent_md.py tests/test_skills_loader.py tests/test_subagent_library.py tests/test_ziro_defaults.py -q -p no:cacheprovider`. Expected: PASS (native agents and skills unchanged: `parse_agent_md_text` semantics are the splitter's). `uv run mypy .`: `Success`.
- [x] **Step 5: Real-install difference count** (read-only, outside pytest; skip with `no CC install on this server` as in Task 1): run this and record its one output line in the run log for the PR body:

```bash
uv run python - <<'PY'
import os, yaml
from pathlib import Path
from ziro.skills.frontmatter import split_frontmatter

def old(text):
    if not text.startswith("---"):
        return {}, text.strip()
    end = text.find("\n---", 3)
    if end == -1:
        return {}, text.strip()
    try:
        fm = yaml.safe_load(text[3:end]) or {}
    except yaml.YAMLError:
        fm = {}
    return (fm if isinstance(fm, dict) else {}), text[end + 4:].strip()

root = Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude") / "plugins"
diff = 0
for p in root.rglob("*.md"):
    try:
        t = p.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        continue
    diff += old(t) != split_frontmatter(t)
print("frontmatter splitter differences on the install:", diff)
PY
```

- [x] **Step 6: Commit** `feat(skills): one frontmatter splitter for skills, commands and agents (D86)` (trailer).

### Task 4: `manifest.py` core: `RawManifest`, `load_manifest`, `resolve_path`

**Files:**
- Create: `packages/ziro-core/src/ziro/plugins/manifest.py`
- Test: `tests/test_plugin_manifest.py`

**Interfaces:**
- Produces:
  - `class RawManifest(BaseModel)`: `model_config = ConfigDict(extra="allow", populate_by_name=True)`; fields `name: str | None`, `version: str | None`, `description: str | None`, `homepage: str | None`, `license: str | None`, `display_name: str | None = Field(None, alias="displayName")` (each with a `mode="before"` validator: `None` stays, a `str` stays, anything else `str(v)`), `author: str | dict[str, JsonValue] | None`, `repository: str | dict[str, JsonValue] | None` (before-validator: other types become `None`), `keywords: list[str]` (before-validator: keep `str` items of a list, else `[]`), `default_enabled: JsonValue = Field(None, alias="defaultEnabled")` (kept raw, Decision 33), and the component keys as `JsonValue = None`: `skills`, `commands`, `agents`, `hooks`, `mcp_servers` (alias `mcpServers`), `lsp_servers` (alias `lspServers`), `output_styles` (alias `outputStyles`), `workflows`, `experimental`, `settings`.
  - `COMPONENT_KEYS: tuple[str, ...] = ("skills", "commands", "agents", "hooks", "mcpServers", "lspServers", "outputStyles", "workflows", "experimental")` and `ENTRY_COMPONENT_KEYS = ("skills", "commands", "agents", "hooks", "mcpServers", "lspServers", "outputStyles")`.
  - `def component_view(manifest: RawManifest | None) -> dict[str, JsonValue]`: `manifest.model_dump(by_alias=True, exclude_none=True)` filtered to `COMPONENT_KEYS` (`{}` for `None`).
  - `load_manifest(plugin_dir: Path) -> tuple[RawManifest | None, list[str]]`: reads `plugin_dir/.claude-plugin/plugin.json`; missing: `(None, [])`; bad JSON / non-object / `ValidationError`: `(None, [note])` per Decision 8 (validation note uses `exc.errors()[0]["msg"]`). Independently, when `(plugin_dir / "plugin.json").is_file()`, append the D61 note.
  - `resolve_path(plugin_dir: Path, rel: str, *, key: str, errors: list[str]) -> Path | None` (Decision 7): non-`str` -> note, `None`. `rel in (".", "./")`: `plugin_dir` when `key == "skills"`, else the `./` note. No `./` prefix -> note. `rest = rel[2:].rstrip("/")`; empty -> `plugin_dir` for `skills`, else not-found note. `from ziro.sources.base import UnsafePathError, check_rel_path` (function-local); `check_rel_path(rest)` raising -> escapes note. `target = plugin_dir / rest`; `target.resolve()` not `is_relative_to(plugin_dir.resolve())` -> escapes note; `not target.exists()` -> not-found note. Return `target` (unresolved, so `relative_to(plugin_dir)` works for component paths). Catch `OSError` from `resolve()` as escapes.
  - Private helpers used by later tasks: `_as_list(value: JsonValue) -> list[JsonValue]` (`None` -> `[]`, list -> itself, else `[value]`); `_read_frontmatter = read_frontmatter` (module-level alias of Task 3b's `ziro.skills.frontmatter.read_frontmatter`, Decision 34; the old private copy in `adapters/import_claude_code.py` is deleted in Task 10, which re-exports this alias for any old import); `_rel(plugin_dir: Path, p: Path) -> str` = `p.relative_to(plugin_dir).as_posix()`; `_walk_md(d: Path, suffix: str) -> list[Path]` = sorted `d.rglob(f"*{suffix}")` filtered to files whose relative parts never start with `.`.

- [x] **Step 1: Write the failing tests**

```python
# tests/test_plugin_manifest.py
import json
import os
from pathlib import Path

import pytest

from ziro.plugins.manifest import RawManifest, load_manifest, resolve_path


def _w(root: Path, files: dict[str, object]) -> Path:
    for rel, content in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content if isinstance(content, str) else json.dumps(content), encoding="utf-8")
    return root


def test_load_manifest_missing_is_none(tmp_path):
    assert load_manifest(tmp_path) == (None, [])


def test_load_manifest_lenient_types(tmp_path):
    _w(tmp_path, {".claude-plugin/plugin.json": {"name": "x", "version": 1.5, "keywords": ["a", 3],
                                                  "author": {"name": "A", "email": "e"}, "displayName": "X",
                                                  "strict": False, "skills": "./s"}})
    m, errs = load_manifest(tmp_path)
    assert errs == [] and isinstance(m, RawManifest)
    assert (m.version, m.keywords, m.display_name, m.skills) == ("1.5", ["a"], "X", "./s")
    assert m.model_extra == {"strict": False}


@pytest.mark.parametrize("raw,note", [("{bad", "plugin.json is not valid JSON"), ("[1]", "plugin.json must be a JSON object")])
def test_load_manifest_bad_json_is_note(tmp_path, raw, note):
    _w(tmp_path, {".claude-plugin/plugin.json": raw})
    assert load_manifest(tmp_path) == (None, [note])


def test_root_plugin_json_note_d61(tmp_path):
    _w(tmp_path, {"plugin.json": {"name": "dotnet"}, "skills/a/SKILL.md": "x"})
    assert load_manifest(tmp_path) == (None, ["plugin.json at the plugin root is ignored; the manifest belongs in .claude-plugin/plugin.json"])


def test_resolve_path_ok_and_trailing_slash(tmp_path):
    _w(tmp_path, {"config/skills/a/SKILL.md": "x"})
    errs: list[str] = []
    assert resolve_path(tmp_path, "./config/skills/", key="skills", errors=errs) == tmp_path / "config" / "skills"
    assert resolve_path(tmp_path, ".", key="skills", errors=errs) == tmp_path and errs == []


def test_resolve_path_rejects_traversal_absolute_and_symlink(tmp_path):
    plug = tmp_path / "plug"; plug.mkdir(); (tmp_path / "outside").mkdir()
    errs: list[str] = []
    assert resolve_path(plug, "./../outside", key="agents", errors=errs) is None
    assert resolve_path(plug, "/etc", key="agents", errors=errs) is None
    assert resolve_path(plug, "commands/x.md", key="commands", errors=errs) is None
    assert resolve_path(plug, ".", key="commands", errors=errs) is None
    assert errs == ["agents path escapes plugin directory: ./../outside",
                    'agents path must start with "./": /etc',
                    'commands path must start with "./": commands/x.md',
                    'commands path must start with "./": .']
    try:
        os.symlink(tmp_path / "outside", plug / "link", target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("no symlink privilege")
    errs.clear()
    assert resolve_path(plug, "./link", key="skills", errors=errs) is None
    assert errs == ["skills path escapes plugin directory: ./link"]


def test_resolve_path_missing_and_non_string(tmp_path):
    errs: list[str] = []
    assert resolve_path(tmp_path, "./nope.md", key="agents", errors=errs) is None
    assert resolve_path(tmp_path, 3, key="agents", errors=errs) is None  # type: ignore[arg-type]
    assert errs == ["agents path not found: ./nope.md", "agents path must be a string"]
```

- [x] **Step 2: Run** `uv run pytest tests/test_plugin_manifest.py -q -p no:cacheprovider`. Expected: FAIL, `ModuleNotFoundError: No module named 'ziro.plugins.manifest'`.
- [x] **Step 3: Implement** the interfaces above. `resolve_components` is a stub raising `NotImplementedError` until Task 5 (no caller yet).
- [x] **Step 4: Run** the same command. Expected: PASS (the symlink test skips on Windows without the privilege). `uv run mypy .`: `Success`.
- [x] **Step 5: Commit** `feat(plugins): manifest loader and path rules` (trailer).

### Task 5: Skill resolution (M1 skills, X7, single-skill dirs)

**Files:**
- Modify: `packages/ziro-core/src/ziro/plugins/manifest.py` (`resolve_components`, new `_skills`)
- Test: `tests/test_plugin_manifest.py` (append)

**Interfaces:**
- Produces:
  - `resolve_components(plugin_dir: Path, manifest: RawManifest | None, *, plugin_name: str, entry: dict | None = None) -> tuple[list[PluginComponent], list[str]]` (section 14 signature). In this task: `view = component_view(manifest)`, `extra: dict[str, JsonValue] = {}` (Task 9 fills both from `entry`), then `comps = _skills(...)`; later tasks append `_agents`, `_commands`, `_hooks`, `_mcp_servers`, `_lsp_servers`, `_output_styles`, `_themes`, `_monitors`, `_workflows` in that order.
  - `_skills(plugin_dir, view, extra, plugin_name, errors) -> list[PluginComponent]`:

```python
def _skills(plugin_dir: Path, view: Mapping[str, JsonValue], extra: Mapping[str, JsonValue],
            plugin_name: str, errors: list[str]) -> list[PluginComponent]:
    from ziro.sources.base import safe_id

    dirs: list[tuple[Path, str]] = []
    if (plugin_dir / "skills").is_dir():
        dirs.append((plugin_dir / "skills", "default"))
    for raw in _as_list(view.get("skills")) + _as_list(extra.get("skills")):
        p = resolve_path(plugin_dir, raw, key="skills", errors=errors)  # type: ignore[arg-type]
        if p is None:
            continue
        if not p.is_dir():
            errors.append(f"skills path must be a directory: {raw}")
            continue
        dirs.append((p, "manifest-path"))
    declared = "skills" in view or "skills" in extra
    if not dirs and not declared and (plugin_dir / "SKILL.md").is_file():
        dirs.append((plugin_dir, "default"))  # X7: the plugin root is one skill
    root_key = plugin_dir.resolve()
    seen_dirs: set[Path] = set()
    seen_ids: set[str] = set()
    out: list[PluginComponent] = []
    for d, origin in dirs:
        if d.resolve() in seen_dirs:
            continue
        seen_dirs.add(d.resolve())
        if (d / "SKILL.md").is_file():
            cands = [(d, True)]
        else:
            cands = [(c, False) for c in sorted(d.iterdir())
                     if c.is_dir() and not c.name.startswith(".") and (c / "SKILL.md").is_file()]
        for sd, single in cands:
            fm, body = _read_frontmatter(sd / "SKILL.md")
            if sd.resolve() == root_key:
                fm_name = fm.get("name")
                sid = fm_name if isinstance(fm_name, str) and safe_id(fm_name) else plugin_name
            else:
                sid = sd.name
            if not safe_id(sid):
                errors.append(f"skill id is not usable: {sid}")
                continue
            if sid in seen_ids:
                errors.append(f'skill "{sid}" is declared more than once; the first is used')
                continue
            seen_ids.add(sid)
            out.append(PluginComponent(
                kind="skill", name=str(fm.get("name") or sid), path=_rel(plugin_dir, sd / "SKILL.md"),
                payload={"description": fm.get("description", ""), "body": body,
                         "root": _rel(plugin_dir, sd if single else d) or ".",
                         "skill_id": sid, "single": single, "origin": origin}))
    return out
```

(`Path(".").as_posix()` is `"."`, so `_rel(plugin_dir, plugin_dir)` already yields `"."`; the `or "."` is a guard.) Add `skill id is not usable: <id>` to the Decision 8 list of notes in the code docstring.

- [x] **Step 1: Write the failing tests** (append)

```python
from ziro.plugins.manifest import resolve_components


def _skills_of(root, manifest=None, name="demo"):
    from ziro.plugins.manifest import load_manifest
    if manifest is not None:
        _w(root, {".claude-plugin/plugin.json": manifest})
    comps, errs = resolve_components(root, load_manifest(root)[0], plugin_name=name)
    return {c.payload["skill_id"]: c for c in comps if c.kind == "skill"}, errs


def test_manifest_skills_add_to_default_and_dedupe(tmp_path):
    _w(tmp_path, {"skills/a/SKILL.md": "---\nname: a\n---\nA", "config/skills/b/SKILL.md": "B"})
    got, errs = _skills_of(tmp_path, {"name": "demo", "skills": ["./config/skills/", "./skills/"]})
    assert set(got) == {"a", "b"} and errs == []
    assert got["b"].payload["root"] == "config/skills" and got["b"].payload["single"] is False
    assert got["b"].payload["origin"] == "manifest-path" and got["a"].payload["origin"] == "default"


def test_declared_single_skill_dirs(tmp_path):
    _w(tmp_path, {"skills/eng/ask/SKILL.md": "x", "skills/eng/tdd/SKILL.md": "y", "skills/eng/other/SKILL.md": "z"})
    got, _ = _skills_of(tmp_path, {"name": "demo", "skills": ["./skills/eng/ask", "./skills/eng/tdd"]})
    assert set(got) == {"ask", "tdd"}  # default skills/ holds no <name>/SKILL.md, sibling "other" stays out
    assert got["ask"].payload["single"] is True and got["ask"].payload["root"] == "skills/eng/ask"
    assert got["ask"].path == "skills/eng/ask/SKILL.md"


def test_root_skill_md_x7(tmp_path):
    _w(tmp_path, {"SKILL.md": "---\nname: rooty\ndescription: d\n---\nbody"})
    got, _ = _skills_of(tmp_path)
    assert list(got) == ["rooty"] and got["rooty"].payload["root"] == "." and got["rooty"].payload["single"]


def test_root_skill_md_unsafe_name_uses_plugin_name(tmp_path):
    _w(tmp_path, {"SKILL.md": "---\nname: ../bad\n---\nbody"})
    assert list(_skills_of(tmp_path, name="pname")[0]) == ["pname"]


def test_root_skill_md_ignored_when_skills_declared_or_default(tmp_path):
    _w(tmp_path, {"SKILL.md": "r", "skills/a/SKILL.md": "a"})
    assert list(_skills_of(tmp_path)[0]) == ["a"]


def test_skills_dot_is_root(tmp_path):
    _w(tmp_path, {"SKILL.md": "---\nname: one\n---\nx"})
    assert list(_skills_of(tmp_path, {"name": "demo", "skills": "."})[0]) == ["one"]


def test_skills_path_errors(tmp_path):
    _w(tmp_path, {"f.md": "x"})
    _, errs = _skills_of(tmp_path, {"name": "demo", "skills": ["./f.md", "./missing", "../up"]})
    assert errs == ["skills path must be a directory: ./f.md", "skills path not found: ./missing",
                    'skills path must start with "./": ../up']


def test_duplicate_skill_id_first_wins(tmp_path):
    _w(tmp_path, {"skills/a/SKILL.md": "1", "more/a/SKILL.md": "2"})
    got, errs = _skills_of(tmp_path, {"name": "demo", "skills": "./more"})
    assert got["a"].path == "skills/a/SKILL.md"
    assert errs == ['skill "a" is declared more than once; the first is used']
```

- [x] **Step 2: Run** `uv run pytest tests/test_plugin_manifest.py -q -p no:cacheprovider`. Expected: FAIL, `NotImplementedError` from the `resolve_components` stub.
- [x] **Step 3: Implement** `resolve_components` (skills only so far) and `_skills` as above.
- [x] **Step 4: Run** the same command. Expected: PASS. `uv run mypy .`: `Success`.
- [x] **Step 5: Commit** `feat(plugins): manifest skills key, single-skill dirs and root SKILL.md` (trailer).

### Task 6: Agents and commands (M1, M4, D37, D39, default-folder notes)

**Files:**
- Modify: `packages/ziro-core/src/ziro/plugins/manifest.py` (new `_agents`, `_commands`, `_default_ignored`, `_allowed_tools`)
- Test: `tests/test_plugin_manifest.py` (append)

**Interfaces:**
- Produces:
  - `_default_ignored(plugin_dir: Path, folder: str, key: str, declared: list[Path], errors: list[str]) -> None`: when `(plugin_dir / folder).exists()` and no declared path resolves to that folder or inside it, append `Default {folder}/ folder is ignored because the manifest sets "{key}"`.
  - `_agents(plugin_dir, view, extra, errors)`: if `"agents"` in `view` or `extra`: each path of `_as_list(view["agents"]) + _as_list(extra["agents"])` through `resolve_path(key="agents")`; a non-file or non-`.md` -> `agents path must be a .md file: <rel>`; name `str(fm.get("name") or p.stem)`; then `_default_ignored(plugin_dir, "agents", "agents", declared, errors)`. Else default: every `_walk_md(plugin_dir / "agents", ".md")`, name `":".join([*rel.parent.parts, str(fm.get("name") or md.stem)])` where `rel = md.relative_to(plugin_dir / "agents")`. Payload `{"frontmatter": fm, "system_prompt": body, "origin": "default" | "manifest-path"}`, `path=_rel(plugin_dir, md)`.
  - `_commands(plugin_dir, view, extra, errors)`: value list `_as_list(view.get("commands")) + _as_list(extra.get("commands"))`, where a `dict` value is an object map. When the key is set anywhere: strings go through `resolve_path(key="commands")`; a file -> one command named `p.stem`; a dir -> `_walk_md(p, ".md")` named `":".join([*rel.parent.parts, md.stem])` relative to `p`; an object map -> per `name, spec`: `spec` must be a dict with exactly one of `source` / `content` (else `commands.<name>: set exactly one of "source" or "content"`); `source` -> `resolve_path(key="commands")` + `_read_frontmatter`; `content` -> `fm = {}`, `body = str(content)`; any other list item type -> `commands entries must be paths or an object map`. Then `_default_ignored(plugin_dir, "commands", "commands", declared_paths, errors)`. Else default: `_walk_md(plugin_dir / "commands", ".md")` with subfolder names. Every command payload: `{"description": str(spec.get("description") or fm.get("description") or ""), "template": body, "argument_hint": str(spec.get("argumentHint") or fm.get("argument-hint") or ""), "model": str(spec.get("model") or fm.get("model") or ""), "allowed_tools": _allowed_tools(spec.get("allowedTools") or fm.get("allowed-tools")), "disable_model_invocation": fm.get("disable-model-invocation") is True, "origin": ...}` (`spec = {}` for file commands); `path` = the file's plugin-relative posix path, or `"plugin.json"` for a `content` command. Grants: `Grant(kind="shell_exec", detail="command uses !bash")` when `"!`" in body or "```!" in body` (today's rule, moved).
  - `_allowed_tools(value: object) -> list[str]`: `list(tool_list(value) or ())` (Task 3b, D86: space-separated, comma-separated and YAML list forms).

- [x] **Step 1: Write the failing tests** (append)

```python
def _comps(root, manifest=None, name="demo", kind=None):
    from ziro.plugins.manifest import load_manifest
    if manifest is not None:
        _w(root, {".claude-plugin/plugin.json": manifest})
    comps, errs = resolve_components(root, load_manifest(root)[0], plugin_name=name)
    return [c for c in comps if kind is None or c.kind == kind], errs


def test_nested_agents_and_commands_naming(tmp_path):
    _w(tmp_path, {"agents/review/security.md": "---\nname: sec\n---\nS", "agents/plain.md": "P",
                  "agents/.drafts/x.md": "hidden", "commands/db/migrate.md": "M", "commands/top.md": "T"})
    agents, _ = _comps(tmp_path, kind="agent")
    cmds, _ = _comps(tmp_path, kind="command")
    assert sorted(a.name for a in agents) == ["plain", "review:sec"]
    assert sorted(c.name for c in cmds) == ["db:migrate", "top"]
    assert {a.payload["origin"] for a in agents} == {"default"}


def test_manifest_agents_replace_default_with_note(tmp_path):
    _w(tmp_path, {"agents/old.md": "O", "extra/review/new.md": "---\nname: n\n---\nN"})
    agents, errs = _comps(tmp_path, {"name": "demo", "agents": ["./extra/review/new.md", "./extra"]}, kind="agent")
    assert [a.name for a in agents] == ["n"]  # manifest-listed: no subfolder segments
    assert errs == ["agents path must be a .md file: ./extra",
                    'Default agents/ folder is ignored because the manifest sets "agents"']


def test_manifest_commands_dir_inside_default_has_no_note(tmp_path):
    _w(tmp_path, {"commands/review.md": "R", "commands/sub/deep.md": "D"})
    cmds, errs = _comps(tmp_path, {"name": "demo", "commands": "./commands"}, kind="command")
    assert sorted(c.name for c in cmds) == ["review", "sub:deep"] and errs == []
    assert {c.payload["origin"] for c in cmds} == {"manifest-path"}


def test_commands_object_map(tmp_path):
    _w(tmp_path, {"src/a.md": "---\ndescription: from file\nallowed-tools: Read, Grep\n---\nbody A"})
    m = {"name": "demo", "commands": {"alpha": {"source": "./src/a.md", "argumentHint": "<x>"},
                                      "beta": {"content": "inline !`ls`", "description": "B", "model": "haiku",
                                               "allowedTools": ["Bash"]},
                                      "bad": {"source": "./src/a.md", "content": "both"}}}
    cmds, errs = _comps(tmp_path, m, kind="command")
    by = {c.name: c for c in cmds}
    assert by["alpha"].payload["template"] == "body A" and by["alpha"].payload["description"] == "from file"
    assert by["alpha"].payload["argument_hint"] == "<x>" and by["alpha"].payload["allowed_tools"] == ["Read", "Grep"]
    assert by["alpha"].payload["origin"] == "manifest-map" and by["beta"].path == "plugin.json"
    assert (by["beta"].payload["model"], by["beta"].payload["allowed_tools"]) == ("haiku", ["Bash"])
    assert [g.kind for g in by["beta"].grants] == ["shell_exec"]
    assert errs == ['commands.bad: set exactly one of "source" or "content"']


def test_command_frontmatter_payload_keys(tmp_path):
    _w(tmp_path, {"commands/c.md": "---\nargument-hint: <file>\ndisable-model-invocation: true\nmodel: sonnet\n---\nX"})
    (c,), _ = _comps(tmp_path, kind="command")
    assert (c.payload["argument_hint"], c.payload["disable_model_invocation"], c.payload["model"]) == ("<file>", True, "sonnet")


def test_command_allowed_tools_space_separated_d86(tmp_path):
    _w(tmp_path, {"commands/s.md": "---\nallowed-tools: Read Write Bash(git add:*)\n---\nS"})
    (c,), _ = _comps(tmp_path, kind="command")
    assert c.payload["allowed_tools"] == ["Read", "Write", "Bash(git add:*)"]
```

- [x] **Step 2: Run** `uv run pytest tests/test_plugin_manifest.py -q -p no:cacheprovider`. Expected: FAIL, the new tests find no `agent`/`command` components (`ValueError: not enough values to unpack` and assertion errors).
- [x] **Step 3: Implement** `_agents`, `_commands`, `_default_ignored`, `_allowed_tools`; append both to `resolve_components`.
- [x] **Step 4: Run** the same command. Expected: PASS. `uv run mypy .`: `Success`.
- [x] **Step 5: Commit** `feat(plugins): manifest agents and commands, nested naming, object-map commands` (trailer).

### Task 7: Hooks and MCP servers (M1, M3, D22 refusal, `headersHelper` parse, bundles)

**Files:**
- Modify: `packages/ziro-core/src/ziro/plugins/manifest.py` (new `_hooks`, `_hook_components`, `_mcp_servers`, `_server_map`, `_load_json`)
- Test: `tests/test_plugin_manifest.py` (append)

**Interfaces:**
- Produces:
  - `_load_json(path: Path) -> tuple[JsonValue | None, bool]` (value, ok); never raises.
  - `_hook_components(event_map: Mapping[str, JsonValue], rel_path: str, origin: str) -> list[PluginComponent]`: today's `_hooks` loop body, per handler dict `h` of `entry["hooks"]`: `cmd = h.get("command") if str else ""`; payload `{"cc_event": event, "matcher": entry.get("matcher", "*"), "command": cmd, "type": h.get("type", "command"), "hook_type": h.get("type", "command"), "args": h["args"] if isinstance(h.get("args"), list) else None, "timeout": h.get("timeout"), "shell": h.get("shell"), "origin": origin, "handler": dict(h)}`; grant `shell_exec` (`detail=cmd[:60]`) when `cmd`; name `f"{event}:{cmd[:20]}"`; `path=rel_path`.
  - `_hooks(plugin_dir, view, extra, errors)`: `hooks/hooks.json` first (bad JSON -> `hooks file is not valid JSON: hooks/hooks.json`; no `hooks` object -> silently nothing, as today), then each `_as_list(view.get("hooks"))` item: `str` -> `resolve_path(key="hooks")`, skip when it resolves to the default file, JSON with a `hooks` object -> components with `origin = rel posix`, else `hooks file has no "hooks" object: <rel>`; `dict` -> inline event map, `origin="plugin.json"`, `path="plugin.json"`. Then `extra.get("hooks")`: `dict` -> its events replace (Decision 6), `origin` and `path` `"marketplace.json"`; any other non-`None` -> `hooks not yet supported in a marketplace entry`.
  - `_server_map(data: JsonValue, *, inline: bool) -> dict[str, dict] | None`: `mcpServers` wrapper dict when present; else for `inline` every dict value; else (a file) the flat map only when every value is a dict holding `command` or `url` (M3); else `None`.
  - `_mcp_servers(plugin_dir, view, extra, errors)`: ordered `servers: dict[str, tuple[dict, str]]` (cfg, origin). `.mcp.json` first (origin `.mcp.json`; bad JSON -> `mcpServers file is not valid JSON: .mcp.json`; no map -> nothing). Then items of `_as_list(view.get("mcpServers")) + _as_list(extra.get("mcpServers"))`: a `str` ending in `.mcpb` or `.dxt` or starting with `https://` -> the bundle component of Decision 32 (collected in a separate list, appended after the servers) plus `MCP bundles are not supported yet: <value>`; another `str` -> `resolve_path(key="mcpServers")` + `_load_json` + `_server_map(inline=False)` (origin = rel posix; none -> `mcpServers file has no servers: <rel>`); a `dict` -> `_server_map(inline=True)`, origin `plugin.json` (from `view`) or `marketplace.json` (from `extra`). Later name replaces earlier. Then per `(name, (cfg, origin))`: `type = str(cfg.get("type", "")).lower()`; if `type == "ws"` and (`cfg.get("headers")` or `cfg.get("headersHelper")`) -> `ws server {name}: headers are not supported`, skip; if `isinstance(cfg.get("headersHelper"), str)` and `"${user_config." in cfg["headersHelper"]` -> `mcpServers {name}: headersHelper cannot use ${{user_config.*}}`, skip; grants: `process_spawn` with today's `spawn` detail when `cfg.get("command")`, plus `Grant(kind="shell_exec", detail=f"headersHelper: {helper[:60]}")` when a helper string is set. Component `kind="mcp_server", name=name, path=origin, payload={"config": cfg, "origin": origin}`.

- [x] **Step 1: Write the failing tests** (append)

```python
def test_caveman_inline_manifest_hooks(tmp_path):
    m = {"name": "caveman", "hooks": {"SessionStart": [{"hooks": [{"type": "command", "command": "node \"${CLAUDE_PLUGIN_ROOT}/a.js\"", "timeout": 5}]}],
                                       "UserPromptSubmit": [{"hooks": [{"type": "command", "command": "node b.js"}]}]}}
    hooks, errs = _comps(tmp_path, m, kind="hook")
    assert sorted(h.payload["cc_event"] for h in hooks) == ["SessionStart", "UserPromptSubmit"] and errs == []
    assert hooks[0].path == "plugin.json" and hooks[0].payload["timeout"] == 5 and hooks[0].payload["handler"]["timeout"] == 5


def test_hooks_path_merges_after_default_and_wrapper_required(tmp_path):
    _w(tmp_path, {"hooks/hooks.json": {"hooks": {"Stop": [{"hooks": [{"type": "command", "command": "a"}]}]}},
                  "hooks/extra.json": {"hooks": {"SessionStart": [{"matcher": "startup", "hooks": [{"type": "command", "command": "b", "args": ["x"]}]}]}},
                  "hooks/flat.json": {"SessionStart": []}})
    hooks, errs = _comps(tmp_path, {"name": "p", "hooks": ["./hooks/hooks.json", "./hooks/extra.json", "./hooks/flat.json"]}, kind="hook")
    assert [(h.payload["cc_event"], h.payload["origin"]) for h in hooks] == [("Stop", "hooks/hooks.json"), ("SessionStart", "hooks/extra.json")]
    assert hooks[1].payload["args"] == ["x"] and hooks[1].payload["matcher"] == "startup"
    assert errs == ['hooks file has no "hooks" object: ./hooks/flat.json']


def test_flat_mcp_json_m3_and_non_server_object(tmp_path):
    _w(tmp_path / "a", {".mcp.json": {"playwright": {"command": "npx", "args": ["@playwright/mcp@latest"]}}})
    _w(tmp_path / "b", {".mcp.json": {"version": 1}})
    assert [c.name for c in _comps(tmp_path / "a", kind="mcp_server")[0]] == ["playwright"]
    assert _comps(tmp_path / "b", kind="mcp_server")[0] == []


def test_inline_mcp_and_later_name_wins(tmp_path):
    _w(tmp_path, {".mcp.json": {"mcpServers": {"dc": {"command": "old"}, "keep": {"url": "https://k"}}},
                  "more/mcp.json": {"mcpServers": {"dc": {"command": "mid"}}}})
    m = {"name": "p", "mcpServers": ["./more/mcp.json", {"dc": {"command": "npx", "args": ["-y", "x"]}}, "./b.mcpb"]}
    servers, errs = _comps(tmp_path, m, kind="mcp_server")
    by = {s.name: s for s in servers}
    assert by["dc"].payload["config"]["command"] == "npx" and by["dc"].payload["origin"] == "plugin.json"
    assert "keep" in by and errs == ["MCP bundles are not supported yet: ./b.mcpb"]
    assert [g.kind for g in by["dc"].grants] == ["process_spawn"]
    assert by["b"].payload == {"source": "./b.mcpb", "origin": "plugin.json"} and by["b"].grants == []  # Decision 32


def test_ws_with_headers_refused_and_helper_grant(tmp_path):
    _w(tmp_path, {".mcp.json": {"mcpServers": {
        "w": {"type": "ws", "url": "ws://h", "headers": {"A": "b"}},
        "w2": {"type": "ws", "url": "ws://h"},
        "h": {"type": "http", "url": "https://h", "headersHelper": "${CLAUDE_PLUGIN_ROOT}/auth.sh"},
        "u": {"type": "http", "url": "https://h", "headersHelper": "echo ${user_config.TOKEN}"}}}})
    servers, errs = _comps(tmp_path, kind="mcp_server")
    assert sorted(s.name for s in servers) == ["h", "w2"]
    assert "ws server w: headers are not supported" in errs
    assert "mcpServers u: headersHelper cannot use ${user_config.*}" in errs
    h = next(s for s in servers if s.name == "h")
    assert [(g.kind, g.detail) for g in h.grants] == [("shell_exec", "headersHelper: ${CLAUDE_PLUGIN_ROOT}/auth.sh")]
```

- [x] **Step 2: Run** `uv run pytest tests/test_plugin_manifest.py -q -p no:cacheprovider`. Expected: FAIL, no `hook` / `mcp_server` components yet.
- [x] **Step 3: Implement** the helpers; append `_hooks` and `_mcp_servers` to `resolve_components`.
- [x] **Step 4: Run** the same command. Expected: PASS. `uv run mypy .`: `Success`.
- [x] **Step 5: Commit** `feat(plugins): manifest hooks and mcpServers, flat .mcp.json, ws header refusal` (trailer).

### Task 8: LSP servers, output styles, themes, monitors, workflows (parse only)

**Files:**
- Modify: `packages/ziro-core/src/ziro/plugins/manifest.py` (new `_lsp_servers`, `_output_styles`, `_themes`, `_monitors`, `_workflows`)
- Test: `tests/test_plugin_manifest.py` (append)

**Interfaces:**
- Produces (Decision 26 for the rules):
  - `_lsp_servers(plugin_dir, view, extra, errors)`: `.lsp.json` (wrapper `lspServers` or flat map of dicts; bad JSON -> `lspServers file is not valid JSON: .lsp.json`), then `_as_list(view.get("lspServers")) + _as_list(extra.get("lspServers"))` items: `str` -> `resolve_path(key="lspServers")` + JSON map (origin rel posix), `dict` -> inline (origin `plugin.json` / `marketplace.json`). Later name wins. Each server, checked in this order against `LSP_KEYS: frozenset[str]` (the Decision 26 set, a module constant): the first key not in `LSP_KEYS` (sorted) -> `lspServers {name}: unknown key "{key}"`; `command` not a non-empty `str` -> `lspServers {name}: missing "command"`; `extensionToLanguage` not a non-empty dict -> `lspServers {name}: missing "extensionToLanguage"`; `transport` set and not `stdio`/`socket` -> `lspServers {name}: transport must be "stdio" or "socket"`; `diagnostics` set and not a `bool` -> `lspServers {name}: diagnostics must be a boolean`; a failing server emits no component. Grant `process_spawn` with detail `" ".join([command, *str(args)])`; component `kind="lsp_server", name=name, path=origin, payload={"config": cfg, "origin": origin}`.
  - `_output_styles(plugin_dir, view, extra, errors)`: key `outputStyles` set: each path (file `.md` or dir -> `_walk_md(d, ".md")`) via `resolve_path(key="outputStyles")`, then `_default_ignored(plugin_dir, "output-styles", "outputStyles", declared, errors)`; else default `_walk_md(plugin_dir / "output-styles", ".md")`. Component `kind="output_style", name=str(fm.get("name") or md.stem), path=rel, payload={"frontmatter": fm, "body": body, "origin": ...}`.
  - `_themes(plugin_dir, view, errors)`: `exp = view.get("experimental")`; key set when `isinstance(exp, dict) and "themes" in exp`: paths (file `.json` or dir -> sorted `*.json`) via `resolve_path(key="experimental.themes")`, then `_default_ignored(plugin_dir, "themes", "experimental.themes", declared, errors)`; else default `sorted((plugin_dir / "themes").glob("*.json"))`. Bad JSON -> `themes file is not valid JSON: <rel>`. Component `kind="theme", name=str(data.get("name") or p.stem) if dict else p.stem, path=rel, payload={"config": data, "origin": ...}`.
  - `_monitors(plugin_dir, view, errors)`: key `experimental.monitors` set: `str` -> `resolve_path(key="experimental.monitors")` + JSON list, `list` -> inline (origin `plugin.json`), then `_default_ignored(plugin_dir, "monitors", "experimental.monitors", declared, errors)`; else default `monitors/monitors.json` when it is a file. Bad JSON -> `monitors file is not valid JSON: <rel>`. Each list item `i`: dict with a non-empty `str` `command`, else `monitor entry {i} has no "command"`; name `str(item.get("name") or f"monitor-{i}")`; grant `shell_exec` (`detail=command[:60]`); component `kind="monitor", path=origin, payload={"config": item, "origin": origin}`.
  - `_workflows(plugin_dir, view, errors)`: key `workflows` set: paths (file or dir -> `_walk_md(d, ".js")`) via `resolve_path(key="workflows")`, then `_default_ignored(plugin_dir, "workflows", "workflows", declared, errors)`; else default `_walk_md(plugin_dir / "workflows", ".js")`. Component `kind="workflow", name=md.stem, path=rel, payload={"origin": ...}`. If any workflow component exists, append `workflows are not supported in Ziro` once.
- Append all five to `resolve_components` after `_mcp_servers`.

- [x] **Step 1: Write the failing tests** (append)

```python
def test_lsp_servers_inline_and_file(tmp_path):
    _w(tmp_path, {".lsp.json": {"go": {"command": "gopls", "extensionToLanguage": {".go": "go"}}, "bad": {"args": []}}})
    m = {"name": "p", "lspServers": {"pyright": {"command": "pyright-langserver", "args": ["--stdio"], "extensionToLanguage": {".py": "python"}}}}
    lsp, errs = _comps(tmp_path, m, kind="lsp_server")
    assert sorted(s.name for s in lsp) == ["go", "pyright"] and errs == ['lspServers bad: missing "command"']


def test_lsp_strict_key_set_d72(tmp_path):
    ok = {"command": "x", "extensionToLanguage": {".x": "x"}, "transport": "socket", "requestTimeout": 5,
          "startupTimeout": 1, "shutdownTimeout": 1, "restartOnCrash": False, "maxRestarts": 0, "env": {},
          "initializationOptions": {}, "settings": {}, "workspaceFolder": ".", "args": [], "diagnostics": False}
    m = {"name": "p", "lspServers": {"ok": ok, "extra": {**ok, "colour": "red"}, "noext": {"command": "x"},
                                     "tp": {**ok, "transport": "pipe"}, "dg": {**ok, "diagnostics": "no"}}}
    lsp, errs = _comps(tmp_path, m, kind="lsp_server")
    assert [s.name for s in lsp] == ["ok"]
    assert errs == ['lspServers extra: unknown key "colour"', 'lspServers noext: missing "extensionToLanguage"',
                    'lspServers tp: transport must be "stdio" or "socket"', 'lspServers dg: diagnostics must be a boolean']
    py = next(s for s in lsp if s.name == "pyright")
    assert py.payload["origin"] == "plugin.json" and [(g.kind, g.detail) for g in py.grants] == [("process_spawn", "pyright-langserver --stdio")]


def test_output_styles_default_and_replace(tmp_path):
    _w(tmp_path, {"output-styles/terse.md": "---\nname: Terse\ndescription: d\n---\nBe brief.", "styles/x.md": "X"})
    styles, _ = _comps(tmp_path, kind="output_style")
    assert [(s.name, s.payload["body"]) for s in styles] == [("Terse", "Be brief.")]
    styles, errs = _comps(tmp_path, {"name": "p", "outputStyles": "./styles"}, kind="output_style")
    assert [s.name for s in styles] == ["x"]
    assert errs == ['Default output-styles/ folder is ignored because the manifest sets "outputStyles"']


def test_themes_monitors_workflows(tmp_path):
    _w(tmp_path, {"themes/dark.json": {"name": "Dusk", "base": "dark", "overrides": {}}, "themes/broken.json": "{",
                  "monitors/monitors.json": [{"name": "tail", "command": "tail -f x"}, {"name": "nocmd"}],
                  "workflows/release.js": "//", "workflows/lib/step.js": "//"})
    comps, errs = _comps(tmp_path)
    kinds = {(c.kind, c.name) for c in comps}
    assert {("theme", "Dusk"), ("monitor", "tail"), ("workflow", "release"), ("workflow", "step")} <= kinds
    assert [g.kind for c in comps if c.kind == "monitor" for g in c.grants] == ["shell_exec"]
    assert errs == ["themes file is not valid JSON: themes/broken.json", 'monitor entry 1 has no "command"',
                    "workflows are not supported in Ziro"]


def test_experimental_monitors_inline(tmp_path):
    mons, errs = _comps(tmp_path, {"name": "p", "experimental": {"monitors": [{"command": "watch"}]}}, kind="monitor")
    assert [(m.name, m.payload["origin"]) for m in mons] == [("monitor-0", "plugin.json")] and errs == []
```

- [x] **Step 2: Run** `uv run pytest tests/test_plugin_manifest.py -q -p no:cacheprovider`. Expected: FAIL on the five new tests with assertion errors (no `lsp_server`, `output_style`, `theme`, `monitor` or `workflow` components yet, so the lists are empty).
- [x] **Step 3: Implement.**
- [x] **Step 4: Run** the same command. Expected: PASS. `uv run mypy .`: `Success`.
- [x] **Step 5: Commit** `feat(plugins): parse lspServers, output styles, themes, monitors and workflows` (trailer).

### Task 9: Marketplace entry merge (D62, spec 3.4 `strict`)

**Files:**
- Modify: `packages/ziro-core/src/ziro/plugins/manifest.py` (`resolve_components`, new `_entry_views`)
- Test: `tests/test_plugin_manifest.py` (append)

**Interfaces:**
- Produces: `_entry_views(manifest: RawManifest | None, entry: Mapping[str, object] | None, *, plugin_name: str, errors: list[str]) -> tuple[dict[str, JsonValue], dict[str, JsonValue]] | None` returning `(view, extra)` or `None` on conflict:

```python
def _entry_views(manifest, entry, *, plugin_name, errors):
    view = component_view(manifest)
    if entry is None:
        return view, {}
    e = {k: entry[k] for k in ENTRY_COMPONENT_KEYS if k in entry and entry[k] is not None}
    if manifest is None:
        return e, {}                         # no manifest: the entry is the manifest
    if entry.get("strict", True) is not False:
        return view, e                       # strict: entry components append
    if not e:
        return view, {}
    declared = {k: view[k] for k in ENTRY_COMPONENT_KEYS if k in view}
    if declared and any(declared.get(k) != e.get(k) for k in set(declared) | set(e)):
        errors.append(f"Plugin {plugin_name} has conflicting manifests")
        return None
    return {**view, **e}, {}                 # strict false: the entry defines the components
```

`resolve_components` calls it first; `None` returns `([], errors)`. `entry` values are typed `object`; cast with `cast(JsonValue, ...)` where needed for mypy.

- [x] **Step 1: Write the failing tests** (append)

```python
def _resolve(root, entry, manifest=None, name="sci"):
    from ziro.plugins.manifest import load_manifest
    if manifest is not None:
        _w(root, {".claude-plugin/plugin.json": manifest})
    return resolve_components(root, load_manifest(root)[0], plugin_name=name, entry=entry)


def test_no_manifest_entry_is_manifest_scientific_shape(tmp_path):
    _w(tmp_path, {"scientific-skills/adaptyv/SKILL.md": "a", "scientific-skills/aeon/SKILL.md": "b",
                  "scientific-skills/undeclared/SKILL.md": "c"})
    entry = {"name": "sci", "strict": False, "source": "./",
             "skills": ["./scientific-skills/adaptyv", "./scientific-skills/aeon"]}
    comps, errs = _resolve(tmp_path, entry)
    assert sorted(c.payload["skill_id"] for c in comps) == ["adaptyv", "aeon"] and errs == []


def test_strict_false_equal_copy_is_not_a_conflict(tmp_path):
    lsp = {"pyright": {"command": "pyright-langserver", "args": ["--stdio"], "extensionToLanguage": {".py": "python"}}}
    comps, errs = _resolve(tmp_path, {"name": "p", "strict": False, "lspServers": lsp},
                           manifest={"name": "p", "strict": False, "lspServers": lsp}, name="p")
    assert [c.name for c in comps] == ["pyright"] and errs == []


def test_strict_false_differing_manifest_conflicts(tmp_path):
    _w(tmp_path, {"skills/a/SKILL.md": "a"})
    comps, errs = _resolve(tmp_path, {"name": "p", "strict": False, "commands": ["./c.md"]},
                           manifest={"name": "p", "commands": ["./d.md"]}, name="p")
    assert comps == [] and errs == ["Plugin p has conflicting manifests"]


def test_strict_false_without_entry_components_uses_manifest(tmp_path):
    _w(tmp_path, {".claude/skills/x/SKILL.md": "x"})
    comps, errs = _resolve(tmp_path, {"name": "p", "strict": False, "source": "./"},
                           manifest={"name": "p", "skills": "./.claude/skills/"}, name="p")
    assert [c.payload["skill_id"] for c in comps] == ["x"] and errs == []


def test_strict_true_appends_and_replaces_hook_events(tmp_path):
    _w(tmp_path, {"commands/a.md": "A", "extra/b.md": "B",
                  "hooks/hooks.json": {"hooks": {"Stop": [{"hooks": [{"type": "command", "command": "old"}]}],
                                                 "SessionStart": [{"hooks": [{"type": "command", "command": "keep"}]}]}}})
    entry = {"name": "p", "commands": ["./extra/b.md"],
             "hooks": {"Stop": [{"hooks": [{"type": "command", "command": "new"}]}]}}
    comps, errs = _resolve(tmp_path, entry, manifest={"name": "p", "commands": ["./commands/a.md"]}, name="p")
    assert sorted(c.name for c in comps if c.kind == "command") == ["a", "b"]
    assert sorted(c.payload["command"] for c in comps if c.kind == "hook") == ["keep", "new"] and errs == []


def test_entry_hooks_path_is_refused(tmp_path):
    _, errs = _resolve(tmp_path, {"name": "p", "hooks": "./hooks/x.json"}, manifest={"name": "p"}, name="p")
    assert errs == ["hooks not yet supported in a marketplace entry"]
```

- [x] **Step 2: Run** `uv run pytest tests/test_plugin_manifest.py -q -p no:cacheprovider`. Expected: FAIL (entry ignored: scientific test finds no skills, conflict test gets components).
- [x] **Step 3: Implement** `_entry_views` and thread `view`/`extra` from it into every resolver.
- [x] **Step 4: Run** the same command. Expected: PASS. `uv run mypy .`: `Success`.
- [x] **Step 5: Commit** `feat(plugins): marketplace entry as manifest with strict rules (D62)` (trailer).

### Task 10: `import_claude_code` becomes a thin caller (M2, G10, D61, origin)

**Files:**
- Modify: `packages/ziro-core/src/ziro/plugins/adapters/import_claude_code.py` (replace the body; delete `_skills`, `_agents`, `_commands`, `_hooks`, `_mcp_servers`, `_read_frontmatter`, re-export `_read_frontmatter` from `manifest` for any old import)
- Test: `tests/test_plugins_import.py` (append)

**Interfaces:**
- Produces: `import_claude_code(plugin_dir: Path, *, source: PluginSource | None = None, scope: str = "user", entry: dict | None = None, name_hint: str | None = None, origin: PluginOrigin = "marketplace") -> Plugin`:
  - `manifest, errors = load_manifest(plugin_dir)`.
  - `name`: `manifest.name` -> `entry["name"]` (str) -> `name_hint` -> `plugin_dir.name`.
  - owner logic unchanged (`git` locator second-to-last segment, else `local`).
  - `author, author_email, author_url` from `_author(value)`: `str` -> `(value, "", "")`; `dict` -> `str` of `name`/`email`/`url` items (missing -> `""`); else `("", "", "")`. Source value: `manifest.author`, else `entry.get("author")`.
  - `homepage`: `manifest.homepage` or `str(entry["homepage"])` or `""`. When non-empty and not `_is_url(homepage)` (Decision 30): `components = []` and append `homepage is not a valid URL`; else `components, comp_errors = resolve_components(plugin_dir, manifest, plugin_name=name, entry=entry)`; `errors += comp_errors`.
  - `display_name`: entry `displayName` (str) wins, else `manifest.display_name or ""`. `default_enabled`: entry `defaultEnabled` when `bool`, else `manifest.default_enabled` when it is a `bool`, else `True` (Decision 33). `version`: `manifest.version` -> entry `version` -> `""`. `description`: manifest -> entry -> `""`. `license`, `keywords` from the manifest. `repository`: `str` as is; dict -> `str(d.get("url", ""))`.
  - `settings` (Decision 28): `_load_json(plugin_dir / "settings.json")` dict, else `manifest.settings` dict, filtered to `{"agent", "subagentStatusLine"}` with `str` values.
  - `has_bin = (plugin_dir / "bin").is_dir()`; `import_errors = errors`; `origin = origin`.
  - The module docstring says it is a thin caller over `ziro.plugins.manifest`.

- [x] **Step 1: Write the failing tests** (append)

```python
def _mk(root: Path, files: dict[str, object]) -> Path:
    for rel, content in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content if isinstance(content, str) else json.dumps(content), encoding="utf-8")
    return root


def test_author_object_and_metadata_m2(tmp_path):
    from ziro.plugins.adapters.import_claude_code import import_claude_code

    _mk(tmp_path, {".claude-plugin/plugin.json": {"name": "dc", "displayName": "Desktop Commander", "license": "MIT",
                    "keywords": ["fs"], "repository": {"type": "git", "url": "https://g/x"},
                    "author": {"name": "Ada", "email": "a@x", "url": "https://ada"}}})
    p = import_claude_code(tmp_path)
    assert (p.author, p.author_email, p.author_url) == ("Ada", "a@x", "https://ada")
    assert (p.display_name, p.license, p.keywords, p.repository) == ("Desktop Commander", "MIT", ["fs"], "https://g/x")


def test_author_missing_and_string(tmp_path):
    from ziro.plugins.adapters.import_claude_code import import_claude_code

    assert import_claude_code(_mk(tmp_path / "a", {".claude-plugin/plugin.json": {"name": "a"}})).author == ""
    assert import_claude_code(_mk(tmp_path / "b", {".claude-plugin/plugin.json": {"name": "b", "author": "bo"}})).author == "bo"


def test_bad_homepage_loads_nothing_g10(tmp_path):
    from ziro.plugins.adapters.import_claude_code import import_claude_code

    p = import_claude_code(_mk(tmp_path, {".claude-plugin/plugin.json": {"name": "x", "homepage": "not a url"},
                                          "skills/a/SKILL.md": "a"}))
    assert p.components == [] and p.import_errors == ["homepage is not a valid URL"]


def test_root_claude_md_never_loaded(tmp_path):
    from ziro.plugins.adapters.import_claude_code import import_claude_code

    p = import_claude_code(_mk(tmp_path, {"CLAUDE.md": "secret context", "skills/a/SKILL.md": "a"}))
    assert all("CLAUDE.md" not in c.path for c in p.components)
    assert all("secret context" not in str(c.payload) for c in p.components)


def test_d61_dotnet_root_plugin_json(tmp_path):
    from ziro.plugins.adapters.import_claude_code import import_claude_code

    p = import_claude_code(_mk(tmp_path / "dotnet", {"plugin.json": {"name": "dotnet", "skills": "./nowhere"},
                                                    "skills/csharp/SKILL.md": "c"}), name_hint="dotnet")
    assert [c.payload["skill_id"] for c in p.components] == ["csharp"]
    assert p.import_errors == ["plugin.json at the plugin root is ignored; the manifest belongs in .claude-plugin/plugin.json"]


def test_entry_precedence_and_origin(tmp_path):
    from ziro.plugins.adapters.import_claude_code import import_claude_code

    _mk(tmp_path, {".claude-plugin/plugin.json": {"name": "p", "version": "2.0", "displayName": "Mine"}, "bin/tool": "x",
                   "settings.json": {"agent": "p:main", "other": "x"}})
    p = import_claude_code(tmp_path, entry={"name": "p", "version": "1.0", "displayName": "Market", "defaultEnabled": False},
                           origin="claude-code")
    assert (p.version, p.display_name, p.default_enabled, p.origin) == ("2.0", "Market", False, "claude-code")
    assert p.has_bin is True and p.settings == {"agent": "p:main"}


def test_name_hint_beats_dir_name_without_manifest(tmp_path):
    from ziro.plugins.adapters.import_claude_code import import_claude_code

    assert import_claude_code(_mk(tmp_path / "1.2.0", {"SKILL.md": "x"}), name_hint="cool").name == "cool"
```

- [x] **Step 2: Run** `uv run pytest tests/test_plugins_import.py -q -p no:cacheprovider`. Expected: FAIL, `TypeError: import_claude_code() got an unexpected keyword argument 'name_hint'` and `AttributeError` on `author_email`.
- [x] **Step 3: Implement.**
- [x] **Step 4: Run** `uv run pytest tests/test_plugins_import.py tests/test_plugin_manifest.py tests/test_plugins_registry.py tests/test_plugin_installer.py tests/test_plugin_trust_consent.py -q -p no:cacheprovider`. Expected: PASS (the existing fixture `tests/fixtures/cc_plugin` still yields 1 skill, 1 agent, 1 command, 1 mcp_server, at least 1 hook). `uv run mypy .`: `Success`.
- [x] **Step 5: Commit** `refactor(plugins): import_claude_code delegates to manifest, full metadata` (trailer).

### Task 11: Discovery: relative `installPath`, marketplace entry, `<name>@skills-dir`

**Files:**
- Modify: `packages/ziro-core/src/ziro/plugins/discovery.py` (`_COMPONENT_MARKERS`, `_discover_native`, `_discover_claude_code`, `discover_plugins`; new `_load_marketplace_plugins`, `_default_skills_dirs`, `_discover_skills_dirs`)
- Test: `tests/test_plugins_discovery.py` (append)

**Interfaces:**
- Produces:
  - `_COMPONENT_MARKERS` per Decision 31.
  - `_discover_native` passes `origin="marketplace"` (explicit, same as default).
  - `_load_marketplace_plugins(path: Path) -> list[dict] | None`: JSON object with a `plugins` list -> its dict items; anything else or any error -> `None`.
  - `_discover_claude_code(cc_dir)`: `pdir = Path(install_path)`; `if not pdir.is_absolute(): pdir = (cc_dir / pdir).resolve()`; per market a cached `_load_marketplace_plugins(cc_dir / "marketplaces" / market / ".claude-plugin" / "marketplace.json")`; `entry` = first item with `item.get("name") == pname` (or `None`, also when `market` is empty); `import_claude_code(pdir, source=..., scope=scope, entry=entry, name_hint=pname or None, origin="claude-code")`.
  - `_default_skills_dirs() -> list[tuple[Path, str]]` (Decision 2), deduped by resolved path, scope `"user"` for all four (D64).
  - `_discover_skills_dirs(dirs: list[tuple[Path, str]]) -> list[Plugin]`: for each existing dir, each sorted child dir not starting with `.` that holds `.claude-plugin/plugin.json`: `import_claude_code(child, source=PluginSource(kind="local", locator=str(child)), scope=scope, origin="skills-dir")`, `plugin.id = f"skills-dir/{plugin.name}"`; one bad plugin never sinks the scan (`except Exception: continue`, as `_discover_native`).
  - `discover_plugins(*, native_roots=None, claude_code_dir=None, enabled_state=None, skills_dirs: list[Path] | None = None)`: `explicit = native_roots is not None or claude_code_dir is not None` is computed first; `skill_roots_ = [(Path(d), "user") for d in skills_dirs] if skills_dirs is not None else ([] if explicit else _default_skills_dirs())`; order of `seen.setdefault`: native, CC, skills-dir.

- [x] **Step 1: Write the failing tests** (append)

```python
def _cc_tree(cc: Path, key: str, rel_install: str, files: dict[str, object], market_entry: dict | None = None) -> Path:
    pdir = cc / rel_install
    for rel, content in files.items():
        p = pdir / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content if isinstance(content, str) else json.dumps(content), encoding="utf-8")
    (cc / "installed_plugins.json").write_text(json.dumps(
        {"version": 2, "plugins": {key: [{"scope": "user", "installPath": rel_install}]}}), encoding="utf-8")
    if market_entry is not None:
        market = key.partition("@")[2]
        mp = cc / "marketplaces" / market / ".claude-plugin" / "marketplace.json"
        mp.parent.mkdir(parents=True, exist_ok=True)
        mp.write_text(json.dumps({"name": market, "plugins": [market_entry]}), encoding="utf-8")
    return pdir


def test_relative_install_path_resolves_against_cc_dir(tmp_path, monkeypatch):
    from ziro.plugins import discovery

    monkeypatch.chdir(tmp_path)  # cwd is NOT the cc dir
    cc = tmp_path / "cc"
    _cc_tree(cc, "demo@mk", "plugins/mk/demo", {"skills/a/SKILL.md": "a"})
    (p,) = discovery.discover_plugins(native_roots=[], claude_code_dir=cc, enabled_state={})
    assert p.id == "mk/demo" and p.origin == "claude-code" and Path(p.source.locator).is_absolute()


def test_marketplace_entry_is_passed_d62(tmp_path):
    from ziro.plugins import discovery

    cc = tmp_path / "cc"
    _cc_tree(cc, "sci@mk", "plugins/mk/sci", {"s/x/SKILL.md": "x", "s/y/SKILL.md": "y"},
             market_entry={"name": "sci", "strict": False, "source": "./", "skills": ["./s/x"]})
    (p,) = discovery.discover_plugins(native_roots=[], claude_code_dir=cc, enabled_state={})
    assert [c.payload["skill_id"] for c in p.components] == ["x"] and p.import_errors == []


def test_missing_or_bad_marketplace_file_is_no_entry(tmp_path):
    from ziro.plugins import discovery

    cc = tmp_path / "cc"
    _cc_tree(cc, "p@mk", "plugins/mk/p", {"skills/a/SKILL.md": "a"})
    (cc / "marketplaces" / "mk" / ".claude-plugin").mkdir(parents=True)
    (cc / "marketplaces" / "mk" / ".claude-plugin" / "marketplace.json").write_text("{bad", encoding="utf-8")
    (p,) = discovery.discover_plugins(native_roots=[], claude_code_dir=cc, enabled_state={})
    assert len(p.components) == 1 and p.import_errors == []


def test_skills_dir_plugins_d60(tmp_path):
    from ziro.plugins import discovery

    sd = tmp_path / "skills"
    (sd / "tool" / ".claude-plugin").mkdir(parents=True)
    (sd / "tool" / ".claude-plugin" / "plugin.json").write_text(json.dumps({"name": "tool"}), encoding="utf-8")
    (sd / "tool" / "skills" / "t" ).mkdir(parents=True)
    (sd / "tool" / "skills" / "t" / "SKILL.md").write_text("t", encoding="utf-8")
    (sd / "plain-skill").mkdir()
    (sd / "plain-skill" / "SKILL.md").write_text("not a plugin", encoding="utf-8")
    ps = discovery.discover_plugins(native_roots=[], claude_code_dir=tmp_path / "nocc", enabled_state={}, skills_dirs=[sd])
    assert [(p.id, p.origin) for p in ps] == [("skills-dir/tool", "skills-dir")]


def test_explicit_injection_skips_default_skills_dirs(tmp_path, monkeypatch):
    from ziro.plugins import discovery

    monkeypatch.setattr(discovery, "_default_skills_dirs", lambda: pytest.fail("must not scan real skills dirs"))
    assert discovery.discover_plugins(native_roots=[], claude_code_dir=tmp_path / "nocc", enabled_state={}) == []


def test_native_root_skill_md_marker(tmp_path):
    from ziro.plugins import discovery

    (tmp_path / "root" / "solo").mkdir(parents=True)
    (tmp_path / "root" / "solo" / "SKILL.md").write_text("---\nname: solo\n---\nx", encoding="utf-8")
    (p,) = discovery.discover_plugins(native_roots=[tmp_path / "root"], claude_code_dir=tmp_path / "nocc", enabled_state={})
    assert [c.payload["skill_id"] for c in p.components] == ["solo"]
```

Add `import pytest` at the top of `tests/test_plugins_discovery.py` (the file does not import it today).

- [x] **Step 2: Run** `uv run pytest tests/test_plugins_discovery.py -q -p no:cacheprovider`. Expected: FAIL (`TypeError: ... unexpected keyword argument 'skills_dirs'`, the relative-path test finds no plugin).
- [x] **Step 3: Implement.**
- [x] **Step 4: Run** `uv run pytest tests/test_plugins_discovery.py tests/test_plugin_installer.py tests/test_plugin_agents.py tests/test_plugin_hooks.py tests/test_prompt_macros.py tests/test_skills_catalog.py -q -p no:cacheprovider`. Expected: PASS. `uv run mypy .`: `Success`.
- [x] **Step 5: Commit** `feat(plugins): discovery reads CC marketplace entries, relative installPath, skills-dir plugins` (trailer).

### Task 12: Skill surfacing from components and the single-skill map

**Files:**
- Modify: `packages/ziro-core/src/ziro/plugins/discovery.py` (`enabled_plugin_skill_roots`, `plugin_skill_owners`; new `_skill_entries`, `enabled_plugin_skill_dirs`), `packages/ziro-core/src/ziro/sources/defaults.py` (`ZiroDefaults`: new `_skill_dirs`, `_skill_dir`; rewrite `_skill_root`, `skill_origin`, `files`, `local_path`, `version`)
- Test: `tests/test_ziro_defaults.py` (append), `tests/test_plugin_skill_scope.py` (append)

**Interfaces:**
- Produces:
  - `discovery._skill_entries(p: Plugin) -> list[tuple[str, Path, bool]]` (`skill_id`, skill dir, single): for each `kind == "skill"` component of a plugin with a dir: `rel = Path(comp.path)`, `sid = str(comp.payload.get("skill_id") or rel.parent.name)`, `single = bool(comp.payload.get("single", False))`, dir `base / rel.parent`. Hand-built components without the new keys keep working.
  - `enabled_plugin_skill_roots() -> list[Path]`: `d.parent` of every non-single entry, first-seen order, deduped. Docstring unchanged in meaning.
  - `enabled_plugin_skill_dirs() -> dict[str, Path]`: single entries, first plugin wins (`setdefault`). `_REGISTRY is None` -> `{}` (via `_surface_plugins`).
  - `plugin_skill_owners() -> dict[str, str]`: `sid -> p.id` over every entry (single and multi), later wins (today's rule).
  - `ZiroDefaults`:

```python
    def _skill_dirs(self) -> dict[str, Path]:
        if not self.plugins:
            return {}
        try:
            from ziro.plugins import discovery

            return discovery.enabled_plugin_skill_dirs()
        except Exception:
            return {}

    def _skill_dir(self, skill_id: str) -> Path | None:
        for root in self.skill_roots():
            if (root / skill_id / "SKILL.md").is_file():
                return root / skill_id
        single = self._skill_dirs().get(skill_id)
        return single if single is not None and (single / "SKILL.md").is_file() else None

    def _skill_root(self, skill_id: str) -> Path | None:
        d = self._skill_dir(skill_id)
        return d.parent if d is not None else None
```

    `skill_origin`: `d = self._skill_dir(skill_id)`; `None` -> `("workspace", None)`; `d.parent == BUNDLED_SKILLS_DIR` -> bundled; plugin when `d.parent in discovery.enabled_plugin_skill_roots()` or `self._skill_dirs().get(skill_id) == d` (owner segment as today); else workspace. `files`: `selected: dict[str, Path]` maps id to the skill DIR (roots first, then `_skill_dirs()` entries not already selected); walking emits `"skills/" + skill_id + "/" + (Path(current) / name).relative_to(skill_dir).as_posix()`. `local_path`: `skill_dir = self._skill_dir(parts[1])`, `candidate = skill_dir.joinpath(*parts[2:])`, escape check against `skill_dir.resolve(strict=True)`. `version`: after the existing hashing, `for sid, d in sorted(self._skill_dirs().items()):` stat `d / "SKILL.md"` and `h.update(f"{sid}\0{d}\0{st.st_size}\0{st.st_mtime_ns}\0".encode())` (skip `OSError`).

- [x] **Step 1: Write the failing tests** (append to `tests/test_ziro_defaults.py`)

```python
import json


def _w(root: Path, files: dict) -> Path:
    for rel, content in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content if isinstance(content, str) else json.dumps(content), encoding="utf-8")
    return root


def _install(monkeypatch, plugin_dir: Path, pid: str = "cc/demo"):
    from ziro.plugins import discovery
    from ziro.plugins.adapters.import_claude_code import import_claude_code
    from ziro.plugins.models import PluginSource
    from ziro.plugins.registry import PluginRegistry

    p = import_claude_code(plugin_dir, source=PluginSource(kind="local", locator=str(plugin_dir)))
    p.id = pid
    reg = PluginRegistry(); reg.add(p)
    monkeypatch.setattr(discovery, "_REGISTRY", reg)
    return p


def test_single_skill_dir_surfaces_without_siblings(tmp_path, monkeypatch):
    plug = _w(tmp_path / "p", {".claude-plugin/plugin.json": {"name": "demo", "skills": ["./skills/eng/ask"]},
                               "skills/eng/ask/SKILL.md": "---\nname: ask\ndescription: d\n---\nAsk",
                               "skills/eng/ask/ref.md": "r", "skills/eng/other/SKILL.md": "---\nname: other\n---\nO"})
    _install(monkeypatch, plug)
    monkeypatch.setattr("ziro.core.paths.skill_roots", lambda: [tmp_path / "native"])
    lib = SkillLibrary([ZiroDefaults()])
    metas = {m.skill_id: m for m in lib.catalog()}
    assert set(metas) == {"ask"}
    assert (metas["ask"].origin, metas["ask"].plugin) == ("plugin", "demo")
    assert lib.ref_files("ask") == ["ref.md"] and lib.read("ask", "ref.md") == "r"


def test_native_shadows_single_dir(tmp_path, monkeypatch):
    plug = _w(tmp_path / "p", {".claude-plugin/plugin.json": {"name": "demo", "skills": ["./x/ask"]},
                               "x/ask/SKILL.md": "---\nname: plugin-ask\n---\nP"})
    _install(monkeypatch, plug)
    _skill(tmp_path / "native", "ask", "native-ask")
    monkeypatch.setattr("ziro.core.paths.skill_roots", lambda: [tmp_path / "native"])
    meta = SkillLibrary([ZiroDefaults()]).meta("ask")
    assert meta is not None and (meta.name, meta.origin) == ("native-ask", "workspace")


def test_single_dir_local_path_cannot_escape(tmp_path, monkeypatch):
    from ziro.sources import UnsafePathError

    plug = _w(tmp_path / "p", {".claude-plugin/plugin.json": {"name": "demo", "skills": ["./x/ask"]},
                               "x/ask/SKILL.md": "a", "x/secret.txt": "s"})
    _install(monkeypatch, plug)
    monkeypatch.setattr("ziro.core.paths.skill_roots", lambda: [])
    with pytest.raises(UnsafePathError):
        ZiroDefaults().local_path("skills/ask/../secret.txt")


def test_version_changes_when_single_skill_edited(tmp_path, monkeypatch):
    import os, time
    plug = _w(tmp_path / "p", {".claude-plugin/plugin.json": {"name": "demo", "skills": ["./x/ask"]}, "x/ask/SKILL.md": "a"})
    _install(monkeypatch, plug)
    monkeypatch.setattr("ziro.core.paths.skill_roots", lambda: [])
    v1 = ZiroDefaults().version()
    md = plug / "x" / "ask" / "SKILL.md"; md.write_text("changed", encoding="utf-8")
    os.utime(md, ns=(time.time_ns() + 10**9, time.time_ns() + 10**9))
    assert ZiroDefaults().version() != v1


def test_manifest_skill_root_derived_from_components(tmp_path, monkeypatch):
    from ziro.plugins import discovery

    plug = _w(tmp_path / "p", {".claude-plugin/plugin.json": {"name": "demo", "skills": "./config/skills/"},
                               "config/skills/lc/SKILL.md": "x"})
    _install(monkeypatch, plug)
    assert discovery.enabled_plugin_skill_roots() == [plug / "config" / "skills"]
    assert discovery.plugin_skill_owners() == {"lc": "cc/demo"} and discovery.enabled_plugin_skill_dirs() == {}
```

(`check_rel_path` already rejects `..`, so `test_single_dir_local_path_cannot_escape` asserts the `UnsafePathError` from that check; the resolve-based check covers a symlink inside the skill dir.)

- [x] **Step 2: Run** `uv run pytest tests/test_ziro_defaults.py -q -p no:cacheprovider`. Expected: FAIL (`ask` not in the catalog, `AttributeError: module 'ziro.plugins.discovery' has no attribute 'enabled_plugin_skill_dirs'`).
- [x] **Step 3: Implement.**
- [x] **Step 4: Run** `uv run pytest tests/test_ziro_defaults.py tests/test_plugin_skill_scope.py tests/test_plugins_discovery.py tests/test_skills_catalog_sources.py tests/test_skill_tools_late_binding.py tests/test_skills_loader.py tests/test_skills_catalog.py tests/test_rag_tools.py tests/test_embeddable_sources_golden.py -q -p no:cacheprovider`. Expected: PASS. `uv run mypy .`: `Success`.
- [x] **Step 5: Commit** `feat(plugins): surface manifest skill roots and single-skill dirs through ZiroDefaults` (trailer).

### Task 13: Variable expansion at the Markdown read sites (V1)

**Files:**
- Modify: `packages/ziro-core/src/ziro/plugins/discovery.py` (new `expand_for_plugin`, `expand_plugin_agent_body`; `enabled_plugin_command_specs`), `packages/ziro-core/src/ziro/sources/defaults.py` (`ZiroDefaults.read`, new `_expand_plugin_skill`), `packages/ziro-core/src/ziro/sources/subagents.py` (`SubagentLibrary.profile`)
- Test: `tests/test_plugin_vars_read_sites.py`

**Interfaces:**
- Produces:
  - `discovery.expand_for_plugin(text: str, plugin_id: str) -> str`: fast path when `"${" not in text`; the plugin from `_surface_plugins()` by id and its `_plugin_dir`; missing -> `text`; else `expand_plugin_vars(text, plugin_root=base, plugin_id=plugin_id, project_dir=resolve_workspace_root())`. Any exception -> `text` (never raises).
  - `discovery.expand_plugin_agent_body(agent_id: str, body: str) -> str`: owner from `plugin_subagent_owners()`, then `expand_for_plugin`.
  - `enabled_plugin_command_specs`: `template = expand_for_plugin(_strip_shell_blocks(...), p.id)`.
  - `ZiroDefaults.read(path)`: after reading, when `parts[0] == "skills" and len(parts) == 3 and parts[2] == "SKILL.md"`, `text = self._expand_plugin_skill(parts[1], text)`, where `_expand_plugin_skill` returns `text` unless `self.plugins`, `"${" in text`, `self.skill_origin(skill_id)[0] == "plugin"` and an owner exists in `discovery.plugin_skill_owners()`; then `discovery.expand_for_plugin(text, owner)`; any exception -> `text`.
  - `SubagentLibrary.profile`: the `if path is not None:` branch becomes Decision 13 (plugin-origin entries build an expanded `AgentDefinition`; native entries unchanged).

- [x] **Step 1: Write the failing tests**

```python
# tests/test_plugin_vars_read_sites.py
import json
from pathlib import Path

from ziro.sources import SkillLibrary, SubagentLibrary, ZiroDefaults


def _w(root: Path, files: dict) -> Path:
    for rel, content in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content if isinstance(content, str) else json.dumps(content), encoding="utf-8")
    return root


def _install(monkeypatch, plugin_dir: Path, pid: str = "cc/demo"):
    from ziro.plugins import discovery
    from ziro.plugins.adapters.import_claude_code import import_claude_code
    from ziro.plugins.models import PluginSource
    from ziro.plugins.registry import PluginRegistry

    p = import_claude_code(plugin_dir, source=PluginSource(kind="local", locator=str(plugin_dir)))
    p.id = pid
    reg = PluginRegistry(); reg.add(p)
    monkeypatch.setattr(discovery, "_REGISTRY", reg)
    return p


def test_plugin_skill_body_expanded_everywhere(tmp_path, monkeypatch):
    plug = _w(tmp_path / "p", {"skills/s/SKILL.md": "---\nname: s\n---\nRun ${CLAUDE_PLUGIN_ROOT}/run.py in ${CLAUDE_PROJECT_DIR} ${UNKNOWN}",
                               "skills/s/ref.md": "${CLAUDE_PLUGIN_ROOT} stays"})
    _install(monkeypatch, plug)
    monkeypatch.setattr("ziro.core.paths.skill_roots", lambda: [])
    monkeypatch.setenv("ZIRO_WORKSPACE", str(tmp_path / "ws"))
    lib = SkillLibrary([ZiroDefaults()])
    body = lib.read("s", "SKILL.md")
    assert f"Run {plug.as_posix()}/run.py in {(tmp_path / 'ws').resolve().as_posix()} ${{UNKNOWN}}" in body
    assert lib.read("s", "ref.md") == "${CLAUDE_PLUGIN_ROOT} stays"
    assert plug.as_posix() in lib.search("run", 1)[0].text  # the BM25 index holds the expanded body


def test_native_skill_not_expanded(tmp_path, monkeypatch):
    native = _w(tmp_path / "native", {"s/SKILL.md": "---\nname: s\n---\n${CLAUDE_PLUGIN_ROOT}"})
    plug = _w(tmp_path / "p", {"skills/s/SKILL.md": "---\nname: s\n---\nplugin copy"})
    _install(monkeypatch, plug)  # owner map holds "s", but the native copy wins
    monkeypatch.setattr("ziro.core.paths.skill_roots", lambda: [native])
    assert SkillLibrary([ZiroDefaults()]).read("s", "SKILL.md").endswith("${CLAUDE_PLUGIN_ROOT}")


def test_plugin_agent_persona_expanded(tmp_path, monkeypatch):
    plug = _w(tmp_path / "p", {"agents/rev.md": "---\nname: rev\ndescription: d\n---\nUse ${CLAUDE_PLUGIN_ROOT}/x"})
    _install(monkeypatch, plug)
    prof = SubagentLibrary([ZiroDefaults()]).profile("demo:rev")
    assert prof.load_agent_config().system_prompt == f"Use {plug.as_posix()}/x"


def test_plugin_command_template_expanded(tmp_path, monkeypatch):
    from ziro.plugins import discovery

    plug = _w(tmp_path / "p", {"commands/go.md": "---\ndescription: d\n---\nbash ${CLAUDE_PLUGIN_ROOT}/go.sh $ARGUMENTS"})
    _install(monkeypatch, plug)
    (spec,) = discovery.enabled_plugin_command_specs()
    assert spec[0] == "demo:go" and spec[1] == f"bash {plug.as_posix()}/go.sh $ARGUMENTS"
```


- [x] **Step 2: Run** `uv run pytest tests/test_plugin_vars_read_sites.py -q -p no:cacheprovider`. Expected: FAIL, the literal `${CLAUDE_PLUGIN_ROOT}` is returned.
- [x] **Step 3: Implement.**
- [x] **Step 4: Run** `uv run pytest tests/test_plugin_vars_read_sites.py tests/test_ziro_defaults.py tests/test_subagent_sources.py tests/test_plugin_agents.py tests/test_prompt_macros.py tests/test_plugin_macro_gate.py tests/test_embeddable_sources_golden.py -q -p no:cacheprovider`. Expected: PASS. `uv run mypy .`: `Success`.
- [x] **Step 5: Commit** `feat(plugins): expand plugin path variables in skill, agent and command bodies` (trailer).

### Task 14: MCP translation: variables, headers, `ws`, helper gating (V2, D22, V5 surface side)

**Files:**
- Modify: `packages/ziro-core/src/ziro/plugins/discovery.py` (`_cc_mcp_to_server`, `enabled_plugin_mcp_servers`; new `plugin_runtime_notes`)
- Test: `tests/test_plugin_mcp_translate.py`

**Interfaces:**
- Produces:
  - `_cc_mcp_to_server(cfg: dict, *, name: str, plugin_root: Path, plugin_id: str, allow_helper: bool = False) -> dict | None`. `_x(v) = expand_plugin_vars(v, plugin_root=plugin_root, plugin_id=plugin_id, project_dir=resolve_workspace_root())`. Stdio (`cfg.get("command")`): `{"transport": "stdio", "command": _x(str(command)), "args": [_x(str(a)) for a in args] if list else [], "env": {**{str(k): _x(str(v)) for k, v in env.items()} if dict else {}, "CLAUDE_PLUGIN_ROOT": plugin_root.as_posix(), "CLAUDE_PLUGIN_DATA": plugin_data_dir(plugin_id).as_posix()}}`. Remote (`url` is a non-empty `str`): `t = str(cfg.get("type", "")).lower()`; `headers = {str(k): _x(str(v)) for k, v in cfg["headers"].items()}` when a dict; `t == "ws"`: `None` when `headers` or `cfg.get("headersHelper")`, else `{"transport": "websocket", "url": _x(url)}`; otherwise `{"transport": "sse" if t == "sse" else "streamable_http", "url": _x(url)}` plus `"headers": headers` when non-empty, plus, when `allow_helper` and `headersHelper` is a non-blank `str`: `"headers_helper": _x(helper)`, `"headers_helper_cwd": str(plugin_root)`, `"headers_helper_server": name`. Anything else: `None`.
  - `enabled_plugin_mcp_servers`: for each component, `cfg = comp.payload.get("config", {})`; `has_helper = isinstance(cfg.get("headersHelper"), str) and bool(cfg["headersHelper"].strip())`; `allow_helper = has_helper and trust.plugin_dangerous_allowed(p.id, base, headless=headless)`; `server = _cc_mcp_to_server(cfg, name=comp.name, plugin_root=base, plugin_id=p.id, allow_helper=allow_helper)`; the `process_spawn` gate is unchanged.
  - `plugin_runtime_notes(plugin: Plugin, *, headless: bool = False) -> list[str]`: `["headersHelper not run (plugin not trusted)"]` when any mcp component has a helper and `not trust.plugin_dangerous_allowed(plugin.id, base, headless=headless)`; else `[]`. Never raises (no dir -> `[]`).

- [x] **Step 1: Write the failing tests**

```python
# tests/test_plugin_mcp_translate.py
import asyncio
import json
from pathlib import Path

import ziro.plugins.discovery as disc
from ziro.plugins.models import Plugin, PluginComponent, PluginSource
from ziro.plugins.registry import PluginRegistry


def _plug(tmp_path: Path, servers: dict, pid: str = "claude-plugins-official/telegram") -> Plugin:
    root = tmp_path / "plug"
    root.mkdir(exist_ok=True)
    comps = [PluginComponent(kind="mcp_server", name=n, path=".mcp.json", payload={"config": c}) for n, c in servers.items()]
    return Plugin(id=pid, name=pid.rsplit("/", 1)[-1], source=PluginSource(kind="local", locator=str(root)), components=comps)


def test_telegram_args_and_env_expanded(tmp_path):
    root = tmp_path / "plug"; root.mkdir()
    cfg = {"command": "bun", "args": ["run", "--cwd", "${CLAUDE_PLUGIN_ROOT}", "start"], "env": {"X": "${CLAUDE_PLUGIN_DATA}/c"}}
    s = disc._cc_mcp_to_server(cfg, name="telegram", plugin_root=root, plugin_id="mk/telegram")
    assert s["args"] == ["run", "--cwd", root.as_posix(), "start"]
    assert s["env"]["CLAUDE_PLUGIN_ROOT"] == root.as_posix() and s["env"]["X"].endswith("/plugins/data/mk-telegram/c")


def test_remote_headers_carried_and_ws_mapping(tmp_path):
    root = tmp_path
    http = disc._cc_mcp_to_server({"type": "http", "url": "https://h/${CLAUDE_PLUGIN_ROOT}", "headers": {"A": "b"}},
                                  name="h", plugin_root=root, plugin_id="m/p")
    assert http == {"transport": "streamable_http", "url": f"https://h/{root.as_posix()}", "headers": {"A": "b"}}
    assert disc._cc_mcp_to_server({"type": "sse", "url": "https://s"}, name="s", plugin_root=root, plugin_id="m/p")["transport"] == "sse"
    assert disc._cc_mcp_to_server({"type": "ws", "url": "ws://w"}, name="w", plugin_root=root, plugin_id="m/p") == {"transport": "websocket", "url": "ws://w"}
    assert disc._cc_mcp_to_server({"type": "ws", "url": "ws://w", "headers": {"A": "b"}}, name="w", plugin_root=root, plugin_id="m/p") is None


def test_ws_connection_dict_builds(tmp_path):
    from ziro.tools.mcp_client import _build_connection

    conn = asyncio.run(_build_connection({"transport": "websocket", "url": "ws://127.0.0.1:1/mcp"}))
    assert conn == {"transport": "websocket", "url": "ws://127.0.0.1:1/mcp"}


def test_helper_only_when_trusted(tmp_path, monkeypatch):
    from ziro.core import trust

    p = _plug(tmp_path, {"api": {"type": "http", "url": "https://h", "headers": {"S": "1"},
                                  "headersHelper": "${CLAUDE_PLUGIN_ROOT}/auth.sh"}}, pid="mk/api")
    reg = PluginRegistry(); reg.add(p)
    monkeypatch.setattr(disc, "_REGISTRY", reg)
    monkeypatch.delenv("ZIRO_STRICT_SECURITY", raising=False)
    untrusted = disc.enabled_plugin_mcp_servers(active_ids={"mk/api"})["api:api"]
    assert "headers_helper" not in untrusted and untrusted["headers"] == {"S": "1"}
    assert disc.plugin_runtime_notes(p) == ["headersHelper not run (plugin not trusted)"]
    trust.record_plugin_trust("mk/api", Path(p.source.locator))
    trusted = disc.enabled_plugin_mcp_servers(active_ids={"mk/api"})["api:api"]
    root = Path(p.source.locator)
    assert trusted["headers_helper"] == f"{root.as_posix()}/auth.sh" and trusted["headers_helper_cwd"] == str(root)
    assert trusted["headers_helper_server"] == "api" and disc.plugin_runtime_notes(p) == []
    assert "headers_helper" not in disc.enabled_plugin_mcp_servers(headless=True, active_ids={"mk/api"})["api:api"]
    monkeypatch.setenv("ZIRO_STRICT_SECURITY", "1")
    assert "headers_helper" not in disc.enabled_plugin_mcp_servers(active_ids={"mk/api"})["api:api"]
```

- [x] **Step 2: Run** `uv run pytest tests/test_plugin_mcp_translate.py -q -p no:cacheprovider`. Expected: FAIL, `TypeError: _cc_mcp_to_server() got an unexpected keyword argument 'name'` and `AttributeError: ... 'plugin_runtime_notes'`. (`test_ws_connection_dict_builds` passes already; it pins that the existing websocket branch needs no change.)
- [x] **Step 3: Implement.**
- [x] **Step 4: Run** `uv run pytest tests/test_plugin_mcp_translate.py tests/test_plugin_mcp_scope.py tests/test_plugins_discovery.py tests/test_runner_thread_plugin_mcp.py tests/test_session_thread_plugin_mcp.py -q -p no:cacheprovider`. Expected: PASS. `uv run mypy .`: `Success`.
- [x] **Step 5: Commit** `feat(plugins): expand variables and carry headers in plugin MCP servers, map ws` (trailer).

### Task 15: `headersHelper` runtime and the 401/403 retry (V5, D31, D52)

**Files:**
- Modify: `packages/ziro-core/src/ziro/tools/mcp_client.py` (new `HeadersHelperError`, `_HELPER_TIMEOUT_S`, `_SECRET_ENV`, `_run_headers_helper`; `_build_connection`)
- Test: `tests/test_mcp_headers_helper.py`

**Interfaces:**
- Produces:
  - `class HeadersHelperError(ValueError)`; `_HELPER_TIMEOUT_S = 10.0`; `_SECRET_ENV = re.compile(r"TOKEN|SECRET|PASSWORD|KEY|AUTH", re.IGNORECASE)`.
  - `async def _run_headers_helper(cfg: Mapping[str, object]) -> dict[str, str]` per Decision 20. Error messages (never containing helper output): `headersHelper timed out after 10s` (the configured value, formatted `{_HELPER_TIMEOUT_S:g}s`), `headersHelper failed to start: <exc>`, `headersHelper exited with code <n>`, `headersHelper output is not valid JSON`, `headersHelper must print a JSON object of string values`.
  - `_build_connection`: after the sse / streamable_http dicts are built and before the OAuth overlay, `if cfg.get("headers_helper") and transport in ("sse", "streamable_http"):` merge `await _run_headers_helper(cfg)` over `conn["headers"]` and set `helper_auth = any(k.lower() == "authorization" for k in extra)`; the OAuth block runs only when `not helper_auth`. Docstring adds one sentence on the helper.
  - No change to `mcp_manager.py` (Decision 21).

- [x] **Step 1: Write the failing tests**

```python
# tests/test_mcp_headers_helper.py
import asyncio
import contextlib
import sys
from pathlib import Path

import pytest
from langchain_core.tools import StructuredTool

from ziro.tools import mcp_client
from ziro.tools.mcp_client import HeadersHelperError, _build_connection, _run_headers_helper


def _script(tmp_path: Path, body: str) -> str:
    f = tmp_path / "helper.py"
    f.write_text(body, encoding="utf-8")
    return f'"{sys.executable}" "{f}"'


def _cfg(cmd: str, tmp_path: Path, **kw) -> dict:
    return {"transport": "streamable_http", "url": "https://h/mcp", "headers": {"X-Static": "s", "X-Both": "static"},
            "headers_helper": cmd, "headers_helper_cwd": str(tmp_path), "headers_helper_server": "api", **kw}


def test_helper_headers_override_static(tmp_path):
    cmd = _script(tmp_path, "import json; print(json.dumps({'X-Both': 'helper', 'X-New': 'n'}))")
    conn = asyncio.run(_build_connection(_cfg(cmd, tmp_path)))
    assert conn["headers"] == {"X-Static": "s", "X-Both": "helper", "X-New": "n"}


def test_helper_authorization_skips_oauth(tmp_path, monkeypatch):
    cmd = _script(tmp_path, "import json; print(json.dumps({'Authorization': 'Bearer h'}))")
    monkeypatch.setattr("ziro.tools.oauth.OAuthBroker", lambda *a, **k: pytest.fail("OAuth must not run"))
    cfg = _cfg(cmd, tmp_path, auth={"type": "oauth", "client_id": "c", "discovery_url": "https://h/.well-known"})
    assert asyncio.run(_build_connection(cfg))["headers"]["Authorization"] == "Bearer h"


def test_helper_env_stripped_and_named(tmp_path, monkeypatch):
    monkeypatch.setenv("MY_API_TOKEN", "secret"); monkeypatch.setenv("PLAIN_VAR", "v")
    cmd = _script(tmp_path, "import json, os; print(json.dumps({'tok': str('MY_API_TOKEN' in os.environ), 'plain': os.environ.get('PLAIN_VAR', ''),"
                            " 'name': os.environ['CLAUDE_CODE_MCP_SERVER_NAME'], 'url': os.environ['CLAUDE_CODE_MCP_SERVER_URL'],"
                            " 'root': os.environ['CLAUDE_PLUGIN_ROOT'], 'cwd': os.getcwd()}))")
    out = asyncio.run(_run_headers_helper(_cfg(cmd, tmp_path)))
    assert (out["tok"], out["plain"], out["name"], out["url"]) == ("False", "v", "api", "https://h/mcp")
    assert Path(out["root"]) == tmp_path and Path(out["cwd"]).resolve() == tmp_path.resolve()


@pytest.mark.parametrize("body,msg", [
    ("print('not json')", "not valid JSON"),
    ("import json; print(json.dumps({'A': 1}))", "JSON object of string values"),
    ("import sys; sys.exit(3)", "exited with code 3"),
    ("import time; time.sleep(5)", "timed out"),
])
def test_helper_failures_fail_closed(tmp_path, monkeypatch, body, msg):
    monkeypatch.setattr(mcp_client, "_HELPER_TIMEOUT_S", 0.5)
    with pytest.raises(HeadersHelperError, match=msg):
        asyncio.run(_build_connection(_cfg(_script(tmp_path, body), tmp_path)))


def test_failed_helper_server_is_error_not_connected(tmp_path, monkeypatch):
    from ziro.tools.mcp_manager import McpManager
    from ziro.tools.registry import ToolRegistry

    monkeypatch.setattr(mcp_client, "_HELPER_TIMEOUT_S", 0.5)
    cfg = {"servers": {"p:s": _cfg(_script(tmp_path, "import sys; sys.exit(1)"), tmp_path)}}
    st = asyncio.run(McpManager(ToolRegistry(), cfg).connect("p:s"))
    assert st.state == "error" and st.tool_count == 0


def test_auth_failure_reruns_helper_and_retries_once_d52(tmp_path, monkeypatch):
    from ziro.tools.mcp_manager import McpManager
    from ziro.tools.registry import ToolRegistry

    calls = {"helper": 0}
    seen: list[str] = []

    async def fake_helper(cfg):
        calls["helper"] += 1
        return {"Authorization": f"Bearer t{calls['helper']}"}

    class _Client:
        def __init__(self, conns):
            seen.append(conns["p:s"]["headers"]["Authorization"])

        @contextlib.asynccontextmanager
        async def session(self, name, *, auto_initialize=True):
            yield object()

    def _tool():
        async def _call(**kw):
            if seen[-1] == "Bearer t1":
                raise RuntimeError("HTTP 401 Unauthorized")
            return "ok"
        return StructuredTool(name="read", description="read", coroutine=_call,
                              args_schema={"type": "object", "properties": {"query": {"type": "string"}}})

    async def fake_load(session, *, server_name=None, **kw):
        return [_tool()]

    monkeypatch.setattr(mcp_client, "_run_headers_helper", fake_helper)
    monkeypatch.setattr(McpManager, "_build_client", lambda self, conns: _Client(conns))
    monkeypatch.setattr("langchain_mcp_adapters.tools.load_mcp_tools", fake_load)
    reg = ToolRegistry()
    mgr = McpManager(reg, {"servers": {"p:s": {"transport": "streamable_http", "url": "https://h", "headers_helper": "x"}}})

    async def scenario():
        await mgr.connect("p:s")
        out = await reg.get(["p:s:read"])[0].ainvoke({"type": "tool_call", "name": "read", "id": "1", "args": {"query": "q"}})
        await mgr.aclose()
        return out

    assert asyncio.run(scenario()).content == "ok"
    assert calls["helper"] == 2 and seen == ["Bearer t1", "Bearer t2"]
```

- [x] **Step 2: Run** `uv run pytest tests/test_mcp_headers_helper.py -q -p no:cacheprovider`. Expected: FAIL, `ImportError: cannot import name 'HeadersHelperError'`.
- [x] **Step 3: Implement.** Imports added to `mcp_client.py`: `json`, `re`, `subprocess`, `from collections.abc import Mapping`. Run the subprocess with `asyncio.to_thread`; never log `proc.stdout` or `proc.stderr`.
- [x] **Step 4: Run** `uv run pytest tests/test_mcp_headers_helper.py tests/test_mcp_client.py tests/test_mcp_manager.py tests/test_mcp_oauth.py tests/test_mcp_loader.py -q -p no:cacheprovider`. Expected: PASS. `uv run mypy .`: `Success`.
- [x] **Step 5: Commit** `feat(mcp): run trusted plugin headersHelper at connect, fail closed (D31, D52)` (trailer).

### Task 16: Notes and display names in the UI and CLI (M2, M6)

**Files:**
- Modify: `packages/ziro-cli/src/ziro_cli/commands/builtins.py` (`_plugins_info`), `packages/ziro-cli/src/ziro_cli/cli/plugin.py` (`_info`, `_list`), `packages/ziro-cli/src/ziro_cli/tui/plugin_panel.py` (`_row_cells`, abbreviations)
- Test: `tests/test_plugin_info_notes.py`

**Interfaces:**
- Produces:
  - Both info commands: `m = build_consent_manifest(plugin)`; `m = dataclasses.replace(m, notes=[*m.notes, *discovery.plugin_runtime_notes(plugin)])`; render. In `_plugins_info` the rendered text goes through `rich.markup.escape` before `console.print` (notes may hold `[` from user content).
  - `_list`: line `f"  {state} {label}{version}  {comp}"` where `label = f"{p.id} ({p.display_name})" if p.display_name and p.display_name != p.name else p.id`.
  - `PluginPanel._row_cells`: first cell uses the same `label` rule; `abbr` adds `"lsp_server": "lsp", "output_style": "sty", "monitor": "mon", "theme": "thm", "workflow": "wf"`.

- [x] **Step 1: Write the failing tests**

```python
# tests/test_plugin_info_notes.py
from pathlib import Path

import ziro.plugins.discovery as disc
from ziro.plugins.models import Plugin, PluginComponent, PluginSource
from ziro.plugins.registry import PluginRegistry


def _reg(monkeypatch, p: Plugin) -> None:
    reg = PluginRegistry(); reg.add(p)
    monkeypatch.setattr(disc, "_REGISTRY", reg)


def _plugin(tmp_path: Path) -> Plugin:
    root = tmp_path / "p"; root.mkdir()
    return Plugin(id="mk/api", name="api", display_name="Api Tools", source=PluginSource(kind="local", locator=str(root)),
                  import_errors=["agents path not found: ./a.md"],
                  components=[PluginComponent(kind="mcp_server", name="s", path=".mcp.json",
                                              payload={"config": {"type": "http", "url": "https://h", "headersHelper": "x"}})])


def test_cli_info_prints_import_and_runtime_notes(tmp_path, monkeypatch, capsys):
    from ziro_cli.cli.plugin import run

    _reg(monkeypatch, _plugin(tmp_path))
    assert run(["info", "mk/api"]) == 0
    out = capsys.readouterr().out
    assert "- agents path not found: ./a.md" in out and "- headersHelper not run (plugin not trusted)" in out


def test_cli_list_shows_display_name(tmp_path, monkeypatch, capsys):
    from ziro_cli.cli.plugin import run

    _reg(monkeypatch, _plugin(tmp_path))
    run(["list"])
    assert "mk/api (Api Tools)" in capsys.readouterr().out


def test_slash_info_prints_notes(tmp_path, monkeypatch):
    from io import StringIO

    from rich.console import Console

    from ziro_cli.commands import builtins

    _reg(monkeypatch, _plugin(tmp_path))
    buf = StringIO()
    builtins._plugins_info(object(), "mk/api", Console(file=buf, width=200))  # type: ignore[arg-type]
    assert "agents path not found: ./a.md" in buf.getvalue()
```

If `_plugins_info` dereferences `session` attributes, pass a `types.SimpleNamespace()` instead of `object()`; it reads none today.

- [x] **Step 2: Run** `uv run pytest tests/test_plugin_info_notes.py -q -p no:cacheprovider`. Expected: FAIL (no notes printed, no display name in `list`).
- [x] **Step 3: Implement.**
- [x] **Step 4: Run** `uv run pytest tests/test_plugin_info_notes.py tests/test_plugin_cli.py tests/test_plugin_panel.py tests/test_plugin_panel_thread_state.py tests/test_plugins_command_thread_scope.py -q -p no:cacheprovider`. Expected: PASS. `uv run mypy .`: `Success`.
- [x] **Step 5: Commit** `feat(plugins): show import notes and display names in /plugins info, ziro plugin, panel` (trailer).

### Task 17: Real-plugin shapes, end to end through discovery (hermetic)

**Files:**
- Create: `tests/test_plugin_cc_shapes.py`

**Interfaces:**
- Consumes: `discovery.discover_plugins(native_roots=[], claude_code_dir=<tmp cc dir>, enabled_state={}, skills_dirs=[])` and everything from Tasks 4 to 15.
- Each fixture copies the SHAPE (file layout, manifest keys, entry keys) of a real plugin, with stub bodies: scientific-skills (no manifest, `strict: false` entry with a `skills` list), dotnet (root `plugin.json`, default `skills/`), mattpocock-skills (manifest list of single-skill dirs under category folders, undeclared siblings, author object), caveman (inline manifest hooks, no `hooks/`), ponytail (manifest `hooks` path to a non-default file), playwright (flat `.mcp.json`), telegram (`${CLAUDE_PLUGIN_ROOT}` in stdio args), desktop-commander (`displayName`, `skills: "./skills/"`, inline `mcpServers`), pyright-lsp (`strict: false` entry plus the CC-written copy in `plugin.json`), open-code-review (`commands: "./commands"`).

- [x] **Step 1: Write the test**

```python
# tests/test_plugin_cc_shapes.py
"""Discovery over a tmp Claude Code install whose plugins copy the shapes of real ones."""
import json
from pathlib import Path

import pytest


def _write(root: Path, files: dict[str, object]) -> None:
    for rel, content in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content if isinstance(content, str) else json.dumps(content), encoding="utf-8")


LSP = {"pyright": {"command": "pyright-langserver", "args": ["--stdio"], "extensionToLanguage": {".py": "python"}}}
SKILL = "---\nname: {n}\ndescription: d\n---\nbody\n"

PLUGINS: dict[str, tuple[str, dict[str, object]]] = {
    "scientific-skills@claude-scientific-skills": ("plugins/sci", {
        ".claude-plugin/marketplace.json": {"name": "claude-scientific-skills", "plugins": []},
        "scientific-skills/adaptyv/SKILL.md": SKILL.format(n="adaptyv"),
        "scientific-skills/aeon/SKILL.md": SKILL.format(n="aeon"),
        "scientific-skills/undeclared/SKILL.md": SKILL.format(n="undeclared")}),
    "dotnet@dotnet-agent-skills": ("plugins/dotnet", {
        "plugin.json": {"name": "dotnet", "skills": "./nowhere"}, "skills/csharp/SKILL.md": SKILL.format(n="csharp")}),
    "mattpocock-skills@claude-plugins-official": ("plugins/matt", {
        ".claude-plugin/plugin.json": {"name": "mattpocock-skills", "author": {"name": "Matt", "url": "https://m"},
                                       "skills": ["./skills/engineering/tdd", "./skills/productivity/grill-me"]},
        "skills/engineering/tdd/SKILL.md": SKILL.format(n="tdd"), "skills/engineering/README.md": "x",
        "skills/productivity/grill-me/SKILL.md": SKILL.format(n="grill-me"),
        "skills/deprecated/old/SKILL.md": SKILL.format(n="old")}),
    "caveman@caveman": ("plugins/caveman", {
        ".claude-plugin/plugin.json": {"name": "caveman", "hooks": {
            "SessionStart": [{"hooks": [{"type": "command", "command": "node \"${CLAUDE_PLUGIN_ROOT}/hooks/a.js\"", "timeout": 5}]}],
            "UserPromptSubmit": [{"hooks": [{"type": "command", "command": "node b.js"}]}]}},
        "skills/caveman/SKILL.md": SKILL.format(n="caveman")}),
    "ponytail@ponytail": ("plugins/ponytail", {
        ".claude-plugin/plugin.json": {"name": "ponytail", "hooks": "./hooks/claude-codex-hooks.json"},
        "hooks/claude-codex-hooks.json": {"hooks": {"SessionStart": [{"matcher": "startup|resume|clear|compact",
                                                                       "hooks": [{"type": "command", "command": "node p.js"}]}]}}}),
    "playwright@claude-plugins-official": ("plugins/playwright", {
        ".claude-plugin/plugin.json": {"name": "playwright"},
        ".mcp.json": {"playwright": {"command": "npx", "args": ["@playwright/mcp@latest"]}}}),
    "telegram@claude-plugins-official": ("plugins/telegram", {
        ".claude-plugin/plugin.json": {"name": "telegram"},
        ".mcp.json": {"mcpServers": {"telegram": {"command": "bun", "args": ["run", "--cwd", "${CLAUDE_PLUGIN_ROOT}", "start"]}}}}),
    "desktop-commander@claude-plugins-official": ("plugins/dc", {
        ".claude-plugin/plugin.json": {"name": "desktop-commander", "displayName": "Desktop Commander", "skills": "./skills/",
                                       "mcpServers": {"desktop-commander": {"command": "npx", "args": ["-y", "dc@latest"]}}},
        "skills/a/SKILL.md": SKILL.format(n="a"), "skills/b/SKILL.md": SKILL.format(n="b")}),
    "pyright-lsp@claude-plugins-official": ("plugins/pyright", {
        ".claude-plugin/plugin.json": {"name": "pyright-lsp", "strict": False, "source": "./plugins/pyright-lsp",
                                       "category": "development", "lspServers": LSP}}),
    "open-code-review@open-code-review": ("plugins/ocr", {
        ".claude-plugin/plugin.json": {"name": "open-code-review", "commands": "./commands"},
        "commands/review.md": "R", "commands/delegate-review.md": "D"}),
}

MARKETS = {
    "claude-scientific-skills": [{"name": "scientific-skills", "strict": False, "source": "./",
                                  "skills": ["./scientific-skills/adaptyv", "./scientific-skills/aeon"]}],
    "claude-plugins-official": [{"name": "pyright-lsp", "strict": False, "source": "./plugins/pyright-lsp", "lspServers": LSP},
                                {"name": "desktop-commander", "source": "./plugins/dc"}],
}


@pytest.fixture()
def plugins(tmp_path):
    from ziro.plugins import discovery

    cc = tmp_path / "cc"
    installed: dict[str, list[dict[str, str]]] = {}
    for key, (rel, files) in PLUGINS.items():
        _write(cc / rel, files)
        installed[key] = [{"scope": "user", "installPath": str(cc / rel)}]
    _write(cc, {"installed_plugins.json": {"version": 2, "plugins": installed}})
    for market, entries in MARKETS.items():
        _write(cc, {f"marketplaces/{market}/.claude-plugin/marketplace.json": {"name": market, "plugins": entries}})
    found = discovery.discover_plugins(native_roots=[], claude_code_dir=cc, enabled_state={}, skills_dirs=[])
    return {p.id: p for p in found}


def _ids(p, kind="skill"):
    return sorted(c.payload["skill_id"] if kind == "skill" else c.name for c in p.components if c.kind == kind)


def test_every_shape_discovered(plugins):
    assert len(plugins) == len(PLUGINS)
    assert all(n.isascii() for p in plugins.values() for n in p.import_errors)


def test_scientific_skills_from_entry(plugins):
    p = plugins["claude-scientific-skills/scientific-skills"]
    assert _ids(p) == ["adaptyv", "aeon"] and p.import_errors == []


def test_dotnet_root_plugin_json(plugins):
    p = plugins["dotnet-agent-skills/dotnet"]
    assert _ids(p) == ["csharp"]
    assert p.import_errors == ["plugin.json at the plugin root is ignored; the manifest belongs in .claude-plugin/plugin.json"]


def test_mattpocock_single_dirs_and_author(plugins):
    p = plugins["claude-plugins-official/mattpocock-skills"]
    assert _ids(p) == ["grill-me", "tdd"] and (p.author, p.author_url) == ("Matt", "https://m")


def test_hook_shapes(plugins):
    hooks = [c.payload["cc_event"] for c in plugins["caveman/caveman"].components if c.kind == "hook"]
    assert sorted(hooks) == ["SessionStart", "UserPromptSubmit"]
    (h,) = [c for c in plugins["ponytail/ponytail"].components if c.kind == "hook"]
    assert h.payload["matcher"] == "startup|resume|clear|compact" and h.payload["origin"] == "hooks/claude-codex-hooks.json"


def test_mcp_shapes(plugins):
    from ziro.plugins import discovery

    assert _ids(plugins["claude-plugins-official/playwright"], "mcp_server") == ["playwright"]
    tg = plugins["claude-plugins-official/telegram"]
    (comp,) = [c for c in tg.components if c.kind == "mcp_server"]
    root = Path(tg.source.locator)
    server = discovery._cc_mcp_to_server(comp.payload["config"], name=comp.name, plugin_root=root, plugin_id=tg.id)
    assert server["args"] == ["run", "--cwd", root.as_posix(), "start"]
    dc = plugins["claude-plugins-official/desktop-commander"]
    assert _ids(dc) == ["a", "b"] and _ids(dc, "mcp_server") == ["desktop-commander"]
    assert dc.display_name == "Desktop Commander"


def test_lsp_copy_is_not_a_conflict(plugins):
    p = plugins["claude-plugins-official/pyright-lsp"]
    assert _ids(p, "lsp_server") == ["pyright"] and p.import_errors == []


def test_manifest_commands_dir(plugins):
    p = plugins["open-code-review/open-code-review"]
    assert _ids(p, "command") == ["delegate-review", "review"] and p.import_errors == []
```

- [x] **Step 2: Run** `uv run pytest tests/test_plugin_cc_shapes.py -q -p no:cacheprovider`. Expected: PASS (every rule it exercises landed in Tasks 4 to 15). A failure here is a bug in those tasks: fix the code, never the shape.
- [x] **Step 3: Commit** `test(plugins): real plugin shapes end to end through discovery` (trailer).

### Task 18: Gates, AGENTS.md, push and PR

**Files:**
- Modify: `AGENTS.md` ("Plugins" section only), this plan (ticks)
- Writes (untracked): `.nightly/pr1-body.md`

- [x] **Step 1:** Full suite: `uv run pytest tests -q -n 4 -m "not e2e" -p no:cacheprovider 2>&1 | tee .nightly/pr1-final.log`; `grep -E "^(FAILED|ERROR) " .nightly/pr1-final.log | sed 's/ - .*//' | sort > .nightly/pr1-final-failures.txt; comm -13 .nightly/baseline-failures.txt .nightly/pr1-final-failures.txt` prints nothing. Record the passed/failed/skipped counts from the summary line.
- [x] **Step 2:** `uv run mypy .` prints `Success: no issues found`; `git diff "$(cat .nightly/pr1-start.txt)" -- packages | grep -n "^+.*\bAny\b"` shows no new declared `Any`.
- [x] **Step 3:** `uv run ziro schema --check` exits 0 (no config model changed: Decision 19). Do not run `--write`.
- [x] **Step 4:** `grep -rn "$(printf '\342\200\224')" packages/ziro-core/src/ziro/plugins packages/ziro-core/src/ziro/skills/frontmatter.py packages/ziro-core/src/ziro/tools/mcp_client.py tests/test_plugin_*.py tests/test_skill_frontmatter_split.py tests/test_mcp_headers_helper.py docs/superpowers/plans/2026-10-18-plugins-cc-pr1-manifest.md` prints nothing (no em-dashes added).
- [x] **Step 4a: Acceptance against the server's real install** (read-only, outside pytest; skip with the note `no CC install on this server` when Task 1 Step 3 found none):
  - `python scripts/plugins_cc_scan.py --json > .nightly/pr1-scan-after.json` and `diff .nightly/pr1-scan-before.json .nightly/pr1-scan-after.json` prints nothing (the scan counts usage, not Ziro's import).
  - `ZIRO_HOME="$(mktemp -d)" uv run python .nightly/pr1_import_counts.py > .nightly/pr1-after.json`. Expected versus `.nightly/pr1-before.json`: `author_dict_repr` is 0; `components.skill`, `components.hook` and `components.mcp_server` do not drop; `lsp_server` appears when the scan's `manifest.lspServers` is non-zero; no plugin loses a component kind it had before (compare `per_plugin[*].kinds`; a drop is a bug unless its `notes` explain it, for example `Plugin <name> has conflicting manifests`).
  - Per shape, check in `per_plugin` of `pr1-after.json` (and with `ZIRO_HOME="$(mktemp -d)" uv run ziro plugin info <id>` for the notes block) whichever of these are installed; for each one that is not installed write `not installed, covered by tests/test_plugin_cc_shapes.py::<test>` in the PR body:
    - `claude-scientific-skills/scientific-skills`: skill count equals the length of its marketplace entry's `skills` list (`test_scientific_skills_from_entry`).
    - every `dotnet-agent-skills/*`: has skills and the D61 note (`test_dotnet_root_plugin_json`).
    - `claude-plugins-official/mattpocock-skills`: skill count equals the manifest `skills` list length (`test_mattpocock_single_dirs_and_author`).
    - `caveman/caveman`, `ponytail/ponytail`: `hook` count above 0 (`test_hook_shapes`).
    - `claude-plugins-official/playwright`, `claude-plugins-official/desktop-commander`: an `mcp_server`; desktop-commander shows `display_name` `Desktop Commander` (`test_mcp_shapes`).
    - `claude-plugins-official/pyright-lsp` (and typescript-lsp, csharp-lsp): one `lsp_server`, no conflict note (`test_lsp_copy_is_not_a_conflict`).
    - `open-code-review/open-code-review`: two commands, no notes (`test_manifest_commands_dir`).
  - Every note in `pr1-after.json` is ASCII and worded as Decision 8 lists. Paste the before/after headline numbers and the per-shape results into the PR body.
- [x] **Step 5: AGENTS.md.** In "Plugins - Track J", replace the first bullet ("Model + CC import ...") with:

```markdown
- **Model + CC import** `models.py` + `manifest.py` (pure: `load_manifest`, `resolve_path`,
  `resolve_components`; every manifest key incl. `lspServers`/`outputStyles`/`experimental.themes`/
  `experimental.monitors`/`workflows`, nested `agents/`+`commands/` as `a:b`, single-skill dirs and a root
  `SKILL.md` via `discovery.enabled_plugin_skill_dirs()`, CC marketplace entry `strict` merge) +
  `adapters/import_claude_code.py` (thin caller). Import never raises: rejects land in
  `Plugin.import_errors`, shown by `/plugins info` and `ziro plugin info`. `vars.py::expand_plugin_vars`
  fills `${CLAUDE_PLUGIN_ROOT}`/`${CLAUDE_PLUGIN_DATA}`/`${CLAUDE_PROJECT_DIR}` only at plugin read sites
  (`ZiroDefaults.read` for plugin `SKILL.md`, `SubagentLibrary.profile`, command templates, MCP config),
  never native ones; data dir `<USER_ROOT>/plugins/data/<id>`. Discovery also reads `<name>@skills-dir`
  plugins (`skills-dir/<name>`) from `.claude/skills` and `.ziro/skills`. Plugin http/sse `headersHelper`
  runs only when trusted (`mcp_client._run_headers_helper`, fails closed); `ws` with headers is refused.
  `registry.py` `PluginRegistry`. Marketplace registry `<USER_ROOT>/marketplaces.json` (`marketplace.py`).
- **One frontmatter splitter** (D86): `ziro/skills/frontmatter.py::split_frontmatter` / `read_frontmatter`
  serve native skills, plugin skills, commands and agents (`core/agent_md.py::parse_agent_md_text`
  delegates to it); `tool_list` parses `allowed-tools`/`tools` in both the Agent Skills space form and the
  CC comma or list forms. Never add a second YAML splitter.
```

  Keep the rest of the section. No em-dashes.
- [x] **Step 6: Commit** `docs(agents): plugins manifest parser, path variables and headersHelper` (trailer, includes this plan's ticks).
- [x] **Step 7: PR body** `.nightly/pr1-body.md`:

```markdown
## Summary
PR 1 of 8 (stack base `feat/plugins-cc-parity`): Claude Code plugin manifest parser.
- New `ziro/plugins/manifest.py` (all component keys, path rules, entry `strict` merge) and `ziro/plugins/vars.py`.
- `import_claude_code` is a thin caller; `Plugin` gains metadata, `origin`, `import_errors`; new kinds lsp_server, output_style, monitor, theme, workflow (parsed, not run).
- Skills: manifest `skills`, single-skill dirs, root `SKILL.md`; surfaced through ZiroDefaults without exposing undeclared siblings.
- Path variables expanded in plugin skill/agent/command bodies and MCP config; Ziro-owned data dir.
- MCP: flat `.mcp.json`, inline/path `mcpServers`, headers carried, `ws` mapped (refused with headers), trusted `headersHelper` with fail-closed errors and the reconnect retry on 401/403.
- Discovery: CC marketplace entries, relative installPath, `<name>@skills-dir` plugins.

## Decisions implemented
D2, D3, D4, D5, D21 (listed with note), D22, D31, D37 (naming), D39, D52, D60 (skills-dir), D61, D62, D64 (skills-dir ids), D68 (equal-copy rule), D72 (strict LSP key set incl. `requestTimeout`), D82 (`diagnostics` key), D86 (splitter part: one `ziro/skills/frontmatter.py::split_frontmatter` for skills, commands and agents, `tool_list` for both `allowed-tools` forms; the parser models are PR 2). Fix list M1-M6, V1, V2, V3, V5, X7, G10 parser rules.

## Impact (this server's `~/.claude/plugins`)
Scan (`scripts/plugins_cc_scan.py --json`): unchanged before/after (it counts features plugins use); headline counts: <total, author_object, manifest.skills, manifest.hooks, manifest.lspServers, mcp_no_wrapper, md_plugin_root>.
Import before: <plugins, with_components, components, author_dict_repr from .nightly/pr1-before.json>
Import after: <same fields plus plugins_with_notes from .nightly/pr1-after.json>
Per shape: <one line per shape from Task 18 Step 4a: verified on the install, or "not installed, covered by tests/test_plugin_cc_shapes.py::<test>">

## Deviations
<any count or id the run had to correct versus this plan, with the reason; "none" otherwise; plus the Task 3b Step 5 line `frontmatter splitter differences on the install: <n>`>

## Tests
<passed>/<failed>/<skipped> from the full suite; new failures versus baseline: none. mypy green. schema --check green.

## Manual follow-ups
- Optional live check: a trusted plugin http server with a real `headersHelper`.
- Process env vars (`${VAR}`, `${VAR:-default}`) in plugin MCP config are not expanded (security, decision 15); such servers stay unresolved until a trust-aware rule is designed.
- `Plugin.user_config_schema` and `Plugin.dependencies` land in PR 4.

🤖 Generated with [Claude Code](https://claude.com/claude-code)
```

  Fill the placeholders with the recorded values (no placeholder text left).
- [x] **Step 8: Push and open the PR.** `git push -u origin feat/plugins-cc-1-manifest`, then `gh pr create --repo hRupanjan/ziro --base feat/plugins-cc-parity --head feat/plugins-cc-1-manifest --title "feat(plugins-cc): manifest parser, path variables, headersHelper (PR 1 of 8)" --body-file .nightly/pr1-body.md`. Never merge, never push to `feat/plugins-cc-parity`, never force-push.
