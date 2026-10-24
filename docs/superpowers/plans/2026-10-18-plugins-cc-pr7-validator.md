# Plugins CC parity PR 7 (validator and `--plugin-dir`) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Ship `ziro plugin validate <path>` (fix list L1: plugin dirs and marketplace dirs, errors and warnings with Claude Code wording, `--strict`, `--json`, exit codes 0/1) and `--plugin-dir <path>` (fix list L2, spec D23 and D60: a directory or `.zip`, repeatable, `ZIRO_PLUGIN_DIRS`, loaded for the session as `<name>@inline`, replacing a same-named installed plugin with a log line, disabled by `"<name>@inline": false`, trust still keyed by content hash, re-read by `/reload-plugins`, working for the TUI, the REPL and `-p`).

**Architecture:** A new pure module `ziro.plugins.validate` layers strict checks on top of PR 1's lenient parser: it calls `load_manifest` and `import_claude_code` (which runs `resolve_components`), classifies every `Plugin.import_errors` string, then adds its own manifest, name, hook, MCP and marketplace checks, and returns `ValidationReport`s that the CLI renders as text or JSON. Skill frontmatter is checked against the Agent Skills open standard by PR 2's single parser (`ziro.skills.frontmatter.validate_open_standard`, D86), reported as warnings. A second new module `ziro.plugins.inline` turns `ZIRO_PLUGIN_DIRS` entries into `Plugin`s (extracting zips into `<USER_ROOT>/plugins/.inline/`), applies the `@inline` disable flags, and `discovery.discover_plugins` folds them in last, replacing same-named plugins. `ziro_cli.main` maps `--plugin-dir` onto `ZIRO_PLUGIN_DIRS` before any front-end branch, so the TUI, the REPL, `-p` and `/reload-plugins` all see the same set through the one discovery entry point. Trust uses PR 2's `/plugins trust <id>` and `ziro plugin trust <id>` (D65), which cover inline plugins like every other discovered plugin; this PR adds no trust command. Zip extraction uses PR 5's `fetchers.safe_extract`; the `@inline` disable flag reads PR 4's `CCSettings.enabled_plugins`.

**Tech Stack:** Python 3.11/3.12, pydantic v2 (the PR 1 models), stdlib `json`/`zipfile`/`ipaddress`/`urllib.parse`, loguru, argparse, pytest, mypy, uv.

**Spec:** `docs/superpowers/specs/2026-10-02-plugins-cc-parity-design.md`: D2, D3, D19, D23, D60, D61, D63 (reserved names), D64 (inline ids), D65 (trust command is PR 2's), D67 (`CLAUDE_CONFIG_DIR`), D86 (open-standard skill frontmatter violations are validator warnings, through PR 2's single parser `ziro/skills/frontmatter.py`), D102 (reserved plugin name rules come from PR 5's bundled `vendor_policy.yaml`), D104 (`validate_open_standard` has no folder argument, so this PR owns the name-versus-folder warning) (sections 13 and 14 override everything earlier). Fix list `docs/superpowers/plans/2026-10-02-plugins-cc-parity.md`: PR 7 L1, L2 and "Cross-cutting rules for every PR".

**Preconditions:**
- PR 1 to PR 6 are built and pushed as the stack; branch `feat/plugins-cc-6-extras` exists locally. Follow `docs/superpowers/plans/2026-10-18-plugins-cc-runbook.md` (order, gates, review gate, push rules). Create this PR's branch before Task 1: `git switch -c feat/plugins-cc-7-validator feat/plugins-cc-6-extras`. `git status --short` must print nothing (stop otherwise).
- Paths: `ziro/<x>` = `packages/ziro-core/src/ziro/<x>`, `ziro_cli/<x>` = `packages/ziro-cli/src/ziro_cli/<x>`. Tests live in repo-root `tests/`. Locate code by the named symbol, never by line number: PR 1 to 6 changed these files.
- Verify the section 14 names this plan consumes exist (stop with a run-log entry if any grep prints nothing): `grep -n "def load_manifest\|def resolve_path\|def resolve_components" packages/ziro-core/src/ziro/plugins/manifest.py`, `grep -n "def parse_user_config" packages/ziro-core/src/ziro/plugins/user_config.py`, `grep -n "import_errors\|origin" packages/ziro-core/src/ziro/plugins/models.py`, `grep -n "def validate_open_standard" packages/ziro-core/src/ziro/skills/frontmatter.py` (PR 2, D86), `grep -n "def load_vendor_policy" packages/ziro-core/src/ziro/plugins/vendor_policy.py` and `test -f packages/ziro-core/src/ziro/plugins/data/vendor_policy.yaml` (PR 5, D102).
- Baseline: `.nightly/baseline-failures.txt` from the runbook's "Setup (once)". If it is absent (a fresh server), create it exactly as that section does before Task 1. Record the "PR 7 start commit" (`git rev-parse HEAD`) in the run log `docs/superpowers/plans/2026-10-18-plugins-cc-log.md`.
- Impact scan before: `.nightly/scan-pr6.json` (written by PR 6's gates). If it is absent, write it now from this branch tip: `python scripts/plugins_cc_scan.py --json > .nightly/scan-pr6.json` (the script's default root is the server's real `~/.claude/plugins`; this runs outside pytest).

**Run notes:**
- BASE DEVIATION: PR 7 is cut from `audit/plugins-cc-merged` (PR #159, the independent security-audit fixes on top of PR 6), NOT from `feat/plugins-cc-6-extras`: `git switch -c feat/plugins-cc-7-validator audit/plugins-cc-merged` (that branch is checked out in another worktree, so the new branch is cut from it instead). PR 7 start commit: `83c6484e4f46a7f83be08494212ba21f34efd1c0`. The `.nightly/baseline-failures.txt` baseline (empty) and `.nightly/scan-pr6.json` already existed.
- Trailer on this run's commits: `Co-Authored-By: Claude Sonnet 5.5 <noreply@anthropic.com>` (the operator's instruction replaces the trailer named in Global Constraints).
- Tasks 3 and 3a hardening beyond the plan: MCP url parsing catches `ValueError` (a malformed IPv6 host), a config nested beyond the JSON encoder is skipped, and a `validate_open_standard` exception becomes a `skills.<folder>: frontmatter could not be checked` warning; `test_validating_a_bundle_plugin_writes_nothing` pins that validating a plugin with an `.mcpb` bundle creates no file anywhere (`apply_extras` only reads the archive manifest at import time).
- Task 2 deviations: PR 1 reports a manifest path that does not start with `./` as `<key> path must start with "./": <rel>` (the loader drops it), so `classify_import_note` treats `path must start with "./"` and `path must be a string` as errors (Decision 2: the loader drops the thing), and the plan's `test_escaping_path_is_error` uses `./../x.md` for the real-escape case with a new `test_path_without_dot_slash_is_error`. Hardening beyond the plan (the tree is untrusted input): a `plugin.json` over 1 MiB is refused before `load_manifest` reads it, the validator's own re-read is size capped and catches `RecursionError`, and `validate_plugin_dir` wraps the whole analysis so any exception becomes `Import failed: <Type>: <msg>`; a path that exists but is not a directory reports `<path> is not a plugin or marketplace directory`.
- Tasks 6 and 7 deviations: the zip goes through PR 6's `bundles.ensure_extracted` (which wraps PR 5's `safe_extract`: tree named `<stem>-<sha256[:12]>`, bound to the zip's sha256 by a record outside the tree, verified against the archive on every call, rebuilt on mismatch, superseded trees pruned) instead of the plan's own `.complete`-marker extraction, so a root-layout zip's tree is `<stem>-<12 hex>` and its manifest-less plugin name comes from the stem (`name_hint`); `test_zip_root_layout_named_after_stem` asserts that. `disabled_inline_names` honors PR 4's rule that an untrusted project can only switch a plugin OFF, so the plan test records trust for its project dir first. The fold lives in `inline.fold_inline` (discovery already has a stdlib `logger`; inline logs through loguru). Beyond the plan: an inline plugin's MCP servers (remote ones too) need `plugin_dangerous_allowed` because there is no install consent; the env list is capped at 16 entries; `/` and the home dir are refused; manifest names with separators, `@`, `:`, `..`, control or bidi characters are skipped; unreadable disable flags load nothing; an inline plugin never takes the id of an installed plugin with another name.

## Global Constraints

- No em-dashes in user-facing text (validator messages, CLI output, log lines, docstrings, help strings, AGENTS.md, the PR body).
- ASCII-only console output from the validator and the CLI (messages built only from ASCII literals plus the user's own names and paths).
- Never write stdout or stderr from the graph background thread. `ziro.plugins.inline` and the discovery change log with `from loguru import logger`, never `print`; discovery can run on the graph thread (`get_registry()` from `merge_plugin_mcp_servers`).
- Never raise out of import or discovery (cross-cutting rule): a bad `--plugin-dir` entry is logged and skipped.
- Trust gate unchanged: an inline plugin's code-running parts stay inert until `trust.plugin_dangerous_allowed("inline/<name>", <dir>)` is true, and force-inert under `ZIRO_STRICT_SECURITY`. An inline plugin never inherits the trust record of the installed plugin it replaces (different id).
- `ziro-core` never imports `ziro_cli`. `ziro.plugins.validate` and `ziro.plugins.inline` are import-light (stdlib, pydantic, loguru, `ziro.plugins.*`, `ziro.core.paths`), no graph, no torch.
- Tests must not scan the real `~/.claude` or `~/.ziro`: keep the conftest empty-registry seed and the `ZIRO_HOME` tmp fixture; always pass `claude_code_dir=` explicitly; set `ZIRO_WORKSPACE` to a tmp dir in any test that reaches the project settings read.
- Keep `uv run mypy .` green; no new declared `Any` (`json.loads` results are typed `object` and narrowed with `isinstance`).
- Validator is standalone (D19): no `ziro config doctor` integration. No config model changes, so `ziro schema --check` must stay green without a `--write`.
- Tests: `uv run pytest <paths> -q -p no:cacheprovider`; full suite `uv run pytest tests -q -n 4 -m "not e2e" -p no:cacheprovider` (never `-n auto`).
- Commits: one per task, conventional message ending with the line `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`. Tick the task's checkboxes and include this plan file in the commit. Push and open the PR only in Task 10. Run log: `docs/superpowers/plans/2026-10-18-plugins-cc-log.md`.

## Decisions made where the spec is open

1. **Strict mode is a layer, not a flag.** Section 14 gives `load_manifest` and `resolve_components` no strict parameter, so the validator calls them as they are (`resolve_components` through `import_claude_code`, which already wires PR 1 to 6 together) and adds its checks on top. PR 1 signatures are not touched.
2. **Three levels.** `error` (exit 1), `warning` (exit 0, exit 1 with `--strict`), `note` (shown, never counted). PR 1 to 6 import strings are classified by substring: errors contain `path escapes plugin directory`, `path not found`, `is not a valid URL`, `has conflicting manifests` or `headers are not supported` (the loader drops the thing); warnings contain `folder is ignored because the manifest sets`, the D61 text, or `is shadowed by a skill of the same name`; any other string from `load_manifest` is an error (an unreadable or invalid manifest); any other string from `import_claude_code` is a note (Ziro support notes such as `hook event <Event> is not supported in Ziro`). The validator's own findings are added before import strings, and a message already present keeps its first level (dedupe by text).
3. **Message wording** (the given CC strings are used verbatim; the rest are fixed here): `Plugin name "<name>" is reserved: it passes as one of Anthropic's own` (error), `Plugin name "<name>" reads as one of Anthropic's own` (warning), `Plugin name is empty`, `Plugin name "<name>" must not contain spaces, "@", ":", path separators, control or bidi characters`, `Plugin name "<name>" is not kebab-case (lowercase letters, digits and single hyphens)`, `Unknown top-level field "<key>" in plugin.json`, `plugin.json: missing required field "name"`, `plugin.json has no "<version|description|author>"`, `plugin.json at the plugin root is ignored; the manifest belongs in .claude-plugin/plugin.json` (D61), `CLAUDE.md at the plugin root is not loaded as project context`, `No .claude-plugin/plugin.json: the plugin loads by its default layout and is named after its directory` (note), `hooks.<Event>: ${CLAUDE_PLUGIN_ROOT} is unquoted in "<first 60 chars>"; wrap it in double quotes`, `mcpServers.<name>: entry has neither "command" nor "url" and is not loaded`, `mcpServers.<name>: ${user_config.<KEY>} names an undeclared userConfig option`, `mcpServers.<name>: url "<url>" is not an absolute URL`, `mcpServers.<name>: url uses <scheme>:// to non-loopback host "<host>"; traffic is not encrypted`, `mcpServers.<name>: header "<H>" looks like a literal credential; use ${user_config.KEY} or an environment variable`, `marketplace.json is not valid JSON: <msg> at line <l> column <c>`, `marketplace.json must hold a JSON object`, `marketplace.json: missing required field "<f>"`, `marketplace.json: "owner" must be an object with a "name"`, `marketplace.json: "plugins" must be a list`, `Unknown top-level field "<key>" in marketplace.json`, `plugins[<i>]: missing required field "<name|source>"`, `plugins[<i>] "<name>": source must not contain ".."`, `plugins[<i>] "<name>": unknown source type "<kind>"`, `Duplicate plugin name "<name>" in marketplace.json`, `Entry declares version "<a>" but <path>/plugin.json says "<b>"` (warning; `<path>` is the source dir's `.claude-plugin` relative to the marketplace dir, POSIX slashes), `renames must be an object`, `renames.<name>: chain does not resolve`, `skills.<folder>: <open-standard message>` and `skills.<folder>: name "<name>" differs from its folder name; Claude Code uses the name, the Agent Skills standard requires them to match` (both warnings, Decision 19), `<path> does not exist`, `<path> is not a plugin or marketplace directory`, `Import failed: <exception>`. Summary lines: `Validation passed`, `Validation passed with warnings`, `Validation failed`.
4. **Manifest checks only when a manifest exists.** No `.claude-plugin/plugin.json` is a note (CC loads the default layout), and the version/description/author warnings and the unknown-field warning do not fire; a manifest without `name` is an error; the name rules run on the manifest name, or on the directory name when there is no manifest.
5. **Known `plugin.json` top-level keys:** `$schema`, `name`, `version`, `description`, `author`, `homepage`, `repository`, `license`, `keywords`, `displayName`, `skills`, `commands`, `agents`, `hooks`, `mcpServers`, `lspServers`, `outputStyles`, `themes`, `workflows`, `userConfig`, `channels`, `dependencies`, `defaultEnabled`, `settings`, `experimental`. Marketplace-entry fields such as `category`, `source`, `strict` are unknown in `plugin.json` (warning).
6. **Name rules.** Normalize: lowercase, every run of whitespace, `_`, `.` and `-` collapsed to one `-`, leading and trailing `-` stripped; words = split on `-`. Reserved and "reads as" use only `rules = load_vendor_policy().reserved_plugin_names` (PR 5's `ziro/plugins/vendor_policy.py`, data in `ziro/plugins/data/vendor_policy.yaml`, D102; `validate.py` holds no vendor name): error when the normalized name is in `rules.error_exact`, starts with one of `rules.error_prefixes`, or the words hold `official` together with a word in `rules.official_with`; otherwise a word in `rules.warning_words` is the "reads as" warning. With the bundled values: error prefixes `claude-`, `anthropic-`, `anthropics-`, `cc-plugin-`; error names `claude`, `anthropic`, `anthropics`, `claude-code`, `claude-mods`; `official` beside `claude` or `anthropic`; warning words `claude`, `anthropic`, `anthropics`. Forbidden characters (error) are checked on the raw name: whitespace, `@`, `:`, `/`, `\`, C0 controls, DEL, `U+200E`, `U+200F`, `U+202A` to `U+202E`, `U+2066` to `U+2069`. Non-kebab (`^[a-z0-9]+(-[a-z0-9]+)*$` on the raw name) is a warning. Reserved and "reads as" apply to plugin names and to marketplace entry names; the marketplace's own `name` gets only the character and kebab rules (reserved marketplace names are PR 5's add-time refusal, K4).
7. **Unquoted `${CLAUDE_PLUGIN_ROOT}`.** A left-to-right scan of the hook command tracking single and double quote state (a backslash outside single quotes skips the next character); an occurrence outside both quote kinds warns. Exec form (non-empty `args` list) and `shell: "powershell"` are skipped. Text inside single quotes counts as quoted.
8. **MCP checks** run on each `mcp_server` component's `payload["config"]`. Dropped means not an object, or neither `command` nor `url`. The absolute-URL check is skipped when the url holds `${` (a template such as `${SIA_MCP_URL:-https://...}`); absolute means scheme `http`, `https`, `ws` or `wss` plus a host. Loopback means `localhost`, `*.localhost`, or an IP literal with `is_loopback`. A header value holding `${` is never a literal credential; otherwise it is one when it matches `^(bearer|basic|token)\s+\S{8,}$` (case-insensitive), or when the header name contains `auth`, `token`, `key`, `secret` or `password` (case-insensitive) and the value is 16 or more characters of `[A-Za-z0-9._~+/=_-]`. `${user_config.KEY}` references are found with `\$\{user_config\.([A-Za-z0-9_]+)\}` in the JSON dump of the config and checked against the keys of `parse_user_config(manifest["userConfig"])[0]`; `parse_user_config` errors are validator errors.
9. **Marketplace rules.** File lookup order `.claude-plugin/marketplace.json`, `.agents/plugins/marketplace.json`, `marketplace.json` (a local copy of `marketplace._MARKETPLACE_JSON_LOCATIONS`, which is private and PR 5 owns that module). Required: `name` (string), `owner` (object with `name`), `plugins` (list); each entry an object with `name` and `source`. Known top-level keys: `$schema`, `name`, `owner`, `plugins`, `description`, `metadata`, `version`, `renames`, `forceRemoveDeletedPlugins`, `allowCrossMarketplaceDependenciesOn`. Known object source kinds: `github`, `git`, `url`, `git-subdir`, `npm`, `archive`, `command`, `local`. A `..` path segment in a string source or an object source's `path` is an error. A relative string source (not `""`, `.`, `./`, and not remote: containing `://`, starting `git@`, or ending `.git`) goes through PR 1's `resolve_path(market_dir, src, key=f"plugins[{i}].source", errors=...)`: a returned string containing `escapes` is an error, any other (not found) a warning. The version check runs only when the entry has a string `version` and `<source>/.claude-plugin/plugin.json` exists with a string `version`; a mismatch is a warning. `renames`: follow each key through the map; `null` ends the chain (removed); a cycle, a non-string non-null value, or a terminal name that is not an entry name is an error.
10. **Targets.** `validate_path` accepts a directory or a file: a `plugin.json` inside `.claude-plugin/` validates the plugin dir above it; a `marketplace.json` validates that marketplace; a directory yields a plugin report when it holds `.claude-plugin/plugin.json` or `discovery._looks_like_plugin(dir)` or a root `plugin.json`, and a marketplace report when a marketplace file is found; both kinds when both hold (real plugins often ship an in-tree `.claude-plugin/marketplace.json`). Neither: one plugin-kind report with the "is not a plugin or marketplace directory" error. A missing path: one report with `<path> does not exist`.
11. **Output.** Text: per report `Validating <kind> <path>`, then indented `error: `, `warning: `, `note: ` lines in that order, a blank line between reports, then the overall summary line. JSON (`--json`, printed alone, `indent=2`): `{"result": "passed"|"passed_with_warnings"|"failed", "strict": bool, "reports": [{"kind", "path", "name", "result", "errors", "warnings", "notes"}]}`. Overall result is the worst report result; exit code 1 exactly when the overall result is `failed`.
12. **`--plugin-dir` transport.** `ziro_cli.main` resolves each `--plugin-dir` value to an absolute path and writes `ZIRO_PLUGIN_DIRS` = the flag values followed by any pre-existing env entries (deduped, `os.pathsep`, which is `:` on POSIX and `;` on Windows, as D60 states) before the `-p`, TUI and REPL branches. One env var means `discovery.discover_plugins` reads the same list for every front-end and on every `/reload-plugins` (`reload_registry()` with no args). A flag path that does not exist exits 2 with `error: --plugin-dir <path> does not exist` on stderr (main thread, before any engine work). `ziro plugin ...` subcommands honor `ZIRO_PLUGIN_DIRS` too (same discovery).
13. **Inline id.** Ziro ids are `<market>/<name>` and every surface namespaces by the last `/` segment (`discovery.enabled_plugin_agent_specs` and siblings), so the registry id is `inline/<name>` (components surface as `<name>:<component>`, like CC) and `<name>@inline` is the CC-form key used for the disable flag and in log lines. `Plugin.origin = "inline"`; `scope` stays `"user"` (the `Scope` literal has no `session` value; `origin` marks the session-only load).
14. **Replacement.** After native, CC and skills-dir plugins are collected, each inline plugin removes every collected plugin whose `Plugin.name` equals its own and logs `--plugin-dir <name>@inline replaces installed plugin <id> for this session` (loguru `info`). Two inline entries with one name: the first wins, the second is logged and skipped.
15. **Disable.** `"<name>@inline": false` is honored from CC `enabledPlugins` as PR 4 reads it: `cc_settings.load_cc_settings(project_dir).enabled_plugins` (user file in `cc_settings.user_settings_dir()`, which honors `CLAUDE_CONFIG_DIR` (D67), then `<project>/.claude/settings.json`, then `settings.local.json`, local over project over user, key by key; `project_dir` = `cc_settings.default_project_dir()`), and from Ziro's `plugins_state.json` under `<name>@inline` or `inline/<name>`. `ziro.plugins.inline` never parses a settings file itself (D77: PR 4's `CCSettings` field names are authoritative). A disabled inline plugin is not loaded at all, so the installed plugin of that name stays.
16. **Zip.** Extracted once per content into `<USER_ROOT>/plugins/.inline/<sha256[:12]>/<zip stem>/` (the leading dot keeps the native-root scan from listing it), through a `.tmp` sibling renamed into place after a `.complete` marker is written. Extraction is PR 5's `ziro.plugins.fetchers.safe_extract(zip_path, <tmp>/<zip stem>, strip_top=False)`: the D60 caps (100,000 entries, 512 MiB per file, 1 GiB total, ratio 50), every name through `check_rel_path` (absolute names, backslashes, any colon, `..` refused), symlinks, hard links and devices refused, all checked before anything is written; its `FetchError` becomes `InlinePluginError`. No second copy of the caps exists. Plugin root: the stem dir when it looks like a plugin, else its single non-dot subdirectory when that looks like a plugin, else an error. The trust hash is the extracted dir's content hash (`trust.plugin_content_hash`), so an edited zip is a new hash and asks again.
17. **Granting trust (D65).** This PR adds no trust command. PR 2's `/plugins trust <id>` / `/plugins untrust <id>` (TUI and REPL) and `ziro plugin trust|untrust <id>` look the id up among all discovered plugins, so `inline/<name>` works as is: they render the consent manifest, record `trust.record_plugin_trust(id, dir)` keyed by content hash and queue the plugin hot-load. `/plugins confirm` keeps its staged-install meaning. A `-p` run then honors that record like the TUI (D66), and `ZIRO_STRICT_SECURITY` still forces it inert.
18. **Acceptance on real plugins, outside pytest.** Pytest stays hermetic (hand-built tmp plugin and marketplace dirs only, never the real `~/.claude`). The final acceptance runs `uv run ziro plugin validate <dir> --json` as a subprocess over every plugin dir under the server's real `~/.claude/plugins/cache/` (a plugin dir is `cache/<marketplace>/<plugin>/<version>/`, or `cache/<marketplace>/<plugin>/` when that level itself holds `.claude-plugin/plugin.json` or a plugin marker) and every dir directly under `~/.claude/plugins/marketplaces/`, and records pass/warn/fail counts per report kind. Real plugins are expected to pass or warn. Any error on a plugin Claude Code loads is a validator bug, fixed in this PR with a hermetic regression test, with one documented exception: the reserved-name error (`Plugin name "<name>" is reserved: it passes as one of Anthropic's own`) is a publishing rule of Claude Code's own validator that its loader does not enforce, so installed plugins such as Anthropic's official `claude-*` plugins or the third-party `claude-mem` legitimately carry it; each such plugin is listed by name in the PR body. No other class of error is exempt.
19. **Open-standard skill frontmatter (D86).** The validator never re-implements the Agent Skills rules: every skill component's raw frontmatter (`payload["frontmatter"]`, PR 2) goes through PR 2's `ziro.skills.frontmatter.validate_open_standard(fm)`, and each returned string becomes the warning `skills.<folder>: <message>`, where `<folder>` is the component's `skill_id` (its folder name). A frontmatter `name` that differs from its folder is accepted by Claude Code (and by Ziro's parser) but breaks the standard, so it is the separate warning `SKILL_NAME_FOLDER`; the validator owns this check because `validate_open_standard` sees only the frontmatter, not the folder. All of these are warnings, never errors, so a CC-valid plugin still passes (with warnings) and `--strict` fails it. Commands are not checked against the open standard (it defines skills; a command's name is its file name).

## Review Focus

1. An inline plugin must never run code untrusted: a stdio MCP server in an inline plugin stays out of `enabled_plugin_mcp_servers` until `/plugins trust inline/<name>`, and editing any file in it drops it again. Test: Task 7 `test_inline_trust_is_keyed_by_content_hash`.
2. Zip-slip and size caps: an entry `../evil.txt` or an absolute name raises before anything is written; caps are checked before extraction. Test: Task 6.
3. Replacement is by manifest name and session-only: nothing is written to `installed.json`, `plugins_state.json` or `trusted.json` by loading. Test: Task 7 `test_inline_replaces_installed_and_writes_no_state`.
4. Exact CC strings for the reserved and "reads as" names, the version mismatch, the renames chain, D61 and root `CLAUDE.md`. Tests: Tasks 1, 2, 4.
5. `--strict` turns warnings into exit 1 and the `Validation failed` line; `--json` prints nothing but the JSON object. Test: Task 5.
6. Discovery and validation never raise: a broken zip or a missing inline dir is logged and skipped; a non-JSON manifest is a validator error, not a crash. Tests: Tasks 2, 6.
7. Open-standard findings come only from PR 2's `validate_open_standard` (no second copy of the rules) and are warnings, never errors; CC's `allowed-tools` string and list forms never warn. Tests: Task 3a.
8. Reserved plugin name rules come only from `load_vendor_policy().reserved_plugin_names` (D102); `validate.py` holds no vendor name list. Tests: Task 1 `test_rules_come_from_the_vendor_policy`, PR 5 `test_no_other_module_hardcodes_vendor_lists`.

---

### Task 1: Validator core types and name rules

**Files:**
- Create: `packages/ziro-core/src/ziro/plugins/validate.py`
- Test: `tests/test_plugin_validate_names.py`

**Interfaces:**
- Consumes: PR 5 (D102) `ziro.plugins.vendor_policy.load_vendor_policy() -> VendorPolicy` and its `reserved_plugin_names: ReservedPluginNames` (`error_prefixes: tuple[str, ...]`, `error_exact`, `official_with`, `warning_words: frozenset[str]`), imported at module level in `validate.py` (`from ziro.plugins.vendor_policy import load_vendor_policy`; stdlib, pydantic and yaml only, so the import-light rule holds).
- Produces (module `ziro.plugins.validate`):
  - `Level = Literal["error", "warning", "note"]`; `Result = Literal["passed", "passed_with_warnings", "failed"]`.
  - `@dataclass(frozen=True) class Finding: level: Level; message: str`.
  - `@dataclass class ValidationReport: kind: Literal["plugin", "marketplace"]; path: Path; name: str = ""; findings: list[Finding] = field(default_factory=list)` with `def add(self, level: Level, message: str) -> None` (skips a message already present at any level), properties `errors`, `warnings`, `notes` (`list[str]` in insertion order), `def result(self, *, strict: bool = False) -> Result` (`failed` when errors, or when `strict` and warnings; else `passed_with_warnings` when warnings; else `passed`).
  - `def overall(reports: Sequence[ValidationReport], *, strict: bool = False) -> Result` (worst of the reports; `passed` for an empty list).
  - `SUMMARY: dict[Result, str] = {"passed": "Validation passed", "passed_with_warnings": "Validation passed with warnings", "failed": "Validation failed"}`.
  - `def check_name(name: str, *, what: str = "Plugin", reserved: bool = True) -> list[Finding]` implementing Decision 6 with the Decision 3 strings (`what` replaces the leading `Plugin` in the empty, character and kebab messages; the reserved and "reads as" messages always say `Plugin name`).

- [x] **Step 1: Write the failing tests**

```python
# tests/test_plugin_validate_names.py
from pathlib import Path

import pytest

from ziro.plugins.validate import ValidationReport, check_name, overall

RESERVED = "is reserved: it passes as one of Anthropic's own"
READS_AS = "reads as one of Anthropic's own"


def _msgs(findings, level):
    return [f.message for f in findings if f.level == level]


@pytest.mark.parametrize("name", [
    "claude", "Anthropic", "anthropics", "claude-code", "claude-mods", "claude-mem",
    "anthropic-tools", "anthropics-kit", "cc-plugin-x", "Claude_Code", "claude--code",
    "official-claude", "my-anthropic-official", "claude.official",
])
def test_reserved_names_are_errors(name):
    assert f'Plugin name "{name}" {RESERVED}' in _msgs(check_name(name), "error")


@pytest.mark.parametrize("name", ["my-claude-helper", "tools-for-anthropic", "bridge-anthropics"])
def test_brand_word_elsewhere_warns(name):
    findings = check_name(name)
    assert _msgs(findings, "error") == []
    assert _msgs(findings, "warning") == [f'Plugin name "{name}" {READS_AS}']


def test_clean_name_has_no_findings():
    assert check_name("feature-dev") == []


@pytest.mark.parametrize("name", ["has space", "a@b", "a:b", "a/b", "a\\b", "tab\tname", "bidi\u202ename", "nul\x00x"])
def test_forbidden_characters_are_errors(name):
    msg = (f'Plugin name "{name}" must not contain spaces, "@", ":", path separators, '
           "control or bidi characters")
    assert msg in _msgs(check_name(name), "error")


def test_empty_name_is_error():
    assert _msgs(check_name("   "), "error") == ["Plugin name is empty"]


def test_non_kebab_warns():
    assert _msgs(check_name("FeatureDev"), "warning") == [
        'Plugin name "FeatureDev" is not kebab-case (lowercase letters, digits and single hyphens)']


def test_marketplace_own_name_skips_reserved_rule():
    assert check_name("claude-plugins-official", what="Marketplace", reserved=False) == []
    assert _msgs(check_name("Bad Name", what="Marketplace", reserved=False), "warning") == [
        'Marketplace name "Bad Name" is not kebab-case (lowercase letters, digits and single hyphens)']


def test_report_dedupes_and_results():
    r = ValidationReport(kind="plugin", path=Path("."))
    r.add("warning", "w"); r.add("warning", "w"); r.add("error", "w"); r.add("note", "n")
    assert (r.warnings, r.errors, r.notes) == (["w"], [], ["n"])
    assert r.result() == "passed_with_warnings" and r.result(strict=True) == "failed"
    r.add("error", "e")
    assert r.result() == "failed"
    clean = ValidationReport(kind="marketplace", path=Path("."))
    assert overall([clean]) == "passed" and overall([clean, r]) == "failed" and overall([]) == "passed"


def test_rules_come_from_the_vendor_policy(monkeypatch):
    from ziro.plugins import validate
    from ziro.plugins.vendor_policy import ReservedPluginNames, load_vendor_policy
    custom = load_vendor_policy().model_copy(update={"reserved_plugin_names": ReservedPluginNames(
        error_prefixes=("acme-",), error_exact=frozenset({"acme"}), official_with=frozenset({"acme"}),
        warning_words=frozenset({"acme"}))})
    monkeypatch.setattr(validate, "load_vendor_policy", lambda: custom)
    assert _msgs(check_name("acme-tools"), "error") == [f'Plugin name "acme-tools" {RESERVED}']
    assert _msgs(check_name("official-acme"), "error") == [f'Plugin name "official-acme" {RESERVED}']
    assert _msgs(check_name("my-acme-kit"), "warning") == [f'Plugin name "my-acme-kit" {READS_AS}']
    assert check_name("claude-code") == []          # nothing hardcoded in validate.py
```

- [x] **Step 2: Run** `uv run pytest tests/test_plugin_validate_names.py -q -p no:cacheprovider`. Expected: FAIL, `ModuleNotFoundError: No module named 'ziro.plugins.validate'`.
- [x] **Step 3: Implement** in `validate.py` (module docstring: what it validates, that it is standalone per D19, ASCII-only messages):

```python
_SEP_RUN = re.compile(r"[\s_.\-]+")
_BAD_CHARS = re.compile(r"[\s@:/\\\x00-\x1f\x7f\u200e\u200f\u202a-\u202e\u2066-\u2069]")
_KEBAB = re.compile(r"^[a-z0-9]+(-[a-z0-9]+)*$")


def check_name(name: str, *, what: str = "Plugin", reserved: bool = True) -> list[Finding]:
    if not name.strip():
        return [Finding("error", f"{what} name is empty")]
    out: list[Finding] = []
    if _BAD_CHARS.search(name):
        out.append(Finding("error", f'{what} name "{name}" must not contain spaces, "@", ":", '
                                    "path separators, control or bidi characters"))
    if reserved:
        rules = load_vendor_policy().reserved_plugin_names   # D102: the only source of vendor names
        norm = _SEP_RUN.sub("-", name.strip().lower()).strip("-")
        words = set(norm.split("-"))
        if (norm in rules.error_exact or norm.startswith(rules.error_prefixes)
                or ("official" in words and words & rules.official_with)):
            out.append(Finding("error", f"Plugin name \"{name}\" is reserved: it passes as one of Anthropic's own"))
        elif words & rules.warning_words:
            out.append(Finding("warning", f"Plugin name \"{name}\" reads as one of Anthropic's own"))
    if not _KEBAB.match(name):
        out.append(Finding("warning", f'{what} name "{name}" is not kebab-case '
                                      "(lowercase letters, digits and single hyphens)"))
    return out
```

  Plus `Finding`, `ValidationReport`, `overall`, `SUMMARY` as in Interfaces (`_RANK = {"passed": 0, "passed_with_warnings": 1, "failed": 2}` for `overall`).
- [x] **Step 4: Run** `uv run pytest tests/test_plugin_validate_names.py tests/test_plugin_vendor_policy.py -q -p no:cacheprovider` (PR 5's `test_no_other_module_hardcodes_vendor_lists` must stay green with `validate.py` added). Expected: PASS. `uv run mypy .`: `Success`.
- [x] **Step 5: Commit** `feat(plugins): validator report types and CC plugin name rules from the vendor policy (D102)` (trailer).

### Task 2: Plugin directory checks (manifest level)

**Files:**
- Modify: `packages/ziro-core/src/ziro/plugins/validate.py`
- Test: `tests/test_plugin_validate_plugin.py`

**Interfaces:**
- Consumes: PR 1 `ziro.plugins.manifest.load_manifest(plugin_dir: Path) -> tuple[RawManifest | None, list[str]]`; PR 1 `Plugin.import_errors: list[str]` filled by `ziro.plugins.adapters.import_claude_code.import_claude_code(plugin_dir, *, source, scope)` (which calls `resolve_components`); PR 1 strings `<key> path not found: <rel>` and `<key> path escapes plugin directory: <rel>` (spec 3.2); PR 4 `ziro.plugins.user_config.parse_user_config(raw: object) -> tuple[dict[str, UserConfigOption], list[str]]` (U1: an unknown option key is an error string).
- Produces:
  - Constants `PLUGIN_JSON_AT_ROOT`, `CLAUDE_MD_AT_ROOT`, `NO_MANIFEST` (Decision 3 texts), `KNOWN_MANIFEST_KEYS: frozenset[str]` (Decision 5).
  - `def classify_import_note(message: str, *, from_manifest: bool) -> Level` (Decision 2).
  - `def validate_plugin_dir(plugin_dir: Path) -> ValidationReport`, in this order: (1) missing dir: `<path> does not exist`, return; (2) `manifest, merrs = load_manifest(plugin_dir)`; (3) when `.claude-plugin/plugin.json` is absent: note `NO_MANIFEST`; when it exists and `manifest is not None`: re-read it with `json.loads` into `raw: dict[str, object]` (skip if not a dict) and run unknown-key warnings (sorted), the missing-`name` error, and the three `plugin.json has no "<f>"` warnings (falsy value counts as missing); (4) `report.name` = the manifest `name` when it is a non-empty string, else the directory name; `check_name(report.name)` findings are added unless the manifest exists without a `name`; (5) root `plugin.json`: warning `PLUGIN_JSON_AT_ROOT`; root `CLAUDE.md`: warning `CLAUDE_MD_AT_ROOT`; (6) when `raw` has `userConfig`: every `parse_user_config` error string as an error; (7) every `merrs` string with `classify_import_note(m, from_manifest=True)`; (8) `plugin = import_claude_code(plugin_dir, source=PluginSource(kind="local", locator=str(plugin_dir)), scope="user", origin=_origin_for(plugin_dir))` inside `try/except Exception as exc` (error `Import failed: <exc>`), then every `plugin.import_errors` string with `from_manifest=False`. Task 3 adds the component checks after step 8. `_origin_for(plugin_dir) -> PluginOrigin`: `"claude-code"` when `plugin_dir.resolve()` lies inside `cc_settings.user_settings_dir().resolve()` (honors `CLAUDE_CONFIG_DIR`, D67/D85), else `"marketplace"`; so a bundle of a Claude Code install extracts under the Ziro data dir (D81), never inside `~/.claude`. `import_claude_code` is imported at module top of `validate.py` (a `ziro.plugins` module, import-light).

- [x] **Step 1: Write the failing tests**

```python
# tests/test_plugin_validate_plugin.py
import json
from pathlib import Path

from ziro.plugins.user_config import parse_user_config
from ziro.plugins.validate import (CLAUDE_MD_AT_ROOT, NO_MANIFEST, PLUGIN_JSON_AT_ROOT,
                                   classify_import_note, validate_plugin_dir)

GOOD = {"name": "good-plugin", "version": "1.0.0", "description": "d", "author": {"name": "a"}}


def _plugin(tmp_path: Path, manifest: dict | str | None, files: dict[str, str] | None = None) -> Path:
    d = tmp_path / "good-plugin"
    (d / "skills" / "s").mkdir(parents=True)
    (d / "skills" / "s" / "SKILL.md").write_text("---\nname: s\ndescription: d\n---\nbody\n", encoding="utf-8")
    if manifest is not None:
        (d / ".claude-plugin").mkdir()
        text = manifest if isinstance(manifest, str) else json.dumps(manifest)
        (d / ".claude-plugin" / "plugin.json").write_text(text, encoding="utf-8")
    for rel, text in (files or {}).items():
        f = d / rel
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(text, encoding="utf-8")
    return d


def test_clean_plugin_passes(tmp_path):
    r = validate_plugin_dir(_plugin(tmp_path, GOOD))
    assert (r.kind, r.name, r.errors, r.warnings, r.result()) == ("plugin", "good-plugin", [], [], "passed")


def test_unknown_top_level_field_warns(tmp_path):
    r = validate_plugin_dir(_plugin(tmp_path, {**GOOD, "strict": True, "category": "x"}))
    assert r.warnings == ['Unknown top-level field "category" in plugin.json',
                          'Unknown top-level field "strict" in plugin.json']


def test_missing_version_description_author_warn(tmp_path):
    r = validate_plugin_dir(_plugin(tmp_path, {"name": "good-plugin"}))
    assert r.warnings == ['plugin.json has no "version"', 'plugin.json has no "description"',
                          'plugin.json has no "author"']
    assert r.result() == "passed_with_warnings"


def test_missing_name_is_error(tmp_path):
    r = validate_plugin_dir(_plugin(tmp_path, {"version": "1.0.0", "description": "d", "author": "a"}))
    assert 'plugin.json: missing required field "name"' in r.errors


def test_no_manifest_is_a_note_and_named_after_dir(tmp_path):
    r = validate_plugin_dir(_plugin(tmp_path, None))
    assert (r.notes[:1], r.name, r.result()) == ([NO_MANIFEST], "good-plugin", "passed")


def test_root_plugin_json_is_d61_warning(tmp_path):
    r = validate_plugin_dir(_plugin(tmp_path, None, {"plugin.json": json.dumps(GOOD)}))
    assert r.warnings.count(PLUGIN_JSON_AT_ROOT) == 1   # importer and validator dedupe


def test_root_claude_md_warns(tmp_path):
    r = validate_plugin_dir(_plugin(tmp_path, GOOD, {"CLAUDE.md": "# ctx\n"}))
    assert r.warnings == [CLAUDE_MD_AT_ROOT]


def test_declared_path_not_found_is_error(tmp_path):
    r = validate_plugin_dir(_plugin(tmp_path, {**GOOD, "commands": "./missing"}))
    assert "commands path not found: ./missing" in r.errors and r.result() == "failed"


def test_escaping_path_is_error(tmp_path):
    r = validate_plugin_dir(_plugin(tmp_path, {**GOOD, "agents": ["../x.md"]}))
    assert any("path escapes plugin directory" in e for e in r.errors)


def test_reserved_manifest_name_fails(tmp_path):
    r = validate_plugin_dir(_plugin(tmp_path, {**GOOD, "name": "claude-mem"}))
    assert 'Plugin name "claude-mem" is reserved: it passes as one of Anthropic\'s own' in r.errors


def test_invalid_manifest_json_is_error_not_crash(tmp_path):
    r = validate_plugin_dir(_plugin(tmp_path, "{not json"))
    assert r.result() == "failed" and r.errors


def test_user_config_parse_errors_are_errors(tmp_path):
    uc = {"K": {"type": "string", "title": "t", "description": "d", "bogus": 1}}
    _, uerrs = parse_user_config(uc)
    assert uerrs  # PR 4 U1: an unknown option key is an import error
    r = validate_plugin_dir(_plugin(tmp_path, {**GOOD, "userConfig": uc}))
    assert set(uerrs) <= set(r.errors)


def test_cc_install_dir_is_imported_as_claude_code(tmp_path, monkeypatch):
    import ziro.plugins.validate as V
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "cc"))
    seen: dict[str, object] = {}
    real = V.import_claude_code
    monkeypatch.setattr(V, "import_claude_code", lambda d, **kw: (seen.update(kw), real(d, **kw))[1])
    validate_plugin_dir(_plugin(tmp_path / "cc" / "plugins" / "cache", GOOD))
    assert seen["origin"] == "claude-code"
    validate_plugin_dir(_plugin(tmp_path / "elsewhere", GOOD))
    assert seen["origin"] == "marketplace"


def test_missing_dir(tmp_path):
    r = validate_plugin_dir(tmp_path / "nope")
    assert r.errors == [f"{(tmp_path / 'nope').as_posix()} does not exist"]


def test_classification_table():
    assert classify_import_note("commands path not found: ./x", from_manifest=False) == "error"
    assert classify_import_note('Default commands/ folder is ignored because the manifest sets "commands"',
                                from_manifest=False) == "warning"
    assert classify_import_note(PLUGIN_JSON_AT_ROOT, from_manifest=True) == "warning"
    assert classify_import_note("hook event Setup is not supported in Ziro", from_manifest=False) == "note"
    assert classify_import_note("anything else", from_manifest=True) == "error"
```

- [x] **Step 2: Run** `uv run pytest tests/test_plugin_validate_plugin.py -q -p no:cacheprovider`. Expected: FAIL, `ImportError: cannot import name 'CLAUDE_MD_AT_ROOT' from 'ziro.plugins.validate'`.
- [x] **Step 3: Implement** the Interfaces above. Paths in messages use `Path.as_posix()`. `classify_import_note`:

```python
_ERROR_MARKERS = ("path escapes plugin directory", "path not found", "is not a valid URL",
                  "has conflicting manifests", "headers are not supported")
_WARNING_MARKERS = ("folder is ignored because the manifest sets", PLUGIN_JSON_AT_ROOT,
                    "is shadowed by a skill of the same name")


def classify_import_note(message: str, *, from_manifest: bool) -> Level:
    if any(m in message for m in _ERROR_MARKERS):
        return "error"
    if any(m in message for m in _WARNING_MARKERS):
        return "warning"
    return "error" if from_manifest else "note"
```

- [x] **Step 4: Run** the same command plus `uv run pytest tests/test_plugin_validate_names.py tests/test_plugins_import.py -q -p no:cacheprovider`. Expected: PASS. `uv run mypy .`: `Success`.
- [x] **Step 5: Commit** `feat(plugins): validate plugin manifests, D61 and root CLAUDE.md` (trailer).

### Task 3: Hook and MCP checks

**Files:**
- Modify: `packages/ziro-core/src/ziro/plugins/validate.py` (`validate_plugin_dir` step 9, new helpers)
- Test: `tests/test_plugin_validate_components.py`

**Interfaces:**
- Consumes: `PluginComponent` payload keys: hook `cc_event`, `command`, `args` (exec form, PR 1 section 2), `shell` (PR 1 section 2); mcp_server `config` (the raw server dict; today's importer and PR 1 M1/M3 emit one component per wrapped `mcpServers` key, invalid entries included).
- Produces:
  - `def has_unquoted_plugin_root(command: str) -> bool` (Decision 7).
  - `def _check_hooks(components: Sequence[PluginComponent], report: ValidationReport) -> None` and `def _check_mcp(components: Sequence[PluginComponent], declared: set[str], report: ValidationReport) -> None` (Decision 8), called from `validate_plugin_dir` as step 9 with `declared` = the keys of `parse_user_config(raw["userConfig"])[0]` (empty set when absent).

- [x] **Step 1: Write the failing tests**

```python
# tests/test_plugin_validate_components.py
import json
from pathlib import Path

import pytest

from ziro.plugins.validate import has_unquoted_plugin_root, validate_plugin_dir

GOOD = {"name": "p", "version": "1.0.0", "description": "d", "author": "a"}
ROOT = "${CLAUDE_PLUGIN_ROOT}"


def _plugin(tmp_path: Path, *, manifest: dict | None = None, hooks: dict | None = None,
            mcp: dict | None = None) -> Path:
    d = tmp_path / "p"
    (d / ".claude-plugin").mkdir(parents=True)
    (d / ".claude-plugin" / "plugin.json").write_text(json.dumps(manifest or GOOD), encoding="utf-8")
    if hooks is not None:
        (d / "hooks").mkdir()
        (d / "hooks" / "hooks.json").write_text(json.dumps({"hooks": hooks}), encoding="utf-8")
    if mcp is not None:
        (d / ".mcp.json").write_text(json.dumps({"mcpServers": mcp}), encoding="utf-8")
    return d


@pytest.mark.parametrize("cmd,want", [
    (f"bun {ROOT}/x.ts", True),
    (f'node "{ROOT}/x.js"', False),
    (f"echo '{ROOT}'", False),
    (f'printf \'%s\' "a" && echo "see {ROOT}/f.md" || true', False),
    (f'echo "a" {ROOT}/b', True),
    (f'echo \\"{ROOT}', True),
    ("node x.js", False),
])
def test_unquoted_scanner(cmd, want):
    assert has_unquoted_plugin_root(cmd) is want


def _cmd_hook(command: str, **extra: object) -> dict:
    return {"Stop": [{"hooks": [{"type": "command", "command": command, **extra}]}]}


def test_unquoted_root_in_shell_form_warns(tmp_path):
    r = validate_plugin_dir(_plugin(tmp_path, hooks=_cmd_hook(f"bun {ROOT}/hooks/index.ts Stop")))
    assert r.warnings == [f'hooks.Stop: {ROOT} is unquoted in "bun {ROOT}/hooks/index.ts Stop"; '
                          "wrap it in double quotes"]


def test_quoted_powershell_and_exec_form_do_not_warn(tmp_path):
    hooks = {"Stop": [{"hooks": [
        {"type": "command", "command": f'node "{ROOT}/a.js"'},
        {"type": "command", "command": f"& {ROOT}/a.ps1", "shell": "powershell"},
        {"type": "command", "command": "node", "args": [f"{ROOT}/a.js"]},
    ]}]}
    assert validate_plugin_dir(_plugin(tmp_path, hooks=hooks)).warnings == []


def test_mcp_checks(tmp_path):
    mcp = {
        "empty": {},
        "rel": {"type": "http", "url": "/mcp"},
        "plain": {"type": "http", "url": "http://example.com/mcp"},
        "ws": {"type": "ws", "url": "ws://example.com/x"},
        "local": {"type": "http", "url": "http://127.0.0.1:9000/mcp"},
        "localhost": {"type": "sse", "url": "http://localhost:9000/sse"},
        "templ": {"type": "http", "url": "${SIA_MCP_URL:-https://sia.example/mcp}"},
        "cred": {"type": "http", "url": "https://x.example/mcp",
                 "headers": {"Authorization": "Bearer abcdefghijklmnop"}},
        "apikey": {"type": "http", "url": "https://x.example/mcp",
                   "headers": {"X-Api-Key": "sk_live_0123456789abcdef"}},
        "envcred": {"type": "http", "url": "https://x.example/mcp",
                    "headers": {"Authorization": "Bearer ${TOKEN}"}},
        "uc": {"command": "node", "args": ["--key", "${user_config.API_KEY}"]},
    }
    r = validate_plugin_dir(_plugin(tmp_path, mcp=mcp))
    assert 'mcpServers.empty: entry has neither "command" nor "url" and is not loaded' in r.errors
    assert 'mcpServers.rel: url "/mcp" is not an absolute URL' in r.errors
    assert "mcpServers.uc: ${user_config.API_KEY} names an undeclared userConfig option" in r.errors
    assert len(r.errors) == 3
    assert set(r.warnings) == {
        'mcpServers.plain: url uses http:// to non-loopback host "example.com"; traffic is not encrypted',
        'mcpServers.ws: url uses ws:// to non-loopback host "example.com"; traffic is not encrypted',
        'mcpServers.cred: header "Authorization" looks like a literal credential; '
        "use ${user_config.KEY} or an environment variable",
        'mcpServers.apikey: header "X-Api-Key" looks like a literal credential; '
        "use ${user_config.KEY} or an environment variable",
    }


def test_declared_user_config_is_accepted(tmp_path):
    manifest = {**GOOD, "userConfig": {"API_KEY": {"type": "string", "title": "Key", "description": "d"}}}
    r = validate_plugin_dir(_plugin(tmp_path, manifest=manifest,
                                    mcp={"uc": {"command": "node", "args": ["${user_config.API_KEY}"]}}))
    assert r.errors == []
```

- [x] **Step 2: Run** `uv run pytest tests/test_plugin_validate_components.py -q -p no:cacheprovider`. Expected: FAIL, `ImportError: cannot import name 'has_unquoted_plugin_root'`.
- [x] **Step 3: Implement.** Scanner:

```python
_ROOT_VAR = "${CLAUDE_PLUGIN_ROOT}"


def has_unquoted_plugin_root(command: str) -> bool:
    quote: str | None = None
    i = 0
    while i < len(command):
        c = command[i]
        if c == "\\" and quote != "'":
            i += 2
            continue
        if quote is None and command.startswith(_ROOT_VAR, i):
            return True
        if c in ("'", '"') and quote in (None, c):
            quote = None if quote == c else c
        i += 1
    return False
```

  `_check_hooks`: for each `kind == "hook"` component, skip when `payload.get("args")` is a non-empty list or `str(payload.get("shell", "")).lower() == "powershell"`; warn per Decision 3 with `event = str(payload.get("cc_event", ""))` and `cmd[:60]`. `_check_mcp`: for each `kind == "mcp_server"` component, `cfg = payload.get("config")`; not a dict or neither key: the dropped error and continue; user_config refs over `json.dumps(cfg)`; when `cfg.get("url")` is a string and `"command"` is absent: the absolute and plaintext checks with `urllib.parse.urlsplit` (`host = parts.hostname or ""`; loopback via `host == "localhost" or host.endswith(".localhost")` or `ipaddress.ip_address(host).is_loopback` inside `try/except ValueError`); headers: when `cfg.get("headers")` is a dict, each string value per Decision 8 (`_CRED_SCHEME = re.compile(r"(?i)^(bearer|basic|token)\s+\S{8,}$")`, `_CRED_NAME = re.compile(r"(?i)auth|token|key|secret|password")`, `_CRED_VALUE = re.compile(r"[A-Za-z0-9._~+/=_\-]{16,}")` with `fullmatch`).
- [x] **Step 4: Run** `uv run pytest tests/test_plugin_validate_components.py tests/test_plugin_validate_plugin.py -q -p no:cacheprovider`. Expected: PASS. `uv run mypy .`: `Success`.
- [x] **Step 5: Commit** `feat(plugins): validator hook quoting and MCP entry checks` (trailer).

### Task 3a: Open-standard skill frontmatter warnings (D86)

**Files:**
- Modify: `packages/ziro-core/src/ziro/plugins/validate.py` (`validate_plugin_dir` step 10, new `_check_skills`)
- Test: `tests/test_plugin_validate_skills.py`

**Interfaces:**
- Consumes: PR 2 (D86) `ziro.skills.frontmatter.validate_open_standard(fm: Mapping[str, object]) -> list[str]` (the single parser's Agent Skills open-standard rules: `name` 1 to 64 chars of lowercase letters, digits and single hyphens with no leading or trailing hyphen, `description` 1 to 1,024 chars, `compatibility` up to 500 chars, `metadata` a string-to-string map, and so on; an empty list when the frontmatter conforms); PR 2 skill component `payload["frontmatter"]` (the raw frontmatter dict, stored by PR 2's `apply_frontmatter` at the end of `import_claude_code`) and `payload["skill_id"]` (PR 1).
- Produces:
  - `SKILL_NAME_FOLDER: str = 'skills.{folder}: name "{name}" differs from its folder name; Claude Code uses the name, the Agent Skills standard requires them to match'` (a `str.format` template; Decision 19).
  - `def _check_skills(components: Sequence[PluginComponent], plugin_dir: Path, report: ValidationReport) -> None`, called from `validate_plugin_dir` as step 10 (after Task 3's step 9): for each `kind == "skill"` component, `fm = comp.payload.get("frontmatter")`; skip when it is not a `Mapping`; `folder = str(comp.payload.get("skill_id") or Path(comp.path).parent.name or plugin_dir.name)`; every string of `validate_open_standard(fm)` becomes the warning `f"skills.{folder}: {msg}"`; when `fm.get("name")` is a non-empty `str` that differs from `folder`, the warning `SKILL_NAME_FOLDER.format(folder=folder, name=name)`. Warnings only, never errors (D86: CC accepts both forms and the override). `validate_open_standard` is imported inside `_check_skills` (keeps `validate.py` import-light; `ziro.skills` is not imported at module top). Commands get no open-standard check (the standard covers skills; a command's name comes from its file name).

- [x] **Step 1: Write the failing tests**

```python
# tests/test_plugin_validate_skills.py
import json
from pathlib import Path

from ziro.plugins.validate import validate_plugin_dir
from ziro.skills.frontmatter import validate_open_standard

GOOD = {"name": "p", "version": "1.0.0", "description": "d", "author": "a"}


def _plugin(tmp_path: Path, skills: dict[str, str]) -> Path:
    d = tmp_path / "p"
    (d / ".claude-plugin").mkdir(parents=True)
    (d / ".claude-plugin" / "plugin.json").write_text(json.dumps(GOOD), encoding="utf-8")
    for folder, text in skills.items():
        (d / "skills" / folder).mkdir(parents=True)
        (d / "skills" / folder / "SKILL.md").write_text(text, encoding="utf-8")
    return d


def test_conforming_skill_has_no_warning(tmp_path):
    r = validate_plugin_dir(_plugin(tmp_path, {"good-skill": "---\nname: good-skill\ndescription: Does a thing.\n---\nb\n"}))
    assert r.warnings == [] and r.result() == "passed"


def test_open_standard_violations_are_warnings_from_the_single_parser(tmp_path):
    fm = {"name": "Bad--Name", "description": "x" * 1100, "metadata": {"k": 1}}
    expected = [f"skills.Bad--Name: {m}" for m in validate_open_standard(fm)]
    assert expected  # the parser reports at least the name, description and metadata rules
    text = "---\nname: Bad--Name\ndescription: " + "x" * 1100 + "\nmetadata:\n  k: 1\n---\nb\n"
    r = validate_plugin_dir(_plugin(tmp_path, {"Bad--Name": text}))
    assert [w for w in r.warnings if w.startswith("skills.")] == expected
    assert r.errors == [] and r.result() == "passed_with_warnings" and r.result(strict=True) == "failed"


def test_name_differing_from_folder_is_a_warning(tmp_path):
    r = validate_plugin_dir(_plugin(tmp_path, {"folder-a": "---\nname: other-name\ndescription: d\n---\nb\n"}))
    assert r.warnings == ['skills.folder-a: name "other-name" differs from its folder name; '
                          "Claude Code uses the name, the Agent Skills standard requires them to match"]
    assert r.errors == []


def test_cc_allowed_tools_forms_do_not_warn(tmp_path):
    skills = {
        "space-form": "---\nname: space-form\ndescription: d\nallowed-tools: Read Grep\n---\nb\n",
        "comma-form": "---\nname: comma-form\ndescription: d\nallowed-tools: Read, Grep\n---\nb\n",
        "list-form": "---\nname: list-form\ndescription: d\nallowed-tools:\n  - Read\n  - Grep\n---\nb\n",
    }
    assert validate_plugin_dir(_plugin(tmp_path, skills)).warnings == []
```

- [x] **Step 2: Run** `uv run pytest tests/test_plugin_validate_skills.py -q -p no:cacheprovider`. Expected: FAIL: `test_open_standard_violations_are_warnings_from_the_single_parser` and `test_name_differing_from_folder_is_a_warning` (no `skills.` warnings yet); the other two pass. An `ImportError` on `ziro.skills.frontmatter` means PR 2's D86 seam is missing: stop (runbook stop rule) and log it.
- [x] **Step 3: Implement** the interfaces above. Keep the folder and messages ASCII; `folder` and `name` are the user's own text (allowed by Global Constraints).
- [x] **Step 4: Run** `uv run pytest tests/test_plugin_validate_skills.py tests/test_plugin_validate_plugin.py tests/test_plugin_validate_components.py -q -p no:cacheprovider`. Expected: PASS. `uv run mypy .`: `Success`.
- [x] **Step 5: Commit** `feat(plugins): validator warns on open-standard skill frontmatter (D86)` (trailer).

### Task 4: Marketplace directory checks

**Files:**
- Modify: `packages/ziro-core/src/ziro/plugins/validate.py`
- Test: `tests/test_plugin_validate_marketplace.py`

**Interfaces:**
- Consumes: PR 1 `ziro.plugins.manifest.resolve_path(plugin_dir: Path, rel: str, *, key: str, errors: list[str]) -> Path | None` (spec 3.2 strings).
- Produces:
  - `MARKETPLACE_LOCATIONS: tuple[str, ...] = (".claude-plugin/marketplace.json", ".agents/plugins/marketplace.json", "marketplace.json")`; `KNOWN_MARKETPLACE_KEYS`, `KNOWN_SOURCE_KINDS` (Decision 9).
  - `def find_marketplace_file(directory: Path) -> Path | None`.
  - `def validate_marketplace(market_file: Path, *, market_dir: Path) -> ValidationReport` (kind `marketplace`, `name` = the JSON `name` when a string). Order: JSON parse (`json.JSONDecodeError` gives the Decision 3 string with `exc.msg`, `exc.lineno`, `exc.colno`; return), object check (return), required fields, unknown keys (sorted), marketplace name via `check_name(name, what="Marketplace", reserved=False)`, entries (in index order: required fields, `check_name(entry_name)`, duplicate names, source checks, version check), then `renames`.

- [x] **Step 1: Write the failing tests**

```python
# tests/test_plugin_validate_marketplace.py
import json
from pathlib import Path

from ziro.plugins.validate import validate_marketplace

OWNER = {"name": "o"}


def _market(tmp_path: Path, data: dict | str, plugins: dict[str, dict] | None = None) -> tuple[Path, Path]:
    d = tmp_path / "m"
    (d / ".claude-plugin").mkdir(parents=True)
    f = d / ".claude-plugin" / "marketplace.json"
    f.write_text(data if isinstance(data, str) else json.dumps(data), encoding="utf-8")
    for rel, manifest in (plugins or {}).items():
        (d / rel / ".claude-plugin").mkdir(parents=True, exist_ok=True)
        (d / rel / ".claude-plugin" / "plugin.json").write_text(json.dumps(manifest), encoding="utf-8")
    return f, d


def _v(tmp_path, data, plugins=None):
    f, d = _market(tmp_path, data, plugins)
    return validate_marketplace(f, market_dir=d)


def test_clean_marketplace_passes(tmp_path):
    r = _v(tmp_path, {"name": "m", "owner": OWNER, "plugins": [{"name": "a", "source": "./plugins/a"}]},
           {"plugins/a": {"name": "a", "version": "1.0.0"}})
    assert (r.kind, r.name, r.errors, r.warnings) == ("marketplace", "m", [], [])


def test_bad_json(tmp_path):
    r = _v(tmp_path, "{oops")
    assert r.result() == "failed" and r.errors[0].startswith("marketplace.json is not valid JSON: ")
    assert " at line 1 column " in r.errors[0]


def test_required_fields(tmp_path):
    r = _v(tmp_path, {"owner": "me", "plugins": {}})
    assert r.errors == ['marketplace.json: missing required field "name"',
                        'marketplace.json: "owner" must be an object with a "name"',
                        'marketplace.json: "plugins" must be a list']


def test_entry_rules(tmp_path):
    r = _v(tmp_path, {"name": "m", "owner": OWNER, "id": "x", "plugins": [
        {"source": "./a"},
        {"name": "b"},
        {"name": "c", "source": "../evil"},
        {"name": "d", "source": {"source": "git-subdir", "url": "https://x/y.git", "path": "a/../../b"}},
        {"name": "e", "source": {"source": "ftp", "url": "ftp://x"}},
        {"name": "claude-x", "source": {"source": "github", "repo": "o/r"}},
        {"name": "f", "source": "https://github.com/o/f.git"},
        {"name": "f", "source": "https://github.com/o/f2.git"},
    ]})
    assert r.errors == [
        'plugins[0]: missing required field "name"',
        'plugins[1]: missing required field "source"',
        'plugins[2] "c": source must not contain ".."',
        'plugins[3] "d": source must not contain ".."',
        'plugins[4] "e": unknown source type "ftp"',
        'Plugin name "claude-x" is reserved: it passes as one of Anthropic\'s own',
        'Duplicate plugin name "f" in marketplace.json',
    ]
    assert r.warnings == ['Unknown top-level field "id" in marketplace.json']


def test_missing_local_source_is_warning(tmp_path):
    r = _v(tmp_path, {"name": "m", "owner": OWNER, "plugins": [{"name": "a", "source": "./plugins/a"}]})
    assert r.errors == [] and any("path not found" in w for w in r.warnings)


def test_version_mismatch_exact_string(tmp_path):
    r = _v(tmp_path, {"name": "m", "owner": OWNER,
                      "plugins": [{"name": "a", "source": "./plugins/a", "version": "1.0.0"}]},
           {"plugins/a": {"name": "a", "version": "1.1.0"}})
    assert r.warnings == ['Entry declares version "1.0.0" but plugins/a/.claude-plugin/plugin.json says "1.1.0"']


def test_root_source_version_mismatch(tmp_path):
    r = _v(tmp_path, {"name": "m", "owner": OWNER, "plugins": [{"name": "a", "source": "./", "version": "2"}]},
           {".": {"name": "a", "version": "3"}})
    assert r.warnings == ['Entry declares version "2" but .claude-plugin/plugin.json says "3"']


def test_renames_chain(tmp_path):
    r = _v(tmp_path, {"name": "m", "owner": OWNER,
                      "plugins": [{"name": "a", "source": "https://x/a.git"}],
                      "renames": {"old": "mid", "mid": "a", "gone": None,
                                  "loop1": "loop2", "loop2": "loop1", "dangling": "nope", "bad": 3}})
    assert sorted(r.errors) == sorted([
        "renames.loop1: chain does not resolve", "renames.loop2: chain does not resolve",
        "renames.dangling: chain does not resolve", "renames.bad: chain does not resolve"])
    assert _v(tmp_path / "x", {"name": "m", "owner": OWNER, "plugins": [], "renames": []}).errors == [
        "renames must be an object"]


def test_official_marketplace_name_is_not_reserved(tmp_path):
    r = _v(tmp_path, {"name": "claude-plugins-official", "owner": OWNER, "plugins": []})
    assert r.result() == "passed"
```

- [x] **Step 2: Run** `uv run pytest tests/test_plugin_validate_marketplace.py -q -p no:cacheprovider`. Expected: FAIL, `ImportError: cannot import name 'validate_marketplace'`.
- [x] **Step 3: Implement** per Decision 9. Source handling per entry (`label = f'plugins[{i}] "{name}"'`):

```python
def _has_dotdot(path: str) -> bool:
    return any(seg == ".." for seg in re.split(r"[\\/]", path))


def _is_remote(src: str) -> bool:
    return "://" in src or src.startswith("git@") or src.endswith(".git")
```

  An entry that is not an object, or lacks `name` or `source`, gets its missing-field error and no further checks. String source: `""`, `"."`, `"./"` resolve to `market_dir`; `_has_dotdot` is the `..` error; `_is_remote` skips; otherwise `errs: list[str] = []; p = resolve_path(market_dir, src, key=f"plugins[{i}].source", errors=errs)` with each `errs` string an error when it contains `escapes`, else a warning. Object source: `kind = str(src.get("source", ""))` must be in `KNOWN_SOURCE_KINDS`; a string `path` with `_has_dotdot` is the `..` error; `kind == "local"` with a string `path` goes through the same `resolve_path` branch. Version check per Decision 9 with `rel = (src_dir / ".claude-plugin").relative_to(market_dir).as_posix()` (`ValueError` falls back to the absolute POSIX path; for `src_dir == market_dir` it is `.claude-plugin`). Renames:

```python
def _rename_resolves(start: str, renames: Mapping[str, object], names: set[str]) -> bool:
    seen: set[str] = set()
    cur = start
    while cur in renames:
        if cur in seen:
            return False
        seen.add(cur)
        nxt = renames[cur]
        if nxt is None:
            return True
        if not isinstance(nxt, str):
            return False
        cur = nxt
    return cur in names
```

- [x] **Step 4: Run** the same command. Expected: PASS. `uv run mypy .`: `Success`.
- [x] **Step 5: Commit** `feat(plugins): validate marketplace.json entries, sources and renames` (trailer).

### Task 5: `validate_path`, rendering and `ziro plugin validate`

**Files:**
- Modify: `packages/ziro-core/src/ziro/plugins/validate.py`, `packages/ziro-cli/src/ziro_cli/cli/plugin.py` (`build_parser`, `run`, new `_validate`, module docstring command list)
- Test: `tests/test_plugin_validate_cli.py`

**Interfaces:**
- Consumes: `ziro.plugins.discovery._looks_like_plugin(d: Path) -> bool` (existing).
- Produces:
  - `def validate_path(path: Path) -> list[ValidationReport]` (Decision 10).
  - `def render_text(reports: Sequence[ValidationReport], *, strict: bool = False) -> str` and `def to_json(reports: Sequence[ValidationReport], *, strict: bool = False) -> dict[str, object]` (Decision 11).
  - CLI: `ziro plugin validate <path> [--strict] [--json]`; `_validate(args) -> int` returns 1 when `overall(...) == "failed"`, else 0. The validator never builds the plugin registry.

- [x] **Step 1: Write the failing tests**

```python
# tests/test_plugin_validate_cli.py
import json
from pathlib import Path

import pytest

from ziro_cli.cli.plugin import run

GOOD = {"name": "good-plugin", "version": "1.0.0", "description": "d", "author": "a"}


def _plugin(root: Path, manifest: dict) -> Path:
    d = root / "good-plugin"
    (d / ".claude-plugin").mkdir(parents=True)
    (d / ".claude-plugin" / "plugin.json").write_text(json.dumps(manifest), encoding="utf-8")
    (d / "skills" / "s").mkdir(parents=True)
    (d / "skills" / "s" / "SKILL.md").write_text("---\nname: s\ndescription: d\n---\nb\n", encoding="utf-8")
    return d


def _last(capsys) -> str:
    return capsys.readouterr().out.rstrip().splitlines()[-1]


def test_pass(tmp_path, capsys):
    assert run(["validate", str(_plugin(tmp_path, GOOD))]) == 0
    assert _last(capsys) == "Validation passed"


def test_warnings_pass_unless_strict(tmp_path, capsys):
    d = _plugin(tmp_path, {"name": "good-plugin"})
    assert run(["validate", str(d)]) == 0
    assert _last(capsys) == "Validation passed with warnings"
    assert run(["validate", str(d), "--strict"]) == 1
    assert _last(capsys) == "Validation failed"


def test_errors_fail_and_text_is_ascii(tmp_path, capsys):
    assert run(["validate", str(_plugin(tmp_path, {**GOOD, "name": "claude"}))]) == 1
    out = capsys.readouterr().out
    out.encode("ascii")
    assert f"Validating plugin {tmp_path / 'good-plugin'}" in out
    assert '  error: Plugin name "claude" is reserved: it passes as one of Anthropic\'s own' in out
    assert out.rstrip().endswith("Validation failed")


def test_json_output(tmp_path, capsys):
    assert run(["validate", str(_plugin(tmp_path, {"name": "good-plugin"})), "--json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["result"] == "passed_with_warnings" and data["strict"] is False
    (rep,) = data["reports"]
    assert set(rep) == {"kind", "path", "name", "result", "errors", "warnings", "notes"}
    assert rep["kind"] == "plugin" and rep["name"] == "good-plugin" and len(rep["warnings"]) == 3


def test_marketplace_dir_and_file_and_both(tmp_path, capsys):
    m = tmp_path / "m"
    (m / ".claude-plugin").mkdir(parents=True)
    (m / ".claude-plugin" / "marketplace.json").write_text(
        json.dumps({"name": "m", "owner": {"name": "o"}, "plugins": []}), encoding="utf-8")
    assert run(["validate", str(m), "--json"]) == 0
    assert [r["kind"] for r in json.loads(capsys.readouterr().out)["reports"]] == ["marketplace"]
    assert run(["validate", str(m / ".claude-plugin" / "marketplace.json"), "--json"]) == 0
    assert [r["kind"] for r in json.loads(capsys.readouterr().out)["reports"]] == ["marketplace"]
    (m / ".claude-plugin" / "plugin.json").write_text(json.dumps({**GOOD, "name": "m"}), encoding="utf-8")
    assert run(["validate", str(m), "--json"]) == 0
    assert [r["kind"] for r in json.loads(capsys.readouterr().out)["reports"]] == ["plugin", "marketplace"]


def test_plugin_json_file_target(tmp_path, capsys):
    d = _plugin(tmp_path, GOOD)
    assert run(["validate", str(d / ".claude-plugin" / "plugin.json"), "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["reports"][0]["path"] == str(d)


def test_missing_and_non_plugin_paths(tmp_path, capsys):
    assert run(["validate", str(tmp_path / "nope")]) == 1
    assert f"{(tmp_path / 'nope').as_posix()} does not exist" in capsys.readouterr().out
    (tmp_path / "empty").mkdir()
    assert run(["validate", str(tmp_path / "empty")]) == 1
    assert "is not a plugin or marketplace directory" in capsys.readouterr().out


def test_validate_does_not_build_the_registry(tmp_path):
    import ziro.plugins.discovery as disc
    seeded = disc._REGISTRY
    run(["validate", str(_plugin(tmp_path, GOOD))])
    assert disc._REGISTRY is seeded
```

- [x] **Step 2: Run** `uv run pytest tests/test_plugin_validate_cli.py -q -p no:cacheprovider`. Expected: FAIL, `SystemExit: 2` from argparse (`invalid choice: 'validate'`).
- [x] **Step 3: Implement.** `validate_path`: `p = path` (no `resolve()`, so report paths match what the user typed); a file named `plugin.json` whose parent is `.claude-plugin` gives `[validate_plugin_dir(p.parent.parent)]`; a file named `marketplace.json` gives `[validate_marketplace(p, market_dir=<p.parent.parent when parent is .claude-plugin, p.parent.parent.parent when parent is plugins under .agents, else p.parent>)]`; a directory per Decision 10 (plugin report first). `render_text` per Decision 11 (`f"Validating {r.kind} {r.path}"`, then `f"  error: {m}"` and so on). `to_json` with `"path": str(r.path)`. CLI: in `build_parser`, `va = sub.add_parser("validate", help="Check a plugin or marketplace directory.")`, `va.add_argument("path")`, `va.add_argument("--strict", action="store_true", help="Treat warnings as failures.")`, `va.add_argument("--json", action="store_true", help="Print the result as JSON.")`; in `run`, `if args.cmd == "validate": return _validate(args)` before the other branches (no `_register_preapproved_best_effort`); `_validate` imports `ziro.plugins.validate` lazily, prints `json.dumps(to_json(...), indent=2)` or `render_text(...)`.
- [x] **Step 4: Run** `uv run pytest tests/test_plugin_validate_cli.py tests/test_plugin_cli.py -q -p no:cacheprovider`. Expected: PASS. `uv run mypy .`: `Success`.
- [x] **Step 5: Commit** `feat(cli): ziro plugin validate with --strict and --json` (trailer).

### Task 6: `ziro.plugins.inline` (env list, zip, disable flags, loading)

**Files:**
- Create: `packages/ziro-core/src/ziro/plugins/inline.py`
- Test: `tests/test_plugin_inline.py`

**Interfaces:**
- Consumes: `import_claude_code` (PR 1 sets `Plugin.origin` and `import_errors`), `ziro.core.paths.resolve_user_root`, `ziro.plugins.discovery._looks_like_plugin`; PR 5 `ziro.plugins.fetchers.safe_extract(archive, dest, *, strip_top)` and `FetchError`; PR 4 `ziro.plugins.cc_settings.load_cc_settings` (`CCSettings.enabled_plugins`). All imported inside functions (`discovery` imports this module lazily, Task 7).
- Produces (module `ziro.plugins.inline`):
  - `INLINE_MARKET = "inline"`; `ENV_VAR = "ZIRO_PLUGIN_DIRS"` (no caps here: they are PR 5's).
  - `class InlinePluginError(ValueError)`.
  - `def plugin_dirs_from_env(environ: Mapping[str, str] | None = None) -> list[Path]` (split on `os.pathsep`, strip, skip empty, `expanduser()`).
  - `def extract_plugin_zip(zip_path: Path, *, cache_root: Path | None = None) -> Path` (Decision 16; `cache_root` defaults to `resolve_user_root() / "plugins" / ".inline"`).
  - `def materialize_plugin_path(path: Path, *, cache_root: Path | None = None) -> Path` (a dir that looks like a plugin is returned resolved; a `.zip` file (case-insensitive suffix) is extracted; anything else raises `InlinePluginError(f"{path}: not a plugin directory or .zip")`).
  - `def disabled_inline_names(*, project_dir: Path | None, enabled_state: Mapping[str, bool]) -> set[str]` (Decision 15).
  - `def load_inline_plugins(paths: Sequence[Path], *, project_dir: Path | None, enabled_state: Mapping[str, bool], cache_root: Path | None = None) -> list[Plugin]` (Decisions 13 to 15; per path `try/except Exception` logs `logger.warning("--plugin-dir {}: {}", path, exc)` and continues; a name that is empty or matches `[\s/\\:@]` is logged and skipped; disabled names log `logger.info("--plugin-dir {}@inline is disabled by settings", name)`; duplicates log `logger.warning("--plugin-dir {}@inline is given twice; keeping {}", name, first_dir)`).

- [x] **Step 1: Write the failing tests**

```python
# tests/test_plugin_inline.py
import json
import os
import zipfile
from pathlib import Path

import pytest
from loguru import logger

from ziro.plugins import inline


def _plugin(root: Path, name: str = "foo", *, manifest: bool = True) -> Path:
    d = root / name
    (d / "skills" / "s").mkdir(parents=True)
    (d / "skills" / "s" / "SKILL.md").write_text("---\nname: s\ndescription: d\n---\nb\n", encoding="utf-8")
    if manifest:
        (d / ".claude-plugin").mkdir()
        (d / ".claude-plugin" / "plugin.json").write_text(json.dumps({"name": name}), encoding="utf-8")
    return d


def _zip(path: Path, entries: dict[str, str]) -> Path:
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, text in entries.items():
            zf.writestr(name, text)
    return path


ZIP_PLUGIN = {"zp/.claude-plugin/plugin.json": json.dumps({"name": "zp"}),
              "zp/skills/s/SKILL.md": "---\nname: s\ndescription: d\n---\nb\n"}


def test_env_list_uses_os_pathsep(tmp_path):
    env = {"ZIRO_PLUGIN_DIRS": f"{tmp_path / 'a'}{os.pathsep}{os.pathsep} {tmp_path / 'b'} "}
    assert inline.plugin_dirs_from_env(env) == [tmp_path / "a", tmp_path / "b"]
    assert inline.plugin_dirs_from_env({}) == []


def test_zip_extracts_once_per_content(tmp_path):
    z = _zip(tmp_path / "zp.zip", ZIP_PLUGIN)
    root = inline.extract_plugin_zip(z, cache_root=tmp_path / "cache")
    assert (root / ".claude-plugin" / "plugin.json").is_file() and root.name == "zp"
    assert inline.extract_plugin_zip(z, cache_root=tmp_path / "cache") == root
    _zip(z, {**ZIP_PLUGIN, "zp/README.md": "changed"})
    assert inline.extract_plugin_zip(z, cache_root=tmp_path / "cache") != root


def test_zip_root_layout_named_after_stem(tmp_path):
    z = _zip(tmp_path / "rootplug.zip", {"skills/s/SKILL.md": "---\nname: s\n---\nb\n"})
    assert inline.extract_plugin_zip(z, cache_root=tmp_path / "c").name == "rootplug"


@pytest.mark.parametrize("bad", ["../evil.txt", "/abs.txt", "C:/x.txt", "a/../../b.txt"])
def test_zip_slip_refused_before_writing(tmp_path, bad):
    z = _zip(tmp_path / "evil.zip", {**ZIP_PLUGIN, bad: "x"})
    with pytest.raises(inline.InlinePluginError):
        inline.extract_plugin_zip(z, cache_root=tmp_path / "c")
    assert not (tmp_path / "evil.txt").exists() and not any((tmp_path / "c").rglob("*.txt"))


def test_zip_caps_are_pr5s(tmp_path, monkeypatch):
    from ziro.plugins import fetchers
    z = _zip(tmp_path / "zp.zip", ZIP_PLUGIN)
    monkeypatch.setattr(fetchers, "MAX_ENTRIES", 1)
    with pytest.raises(inline.InlinePluginError, match="entries"):
        inline.extract_plugin_zip(z, cache_root=tmp_path / "c1")
    monkeypatch.setattr(fetchers, "MAX_ENTRIES", 100_000)
    monkeypatch.setattr(fetchers, "MAX_RATIO", 0)
    with pytest.raises(inline.InlinePluginError, match="ratio"):
        inline.extract_plugin_zip(z, cache_root=tmp_path / "c2")


def test_not_a_plugin_raises(tmp_path):
    (tmp_path / "empty").mkdir()
    with pytest.raises(inline.InlinePluginError):
        inline.materialize_plugin_path(tmp_path / "empty")


def test_disabled_names_from_cc_settings_and_ziro_state(tmp_path, monkeypatch):
    claude = tmp_path / ".claude"; claude.mkdir()
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(claude))   # PR 4's user settings dir (D67)
    (claude / "settings.json").write_text(json.dumps({"enabledPlugins": {"a@inline": False, "b@inline": False}}), encoding="utf-8")
    proj = tmp_path / "ws"; (proj / ".claude").mkdir(parents=True)
    (proj / ".claude" / "settings.json").write_text(json.dumps({"enabledPlugins": {"c@inline": False}}), encoding="utf-8")
    (proj / ".claude" / "settings.local.json").write_text(json.dumps({"enabledPlugins": {"b@inline": True}}), encoding="utf-8")
    got = inline.disabled_inline_names(project_dir=proj,
                                       enabled_state={"d@inline": False, "inline/e": False, "inline/f": True})
    assert got == {"a", "c", "d", "e"}


def test_load_inline_plugins(tmp_path):
    a = _plugin(tmp_path / "src", "foo")
    b = _plugin(tmp_path / "src2", "foo")
    off = _plugin(tmp_path / "src3", "off")
    z = _zip(tmp_path / "zp.zip", ZIP_PLUGIN)
    seen: list[str] = []
    hid = logger.add(lambda m: seen.append(str(m)), level="INFO")
    try:
        plugins = inline.load_inline_plugins(
            [a, b, off, z, tmp_path / "missing"], project_dir=None,
            enabled_state={"off@inline": False}, cache_root=tmp_path / "cache")
    finally:
        logger.remove(hid)
    assert [(p.id, p.origin) for p in plugins] == [("inline/foo", "inline"), ("inline/zp", "inline")]
    assert plugins[0].source is not None and Path(plugins[0].source.locator) == a.resolve()
    text = "\n".join(seen)
    assert "foo@inline is given twice" in text and "off@inline is disabled by settings" in text
    assert "missing" in text
```

- [x] **Step 2: Run** `uv run pytest tests/test_plugin_inline.py -q -p no:cacheprovider`. Expected: FAIL, `ImportError: cannot import name 'inline' from 'ziro.plugins'`.
- [x] **Step 3: Implement** per Interfaces and Decisions 13 to 16. Zip core (PR 5's extractor validates every entry before writing anything):

```python
def extract_plugin_zip(zip_path: Path, *, cache_root: Path | None = None) -> Path:
    from ziro.plugins.fetchers import FetchError, safe_extract

    base = cache_root if cache_root is not None else resolve_user_root() / "plugins" / ".inline"
    root = base / hashlib.sha256(zip_path.read_bytes()).hexdigest()[:12]
    dest = root / zip_path.stem
    if (root / ".complete").is_file():
        return _plugin_root(dest)
    tmp = root.with_name(root.name + ".tmp")
    shutil.rmtree(tmp, ignore_errors=True)
    try:
        safe_extract(zip_path, tmp / zip_path.stem, strip_top=False)
    except (FetchError, OSError) as exc:
        shutil.rmtree(tmp, ignore_errors=True)
        raise InlinePluginError(f"{zip_path.name}: {exc}") from exc
    (tmp / ".complete").write_text("", encoding="utf-8")
    shutil.rmtree(root, ignore_errors=True)
    tmp.replace(root)
    return _plugin_root(dest)
```

  `_plugin_root(dest)`: `dest` when `_looks_like_plugin(dest)`; else the single non-dot subdirectory when there is exactly one and it looks like a plugin; else `InlinePluginError(f"{dest.name}: no plugin found in the archive")`. `disabled_inline_names` takes `load_cc_settings(project_dir).enabled_plugins` (PR 4 already merged user, project and local), keeps keys ending `@inline` whose value `is False`, then adds the Ziro-state keys. `load_inline_plugins` sets `plugin.id = f"{INLINE_MARKET}/{plugin.name}"` and `plugin.origin = "inline"`; it never writes any state file.
- [x] **Step 4: Run** the same command. Expected: PASS. `uv run mypy .`: `Success`.
- [x] **Step 5: Commit** `feat(plugins): session-only inline plugins from dirs and zips` (trailer).

### Task 7: Fold inline plugins into discovery

**Files:**
- Modify: `packages/ziro-core/src/ziro/plugins/discovery.py` (`discover_plugins`, module docstring)
- Test: `tests/test_plugin_inline_discovery.py`

**Interfaces:**
- Consumes: Task 6; `trust.record_plugin_trust`, `trust.plugin_dangerous_allowed` (existing); `discovery.enabled_plugin_mcp_servers(*, headless, active_ids)` (existing public name).
- Produces: `discover_plugins(*, native_roots=None, claude_code_dir=None, enabled_state=None, inline_dirs: list[Path] | None = None) -> list[Plugin]` (keep every keyword PR 1 to 6 added). `inline_dirs=None` means `inline.plugin_dirs_from_env()`. After all other sources are merged into the `seen` dict and before the enabled-flag pass: `load_inline_plugins(inline_dirs, project_dir=cc_settings.default_project_dir(), enabled_state=enabled_state)`, then for each inline plugin delete every `seen` entry whose `Plugin.name` equals its name with `logger.info("--plugin-dir {}@inline replaces installed plugin {} for this session", name, pid)`, then `seen[ip.id] = ip`. Import `inline` and `cc_settings` inside the function. `reload_registry` and `/reload-plugins` are unchanged: they call `discover_plugins()` with defaults, which re-reads the env list and re-extracts a changed zip.

- [x] **Step 1: Write the failing tests**

```python
# tests/test_plugin_inline_discovery.py
import json
import os
from pathlib import Path

import pytest
from loguru import logger

from ziro.core import trust
from ziro.plugins import discovery


@pytest.fixture(autouse=True)
def _env(tmp_path, monkeypatch):
    monkeypatch.setenv("ZIRO_WORKSPACE", str(tmp_path / "ws"))
    monkeypatch.delenv("ZIRO_PLUGIN_DIRS", raising=False)
    monkeypatch.delenv("ZIRO_STRICT_SECURITY", raising=False)
    (tmp_path / "ws").mkdir()


def _plugin(root: Path, name: str, *, desc: str = "d", stdio: bool = False) -> Path:
    d = root / name
    (d / ".claude-plugin").mkdir(parents=True)
    (d / ".claude-plugin" / "plugin.json").write_text(json.dumps({"name": name, "description": desc}), encoding="utf-8")
    (d / "skills" / "s").mkdir(parents=True)
    (d / "skills" / "s" / "SKILL.md").write_text("---\nname: s\ndescription: d\n---\nb\n", encoding="utf-8")
    if stdio:
        (d / ".mcp.json").write_text(json.dumps({"mcpServers": {"g": {"command": "uvx", "args": ["x"]}}}), encoding="utf-8")
    return d


def _discover(tmp_path, **kw):
    return discovery.discover_plugins(claude_code_dir=tmp_path / "cc" / "plugins", enabled_state={}, **kw)


def _state_files(tmp_path):
    names = ("installed.json", "plugins_state.json", "trusted.json", "threads.json")
    roots = (tmp_path, Path(os.environ["ZIRO_HOME"]))
    return sorted(str(p) for r in roots for p in r.rglob("*.json") if p.name in names)


def test_inline_replaces_installed_and_writes_no_state(tmp_path):
    native = tmp_path / "native"
    _plugin(native, "foo", desc="installed")
    inl = _plugin(tmp_path / "dev", "foo", desc="dev copy")
    before = _state_files(tmp_path)
    seen: list[str] = []
    hid = logger.add(lambda m: seen.append(str(m)), level="INFO")
    try:
        plugins = _discover(tmp_path, native_roots=[native], inline_dirs=[inl])
    finally:
        logger.remove(hid)
    assert [(p.id, p.description) for p in plugins] == [("inline/foo", "dev copy")]
    assert any("foo@inline replaces installed plugin local/foo for this session" in s for s in seen)
    assert _state_files(tmp_path) == before


def test_inline_replaces_claude_code_install(tmp_path):
    cc = tmp_path / "cc" / "plugins"
    installed = _plugin(tmp_path / "cache", "bar")
    cc.mkdir(parents=True)
    (cc / "installed_plugins.json").write_text(json.dumps(
        {"plugins": {"bar@mkt": [{"installPath": str(installed), "scope": "user"}]}}), encoding="utf-8")
    plugins = _discover(tmp_path, native_roots=[], inline_dirs=[_plugin(tmp_path / "dev", "bar")])
    assert [p.id for p in plugins] == ["inline/bar"]


def test_env_default_and_reload_rereads(tmp_path, monkeypatch):
    d = _plugin(tmp_path / "dev", "foo", desc="v1")
    monkeypatch.setenv("ZIRO_PLUGIN_DIRS", str(d))
    reg = discovery.reload_registry(native_roots=[], claude_code_dir=tmp_path / "cc" / "plugins", enabled_state={})
    assert [(p.id, p.description) for p in reg.plugins()] == [("inline/foo", "v1")]
    (d / ".claude-plugin" / "plugin.json").write_text(json.dumps({"name": "foo", "description": "v2"}), encoding="utf-8")
    reg = discovery.reload_registry(native_roots=[], claude_code_dir=tmp_path / "cc" / "plugins", enabled_state={})
    assert [p.description for p in reg.plugins()] == ["v2"]


def test_disabled_inline_keeps_installed(tmp_path, monkeypatch):
    native = tmp_path / "native"
    _plugin(native, "foo", desc="installed")
    claude = tmp_path / "cc"
    claude.mkdir()
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(claude))   # PR 4's user settings dir (D67)
    (claude / "settings.json").write_text(json.dumps({"enabledPlugins": {"foo@inline": False}}), encoding="utf-8")
    plugins = _discover(tmp_path, native_roots=[native], inline_dirs=[_plugin(tmp_path / "dev", "foo")])
    assert [(p.id, p.description) for p in plugins] == [("local/foo", "installed")]


def test_inline_trust_is_keyed_by_content_hash(tmp_path, monkeypatch):
    d = _plugin(tmp_path / "dev", "foo", stdio=True)
    monkeypatch.setenv("ZIRO_PLUGIN_DIRS", str(d))
    discovery.reload_registry(native_roots=[], claude_code_dir=tmp_path / "cc" / "plugins", enabled_state={})
    assert discovery.enabled_plugin_mcp_servers(active_ids={"inline/foo"}) == {}
    trust.record_plugin_trust("inline/foo", d.resolve())
    assert len(discovery.enabled_plugin_mcp_servers(active_ids={"inline/foo"})) == 1
    (d / "skills" / "s" / "SKILL.md").write_text("edited\n", encoding="utf-8")
    assert discovery.enabled_plugin_mcp_servers(active_ids={"inline/foo"}) == {}
    monkeypatch.setenv("ZIRO_STRICT_SECURITY", "1")
    trust.record_plugin_trust("inline/foo", d.resolve())
    assert discovery.enabled_plugin_mcp_servers(active_ids={"inline/foo"}) == {}
```

- [x] **Step 2: Run** `uv run pytest tests/test_plugin_inline_discovery.py -q -p no:cacheprovider`. Expected: FAIL, `TypeError: discover_plugins() got an unexpected keyword argument 'inline_dirs'`.
- [x] **Step 3: Implement** the Produces above. Add `from loguru import logger` at module top. Update the module docstring with one sentence: `--plugin-dir` / `ZIRO_PLUGIN_DIRS` plugins load last for the session as `inline/<name>` and replace same-named plugins.
- [x] **Step 4: Run** `uv run pytest tests/test_plugin_inline_discovery.py tests/test_plugins_discovery.py tests/test_plugin_mcp_scope.py tests/test_plugin_trust_consent.py -q -p no:cacheprovider`. Expected: PASS. `uv run mypy .`: `Success`.
- [x] **Step 5: Commit** `feat(plugins): --plugin-dir plugins replace same-named installs per session` (trailer).

### Task 8: `--plugin-dir` flag (trust through PR 2's `/plugins trust <id>`)

**Files:**
- Modify: `packages/ziro-cli/src/ziro_cli/main.py` (`_build_parser`, new `_apply_plugin_dirs`, `main` right after `args = _build_parser().parse_args()`). `builtins.py` is not modified: PR 2's `_plugins_trust` already trusts any discovered plugin, `inline/<name>` included (D65).
- Test: `tests/test_plugin_dir_flag.py`

**Interfaces:**
- Consumes: Tasks 6, 7; PR 2's `/plugins trust <id>` (`ziro_cli/commands/builtins.py::_plugins_trust`, reached through `_plugins`) and `ziro plugin trust <id>`; `trust.is_plugin_trusted`.
- Produces:
  - `main._build_parser()` gains `parser.add_argument("--plugin-dir", dest="plugin_dir", action="append", default=None, metavar="PATH", help="Load a plugin folder or .zip for this session only (repeatable; also ZIRO_PLUGIN_DIRS).")`.
  - `def _apply_plugin_dirs(paths: list[str] | None, environ: MutableMapping[str, str] | None = None) -> str | None` (Decision 12; returns the error line for the first missing path, else writes the env and returns `None`; `None`/empty `paths` changes nothing).
  - In `main()`: `err = _apply_plugin_dirs(args.plugin_dir)`; on `err`, `print(err, file=sys.stderr)` and `sys.exit(2)`. Placed before the `-p` branch, so `-p`, the TUI and the REPL all run with it.

- [x] **Step 1: Write the failing tests**

```python
# tests/test_plugin_dir_flag.py
import json
import os
import sys
import types
from pathlib import Path

import pytest

import ziro.plugins.discovery as disc
import ziro_cli.commands.builtins as b
from ziro.core import trust
from ziro.plugins.inline import load_inline_plugins
from ziro.plugins.registry import PluginRegistry
from ziro_cli import main as M


class _Console:
    def __init__(self):
        self.lines: list[str] = []

    def print(self, *a, **k):
        self.lines.append(" ".join(str(x) for x in a))


def _plugin(root: Path, name: str = "foo") -> Path:
    d = root / name
    (d / ".claude-plugin").mkdir(parents=True)
    (d / ".claude-plugin" / "plugin.json").write_text(json.dumps({"name": name}), encoding="utf-8")
    (d / ".mcp.json").write_text(json.dumps({"mcpServers": {"g": {"command": "uvx"}}}), encoding="utf-8")
    return d


def test_parser_repeatable():
    assert M._build_parser().parse_args(["--plugin-dir", "x", "--plugin-dir", "y.zip"]).plugin_dir == ["x", "y.zip"]
    assert M._build_parser().parse_args([]).plugin_dir is None


def test_apply_plugin_dirs(tmp_path):
    a, b2 = _plugin(tmp_path, "a"), _plugin(tmp_path, "b")
    env = {"ZIRO_PLUGIN_DIRS": "/pre/existing"}
    assert M._apply_plugin_dirs([str(a), str(b2), str(a)], env) is None
    assert env["ZIRO_PLUGIN_DIRS"] == os.pathsep.join([str(a.resolve()), str(b2.resolve()), "/pre/existing"])
    env2: dict[str, str] = {}
    assert M._apply_plugin_dirs(None, env2) is None and env2 == {}
    assert M._apply_plugin_dirs([str(tmp_path / "nope")], env2) == f"error: --plugin-dir {tmp_path / 'nope'} does not exist"


def test_main_missing_dir_exits_2(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["ziro", "--plugin-dir", str(tmp_path / "nope"), "-p", "hi"])
    with pytest.raises(SystemExit) as e:
        M.main()
    assert e.value.code == 2 and "does not exist" in capsys.readouterr().err


def test_main_sets_env_before_headless_branch(tmp_path, monkeypatch):
    # -p, the TUI and the REPL all run after this point; the -p branch exits early here
    # (no user configured in the tmp ZIRO_HOME), after the env was already applied.
    d = _plugin(tmp_path)
    monkeypatch.setenv("ZIRO_PLUGIN_DIRS", "")
    monkeypatch.setattr(sys, "argv", ["ziro", "--plugin-dir", str(d), "-p", "hi"])
    with pytest.raises(SystemExit) as e:
        M.main()
    assert e.value.code == 1
    assert os.environ["ZIRO_PLUGIN_DIRS"] == str(d.resolve())


def _registry(tmp_path, d):
    reg = PluginRegistry()
    for p in load_inline_plugins([d], project_dir=None, enabled_state={}):
        reg.add(p)
    return reg


def test_pr2_trust_command_trusts_an_inline_plugin(tmp_path, monkeypatch):
    """D65: no PR 7 trust command; PR 2's /plugins trust <id> covers inline/<name>."""
    d = _plugin(tmp_path)
    monkeypatch.setattr(disc, "_REGISTRY", _registry(tmp_path, d))
    session = types.SimpleNamespace(thread_id="t", pending_coro=None, pending_plugin_install=None)
    con = _Console()
    b._plugins(session, "trust inline/foo", con)
    assert trust.is_plugin_trusted("inline/foo", d.resolve())
    assert any("trusted" in line for line in con.lines)
```

- [x] **Step 2: Run** `uv run pytest tests/test_plugin_dir_flag.py -q -p no:cacheprovider`. Expected: FAIL, `AttributeError: 'Namespace' object has no attribute 'plugin_dir'` (first test) and `AttributeError: module 'ziro_cli.main' has no attribute '_apply_plugin_dirs'`.
- [x] **Step 3: Implement** the Produces above. `_apply_plugin_dirs` body:

```python
def _apply_plugin_dirs(
    paths: list[str] | None, environ: MutableMapping[str, str] | None = None
) -> str | None:
    """Fold ``--plugin-dir`` values into ``ZIRO_PLUGIN_DIRS`` (flag first, then the
    existing env entries) so every front-end and ``/reload-plugins`` read one list."""
    import os
    from pathlib import Path

    env = os.environ if environ is None else environ
    if not paths:
        return None
    resolved: list[str] = []
    for raw in paths:
        p = Path(raw).expanduser()
        if not p.exists():
            return f"error: --plugin-dir {raw} does not exist"
        resolved.append(str(p.resolve()))
    existing = [s for s in env.get("ZIRO_PLUGIN_DIRS", "").split(os.pathsep) if s.strip()]
    env["ZIRO_PLUGIN_DIRS"] = os.pathsep.join(dict.fromkeys([*resolved, *existing]))
    return None
```

  (`MutableMapping` from `collections.abc` at module top.) Keep `import ziro_cli.main` torch-free: no new module-level engine imports.
- [x] **Step 4: Run** `uv run pytest tests/test_plugin_dir_flag.py tests/test_plugin_info_trust.py tests/test_plugins_command_thread_scope.py tests/test_plugin_trust_consent.py -q -p no:cacheprovider` plus every test file matching `grep -l "_build_parser\|ziro_cli.main" tests/*.py`. Expected: PASS. `uv run mypy .`: `Success`.
- [x] **Step 5: Commit** `feat(cli): --plugin-dir flag for session-only plugins` (trailer).

### Task 9: Acceptance over the server's real Claude Code plugins (outside pytest)

**Files:**
- Modify (only if a validator bug is found): `packages/ziro-core/src/ziro/plugins/validate.py`, plus a regression test in the matching `tests/test_plugin_validate_*.py` file built from a hand-made tmp fixture of the failing shape (never a copy of a real plugin path, never reading `~/.claude`).
- Create (untracked): `.nightly/pr7-acceptance.txt`

**Interfaces:**
- Consumes: Tasks 1 to 5 and the server's real `<CLAUDE_CONFIG_DIR or ~/.claude>/plugins/cache/` and `.../plugins/marketplaces/` (read-only; nothing here writes there: CC-dir plugins import as `claude-code`, whose bundle cache is the Ziro data dir, D81).

- [x] **Step 1: Run the CLI over every real target** and save the output. The validator imports plugins under the CC dir with `origin="claude-code"`, so bundle extraction goes to the Ziro data dir (D81) and nothing is written under `~/.claude`; `ZIRO_HOME` points at a throwaway dir so those writes stay out of the real Ziro home too:

```bash
export ZIRO_HOME="$(mktemp -d)"
uv run python - <<'EOF' | tee .nightly/pr7-acceptance.txt
import collections, json, os, subprocess
from pathlib import Path

base = Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude") / "plugins"   # D67, D85
MARKERS = (".claude-plugin/plugin.json", "plugin.json", "skills", "agents", "commands", "hooks", ".mcp.json")


def looks_like_plugin(d: Path) -> bool:
    return any((d / m).exists() for m in MARKERS)


def subdirs(d: Path) -> list[Path]:
    return sorted(p for p in d.iterdir() if p.is_dir()) if d.is_dir() else []


targets: list[tuple[str, Path]] = []
for market in subdirs(base / "cache"):
    for plugin in subdirs(market):
        if looks_like_plugin(plugin):
            targets.append(("plugin", plugin))
            continue
        targets += [("plugin", v) for v in subdirs(plugin) if looks_like_plugin(v)]
targets += [("marketplace", m) for m in subdirs(base / "marketplaces")]

counts: dict[str, collections.Counter[str]] = collections.defaultdict(collections.Counter)
warn_msgs: collections.Counter[str] = collections.Counter()
for group, d in targets:
    proc = subprocess.run(["uv", "run", "ziro", "plugin", "validate", str(d), "--json"],
                          capture_output=True, text=True, encoding="utf-8")
    try:
        data = json.loads(proc.stdout)
    except ValueError:
        print(f"CRASH {d}: exit {proc.returncode}: {proc.stderr[-300:]}")
        counts[group]["crash"] += 1
        continue
    for rep in data["reports"]:
        label = group if rep["kind"] == group else "in-tree marketplace"
        counts[label][rep["result"]] += 1
        for w in rep["warnings"]:
            warn_msgs[w.split(":")[0] if w.startswith(("hooks.", "mcpServers.", "plugins[")) else w] += 1
        if rep["errors"]:
            print(f"FAILED {label} {d}")
            for err in rep["errors"]:
                print(f"    error: {err}")
for label, c in counts.items():
    print(f"{label}: {dict(c)}")
print("top warnings:")
for msg, n in warn_msgs.most_common(15):
    print(f"  {n:4}  {msg}")
EOF
```

  Expected: no `CRASH` line (a crash is a bug: fix it as in Step 2). An empty or missing `~/.claude/plugins` prints no targets: record that in the PR body and the run log and skip to Step 3.
- [x] **Step 2: Triage every `FAILED` line.** For each error:
  - A reserved-name error (Decision 18, D63) is the documented exception and the only allowed error class: list the plugin by name in the PR body, no change.
  - Any other error on a plugin under `cache/` (Claude Code loads it) or on a marketplace under `marketplaces/` (Claude Code reads it) is a validator bug. Reproduce the shape in a hand-built tmp fixture, add a failing test to the matching `tests/test_plugin_validate_*.py`, fix the rule (narrow the check, or move it to `warning` when Claude Code tolerates the shape at load), and re-run Step 1 until only reserved-name errors remain. When the cause is a PR 1 to 6 import string that Decision 2's table classifies as an error although Claude Code loads the plugin, move that exact substring to the warning markers, with a test.
  - Expected warnings (seen on a dev machine's installed set on 2026-10-18, so similar shapes are likely here): plugins without `version` or `author`; marketplace-entry fields (`category`, `source`, `strict`) or listing fields (`documentationUrl`, `icon`, `privacyPolicyUrl`, `supportUrl`, `termsOfServiceUrl`) at the top of `plugin.json`; D61 for plugins that ship a root `plugin.json` (the `dotnet-*` family); unquoted `${CLAUDE_PLUGIN_ROOT}` in a few shell-form hooks; plugins without any manifest (notes only); for `marketplaces/`, `http(s)` and `git-subdir` sources skipped, local `./...` sources present. Every warning text must be one of Decision 3's strings or a classified PR 1 to 6 string.
- [x] **Step 3: Smoke the real entry point once** on a hand-built dir (no dependency on `~/.claude`): create `/tmp/pr7-smoke/demo/.claude-plugin/plugin.json` with `{"name": "demo"}`, run `uv run ziro plugin validate /tmp/pr7-smoke/demo; echo "exit=$?"`. Expected: last line `Validation passed with warnings` (no `version`, `description`, `author`) and `exit=0`; with `--strict`, `Validation failed` and `exit=1`.
- [x] **Step 4: Commit** only when Step 2 changed code: `fix(plugins): validator rules match what Claude Code loads` with the regression tests (trailer), after `uv run pytest tests/test_plugin_validate_*.py -q -p no:cacheprovider` passes. Otherwise no commit; tick the boxes in Task 10's first commit.

### Task 10: Gates, AGENTS.md, scan, push and PR

**Files:**
- Modify: `AGENTS.md` (Commands block, Plugins section)
- Create (untracked): `.nightly/pr7-body.md`

- [x] **Step 1:** `uv run pytest tests -q -n 4 -m "not e2e" -p no:cacheprovider 2>&1 | tee .nightly/pr7-suite.log`; `grep -E "^(FAILED|ERROR) " .nightly/pr7-suite.log | sed 's/ - .*//' | sort > .nightly/pr7-failures.txt`; `comm -13 .nightly/baseline-failures.txt .nightly/pr7-failures.txt` must print nothing.
- [x] **Step 2:** `uv run mypy .`: `Success: no issues found`. `git diff <PR 7 start commit> -- packages | grep -n "^+.*\bAny\b"` prints nothing.
- [x] **Step 3:** `uv run ziro schema --check`: exit 0 (no config model changed).
- [x] **Step 4: AGENTS.md.** In the Commands block, after the `ziro plugin marketplace ...` line add:

```
ziro plugin validate <dir> [--strict] [--json]                  # check a plugin or marketplace dir (exit 1 on errors)
python -m ziro_cli.main --plugin-dir <dir|zip> ...              # session-only plugin (repeatable; ZIRO_PLUGIN_DIRS)
```

  In "Plugins - Track J", add one bullet after "Installer": `- **Validator + --plugin-dir** (`ziro/plugins/validate.py`, `ziro/plugins/inline.py`): `ziro plugin validate` layers strict checks (CC name rules from `plugins/vendor_policy.py::load_vendor_policy().reserved_plugin_names`, D102, D61, MCP and hook checks, marketplace entries and renames) on the lenient PR 1 parser, and warns on skill frontmatter that breaks the Agent Skills open standard via PR 2's `ziro.skills.frontmatter.validate_open_standard` (D86); standalone, never `config doctor`. `--plugin-dir` / `ZIRO_PLUGIN_DIRS` load `inline/<name>` (CC key `<name>@inline`) for the session, last, replacing a same-named plugin; zips extract to `<USER_ROOT>/plugins/.inline/` through PR 5's `fetchers.safe_extract`; PR 2's `/plugins trust inline/<name>` records hash-keyed trust; `/reload-plugins` re-reads the list.` Commit `docs(agents): plugin validator and --plugin-dir` (trailer).
- [x] **Step 5: Scan after.** `python scripts/plugins_cc_scan.py --json > .nightly/scan-pr7.json`; `diff .nightly/scan-pr6.json .nightly/scan-pr7.json`. Expected: no difference (this PR changes no import behavior); paste both counter sets (or "unchanged" plus the after set) into the PR body.
- [x] **Step 6: Review gate** (runbook): one code-review subagent over `git diff feat/plugins-cc-6-extras...HEAD` against spec sections 13 and 14, plus a security-review subagent (this PR extracts zips and loads session plugins that may carry code): that `inline.extract_plugin_zip` reaches PR 5's extractor for every zip (no unguarded path), symlink and path handling in `materialize_plugin_path`, that loading never writes trust or state, that an inline plugin never inherits the replaced plugin's trust record, `ZIRO_STRICT_SECURITY` still forcing inert. Fix every finding rated important or higher (with a test for a behavior bug), re-run Steps 1 to 3, list lower findings under "Known follow-ups". Run note: per-task reviews (Sonnet, Opus), then a PR-level Opus security review and Sonnet code review; 3 fix batches (`.nightly/pr7-fixbatch{1,2,3}.md`) closed every critical and important finding; acceptance over the real `~/.claude` covered 115 targets with 0 crashes and 2 false positives fixed, and every remaining error is the documented reserved-name exception.
- [x] **Step 7: PR body** `.nightly/pr7-body.md` (never committed): sections Summary (L1, L2, D19, D23, D60, D61, D63, D64, D65, D67, D86, D102 (reserved plugin names read from PR 5's vendor policy), D104 (this PR owns the skill name-versus-folder warning, `SKILL_NAME_FOLDER`)), Decisions (the list above, one line each, with D-numbers), Tests (new test files and counts), Real-plugin validation (the counts table from `.nightly/pr7-acceptance.txt`, every failed report with its errors and the explanation, every reserved-name exception by name, and the most common warning messages with counts), Impact scan (before/after), Gates (suite vs baseline, mypy, schema check), Review findings fixed, Known follow-ups (lower review findings). End the body with the line `🤖 Generated with [Claude Code](https://claude.com/claude-code)`. No em-dashes.
- [x] **Step 8: Run log.** Append the PR 7 entry to `docs/superpowers/plans/2026-10-18-plugins-cc-log.md` (tasks, commits, decisions, any marker strings added in Task 9, gate results, review findings, scan before/after) and commit it with the ticked plan: `docs(nightly): PR 7 log` (trailer).
- [ ] **Step 9: Push and open the PR** (never merge, never force-push, never push `feat/plugins-cc-parity` or `master`; `gh` acts as the account the operator configured, the run never reads or prints a token):

```bash
git push -u origin feat/plugins-cc-7-validator
gh pr create \
  --base feat/plugins-cc-6-extras --head feat/plugins-cc-7-validator \
  --title "feat(plugins-cc): PR 7 plugin validator and --plugin-dir" \
  --body-file .nightly/pr7-body.md
```

- [ ] **Step 10:** Add the PR URL to the PR 7 log entry, commit `docs(nightly): PR 7 URL` (trailer) and push it to the same branch.
