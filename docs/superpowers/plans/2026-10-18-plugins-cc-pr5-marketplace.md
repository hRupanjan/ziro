# Plugins CC parity PR 5 (marketplace and installer) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Make Ziro's marketplace and installer behave like Claude Code's: every plugin source kind (`github`, `url`, `git-subdir`, `archive`, `npm`, `command`, local), `ref`/`sha` pinning, both install id forms, a trust hash that ignores `.git/`, `.mcpb-cache/` and `node_modules/` with a silent migration (D15, D103), marketplace entry rules (hooks inline only, marketplace-root `skills` lists, entry/manifest precedence), Claude Code marketplace policy (allowlist, blocklist, extra known marketplaces), reserved official names read from one bundled vendor policy file (D102), versioned installs with orphan cleanup, semver dependency tags, and background auto-update with re-consent.

**Architecture:** Fetching moves out of `installer.py` into a new pure module `ziro/plugins/fetchers.py` (a frozen `SourceSpec` per CC source kind, git with non-interactive env, guarded https downloads, safe archive extraction, `npm pack`, ask-first commands). `marketplace.py` turns marketplace entries into `PluginListing`s carrying a `SourceSpec` plus the raw entry, follows `renames`, refuses reserved names (`ziro/plugins/vendor_policy.py::load_vendor_policy`, data in `ziro/plugins/data/vendor_policy.yaml`, D102), and enforces policy through `cc_settings.marketplace_allowed`. `installer.py` stages a listing into a versioned directory `<plugins>/.versions/<slot>/<version>-<hash8>/`, writes the entry into the tree as `.ziro-entry.json` (so the trust hash covers it), and records the ledger. `discovery.py` builds Ziro-installed plugins from the ledger (ids and paths come from the ledger, not from re-deriving them), passes the entry to `import_claude_code`, and applies the session-start policy. `plugins/autoupdate.py` runs one background update pass per interactive session.

**Tech Stack:** Python 3.11/3.12, stdlib (`subprocess`, `zipfile`, `tarfile`, `hashlib`, `threading`), `httpx` (already a `ziro-core` dependency), pydantic v2, Textual (panel key only), pytest, mypy, uv. No new dependency.

**Spec:** `docs/superpowers/specs/2026-10-02-plugins-cc-parity-design.md`: section 8, D14, D15, D18, D24, D25, and section 13.5 (D58, D59, D60) plus 13.6 (D62), and section 13.9 D93 (restricted Node package install, replaces D60's Node non-goal), D102 (vendor-specific lists in one bundled data file; this PR creates it) and D103 (`node_modules/` outside the trust hash); section 14 is the cross-PR contract. Fix list: `docs/superpowers/plans/2026-10-02-plugins-cc-parity.md` PR 5 (K1 to K10) and "Cross-cutting rules". Where they differ, spec sections 13 and 14 win. D60's `--plugin-dir` and skills-dir loading are not in this PR (PR 7 and PR 1).

**Preconditions:**
- Branch `feat/plugins-cc-5-marketplace`, cut from `feat/plugins-cc-4-user-config` (PR 4 tip, which carries PR 1 to PR 4). PR base `feat/plugins-cc-4-user-config`. Never push to `feat/plugins-cc-parity`, never merge, never force-push.
- Paths: `ziro/<x>` = `packages/ziro-core/src/ziro/<x>`, `ziro_cli/<x>` = `packages/ziro-cli/src/ziro_cli/<x>`. Tests live in repo-root `tests/` (a package: helpers import as `from tests.plugin_fx import ...`). Line numbers drift; locate code by the named symbol.
- `git` (2.30 or newer) on PATH. Tests never touch the network, never run the real `npm`, `bun` or `ssh` (fakes on PATH), never read the real `~/.claude` (HOME and USERPROFILE point at tmp).

## Global Constraints

- No em-dashes in user-facing text (CLI and TUI output, notices, import notes, docstrings shown to users, error messages). ASCII-only console output.
- Never write stdout or stderr from a background thread (graph thread or the auto-update thread). Engine code logs with `from loguru import logger`; subprocesses run with `capture_output=True`.
- Import never raises: every rejected piece becomes a string in `Plugin.import_errors`; installer and marketplace functions return statuses. The single deliberate exception is `MarketplaceRefused` from `add_marketplace` (callers catch it).
- Trust gate unchanged: code-running components stay inert until `trust.plugin_dangerous_allowed`; force-inert under `ZIRO_STRICT_SECURITY` or unattended runs. Nothing in this PR records trust without an explicit human `install` decision.
- A command (a `command` source or an entry `headersHelper`) runs only after an explicit yes for that exact text, never headless, never under `ZIRO_STRICT_SECURITY`, never during auto-update.
- Every git process Ziro starts: `git -c core.fsmonitor=false ...` with `GIT_TERMINAL_PROMPT=0`, `GCM_INTERACTIVE=never`, `GIT_SSH_COMMAND="<existing or ssh> -o BatchMode=yes"`, a timeout, and captured output (AGENTS.md: repo-local git config must not execute commands).
- `ziro-core` never imports `ziro_cli`. `ziro/plugins/*` stays import-light (no graph, no torch, no langchain at module top).
- Keep `uv run mypy .` green, no new declared `Any`.
- Tests: `uv run pytest <paths> -q -p no:cacheprovider`; full suite `uv run pytest tests -q -n 4 -m "not e2e" -p no:cacheprovider` (never `-n auto`).
- Commits: one per task, conventional message ending with the line `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`. Tick the task's checkboxes and include this plan file in the commit.
- Exact strings (tests assert them):
  - `Marketplace "<name>" is not in the allowed marketplace list`
  - `Marketplace "<name>" is blocked by enterprise policy`
  - `Marketplace name "<name>" is reserved for official Anthropic marketplaces`
  - `Plugin updated: <name>. Run /reload-plugins to apply`
  - `hooks not yet supported in a marketplace entry`
  - `dependencies not installed`
  - `dependencies not installed: <reason>` (an `InstallResult.notes` entry; reasons are the `node_deps` strings of Task 8a)
  - `Plugin dependencies installed: <name>. Run /reload-plugins to apply`
  - `update pending trust`
  - `Plugin "<old>" was renamed to "<new>" in marketplace "<m>"` and `Plugin "<old>" was removed from marketplace "<m>"`
  - `commands from plugin sources need an interactive yes and are refused in non-interactive runs and under ZIRO_STRICT_SECURITY`

## Consumes (owned by other PRs; names from spec section 14 only)

- PR 1 `ziro/plugins/manifest.py`: `resolve_components(plugin_dir, manifest, *, plugin_name, entry=None)` implements the full `strict` merge of spec 3.4 (D62). This PR never re-implements it; it passes the Ziro marketplace entry through `import_claude_code`.
- PR 1 `ziro/plugins/models.py`: `Plugin.display_name`, `Plugin.default_enabled`, `Plugin.import_errors`, `Plugin.origin`; skill component `payload["origin"]` (`default` or `manifest-path`).
- PR 4 `ziro/plugins/models.py`: `Plugin.dependencies: list[PluginDependency]`.
- PR 1 `ziro/plugins/vars.py`: `plugin_data_dir(plugin_id)`, `sanitize_plugin_id(plugin_id)`.
- PR 4 `ziro/plugins/cc_settings.py`: `CCSettings` (frozen), `load_cc_settings(project_dir: Path | None) -> CCSettings`, `default_project_dir() -> Path | None`, `user_settings_dir() -> Path`, and `marketplace_allowed(source, settings) -> tuple[bool, str]`. PR 4 implements and tests every D58 matching rule (D76); this PR only wires the matcher in and never edits `cc_settings.py`. `load_cc_settings` already reads `pluginConfigs` from the user file only (D67) and drops project and local `extraKnownMarketplaces` for an untrusted workspace (D58); this PR reads neither key itself.
- PR 1 `import_claude_code(plugin_dir, *, source=None, scope="user", entry=None, name_hint=None, origin="marketplace")`: already applies entry precedence (entry `displayName`/`defaultEnabled` win, `version` manifest then entry) and records `hooks not yet supported in a marketplace entry` for a non-dict entry `hooks`. This PR only checks those behaviors for Ziro installs.
- PR 4 dependency activation (`effective_active_ids` enables deps through `_resolve_dependencies`, which applies `apply_plugin_gate`; a missing dep keeps the dependent off). This PR only installs dependencies.

Names this plan reads from earlier plans (the earlier plan is authoritative, D77; Task 0 prints them and stops when one differs):

| Needed | Exact name | Read where |
|---|---|---|
| CC `extraKnownMarketplaces` (alias resolved) | `CCSettings.extra_known_marketplaces: Mapping[str, Mapping[str, object]]` (PR 4) | only inside `marketplace._extra_marketplaces` and `marketplace.auto_update_enabled` |
| CC `strictKnownMarketplaces` | `CCSettings.strict_known_marketplaces: tuple[Mapping[str, object], ...] \| None` (None = unset; PR 4) | only by PR 4's `marketplace_allowed` |
| CC `blockedMarketplaces` | `CCSettings.blocked_marketplaces: tuple[Mapping[str, object], ...]` (PR 4) | same |
| dependency entry | `PluginDependency(name: str, marketplace: str = "", version: str = "")` (PR 4; empty = unset) | only through `installer._dep_fields(dep) -> tuple[str, str \| None, str \| None]` (empty becomes `None`) |
| default-folder skill marker | skill `payload["origin"] == "default"` (PR 1) | Task 8, for "came from the default `skills/` folder" |
| tests' CC home isolation | PR 4's autouse `_isolate_claude_code_settings` sets `CLAUDE_CONFIG_DIR` per test | Task 0's `plugin_env` re-points `CLAUDE_CONFIG_DIR` at `<tmp>/userhome/.claude` and adds HOME/USERPROFILE |

## Decisions made where the spec is open

1. **Fetch module.** All fetching lives in new `ziro/plugins/fetchers.py` with a frozen `SourceSpec(kind, url, path, ref, sha, sha256, package, version, registry, command, headers, headers_helper)`; `kind` is one of `local`, `git`, `git-subdir`, `archive`, `npm`, `command`. CC `github` and `url` plugin sources both normalize to `git` (`url` is "any git host"). `installer._fetch`, `_looks_git`, `_rmtree` stay as thin re-exports so existing imports keep working.
2. **Raw installs** (`ziro plugin install <git-url|path>`) keep today's two kinds (git, local). `archive`, `npm`, `command` and `git-subdir` exist only as marketplace entry sources.
3. **Plugin ids.** A marketplace install gets id `<marketplace>/<entry name>` (the shape CC-discovered plugins already have). Raw installs keep `stage()`'s derivation (`local/<name>`, `<url owner>/<name>`). Discovery takes the id and path of every Ziro install from the ledger, which fixes the current mismatch where a git install recorded `owner/name` but discovery re-derived `local/name`. A rename never changes an installed id.
4. **Install id forms (D14).** `marketplace.parse_install_spec(spec)`: `plugin@market` and `market:plugin`, both only when `market` is registered; anything with `://`, a leading `git@`, a backslash or an existing path is not a spec. `installer.normalize_plugin_id(s)` maps both forms to `market/plugin` for `update`, `remove`, `enable`, `disable`, `info`, `retrust`.
5. **Versioned layout.** Install trees live at `<plugins>/.versions/<slot>/<vkey>/`, `slot` = id last segment, `vkey` = sanitized version + `-` + first 8 hex of the new content hash. The previous tree is not deleted on update: a sibling marker file `<dir>.orphaned_at` (ISO-8601 UTC) is written next to it (outside the tree, so it never changes that tree's hash). Discovery skips any dir with a marker. `installer.cleanup_orphans(now=None)` removes marked dirs older than 14 days; it runs at the start of the auto-update thread. A slot owned by a different ledger id is refused (`plugin directory "<slot>" is already used by <id>`). Legacy installs at `<plugins>/<slot>` keep working and get a marker when updated.
6. **Entry in the tree.** `stage_listing` writes the raw marketplace entry to `<tree>/.ziro-entry.json` before import, so the trust hash covers entry hooks and a changed entry re-requires consent. Discovery reads it back and passes it as `entry=`.
7. **Version (D60)** is computed by `fetchers.compute_version(manifest_version, entry_version, spec, hint)`: manifest, else entry, else `sha[:12]` for `git`, `f"{sha[:12]}-{sha256(path)[:8]}"` for `git-subdir`, `sha256(bytes)[:12]` for `archive`, else `unknown`. K6: `update` is a no-op (`status="unchanged"`) when the new version equals the ledger version; when both are `unknown`, the content hash decides.
8. **sha pinning** clones without `--depth` (`git clone --no-checkout [--branch ref]` then `checkout --detach <sha>`); a ref-only fetch stays `--depth 1 --branch ref`.
9. **SSH probe (D59)** `fetchers.ssh_github_ok()` (cached per process): runs `ssh -T -o BatchMode=yes -o ConnectTimeout=5 -o StrictHostKeyChecking=accept-new git@github.com` (10 s timeout); success means the combined output contains `successfully authenticated` (GitHub exits 1 on success). Skipped (HTTPS) when `ZIRO_PLUGIN_PREFER_HTTPS=1` or `CLAUDE_CODE_PLUGIN_PREFER_HTTPS=1`. Binaries resolve with `shutil.which` (so a `.cmd` fake works on Windows).
10. **Downloads.** `fetchers.download(url, *, headers, max_bytes, timeout)`: https only on every hop, at most 5 redirects, each hop resolved once and pinned (connect to the vetted IP, Host header and SNI keep the name). Refused: loopback, link-local (covers `169.254.169.254`), unspecified, multicast, the IPv6 metadata address `fd00:ec2::254`, and the host names `metadata.google.internal`, `metadata`. Private ranges are allowed (corporate mirrors; D60 names only loopback, link-local, metadata). Archive: 256 MiB, 120 s. `url` marketplace JSON: 5 MiB, 10 s. (Task 4 implements this with the shared `webfetch/ssrf.py::classify_address` rule, which also refuses the private ranges and the shared `100.64.0.0/10` range: the task's own security list asks for that and it only ever refuses more than D60 requires. See the Task 4 run note.)
11. **Extraction** (`fetchers.safe_extract`, zip and tar/tgz): at most 100,000 entries, 512 MiB per file, 1 GiB total, total-uncompressed / archive-size ratio at most 50; every member name passes `sources.base.check_rel_path`; symlinks, hard links and devices are refused. A single top-level directory (GitHub zipballs, npm `package/`) becomes the plugin root.
12. **npm source** `{"source": "npm", "package", "version"?, "registry"?}`: `npm pack <package>[@<version>] --pack-destination <tmp> [--registry <r>]`, then `safe_extract` of the tarball. Missing npm: `npm not found on PATH`. Version is never taken from the npm range (D60 lists npm as `unknown` unless manifest or entry say otherwise).
13. **command source** `{"source": "command", "command": "<shell string>" | [argv...]}`: runs in an empty staging dir (`shell=True` for a string, argv for a list, 600 s timeout); the resulting tree is the plugin (single top dir stripped). Ask-first text is the string, or `shlex.join(argv)`. `--yes` never approves a command; only a typed yes on a TTY or `/plugins confirm` in the TUI.
14. **Entry headers / headersHelper** apply to `archive` downloads only (the only source that sends HTTP headers). Read from the source object, falling back to the entry top level. `headersHelper` is a shell string run with cwd = the marketplace cache, 10 s timeout; stdout must be one JSON object of string values, merged over `headers`; anything else fails closed. Ask-first; skipped (plugin left as is) by auto-update and by dependency installs.
15. **Ask-first flow.** `stage*()` take `approve_command: Callable[[str], bool] | None`. No callback returns `InstallResult(status="needs_approval", command=<text>)`; strict returns `status="refused"`. The CLI passes a TTY prompt (non-TTY: refused with the fixed message). The TUI stores `session.pending_plugin_command` and runs it on `/plugins confirm` with a callback that approves exactly that text.
16. **Marketplace sources.** `marketplace.source_dict_for(source, ref)` maps a registry string to a CC source dict: `owner/repo` (not an existing path) is `github`; `https://...json` is `url`; git-looking is `git`; an existing `.json` file is `file`; anything else `directory` (absolute path). `add_marketplace` stores it as `spec`. `url` marketplaces resolve only absolute plugin sources (relative ones are skipped with the note `relative plugin sources need a git or local marketplace`). Relative entry sources must pass `check_rel_path` (after stripping `./`) and stay inside the marketplace dir, else skipped with `plugin "<name>" source escapes the marketplace directory`.
17. **Refresh keeps the checkout (D59).** `_ensure_fetched(force=True)` fetches into `<cache>.new` and swaps only on success.
18. **Reserved names (K4, D102):** the list and both rules live only in `ziro/plugins/data/vendor_policy.yaml` (`reserved_marketplace_names`: `names` = `claude-code-marketplace`, `claude-code-plugins`, `claude-plugins-official`, `anthropic-marketplace`, `anthropic-plugins`, `agent-skills`, `knowledge-work-plugins`, `life-sciences`; `official_with` = `claude`, `anthropic` (any name containing `official` together with one of them); `allowed_github_org` = `anthropics`), read through `load_vendor_policy().reserved_marketplace_names` (`is_reserved(name)`, `source_allowed(source)`). A reserved name is allowed only when the source is a `github` repo or git URL under that GitHub org. No Python module hardcodes these names (Task 1b's guard test).
19. **Policy matching (D58, D76)** is PR 4's `cc_settings.marketplace_allowed(source, settings)`, used as is (blocklist first with canonical git URLs, then the allowlist; `None` = no restriction, `[]` = nothing allowed). `source` is a CC source dict plus an optional `name` key used only in messages. Raw (non-marketplace) installs are checked with `{"source": "git", "url": ...}` or `{"source": "directory", "path": ...}` and named by the source string. The CC settings used for policy always come from `load_cc_settings(cc_settings.default_project_dir())` (tests: PR 4's conftest makes that `None`, so no repo `.claude/settings.json` is read).
20. **Session-start enforcement** happens in `discovery.discover_plugins` for ledger entries that carry a `marketplace`: a disallowed one gets the policy message in `import_errors` and its id goes into `discovery.POLICY_BLOCKED`. `effective_active_ids` treats a `POLICY_BLOCKED` id exactly like a gate-denied id, at the point where PR 4's `_resolve_dependencies` applies `apply_plugin_gate`, so the dependency closure never re-adds it and a dependent of a blocked plugin stays off. The policy is read only when such entries exist (no CC settings read in unrelated tests). CC-installed plugins are left to Claude Code's own enforcement.
21. **Extra known marketplaces (D24/D58).** The entries are `load_cc_settings(project_dir).extra_known_marketplaces`; PR 4 already keeps project and local file entries only for a trusted workspace, so this PR adds no trust check of its own. Names already registered or declined (`<USER_ROOT>/marketplace_prompts.json`, `{"declined": [...]}`) are not offered. The "one consent prompt" is a startup notice in interactive sessions (TUI notify, REPL print) naming them, answered by `/plugins marketplace accept` or `/plugins marketplace decline` (CLI: `ziro plugin marketplace accept|decline`). Never offered headless or under strict.
22. **Auto-update toggle storage:** `marketplaces.json[<name>]["auto_update"]`. Resolution (D59): CC `extraKnownMarketplaces[<name>].autoUpdate`, then the Ziro record, then `load_vendor_policy().official_auto_update(name)` (D102: `claude-plugins-official` on, `knowledge-work-plugins` and `first-party-plugins` off, any other name off). The `/plugins` panel toggles the selected plugin's marketplace with key `a`.
23. **Auto-update scope:** only ledger plugins that came from a marketplace whose auto-update is on and allowed. Raw installs and CC-installed plugins are never auto-updated. `renames` re-point the ledger `entry_name` (id unchanged); `forceRemoveDeletedPlugins: true` (top-level `marketplace.json` key) removes installs whose entry is gone, with notice `Plugin "<name>" was removed because marketplace "<m>" no longer lists it`.
24. **Re-consent (D15/D59/K9).** An auto-update of a trusted plugin with dangerous grants commits with `safe_only` and `pending_trust=True`: the old trust record is kept (it no longer matches the new hash, so the plugin is inert), the ledger shows `pending_trust`, and lists show `update pending trust`. `installer.retrust(id, consent=...)` (CLI `ziro plugin retrust <id>`, TUI `/plugins retrust <id>`) re-consents the installed tree without refetching.
25. **Notices.** `autoupdate.drain_notices()` (thread-safe deque) feeds the TUI (`_finalize_turn` notifies each) and the REPL (printed after `turn_notices`). The schedule starts from `TurnRunner.run_turn` after the first turn when `self.interactive`, and from the REPL loop in `ziro_cli/main.py`; `-p` and queue jobs never start it.
26. **Env switches (D59):** "set" means a non-empty value. `FORCE_AUTOUPDATE_PLUGINS=1` overrides the four off switches.
27. **Dependencies (D60):** installed after the dependent through the same consent. A bare name or `name@<own market>` resolves in the dependent's marketplace; another marketplace only when the dependent's `marketplace.json` lists it in `allowCrossMarketplaceDependenciesOn` (else note `dependency "<name>" from marketplace "<m>" is not allowed by marketplace "<own>"`). A semver range on a git source picks the highest `refs/tags/<name>--v<version>` that satisfies it (`git ls-remote --tags`), used as `ref`; no match: note `no tag of "<name>" satisfies <range>`; non-git source: range ignored with note `version range ignored for <name> (not a git source)`. New `ziro/plugins/semver.py` supports `x.y.z`, `^`, `~`, `x`/`*` wildcards, comparators `>= > <= < =` (space = AND) and `||`; pre-release versions match only an exact pin. The CLI installs the chain; the TUI stages the next missing dependency after each `/plugins confirm`. A dependency already in the ledger is skipped (this ends cycles).
28. **Node note (D60, D93):** `package.json` plus any of `package-lock.json`, `npm-shrinkwrap.json`, `yarn.lock`, `pnpm-lock.yaml`, `bun.lock`, `bun.lockb`, and neither `<plugin>/node_modules` nor `<plugin_data_dir>/node_modules` exists: import note `dependencies not installed`. Applied to every imported plugin except `origin == "claude-code"` (D93: Claude Code installs are left untouched; CC already installed their packages). This note is the visible result of a skipped or failed D93 install (decision 32).
29. **Marketplace-root `skills` rule (K10):** an entry whose `source` is `"./"`, `"."` or `""` and that lists `skills` drops every skill component whose `payload["origin"] == "default"` after `resolve_components` ran.
30. **Entry precedence (K3, D60):** entry `displayName` and `defaultEnabled` win; `version` = manifest, else entry. Implemented by PR 1 in `import_claude_code`; Task 8 only checks it for Ziro installs.
31. **Tests isolation:** a shared fixture `tests/plugin_fx.py::plugin_env` sets `ZIRO_HOME`, `HOME`, `USERPROFILE` to tmp, `CLAUDE_CONFIG_DIR` to `<tmp>/userhome/.claude` (PR 4's reader follows it, D67), `ZIRO_PLUGIN_PREFER_HTTPS=1`, clears every switch in decision 26 and `ZIRO_STRICT_SECURITY`/`ZIRO_TRUST_ALL`, chdirs to tmp, resets `discovery._REGISTRY` and the probe cache. `tests/conftest.py` gains an autouse fixture that points `HOME`/`USERPROFILE` at a tmp dir for every test module whose name starts with `test_plugin` or `test_marketplace` (existing installer tests call `reload_registry()`, which otherwise scans the real `~/.claude/plugins`).
32. **Restricted Node install (D93)** lives in new `ziro/plugins/node_deps.py`, used only for Ziro-installed plugins (ledger entries); Claude Code installs are never touched. Exact rules, checked in this order by `check_node_install(plugin_dir)`:
    1. No `package.json`, or no lockfile of any kind listed in decision 28: nothing to do (no note).
    2. `bun.lockb`, `yarn.lock` or `pnpm-lock.yaml` present: skip, even when a supported lockfile is also present (the tree another tool resolved is ambiguous; the safe reading of D93's skip list).
    3. Lockfile selection, first present wins: `bun.lock` (Bun), `npm-shrinkwrap.json` (npm), `package-lock.json` (npm).
    4. npm `lockfileVersion` not 2 or 3, or `bun.lock` `lockfileVersion` above 2 (or not an int): skip. `bun.lock` is JSONC: trailing commas are stripped before `json.loads`; unparseable: skip.
    5. npm `overrides` in `package.json`, or Bun `patchedDependencies` in `package.json` or `bun.lock`: skip.
    6. `package.json` and the lockfile list different dependencies: the maps `dependencies`, `devDependencies`, `optionalDependencies` of `package.json` must equal those of the lockfile root (`packages[""]` for npm, `workspaces[""]` for Bun), a missing map counting as `{}`; else skip.
    7. Every direct dependency spec in `package.json` is an exact version (`_EXACT = ^\d+\.\d+\.\d+(-[0-9A-Za-z.-]+)?(\+[0-9A-Za-z.-]+)?$`); every lockfile package is a registry package at an exact version: npm `packages` entries other than `""` have no `link`, an exact `version`, and `resolved` either absent (the user's default registry) or starting with `https://`; Bun `packages` values are `[<name>@<exact>, <registry>, ...]` with `<registry>` empty (default registry) or starting with `https://`. A `resolved` starting with `http://` is skipped as not https; anything else (git, file, link, workspace, tarball path) as not a registry package.
    8. `install_node_deps(plugin_id, plugin_dir)` then: `node_modules` already present: nothing to do; `node_deps.consent_block(plugin_id, plugin_dir)` non-empty (not consented, consent needs renewal, `ZIRO_STRICT_SECURITY`, a headless run; the run note "Node gate" below replaces the dangerous-trust gate): skip; the package manager is `shutil.which("bun")` or `shutil.which("npm")` from `PATH`, missing: skip. It copies only `package.json` and the selected lockfile into a fresh `tempfile.TemporaryDirectory(prefix=".node-install-", dir=plugin_dir.parent)` (the plugin's own `.npmrc`, `bunfig.toml` and code are never copied), runs `[npm, "ci", "--ignore-scripts", "--no-audit", "--no-fund"]` or `[bun, "install", "--frozen-lockfile", "--ignore-scripts"]` there with `capture_output=True` and `timeout=NODE_INSTALL_TIMEOUT_S` (60.0), then `shutil.move`s `<tmp>/node_modules` to `<plugin_dir>/node_modules`. Trust is never re-recorded: `node_modules/` is outside the trust hash (D103, Task 1), so installing or repairing the packages leaves the existing record valid, while `package.json` and the lockfile stay hashed.
    9. Triggers: `installer.commit` after every `install`/`safe_only` decision (install, and update to a new version, because `update` only reaches `commit` when the version changed); and `node_deps.ensure_enabled_node_deps()` for every enabled ledger plugin whose version dir has `package.json` but no `node_modules`, run on the auto-update thread of interactive sessions before the auto-update env switches are read (it is a repair, not an update; Task 12).
    10. A skip or failure never fails the install: the plugin stays loaded with the import note `dependencies not installed` (decision 28), `InstallResult.notes` gets `dependencies not installed: <reason>`, and the reason is logged with loguru. Reasons (exact): `not consented`, `consent needs renewal`, `blocked by strict security`, `not installed in a non-interactive run`, `<npm|bun> not found on PATH`, `<file> is not supported` (for `bun.lockb`, `yarn.lock`, `pnpm-lock.yaml`), `<lockfile> lockfileVersion <v> is not supported`, `<lockfile> could not be parsed`, `npm overrides are set`, `patchedDependencies are set`, `package.json and <lockfile> list different dependencies`, `<name> is not pinned to an exact version`, `<name> is not a registry package pinned to an exact version`, `<name> is not downloaded over https`, `<npm|bun> exited with code <rc>`, `<npm|bun> timed out after 60 s` (the number is `f"{NODE_INSTALL_TIMEOUT_S:g}"`), `node_modules was not created`.
33. **Trust hash (D15, D103) lands in the existing helper.** The change is in `trust.plugin_content_hash`; PR 2's `trust.plugin_trust_hash(plugin_dir, entry=None)` keeps binding the marketplace entry and stays the ONLY hash a record holds (`{"hash": plugin_trust_hash(...), "algo": 2}`): no second hash function. The previous algorithm survives as `trust._legacy_plugin_content_hash` (the old body verbatim) and `trust._legacy_plugin_trust_hash` (the same entry binding over the legacy tree hash). `is_plugin_trusted` re-records a legacy record with the new hash and `algo: 2` when the legacy hash still matches (silent one-time migration, D15); a migrated record never falls back to the old algorithm. PR 4's persona consent (`record_plugin_persona_consent`) uses the same record shape and the same migration, so the hash change does not silently revoke a persona consent. The excluded names (`.git`, `.mcpb-cache`, `node_modules`) are skipped at ANY depth (the plan's own test says "anywhere"), except the bundle cache's download folder at the top level (`.mcpb-cache/downloads/`), which is hashed like any other file (the downloaded archive is plugin content, the extracted trees next to it are cache; PR 6 decision 14, landed early); `package.json` and every lockfile stay hashed, so the packages Ziro installs (D93: exact pins, https, `--ignore-scripts`, frozen lockfile) stay determined by hashed content.
34. **The tree hash skips a file that resolves outside the plugin root** (a symlink out of the tree): the hash covers plugin content only, never a file the tree merely points at. The legacy hash keeps the previous body verbatim, so an old record is still recognized; a tree that holds such a symlink is the one case where the legacy and the new hash differ, and its record is not migrated (fail-closed): the legacy record is KEPT and the legacy comparison KEEPS applying, so the stronger legacy coverage (which hashes the out-of-tree target) still decides and an edit outside the tree revokes the trust. Migrating such a record would weaken the coverage without a new consent, so it is never migrated.

## Review Focus

1. A trusted plugin whose only difference is a `.git/` or `node_modules/` dir or the old hash algorithm stays trusted, and any real content change (including `package.json` or a lockfile) still untrusts it. Tests: Task 1, Task 8a `test_installing_node_modules_leaves_trust_intact`.
2. An entry or relative source can never escape the marketplace dir, an archive member can never escape the staging dir, and no download reaches loopback, link-local or metadata hosts, including through a redirect. Tests: Tasks 4 and 6.
3. No command runs without an explicit yes for that exact text, and never headless, strict, or during auto-update. Tests: Tasks 5, 12, 13, 14.
4. Policy: the blocklist wins over the allowlist and canonicalizes git URLs; `[]` locks everything down; enforcement holds on add, install, update, auto-update and at session start. Tests: Task 9.
5. An auto-update never records trust, never deletes the checkout on failure, and leaves a trusted dangerous plugin inert with `update pending trust` until `retrust`. Tests: Tasks 7 and 12.
6. The id the installer records is the id discovery surfaces (trust and enabled state finally apply to git and marketplace installs). Test: Task 7 `test_git_install_trust_applies_to_discovered_plugin`.
7. Node installs (D93) run only for trusted Ziro installs, never run lifecycle scripts (`--ignore-scripts`), never touch the network in tests, never copy plugin files other than `package.json` and the lockfile into the install folder, refuse every non-registry, non-exact or non-https dependency, and leave Claude Code installs untouched. Tests: Task 8a.
8. Reserved marketplace names and the official auto-update default come only from `ziro/plugins/data/vendor_policy.yaml` through `load_vendor_policy()`; no Python module hardcodes them. Tests: Task 1b `test_no_other_module_hardcodes_vendor_lists`, Task 2.

---

### Task 0: Branch, baseline, interface check, test helpers

**Files:**
- Create: `tests/plugin_fx.py`
- Modify: `tests/conftest.py` (new autouse fixture `_isolate_claude_home_for_plugin_tests`)

**Interfaces:**
- Consumes: PR 1 and PR 4 names listed under "Consumes".
- Produces: `tests/plugin_fx.py` helpers `plugin_env` (fixture), `plugin_tree`, `git`, `commit_all`, `bare_repo`, `push`, `marketplace_dir`, `fake_bin`.

- [x] **Step 1: Branch and baseline.**

```bash
git fetch origin
git switch feat/plugins-cc-4-user-config && git pull --ff-only
git switch -c feat/plugins-cc-5-marketplace
test -f .nightly/baseline-failures.txt     # the runbook's one-time failure baseline
test -f .nightly/scan-pr4.json || python scripts/plugins_cc_scan.py --json > .nightly/scan-pr4.json   # scan before (PR 4's gate wrote it); outside pytest
uv run mypy .
```

Record the PR 5 start commit (`git rev-parse HEAD`) in the run log.

> Run 2026-10-20 (worker): the branch `feat/plugins-cc-5-marketplace` was already checked out
> (the runbook's worker briefs forbid `git switch`/`checkout` on the shared tree), so the three
> branch commands were skipped. PR 5 start commit: `5c7d05eab2e9d5146dad2c8200b8130a85cc6ab2`
> (the PR 4 tip). `git fetch origin` ran (no local change); `.nightly/baseline-failures.txt`
> exists and is empty (0 baseline failures); `.nightly/scan-pr4.json` exists (PR 4's gate
> wrote it, so no scan was re-run).

- [x] **Step 2: Record the consumed names.** Run and paste the output into the run log named by the runbook:

```bash
uv run python -c "import dataclasses, inspect; from ziro.plugins import cc_settings as c; print([f.name for f in dataclasses.fields(c.CCSettings)] if dataclasses.is_dataclass(c.CCSettings) else list(c.CCSettings.model_fields)); print(inspect.signature(c.load_cc_settings)); print(hasattr(c, 'marketplace_allowed'))"
uv run python -c "import inspect; from ziro.plugins.models import Plugin, PluginDependency; print(list(Plugin.model_fields)); print(list(PluginDependency.model_fields))"
uv run python -c "import inspect; from ziro.plugins.adapters.import_claude_code import import_claude_code; from ziro.plugins.manifest import resolve_components; print(inspect.signature(import_claude_code)); print(inspect.signature(resolve_components))"
grep -n "\"origin\"" packages/ziro-core/src/ziro/plugins/manifest.py | head
```

Each printed name must equal the "Exact name" column of the Consumes table (and `import_claude_code` / `resolve_components` must take `entry`). A difference is a missing seam: stop (runbook stop rule).

> Run 2026-10-20 (worker): every consumed name matched. Output:
>
> ```
> ['enabled_plugins', 'plugin_configs', 'extra_known_marketplaces', 'strict_known_marketplaces', 'blocked_marketplaces']
> (project_dir: 'Path | None') -> 'CCSettings'
> True
> ['id', 'name', 'version', 'source', 'description', 'author', 'homepage', 'components', 'trust_hash', 'scope', 'enabled', 'display_name', 'author_email', 'author_url', 'license', 'keywords', 'repository', 'default_enabled', 'settings', 'has_bin', 'user_config_schema', 'dependencies', 'import_errors', 'origin', 'trust_entry']
> ['name', 'marketplace', 'version']
> (plugin_dir: 'Path', *, source: 'PluginSource | None' = None, scope: 'str' = 'user', entry: 'Mapping[str, object] | None' = None, name_hint: 'str | None' = None, origin: 'PluginOrigin' = 'marketplace') -> 'Plugin'
> (plugin_dir: 'Path', manifest: 'RawManifest | None', *, plugin_name: str, entry: 'Mapping[str, object] | None' = None) -> 'tuple[list[PluginComponent], list[str]]'
> ```
>
> `manifest.py` sets `payload["origin"]` on every skill component (line 289 for a
> `skills/<id>/SKILL.md` skill). No missing seam, no stop.

- [x] **Step 3: Write `tests/plugin_fx.py`.**

```python
"""Shared offline fixtures for the PR 5 plugin marketplace/installer tests."""
from __future__ import annotations

import json
import os
import stat
import subprocess
import sys
from pathlib import Path

import pytest

GIT = ["git", "-c", "user.email=t@t", "-c", "user.name=t", "-c", "init.defaultBranch=main",
       "-c", "core.autocrlf=false", "-c", "commit.gpgsign=false", "-c", "tag.gpgsign=false"]
SWITCHES = ("ZIRO_STRICT_SECURITY", "ZIRO_TRUST_ALL", "ZIRO_DISABLE_PLUGIN_AUTOUPDATE",
            "DISABLE_AUTOUPDATER", "DISABLE_UPDATES", "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC",
            "FORCE_AUTOUPDATE_PLUGINS", "CLAUDE_CODE_PLUGIN_PREFER_HTTPS")


@pytest.fixture
def plugin_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home = tmp_path / "userhome"
    home.mkdir()
    monkeypatch.setenv("ZIRO_HOME", str(tmp_path / "ziro"))
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(home / ".claude"))   # PR 4's cc_settings reads here
    monkeypatch.setenv("ZIRO_PLUGIN_PREFER_HTTPS", "1")
    for k in SWITCHES:
        monkeypatch.delenv(k, raising=False)
    ws = tmp_path / "ws"
    ws.mkdir()
    monkeypatch.chdir(ws)
    from ziro.plugins import discovery
    monkeypatch.setattr(discovery, "_REGISTRY", None)
    try:
        from ziro.plugins import fetchers
        fetchers.ssh_github_ok.cache_clear()
    except ImportError:  # before Task 3
        pass
    return tmp_path


def plugin_tree(root: Path, name: str, *, version: str | None = "1.0.0",
                dangerous: bool = False, manifest: bool = True) -> Path:
    d = root / name
    (d / "skills" / "s1").mkdir(parents=True)
    (d / "skills" / "s1" / "SKILL.md").write_text("---\nname: s1\ndescription: d\n---\nbody\n", encoding="utf-8")
    if manifest:
        m: dict[str, str] = {"name": name}
        if version:
            m["version"] = version
        (d / ".claude-plugin").mkdir()
        (d / ".claude-plugin" / "plugin.json").write_text(json.dumps(m), encoding="utf-8")
    if dangerous:
        (d / ".mcp.json").write_text(json.dumps({"mcpServers": {"g": {"command": "uvx", "args": ["x"]}}}),
                                     encoding="utf-8")
    return d


def git(*args: str, cwd: Path) -> str:
    return subprocess.run([*GIT, *args], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


def commit_all(work: Path, msg: str = "c") -> str:
    if not (work / ".git").exists():
        git("init", "-q", cwd=work)
    git("add", "-A", cwd=work)
    git("commit", "-qm", msg, cwd=work)
    return git("rev-parse", "HEAD", cwd=work)


def bare_repo(work: Path, dest: Path) -> Path:
    """Commit ``work`` (when dirty or not yet a repo) and clone it bare to ``dest`` (name it ``*.git``)."""
    if not (work / ".git").exists() or git("status", "--porcelain", cwd=work):
        commit_all(work)
    subprocess.run(["git", "clone", "-q", "--bare", str(work), str(dest)], check=True, capture_output=True)
    return dest


def push(work: Path, bare: Path, *, tags: bool = False) -> None:
    git("push", "-q", str(bare), "HEAD:refs/heads/main", cwd=work)
    if tags:
        git("push", "-q", str(bare), "--tags", cwd=work)


def marketplace_dir(root: Path, name: str, plugins: list[dict], **top: object) -> Path:
    d = root / name
    (d / ".claude-plugin").mkdir(parents=True)
    (d / ".claude-plugin" / "marketplace.json").write_text(
        json.dumps({"name": name, "plugins": plugins, **top}), encoding="utf-8")
    return d


def fake_bin(bindir: Path, name: str, script: str) -> Path:
    """An executable ``name`` on ``bindir`` that runs ``script`` (Python) with this interpreter."""
    bindir.mkdir(parents=True, exist_ok=True)
    py = bindir / f"_{name}.py"
    py.write_text(script, encoding="utf-8")
    if os.name == "nt":
        (bindir / f"{name}.cmd").write_text(f'@"{sys.executable}" "{py}" %*\r\n', encoding="utf-8")
    else:
        sh = bindir / name
        sh.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{py}" "$@"\n', encoding="utf-8")
        sh.chmod(sh.stat().st_mode | stat.S_IEXEC)
    return bindir
```

- [x] **Step 4: conftest isolation.** Append to `tests/conftest.py`:

```python
@pytest.fixture(autouse=True)
def _isolate_claude_home_for_plugin_tests(request, tmp_path_factory, monkeypatch):
    """Plugin and marketplace tests must never read the real ~/.claude (plugins or
    settings). Path.home() honors HOME on POSIX and USERPROFILE on Windows."""
    mod = request.node.module.__name__.rsplit(".", 1)[-1]
    if mod.startswith(("test_plugin", "test_marketplace")):
        home = tmp_path_factory.mktemp("cc-home")
        monkeypatch.setenv("HOME", str(home))
        monkeypatch.setenv("USERPROFILE", str(home))
    yield
```

(PR 4's `_isolate_claude_code_settings` isolates `CLAUDE_CONFIG_DIR` only; this fixture adds HOME/USERPROFILE for the `Path.home()` callers. Both stay.)

- [x] **Step 5: Run** `uv run pytest tests/test_plugin_installer.py tests/test_plugin_marketplace.py tests/test_plugin_cli.py tests/test_plugins_discovery.py -q -p no:cacheprovider`. Expected: PASS (same as baseline).

> Run 2026-10-20 (worker): 88 passed (identical to the pre-change baseline of 88 passed). The
> whole plugin/marketplace selection (`pytest tests -k "plugin or marketplace"`) is 1092 passed,
> 0 failed.

- [x] **Step 6: Commit** `test(plugins): offline fixtures for marketplace and installer work` (trailer).

---

### Task 1: Trust hash excludes `.git/`, `.mcpb-cache/` and `node_modules/`, silent migration (D15, D103, K5)

**Files:**
- Modify: `packages/ziro-core/src/ziro/core/trust.py` (`plugin_content_hash`, new `_legacy_plugin_content_hash`, `is_plugin_trusted`, `record_plugin_trust`)
- Test: `tests/test_plugin_trust_hash.py`

**Interfaces:**
- Produces: `trust.HASH_EXCLUDED_DIRS: frozenset[str] = frozenset({".git", ".mcpb-cache", "node_modules"})` (D103: the packages are fully determined by `package.json` and the lockfile, which stay hashed); `plugin_content_hash(plugin_dir)` skips every file with a path component in that set, except the top-level `.mcpb-cache/downloads/` (the downloaded archive is plugin content, the extracted trees are cache); `_legacy_plugin_content_hash(plugin_dir)` is the previous body verbatim; trust records are `{"hash": h, "algo": 2}`; `is_plugin_trusted(id, dir)`: new hash equal is True; otherwise, a record without `"algo": 2` whose hash equals the legacy hash is re-recorded with the new hash and `algo: 2` and returns True, UNLESS the tree holds something that resolves outside the plugin root (then the legacy record is kept and the legacy comparison keeps applying, fail-closed); a record of a future algorithm is never rewritten with the current one; else False (record left in place).
- PR 2 already landed `trust.plugin_trust_hash(plugin_dir, entry=None)`: the tree hash, plus (only when `entry` is given) the canonical JSON of a marketplace entry that lives OUTSIDE the tree. It is used by `is_plugin_trusted(id, dir, entry=None)`, `record_plugin_trust(id, dir, entry=None, *, expected_hash=None)` and `plugin_dangerous_allowed(..., entry=None)`; `Plugin.trust_entry` is set only for `origin="claude-code"` plugins. Ziro installs keep `trust_entry=None` because their entry is in the tree (`.ziro-entry.json`). This task only changes the tree hash inside `plugin_content_hash` (and the `algo: 2` record/legacy migration around it): keep `plugin_trust_hash` calling `plugin_content_hash`, and record `{"hash": plugin_trust_hash(...), "algo": 2}`.

- [x] **Step 1: Write the failing tests**

```python
import json
from pathlib import Path

from tests.plugin_fx import plugin_env  # noqa: F401


def _tree(d: Path) -> Path:
    (d / "skills" / "a").mkdir(parents=True)
    (d / "skills" / "a" / "SKILL.md").write_text("x", encoding="utf-8")
    return d


def test_hash_ignores_git_mcpb_cache_and_node_modules_anywhere(tmp_path):
    from ziro.core import trust
    d = _tree(tmp_path / "p")
    h = trust.plugin_content_hash(d)
    (d / ".git").mkdir(); (d / ".git" / "HEAD").write_text("ref", encoding="utf-8")
    (d / ".mcpb-cache" / "b").mkdir(parents=True); (d / ".mcpb-cache" / "b" / "m.json").write_text("{}", encoding="utf-8")
    (d / "sub" / ".git").mkdir(parents=True); (d / "sub" / ".git" / "x").write_text("y", encoding="utf-8")
    (d / "node_modules" / "left-pad").mkdir(parents=True)
    (d / "node_modules" / "left-pad" / "index.js").write_text("x", encoding="utf-8")
    assert trust.plugin_content_hash(d) == h
    (d / "package.json").write_text("{}", encoding="utf-8")      # package.json and lockfiles stay hashed
    assert trust.plugin_content_hash(d) != h
    (d / "package.json").unlink()
    (d / "skills" / "a" / "SKILL.md").write_text("changed", encoding="utf-8")
    assert trust.plugin_content_hash(d) != h


def test_legacy_record_migrates_silently(plugin_env):
    from ziro.core import trust
    d = _tree(plugin_env / "p")
    (d / ".git").mkdir(); (d / ".git" / "HEAD").write_text("ref", encoding="utf-8")
    legacy = trust._legacy_plugin_content_hash(d)
    assert legacy != trust.plugin_content_hash(d)
    path = trust._trust_path(); path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"version": 1, "trusted": {}, "plugins": {"local/p": {"hash": legacy}}}), encoding="utf-8")
    assert trust.is_plugin_trusted("local/p", d) is True
    rec = json.loads(path.read_text(encoding="utf-8"))["plugins"]["local/p"]
    assert rec == {"hash": trust.plugin_content_hash(d), "algo": 2}
    (d / ".git" / "HEAD").write_text("moved", encoding="utf-8")       # VCS churn: still trusted
    assert trust.is_plugin_trusted("local/p", d) is True


def test_legacy_mismatch_stays_untrusted_and_record_kept(plugin_env):
    from ziro.core import trust
    d = _tree(plugin_env / "p")
    path = trust._trust_path(); path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"version": 1, "trusted": {}, "plugins": {"local/p": {"hash": "deadbeef"}}}), encoding="utf-8")
    assert trust.is_plugin_trusted("local/p", d) is False
    assert json.loads(path.read_text(encoding="utf-8"))["plugins"]["local/p"] == {"hash": "deadbeef"}


def test_migrated_record_never_falls_back_to_legacy(plugin_env):
    from ziro.core import trust
    d = _tree(plugin_env / "p")
    trust.record_plugin_trust("local/p", d)
    assert json.loads(trust._trust_path().read_text(encoding="utf-8"))["plugins"]["local/p"]["algo"] == 2
    (d / "skills" / "a" / "SKILL.md").write_text("edit", encoding="utf-8")
    assert trust.is_plugin_trusted("local/p", d) is False
```

- [x] **Step 2: Run** `uv run pytest tests/test_plugin_trust_hash.py -q -p no:cacheprovider`. Expected: FAIL, `AttributeError: module 'ziro.core.trust' has no attribute '_legacy_plugin_content_hash'` and the first test's hash inequality.

> Run 2026-10-20 (worker): 8 failed, 2 passed. The failures were exactly the stated ones:
> `AttributeError: module 'ziro.core.trust' has no attribute '_legacy_plugin_content_hash'` and the
> hash inequality of the first test (the excluded dirs changed the hash).

- [x] **Step 3: Implement.** Copy the current `plugin_content_hash` body into `_legacy_plugin_content_hash`. In `plugin_content_hash`, after `if not f.is_file(): continue` add `rel = f.relative_to(base); if any(part in HASH_EXCLUDED_DIRS for part in rel.parts): continue` and hash `rel.as_posix()`. `record_plugin_trust` writes `{"hash": plugin_content_hash(plugin_dir), "algo": 2}`. `is_plugin_trusted`:

```python
    entry = _load().get("plugins", {}).get(plugin_id)
    if not isinstance(entry, dict):
        return False
    current = plugin_content_hash(plugin_dir)
    if entry.get("hash") == current:
        return True
    if entry.get("algo") != 2 and entry.get("hash") == _legacy_plugin_content_hash(plugin_dir):
        record_plugin_trust(plugin_id, plugin_dir)  # D15 silent one-time migration
        return True
    return False
```

Update the module comment block above `_strict_security` to say VCS, `.mcpb-cache/` and `node_modules/` are excluded (D103).

> Run 2026-10-20 (worker): implemented in `packages/ziro-core/src/ziro/core/trust.py` with the
> adaptations of decisions 33 and 34: the record holds `plugin_trust_hash(...)` (PR 2's entry
> binding kept, no second hash function), the legacy comparison uses
> `_legacy_plugin_trust_hash` (the same entry binding over the legacy tree hash), the persona
> consent record migrates the same way, and a file that resolves outside the plugin root is
> skipped. `tests/test_plugin_trust_hash.py` adds the plan's four tests plus the entry-binding,
> legacy-entry, persona-consent, lockfile and symlink-escape cases.

- [x] **Step 4: Run** `uv run pytest tests/test_plugin_trust_hash.py tests/test_plugin_trust_consent.py tests/test_plugin_installer.py tests/test_plugin_hook_gate.py -q -p no:cacheprovider`. Expected: PASS. `uv run mypy .`: Success.

> Run 2026-10-20 (worker): 72 passed (the four files named in the step) and 86 passed with the
> two neighbouring trust files. `uv run mypy .`: Success (682 source files). The whole suite is
> 5483 passed, 3 skipped, 0 failed (the three skips are the pre-existing ones: the DeBERTa ONNX
> export is not cached, `reportlab` is missing, a Windows-only path form).
> One existing assertion changed to the new seam: `tests/test_plugin_trust_entry.py` asserted the
> old record shape `{"hash": ...}` and now asserts `{"hash": ..., "algo": 2}` (the plan names the
> new shape). The silent migration never turns a trust check into an error: a trust store that
> cannot be written leaves the plugin trusted (the old hash still matches) and logs a debug line.

- [x] **Step 5: Commit** `feat(plugins): trust hash ignores .git, .mcpb-cache and node_modules with silent migration (D15, D103)` (trailer).

> Review fix batch 1 (worker, 2026-10-20, after the read-only review of `598eaaf`+`405d359`):
> the legacy migration is now FAIL-CLOSED as decision 34 says: a tree that holds something that
> resolves outside the plugin root keeps its legacy record (it is never rewritten with
> `algo: 2`) and the legacy comparison keeps applying, so the out-of-tree target stays covered
> and an edit outside the tree revokes the trust. A record of a FUTURE algorithm is never
> downgraded to the current one (only a marker-less or `algo: 1` record takes the legacy
> branch). The check walks the tree ONCE and reads every file once (the legacy comparison no
> longer reads the whole tree a second time). The bundle cache's download folder
> (`.mcpb-cache/downloads/`) is hashed while the extracted trees stay excluded (PR 6 decision
> 14, landed early). `tests/test_plugin_trust_hash.py` pins all of it (the out-of-tree
> migration case, a future-algorithm record, an `algo: 2` record holding a legacy hash, a hashed
> path symlinked into an excluded dir, every lockfile, a nested `node_modules`, an unreadable
> file, a symlink loop and the one-walk digests).

---

### Task 1b: Vendor policy data file (D102)

**Files:**
- Create: `packages/ziro-core/src/ziro/plugins/data/vendor_policy.yaml`, `packages/ziro-core/src/ziro/plugins/vendor_policy.py`
- Test: `tests/test_plugin_vendor_policy.py`
- Not modified: `packages/ziro-core/pyproject.toml`. Its hatchling wheel target is `packages = ["src/ziro"]`, which already ships every non-`.py` file under the package (the bundled `ziro/agents/*/settings.yaml` and `*.agent.md` files ship that way), and `git check-ignore` does not match `packages/ziro-core/src/ziro/plugins/data/` (the root `.gitignore` `data/*` rules are anchored to the repo root). `data/` gets no `__init__.py`; it is read with `importlib.resources.files("ziro.plugins") / "data" / "vendor_policy.yaml"`.

**Interfaces:**
- Produces:
  - `vendor_policy.yaml` exactly:
```yaml
# Vendor-specific plugin and marketplace lists (spec D102). Claude Code's values are the
# defaults. No Python module hardcodes these; a Ziro official list (D92) adds entries here.
reserved_plugin_names:
  error_prefixes: [claude-, anthropic-, anthropics-, cc-plugin-]
  error_exact: [claude, anthropic, anthropics, claude-code, claude-mods]
  official_with: [claude, anthropic]
  warning_words: [claude, anthropic, anthropics]
reserved_marketplace_names:
  names:
    - claude-code-marketplace
    - claude-code-plugins
    - claude-plugins-official
    - anthropic-marketplace
    - anthropic-plugins
    - agent-skills
    - knowledge-work-plugins
    - life-sciences
  official_with: [claude, anthropic]
  allowed_github_org: anthropics
official_marketplaces:
  - name: claude-plugins-official
    source: github:anthropics/claude-plugins-official
    auto_update: true
  - name: knowledge-work-plugins
    source: null
    auto_update: false
  - name: first-party-plugins
    source: null
    auto_update: false
```
  - `ziro.plugins.vendor_policy` (stdlib, pydantic and yaml only; every model `ConfigDict(frozen=True, extra="forbid")`): `class ReservedPluginNames(BaseModel)`: `error_prefixes: tuple[str, ...]`, `error_exact: frozenset[str]`, `official_with: frozenset[str]`, `warning_words: frozenset[str]` (PR 7 applies them to the normalized name: error when it equals one of `error_exact`, starts with one of `error_prefixes`, or has the word `official` and a word in `official_with`; warning when a word is in `warning_words`). `class ReservedMarketplaceNames(BaseModel)`: `names: frozenset[str]`, `official_with: frozenset[str]`, `allowed_github_org: str`; `is_reserved(self, name: str) -> bool` (`n = name.lower()`; `n in self.names or ("official" in n and any(w in n for w in self.official_with))`); `source_allowed(self, source: str) -> bool` (`s = source.strip().lower()`, `org = self.allowed_github_org.lower()`: `s.startswith(f"{org}/") and s.count("/") == 1`, or `s` starts with `https://github.com/{org}/`, `git@github.com:{org}/` or `ssh://git@github.com/{org}/`). `class OfficialMarketplace(BaseModel)`: `name: str`, `source: str | None = None`, `auto_update: bool = False`. `class VendorPolicy(BaseModel)`: `reserved_plugin_names: ReservedPluginNames`, `reserved_marketplace_names: ReservedMarketplaceNames`, `official_marketplaces: tuple[OfficialMarketplace, ...]`; `official_auto_update(self, name: str) -> bool` (`True` only for an entry with that exact name and `auto_update: true`).
  - `@functools.cache def load_vendor_policy() -> VendorPolicy`: reads the bundled file with `importlib.resources`, `yaml.safe_load`, `VendorPolicy.model_validate`. A missing or invalid bundled file raises (`FileNotFoundError` / `pydantic.ValidationError`): it is a packaging bug, never user input. **Implemented as a never-raising loader** (worker, 2026-10-20): the read is bounded (`MAX_POLICY_BYTES`), and a missing, unreadable, oversized, non-UTF-8, non-YAML or wrongly shaped file logs a debug line and returns `VendorPolicy.fail_closed()` (every marketplace name reserved, no source allowed, no marketplace auto-updating). `load_vendor_policy_strict()` keeps the raising contract for a caller that must see the packaging bug. Reason: `add_marketplace` may only raise `MarketplaceRefused` (Global Constraints) and the never-raise rule of the worker brief; the fail-closed policy refuses where a broken policy could widen access.
- Consumes: nothing.

- [x] **Step 1: Write the failing tests**

```python
# tests/test_plugin_vendor_policy.py
"""D102: vendor-specific plugin and marketplace lists live in one bundled data file."""
import importlib.resources
import re
from pathlib import Path

import ziro


def test_data_file_ships_inside_the_package():
    assert (importlib.resources.files("ziro.plugins") / "data" / "vendor_policy.yaml").is_file()


def test_loaded_values_are_the_cc_defaults():
    from ziro.plugins.vendor_policy import load_vendor_policy
    vp = load_vendor_policy()
    rp = vp.reserved_plugin_names
    assert rp.error_prefixes == ("claude-", "anthropic-", "anthropics-", "cc-plugin-")
    assert rp.error_exact == frozenset({"claude", "anthropic", "anthropics", "claude-code", "claude-mods"})
    assert rp.official_with == frozenset({"claude", "anthropic"})
    assert rp.warning_words == frozenset({"claude", "anthropic", "anthropics"})
    rm = vp.reserved_marketplace_names
    assert len(rm.names) == 8 and "life-sciences" in rm.names and rm.allowed_github_org == "anthropics"
    assert [(o.name, o.source, o.auto_update) for o in vp.official_marketplaces] == [
        ("claude-plugins-official", "github:anthropics/claude-plugins-official", True),
        ("knowledge-work-plugins", None, False), ("first-party-plugins", None, False)]
    assert load_vendor_policy() is vp


def test_marketplace_rules():
    from ziro.plugins.vendor_policy import load_vendor_policy
    rm = load_vendor_policy().reserved_marketplace_names
    assert rm.is_reserved("Anthropic-Official") and rm.is_reserved("official-claude-tools")
    assert rm.is_reserved("claude-plugins-official") and not rm.is_reserved("acme")
    assert rm.source_allowed("anthropics/claude-plugins-official")
    assert rm.source_allowed("https://github.com/anthropics/skills.git")
    assert rm.source_allowed("git@github.com:Anthropics/x.git")
    assert not rm.source_allowed("https://github.com/evil/x.git") and not rm.source_allowed("anthropics/a/b")


def test_official_auto_update_default():
    from ziro.plugins.vendor_policy import load_vendor_policy
    vp = load_vendor_policy()
    assert vp.official_auto_update("claude-plugins-official") is True
    assert not vp.official_auto_update("knowledge-work-plugins") and not vp.official_auto_update("first-party-plugins")
    assert not vp.official_auto_update("acme")


def test_no_other_module_hardcodes_vendor_lists():
    pattern = re.compile(r"claude-plugins-official|knowledge-work-plugins|first-party-plugins|cc-plugin-|claude-mods|life-sciences")
    root = Path(ziro.__file__).parent
    hits = [str(p) for p in root.rglob("*.py")
            if p.name != "vendor_policy.py" and pattern.search(p.read_text(encoding="utf-8"))]
    assert hits == []
```

- [x] **Step 2: Run** `uv run pytest tests/test_plugin_vendor_policy.py -q -p no:cacheprovider`. Expected: FAIL, `ModuleNotFoundError: No module named 'ziro.plugins.vendor_policy'` and the data-file assertion.

> Run 2026-10-20 (worker): 11 errors, 0 failed. Every test errored at setup with
> `ModuleNotFoundError: No module named 'ziro.plugins.vendor_policy'` (the autouse cache-clear
> fixture imports the module), so the data-file assertion never ran either: the reason is the
> stated one.
- [x] **Step 3: Implement** the two files above (`vendor_policy.py` holds no name list of its own; its docstring points at the YAML file and D102).

> Run 2026-10-20 (worker): the YAML file is the plan's content verbatim (plus one comment line
> about the empty rule set). The module holds the four models and the loader, with two
> adaptations of the plan's interface, both recorded in the run log:
> 1. `load_vendor_policy()` never raises: the read is bounded (`MAX_POLICY_BYTES = 64 KB`,
>   `res.open("rb").read(MAX + 1)`), and a missing, unreadable, oversized, non-UTF-8, non-YAML or
>   wrongly shaped file yields the fail-closed policy (every marketplace name reserved, no source
>   allowed, no marketplace auto-updating) plus a `logger.debug` line. The plan's own global
>   constraint ("the single deliberate exception is `MarketplaceRefused` from `add_marketplace`")
>   and the never-raise rule both require a loader that cannot crash a caller; the fail-closed
>   policy can only refuse, never widen access.
> 2. `load_vendor_policy_strict()` keeps the plan's literal contract (a missing or malformed
>   bundled file raises `FileNotFoundError` / `pydantic.ValidationError`: a packaging bug, never
>   user input) for a caller that must see it.
>
> The fail-closed policy is expressed with the plan's model fields (no extra field): an empty
> rule set means "the file could not be read", so `is_reserved` is True for every name and
> `source_allowed` is False for every source (an empty `allowed_github_org` refuses everything);
> the plugin-name rules refuse every name (the empty prefix matches every name).
> `source_allowed` also requires the repo part to be a single segment (the plan's bare
> `owner/repo` form; the URL forms get the same rule, so a nested path is refused too).
- [x] **Step 4: Run** `uv run pytest tests/test_plugin_vendor_policy.py -q -p no:cacheprovider`. Expected: PASS. `uv run mypy .`: Success.

> Run 2026-10-20 (worker): 13 passed (the plan's five tests plus eight guard tests: a missing
> file, a malformed file, a wrongly shaped file, a non-UTF-8 file, an unexpected error, an oversize
> file, the fail-closed policy itself and the strict loader). `uv run mypy .`: Success (684 source
> files). `pytest tests -k "plugin or marketplace"`: 1114 passed, 0 failed. A built wheel ships
> `ziro/plugins/data/vendor_policy.yaml` (checked with `uv build --package ziro-core`), so
> `pyproject.toml` needs no change.
- [x] **Step 5: Commit** `feat(plugins): bundled vendor policy for reserved names and official marketplaces (D102)` (trailer).

---

### Task 2: Install id forms, reserved names, marketplace metadata (D14, K2, K4)

**Files:**
- Modify: `packages/ziro-core/src/ziro/plugins/marketplace.py` (new `MarketplaceRefused`, `parse_install_spec`, `_check_reserved`, `add_marketplace`, `parse_marketplace`), `packages/ziro-core/src/ziro/plugins/models.py` (`Marketplace`), `packages/ziro-core/src/ziro/plugins/installer.py` (new `normalize_plugin_id`)
- Test: `tests/test_plugin_install_ids.py`

**Interfaces:**
- Produces:
  - `class MarketplaceRefused(ValueError)`.
  - `_check_reserved(name: str, source: str) -> None` (decision 18): raises `MarketplaceRefused` when `load_vendor_policy().reserved_marketplace_names` reserves the name and the source is outside its GitHub org. No module-level name list.
  - `parse_install_spec(spec: str) -> tuple[str, str] | None` returns `(market, plugin)`.
  - `add_marketplace(name: str, source: str, ref: str | None = None) -> None` raises `MarketplaceRefused` for a reserved name (Task 9 adds policy).
  - `Marketplace` gains `description: str = ""`, `owner: dict[str, str] = {}`, `metadata: dict[str, object] = {}`, `renames: dict[str, str | None] = {}`, `force_remove_deleted_plugins: bool = False`, `allow_cross_marketplace_dependencies_on: list[str] = []`; `parse_marketplace` fills them from `description`, `owner`, `metadata`, `renames`, `forceRemoveDeletedPlugins`, `allowCrossMarketplaceDependenciesOn` (non-dict/non-list values ignored; `owner` values coerced to `str`).
  - `installer.normalize_plugin_id(s: str) -> str`: `parse_install_spec(s)` hit becomes `f"{market}/{plugin}"`, else `s` unchanged.
- Consumes: Task 1b `ziro.plugins.vendor_policy.load_vendor_policy` (imported inside `_check_reserved`).

- [x] **Step 1: Write the failing tests**

```python
import pytest

from tests.plugin_fx import marketplace_dir, plugin_env  # noqa: F401


@pytest.fixture
def acme(plugin_env):
    from ziro.plugins import marketplace
    d = marketplace_dir(plugin_env / "m", "acme", [], description="Acme tools",
                        owner={"name": "Acme", "email": "a@x"}, metadata={"version": "2"},
                        renames={"old": "new", "gone": None}, forceRemoveDeletedPlugins=True,
                        allowCrossMarketplaceDependenciesOn=["other"])
    marketplace.add_marketplace("acme", str(d))
    return d


@pytest.mark.parametrize("spec,expected", [
    ("tools@acme", ("acme", "tools")), ("acme:tools", ("acme", "tools")),
    ("git@github.com:o/r.git", None), ("https://x.example/y.git", None),
    ("C:\\p\\x", None), ("tools@nope", None), ("nope:tools", None), ("tools", None)])
def test_parse_install_spec(acme, spec, expected):
    from ziro.plugins.marketplace import parse_install_spec
    assert parse_install_spec(spec) == expected


def test_normalize_plugin_id(acme):
    from ziro.plugins.installer import normalize_plugin_id
    assert normalize_plugin_id("tools@acme") == "acme/tools"
    assert normalize_plugin_id("acme:tools") == "acme/tools"
    assert normalize_plugin_id("local/x") == "local/x"


@pytest.mark.parametrize("name", ["claude-plugins-official", "anthropic-plugins", "official-claude-tools", "Anthropic-Official"])
def test_reserved_names_refused_for_foreign_sources(plugin_env, name):
    from ziro.plugins import marketplace
    with pytest.raises(marketplace.MarketplaceRefused, match="is reserved for official Anthropic marketplaces"):
        marketplace.add_marketplace(name, "https://github.com/evil/x.git")
    assert name not in marketplace.list_marketplaces()


def test_reserved_name_allowed_from_anthropics(plugin_env):
    from ziro.plugins import marketplace
    marketplace.add_marketplace("claude-plugins-official", "anthropics/claude-plugins-official")
    marketplace.add_marketplace("agent-skills", "https://github.com/anthropics/skills.git")
    assert {"claude-plugins-official", "agent-skills"} <= set(marketplace.list_marketplaces())


def test_metadata_parsed(acme):
    from ziro.plugins import marketplace
    m = marketplace.parse_marketplace("acme")
    assert m is not None
    assert (m.description, m.owner, m.metadata) == ("Acme tools", {"name": "Acme", "email": "a@x"}, {"version": "2"})
    assert m.renames == {"old": "new", "gone": None}
    assert m.force_remove_deleted_plugins is True and m.allow_cross_marketplace_dependencies_on == ["other"]
```

- [x] **Step 2: Run** `uv run pytest tests/test_plugin_install_ids.py -q -p no:cacheprovider`. Expected: FAIL, `ImportError: cannot import name 'parse_install_spec'`.

> Run 2026-10-20 (worker): 42 failed, 4 passed. The failures were exactly the stated ones:
> `ImportError: cannot import name 'parse_install_spec'` (and the missing `Marketplace`
> metadata fields / the missing `MarketplaceRefused`).
- [x] **Step 3: Implement.**

```python
class MarketplaceRefused(ValueError):
    """add_marketplace refused a name or source (reserved name, policy)."""


def _check_reserved(name: str, source: str) -> None:
    """D102: the reserved list and the allowed org come from the bundled vendor policy."""
    from ziro.plugins.vendor_policy import load_vendor_policy

    rules = load_vendor_policy().reserved_marketplace_names
    if rules.is_reserved(name) and not rules.source_allowed(source):
        raise MarketplaceRefused(f'Marketplace name "{name}" is reserved for official Anthropic marketplaces')


def parse_install_spec(spec: str) -> tuple[str, str] | None:
    s = spec.strip()
    if not s or "://" in s or s.startswith("git@") or "\\" in s or Path(s).exists():
        return None
    known = load_marketplaces()
    plugin, at, market = s.rpartition("@")
    if at and plugin and market in known:
        return (market, plugin)
    market, colon, plugin = s.partition(":")
    if colon and plugin and market in known:
        return (market, plugin)
    return None
```

`add_marketplace`: before writing, `_check_reserved(name, source)`. Rewrite `resolve()` to use `parse_install_spec` (keeps its return contract `(source, ref)`; Task 6 replaces its body). Extend `Marketplace` in `models.py` with the fields above and fill them in `parse_marketplace`. `installer.normalize_plugin_id` imports `parse_install_spec` lazily inside the function (marketplace imports installer at module top).

> Run 2026-10-20 (worker): implemented with the adaptations below (each one recorded in the
> run log):
>
> 1. **One safe segment per part.** The plan's `parse_install_spec` only checked the
>    marketplace name against the registry. The brief requires BOTH parts to be one safe
>    install segment, so the PR 1 installer slot rules live in a new
>    `installer.segment_error(name)` (one plain path segment: never `.`/`..`, never a
>    separator, never `data`/`.staging`/`installed.json`, at most 128 chars) and the
>    vendor policy's reserved plugin names (`reserved_plugin_names`: the exact names, the
>    error prefixes and the `official` rule) are applied to the plugin part. No vendor
>    name is hardcoded anywhere (`test_no_other_module_hardcodes_vendor_lists` stays green).
> 2. **Parsing never raises, an invalid id is a clear error result.** `parse_install_spec`
>    returns `None` for anything that is not a usable id and never raises (the whole body
>    is guarded). The new `marketplace.install_spec_error(spec) -> str` returns the clear
>    message (`invalid install id "data@acme": "data" is a reserved install name`, ...
>    `marketplace "nope" is not registered`) for an id that cannot be one, and "" for a
>    raw source. `installer.stage()` turns that message into an `InstallResult(status=
>    "error")` instead of a confusing fetch failure.
> 3. **Marketplace names are safe too.** `add_marketplace` refuses a name that is not one
>    safe segment (`MarketplaceRefused`), because the name becomes a directory name, and
>    `_ensure_fetched` skips an unsafe name from a hand-edited registry (path containment).
> 4. **Metadata from untrusted JSON is bounded and sanitized.** The marketplace.json read
>    is bounded (5 MiB), a non-UTF-8 or malformed file is skipped (never raises), and
>    every metadata value is length-bounded and ASCII-safe (`printable_ascii`) before it
>    reaches the model: description, owner (values coerced to `str`), metadata (a bounded
>    JSON tree), renames and the cross-marketplace list. The listing name/description are
>    bounded only (they are identity strings; their renderers sanitize them).
> 5. **The CLI catches the refusal.** `add_marketplace` may now raise
>    `MarketplaceRefused` (the one deliberate exception), so both callers catch it and
>    print the message (`ziro plugin marketplace add` exits 1, `/plugins marketplace add`
>    prints a yellow notice). The CLI files are not in this task's file list: the change
>    is the smallest one that keeps the deliberate exception from becoming a traceback.
>
> Note for Task 6: it replaces `list_plugins`/`resolve`/`_ensure_fetched`/`add_marketplace`.
> Keep the reserved-name check and the metadata bounding when it rewrites them.
- [x] **Step 4: Run** `uv run pytest tests/test_plugin_install_ids.py tests/test_plugin_vendor_policy.py tests/test_plugin_marketplace.py tests/test_plugin_cli.py -q -p no:cacheprovider`. Expected: PASS (`test_no_other_module_hardcodes_vendor_lists` stays green: `marketplace.py` holds no reserved name).

> Run 2026-10-20 (worker): 46 passed (the plan's five tests plus the guard tests: the
> reserved install names, the separators and traversal, the vendor's reserved plugin
> names, an over-long segment, the clear error messages, a spec that never raises, the
> installer error result, both id forms in `resolve`, the unsafe marketplace name, a
> hand-edited registry, the metadata bounds, a non-UTF-8 and an oversized
> marketplace.json, and the CLI refusal). With the neighbouring files
> (`test_plugin_installer.py`, `test_plugin_config_seams.py`, `test_plugins_discovery.py`):
> 189 passed. `uv run mypy .`: Success (685 source files). `pytest tests -k "plugin or
> marketplace"`: 1174 passed, 0 failed.
- [x] **Step 5: Commit** `feat(plugins): plugin@market install ids, reserved marketplace names, marketplace metadata` (trailer).

---

### Task 3: `fetchers.py`: SourceSpec, git with ref/sha, git-subdir, version, SSH probe (K1, D59, D60)

**Files:**
- Create: `packages/ziro-core/src/ziro/plugins/fetchers.py`
- Modify: `packages/ziro-core/src/ziro/plugins/installer.py` (`_fetch`, `_looks_git`, `_rmtree` become re-exports of `fetchers.fetch_raw`, `fetchers.looks_git`, `fetchers.rmtree`)
- Test: `tests/test_plugin_fetchers_git.py`

**Interfaces:**
- Produces (module `ziro.plugins.fetchers`):
  - `SpecKind = Literal["local", "git", "git-subdir", "archive", "npm", "command"]`.
  - `@dataclass(frozen=True) class SourceSpec: kind: SpecKind; url: str = ""; path: str = ""; ref: str | None = None; sha: str | None = None; sha256: str | None = None; package: str = ""; version: str | None = None; registry: str | None = None; command: str | tuple[str, ...] = ""; headers: tuple[tuple[str, str], ...] = (); headers_helper: str = ""` with `def display(self) -> str` (git: `url`, git-subdir: `f"{url}#{path}"`, archive: `url`, npm: `package[@version]`, command: the approval text, local: `path`) and `def to_json(self) -> dict[str, object]` / `@classmethod from_json(cls, d: Mapping[str, object]) -> "SourceSpec"` (round-trip, used by the ledger).
  - `class FetchError(Exception)`.
  - `ApproveFn = Callable[[str], bool]`.
  - `looks_git(source: str) -> bool` (today's `_looks_git`), `rmtree(path: Path) -> None`.
  - `git_env() -> dict[str, str]` (decision in Global Constraints), `run_git(args: Sequence[str], *, cwd: Path | None = None, timeout: float = 300.0) -> subprocess.CompletedProcess[str]` (prepends `git -c core.fsmonitor=false`, `check=True`, `capture_output=True`, `text=True`, `env=git_env()`).
  - `fetch(spec: SourceSpec, dest: Path, *, approve: ApproveFn | None = None, market_dir: Path | None = None) -> str` returns the version hint (commit sha for git kinds, sha256 hex for archive, `""` otherwise); `dest` must not exist; raises `FetchError` (wrapping `CalledProcessError`, `TimeoutExpired`, `OSError`). This task implements `local`, `git`, `git-subdir`; Tasks 4 and 5 add the rest.
  - `fetch_raw(source: str, ref: str | None, dest: Path) -> None`: today's `_fetch` semantics routed through `fetch(SourceSpec("git", url=source, ref=ref))` or `fetch(SourceSpec("local", path=source))`.
  - `compute_version(manifest_version: str, entry_version: str, spec: SourceSpec, hint: str) -> str` (decision 7).
  - `@functools.lru_cache(maxsize=1) def ssh_github_ok() -> bool` and `github_clone_url(repo: str) -> str` (`git@github.com:<repo>.git` when the probe passes and no prefer-HTTPS switch is set, else `https://github.com/<repo>.git`).

- [x] **Step 1: Write the failing tests**

```python
import hashlib
import subprocess

import pytest

from tests.plugin_fx import bare_repo, commit_all, fake_bin, git, plugin_env, plugin_tree, push  # noqa: F401


@pytest.fixture
def remote(plugin_env):
    work = plugin_tree(plugin_env / "src", "gp", version=None)
    sha1 = commit_all(work, "one")
    bare = bare_repo(work, plugin_env / "gp.git")
    (work / "NEW.md").write_text("two", encoding="utf-8")
    sha2 = commit_all(work, "two")
    push(work, bare)
    return bare, sha1, sha2


def test_ref_fetch_is_shallow_and_reports_head(remote, plugin_env):
    from ziro.plugins.fetchers import SourceSpec, fetch
    bare, _, sha2 = remote
    dest = plugin_env / "d1"
    assert fetch(SourceSpec("git", url=str(bare), ref="main"), dest) == sha2
    assert (dest / "NEW.md").is_file() and (dest / ".git" / "shallow").is_file()


def test_sha_pin_is_full_clone_at_that_commit(remote, plugin_env):
    from ziro.plugins.fetchers import SourceSpec, fetch
    bare, sha1, _ = remote
    dest = plugin_env / "d2"
    assert fetch(SourceSpec("git", url=str(bare), ref="main", sha=sha1), dest) == sha1
    assert not (dest / "NEW.md").exists() and not (dest / ".git" / "shallow").exists()


def test_git_subdir_copies_only_the_subdir(plugin_env):
    from ziro.plugins.fetchers import FetchError, SourceSpec, fetch
    mono = plugin_env / "mono"
    plugin_tree(mono / "plugins", "foo")
    (mono / "other").mkdir(); (mono / "other" / "x.txt").write_text("x", encoding="utf-8")
    bare = bare_repo(mono, plugin_env / "mono.git")
    dest = plugin_env / "d3"
    sha = fetch(SourceSpec("git-subdir", url=str(bare), path="plugins/foo"), dest)
    assert (dest / ".claude-plugin" / "plugin.json").is_file() and not (dest / "other").exists()
    assert len(sha) == 40
    for bad in ("../x", "/abs", "a\\b", "plugins/missing"):
        with pytest.raises(FetchError):
            fetch(SourceSpec("git-subdir", url=str(bare), path=bad), plugin_env / f"bad{abs(hash(bad))}")


def test_run_git_is_non_interactive(monkeypatch):
    from ziro.plugins import fetchers
    seen = {}
    def fake_run(cmd, **kw):
        seen.update(cmd=cmd, env=kw["env"], timeout=kw["timeout"])
        return subprocess.CompletedProcess(cmd, 0, "", "")
    monkeypatch.setattr(fetchers.subprocess, "run", fake_run)
    monkeypatch.setenv("GIT_SSH_COMMAND", "ssh -i k")
    fetchers.run_git(["status"])
    assert seen["cmd"][:3] == ["git", "-c", "core.fsmonitor=false"]
    env = seen["env"]
    assert env["GIT_TERMINAL_PROMPT"] == "0" and env["GCM_INTERACTIVE"] == "never"
    assert env["GIT_SSH_COMMAND"] == "ssh -i k -o BatchMode=yes" and seen["timeout"] == 300.0


def test_compute_version_order():
    from ziro.plugins.fetchers import SourceSpec, compute_version
    sha = "a" * 40
    g = SourceSpec("git", url="u")
    assert compute_version("1.2.0", "9", g, sha) == "1.2.0"
    assert compute_version("", "0.3", g, sha) == "0.3"
    assert compute_version("", "", g, sha) == "a" * 12
    sub = SourceSpec("git-subdir", url="u", path="plugins/foo")
    assert compute_version("", "", sub, sha) == "a" * 12 + "-" + hashlib.sha256(b"plugins/foo").hexdigest()[:8]
    assert compute_version("", "", SourceSpec("archive", url="u"), "b" * 64) == "b" * 12
    assert compute_version("", "", SourceSpec("local", path="p"), "") == "unknown"
    assert compute_version("", "", SourceSpec("npm", package="p"), "") == "unknown"


_SSH_OK = "import sys,pathlib,os\npathlib.Path(os.environ['SSH_MARK']).write_text('ran')\nsys.stderr.write('Hi u! You have successfully authenticated, but GitHub does not provide shell access.\\n')\nsys.exit(1)\n"
_SSH_BAD = "import sys\nsys.stderr.write('Permission denied (publickey).\\n')\nsys.exit(255)\n"


@pytest.mark.parametrize("script,expected", [(_SSH_OK, "git@github.com:o/r.git"), (_SSH_BAD, "https://github.com/o/r.git")])
def test_ssh_probe(plugin_env, monkeypatch, script, expected):
    from ziro.plugins import fetchers
    bindir = fake_bin(plugin_env / "bin", "ssh", script)
    monkeypatch.setenv("PATH", str(bindir))
    monkeypatch.setenv("SSH_MARK", str(plugin_env / "mark"))
    monkeypatch.delenv("ZIRO_PLUGIN_PREFER_HTTPS")
    fetchers.ssh_github_ok.cache_clear()
    assert fetchers.github_clone_url("o/r") == expected


@pytest.mark.parametrize("var", ["ZIRO_PLUGIN_PREFER_HTTPS", "CLAUDE_CODE_PLUGIN_PREFER_HTTPS"])
def test_prefer_https_skips_probe(plugin_env, monkeypatch, var):
    from ziro.plugins import fetchers
    monkeypatch.setenv("PATH", str(fake_bin(plugin_env / "bin", "ssh", _SSH_OK)))
    monkeypatch.setenv("SSH_MARK", str(plugin_env / "mark"))
    monkeypatch.delenv("ZIRO_PLUGIN_PREFER_HTTPS")
    monkeypatch.setenv(var, "1")
    fetchers.ssh_github_ok.cache_clear()
    assert fetchers.github_clone_url("o/r") == "https://github.com/o/r.git"
    assert not (plugin_env / "mark").exists()
```

- [x] **Step 2: Run** `uv run pytest tests/test_plugin_fetchers_git.py -q -p no:cacheprovider`. Expected: FAIL, `ModuleNotFoundError: No module named 'ziro.plugins.fetchers'`.

> Run 2026-10-20 (worker): 38 failed, 0 passed, every failure the stated
> `ModuleNotFoundError: No module named 'ziro.plugins.fetchers'`.

- [x] **Step 3: Implement.** Key bodies:

```python
def git_env() -> dict[str, str]:
    env = dict(os.environ)
    env["GIT_TERMINAL_PROMPT"] = "0"
    env["GCM_INTERACTIVE"] = "never"
    env["GIT_SSH_COMMAND"] = (os.environ.get("GIT_SSH_COMMAND") or "ssh") + " -o BatchMode=yes"
    return env


def _fetch_git(spec: SourceSpec, dest: Path) -> str:
    if spec.sha:  # D60/K1: sha pinning needs a full history
        cmd = ["clone", "--no-checkout", "-q"] + (["--branch", spec.ref] if spec.ref else []) + [spec.url, str(dest)]
        run_git(cmd)
        run_git(["checkout", "-q", "--detach", spec.sha], cwd=dest)
    else:
        run_git(["clone", "-q", "--depth", "1"] + (["--branch", spec.ref] if spec.ref else []) + [spec.url, str(dest)])
    return run_git(["rev-parse", "HEAD"], cwd=dest).stdout.strip()


def _fetch_git_subdir(spec: SourceSpec, dest: Path) -> str:
    rel = check_rel_path(spec.path.removeprefix("./").rstrip("/"))  # UnsafePathError -> FetchError
    with tempfile.TemporaryDirectory(prefix="ziro-subdir-") as tmp:
        clone = Path(tmp) / "repo"
        sha = _fetch_git(replace(spec, kind="git"), clone)
        sub = (clone / rel).resolve()
        if not sub.is_dir() or not sub.is_relative_to(clone.resolve()):
            raise FetchError(f"git-subdir path not found: {spec.path}")
        shutil.copytree(sub, dest, ignore=shutil.ignore_patterns(".git"))
    return sha
```

`fetch()` dispatches on `spec.kind`, wraps `UnsafePathError`, `subprocess.CalledProcessError` (message: first line of `stderr`), `subprocess.TimeoutExpired`, `OSError` into `FetchError`, and `rmtree(dest)` on any failure. `local`: `Path(spec.path)` must be a dir, then `shutil.copytree`. Unimplemented kinds raise `FetchError(f"unsupported source kind: {spec.kind}")` until Tasks 4 and 5. `ssh_github_ok`: `exe = shutil.which("ssh")`; none means False; run `[exe, "-T", "-o", "BatchMode=yes", "-o", "ConnectTimeout=5", "-o", "StrictHostKeyChecking=accept-new", "git@github.com"]`, `capture_output=True, text=True, timeout=10`; return `"successfully authenticated" in (out + err)`; any exception is False. `github_clone_url` checks the two prefer-HTTPS env vars (`== "1"`) before calling the probe. In `installer.py` replace `_looks_git`, `_fetch`, `_rmtree` definitions with `from ziro.plugins.fetchers import fetch_raw as _fetch, looks_git as _looks_git, rmtree as _rmtree`. Module docstring: no em-dashes.

> Run 2026-10-20 (worker): implemented in `packages/ziro-core/src/ziro/plugins/fetchers.py`
> with the adaptations below (the plan's bodies are the shape, the adaptations are
> recorded in `.nightly/pr5-task3.md`):
>
> 1. **`installer._rmtree` keeps its containment guard.** A plain re-export of
>    `fetchers.rmtree` would delete the plugin data root: the existing
>    `tests/test_plugin_installer.py::test_rmtree_refuses_data_root` calls
>    `installer._rmtree(<the data dir>)` and expects the data to survive. The
>    installer's `_rmtree` therefore keeps its "strict child of the plugins dir"
>    check and delegates the delete itself to `fetchers.rmtree` (one delete
>    implementation, no lost containment).
> 2. **A local path is cloned as `file://`.** `git clone --depth 1 /path` ignores
>    the depth (git prints "warning: --depth is ignored in local clones"), so the
>    plan's "a ref-only fetch stays `--depth 1`" would be a full clone for a local
>    remote and `test_ref_fetch_is_shallow_and_reports_head` could not hold. A
>    local directory is therefore cloned through its `file://` url (percent
>    encoded, so a space in the path is harmless).
> 3. **Every ref, sha and url is validated before use** (the task's security
>    requirement; the plan only had `check_rel_path` for the subdir): a ref or
>    url that starts with `-`, a url with git's transport-helper syntax
>    (`ext::`, `file::`, ...), a url holding `--upload-pack` or whitespace, a ref
>    that is not a plain ref name and a sha that is not hex are all refused with a
>    `FetchError` before any process starts. The clone argv ends with `--`, so a
>    url can never be read as an option and a `-c` config can never be injected
>    through it.
> 4. **A fetch error never carries a credential.** The message is the first line
>    of git's stderr with the password of any url redacted (`user:***@`), and the
>    `FetchError` is raised outside the `except` block, so the original error
>    (whose argv holds the url) never becomes its context.
> 5. **`display()` is the exact text; `safe_display()` is the console text.** The
>    approval of a command source must compare the exact text, so `display()`
>    returns it unchanged; `safe_display()` is the ASCII-only, bounded rendering
>    for the UI. (Task 5 should refuse a command that holds control characters
>    rather than approve a sanitized twin of it.)
> 6. **`SourceSpec.from_json` raises `ValueError`** on an unknown kind; the
>    ledger reader (Task 7) catches it. `to_json`/`from_json` round-trip.
> 7. **An existing empty destination is accepted** (removed first): `git clone`
>    clones into an existing empty directory, so the local copy must behave the
>    same. A destination that exists with content, or a symlink, is refused and
>    left untouched.

- [x] **Step 4: Run** `uv run pytest tests/test_plugin_fetchers_git.py tests/test_plugin_installer.py tests/test_plugin_marketplace.py -q -p no:cacheprovider`. Expected: PASS. `uv run mypy .`: Success.

> Run 2026-10-20 (worker): 80 passed (the three files named in the step);
> `tests/test_plugin_fetchers_git.py` alone is 39 passed. `uv run mypy .`:
> Success (687 source files). The whole suite is 5592 passed, 3 skipped, 0 failed
> (the three skips are the pre-existing ones: the DeBERTa ONNX export is not
> cached, `reportlab` is missing, a Windows-only path form).

- [x] **Step 5: Commit** `feat(plugins): fetchers module with sha pinning, git-subdir, non-interactive git, SSH probe` (trailer).

---

### Task 4: Guarded downloads, archive sources, safe extraction, `url` marketplace JSON (K1, D60)

**Files:**
- Modify: `packages/ziro-core/src/ziro/plugins/fetchers.py`
- Test: `tests/test_plugin_fetchers_archive.py`

**Interfaces:**
- Produces:
  - Constants: `ARCHIVE_MAX_BYTES = 256 * 1024 * 1024`, `ARCHIVE_TIMEOUT_S = 120.0`, `MARKET_JSON_MAX_BYTES = 5 * 1024 * 1024`, `MARKET_JSON_TIMEOUT_S = 10.0`, `MAX_REDIRECTS = 5`, `MAX_ENTRIES = 100_000`, `MAX_FILE_BYTES = 512 * 1024 * 1024`, `MAX_TOTAL_BYTES = 1024 * 1024 * 1024`, `MAX_RATIO = 50`.
  - `_HTTP_TRANSPORT: httpx.BaseTransport | None = None` (test hook; `None` uses the default transport).
  - `vet_download_url(url: str) -> tuple[str | None, str | None]`: `(refusal reason, vetted ip)`.
  - `download(url: str, *, headers: Mapping[str, str] | None = None, max_bytes: int, timeout: float) -> bytes`.
  - `safe_extract(archive: Path, dest: Path, *, strip_top: bool = True) -> None` (zip by `zipfile.is_zipfile`, else `tarfile.open(mode="r:*")`; `strip_top=False` keeps a single top-level directory as is). This is the one shared extractor: PR 6 (`.mcpb`/`.dxt` bundles) and PR 7 (`--plugin-dir` zips) call it with `strip_top=False` and catch `FetchError`; neither copies the caps.
  - `download` is likewise the one shared https downloader: PR 6 fetches URL bundles with `download(url, max_bytes=ARCHIVE_MAX_BYTES, timeout=ARCHIVE_TIMEOUT_S)`.
  - `fetch` handles `archive`: `data = download(spec.url, headers=dict(spec.headers) | helper_headers, max_bytes=ARCHIVE_MAX_BYTES, timeout=ARCHIVE_TIMEOUT_S)`; `spec.sha256` mismatch raises `FetchError("archive sha256 mismatch")`; writes to a temp file, `safe_extract` into `dest`; returns `hashlib.sha256(data).hexdigest()`. (Helper headers: Task 5.)
  - `fetch_marketplace_json(url: str, dest_dir: Path) -> None`: downloads with the market caps, requires a JSON object, writes `dest_dir/.claude-plugin/marketplace.json`.

- [x] **Step 1: Write the failing tests**

```python
import hashlib
import io
import socket
import zipfile

import httpx
import pytest

from tests.plugin_fx import plugin_env  # noqa: F401


def _zip(entries: dict[str, bytes], *, symlink: str | None = None) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for n, b in entries.items():
            z.writestr(n, b)
        if symlink:
            info = zipfile.ZipInfo(symlink); info.external_attr = (0o120777 << 16)
            z.writestr(info, "/etc/passwd")
    return buf.getvalue()


@pytest.fixture
def public_dns(monkeypatch):
    from ziro.plugins import fetchers
    table = {"good.example": "93.184.216.34", "loop.example": "127.0.0.1", "meta.example": "169.254.169.254",
             "corp.example": "10.0.0.5", "v6meta.example": "fd00:ec2::254"}
    def fake_gai(host, port, *a, **k):
        fam = socket.AF_INET6 if ":" in table[host] else socket.AF_INET
        return [(fam, socket.SOCK_STREAM, 6, "", (table[host], port or 443))]
    monkeypatch.setattr(fetchers.socket, "getaddrinfo", fake_gai)


@pytest.mark.parametrize("url,ok", [
    ("https://good.example/a.zip", True), ("https://corp.example/a.zip", True),
    ("http://good.example/a.zip", False), ("https://loop.example/a.zip", False),
    ("https://meta.example/a.zip", False), ("https://v6meta.example/a.zip", False),
    ("https://metadata.google.internal/x", False)])
def test_vet_download_url(public_dns, url, ok):
    from ziro.plugins.fetchers import vet_download_url
    reason, _ = vet_download_url(url)
    assert (reason is None) is ok


def _client(monkeypatch, handler):
    from ziro.plugins import fetchers
    monkeypatch.setattr(fetchers, "_HTTP_TRANSPORT", httpx.MockTransport(handler))


def test_download_follows_https_redirects_and_sends_headers(public_dns, monkeypatch):
    from ziro.plugins.fetchers import download
    seen = []
    def handler(req):
        seen.append((req.headers.get("host"), req.headers.get("x-tok")))
        if req.url.path == "/a":
            return httpx.Response(302, headers={"location": "https://good.example/b"})
        return httpx.Response(200, content=b"payload")
    _client(monkeypatch, handler)
    assert download("https://good.example/a", headers={"X-Tok": "t"}, max_bytes=100, timeout=5) == b"payload"
    assert seen == [("good.example", "t"), ("good.example", "t")]


@pytest.mark.parametrize("location,match", [("http://good.example/b", "https"), ("https://loop.example/b", "address")])
def test_download_refuses_bad_redirect(public_dns, monkeypatch, location, match):
    from ziro.plugins.fetchers import FetchError, download
    _client(monkeypatch, lambda req: httpx.Response(302, headers={"location": location}))
    with pytest.raises(FetchError, match=match):
        download("https://good.example/a", max_bytes=100, timeout=5)


def test_download_redirect_limit_and_size_cap(public_dns, monkeypatch):
    from ziro.plugins.fetchers import FetchError, download
    n = {"i": 0}
    def loop(req):
        n["i"] += 1
        return httpx.Response(302, headers={"location": f"https://good.example/{n['i']}"})
    _client(monkeypatch, loop)
    with pytest.raises(FetchError, match="too many redirects"):
        download("https://good.example/0", max_bytes=100, timeout=5)
    assert n["i"] == 6
    _client(monkeypatch, lambda req: httpx.Response(200, content=b"x" * 101))
    with pytest.raises(FetchError, match="too large"):
        download("https://good.example/big", max_bytes=100, timeout=5)


def test_safe_extract_strips_single_top_dir(tmp_path):
    from ziro.plugins.fetchers import safe_extract
    a = tmp_path / "a.zip"; a.write_bytes(_zip({"repo-abc/.claude-plugin/plugin.json": b"{}", "repo-abc/README.md": b"r"}))
    safe_extract(a, tmp_path / "out")
    assert (tmp_path / "out" / ".claude-plugin" / "plugin.json").is_file()
    safe_extract(a, tmp_path / "kept", strip_top=False)
    assert (tmp_path / "kept" / "repo-abc" / ".claude-plugin" / "plugin.json").is_file()


@pytest.mark.parametrize("entries,symlink", [({"../evil": b"x"}, None), ({"/abs": b"x"}, None),
                                             ({"ok.txt": b"x"}, "link")])
def test_safe_extract_refuses_escapes_and_links(tmp_path, entries, symlink):
    from ziro.plugins.fetchers import FetchError, safe_extract
    a = tmp_path / "a.zip"; a.write_bytes(_zip(entries, symlink=symlink))
    with pytest.raises(FetchError):
        safe_extract(a, tmp_path / "out")
    assert not (tmp_path / "evil").exists()


def test_safe_extract_caps(tmp_path, monkeypatch):
    from ziro.plugins import fetchers
    a = tmp_path / "a.zip"; a.write_bytes(_zip({"a": b"1", "b": b"2", "c": b"3"}))
    monkeypatch.setattr(fetchers, "MAX_ENTRIES", 2)
    with pytest.raises(fetchers.FetchError, match="entries"):
        fetchers.safe_extract(a, tmp_path / "o1")
    monkeypatch.setattr(fetchers, "MAX_ENTRIES", 100)
    bomb = tmp_path / "b.zip"; bomb.write_bytes(_zip({"z": b"0" * 200_000}))
    with pytest.raises(fetchers.FetchError, match="ratio"):
        fetchers.safe_extract(bomb, tmp_path / "o2")


def test_archive_source_sha256_pin(tmp_path, monkeypatch):
    from ziro.plugins import fetchers
    data = _zip({"p/.claude-plugin/plugin.json": b'{"name": "p"}'})
    calls = []
    monkeypatch.setattr(fetchers, "download", lambda url, **kw: (calls.append(kw), data)[1])
    good = hashlib.sha256(data).hexdigest()
    spec = fetchers.SourceSpec("archive", url="https://good.example/p.zip", sha256=good, headers=(("X-Tok", "t"),))
    assert fetchers.fetch(spec, tmp_path / "ok") == good
    assert calls[0]["headers"] == {"X-Tok": "t"} and calls[0]["max_bytes"] == fetchers.ARCHIVE_MAX_BYTES
    assert calls[0]["timeout"] == fetchers.ARCHIVE_TIMEOUT_S
    with pytest.raises(fetchers.FetchError, match="sha256 mismatch"):
        fetchers.fetch(fetchers.SourceSpec("archive", url="https://good.example/p.zip", sha256="0" * 64), tmp_path / "bad")
    assert not (tmp_path / "bad").exists()


def test_url_marketplace_json_caps(tmp_path, monkeypatch):
    from ziro.plugins import fetchers
    seen = {}
    monkeypatch.setattr(fetchers, "download", lambda url, **kw: (seen.update(kw), b'{"name": "m", "plugins": []}')[1])
    fetchers.fetch_marketplace_json("https://good.example/marketplace.json", tmp_path / "m")
    assert (tmp_path / "m" / ".claude-plugin" / "marketplace.json").is_file()
    assert (seen["max_bytes"], seen["timeout"]) == (5 * 1024 * 1024, 10.0)
```

- [x] **Step 2: Run** `uv run pytest tests/test_plugin_fetchers_archive.py -q -p no:cacheprovider`. Expected: FAIL, `ImportError: cannot import name 'vet_download_url'`.

> Run 2026-10-20 (worker): 22 failed, 27 errors. The failures were exactly the stated ones:
> the module has no `vet_download_url`, no `socket`, no `download` and no `safe_extract`
> (`AttributeError: module 'ziro.plugins.fetchers' has no attribute 'socket'` in the fake
> resolver fixture, `ImportError` for the new names). The test file is the plan's one plus
> the guard tests (every guard has a negative test): the private and the CGNAT ranges, the
> IPv4-mapped loopback, the metadata host names, a non-https scheme, a url with no host, a
> resolver that fails, the vetted address, the pin (the request goes to the checked IP
> while the name is presented), the entry headers on a cross-host redirect, a refused host,
> a non-2xx, the timeout, a transport error, a token never reaching a message, tar links,
> hard links and device files, escaping tar names, the file and total caps, a partial tree,
> a sanitized member name, a `.` member, a corrupt archive, a malformed sha256 pin, a
> failed download and a marketplace.json that is not a JSON object.

- [x] **Step 3: Implement.**
  - `vet_download_url`: parse; scheme must be `https` (reason `only https downloads are allowed`); host name in `{"metadata.google.internal", "metadata"}` refused; `socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)`; unwrap `ipv4_mapped`; refuse when `ip.is_loopback or ip.is_link_local or ip.is_unspecified or ip.is_multicast or ip == ipaddress.ip_address("fd00:ec2::254")` with reason `host '<h>' resolves to a refused address (<addr>)`; return `(None, first_addr)`.
  - `download`: loop at most `MAX_REDIRECTS + 1` requests; each hop calls `vet_download_url` (raise `FetchError(reason)`); build the pinned URL as `webfetch/tool.py::_pinned_get` does (IP literal authority, `Host` header with the original host, `extensions={"sni_hostname": host}`), merged with the caller's headers; `httpx.Client(transport=_HTTP_TRANSPORT, timeout=timeout, follow_redirects=False)`; `client.stream("GET", ...)`; on 301/302/303/307/308 take `urljoin(current, location)` and continue; on the sixth redirect raise `FetchError("too many redirects")`; non-2xx raises `FetchError(f"download failed: HTTP {status}")`; accumulate `iter_bytes()` and raise `FetchError("download too large")` past `max_bytes`. Copy the pin logic rather than import webfetch (its module imports langchain at top). Mark it `# ponytail: copy of webfetch _pinned_get with custom headers; share a helper if a third caller appears`.
  - `safe_extract`: collect members first. Zip: name, `info.file_size`, `info.is_dir()`, link = `stat.S_ISLNK(info.external_attr >> 16)`. Tar: refuse `issym() or islnk() or isdev() or isfifo()`. For each: count > `MAX_ENTRIES` raises `FetchError("archive has too many entries")`; name with trailing `/` stripped must pass `check_rel_path` (`FetchError("archive entry escapes the plugin directory: <n>")`); size > `MAX_FILE_BYTES` raises `... file too large`; total > `MAX_TOTAL_BYTES` raises `... too large`; `total / max(archive.stat().st_size, 1) > MAX_RATIO` raises `FetchError("archive compression ratio too high")`. Extract each member by streaming into `dest / name` (never `extractall`). Then, when `strip_top` is true and `dest` holds exactly one entry and it is a dir, move its children up and remove it.
  - `fetch_marketplace_json`: `json.loads` must give a dict (`FetchError("marketplace.json is not a JSON object")`).

> Run 2026-10-20 (worker): implemented in `packages/ziro-core/src/ziro/plugins/fetchers.py`
> with the adaptations below (each one is a decision the plan left open or a place where
> the plan contradicted the code):
>
> 1. **One shared SSRF classifier, not a copy.** The plan says to copy the pin logic
>    "rather than import webfetch (its module imports langchain at top)". Copying the
>    *classifier* too would give the two callers two rules that can drift. The
>    classifier now lives in a new import-light module `ziro/webfetch/ssrf.py`
>    (`classify_address`, the `webfetch/tool.py::_classify` body verbatim, the IPv6
>    unwrapping of PR 3 included); `webfetch/tool.py` imports it under its old name
>    (`from ziro.webfetch.ssrf import classify_address as _classify`, so
>    `tests/test_webfetch.py` keeps working unchanged) and `plugins/fetchers.py` imports
>    the same function. `ziro/plugins/*` stays import-light (the new module is stdlib
>    only) and no langchain import is added. The pin itself (`_pin`) is still a copy of
>    webfetch's, because webfetch's version is bound to its own config.
> 2. **A private address is refused too (stricter than decision 10).** Decision 10
>    allowed private ranges ("corporate mirrors") and the plan's test expected
>    `corp.example` (10.0.0.5) to be allowed; D60 only names loopback, link-local and
>    metadata. The shared classifier refuses every non-public address (private,
>    loopback, link-local, reserved, multicast, unspecified and the shared
>    `100.64.0.0/10` range), which is the rule `web_fetch` already applies to the same
>    kind of url. The plan's expectation is flipped to `False` and the task's own
>    security list ("never loopback, link-local, private or cloud-metadata hosts")
>    is what the code implements. This only ever refuses more, never less: the D60
>    minimum is still met. A corporate mirror that needs a private address is the one
>    case that changes (it must be served from a public host or a local path source).
> 3. **The entry headers go to the entry's own host only.** A redirect to another host
>    drops the caller's headers (`Authorization` included); the Host header and the TLS
>    SNI still carry the hop's own name. The plan's test only redirects to the same
>    host, so this needed its own negative test.
> 4. **The download has a total deadline.** `httpx`'s timeout is a per-read timeout, so
>    a slow drip could answer forever. The downloader also measures the wall clock and
>    refuses with `download timed out` past `timeout` (the archive: 120 s, the
>    marketplace.json: 10 s).
> 5. **The archive is unpacked into a fresh staging directory.** `fetch` writes the
>    downloaded bytes to a temp file, unpacks them into a fresh temp tree and only
>    moves that tree into the destination when it is complete, so a failed extraction
>    never leaves a half plugin behind. `safe_extract` also removes the destination it
>    created when it fails.
> 6. **The member name and the member lookup are two names.** The name the archive
>    stores (`./x`) and the safe path it is written to (`x`) differ, so the member
>    keeps both: the lookup uses the stored name, the write uses the safe one.
> 7. **The entry count is checked while the members are collected** (an archive with
>    a million entries is refused before a million names are walked) and the written
>    bytes are bounded while they stream (a member that lies about its size is caught).
> 8. **Only `FetchError` leaves `safe_extract` and `download`** (a corrupt archive, a
>    transport error, an unreadable path): every other exception is converted, so the
>    shared extractor (PR 6, PR 7) can catch one error type. No message carries a url,
>    a header value or a token.
> 9. **The `url` marketplace json keeps the bytes it downloaded** (they are the file),
>    after checking that they parse as a JSON object.

- [x] **Step 4: Run** `uv run pytest tests/test_plugin_fetchers_archive.py tests/test_plugin_fetchers_git.py -q -p no:cacheprovider`. Expected: PASS. `uv run mypy .`: Success.

> Run 2026-10-20 (worker): 54 passed (the archive file) and 93 passed with the git file.
> With the neighbouring files (`test_plugin_installer.py`, `test_plugin_marketplace.py`,
> `test_webfetch.py`): 150 passed. `uv run mypy .`: Success (689 source files). The whole
> suite is 5647 passed, 3 skipped, 0 failed (the three skips are the pre-existing ones:
> the DeBERTa ONNX export is not cached, `reportlab` is missing, a Windows-only path
> form). `pytest tests -k "plugin or marketplace or webfetch"`: 1290 passed.

- [x] **Step 5: Commit** `feat(plugins): https-only guarded downloads, archive sources and safe extraction` (trailer).


---

### Task 5: `npm` and `command` sources, entry `headersHelper`, ask-first (K1, D18, D60)

**Files:**
- Modify: `packages/ziro-core/src/ziro/plugins/fetchers.py`
- Test: `tests/test_plugin_fetchers_npm_command.py`

**Interfaces:**
- Produces:
  - `COMMAND_REFUSED = "commands from plugin sources need an interactive yes and are refused in non-interactive runs and under ZIRO_STRICT_SECURITY"`.
  - `COMMAND_NOT_ALLOWED = "commands from plugin sources are refused in this context"`: the message of a context where no command may run at all (`allow_commands=False`: the auto-update and the dependency installs, D60). It is a different message on purpose: the installer maps `COMMAND_REFUSED` to `needs_approval` (a human can still say yes) and every other fetch error to `error`.
  - `approval_text(spec: SourceSpec) -> str | None`: the command text (string, or `shlex.join` of argv) for `command`; `spec.headers_helper` for an archive with a helper; else `None`.
  - `approval_display(spec: SourceSpec) -> str`: the approval text as a console may show it (`printable_ascii`, no control characters, no truncation). A marketplace entry writes that text, so it must never be able to repaint or forge the approval prompt. The text that RUNS is the exact text of `approval_text`.
  - `MAX_COMMAND_CHARS = 2000`: a longer command text is refused (`FetchError("the command is too long to show")`), because the user has to see the whole command to say yes to it.
  - In `fetch`: when `approval_text(spec)` is not `None`: strict (`trust.strict_security()`) or `approve is None` raises `FetchError(COMMAND_REFUSED)`; `approve(text)` False raises `FetchError("command not approved")`; `allow_commands=False` raises `FetchError(COMMAND_NOT_ALLOWED)`. The check runs before any network or process start.
  - `fetch(spec, dest, *, approve=None, market_dir=None, allow_commands=True)`: `allow_commands` is the caller's switch for the paths where no command may run (the auto-update, the dependency installs).
  - `npm`: `exe = shutil.which("npm")` else `FetchError("npm not found on PATH")`; the package spec is validated (a plain package name and an optional version: never an option, never a `file:`/`git+`/url spec); the registry must be https; `[exe, "pack", f"{package}@{version}" if version else package, "--ignore-scripts", "--pack-destination", tmp] + (["--registry", registry] if registry else [])`, 300 s, captured; the tarball is the newest `*.tgz` in `tmp`; `safe_extract` into `dest`; returns `""`.
  - `command`: `dest.mkdir()`; the argv runs `subprocess` (never a shell: a list is used as it is, a string is tokenized with `shlex.split`) with `cwd=dest`, the allowlisted environment, its own process group, a 600 s timeout that kills the whole group and a capped output; non-zero exit raises `FetchError(f"command failed with exit code {rc}")`; a timeout raises `FetchError("command timed out after 600 s")`; empty `dest` afterwards raises `FetchError("command produced no files")`; single top dir stripped (reuse the helper from `safe_extract`); returns `""`.
  - `_run_headers_helper(cmd: str, cwd: Path | None) -> dict[str, str]`: the argv (the command is tokenized, never run through a shell), 10 s, captured; exit 0 and stdout one JSON object of string values, else `FetchError("headersHelper failed")`. Merged over `spec.headers` for archive downloads. `market_dir` (from `fetch(..., market_dir=)`) is its cwd.
  - `ziro/hooks/cc.py::allowed_env()`: the hooks env allowlist (PR 3), now public and reused by the plugin fetchers, so a plugin-run process inherits the OS basics, the locale and the proxy/CA variables only (no provider key, no token, no `ZIRO_*` setting).

- [x] **Step 1: Write the failing tests**

```python
import json
import sys
import tarfile

import pytest

from tests.plugin_fx import fake_bin, plugin_env, plugin_tree  # noqa: F401

_NPM = r'''
import json, os, sys, tarfile, pathlib
pathlib.Path(os.environ["NPM_ARGV"]).write_text(json.dumps(sys.argv[1:]))
dest = pathlib.Path(sys.argv[sys.argv.index("--pack-destination") + 1])
out = dest / "acme-p-1.0.0.tgz"
with tarfile.open(out, "w:gz") as t:
    t.add(os.environ["NPM_SRC"], arcname="package")
print(out.name)
'''


def test_npm_pack_source(plugin_env, monkeypatch):
    from ziro.plugins.fetchers import SourceSpec, fetch
    src = plugin_tree(plugin_env / "npmsrc", "p")
    monkeypatch.setenv("PATH", str(fake_bin(plugin_env / "bin", "npm", _NPM)))
    monkeypatch.setenv("NPM_SRC", str(src)); monkeypatch.setenv("NPM_ARGV", str(plugin_env / "argv.json"))
    spec = SourceSpec("npm", package="@acme/p", version="^1.0.0", registry="https://npm.example")
    assert fetch(spec, plugin_env / "d") == ""
    assert (plugin_env / "d" / ".claude-plugin" / "plugin.json").is_file()
    argv = json.loads((plugin_env / "argv.json").read_text())
    assert argv[:2] == ["pack", "@acme/p@^1.0.0"] and argv[-2:] == ["--registry", "https://npm.example"]


def test_npm_missing(plugin_env, monkeypatch):
    from ziro.plugins.fetchers import FetchError, SourceSpec, fetch
    (plugin_env / "empty").mkdir(); monkeypatch.setenv("PATH", str(plugin_env / "empty"))
    with pytest.raises(FetchError, match="npm not found on PATH"):
        fetch(SourceSpec("npm", package="p"), plugin_env / "d")


def _make_plugin_cmd(out_name: str) -> tuple[str, ...]:
    code = ("import json,pathlib;p=pathlib.Path('" + out_name + "');(p/'.claude-plugin').mkdir(parents=True);"
            "(p/'.claude-plugin'/'plugin.json').write_text(json.dumps({'name':'c'}))")
    return (sys.executable, "-c", code)


def test_command_source_requires_exact_yes(plugin_env):
    from ziro.plugins.fetchers import COMMAND_REFUSED, FetchError, SourceSpec, approval_text, fetch
    spec = SourceSpec("command", command=_make_plugin_cmd("plug"))
    text = approval_text(spec)
    assert text is not None and "plugin.json" in text
    with pytest.raises(FetchError, match="refused"):
        fetch(spec, plugin_env / "d0", approve=None)
    with pytest.raises(FetchError, match="not approved"):
        fetch(spec, plugin_env / "d1", approve=lambda t: False)
    seen = []
    fetch(spec, plugin_env / "d2", approve=lambda t: (seen.append(t), True)[1])
    assert seen == [text] and (plugin_env / "d2" / ".claude-plugin" / "plugin.json").is_file()
    assert COMMAND_REFUSED.startswith("commands from plugin sources")


def test_command_source_refused_under_strict(plugin_env, monkeypatch):
    from ziro.plugins.fetchers import FetchError, SourceSpec, fetch
    monkeypatch.setenv("ZIRO_STRICT_SECURITY", "1")
    with pytest.raises(FetchError, match="refused"):
        fetch(SourceSpec("command", command=_make_plugin_cmd("plug")), plugin_env / "d", approve=lambda t: True)
    assert not (plugin_env / "d").exists()


def test_headers_helper_is_ask_first_and_merges(plugin_env, monkeypatch):
    from ziro.plugins import fetchers
    script = plugin_env / "helper.py"
    script.write_text('import json; print(json.dumps({"Authorization": "Bearer x"}))', encoding="utf-8")
    helper = f'"{sys.executable}" "{script}"'
    got = {}
    import io, zipfile
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("p/.claude-plugin/plugin.json", "{}")
    monkeypatch.setattr(fetchers, "download", lambda url, **kw: (got.update(kw), buf.getvalue())[1])
    spec = fetchers.SourceSpec("archive", url="https://good.example/a.zip", headers=(("X-A", "1"),), headers_helper=helper)
    assert fetchers.approval_text(spec) == helper
    with pytest.raises(fetchers.FetchError, match="refused"):
        fetchers.fetch(spec, plugin_env / "d0")
    fetchers.fetch(spec, plugin_env / "d1", approve=lambda t: t == helper)
    assert got["headers"] == {"X-A": "1", "Authorization": "Bearer x"}


def test_headers_helper_bad_output_fails_closed(plugin_env, monkeypatch):
    from ziro.plugins import fetchers
    script = plugin_env / "bad.py"; script.write_text('print("not json")', encoding="utf-8")
    monkeypatch.setattr(fetchers, "download", lambda url, **kw: pytest.fail("must not download"))
    spec = fetchers.SourceSpec("archive", url="https://good.example/a.zip", headers_helper=f'"{sys.executable}" "{script}"')
    with pytest.raises(fetchers.FetchError, match="headersHelper failed"):
        fetchers.fetch(spec, plugin_env / "d", approve=lambda t: True)
```

- [x] **Step 2: Run** `uv run pytest tests/test_plugin_fetchers_npm_command.py -q -p no:cacheprovider`. Expected: FAIL, `ImportError: cannot import name 'COMMAND_REFUSED'`.

> Run 2026-10-20 (worker): 35 failed, 0 passed. The failures were exactly the stated ones:
> the module has no `COMMAND_REFUSED` and no `approval_text` for a helper, and the
> `npm` and `command` kinds are refused as an unsupported source kind. The test file is
> the plan's one plus the guard tests (every guard has a negative test): the npm package
> name (an option, a `file:`/`git+`/url spec, a scope without a name, a space), the npm
> version, a registry that is not https, a failing pack, a pack without a tarball, the
> missing `--ignore-scripts`, the `allow_commands` switch, the strict refusal, a string
> command that is tokenized, a command that never reaches a shell, the staging dir, a
> failure that leaks its output, a command that writes nothing, the environment
> allowlist, the timeout that kills the process group, a command that cannot start, a
> command that is too long to show, the approval rendering, a failing helper, a helper
> that is not a JSON object of strings and a helper in a context where no command may
> run.

- [x] **Step 3: Implement** the interfaces above. `trust` is imported lazily inside `fetch` (`from ziro.core.trust import _strict_security`). The approval check runs before any network or process start.

> Run 2026-10-20 (worker): implemented in `packages/ziro-core/src/ziro/plugins/fetchers.py`
> with the adaptations below (each one is a decision the plan left open or a place where
> the plan contradicted the code):
>
> 1. **No shell, anywhere.** The plan ran a string command and the headers helper with
>    `shell=True`. Both are tokenized (`shlex.split`) and run from an argv list instead: a
>    shell would give a marketplace entry a way to run more than the text the user
>    approved (pipes, redirections, `$(...)`). A string command still works (the entry
>    declares `"make plugin"`), it just runs `make plugin` and not a shell pipeline.
> 2. **The command runs in its own process group.** The plan used `subprocess.run(...,
>    timeout=600)`, which kills the direct child and orphans its children. The runner
>    (`fetchers._run_bounded`) starts the process in a new session (`start_new_session` /
>    `CREATE_NEW_PROCESS_GROUP`), drains the stdout into a capped sink (256 KiB, the rest
>    is dropped), closes the stdin, drops the stderr and kills the whole group on a
>    timeout. A test starts a grandchild that would write a file three seconds later and
>    pins that the file never appears.
> 3. **The environment is the hooks allowlist (PR 3).** `ziro/hooks/cc.py` gained a public
>    `allowed_env()` (the allowlist of PR 3, `hook_env` now calls it) and the fetchers
>    use it: a plugin-run process inherits the OS basics, the locale and the proxy/CA
>    variables only. No provider key, no token, no `ZIRO_*` setting.
> 4. **The npm pack runs with `--ignore-scripts`.** The plan's argv had no
>    `--ignore-scripts`; a lifecycle script (`prepack`, `prepare`) is code, and no code of
>    the package may run before the user consented to the plugin. The flag sits between
>    the package spec and `--pack-destination`, so the plan's own assertions (`argv[:2]`
>    and `argv[-2:]`) still hold.
> 5. **The npm package spec is validated.** The plan passed the package through. It is
>    now a plain package name (an optional scope and a name: never a dash, so never an
>    option, and never a colon, so never a `file:`, `git+` or url spec) plus an optional
>    version (no space, so it cannot smuggle a second argument). The registry must be an
>    https url. The pack runs in a fresh temp dir and the tarball is unpacked into a
>    fresh staging tree, so a failed pack leaves nothing behind.
> 6. **The approval text is bounded and renderable.** `MAX_COMMAND_CHARS` (2000) refuses a
>    command too long to show (the user has to see the whole command to say yes to it) and
>    `approval_display()` returns the `printable_ascii` rendering of the text, so a
>    marketplace entry cannot repaint or forge the approval prompt. The text that runs is
>    the exact text of `approval_text`.
> 7. **Two refusal messages.** `COMMAND_REFUSED` (the plan's exact string) is the refusal
>    a human can still say yes to; `COMMAND_NOT_ALLOWED` is the context that forbids the
>    command (the new `allow_commands=False` switch, which the auto-update and the
>    dependency installs use, D60). They are different messages on purpose: the installer
>    maps `COMMAND_REFUSED` to `needs_approval` and every other fetch error to `error`.
> 8. **The output never leaves the process.** The command's stdout is capped and dropped,
>    its stderr goes to the null device, and no message, log line, exception message or
>    exception context carries any of it. The helper's stdout (the secret headers) is
>    parsed, never logged and never in a message; a helper that fails, that times out or
>    that does not print one JSON object of string values fails closed with
>    `headersHelper failed` and the download never starts.
> 9. **The headers helper runs before the download and only after the approval.** The
>    approval covers the helper text too (`approval_text` returns it for an archive with a
>    helper), so an archive with a helper is ask-first as a whole.

- [x] **Step 4: Run** `uv run pytest tests/test_plugin_fetchers_npm_command.py tests/test_plugin_fetchers_archive.py tests/test_plugin_fetchers_git.py -q -p no:cacheprovider`. Expected: PASS. `uv run mypy .`: Success.

> Run 2026-10-20 (worker): 38 passed (the task's own file), 128 passed with the two
> neighbouring fetcher files. `uv run mypy .`: Success (690 source files). The whole
> plugin/hook selection (`pytest tests -k "plugin or marketplace or hook"`) is 2157
> passed, 0 failed. The whole suite is 5683 passed, 3 skipped, 0 failed (the three skips
> are the pre-existing ones: the DeBERTa ONNX export is not cached, `reportlab` is missing,
> a Windows-only path form).

- [x] **Step 5: Commit** `feat(plugins): npm and ask-first command sources, entry headersHelper` (trailer).

---

### Task 6: Marketplace entries to listings, contained paths, url marketplaces, renames, safe refresh (K1, K4, D59, D60)

**Files:**
- Modify: `packages/ziro-core/src/ziro/plugins/marketplace.py` (`PluginListing`, `_resolve_entry_source` replaced by `_entry_spec`, `source_dict_for`, `add_marketplace`, `_ensure_fetched`, `_market_base`, `list_plugins`, new `resolve_listing`, `find_listing`, `resolve`)
- Test: `tests/test_plugin_marketplace_entries.py`

**Interfaces:**
- Produces:
  - `PluginListing` gains `spec: SourceSpec | None = None`, `entry: dict[str, object] = field(default_factory=dict)`, `notes: list[str] = field(default_factory=list)` (existing `source: str` = `spec.display()`, `ref` = `spec.ref` keep working).
  - `source_dict_for(source: str, ref: str | None) -> dict[str, object]` (decision 16); `add_marketplace` stores `{"source": source, "ref": ref, "spec": source_dict_for(source, ref)}`.
  - `_ensure_fetched(name, *, force=False)` by spec kind: `github` clones `github_clone_url(repo)`, `git` clones `url`, `directory` copies, `file` writes the json into `<cache>/.claude-plugin/marketplace.json`, `url` calls `fetchers.fetch_marketplace_json`; it always fetches into `<cache>.new` (removed first) and swaps (`rmtree(cache)`, `rename(new, cache)`) only on success; failure keeps `cache` and returns it when it exists, else `None`.
  - `_market_base(name) -> Path | None`: cache dir for `github`/`git`/`directory`; for `file`, the original root (`json.parent.parent` when `json.parent.name == ".claude-plugin"`, else `json.parent`); `None` for `url`.
  - `_entry_spec(entry, base, market_ref) -> tuple[SourceSpec | None, list[str]]`:
    - string `""`, `"."`, `"./"`, `"local"`: `SourceSpec("local", path=str(base))`.
    - other string: git-looking is `git` with `ref=market_ref`; else relative: strip a leading `./`, `check_rel_path`, `(base / rel).resolve()` must be inside `base.resolve()`, else `(None, [f'plugin "{name}" source escapes the marketplace directory'])`; `base is None` gives `(None, ["relative plugin sources need a git or local marketplace"])`.
    - dict by `source`: `local` (`path`, same containment), `github` (`repo` to `github_clone_url`, `ref`, `sha`), `url`/`git` (`url`, `ref`, `sha`), `git-subdir` (`url` or `repo`, `path`, `ref`, `sha`), `npm` (`package`, `version`, `registry`), `archive` (`url`, `sha256`), `command` (`command` string or list to tuple); `headers` (string map, source then entry) and `headersHelper` (source then entry) attach to every kind; unknown kind: `(None, [f'plugin "{name}" has an unsupported source'])`.
  - `list_plugins(name=None)` keeps skip-on-failure and returns listings with `spec`, `entry`, `notes`; entries whose spec is `None` are skipped (their notes logged with `logger.info`).
  - `find_listing(market: str, plugin: str) -> tuple[PluginListing | None, list[str]]`: follows `Marketplace.renames` (chain, cycle-guarded, at most 10 hops); a `None` target gives `(None, [removed notice])`; a followed rename adds one renamed notice (first to last name).
  - `resolve_listing(spec: str) -> PluginListing | None` (via `parse_install_spec` + `find_listing`). `resolve(spec)` returns `(listing.source, listing.ref)` for back-compat.

- [x] **Step 1: Write the failing tests**

```python
import json

import pytest

from tests.plugin_fx import marketplace_dir, plugin_env, plugin_tree  # noqa: F401


@pytest.fixture
def market(plugin_env):
    from ziro.plugins import marketplace
    d = marketplace_dir(plugin_env / "m", "acme", [
        {"name": "rel", "source": "./plugins/rel"},
        {"name": "esc", "source": "../outside"},
        {"name": "gh", "source": {"source": "github", "repo": "o/r", "ref": "v1", "sha": "a" * 40}},
        {"name": "url", "source": {"source": "url", "url": "https://git.example/x.git"}},
        {"name": "sub", "source": {"source": "git-subdir", "url": "https://git.example/mono.git", "path": "plugins/s"}},
        {"name": "npm", "source": {"source": "npm", "package": "@a/p", "version": "^1"}},
        {"name": "zip", "source": {"source": "archive", "url": "https://dl.example/p.zip", "sha256": "f" * 64},
         "headers": {"X-T": "1"}, "headersHelper": "get-token"},
        {"name": "cmd", "source": {"source": "command", "command": ["make", "plugin"]}},
        {"name": "weird", "source": {"source": "svn", "url": "x"}},
        {"name": "new", "source": "./plugins/rel"},
    ], renames={"old": "mid", "mid": "new", "gone": None})
    plugin_tree(d / "plugins", "rel")
    marketplace.add_marketplace("acme", str(d))
    return d


def test_entry_specs(market):
    from ziro.plugins import marketplace
    by = {l.name: l for l in marketplace.list_plugins("acme")}
    assert set(by) == {"rel", "gh", "url", "sub", "npm", "zip", "cmd", "new"}
    assert by["rel"].spec.kind == "local" and by["rel"].spec.path.endswith("rel")
    gh = by["gh"].spec
    assert (gh.kind, gh.url, gh.ref, gh.sha) == ("git", "https://github.com/o/r.git", "v1", "a" * 40)
    assert by["url"].spec.url == "https://git.example/x.git"
    assert (by["sub"].spec.kind, by["sub"].spec.path) == ("git-subdir", "plugins/s")
    assert (by["npm"].spec.package, by["npm"].spec.version) == ("@a/p", "^1")
    z = by["zip"].spec
    assert (z.sha256, z.headers, z.headers_helper) == ("f" * 64, (("X-T", "1"),), "get-token")
    assert by["cmd"].spec.command == ("make", "plugin")
    assert by["gh"].entry["name"] == "gh"


def test_escaping_relative_source_is_skipped(market):
    from ziro.plugins import marketplace
    spec, notes = marketplace._entry_spec({"name": "esc", "source": "../outside"}, market, None)
    assert spec is None and notes == ['plugin "esc" source escapes the marketplace directory']


def test_renames_chain_and_removal(market):
    from ziro.plugins import marketplace
    listing, notes = marketplace.find_listing("acme", "old")
    assert listing is not None and listing.name == "new"
    assert notes == ['Plugin "old" was renamed to "new" in marketplace "acme"']
    listing, notes = marketplace.find_listing("acme", "gone")
    assert listing is None and notes == ['Plugin "gone" was removed from marketplace "acme"']
    assert marketplace.resolve_listing("old@acme").name == "new"


def test_source_dict_for(plugin_env):
    from ziro.plugins.marketplace import source_dict_for
    assert source_dict_for("anthropics/claude-plugins-official", None) == {"source": "github", "repo": "anthropics/claude-plugins-official"}
    assert source_dict_for("https://x.example/m/marketplace.json", None) == {"source": "url", "url": "https://x.example/m/marketplace.json"}
    assert source_dict_for("https://git.example/m.git", "main") == {"source": "git", "url": "https://git.example/m.git", "ref": "main"}
    d = plugin_env / "dir"; d.mkdir()
    assert source_dict_for(str(d), None) == {"source": "directory", "path": d.resolve().as_posix()}


def test_url_marketplace_skips_relative_sources(plugin_env, monkeypatch):
    from ziro.plugins import fetchers, marketplace
    body = json.dumps({"name": "u", "plugins": [{"name": "a", "source": "./a"},
                                                 {"name": "b", "source": {"source": "url", "url": "https://git.example/b.git"}}]})
    monkeypatch.setattr(fetchers, "download", lambda url, **kw: body.encode())
    marketplace.add_marketplace("u", "https://cdn.example/marketplace.json")
    assert [l.name for l in marketplace.list_plugins("u")] == ["b"]


def test_failed_refresh_keeps_checkout(market, plugin_env):
    import shutil
    from ziro.plugins import marketplace
    assert marketplace.list_plugins("acme")
    shutil.rmtree(market)                       # origin gone: the refetch fails
    assert marketplace.refresh("acme") is None
    assert {l.name for l in marketplace.list_plugins("acme")} >= {"gh", "npm"}
```

- [x] **Step 2: Run** `uv run pytest tests/test_plugin_marketplace_entries.py -q -p no:cacheprovider`. Expected: FAIL, `AttributeError: 'PluginListing' object has no attribute 'spec'`.

> Run 2026-10-20 (worker): 21 failed, 2 passed. The failures were exactly the stated ones:
> `PluginListing` has no `spec`, the module has no `source_dict_for` (`ImportError`), no
> `find_listing` / `resolve_listing`, and the url marketplace never reached the guarded
> downloader (`KeyError: 'url'`).

- [x] **Step 3: Implement** the interfaces above. Note: the `rel` listing resolves inside the cache copy, which is what the installer fetches (today's behavior). `refresh(name)` returns `None` when the forced fetch failed even though the old cache is kept. Keep `register_preapproved` unchanged except that `add_marketplace` may now raise `MarketplaceRefused` (its `except Exception` already swallows it).

> Run 2026-10-20 (worker): implemented in `packages/ziro-core/src/ziro/plugins/marketplace.py`.
> The decisions the plan left open:
>
> 1. **The fetch goes through the fetchers, not the installer's `_fetch`.** `_ensure_fetched`
>    resolves the marketplace's CC source kind (`github` -> `github_clone_url`, `git`,
>    `directory` (a local copy), `file` (the json is copied into the cache), `url` ->
>    `fetchers.fetch_marketplace_json`, so a url marketplace only ever reaches the network
>    through the guarded downloader of Task 4). A fetch always goes into
>    `<cache>/.<name>.new` and is swapped in only on success, so a failed refresh keeps the
>    old checkout (D59). The staging dir carries a leading dot: a marketplace whose name
>    ends in `.new` can never be the staging dir of another one.
> 2. **`_ensure_fetched` keeps the old checkout, `parse_marketplace(force=True)` does not.**
>    `_ensure_fetched_status` returns `(path, fetched)`: a failed forced fetch leaves the
>    cache on disk but reports the failure, so `refresh(name)` is None while the next
>    `list_plugins` still reads the kept checkout (the plan asks for both).
> 3. **A local source must stay inside the marketplace dir.** A relative source passes
>    `check_rel_path` (after the `./` is stripped) and resolves inside the base; an
>    absolute one must resolve inside it too; a symlink that points out of the dir
>    resolves out of it and is refused. A marketplace without a dir (a `url`
>    marketplace) cannot resolve a local source at all: the note is
>    `relative plugin sources need a git or local marketplace` (decision 16).
> 4. **The entry name is validated as an install id (Task 2's `segment_error`).** The name
>    becomes the install id part, so an entry whose name is not one safe segment
>    (`../evil`, `a/b`, `..`, `data`, a name with a space) is skipped with the note
>    `plugin "<name>" is not a safe install name`. Such a plugin could never be installed
>    by an install id either, so the listing and the id agree.
> 5. **The entry `ref` wins over the marketplace's `ref`.** A dict source uses its own
>    `ref` (the marketplace's own ref belongs to the marketplace repo, not to the repo an
>    entry points at); the string form keeps the plan's `market_ref`.
> 6. **The headers follow decision 14** (the source object first, the entry top level as
>    the fallback): the source's own header wins, the entry's fills the gaps. A header
>    value never carries a control character (a CRLF would inject a header).
> 7. **`github_clone_url` runs in the entry resolution**, so a `github` entry's url is the
>    clone url (ssh when the probe passes, else https). The probe reaches the network, so
>    the plugin test isolation (`tests/conftest.py`) now sets `ZIRO_PLUGIN_PREFER_HTTPS=1`:
>    no plugin test touches the network any more.
> 8. **The `github`/`git`/`url` kinds accept a `repo` as a fallback for `url`**, which is
>    what the old resolver did (`{"source": "git", "repo": "o/r"}`).
>
> The plan's test file is used as it is, except that `spec` is read through a local
> variable with an `is not None` check (the field is `SourceSpec | None`, and mypy checks
> the test bodies of the annotated functions). The extra tests are the guard tests: the
> absolute source, the symlink that leaves the marketplace, the local source without a
> marketplace dir, the unknown source kind, the header merge and the CRLF, the rename
> cycle and the ten-hop bound, the removed plugin, the registry without a `spec`, the
> `file` marketplace, the staging-dir collision, the failed fetch that keeps the
> checkout, the entry name that is not an install id, and the "never raises" sweep.

- [x] **Step 4: Run** `uv run pytest tests/test_plugin_marketplace_entries.py tests/test_plugin_marketplace.py tests/test_plugin_install_ids.py tests/test_plugin_cli.py tests/test_plugin_config_seams.py -q -p no:cacheprovider`. Expected: PASS.

> Run 2026-10-20 (worker): 134 passed (the five files named in the step).
> `uv run mypy .`: Success (697 source files). The whole plugin/marketplace selection
> (`pytest tests -k "plugin or marketplace"`) is 1362 passed, 0 failed. The whole suite is
> 5747 passed, 3 skipped, 0 failed (the three skips are the pre-existing ones: the
> DeBERTa ONNX export is not cached, `reportlab` is missing, a Windows-only path form).

- [x] **Step 5: Commit** `feat(plugins): marketplace entries resolve every CC source kind with contained paths and renames` (trailer).

---

### Task 7: Installer: listings, versioned dirs, ledger ids, version pin, orphans, pending trust, retrust (K1, K2, K6, D15, D60)

**Files:**
- Modify: `packages/ziro-core/src/ziro/plugins/installer.py` (`InstallResult`, `StagedInstall`, `stage`, new `_stage_spec`, `stage_listing`, `stage_from_arg`, `install_from_arg`, `commit`, `update`, `remove`, new `cleanup_orphans`, `retrust`), `packages/ziro-core/src/ziro/plugins/discovery.py` (`discover_plugins`, new `_discover_ledger`, `_discover_native` skips ledger paths and orphans)
- Test: `tests/test_plugin_installer_versions.py`

**Interfaces:**
- Produces:
  - `InstallResult.status` adds `"unchanged"`, `"needs_approval"`, `"refused"`; new trailing fields `command: str | None = None`, `notes: list[str] = field(default_factory=list)`.
  - `StagedInstall` adds `version: str = ""`, `marketplace: str | None = None`, `entry_name: str | None = None`, `spec: dict[str, object] = field(default_factory=dict)`, `content_hash: str = ""`, `notes: list[str] = field(default_factory=list)`, `replaces: str | None = None` (the ledger id being updated).
  - `_stage_spec(spec: SourceSpec, *, scope, plugins_dir, approve_command, entry: dict | None, market: str | None, market_dir: Path | None, plugin_id: str | None, display_source: str, ref: str | None) -> StagedInstall | InstallResult`: fetch into `<pdir>/.staging` (a `FetchError` whose text is `COMMAND_REFUSED` maps to `refused` under strict and to `needs_approval` with `command=approval_text(spec)` when `approve_command is None`; other errors to `error`); write `entry` to `.staging/.ziro-entry.json` (`json.dumps(entry, indent=2, sort_keys=True)`) when given; `import_claude_code(staging, source=..., scope=scope, entry=entry)`; id = `plugin_id` or `f"{market}/{entry name}"` for marketplace installs or the importer's id; `version = compute_version(plugin.version, str(entry.get("version", "")), spec, hint)`; `content_hash = trust.plugin_content_hash(staging)`; `dest = pdir / ".versions" / slot / f"{_safe(version)}-{content_hash[:8]}"` with `_safe = re.sub(r"[^A-Za-z0-9._-]", "-", v)[:64]`; a ledger entry with the same `slot` under a different id gives `error` `plugin directory "<slot>" is already used by <id>`.
  - `stage(source, *, ref=None, scope="user", plugins_dir=None, approve_command=None)` (raw: git or local) and `stage_listing(listing, *, scope="user", plugins_dir=None, approve_command=None, plugin_id=None)`.
  - `stage_from_arg(arg: str, *, ref=None, scope="user", approve_command=None) -> StagedInstall | InstallResult`: `marketplace.resolve_listing(arg)` (notes from `find_listing` go to `StagedInstall.notes`) else `stage(arg, ref=ref, ...)`.
  - `install_from_arg(arg, *, ref=None, scope="user", consent, approve_command=None) -> InstallResult` = `stage_from_arg` then `commit`.
  - `commit(staged, decision, *, pending_trust: bool = False)`: moves staging to `dest` (when `dest` exists already it is the same content: drop staging); `trusted = decision == "install" and staged.manifest.has_dangerous`; when `pending_trust` is True and the previous ledger entry was trusted, neither record nor revoke trust and store `"pending_trust": True`; otherwise today's record/revoke and `"pending_trust": False`. Ledger entry: `{"source": display, "ref", "scope", "path": str(dest), "trusted", "version", "marketplace", "entry_name", "spec": spec.to_json(), "content_hash", "pending_trust", "installed_at": <iso utc>}`. When the previous entry's `path` differs and exists, write `Path(prev_path + ".orphaned_at")` with the current ISO UTC time.
  - `update(plugin_id, *, consent, approve_command=None) -> InstallResult`: normalize the id; marketplace entries re-resolve with `marketplace.find_listing(entry["marketplace"], entry["entry_name"])` (rename re-points `entry_name`; removed returns `error` with the removed notice) and `stage_listing(..., plugin_id=plugin_id)`; legacy entries `stage(source, ref=...)`; then if `staged.version == entry.get("version")` and (version is not `unknown` or `staged.content_hash == entry.get("content_hash")`): discard staging, return `InstallResult("unchanged", plugin_id, entry["path"], "already at <version>", None)` (no trust change); else revoke trust (today's re-consent rule) and `commit(staged, consent(staged.manifest))`.
  - `remove` also removes the version dir's orphan marker; `cleanup_orphans(now: datetime | None = None, *, max_age_days: int = 14) -> list[Path]` scans every `*.orphaned_at` under each `discovery._native_plugin_roots()` root (depth: `<root>/*.orphaned_at` and `<root>/.versions/*/*.orphaned_at`), removes the dir and marker when older than `max_age_days`, returns removed dirs.
  - `retrust(plugin_id, *, consent) -> InstallResult`: imports the installed tree, builds the manifest, calls `consent`; `install` records trust at the current hash and clears `pending_trust`; `safe_only` keeps it untrusted; `cancel` changes nothing.
  - Discovery: `_discover_ledger(native_roots) -> list[Plugin]` imports each ledger entry whose `path` exists, has no `.orphaned_at` marker, and lies inside one of `native_roots`; sets `plugin.id` from the ledger key and `plugin.source = PluginSource(kind="marketplace" if marketplace else ("git" if looks_git(source) else "local"), locator=path, ref=ref)`; passes `entry=json(.ziro-entry.json)` when present. `discover_plugins` calls it before the native scan; `_discover_native` skips dirs whose resolved path is a ledger path and dirs with a sibling marker.

- [x] **Step 1: Write the failing tests**

> Run 2026-10-20 (worker): the plan's eight tests are used as they are. The extra
> tests are the guard tests the worker brief asks for: the pending trust never
> grants trust, a `safe_only` retrust keeps the plugin untrusted and a `cancel`
> changes nothing, a command source needs an approval (and is refused under
> `ZIRO_STRICT_SECURITY`), a plugin-controlled version never becomes a path
> segment, the orphan cleanup removes only a marked and old dir, it never
> touches a dir outside the plugins root, a ledger path outside the plugins
> root is not discovered, a ledger write failure is an error (and keeps the
> ledger), the install of a plugin the marketplace does not offer is an error,
> the ledger records the spec and the pending flag, the cleanup honours the
> given clock and age, and a retrust of a missing tree is an error.

```python
import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from tests.plugin_fx import bare_repo, commit_all, marketplace_dir, plugin_env, plugin_tree, push  # noqa: F401


def _consent(m):
    return "install"


@pytest.fixture
def acme(plugin_env):
    from ziro.plugins import marketplace
    d = marketplace_dir(plugin_env / "m", "acme", [{"name": "tools", "source": "./plugins/tools", "category": "dev"}])
    plugin_tree(d / "plugins", "tools", version="1.0.0", dangerous=True)
    marketplace.add_marketplace("acme", str(d))
    return d


def test_marketplace_install_ledger_and_entry_file(acme):
    from ziro.plugins import discovery, installer
    res = installer.install_from_arg("tools@acme", consent=_consent)
    assert (res.status, res.plugin_id) == ("installed", "acme/tools")
    e = installer.list_installed()["acme/tools"]
    assert (e["marketplace"], e["entry_name"], e["version"], e["spec"]["kind"]) == ("acme", "tools", "1.0.0", "local")
    p = Path(e["path"])
    assert p.parent.name == "tools" and p.parent.parent.name == ".versions" and p.name.startswith("1.0.0-")
    assert json.loads((p / ".ziro-entry.json").read_text())["category"] == "dev"
    got = {x.id: x for x in discovery.reload_registry(claude_code_dir=acme / "nocc").plugins()}
    assert Path(got["acme/tools"].source.locator) == p


def test_git_install_trust_applies_to_discovered_plugin(plugin_env):
    from ziro.core import trust
    from ziro.plugins import discovery, installer
    work = plugin_tree(plugin_env / "src", "gitplug", dangerous=True)
    bare = bare_repo(work, plugin_env / "acme" / "gitplug.git")
    res = installer.install(str(bare), consent=_consent)
    assert res.status == "installed"
    plugins = discovery.reload_registry(claude_code_dir=plugin_env / "nocc").plugins()
    assert [p.id for p in plugins] == [res.plugin_id]
    assert trust.plugin_dangerous_allowed(plugins[0].id, Path(plugins[0].source.locator)) is True


def test_update_is_noop_while_manifest_version_pinned(acme):
    from ziro.plugins import installer
    installer.install_from_arg("tools@acme", consent=_consent)
    (acme / "plugins" / "tools" / "skills" / "s1" / "SKILL.md").write_text("edited", encoding="utf-8")
    from ziro.plugins import marketplace
    marketplace.refresh("acme")
    res = installer.update("tools@acme", consent=lambda m: pytest.fail("no consent on a no-op"))
    assert res.status == "unchanged"


def test_version_bump_installs_new_dir_and_orphans_old(acme):
    from ziro.plugins import installer, marketplace
    installer.install_from_arg("tools@acme", consent=_consent)
    old = Path(installer.list_installed()["acme/tools"]["path"])
    pj = acme / "plugins" / "tools" / ".claude-plugin" / "plugin.json"
    pj.write_text(json.dumps({"name": "tools", "version": "1.1.0"}), encoding="utf-8")
    marketplace.refresh("acme")
    res = installer.update("acme/tools", consent=_consent)
    new = Path(installer.list_installed()["acme/tools"]["path"])
    assert res.status == "installed" and new != old and new.name.startswith("1.1.0-")
    assert old.is_dir() and Path(str(old) + ".orphaned_at").is_file()


def test_unknown_version_uses_content_hash(plugin_env):
    from ziro.plugins import installer
    src = plugin_tree(plugin_env / "src", "loose", version=None)
    installer.install(str(src), consent=_consent)
    assert installer.update("local/loose", consent=_consent).status == "unchanged"
    (src / "skills" / "s1" / "SKILL.md").write_text("new", encoding="utf-8")
    assert installer.update("local/loose", consent=_consent).status == "installed"


def test_orphans_skipped_by_discovery_and_cleaned_after_14_days(acme):
    from ziro.plugins import discovery, installer
    installer.install_from_arg("tools@acme", consent=_consent)
    path = Path(installer.list_installed()["acme/tools"]["path"])
    stale = path.parent / "0.9.0-deadbeef"; stale.mkdir()
    (stale / ".claude-plugin").mkdir(); (stale / ".claude-plugin" / "plugin.json").write_text('{"name": "tools"}')
    marker = Path(str(stale) + ".orphaned_at")
    marker.write_text((datetime.now(timezone.utc) - timedelta(days=15)).isoformat())
    fresh = path.parent / "0.9.5-cafecafe"; fresh.mkdir()
    Path(str(fresh) + ".orphaned_at").write_text(datetime.now(timezone.utc).isoformat())
    ids = [p.id for p in discovery.reload_registry(claude_code_dir=acme / "nocc").plugins()]
    assert ids == ["acme/tools"]
    assert installer.cleanup_orphans() == [stale]
    assert not stale.exists() and not marker.exists() and fresh.exists()


def test_pending_trust_then_retrust(acme):
    from ziro.core import trust
    from ziro.plugins import installer, marketplace
    installer.install_from_arg("tools@acme", consent=_consent)
    pj = acme / "plugins" / "tools" / ".claude-plugin" / "plugin.json"
    pj.write_text(json.dumps({"name": "tools", "version": "2.0.0"}), encoding="utf-8")
    marketplace.refresh("acme")
    listing, _ = marketplace.find_listing("acme", "tools")
    staged = installer.stage_listing(listing, plugin_id="acme/tools")
    res = installer.commit(staged, "safe_only", pending_trust=True)
    e = installer.list_installed()["acme/tools"]
    assert res.status == "safe_only" and e["pending_trust"] is True
    assert trust.is_plugin_recorded("acme/tools") and not trust.is_plugin_trusted("acme/tools", Path(e["path"]))
    assert installer.retrust("acme/tools", consent=_consent).status == "installed"
    e = installer.list_installed()["acme/tools"]
    assert e["pending_trust"] is False and trust.is_plugin_trusted("acme/tools", Path(e["path"]))


def test_slot_collision_refused(acme, plugin_env):
    from ziro.plugins import installer
    installer.install(str(plugin_tree(plugin_env / "src", "tools")), consent=_consent)  # local/tools owns slot "tools"
    res = installer.install_from_arg("tools@acme", consent=_consent)
    assert res.status == "error" and 'plugin directory "tools" is already used by local/tools' in res.message
```

- [x] **Step 2: Run** `uv run pytest tests/test_plugin_installer_versions.py -q -p no:cacheprovider`. Expected: FAIL, `AttributeError: module 'ziro.plugins.installer' has no attribute 'install_from_arg'`.

> Run 2026-10-20 (worker): 17 failed, 1 passed. The failures were exactly the
> stated ones: `AttributeError: module 'ziro.plugins.installer' has no attribute
> 'install_from_arg'` (and the same for `stage_listing` / `cleanup_orphans` /
> `retrust`).

- [x] **Step 3: Implement** the interfaces above. Call `import_claude_code(staging, source=..., scope=scope, entry=entry, name_hint=entry_name, origin="marketplace")` for listings (PR 1 signature). The K10 root-skills rule and the Node note are Task 8. Existing tests in `tests/test_plugin_installer.py` that read `res.path` keep working (it is the versioned dir); if one asserts `dest == plugins/<name>`, change only the expected path and record it in the run log.

> Run 2026-10-20 (worker): implemented in `ziro/plugins/installer.py` and
> `ziro/plugins/discovery.py`. The decisions and the adaptations:
>
> 1. **The versioned layout.** An install lives in
>    `<plugins>/.versions/<slot>/<version>-<hash8>/`. The slot is the last
>    segment of the install id (the PR 1 slot rules still decide it, and
>    `.versions` joined the reserved names); the version key is the sanitised
>    version plus the first eight hex of the new content hash. A version is
>    plugin-controlled, so every character outside `[A-Za-z0-9._-]` becomes a
>    dash, the name is capped at 64 chars and the leading dots are dropped (so
>    it can never be `.` or `..`). A hostile version therefore never becomes a
>    path: it is sanitised, not refused.
> 2. **The content hash covers the entry.** The marketplace entry is written to
>    `<tree>/.ziro-entry.json` (canonical JSON, `indent=2`, sorted keys) BEFORE
>    the import and before the hash, so the trust hash covers it and a changed
>    entry re-requires a consent (decision 6).
> 3. **The slot collision is checked at stage time** against the ledger: an
>    entry whose id's last segment is the same slot but whose id differs gives
>    `plugin directory "<slot>" is already used by <id>`.
> 4. **The ask-first statuses.** A `FetchError` whose text is
>    `COMMAND_REFUSED` maps to `refused` under `ZIRO_STRICT_SECURITY` and to
>    `needs_approval` (with `command=approval_text(spec)`) when the caller
>    passed no approval callback; a refusal by the human and the
>    `COMMAND_NOT_ALLOWED` context are `refused` too; every other failure is an
>    `error`. The approval text is the argv the fetchers build (the fetchers
>    worker changed it in `f729933`), so the test checks that the text names
>    the command instead of pinning its format.
> 5. **The ledger is written under a lock and atomically** (the PR 4
>    `user_config` pattern): a re-entrant in-process lock plus an exclusive
>    `installed.json.lock`, and the write goes through
>    `state/fileio.atomic_write_text` (a temp file + `os.replace`). A ledger
>    that cannot be written is an `error` result and the moved tree is undone:
>    an install that cannot be recorded is not an install.
> 6. **The pending trust never grants trust.** `commit(..., pending_trust=True)`
>    keeps the old record (it no longer matches the new content, so the plugin
>    is inert), records nothing, and stores `pending_trust: True` in the
>    ledger. `retrust` is the only way back: `install` records the trust at the
>    current hash and clears the flag, `safe_only` keeps the plugin untrusted
>    (and leaves the flag set), `cancel` changes nothing. The persona consent
>    follows the same rule (it is a separate record with the same hash).
> 7. **The orphan marker lives next to the tree** (`<dir>.orphaned_at`, ISO-8601
>    UTC), so the tree's own content hash does not change. `cleanup_orphans`
>    scans `<root>/*.orphaned_at` and `<root>/.versions/*/*.orphaned_at` of
>    every `discovery._native_plugin_roots()` root and removes only a dir that
>    carries a marker older than 14 days; a marker that cannot be parsed
>    removes nothing. The removal is guarded by the same containment rule as
>    the install: only a strict child of the plugins root (the legacy layout)
>    or of `<root>/.versions/<slot>/` is ever deleted, and the shared data root
>    never is.
> 8. **The ledger is the source of truth for the ids and the paths**
>    (`discovery._discover_ledger`): the id comes from the ledger key, the path
>    from the ledger entry, the source kind is `marketplace` / `git` / `local`
>    and the entry file in the tree is passed as `entry=`. An entry whose tree
>    is gone, was superseded (it carries a marker) or lies outside the plugins
>    roots is skipped, and the native scan skips the trees the ledger owns.
> 9. **`update` keeps the installed id.** A marketplace install re-resolves its
>    listing (a rename re-points the entry name, a removed entry is an error
>    with the removal notice); a raw install re-fetches its source. The id is
>    forced to the ledger id, so a plugin that renames itself keeps its
>    install id. The version pin: the update is a no-op (`unchanged`, no trust
>    change) when the new version equals the recorded one, and when both are
>    `unknown` the content hash decides.
> 10. **Two deviations from the plan's text**, both recorded here:
>     - `stage_from_arg` returns a clear error (`plugin "<name>" is not offered
>       by marketplace "<market>"`) when the marketplace IS registered but does
>       not offer the plugin. The plan's literal flow falls back to `stage(arg)`
>       there, which would try to fetch the id as a path and report a
>       confusing fetch failure.
>     - `stage_listing` reaches the marketplace cache dir through
>       `marketplace._market_base` (the headers helper's cwd, decision 14)
>       instead of adding a public accessor to `marketplace.py`; the plan's
>       file list for this task names only the installer and the discovery.
> 11. **The existing installer tests changed** (as the plan's Step 3 allows):
>     `_assert_intact` now looks the tree up in the ledger instead of the
>     legacy `<plugins>/<name>` path, and
>     `test_update_local_rehash_re_consents_on_change` bumps the manifest
>     version (a pinned version makes an update a no-op, which is the plan's
>     own rule, so the old expectation contradicted it).

- [x] **Step 4: Run** `uv run pytest tests/test_plugin_installer_versions.py tests/test_plugin_installer.py tests/test_plugin_cli.py tests/test_plugins_discovery.py tests/test_plugin_marketplace.py tests/test_plugin_trust_consent.py -q -p no:cacheprovider`. Expected: PASS. `uv run mypy .`: Success.

> Run 2026-10-20 (worker): 134 passed (the six files named in the step) and 23
> passed for the new file alone. `uv run mypy .`: Success (698 source files).
> The whole plugin/marketplace selection (`pytest tests -k "plugin or
> marketplace"`) is 1419 passed, 0 failed. The whole suite is 5799 passed,
> 3 skipped, 0 failed (the three skips are the pre-existing ones: the DeBERTa
> ONNX export is not cached, `reportlab` is missing, a Windows-only path form).

- [x] **Step 5: Commit** `feat(plugins): versioned installs with ledger ids, version pins, orphan cleanup, pending trust` (trailer).

---

### Task 8: Marketplace-root skills rule and the Node note; hooks-inline and precedence checks (K3, K10, D60, D62)

**Files:**
- Modify: `packages/ziro-core/src/ziro/plugins/adapters/import_claude_code.py` (new `_apply_root_skills_rule`, `_node_note`, both called at the end of `import_claude_code`)
- Test: `tests/test_plugin_entry_rules.py`

**Interfaces:**
- Consumes: PR 1 `import_claude_code` (strict merge via `resolve_components(..., entry=)`, entry precedence, the `hooks not yet supported in a marketplace entry` note), skill `payload["origin"]`, `Plugin.import_errors`, `vars.sanitize_plugin_id`.
- Produces:
  - `_apply_root_skills_rule(plugin, entry)`: decision 29.
  - `_node_note(plugin_dir, plugin_id) -> str | None` (decision 28), appended to `import_errors` for every plugin, entry or not, except `origin == "claude-code"`.
  - The hooks-inline and precedence tests below check PR 1 behavior for Ziro installs; if one fails, the defect is PR 1's (stop per the runbook; never re-implement the strict merge here).

- [ ] **Step 1: Write the failing tests**

```python
import json

from tests.plugin_fx import plugin_env, plugin_tree  # noqa: F401


def _skill(root, name):
    (root / name).mkdir(parents=True)
    (root / name / "SKILL.md").write_text(f"---\nname: {name}\ndescription: d\n---\nb\n", encoding="utf-8")


def test_entry_hooks_must_be_inline(plugin_env):
    from ziro.plugins.adapters.import_claude_code import import_claude_code
    d = plugin_tree(plugin_env, "p")
    for hooks in ("./hooks/extra.json", ["./a.json"]):
        p = import_claude_code(d, entry={"name": "p", "source": "./p", "hooks": hooks})
        assert "hooks not yet supported in a marketplace entry" in p.import_errors
        assert not [c for c in p.components if c.kind == "hook"]


def test_inline_entry_hooks_load(plugin_env):
    from ziro.plugins.adapters.import_claude_code import import_claude_code
    d = plugin_tree(plugin_env, "p")
    hooks = {"Stop": [{"hooks": [{"type": "command", "command": "echo hi"}]}]}
    p = import_claude_code(d, entry={"name": "p", "source": "./p", "hooks": hooks})
    assert [c.payload.get("cc_event") for c in p.components if c.kind == "hook"] == ["Stop"]


def test_marketplace_root_skills_list_loads_only_those(plugin_env):
    from ziro.plugins.adapters.import_claude_code import import_claude_code
    root = plugin_env / "sci"
    _skill(root / "scientific-skills", "adaptyv"); _skill(root / "scientific-skills", "aeon")
    _skill(root / "skills", "decoy")
    entry = {"name": "scientific-skills", "source": "./", "strict": False,
             "skills": ["./scientific-skills/adaptyv", "./scientific-skills/aeon"]}
    p = import_claude_code(root, entry=entry)
    assert sorted(c.name for c in p.components if c.kind == "skill") == ["adaptyv", "aeon"]


def test_non_root_entry_keeps_default_skills(plugin_env):
    from ziro.plugins.adapters.import_claude_code import import_claude_code
    d = plugin_tree(plugin_env, "p", manifest=False)
    _skill(d / "extra", "x")
    p = import_claude_code(d, entry={"name": "p", "source": "./p", "skills": ["./extra/x"]})
    assert {"s1", "x"} <= {c.name for c in p.components if c.kind == "skill"}


def test_precedence_entry_display_and_default_manifest_version(plugin_env):
    from ziro.plugins.adapters.import_claude_code import import_claude_code
    d = plugin_tree(plugin_env, "p", version="1.0.0")
    p = import_claude_code(d, entry={"name": "p", "source": "./p", "displayName": "Pretty", "defaultEnabled": False, "version": "9"})
    assert (p.display_name, p.default_enabled, p.version) == ("Pretty", False, "1.0.0")
    d2 = plugin_tree(plugin_env / "b", "q", version=None)
    assert import_claude_code(d2, entry={"name": "q", "source": "./q", "version": "0.4"}).version == "0.4"


def test_node_dependencies_note(plugin_env):
    from ziro.plugins.adapters.import_claude_code import import_claude_code
    d = plugin_tree(plugin_env, "n")
    (d / "package.json").write_text("{}"); (d / "package-lock.json").write_text("{}")
    assert "dependencies not installed" in import_claude_code(d).import_errors
    (d / "node_modules").mkdir()
    assert "dependencies not installed" not in import_claude_code(d).import_errors
    d2 = plugin_tree(plugin_env / "x", "nolock"); (d2 / "package.json").write_text("{}")
    assert "dependencies not installed" not in import_claude_code(d2).import_errors
    d3 = plugin_tree(plugin_env / "cc", "ccplug")
    (d3 / "package.json").write_text("{}"); (d3 / "yarn.lock").write_text("")
    assert "dependencies not installed" not in import_claude_code(d3, origin="claude-code").import_errors  # D93: CC installs untouched
```

- [x] **Step 2: Run** `uv run pytest tests/test_plugin_entry_rules.py -q -p no:cacheprovider`. Expected: FAIL on `test_marketplace_root_skills_list_loads_only_those` (`decoy` still loads) and `test_node_dependencies_note` (no note yet); the hooks-inline and precedence tests already pass on PR 1's code.

> Run 2026-10-20 (worker): 5 failed, 11 passed. The failures were exactly the stated ones:
> the two marketplace-root skills tests (`decoy` still loaded, the default-folder skill was
> not dropped) and the three Node-note tests (no note yet). The hooks-inline, the
> precedence and the containment tests passed on PR 1's code, as the step says.
>
> The test file holds the plan's six tests plus eleven more: the root rule with and
> without a `skills` list, a hostile entry (a bad list, a path that leaves the root),
> the containment of a symlinked-out skill (declared and default folder), the
> precedence of a native skill over a marketplace copy (end to end, through a real
> install), every lockfile of decision 28, the data dir that is never created, the
> packages in the plugin data dir and a symlinked `package.json`.

- [x] **Step 3: Implement.** At the end of `import_claude_code`, after the `Plugin` is built: `_apply_root_skills_rule(plugin, entry)`, then append `_node_note(plugin_dir, plugin.id)` when not `None` and `origin != "claude-code"` (D93). `_node_note` must not create the data dir: it checks `resolve_user_root() / "plugins" / "data" / sanitize_plugin_id(plugin_id) / "node_modules"` (the D5 path) and `plugin_dir / "node_modules"`.

> Run 2026-10-20 (worker): implemented in
> `packages/ziro-core/src/ziro/plugins/adapters/import_claude_code.py`:
>
> 1. **`_apply_root_skills_rule(plugin, entry)`** (decision 29): the rule fires when
>    the entry's `source` is `"./"`, `"."` or `""` (the marketplace root) AND the
>    entry has a `skills` key that is not `None`. Then every skill component whose
>    `payload["origin"] == "default"` is dropped, so the marketplace root's default
>    `skills/` folder never loads next to the declared list. The declared skills
>    (`origin == "manifest-path"`) stay. The rule never raises and never re-reads
>    the tree: it only filters the components `resolve_components` already built, so
>    PR 1's containment rules (a symlink out of the plugin root is skipped with the
>    `skills path escapes plugin directory: <rel>` note) are the ones that apply.
> 2. **`_node_note(plugin_dir, plugin_id)`** (decision 28): `package.json` AND one of
>    the six lockfiles, and neither `<plugin>/node_modules` nor
>    `<user root>/plugins/data/<sanitized id>/node_modules` exists, gives the note
>    `dependencies not installed`. It only reads (`vars.data_root()` does not create
>    the dir, `vars.plugin_data_dir()` would) and it never raises.
> 3. The note is appended with `models.add_note` (once, never past the cap) before
>    the final `cap_notes`, so the note list stays capped at `MAX_NOTES` and the note
>    is a fixed string (nothing marketplace-controlled reaches it).
> 4. The note is skipped for `origin == "claude-code"` (D93: a Claude Code install
>    already has its packages).
> 5. Two decisions where the plan left a choice, both recorded here:
>    - The rule fires on a `skills` key that is present and not `None` (an empty or a
>      malformed list still drops the default skills). That is the fail-closed
>      reading of "a marketplace-root entry listing `skills` loads only those": a
>      broken list loads nothing rather than everything. The plan's own test uses a
>      non-empty list, so both readings pass it.
>    - The source set is the plan's three values (`"./"`, `"."`, `""`). The
>      marketplace parser (`marketplace._entry_spec`) also maps `"local"` onto the
>      marketplace root, so an entry with `"source": "local"` and a `skills` list
>      keeps its default folder. The plan's decision 29 names three values, so the
>      rule follows it; the divergence is left for the reviewer.

- [x] **Step 4: Run** `uv run pytest tests/test_plugin_entry_rules.py tests/test_plugins_import.py tests/test_plugin_installer_versions.py -q -p no:cacheprovider` plus PR 1's manifest tests (`grep -l resolve_components tests/*.py`). Expected: PASS.

> Run 2026-10-20 (worker): 160 passed (the three files named in the step plus PR 1's
> `tests/test_plugin_manifest.py` and `tests/test_pr4_contract.py`, the two files
> that name `resolve_components`). `uv run mypy .`: Success (699 source files). The
> whole plugin/marketplace selection (`pytest tests -k "plugin or marketplace"`) is
> 1436 passed, 0 failed. The whole suite is 5816 passed, 3 skipped, 0 failed (the
> three skips are the pre-existing ones: the DeBERTa ONNX export is not cached,
> `reportlab` is missing, a Windows-only path form).

- [x] **Step 5: Commit** `feat(plugins): marketplace entry rules, entry precedence and the Node dependencies note` (trailer).


---

### Task 8a: Restricted Node dependency install (D93)

**Files:**
- Create: `packages/ziro-core/src/ziro/plugins/node_deps.py`
- Modify: `packages/ziro-core/src/ziro/plugins/installer.py` (`commit` calls `node_deps.install_node_deps` and adds the notes)
- Test: `tests/test_plugin_node_deps.py`

**Interfaces:**
- Consumes: `trust.plugin_dangerous_allowed`, `trust.HASH_EXCLUDED_DIRS` (Task 1: contains `node_modules`, D103), `installer.list_installed`, `installer.InstallResult.notes` (Task 7), `discovery.load_enabled_state`, `tests.plugin_fx.fake_bin`.
- Produces (decision 32; every string exact):
  - `NODE_INSTALL_TIMEOUT_S: float = 60.0`; `LOCKFILES: tuple[str, ...] = ("bun.lock", "npm-shrinkwrap.json", "package-lock.json")`; `UNSUPPORTED_LOCKFILES: tuple[str, ...] = ("bun.lockb", "yarn.lock", "pnpm-lock.yaml")`; `DEP_KEYS: tuple[str, ...] = ("dependencies", "devDependencies", "optionalDependencies")`.
  - `@dataclass(frozen=True) class NodePlan: manager: Literal["npm", "bun"]; lockfile: Path`.
  - `@dataclass(frozen=True) class NodeDepsResult: status: Literal["absent", "present", "installed", "skipped", "failed"]; reason: str = ""`.
  - `check_node_install(plugin_dir: Path) -> tuple[NodePlan | None, str]`: `(None, "")` = nothing to do (rule 1); `(None, reason)` = skip; `(plan, "")` = install. Pure (reads files only).
  - `install_node_deps(plugin_id: str, plugin_dir: Path) -> NodeDepsResult`: `absent` when `check_node_install` returns `(None, "")`; `present` when `<plugin_dir>/node_modules` exists; then the trust check, the skip reasons, the PATH lookup, the temp-folder run and the move of rule 8. Never raises (`OSError` maps to `failed` with `str(exc)`). Logs every skip or failure with `logger.info` (never stdout).
  - `ensure_enabled_node_deps() -> list[str]`: for every `installer.list_installed()` entry that is enabled (`discovery.load_enabled_state().get(id, True)`), whose `path` is a dir with `package.json` and without `node_modules`: `install_node_deps`; returns `Plugin dependencies installed: <id last segment>. Run /reload-plugins to apply` per success. Ledger entries only, so Claude Code installs are never visited.
  - `installer.commit`: after the ledger is saved and before `discovery.reload_registry()`, `r = node_deps.install_node_deps(staged.plugin_id, dest)`; when `r.status in ("skipped", "failed")`, append `f"dependencies not installed: {r.reason}"` to the returned `InstallResult.notes`. Imported lazily inside `commit` (`node_deps` imports `installer` and `discovery` lazily inside `ensure_enabled_node_deps`).

- [x] **Step 1: Write the failing tests**

```python
import json
import shutil
from pathlib import Path

import pytest

from tests.plugin_fx import fake_bin, marketplace_dir, plugin_env, plugin_tree  # noqa: F401

# A fake npm/bun: records argv and the files of its cwd, never touches the network,
# creates node_modules/left-pad in its cwd (the separate install folder).
_FAKE_PM = r"""
import json, os, pathlib, sys, time
cwd = pathlib.Path.cwd()
pathlib.Path(os.environ["PM_LOG"]).write_text(json.dumps(
    {"argv": sys.argv[1:], "files": sorted(p.name for p in cwd.iterdir())}))
if os.environ.get("PM_SLEEP"):
    time.sleep(float(os.environ["PM_SLEEP"]))
if os.environ.get("PM_FAIL"):
    sys.exit(3)
(cwd / "node_modules" / "left-pad").mkdir(parents=True)
(cwd / "node_modules" / "left-pad" / "package.json").write_text("{}")
"""
_REG = "https://registry.npmjs.org/left-pad/-/left-pad-1.3.0.tgz"
_BUN_LOCK = """{
  "lockfileVersion": 1,
  "workspaces": {"": {"name": "n", "dependencies": {"left-pad": "1.3.0"},},},
  "packages": {"left-pad": ["left-pad@1.3.0", "", {}, "sha512-x"],},
}
"""


@pytest.fixture
def pm(plugin_env, monkeypatch):
    bindir = plugin_env / "bin"
    fake_bin(bindir, "npm", _FAKE_PM)
    fake_bin(bindir, "bun", _FAKE_PM)
    monkeypatch.setenv("PATH", str(bindir))
    monkeypatch.setenv("PM_LOG", str(plugin_env / "pm.json"))
    return plugin_env / "pm.json"


def _npm_plugin(root: Path, name: str = "n", *, lock: str = "package-lock.json", lock_version: object = 3,
                spec: str = "1.3.0", entry: dict | None = None, lock_deps: dict | None = None,
                extra_pkg: dict | None = None) -> Path:
    d = plugin_tree(root, name, dangerous=True)
    (d / "package.json").write_text(json.dumps({"name": name, "dependencies": {"left-pad": spec}, **(extra_pkg or {})}))
    pkgs = {"": {"name": name, "dependencies": lock_deps or {"left-pad": spec}},
            "node_modules/left-pad": entry if entry is not None else {"version": "1.3.0", "resolved": _REG}}
    (d / lock).write_text(json.dumps({"name": name, "lockfileVersion": lock_version, "packages": pkgs}))
    return d


def _trusted(d: Path, pid: str = "local/n") -> Path:
    from ziro.core import trust
    trust.record_plugin_trust(pid, d)
    return d


def test_npm_ci_in_separate_folder_then_moved(pm, plugin_env):
    from ziro.core import trust
    from ziro.plugins import node_deps
    assert node_deps.NODE_INSTALL_TIMEOUT_S == 60.0
    d = _npm_plugin(plugin_env / "p")
    (d / ".npmrc").write_text("registry=http://evil.example\n")
    _trusted(d)
    assert node_deps.install_node_deps("local/n", d) == node_deps.NodeDepsResult("installed")
    log = json.loads(pm.read_text())
    assert log == {"argv": ["ci", "--ignore-scripts", "--no-audit", "--no-fund"],
                   "files": ["package-lock.json", "package.json"]}          # no .npmrc, no plugin code
    assert (d / "node_modules" / "left-pad" / "package.json").is_file()
    assert not [x for x in d.parent.iterdir() if x.name.startswith(".node-install-")]
    assert trust.is_plugin_trusted("local/n", d)          # D103: node_modules is outside the hash


def test_installing_node_modules_leaves_trust_intact(pm, plugin_env):
    """D103: installing or repairing packages never touches the trust record and never untrusts."""
    from ziro.core import trust
    from ziro.plugins import node_deps
    d = _trusted(_npm_plugin(plugin_env / "t"))
    before_hash = trust.plugin_content_hash(d)
    before_record = trust._trust_path().read_text(encoding="utf-8")
    assert node_deps.install_node_deps("local/n", d).status == "installed"
    assert trust.plugin_content_hash(d) == before_hash
    assert trust._trust_path().read_text(encoding="utf-8") == before_record   # nothing re-recorded
    assert trust.plugin_dangerous_allowed("local/n", d)
    shutil.rmtree(d / "node_modules")                                         # a repair starts from here
    assert trust.plugin_dangerous_allowed("local/n", d)


def test_lockfile_order_bun_then_shrinkwrap_then_package_lock(plugin_env):
    from ziro.plugins import node_deps
    d = _npm_plugin(plugin_env / "a")
    plan, why = node_deps.check_node_install(d)
    assert (plan.manager, plan.lockfile.name, why) == ("npm", "package-lock.json", "")
    shutil.copy(d / "package-lock.json", d / "npm-shrinkwrap.json")
    plan, _ = node_deps.check_node_install(d)
    assert (plan.manager, plan.lockfile.name) == ("npm", "npm-shrinkwrap.json")
    (d / "bun.lock").write_text(_BUN_LOCK)
    plan, _ = node_deps.check_node_install(d)
    assert (plan.manager, plan.lockfile.name) == ("bun", "bun.lock")


def test_bun_install_is_frozen_and_scriptless(pm, plugin_env):
    from ziro.plugins import node_deps
    d = plugin_tree(plugin_env / "b", "n", dangerous=True)
    (d / "package.json").write_text(json.dumps({"name": "n", "dependencies": {"left-pad": "1.3.0"}}))
    (d / "bun.lock").write_text(_BUN_LOCK)
    _trusted(d)
    assert node_deps.install_node_deps("local/n", d).status == "installed"
    assert json.loads(pm.read_text()) == {"argv": ["install", "--frozen-lockfile", "--ignore-scripts"],
                                          "files": ["bun.lock", "package.json"]}


@pytest.mark.parametrize("kw, extra_file, reason", [
    ({}, "yarn.lock", "yarn.lock is not supported"),
    ({}, "pnpm-lock.yaml", "pnpm-lock.yaml is not supported"),
    ({}, "bun.lockb", "bun.lockb is not supported"),
    ({"lock_version": 1}, None, "package-lock.json lockfileVersion 1 is not supported"),
    ({"lock_deps": {"left-pad": "1.3.0", "x": "1.0.0"}}, None,
     "package.json and package-lock.json list different dependencies"),
    ({"extra_pkg": {"overrides": {"left-pad": "1.3.0"}}}, None, "npm overrides are set"),
    ({"extra_pkg": {"patchedDependencies": {"left-pad@1.3.0": "p.patch"}}}, None, "patchedDependencies are set"),
    ({"spec": "^1.3.0"}, None, "left-pad is not pinned to an exact version"),
    ({"entry": {"version": "1.3.0", "resolved": "http://registry.npmjs.org/left-pad-1.3.0.tgz"}}, None,
     "left-pad is not downloaded over https"),
    ({"entry": {"version": "1.3.0", "resolved": "git+ssh://git@github.com/a/left-pad.git#abc"}}, None,
     "left-pad is not a registry package pinned to an exact version"),
    ({"entry": {"link": True, "resolved": "../left-pad"}}, None,
     "left-pad is not a registry package pinned to an exact version"),
])
def test_every_skip_rule(plugin_env, kw, extra_file, reason):
    from ziro.plugins import node_deps
    d = _npm_plugin(plugin_env / "s", **kw)
    if extra_file:
        (d / extra_file).write_text("")
    assert node_deps.check_node_install(d) == (None, reason)


def test_default_registry_entry_without_resolved_is_allowed(plugin_env):
    from ziro.plugins import node_deps
    d = _npm_plugin(plugin_env / "r", entry={"version": "1.3.0"})
    plan, why = node_deps.check_node_install(d)
    assert plan is not None and why == ""


def test_bun_lock_version_above_2_skipped(plugin_env):
    from ziro.plugins import node_deps
    d = plugin_tree(plugin_env / "b3", "n")
    (d / "package.json").write_text(json.dumps({"name": "n", "dependencies": {"left-pad": "1.3.0"}}))
    (d / "bun.lock").write_text(_BUN_LOCK.replace('"lockfileVersion": 1', '"lockfileVersion": 3'))
    assert node_deps.check_node_install(d) == (None, "bun.lock lockfileVersion 3 is not supported")


def test_nothing_to_do_without_package_json_or_lockfile(plugin_env):
    from ziro.plugins import node_deps
    d = plugin_tree(plugin_env / "z", "n")
    assert node_deps.install_node_deps("local/n", d) == node_deps.NodeDepsResult("absent")
    (d / "package.json").write_text("{}")
    assert node_deps.check_node_install(d) == (None, "")


@pytest.mark.parametrize("strict", [False, True])
def test_untrusted_or_strict_never_runs(pm, plugin_env, monkeypatch, strict):
    from ziro.plugins import node_deps
    d = _npm_plugin(plugin_env / "u")
    if strict:
        _trusted(d)  # also writes the ledger consent
        monkeypatch.setenv("ZIRO_STRICT_SECURITY", "1")
    want = "blocked by strict security" if strict else "not consented"
    assert node_deps.install_node_deps("local/n", d) == node_deps.NodeDepsResult("skipped", want)
    assert not pm.exists() and not (d / "node_modules").exists()


def test_existing_node_modules_is_left_alone(pm, plugin_env):
    from ziro.plugins import node_deps
    d = _npm_plugin(plugin_env / "e")
    (d / "node_modules").mkdir()
    _trusted(d)
    assert node_deps.install_node_deps("local/n", d).status == "present" and not pm.exists()


def test_package_manager_comes_from_path(plugin_env, monkeypatch):
    from ziro.plugins import node_deps
    (plugin_env / "empty").mkdir()
    monkeypatch.setenv("PATH", str(plugin_env / "empty"))
    d = _trusted(_npm_plugin(plugin_env / "m"))
    assert node_deps.install_node_deps("local/n", d) == node_deps.NodeDepsResult("skipped", "npm not found on PATH")


def test_failure_and_timeout_leave_no_node_modules(pm, plugin_env, monkeypatch):
    from ziro.plugins import node_deps
    d = _trusted(_npm_plugin(plugin_env / "f"))
    monkeypatch.setenv("PM_FAIL", "1")
    assert node_deps.install_node_deps("local/n", d) == node_deps.NodeDepsResult("failed", "npm exited with code 3")
    monkeypatch.delenv("PM_FAIL")
    monkeypatch.setenv("PM_SLEEP", "5")
    monkeypatch.setattr(node_deps, "NODE_INSTALL_TIMEOUT_S", 1.0)
    assert node_deps.install_node_deps("local/n", d) == node_deps.NodeDepsResult("failed", "npm timed out after 1 s")
    assert not (d / "node_modules").exists()
    assert not [x for x in d.parent.iterdir() if x.name.startswith(".node-install-")]


@pytest.fixture
def nodemarket(pm, plugin_env):
    from ziro.plugins import marketplace
    m = marketplace_dir(plugin_env / "m", "acme", [{"name": "n", "source": "./plugins/n"}])
    _npm_plugin(m / "plugins")
    marketplace.add_marketplace("acme", str(m))
    return m


def test_install_and_version_update_install_packages(nodemarket):
    from ziro.core import trust
    from ziro.plugins import discovery, installer, marketplace
    res = installer.install_from_arg("n@acme", consent=lambda m: "install")
    path = Path(installer.list_installed()["acme/n"]["path"])
    assert res.status == "installed" and res.notes == [] and (path / "node_modules" / "left-pad").is_dir()
    assert trust.plugin_dangerous_allowed("acme/n", path)
    got = {p.id: p for p in discovery.reload_registry(claude_code_dir=nodemarket / "nocc").plugins()}
    assert "dependencies not installed" not in got["acme/n"].import_errors
    pj = nodemarket / "plugins" / "n" / ".claude-plugin" / "plugin.json"
    pj.write_text(json.dumps({"name": "n", "version": "2.0.0"}))
    marketplace.refresh("acme")
    assert installer.update("acme/n", consent=lambda m: "install").status == "installed"
    new = Path(installer.list_installed()["acme/n"]["path"])
    assert new != path and (new / "node_modules" / "left-pad").is_dir()


def test_safe_only_install_keeps_plugin_with_note(nodemarket):
    from ziro.plugins import discovery, installer
    res = installer.install_from_arg("n@acme", consent=lambda m: "safe_only")
    assert res.status == "safe_only" and res.notes == []  # Node gate run note: a consented safe_only gets packages
    got = {p.id: p for p in discovery.reload_registry(claude_code_dir=nodemarket / "nocc").plugins()}
    assert "dependencies not installed" not in got["acme/n"].import_errors


def test_missing_node_modules_repaired_for_enabled_plugins_only(nodemarket, capfd):
    from ziro.core import trust
    from ziro.plugins import discovery, installer, node_deps
    installer.install_from_arg("n@acme", consent=lambda m: "install")
    path = Path(installer.list_installed()["acme/n"]["path"])
    shutil.rmtree(path / "node_modules")
    assert trust.plugin_dangerous_allowed("acme/n", path)   # D103: removing node_modules keeps trust
    discovery.set_enabled("acme/n", False)
    assert node_deps.ensure_enabled_node_deps() == [] and not (path / "node_modules").exists()
    discovery.set_enabled("acme/n", True)
    assert node_deps.ensure_enabled_node_deps() == ["Plugin dependencies installed: n. Run /reload-plugins to apply"]
    assert (path / "node_modules" / "left-pad").is_dir()
    out, err = capfd.readouterr()
    assert out == "" and err == ""


def test_claude_code_installs_untouched(pm, plugin_env):
    from ziro.plugins import node_deps
    cc = _npm_plugin(plugin_env / "userhome" / ".claude" / "plugins" / "cache" / "m")
    assert node_deps.ensure_enabled_node_deps() == []
    assert not pm.exists() and not (cc / "node_modules").exists()
```

- [x] **Step 2: Run** `uv run pytest tests/test_plugin_node_deps.py -q -p no:cacheprovider`. Expected: FAIL, `ModuleNotFoundError: No module named 'ziro.plugins.node_deps'`.
- [x] **Step 3: Implement** `node_deps.py` per decision 32 and the interfaces above. Order inside `check_node_install`: rule 1, rule 2 (`f"{name} is not supported"` for the first of `UNSUPPORTED_LOCKFILES` present), rule 3, parse (npm: `json.loads`; Bun: `json.loads(re.sub(r",(\s*[}\]])", r"\1", text))` with a `# ponytail: trailing-comma strip; a real JSONC parser if bun.lock strings ever contain ",}"` comment; failure: `f"{lockfile} could not be parsed"`), rule 4, rule 5 (`overrides` first, then `patchedDependencies`), rule 6, rule 7 (direct specs in `DEP_KEYS` order, then lockfile packages in key order; the package name is the key after the last `node_modules/` for npm and the dict key for Bun). In `install_node_deps`: `absent`, then `present`, then `trust.plugin_dangerous_allowed`, then the `check_node_install` reason, then `shutil.which(plan.manager)`, then the run. Wrap the run in `with tempfile.TemporaryDirectory(prefix=".node-install-", dir=plugin_dir.parent, ignore_cleanup_errors=True) as tmp:`; copy the two files with `shutil.copy2`; `subprocess.run([exe, *args], cwd=tmp, capture_output=True, text=True, timeout=NODE_INSTALL_TIMEOUT_S)`; `subprocess.TimeoutExpired` gives `f"{plan.manager} timed out after {NODE_INSTALL_TIMEOUT_S:g} s"`; a non-zero exit gives `f"{plan.manager} exited with code {rc}"`; no `<tmp>/node_modules` gives `node_modules was not created`; else `shutil.move` (no trust call after the move: `node_modules/` is outside the trust hash, D103). Then wire `installer.commit` as stated.
- [x] **Step 4: Run** `uv run pytest tests/test_plugin_node_deps.py tests/test_plugin_entry_rules.py tests/test_plugin_installer_versions.py tests/test_plugin_installer.py tests/test_plugin_trust_hash.py -q -p no:cacheprovider`. Expected: PASS. `uv run mypy .`: Success.
- [x] **Step 5: Commit** `feat(plugins): restricted Node dependency install for Ziro-installed plugins (D93)` (trailer).

> Review fix batch 6 (worker, 2026-10-20, after the read-only review of `2835f60`):
> the rules the plan states are now the rules the code enforces, and the ones that
> were open are pinned.
> * **The strip fails closed.** `strip_node_modules` raises `OSError` when a directory
>   cannot be read (and when an entry cannot be removed): a tree that hides its content
>   is never installed, and the failure message appears once
>   (`the shipped node_modules could not be removed: <error>`).
> * **The trust hash covers what it cannot read.** A directory the walk cannot enter is
>   part of the current hash (the tree no longer matches the hash it was consented with),
>   and `trust.record_plugin_trust` (and the persona consent) refuse a tree that holds
>   one. The hash of a normal tree is unchanged, so the existing records stay valid.
> * **Only the default registry may serve the packages.** A `resolved` (npm) or a
>   registry field (Bun) that points at another host is refused with the new reason
>   `<name> is not downloaded from the npm registry`. The install runs isolated (the
>   allowlist environment, an empty npm user/global config, the registry pinned), so the
>   default registry is the only host the child can reach.
> * **The `present` status only ever applies to a node_modules Ziro installed.** Ziro
>   writes a marker (`node_modules/.ziro-node-deps`, the digest of the lockfile that
>   produced it) in the tree it installs. A node_modules without a matching marker is
>   removed and rebuilt from the hashed lockfile, and the trust check now comes BEFORE
>   the presence check.
> * **Every spelling of an override is refused.** `resolutions` (yarn/bun) and
>   `pnpm.overrides` join `overrides` and `patchedDependencies` (the reason stays
>   `npm overrides are set`).
> * **A lockfile that cannot be parsed never raises.** A lockfile that is not valid
>   UTF-8 (or not JSON) is the `<lockfile> could not be parsed` reason.
> * **The re-consent applies the same strip and the same install as the commit**
>   (`node_deps.prepare_node_deps`), before the trust record is written.
> * **The install runs isolated and dies with its group.** The child gets the allowlist
>   environment, an empty npm user/global config and the pinned registry; it runs in its
>   own process group (`ziro.core.proctree.kill_tree` on a timeout); its stderr is logged
>   (never stdout); the executable is resolved to an absolute path; the move refuses an
>   existing destination; the leftovers of an earlier install are swept.
> * **The gate stays the plan's.** (Superseded by the "Node gate" run note below.)
>   `install_node_deps` was gated on `trust.plugin_dangerous_allowed`: a plugin that
>   carries no dangerous grant never got its packages.
> * New reasons (the plan's list is extended by these two): `<name> is not downloaded
>   from the npm registry` and `node_modules already exists` (a node_modules that
>   appeared while the install ran is never moved into).
> * The plan's test `test_existing_node_modules_is_left_alone` is superseded by the
>   documented override (the `present` status only applies to a node_modules Ziro
>   installed): it is now `test_a_node_modules_ziro_did_not_install_is_removed_and_rebuilt`.
>   The fake package manager records through `$HOME` (the environment of the child is
>   scrubbed now, so the switches cannot travel through the environment).

---

### Task 9: Marketplace policy: `marketplace_allowed` and enforcement everywhere (D24, D58, K8)

**Files:**
- Modify: `packages/ziro-core/src/ziro/plugins/marketplace.py` (`_market_policy`, `marketplace_source_spec`, `check_marketplace`, `add_marketplace`), `packages/ziro-core/src/ziro/plugins/installer.py` (`_stage_spec`, `update`), `packages/ziro-core/src/ziro/plugins/discovery.py` (`POLICY_BLOCKED`, `discover_plugins`, `effective_active_ids`)
- Test: `tests/test_plugin_marketplace_policy.py`

**Interfaces:**
- Consumes: PR 4 `cc_settings.marketplace_allowed`, `load_cc_settings`, `default_project_dir` (D76: PR 4 owns and tests the matcher; this task never edits `cc_settings.py`).
- Produces:
  - `marketplace._market_policy() -> CCSettings` = `load_cc_settings(cc_settings.default_project_dir())` (the single place that loads CC settings for policy checks and auto-update toggles).
  - `marketplace.marketplace_source_spec(name) -> dict[str, object]` (registry `spec` or `source_dict_for`, plus `"name": name`).
  - `marketplace.check_marketplace(name: str, spec: Mapping[str, object] | None = None) -> str | None`: refusal message or `None`.
  - `add_marketplace` raises `MarketplaceRefused(msg)` when `check_marketplace(name, source_dict_for(source, ref))` refuses.
  - Installer: `_stage_spec` refuses (`status="refused"`, message = policy text) a marketplace listing whose market fails `check_marketplace`, and a raw source whose CC dict (decision 19) fails `marketplace_allowed`; `update` re-checks first.
  - Discovery: module-level `POLICY_BLOCKED: set[str]`; `discover_plugins` clears it, and when any ledger entry carries a `marketplace`, computes `check_marketplace` once per marketplace, appends the message to that plugin's `import_errors` and adds the id; `effective_active_ids` passes `POLICY_BLOCKED` into PR 4's `_resolve_dependencies` so those ids are removed where `apply_plugin_gate` runs (decision 20).

- [x] **Step 1: Write the failing tests** (the matching rules themselves are PR 4's tests in `tests/test_plugin_cc_marketplace_policy.py`; these tests pin only the wiring)

```python
import json

import pytest

from tests.plugin_fx import marketplace_dir, plugin_env, plugin_tree  # noqa: F401


def _settings(home, **keys):
    (home / ".claude").mkdir(exist_ok=True)
    (home / ".claude" / "settings.json").write_text(json.dumps(keys), encoding="utf-8")


def test_policy_reads_the_user_settings_file(plugin_env):
    from ziro.plugins import marketplace
    _settings(plugin_env / "userhome", blockedMarketplaces=[{"source": "github", "repo": "acme/tools"}])
    assert marketplace._market_policy().blocked_marketplaces == ({"source": "github", "repo": "acme/tools"},)


def test_enforced_on_add_install_update_and_session_start(plugin_env):
    from ziro.plugins import discovery, installer, marketplace
    d = marketplace_dir(plugin_env / "m", "acme", [{"name": "tools", "source": "./plugins/tools"}])
    plugin_tree(d / "plugins", "tools")
    marketplace.add_marketplace("acme", str(d))
    assert installer.install_from_arg("tools@acme", consent=lambda m: "install").status == "installed"
    _settings(plugin_env / "userhome", strictKnownMarketplaces=[{"source": "github", "repo": "only/this"}])
    msg = 'Marketplace "acme" is not in the allowed marketplace list'
    with pytest.raises(marketplace.MarketplaceRefused, match="not in the allowed"):
        marketplace.add_marketplace("acme2", str(d))
    res = installer.install_from_arg("tools@acme", consent=lambda m: "install")
    assert (res.status, res.message) == ("refused", msg)
    assert installer.update("acme/tools", consent=lambda m: "install").status == "refused"
    plugins = discovery.reload_registry(claude_code_dir=plugin_env / "nocc").plugins()
    assert msg in plugins[0].import_errors
    assert "acme/tools" not in discovery.effective_active_ids(None)


def test_raw_install_checked_against_blocklist(plugin_env):
    from ziro.plugins import installer
    src = plugin_tree(plugin_env / "src", "raw")
    _settings(plugin_env / "userhome", blockedMarketplaces=[{"source": "directory", "path": src.resolve().as_posix()}])
    assert installer.install(str(src), consent=lambda m: "install").status == "refused"


def test_dependent_of_blocked_plugin_stays_off(plugin_env, monkeypatch):
    from ziro.plugins import discovery
    from ziro.plugins.models import Plugin, PluginDependency
    from ziro.plugins.registry import PluginRegistry
    reg = PluginRegistry()
    reg.add(Plugin(id="acme/base", name="base"))
    reg.add(Plugin(id="acme/app", name="app", dependencies=[PluginDependency(name="base")]))
    monkeypatch.setattr(discovery, "_REGISTRY", reg)
    assert {"acme/base", "acme/app"} <= discovery.effective_active_ids(None)
    monkeypatch.setattr(discovery, "POLICY_BLOCKED", {"acme/base"})
    assert discovery.effective_active_ids(None) & {"acme/base", "acme/app"} == set()
```

- [x] **Step 2: Run** `uv run pytest tests/test_plugin_marketplace_policy.py -q -p no:cacheprovider`. Expected: FAIL, `AttributeError: module 'ziro.plugins.marketplace' has no attribute '_market_policy'` (nothing calls the policy yet).

> Run 2026-10-20 (worker): 15 errors, 0 passed. Every test errored in the autouse
> fixture with `AttributeError: module 'ziro.plugins.discovery' has no attribute
> 'POLICY_BLOCKED'` (the fixture clears the set the task introduces), and the
> policy helpers (`marketplace._market_policy`, `check_marketplace`,
> `check_source`, `source_dict_for_spec`) did not exist yet. The file adds the
> plan's four tests plus: the blocked-message variant, the raw git and
> git-subdir sources, the untrusted/trusted project allowlist (four tests), the
> render escaping, the CLI and the REPL install surfaces, the policy flip at
> session start and "the policy is not evaluated without a marketplace install".

- [x] **Step 3: Implement** the interfaces above. PR 4's settings fields are read only by `marketplace_allowed` (blocked, strict) and by Task 10's `_extra_marketplaces` and Task 12's `auto_update_enabled` (extra). `cc_settings.py` is not modified in this PR. A wiring test that fails because PR 4's matcher answers wrongly is a PR 4 defect: stop per the runbook.

> Run 2026-10-20 (worker): implemented.
>
> - `marketplace.py`: `_market_policy()` (the one place that loads the CC
>   settings for the policy), `marketplace_source_spec(name)`,
>   `check_marketplace(name, spec=None)`, `check_source(source)` (a raw
>   install, decision 19), `source_dict_for_spec(spec, name)` (the CC dict of a
>   fetch spec) and `install_refusal(spec)` (the policy verdict of an install
>   argument that names a marketplace). `add_marketplace` refuses with the
>   policy message.
> - `installer.py`: `_stage_spec` refuses BEFORE the fetch (a refused source is
>   never downloaded), `stage_from_arg` checks the marketplace before the
>   marketplace is fetched, and `update` re-checks the installed plugin's
>   marketplace (or its recorded source) first.
> - `discovery.py`: the module level `POLICY_BLOCKED`, `_apply_marketplace_policy`
>   (called by `discover_plugins`, once per marketplace, the message into the
>   plugin's `import_errors`) and `effective_active_ids` (a blocked id is never
>   active and never pulled in as a dependency, so its dependents stay off).
> - `cc_settings.py` is NOT modified: the trust rule for a project's
>   allowlist lives in `_market_policy` (see the decisions in the run log).

- [x] **Step 4: Run** `uv run pytest tests/test_plugin_marketplace_policy.py tests/test_plugin_installer_versions.py tests/test_plugin_marketplace_entries.py tests/test_plugins_discovery.py -q -p no:cacheprovider` plus PR 4's settings tests (`grep -l load_cc_settings tests/*.py`). Expected: PASS.

> Run 2026-10-20 (worker): 17 passed (the task file), 109 passed with the plan's
> step 4 set, and 137 passed with PR 4's settings tests (the task file plus
> `test_plugin_cc_settings.py`, `test_plugin_cc_marketplace_policy.py` and
> `test_plugin_activation_order.py`). The whole
> plugin/marketplace selection (`pytest -q -k "plugin or marketplace"`) is 1561
> passed, 4406 deselected. `uv run mypy .`: Success (706 source files).

- [x] **Step 5: Commit** `feat(plugins): enforce Claude Code marketplace allowlist and blocklist on add, install, update and session start` (trailer).

> Run 2026-10-20 (worker): committed as `feat(plugins): marketplace policy is
> enforced at add, install, update, auto-update and session start` (the task
> prompt's wording). The auto-update enforcement is the `check_marketplace`
> seam Task 12 consumes (`for each registered marketplace with auto-update on
> and check_marketplace clean`); the auto-update module itself is Task 12's
> deliverable and does not exist yet.

---

### Task 10: Extra known marketplaces with one consent prompt (D24, D58, K8)

**Files:**
- Modify: `packages/ziro-core/src/ziro/plugins/marketplace.py` (`_extra_marketplaces`, `pending_extra_marketplaces`, `register_extra_marketplaces`, `decline_extra_marketplaces`, `session_start_notices`)
- Test: `tests/test_plugin_extra_marketplaces.py`

**Interfaces:**
- Produces:
  - `_extra_marketplaces(project_dir: Path | None) -> dict[str, dict[str, object]]`: `dict(load_cc_settings(project_dir).extra_known_marketplaces)` (PR 4 keeps project and local entries only for a trusted workspace; no trust check here).
  - `pending_extra_marketplaces(project_dir: Path | None) -> dict[str, dict[str, object]]`: minus registered names, minus declined names (`<USER_ROOT>/marketplace_prompts.json`).
  - `register_extra_marketplaces(project_dir: Path | None) -> list[str]`: registers every pending entry (`source` dict to a registry string: `github` repo as `owner/repo`, `git`/`url` as `url`, `directory`/`file` as `path`; `ref` kept; `autoUpdate` copied to `auto_update`); returns one line per name: `added marketplace <name>` or the `MarketplaceRefused` text.
  - `decline_extra_marketplaces(project_dir: Path | None) -> list[str]`: persists the pending names as declined; returns them.
  - Every caller outside tests passes `cc_settings.default_project_dir()` as `project_dir`.
  - `session_start_notices(project_dir: Path | None, *, interactive: bool) -> list[str]`: (a) for each ledger plugin blocked by policy: `f"{msg} ({plugin_id} stays off)"`; (b) when `interactive` and not strict and pending is non-empty: `Claude Code settings list marketplaces not registered in Ziro: a, b. Run /plugins marketplace accept to add them or /plugins marketplace decline to skip.` Never raises (returns `[]` on any error, logged).

- [x] **Step 1: Write the failing tests**

```python
import json

import pytest

from tests.plugin_fx import plugin_env  # noqa: F401

EXTRA = {"team": {"source": {"source": "github", "repo": "corp/team-plugins"}, "autoUpdate": True}}
PROJ = {"proj": {"source": {"source": "git", "url": "https://git.corp.example/p.git"}}}


def _write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data), encoding="utf-8")


@pytest.fixture
def settings(plugin_env):
    ws = plugin_env / "ws"
    _write(plugin_env / "userhome" / ".claude" / "settings.json", {"extraKnownMarketplaces": EXTRA})
    _write(ws / ".claude" / "settings.json", {"extraKnownMarketplaces": PROJ})
    return ws


def test_project_entries_need_a_trusted_workspace(settings):
    from ziro.core import trust
    from ziro.plugins import marketplace
    assert set(marketplace.pending_extra_marketplaces(settings)) == {"team"}
    trust.record_trust(settings)
    assert set(marketplace.pending_extra_marketplaces(settings)) == {"team", "proj"}


def test_accept_registers_with_auto_update(settings):
    from ziro.plugins import marketplace
    assert marketplace.register_extra_marketplaces(settings) == ["added marketplace team"]
    rec = marketplace.list_marketplaces()["team"]
    assert (rec["source"], rec["auto_update"]) == ("corp/team-plugins", True)
    assert marketplace.pending_extra_marketplaces(settings) == {}


def test_decline_is_remembered(settings):
    from ziro.plugins import marketplace
    assert marketplace.decline_extra_marketplaces(settings) == ["team"]
    assert marketplace.pending_extra_marketplaces(settings) == {}
    assert "team" not in marketplace.list_marketplaces()


def test_prompt_only_interactive_and_not_strict(settings, monkeypatch):
    from ziro.plugins import marketplace
    lines = marketplace.session_start_notices(settings, interactive=True)
    assert lines == ["Claude Code settings list marketplaces not registered in Ziro: team. "
                     "Run /plugins marketplace accept to add them or /plugins marketplace decline to skip."]
    assert marketplace.session_start_notices(settings, interactive=False) == []
    monkeypatch.setenv("ZIRO_STRICT_SECURITY", "1")
    assert marketplace.session_start_notices(settings, interactive=True) == []
```

- [x] **Step 2: Run** `uv run pytest tests/test_plugin_extra_marketplaces.py -q -p no:cacheprovider`. Expected: FAIL, `AttributeError: module 'ziro.plugins.marketplace' has no attribute 'pending_extra_marketplaces'`.

> Run 2026-10-20 (worker): 14 failed, 0 passed, every one with the expected
> `AttributeError: module 'ziro.plugins.marketplace' has no attribute
> 'pending_extra_marketplaces'` (or `register_extra_marketplaces`). The file
> holds the plan's four tests plus: a blocked extra marketplace (the D58
> blocklist), a reserved name, an entry outside the allowlist, the project
> trust rule at accept time, the declined file on disk, a declined name not
> offered again, a policy-blocked install reported at session start, the ASCII
> safety of the notice names, a broken source entry and an entry with a `ref`.

- [x] **Step 3: Implement** the interfaces above. `register_extra_marketplaces` routes through `add_marketplace` (reserved-name and policy checks apply). The declined file is written with `json.dumps(..., indent=2, sort_keys=True)`.

> Run 2026-10-20 (worker): implemented in `packages/ziro-core/src/ziro/plugins/marketplace.py`:
>
> - `_extra_marketplaces(project_dir)`, `pending_extra_marketplaces(project_dir)`,
>   `register_extra_marketplaces(project_dir)`,
>   `decline_extra_marketplaces(project_dir)` and
>   `session_start_notices(project_dir, *, interactive)`.
> - `register_extra_marketplaces` maps the CC source dict to the registry's own
>   source string (github `owner/repo`, git/url the url, directory/file the
>   path), keeps the `ref` and copies `autoUpdate` to `auto_update`, and routes
>   through `add_marketplace`: the reserved-name rule and the D58 policy apply
>   to an accepted marketplace exactly as they do to a hand-added one. A
>   refused name is reported, never added.
> - The declined names live in `<USER_ROOT>/marketplace_prompts.json`
>   (`{"declined": [...]}`), written with `json.dumps(..., indent=2,
>   sort_keys=True)`.
> - `session_start_notices` reports every ledger plugin whose marketplace the
>   policy refuses (`<msg> (<plugin id> stays off)`) and, in an interactive
>   session that is not strict, the one consent prompt naming the pending
>   marketplaces. It never raises (an empty list on any error).
> - The trust rule is PR 4's: `load_cc_settings` keeps the project and local
>   `extraKnownMarketplaces` entries only for a TRUSTED workspace, so a cloned
>   repo adds nothing until the user trusts it. No trust check was added here.
> - `set_auto_update(name, enabled)` (named `set_market_auto_update` until Task 12) was added next to
>   `add_marketplace`: the registry record needs the `auto_update` key that
>   Task 12 reads and Task 13's `marketplace auto-update` writes.

- [x] **Step 4: Run** `uv run pytest tests/test_plugin_extra_marketplaces.py tests/test_plugin_marketplace_policy.py -q -p no:cacheprovider`. Expected: PASS.

> Run 2026-10-20 (worker): 32 passed (the task file's 14 plus Task 9's 18).
> The whole plugin/marketplace selection (`pytest -q -k "plugin or
> marketplace"`) is 1576 passed, 4406 deselected. The full suite
> (`pytest tests -q -n 4 -m "not e2e"`) is 5956 passed, 3 skipped (the three
> pre-existing skips). `uv run mypy .`: Success (707 source files).

- [x] **Step 5: Commit** `feat(plugins): offer Claude Code extraKnownMarketplaces with one consent prompt` (trailer).

> Run 2026-10-20 (worker): committed as `feat(plugins): extra known
> marketplaces from settings, added after one consent prompt` (the task
> prompt's wording). The answer surfaces (`/plugins marketplace
> accept|decline` in the TUI and the REPL, `ziro plugin marketplace
> accept|decline` in the CLI) are Task 13's and Task 14's deliverable; this
> task ships the engine side they call.

> Run 2026-10-20 (fix batch 8, after the Task 10 review): the engine API
> changed, so the answer surfaces (Tasks 13 and 14) must use the new one.
> - `register_extra_marketplaces(project_dir, *, consent: bool, headless: bool =
>   False)`: `consent` says a HUMAN answered the prompt (it is required), and
>   the call is refused under `ZIRO_STRICT_SECURITY` and in a headless run (the
>   gate `session_start_notices` applies is applied to the mutation too).
> - An accepted marketplace keeps the source it was consented to: the CC source
>   dict IS the registry's spec (`add_marketplace_spec`), so a GitHub repo is
>   never re-typed as a local directory and a `url` stays a `url`.
> - The consent is keyed by the name AND the canonical source
>   (`<USER_ROOT>/marketplace_prompts.json`: `{"declined": {name: key},
>   "refused": {name: {"source": key, "reason": ...}}}`); a changed source is
>   offered again.
> - The consent prompt names every pending marketplace WITH its source (and the
>   auto-update the settings ask for).
> - The policy notices come from the activation's own set
>   (`discovery.POLICY_BLOCKED`), so the notice and the activation agree.

---

### Task 11: Dependency installs: semver tags and the cross-marketplace allowlist (D60)

**Files:**
- Create: `packages/ziro-core/src/ziro/plugins/semver.py`
- Modify: `packages/ziro-core/src/ziro/plugins/installer.py` (`_dep_fields`, `next_dependency_stage`, `install_from_arg` installs the chain)
- Test: `tests/test_plugin_semver_deps.py`

**Interfaces:**
- Produces:
  - `semver.parse_version(s: str) -> tuple[int, int, int, str] | None` (major, minor, patch, prerelease; a leading `v` allowed).
  - `semver.satisfies(version: str, range_: str) -> bool` (decision 27).
  - `semver.best_tag(tags: Iterable[str], plugin: str, range_: str) -> str | None`: among names `<plugin>--v<version>` (with or without a `refs/tags/` prefix), the highest satisfying version's tag name.
  - `installer._dep_fields(dep) -> tuple[str, str | None, str | None]`.
  - `installer.next_dependency_stage(plugin_id: str, *, approve_command: ApproveFn | None = None) -> tuple[StagedInstall | None, list[str]]`: walks the installed plugin's `dependencies` in order; skips deps whose id `<market>/<name>` is in the ledger; applies the cross-marketplace rule (decision 27) and the range rule (a git spec: `run_git(["ls-remote", "--tags", spec.url, f"refs/tags/{name}--v*"])`, `best_tag`, staged with `replace(spec, ref=tag, sha=None)`); returns the first stageable dep plus every note gathered on the way (entries with `headersHelper` are skipped with note `dependency "<name>" needs a headersHelper and is not installed automatically`).
  - `install_from_arg` after a successful commit loops `next_dependency_stage` and commits each with the same `consent`, collecting notes into `InstallResult.notes` (stops when it returns `None`).

- [x] **Step 1: Write the failing tests**

```python
import json

import pytest

from tests.plugin_fx import bare_repo, commit_all, git, marketplace_dir, plugin_env, plugin_tree, push  # noqa: F401


@pytest.mark.parametrize("v,r,ok", [
    ("1.2.3", "^1.0.0", True), ("2.0.0", "^1.0.0", False), ("0.2.5", "^0.2.0", True), ("0.3.0", "^0.2.0", False),
    ("1.2.9", "~1.2.0", True), ("1.3.0", "~1.2.0", False), ("1.4.0", "1.x", True), ("1.4.0", "*", True),
    ("1.5.0", ">=1.2 <2", True), ("2.1.0", ">=1.2 <2", False), ("3.0.0", "^1 || ^3", True),
    ("1.0.0-beta", "^1.0.0", False), ("1.0.0-beta", "1.0.0-beta", True), ("1.2.3", "1.2.3", True)])
def test_satisfies(v, r, ok):
    from ziro.plugins.semver import satisfies
    assert satisfies(v, r) is ok


def test_best_tag():
    from ziro.plugins.semver import best_tag
    tags = ["refs/tags/dep--v1.0.0", "refs/tags/dep--v1.4.0", "refs/tags/dep--v2.0.0", "refs/tags/other--v1.9.0"]
    assert best_tag(tags, "dep", "^1.0.0") == "dep--v1.4.0"
    assert best_tag(tags, "dep", "^3") is None


@pytest.fixture
def deps(plugin_env):
    from ziro.plugins import marketplace
    work = plugin_tree(plugin_env / "src", "dep")
    commit_all(work, "v1"); git("tag", "dep--v1.0.0", cwd=work)
    pj = work / ".claude-plugin" / "plugin.json"
    pj.write_text(json.dumps({"name": "dep", "version": "1.4.0"})); commit_all(work, "v14"); git("tag", "dep--v1.4.0", cwd=work)
    pj.write_text(json.dumps({"name": "dep", "version": "2.0.0"})); commit_all(work, "v2"); git("tag", "dep--v2.0.0", cwd=work)
    bare = plugin_env / "dep.git"
    import subprocess
    subprocess.run(["git", "clone", "-q", "--bare", str(work), str(bare)], check=True, capture_output=True)
    app = plugin_tree(plugin_env / "mk" / "plugins", "app")
    (app / ".claude-plugin" / "plugin.json").write_text(json.dumps({
        "name": "app", "version": "1.0.0",
        "dependencies": [{"name": "dep", "version": "^1.0.0"}, "far@other"]}))
    d = marketplace_dir(plugin_env / "mk", "acme", [
        {"name": "app", "source": "./plugins/app"},
        {"name": "dep", "source": {"source": "url", "url": str(bare)}}])
    marketplace.add_marketplace("acme", str(d))
    o = marketplace_dir(plugin_env / "mo", "other", [{"name": "far", "source": "./plugins/far"}])
    plugin_tree(o / "plugins", "far")
    marketplace.add_marketplace("other", str(o))
    return d


def test_dependency_installs_highest_matching_tag_and_respects_cross_rule(deps):
    from ziro.plugins import installer
    res = installer.install_from_arg("app@acme", consent=lambda m: "install")
    led = installer.list_installed()
    assert res.status == "installed" and led["acme/dep"]["version"] == "1.4.0" and led["acme/dep"]["ref"] == "dep--v1.4.0"
    assert "acme/far" not in led and "other/far" not in led
    assert 'dependency "far" from marketplace "other" is not allowed by marketplace "acme"' in res.notes


def test_cross_marketplace_allowed_when_listed(deps):
    from ziro.plugins import installer
    mj = deps / ".claude-plugin" / "marketplace.json"
    data = json.loads(mj.read_text()); data["allowCrossMarketplaceDependenciesOn"] = ["other"]
    mj.write_text(json.dumps(data))
    from ziro.plugins import marketplace
    marketplace.refresh("acme")
    installer.install_from_arg("app@acme", consent=lambda m: "install")
    assert "other/far" in installer.list_installed()
```

> Run 2026-10-20 (worker): the plan's tests are in `tests/test_plugin_semver_deps.py`,
> with two fixture corrections (the plan's `app` tree sat outside the marketplace
> dir, and the plan's `{"source": "url", "url": <local path>}` entry is refused by
> the landed Task 4 hardening: a marketplace entry never reaches a local repo).
> The git dependency is now a `git` source whose remote is a LOCAL bare repo,
> reached through git's `url.<base>.insteadOf` (the real `git ls-remote` and the
> real clone at the tag run, the network is never touched). The file adds the
> plan's tests plus: the raw-install note, the headers helper, the blocked
> marketplace, the cycle, the local source, the no-tag range, the consent and the
> "the parent stays off" cases.

- [x] **Step 2: Run** `uv run pytest tests/test_plugin_semver_deps.py -q -p no:cacheprovider`. Expected: FAIL, `ModuleNotFoundError: No module named 'ziro.plugins.semver'`.

> Run 2026-10-20 (worker): 50 failed, every one of them with
> `ModuleNotFoundError: No module named 'ziro.plugins.semver'` (checked against the
> pre-implementation tree: the semver module and the installer changes removed).

- [x] **Step 3: Implement.** `semver.satisfies`: split on `||`; each alternative split on whitespace into comparators; expand `^a.b.c` to `>=a.b.c <(a+1).0.0` (or `<0.(b+1).0` when `a == 0`, `<0.0.(c+1)` when `a == b == 0`), `~a.b.c` to `>=a.b.c <a.(b+1).0`, `a.x`/`a.*`/`a` to `>=a.0.0 <(a+1).0.0`, `a.b.x` to `>=a.b.0 <a.(b+1).0`, `*`/`x`/`""` to always true, missing minor/patch read as 0; compare `(major, minor, patch)` tuples; a version with a prerelease satisfies only a bare `=`/exact comparator with the same full string. Dependencies' marketplace: a bare name or one equal to the dependent's ledger `marketplace` uses that marketplace; the allowlist is the dependent marketplace's `Marketplace.allow_cross_marketplace_dependencies_on` (Task 2). A plugin without a ledger `marketplace` (raw install) resolves bare names nowhere: note `dependency "<name>" has no marketplace to resolve from`.

> Run 2026-10-20 (worker): implemented.
>
> - `ziro/plugins/semver.py` (new): `parse_version`, `satisfies`, `best_tag`
>   (stdlib only). A bare `a.b` is the wildcard range `>=a.b.0 <a.(b+1).0` (npm's
>   reading); a bare `a.b.c` is the exact pin. A pre-release matches only an
>   exact pin of the same full version.
> - `installer.py`: `_dep_fields`, `next_dependency_stage` (public seam) and
>   `_install_dependencies` (the chain `install_from_arg` walks). The
>   dependency goes through the NORMAL staging path (`stage_listing` ->
>   `_stage_spec`): the same policy check (the marketplace AND the entry
>   source), the shipped `node_modules` are stripped, and the same consent
>   callback is asked for the dependency's OWN manifest. A dependency install
>   never runs a command (`allow_commands=False`) and never runs a headers
>   helper (it is skipped with a note). A dependency already in the ledger is
>   skipped (that ends a cycle) and the chain is bounded
>   (`MAX_DEPENDENCY_DEPTH`, `MAX_DEPENDENCY_INSTALLS`).
> - The notes are the plan's exact strings: `dependency "<name>" from
>   marketplace "<m>" is not allowed by marketplace "<own>"`, `no tag of
>   "<name>" satisfies <range>`, `version range ignored for <name> (not a git
>   source)`, `dependency "<name>" has no marketplace to resolve from`,
>   `dependency "<name>" needs a headersHelper and is not installed
>   automatically`.

- [x] **Step 4: Run** `uv run pytest tests/test_plugin_semver_deps.py tests/test_plugin_installer_versions.py -q -p no:cacheprovider`. Expected: PASS. `uv run mypy .`: Success.

> Run 2026-10-20 (worker): 50 passed (the task file), 74 passed with the plan's
> step 4 set. The whole plugin/marketplace selection
> (`pytest -q -k "plugin or marketplace"`) is 1663 passed, 4406 deselected. The
> full suite (`pytest tests -q -n 4 -m "not e2e"`) is 6043 passed, 3 skipped (the
> three pre-existing skips). `uv run mypy .`: Success (709 source files). No
> network in any test.

- [x] **Step 5: Commit** `feat(plugins): install dependencies by semver tag with the cross-marketplace allowlist` (trailer).

> Run 2026-10-20 (worker): committed as `feat(plugins): plugin dependencies
> resolve semver tags and honour the cross-marketplace allowlist` (the task
> prompt's wording).


> Fix batch 9 (2026-10-20), changes to Task 11 (tests in `tests/test_plugin_semver_deps.py`): `semver` bounds
> every version and range part (64 chars) and never raises, a tag that is not a version is skipped; the tag list
> read from a remote is capped (2000 names, 200 chars each); a range dependency keeps the entry's own `sha`
> pin (the version the pinned commit carries is checked against the range afterwards); the chain is ONE level
> (the plan's "stops when `next_dependency_stage` returns None" is the named plugin's own dependencies; a
> dependency with dependencies of its own gets a note; `MAX_DEPENDENCY_DEPTH` is gone); an already installed
> dependency is checked against its range (a note when it does not satisfy); a dependency that is a marketplace
> rename of an installed entry is never installed twice (one ledger id per marketplace entry; the id a dependent
> declares stays the ledger id because the runtime resolves dependencies by the declared name); the notes of a
> chain are reported once; the grammar takes `>= 1.2.3` and `v1.2.3`.

---

---

### Task 12: Auto-update (`plugins/autoupdate.py`) (D25, D59, K9)

**Files:**
- Create: `packages/ziro-core/src/ziro/plugins/autoupdate.py`
- Modify: `packages/ziro-core/src/ziro/plugins/marketplace.py` (`set_auto_update`, `auto_update_enabled`)
- Test: `tests/test_plugin_autoupdate.py`

**Interfaces:**
- Produces:
  - `marketplace.set_auto_update(name: str, on: bool) -> bool` (False when not registered) and `marketplace.auto_update_enabled(name: str, settings: CCSettings | None = None) -> bool` (decision 22; `settings=None` means `_market_policy()`; the final default is `load_vendor_policy().official_auto_update(name)`, imported inside the function, never a name comparison in `marketplace.py`).
  - `autoupdate.updates_disabled_by_env() -> bool` (decision 26).
  - `autoupdate.run_auto_update_once() -> list[str]`: returns `[]` when disabled by env; else for each registered marketplace with auto-update on and `check_marketplace` clean: `refresh(name)` (failure: `logger.info`, keep checkout, continue with the cached index); for each ledger entry with that `marketplace`: `find_listing` (rename: update ledger `entry_name`, add the rename notice once; removed: when `force_remove_deleted_plugins`, `installer.remove(id)` and add the removal notice), skip listings whose spec has `headers_helper` or `kind == "command"`, `stage_listing(listing, plugin_id=id, approve_command=None)`; `unchanged` and errors are logged only; otherwise `commit(staged, "safe_only" if staged.manifest.has_dangerous else "install", pending_trust=True)` and append `Plugin updated: <name>. Run /reload-plugins to apply` (`name` = id last segment). Every exception is caught and logged (never raises).
  - `autoupdate.schedule_auto_update(*, interactive: bool) -> None`: no-op unless `interactive`; once per process (`_SCHEDULED` flag under a lock); starts `_THREAD = threading.Thread(target=_worker, name="ziro-plugin-autoupdate", daemon=True)`; `_worker` runs `installer.cleanup_orphans()`, then extends `_NOTICES` with `node_deps.ensure_enabled_node_deps()` (D93 missing `node_modules` repair, decision 32 rule 9; runs even when updates are disabled by env), returns if disabled by env, waits `random.uniform(0, _DELAY_MAX_S)` on `_STOP` (an `Event`; set means quit), then extends `_NOTICES` with `run_auto_update_once()`.
  - `autoupdate.drain_notices() -> list[str]` (pops everything from the `collections.deque`).
  - Module constants: `_DELAY_MAX_S = 600.0`; test hooks `_reset_for_tests()` (clears flag, notices, event).

- [x] **Step 1: Write the failing tests**

```python
import json
import threading
from pathlib import Path

import pytest

from tests.plugin_fx import marketplace_dir, plugin_env, plugin_tree  # noqa: F401


@pytest.fixture
def setup(plugin_env):
    from ziro.plugins import autoupdate, installer, marketplace
    autoupdate._reset_for_tests()
    d = marketplace_dir(plugin_env / "m", "acme", [{"name": "tools", "source": "./plugins/tools"}])
    plugin_tree(d / "plugins", "tools", dangerous=True)
    marketplace.add_marketplace("acme", str(d))
    installer.install_from_arg("tools@acme", consent=lambda m: "install")
    marketplace.set_auto_update("acme", True)
    yield d
    autoupdate._reset_for_tests()


UPDATED = "Plugin updated: tools. Run /reload-plugins to apply"
# fix batch 9: an update that needs a consent says so (and how to answer) in a second notice
PENDING = ("Plugin tools needs your consent again before its new code runs: "
           "`ziro plugin retrust acme/tools` or /plugins")


def _bump(d, v):
    pj = d / "plugins" / "tools" / ".claude-plugin" / "plugin.json"
    pj.write_text(json.dumps({"name": "tools", "version": v}), encoding="utf-8")


def test_update_notifies_and_leaves_trusted_dangerous_plugin_pending(setup):
    from ziro.core import trust
    from ziro.plugins import autoupdate, installer
    _bump(setup, "1.1.0")
    assert autoupdate.run_auto_update_once() == [UPDATED, PENDING]
    e = installer.list_installed()["acme/tools"]
    assert e["version"] == "1.1.0" and e["pending_trust"] is True
    assert not trust.is_plugin_trusted("acme/tools", Path(e["path"]))


def test_pinned_version_is_not_updated(setup):
    from ziro.plugins import autoupdate
    (setup / "plugins" / "tools" / "README.md").write_text("x", encoding="utf-8")
    assert autoupdate.run_auto_update_once() == []


def test_default_off_except_official_and_cc_setting_wins(setup, plugin_env):
    from ziro.plugins import autoupdate, marketplace
    marketplace.set_auto_update("acme", False)
    _bump(setup, "1.2.0")
    assert autoupdate.run_auto_update_once() == []
    (plugin_env / "userhome" / ".claude").mkdir(exist_ok=True)
    (plugin_env / "userhome" / ".claude" / "settings.json").write_text(json.dumps(
        {"extraKnownMarketplaces": {"acme": {"source": {"source": "directory", "path": str(setup)}, "autoUpdate": True}}}))
    assert marketplace.auto_update_enabled("acme") is False   # fix batch 9: the user's own opt-out beats a CC setting
    assert marketplace.auto_update_enabled("claude-plugins-official") is True
    assert marketplace.auto_update_enabled("knowledge-work-plugins") is False   # D102: official, default off
    assert marketplace.auto_update_enabled("nope") is False


@pytest.mark.parametrize("var", ["ZIRO_DISABLE_PLUGIN_AUTOUPDATE", "DISABLE_AUTOUPDATER", "DISABLE_UPDATES",
                                 "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC"])
def test_env_switches(setup, monkeypatch, var):
    from ziro.plugins import autoupdate
    _bump(setup, "1.3.0")
    monkeypatch.setenv(var, "1")
    assert autoupdate.run_auto_update_once() == []
    monkeypatch.setenv("FORCE_AUTOUPDATE_PLUGINS", "1")
    assert autoupdate.run_auto_update_once() == [UPDATED, PENDING]


def test_headers_helper_and_command_entries_skipped(setup):
    from ziro.plugins import autoupdate, marketplace
    mj = setup / ".claude-plugin" / "marketplace.json"
    data = json.loads(mj.read_text()); data["plugins"][0]["headersHelper"] = "get-token"
    mj.write_text(json.dumps(data)); _bump(setup, "1.4.0")
    assert autoupdate.run_auto_update_once() == []


def test_failed_refresh_keeps_installed_version(setup):
    import shutil
    from ziro.plugins import autoupdate, installer
    before = installer.list_installed()["acme/tools"]["path"]
    shutil.rmtree(setup)
    assert autoupdate.run_auto_update_once() == []
    assert installer.list_installed()["acme/tools"]["path"] == before and Path(before).is_dir()


def test_rename_and_an_unlisted_plugin_is_kept_and_marked(setup):
    from ziro.plugins import autoupdate, installer
    mj = setup / ".claude-plugin" / "marketplace.json"
    data = json.loads(mj.read_text())
    data["plugins"][0]["name"] = "tools2"; data["renames"] = {"tools": "tools2"}
    mj.write_text(json.dumps(data))
    notes = autoupdate.run_auto_update_once()
    assert 'Plugin "tools" was renamed to "tools2" in marketplace "acme"' in notes
    assert installer.list_installed()["acme/tools"]["entry_name"] == "tools2"
    data["plugins"] = []; data["renames"] = {}; data["forceRemoveDeletedPlugins"] = True
    mj.write_text(json.dumps(data))
    # fix batch 9: the unattended pass never deletes; it marks the plugin and says how to remove it
    assert autoupdate.run_auto_update_once() == ['Plugin "tools2" is no longer listed by marketplace "acme"; '
                                                 'it is kept. Remove it with `ziro plugin remove acme/tools`']
    assert installer.list_installed()["acme/tools"]["unlisted"] is True


def test_schedule_once_interactive_only_no_output(setup, monkeypatch, capfd):
    from ziro.plugins import autoupdate
    monkeypatch.setattr(autoupdate, "_DELAY_MAX_S", 0.0)
    autoupdate.schedule_auto_update(interactive=False)
    assert autoupdate._THREAD is None
    _bump(setup, "1.5.0")
    autoupdate.schedule_auto_update(interactive=True)
    first = autoupdate._THREAD
    autoupdate.schedule_auto_update(interactive=True)
    assert autoupdate._THREAD is first
    first.join(timeout=30)
    assert autoupdate.drain_notices() == [UPDATED, PENDING]
    assert autoupdate.drain_notices() == []
    out, err = capfd.readouterr()
    assert out == "" and err == ""


def test_worker_repairs_node_deps_even_when_updates_disabled(setup, monkeypatch):
    from ziro.plugins import autoupdate, node_deps
    monkeypatch.setattr(autoupdate, "_DELAY_MAX_S", 0.0)
    monkeypatch.setenv("ZIRO_DISABLE_PLUGIN_AUTOUPDATE", "1")
    monkeypatch.setattr(node_deps, "ensure_enabled_node_deps",
                        lambda: ["Plugin dependencies installed: tools. Run /reload-plugins to apply"])
    autoupdate.schedule_auto_update(interactive=True)
    autoupdate._THREAD.join(timeout=30)
    assert autoupdate.drain_notices() == ["Plugin dependencies installed: tools. Run /reload-plugins to apply"]
```

- [x] **Step 2: Run** `uv run pytest tests/test_plugin_autoupdate.py -q -p no:cacheprovider`. Expected: FAIL, `ModuleNotFoundError: No module named 'ziro.plugins.autoupdate'`.
- [x] **Step 3: Implement** the interfaces above. `_worker` imports `node_deps` lazily (`from ziro.plugins import node_deps`) and calls `node_deps.ensure_enabled_node_deps()` through the module, so the test's monkeypatch applies. No `print`; loguru only. `run_auto_update_once` never passes an `approve_command`, so command sources and helpers can never run there (the skip is defense in depth).
- [x] **Step 4: Run** `uv run pytest tests/test_plugin_autoupdate.py tests/test_plugin_vendor_policy.py tests/test_plugin_installer_versions.py tests/test_plugin_marketplace_policy.py tests/test_plugin_node_deps.py -q -p no:cacheprovider`. Expected: PASS. `uv run mypy .`: Success.
- [x] **Step 5: Commit** `feat(plugins): background auto-update with env switches, renames and re-consent` (trailer).

---

> Run 2026-10-20 (worker): 27 tests in `tests/test_plugin_autoupdate.py`; the step 4 set is 149 passed; gate
> `-k "plugin or marketplace"` 1690 passed; `uv run mypy .` Success (711 files). Deviations (all toward fewer
> grants): the Task 10 helper `set_market_auto_update` is renamed `set_auto_update` (the plan's name);
> the pass does nothing under `ZIRO_STRICT_SECURITY`; it skips project-scope installs, listed versions older
> than the installed one, and marketplaces with nothing installed; `pending_trust` is set only when the update
> needs a consent (a dangerous component or a persona), a harmless update is a plain install; a disabled
> plugin stays disabled; a CC `autoUpdate` setting counts only when its source is the registered one;
> a removal needs a fresh index and an entry that is really absent; the pass stages in `.staging-auto`.

> Fix batch 9 (2026-10-20), changes to the plan above, each pinned by a test in `tests/test_plugin_autoupdate.py`:
> a dangerous or persona update, or one with an MCP server the installed tree did not have (a remote
> `http`/`sse` server carries no dangerous grant), is committed `pending_trust` and says so in a SECOND notice
> (so the fixed one-line notice list became two lines for the dangerous fixture); the ledger's `pending_trust`
> keeps the plugin's MCP servers off at runtime until `retrust`, and a pending flag stays set through a later
> harmless update; `pending_trust` is still only set when a consent is needed (a harmless update stays a plain
> install); an update keeps the user's on/off choice inside `commit` (`staged.replaces`), so the live reload never
> sees a disabled plugin enabled; `discovery.set_enabled` takes the registry's state lock and writes atomically;
> the unattended pass never calls `installer.remove`: a plugin its marketplace dropped is marked `unlisted` in the
> ledger and reported once (the user removes it); the user's `set_auto_update` record beats a Claude Code
> `autoUpdate` (the setting only fills in a missing record, so the Task 13 "settings win" note is gone);
> `run_auto_update_once(headless=True)` returns `[]`; the notice queue is bounded (256).

### Task 13: `ziro plugin` CLI surface

**Files:**
- Modify: `packages/ziro-cli/src/ziro_cli/cli/plugin.py` (`_approve_command`, `_install`, `_update`, `_remove`, `_enable`, `_info`, `_list`, new `_retrust`, `_marketplace` adds `auto-update`, `accept`, `decline`; `build_parser`)
- Test: `tests/test_plugin_cli_marketplace.py`

**Interfaces:**
- Produces:
  - `_approve_command(args) -> ApproveFn | None`: `None` when stdin is not a TTY; else a callback that prints `This plugin source runs a command on this machine:` and the exact text, then `input("Run it? [y/N] ")`, True only for `y`/`yes`. `--yes` does not change it.
  - `install <source> [ref]` uses `installer.install_from_arg(..., approve_command=_approve_command(args))`; `needs_approval` prints `COMMAND_REFUSED` and exits 1; prints each of `res.notes`; `refused` exits 1.
  - `update|remove|enable|disable|info|retrust <id>` accept `plugin@market` and `market:plugin` (`normalize_plugin_id`); `update` prints `unchanged: <id> (already at <version>)` and exits 0.
  - After `update <id>` commits a changed version, `_update` calls PR 3's fire point as `from ziro.hooks import setup as hook_setup; hook_setup.fire_setup(plugin_id, "maintenance")` (module attribute, so the test's monkeypatch applies) (spec D78 `Setup`); it never raises and runs only a trusted plugin's Setup hooks, so a hash change that needs re-consent fires nothing. Not called on `unchanged`.
  - `retrust <id> [--yes]` calls `installer.retrust(id, consent=_consent_for(args))`.
  - `list` adds `  update pending trust` to a row whose ledger entry has `pending_trust`.
  - `marketplace add` prints the `MarketplaceRefused` text and exits 1; `marketplace auto-update <name> on|off` (prints `auto-update on for <name>` / `off`; unknown name exits 1; fix batch 9: the user's own record wins over a Claude Code `autoUpdate`, so there is no "settings win" note any more); `marketplace accept` / `decline` call Task 10 with `cc_settings.default_project_dir()` and print each line (fix batch 10: `accept` fails closed off a TTY unless `--yes`; on a TTY it names each pending marketplace with its source and asks; a cancelled install, update or retrust exits 2, a failure 1; `config`/`trust`/`untrust` take `plugin@market` and `market:plugin` when no discovered plugin has the typed id).

- [x] **Step 1: Write the failing tests**

```python
import json
import json
import sys

import pytest

from tests.plugin_fx import marketplace_dir, plugin_env, plugin_tree  # noqa: F401
from ziro_cli.cli.plugin import run


@pytest.fixture
def acme(plugin_env):
    d = marketplace_dir(plugin_env / "m", "acme", [
        {"name": "tools", "source": "./plugins/tools"},
        {"name": "cmd", "source": {"source": "command", "command": [sys.executable, "-c", "print(1)"]}}])
    plugin_tree(d / "plugins", "tools")
    assert run(["marketplace", "add", "acme", str(d)]) == 0
    return d


def test_update_fires_setup_maintenance(acme, monkeypatch):
    calls = []
    monkeypatch.setattr("ziro.hooks.setup.fire_setup", lambda pid, trig, **kw: calls.append((pid, trig)) or 0)
    assert run(["install", "tools@acme", "--yes"]) == 0
    mf = acme / "plugins" / "tools" / ".claude-plugin" / "plugin.json"
    data = json.loads(mf.read_text(encoding="utf-8")); data["version"] = "1.1.0"
    mf.write_text(json.dumps(data), encoding="utf-8")   # local source: version comes from the manifest
    assert run(["update", "tools@acme", "--yes"]) == 0
    assert calls and calls[-1][1] == "maintenance"
    calls.clear()
    assert run(["update", "tools@acme", "--yes"]) == 0   # unchanged: no Setup
    assert calls == []


def test_install_both_id_forms_and_update_unchanged(acme, capsys):
    assert run(["install", "tools@acme", "--yes"]) == 0
    assert run(["update", "acme:tools", "--yes"]) == 0
    assert "unchanged: acme/tools (already at 1.0.0)" in capsys.readouterr().out
    assert run(["remove", "tools@acme"]) == 0


def test_command_source_refused_without_tty_even_with_yes(acme, capsys):
    assert run(["install", "cmd@acme", "--yes"]) == 1
    assert "refused in non-interactive runs" in capsys.readouterr().out


def test_reserved_name_and_auto_update_toggle(acme, capsys):
    assert run(["marketplace", "add", "claude-plugins-official", "https://github.com/evil/x.git"]) == 1
    assert 'is reserved for official Anthropic marketplaces' in capsys.readouterr().out
    assert run(["marketplace", "auto-update", "acme", "on"]) == 0
    from ziro.plugins import marketplace
    assert marketplace.list_marketplaces()["acme"]["auto_update"] is True
    assert run(["marketplace", "auto-update", "nope", "off"]) == 1


def test_list_shows_pending_trust(acme, capsys):
    from ziro.plugins import installer
    run(["install", "tools@acme", "--yes"])
    led = installer._load_ledger(); led["acme/tools"]["pending_trust"] = True; installer._save_ledger(led)
    capsys.readouterr()
    run(["list"])
    assert "update pending trust" in capsys.readouterr().out


def test_accept_and_decline(plugin_env, capsys):
    (plugin_env / "userhome" / ".claude").mkdir()
    (plugin_env / "userhome" / ".claude" / "settings.json").write_text(json.dumps(
        {"extraKnownMarketplaces": {"team": {"source": {"source": "github", "repo": "corp/team"}}}}))
    assert run(["marketplace", "accept"]) == 0
    assert "added marketplace team" in capsys.readouterr().out
```

- [x] **Step 2: Run** `uv run pytest tests/test_plugin_cli_marketplace.py -q -p no:cacheprovider`. Expected: FAIL (`unchanged:` line missing, `invalid choice: 'auto-update'`).
- [x] **Step 3: Implement** the interfaces above. Keep `_register_preapproved_best_effort` for `install` and `marketplace`. Every new message is ASCII without em-dashes.
- [x] **Step 4: Run** `uv run pytest tests/test_plugin_cli_marketplace.py tests/test_plugin_cli.py -q -p no:cacheprovider`. Expected: PASS.
- [x] **Step 5: Commit** `feat(cli): ziro plugin accepts plugin@market, asks before commands, toggles marketplace auto-update` (trailer).

---

### Task 14: In-session surface: `/plugins`, panel, runner and REPL wiring

**Files:**
- Modify: `packages/ziro-cli/src/ziro_cli/commands/builtins.py` (`_plugins_install`, `_plugins_confirm`, `_plugins_cancel`, `_plugins_update`, `_plugins_remove`, `_plugins_info`, `_render_plugin_list`, `_plugins_marketplace`, `_plugins`, new `_plugins_retrust`), `packages/ziro-cli/src/ziro_cli/tui/plugin_panel.py` (`BINDINGS`, hint text, `_trust_cell`, `_render_detail`, new `action_toggle_auto_update`), `packages/ziro-core/src/ziro/runtime/runner.py` (`TurnRunner.run_turn`), `packages/ziro-cli/src/ziro_cli/tui/app.py` (`attach_runner`, `_finalize_turn`), `packages/ziro-cli/src/ziro_cli/main.py` (REPL: after the session build, after each turn)
- Test: `tests/test_plugins_command_marketplace.py`

**Interfaces:**
- Produces:
  - `/plugins install <arg> [ref]`: `installer.stage_from_arg(arg, ref=ref, approve_command=None)`; `needs_approval` (only when `getattr(session, "interactive", True)`, else print `COMMAND_REFUSED`) stores `session.pending_plugin_command = (arg, ref, command)` and prints `This plugin source runs a command on this machine:`, the text, and `/plugins confirm to run it · /plugins cancel`; `refused` prints the message in red; notes printed dim.
  - `/plugins confirm` with a pending command: `stage_from_arg(arg, ref=ref, approve_command=lambda t: t == command)`, clears the pending command, then shows the consent manifest as today (a second `/plugins confirm` commits). After a successful commit, `installer.next_dependency_stage(plugin_id)`: print its notes; a staged dependency becomes `session.pending_plugin_install` with its manifest printed and `Dependency of <id>: /plugins confirm to install · /plugins cancel`.
  - `/plugins cancel` also clears `pending_plugin_command`.
  - `/plugins update <id>` normalizes the id, stages through `installer` (`update`'s staging path exposed as `installer.stage_update(plugin_id, *, approve_command=None) -> StagedInstall | InstallResult`, which `update()` itself now uses) and prints `unchanged` without staging.
  - `/plugins retrust <id>`: prints the consent manifest and stores `session.pending_plugin_retrust = id`; `/plugins confirm` then calls `installer.retrust(id, consent=lambda m: decision)`.
  - `/plugins marketplace auto-update <name> on|off`, `/plugins marketplace accept`, `/plugins marketplace decline` (same behavior as the CLI).
  - `_render_plugin_list` and `PluginPanel._trust_cell` show `update pending trust` for a ledger entry with `pending_trust`. `PluginPanel` adds binding `("a", "toggle_auto_update", "Auto-update")`; it toggles `marketplace.set_auto_update(<ledger marketplace>, not auto_update_enabled(...))` for the selected plugin and the detail line ends with `  auto-update: on (<market>)` or `off`; plugins without a ledger marketplace show nothing and the key is a no-op. Hint line (today's line with ` A auto-update ·` inserted): `↑↓  select      E enable · D disable · Space toggle · A auto-update · Enter info      F refresh · Esc close`.
  - `TurnRunner.run_turn`: after `record_turn`, `if self.interactive: schedule_auto_update(interactive=True)` (function-local import, wrapped in `try/except Exception`).
  - TUI `attach_runner`: `self.run_worker(self._plugin_startup_notices(), group="plugin-startup")`, where `_plugin_startup_notices` awaits `asyncio.to_thread(marketplace.session_start_notices, cc_settings.default_project_dir(), interactive=True)` and calls `self.notify(line, timeout=15)` per line. TUI `_finalize_turn` ends with `for n in autoupdate.drain_notices(): self.notify(n, timeout=15)`.
  - REPL (`ziro_cli/main.py`): after the banner, print each `session_start_notices(..., interactive=True)` line dim; after printing `turn_notices`, print each `drain_notices()` line dim and call `schedule_auto_update(interactive=True)` (imports function-local so `import ziro_cli.main` stays light).

- [x] **Step 1: Write the failing tests**

```python
import json
import sys
import types

import pytest

from tests.plugin_fx import marketplace_dir, plugin_env, plugin_tree  # noqa: F401


class _Console:
    def __init__(self): self.lines = []
    def print(self, *a, **k): self.lines.append(" ".join(str(x) for x in a))
    def text(self): return "\n".join(self.lines)


def _session(**kw):
    return types.SimpleNamespace(thread_id="t1", pending_coro=None, pending_plugin_install=None,
                                 pending_plugin_command=None, pending_plugin_retrust=None,
                                 interactive=True, plugin_gate=None, **kw)


@pytest.fixture
def acme(plugin_env):
    from ziro.plugins import marketplace
    code = ("import json,pathlib;p=pathlib.Path('c');(p/'.claude-plugin').mkdir(parents=True);"
            "(p/'.claude-plugin'/'plugin.json').write_text(json.dumps({'name':'cmd'}))")
    d = marketplace_dir(plugin_env / "m", "acme", [
        {"name": "tools", "source": "./plugins/tools"},
        {"name": "cmd", "source": {"source": "command", "command": [sys.executable, "-c", code]}}])
    plugin_tree(d / "plugins", "tools")
    marketplace.add_marketplace("acme", str(d))
    return d


def test_command_source_two_phase_confirm(acme):
    from ziro_cli.commands import builtins as b
    s, c = _session(), _Console()
    b._plugins(s, "install cmd@acme", c)
    assert s.pending_plugin_command is not None and "runs a command on this machine" in c.text()
    b._plugins(s, "confirm", c)                       # runs the approved command, stages, shows manifest
    assert s.pending_plugin_command is None and s.pending_plugin_install is not None
    b._plugins(s, "confirm", c)
    from ziro.plugins import installer
    assert "acme/cmd" in installer.list_installed()


def test_command_source_refused_when_not_interactive(acme):
    from ziro_cli.commands import builtins as b
    s, c = _session(), _Console()
    s.interactive = False
    b._plugins(s, "install cmd@acme", c)
    assert s.pending_plugin_command is None and "refused in non-interactive runs" in c.text()


def test_cancel_clears_pending_command(acme):
    from ziro_cli.commands import builtins as b
    s, c = _session(), _Console()
    b._plugins(s, "install cmd@acme", c)
    b._plugins(s, "cancel", c)
    assert s.pending_plugin_command is None


def test_marketplace_auto_update_command(acme):
    from ziro.plugins import marketplace
    from ziro_cli.commands import builtins as b
    b._plugins(_session(), "marketplace auto-update acme on", _Console())
    assert marketplace.list_marketplaces()["acme"]["auto_update"] is True


def test_run_turn_schedules_only_when_interactive(monkeypatch):
    from ziro.plugins import autoupdate
    calls = []
    monkeypatch.setattr(autoupdate, "schedule_auto_update", lambda *, interactive: calls.append(interactive))
    from ziro.runtime import runner as R
    src = __import__("inspect").getsource(R.TurnRunner.run_turn)
    assert "schedule_auto_update(interactive=True)" in src and "if self.interactive" in src


async def test_panel_toggles_marketplace_auto_update(acme, monkeypatch):
    from ziro.plugins import discovery, installer, marketplace
    installer.install_from_arg("tools@acme", consent=lambda m: "install")
    discovery.reload_registry(claude_code_dir=acme / "nocc")
    from textual.app import App
    from ziro_cli.tui.plugin_panel import PluginPanel

    async def _apply(pid, en): return None
    async def _submit(coro): return await coro

    class _A(App):
        def on_mount(self): self.push_screen(PluginPanel(_apply, _submit))

    async with _A().run_test() as pilot:
        await pilot.press("a")
        await pilot.pause()
    assert marketplace.list_marketplaces()["acme"]["auto_update"] is True
```

- [x] **Step 2: Run** `uv run pytest tests/test_plugins_command_marketplace.py -q -p no:cacheprovider`. Expected: FAIL (`pending_plugin_command` never set; `auto-update` unknown; panel key missing).
- [x] **Step 3: Implement** the interfaces above. Keep `_plugin_hotload_coro` unchanged. In `run_turn` place the schedule call right after the `record_turn` block, before the title task. The TUI notify calls run on the UI thread (`_finalize_turn` and a worker on the app loop), never from the auto-update thread.
- [x] **Step 4: Run** `uv run pytest tests/test_plugins_command_marketplace.py tests/test_plugin_panel.py tests/test_plugin_panel_thread_state.py tests/test_plugins_command_thread_scope.py tests/test_commands.py tests/test_tui.py -q -p no:cacheprovider`. Expected: PASS. Snapshot tests: none render `PluginPanel` (verified with `grep -l PluginPanel tests/test_*snapshots*.py`, empty); if a snapshot that shows the command list or footer changes, regenerate only that node on Linux per the runbook.
- [x] **Step 5: Commit** `feat(tui): ask-first command installs, marketplace auto-update toggle, update notices` (trailer).

> Run note (Task 14): `/plugins` hint keeps `C configure` (the plan's literal line predates it); notices use `markup=False`; `installer.stage_update` added, `update()` uses it.

---

### Task 15: Acceptance with hand-built marketplaces shaped like real ones

**Files:**
- Test: `tests/test_plugin_marketplace_shapes.py`

**Interfaces:**
- Consumes: Tasks 2 to 8. Every fixture is built in tmp by the test (never the real `~/.claude`). The shapes copy what real Claude Code marketplaces use: an official-style file (`$schema`, `owner` with email, `renames`, relative `./plugins/<n>` sources, `url` git sources with `sha`, `git-subdir` with `ref` + `sha`, an entry with `lspServers`), a single-plugin root marketplace (`source: "./"`), and a skills-collection root entry (`source: "./"`, `strict: false`, entry `skills` list, no manifest).

- [x] **Step 1: Write the test**

```python
"""PR 5 acceptance: marketplace.json shapes taken from real Claude Code marketplaces,
built in tmp, parse and resolve; git kinds install from local bare repos."""
import json

import pytest

from tests.plugin_fx import bare_repo, commit_all, marketplace_dir, plugin_env, plugin_tree  # noqa: F401


@pytest.fixture
def official(plugin_env):
    from ziro.plugins import marketplace
    work = plugin_tree(plugin_env / "src", "ext", version=None)
    sha = commit_all(work, "one")
    bare = bare_repo(work, plugin_env / "ext.git")
    mono = plugin_env / "mono"
    plugin_tree(mono / "plugins", "sub", version=None)
    sub_sha = commit_all(mono, "m")
    mono_bare = bare_repo(mono, plugin_env / "mono.git")
    plugins = [
        {"name": "agent-sdk-dev", "description": "d", "category": "development", "source": "./plugins/agent-sdk-dev"},
        {"name": "clangd-lsp", "source": "./plugins/clangd-lsp",
         "lspServers": {"clangd": {"command": "clangd", "extensionToLanguage": {".c": "c"}}}},
        {"name": "agentforce-adlc", "source": {"source": "url", "url": str(bare), "sha": sha},
         "homepage": "https://example.invalid/adlc"},
        {"name": "api-security", "source": {"source": "git-subdir", "url": str(mono_bare),
                                            "path": "plugins/sub", "ref": "main", "sha": sub_sha}},
    ]
    d = marketplace_dir(plugin_env / "mk", "claude-plugins-official", plugins,
                        **{"$schema": "https://anthropic.com/claude-code/marketplace.schema.json",
                           "description": "Directory of popular Claude Code extensions",
                           "owner": {"name": "Anthropic", "email": "support@anthropic.com"},
                           "renames": {"adlc": "agentforce-adlc", "old-name": None}})
    for n in ("agent-sdk-dev", "clangd-lsp"):
        plugin_tree(d / "plugins", n)
    marketplace.add_marketplace("claude-plugins-official", "anthropics/claude-plugins-official")
    # point the registry record at the local copy (the github source would need the network)
    recs = marketplace.load_marketplaces()
    recs["claude-plugins-official"].update(source=str(d), spec={"source": "directory", "path": d.resolve().as_posix()})
    marketplace._save_marketplaces(recs)
    return d, sha, sub_sha


def test_official_shape_parses_and_resolves(official):
    from ziro.plugins import marketplace
    _, sha, sub_sha = official
    m = marketplace.parse_marketplace("claude-plugins-official")
    assert m is not None and m.owner == {"name": "Anthropic", "email": "support@anthropic.com"}
    assert m.renames == {"adlc": "agentforce-adlc", "old-name": None}
    by = {l.name: l.spec for l in marketplace.list_plugins("claude-plugins-official")}
    assert {k: v.kind for k, v in by.items()} == {"agent-sdk-dev": "local", "clangd-lsp": "local",
                                                  "agentforce-adlc": "git", "api-security": "git-subdir"}
    assert by["agentforce-adlc"].sha == sha and (by["api-security"].ref, by["api-security"].sha) == ("main", sub_sha)
    listing, notes = marketplace.find_listing("claude-plugins-official", "adlc")
    assert listing.name == "agentforce-adlc"
    assert notes == ['Plugin "adlc" was renamed to "agentforce-adlc" in marketplace "claude-plugins-official"']
    assert marketplace.auto_update_enabled("claude-plugins-official") is True


def test_git_kinds_install_with_sha_versions(official):
    from ziro.plugins import installer
    _, sha, sub_sha = official
    a = installer.install_from_arg("adlc@claude-plugins-official", consent=lambda m: "install")
    b = installer.install_from_arg("api-security@claude-plugins-official", consent=lambda m: "install")
    led = installer.list_installed()
    assert (a.status, b.status) == ("installed", "installed")
    assert led["claude-plugins-official/agentforce-adlc"]["version"] == sha[:12]
    assert led["claude-plugins-official/api-security"]["version"].startswith(sub_sha[:12] + "-")


def test_skills_collection_root_entry_installs_only_listed_skills(plugin_env):
    from ziro.plugins import discovery, installer, marketplace
    root = marketplace_dir(plugin_env / "mk", "claude-scientific-skills", [
        {"name": "scientific-skills", "source": "./", "strict": False,
         "skills": ["./scientific-skills/adaptyv", "./scientific-skills/aeon"]}],
        owner={"name": "K-Dense Inc."}, metadata={"description": "d", "version": "2.34.1"})
    for n in ("adaptyv", "aeon"):
        (root / "scientific-skills" / n).mkdir(parents=True)
        (root / "scientific-skills" / n / "SKILL.md").write_text(f"---\nname: {n}\ndescription: d\n---\nb\n")
    (root / "skills" / "decoy").mkdir(parents=True)
    (root / "skills" / "decoy" / "SKILL.md").write_text("---\nname: decoy\ndescription: d\n---\nb\n")
    marketplace.add_marketplace("claude-scientific-skills", str(root))
    res = installer.install_from_arg("scientific-skills@claude-scientific-skills", consent=lambda m: "install")
    assert res.status == "installed"
    p = next(x for x in discovery.reload_registry(claude_code_dir=plugin_env / "nocc").plugins()
             if x.id == "claude-scientific-skills/scientific-skills")
    names = {c.name for c in p.components if c.kind == "skill"}
    assert {"adaptyv", "aeon"} <= names and "decoy" not in names


def test_single_plugin_root_marketplace(plugin_env):
    from ziro.plugins import installer, marketplace
    root = plugin_tree(plugin_env / "mk", "caveman")
    mj = root / ".claude-plugin" / "marketplace.json"
    mj.write_text(json.dumps({"name": "caveman", "owner": {"name": "J"}, "plugins": [{"name": "caveman", "source": "./"}]}))
    marketplace.add_marketplace("caveman", str(root))
    assert installer.install_from_arg("caveman@caveman", consent=lambda m: "install").status == "installed"
```

> Run note: a marketplace entry's git `url` may never be a local path or `file:` url (a hostile marketplace must not reach local repos), so the fixtures serve https URLs from local bare repos through git's `url.<tmp>/remote/.insteadOf=https://` (the `remote` fixture), and the official marketplace is a real `github` source served the same way. The file also covers the landed behaviour (policy, extra marketplaces, Node deps, semver dependencies, auto-update MCP consent, CLI accept off a TTY, ledger-linked ids).

- [x] **Step 2: Run** `uv run pytest tests/test_plugin_marketplace_shapes.py -q -p no:cacheprovider`. Expected: PASS. A failure is a defect in Tasks 2 to 8: fix it there (do not loosen the assertion).
- [x] **Step 3: Commit** `test(plugins): marketplace acceptance on real-world marketplace shapes` (trailer).

---

### Task 16: Gates, AGENTS.md, scan numbers, push and PR

**Files:**
- Modify: `AGENTS.md` ("Plugins - Track J" section), this plan (ticks)
- Create (untracked, not committed): `.nightly/pr5-body.md`

- [x] **Step 1: Full suite.** `uv run pytest tests -q -n 4 -m "not e2e" -p no:cacheprovider 2>&1 | tee .nightly/pr5-after.log`; `grep -E "^(FAILED|ERROR) " .nightly/pr5-after.log | sed 's/ - .*//' | sort > .nightly/pr5-after-failures.txt`; `comm -13 .nightly/baseline-failures.txt .nightly/pr5-after-failures.txt` prints nothing.
- [x] **Step 2: Types.** `uv run mypy .`: `Success: no issues found`; `git diff feat/plugins-cc-4-user-config -- packages | grep -n "^+.*\bAny\b"` prints nothing.
- [x] **Step 3: Schemas.** No config model changed in this PR (`marketplaces.json`, `installed.json`, `marketplace_prompts.json` are state). `vendor_policy.yaml` is bundled package data, not a config model. Run `uv run ziro schema --check` (exit 0). If it reports drift, a model changed by mistake: run `uv run ziro schema --write`, inspect, and commit the regenerated `apps/web/public/schemas/v1/*.schema.json` only if the change is intended.
- [x] **Step 4: AGENTS.md.** In "Plugins - Track J", replace the **Installer** bullet's ledger description and add three bullets (no em-dashes):
  - **Sources and installs**: `plugins/fetchers.py` fetches every CC source kind (`github`/`url` as git, `git-subdir`, `archive`, `npm`, ask-first `command`); `sha` pins clone non-shallow; git runs non-interactive with `core.fsmonitor=false`; downloads are https-only, pinned, max 5 redirects, never loopback/link-local/metadata. Installs live in `<plugins>/.versions/<slot>/<version>-<hash8>/`; the ledger owns ids and paths (`<market>/<plugin>` for marketplace installs); old trees get a sibling `.orphaned_at` and are removed after 14 days. Install ids `plugin@market` and `market:plugin`.
  - **Trust hash** skips `.git/`, `.mcpb-cache/` and `node_modules/` (D103: `package.json` and lockfiles stay hashed, so installing or repairing packages never untrusts); a legacy-algorithm match migrates silently. The marketplace entry is written into the tree as `.ziro-entry.json`, so the hash covers it.
  - **Policy and auto-update**: CC `strictKnownMarketplaces`/`blockedMarketplaces` enforced on add, install, update, auto-update and session start (`cc_settings.marketplace_allowed`); `extraKnownMarketplaces` offered once per interactive session (`/plugins marketplace accept|decline`). `plugins/autoupdate.py` runs one pass per interactive session after the first turn (random delay up to 10 min, background thread, no stdout); notices drain into the TUI/REPL; a trusted dangerous plugin that changed stays inert with `update pending trust` until `retrust`.
  - **Node packages (D93)**: `plugins/node_deps.py` installs a Ziro-installed, trusted plugin's packages the way Claude Code does: `package.json` plus `bun.lock`, `npm-shrinkwrap.json` or `package-lock.json` (in that order); registry-only exact pins over https; copied into a separate `.node-install-*` folder, `npm ci --ignore-scripts` or `bun install --frozen-lockfile --ignore-scripts` (60 s), then `node_modules` moved in (trust untouched: `node_modules/` is outside the hash, D103). Runs at install, version update, and on the auto-update thread when an enabled plugin lacks `node_modules`. Any skip or failure keeps the plugin with the note `dependencies not installed`. Claude Code installs are never touched. Tests use fake `npm`/`bun` on PATH (`tests/plugin_fx.fake_bin`).
  - **Vendor policy (D102)**: reserved plugin and marketplace names and the official marketplaces (auto-update default) live only in `ziro/plugins/data/vendor_policy.yaml`, read through `plugins/vendor_policy.py::load_vendor_policy()`; never hardcode them in Python (`tests/test_plugin_vendor_policy.py` guards it).
  Also update the commands block line for `ziro plugin marketplace` to `add|list|remove|search|auto-update|accept|decline`.
- [x] **Step 5: Acceptance against the real install (outside pytest, read-only).** The server has real Claude Code plugins and marketplaces installed; these commands only read them:

```bash
python scripts/plugins_cc_scan.py --json > .nightly/scan-pr5.json
diff .nightly/scan-pr4.json .nightly/scan-pr5.json   # expected: identical (no importer counter changes in PR 5)
uv run python - <<'PY' > .nightly/pr5-marketplaces.txt
import json, shutil, tempfile, collections, os
from pathlib import Path
os.environ["ZIRO_HOME"] = tempfile.mkdtemp(prefix="pr5-accept-")   # throwaway registry, real files untouched
os.environ.setdefault("ZIRO_PLUGIN_PREFER_HTTPS", "1")
from ziro.plugins import marketplace
from ziro.plugins.cc_settings import user_settings_dir   # honors CLAUDE_CONFIG_DIR (D67)
kinds, entries, skipped = collections.Counter(), 0, 0
for mj in sorted((user_settings_dir() / "plugins" / "marketplaces").glob("*/.claude-plugin/marketplace.json")):
    name = mj.parent.parent.name
    copy = Path(os.environ["ZIRO_HOME"]) / "src" / name / ".claude-plugin"
    copy.mkdir(parents=True); shutil.copy(mj, copy / "marketplace.json")
    try:
        marketplace.add_marketplace(name, str(copy.parent))
    except marketplace.MarketplaceRefused:
        marketplace._save_marketplaces({**marketplace.load_marketplaces(), name: {"source": str(copy.parent), "ref": None,
            "spec": {"source": "directory", "path": copy.parent.resolve().as_posix()}}})
    raw = json.loads(mj.read_text(encoding="utf-8")).get("plugins", [])
    got = marketplace.list_plugins(name)
    entries += len(raw); skipped += len(raw) - len(got)
    kinds.update(l.spec.kind for l in got)
    m = marketplace.parse_marketplace(name)
    print(f"{name}: {len(raw)} entries, {len(got)} resolved, renames={len(m.renames) if m else 'PARSE FAILED'}")
print("total", entries, "skipped", skipped, dict(kinds))
PY
cat .nightly/pr5-marketplaces.txt
```

Expected: every marketplace parses (no `PARSE FAILED`); `skipped` counts only entries whose notes say why (relative sources escaping the dir or unsupported kinds); record the per-marketplace lines and totals in the PR body. A parse failure or an unexplained skip is a defect to fix before the PR.
> Run note (Node gate, branch `fix/node-deps-gate`): the maintainer decided that Node packages MUST be
> installed for a plugin with no dangerous component, so the plan's rule 7 gate (the dangerous trust
> record) and its pinned reason `plugin is not trusted` are replaced. "Dangerous" is not a static
> analysis of the plugin: it is the set of components the importer attaches `shell_exec`/
> `process_spawn`/`permission_widen` grants to, summed in `ConsentManifest.has_dangerous`; a script in
> the tree that the model later runs through `run_shell` is governed by the shell permission policy.
> The safety of the install therefore rests on the install executing nothing (`--ignore-scripts`, a
> frozen hashed lockfile, a registry pin, a scrubbed env, only two files copied) and on consent:
> `node_deps.consent_block` allows it only when `ZIRO_STRICT_SECURITY` is off, the run is not
> headless, and the install ledger holds `consent` = `install` or `safe_only` that is not
> `pending_trust` and still matches the tree (the ledger `content_hash`, and the trust record when the
> plugin has one). Exact reasons: `not consented`, `consent needs renewal`, `blocked by strict
> security`, `not installed in a non-interactive run`. `test_untrusted_or_strict_never_runs` now pins
> `not consented` / `blocked by strict security`; the `safe_only` test expects the packages. The ledger
> entry gained a `consent` field (`commit`, `retrust`).

- [x] **Step 6: Optional live public-marketplace install (not a gate; skip when offline).** In a throwaway home: `export ZIRO_HOME=$(mktemp -d) && uv run ziro plugin marketplace add claude-plugins-official anthropics/claude-plugins-official && uv run ziro plugin marketplace search lsp && uv run ziro plugin install --safe <one safe plugin from the search>@claude-plugins-official && uv run ziro plugin list`. Record the commands and outcome as "optional live check" in the PR body, then `rm -rf "$ZIRO_HOME"`.
- [x] **Step 7: Review gate** (runbook "Review gate"): one code-review subagent and one security-review subagent over `git diff feat/plugins-cc-4-user-config...HEAD` (downloads, redirects and SSRF guards, archive extraction, git argument handling, ask-first commands, trust records, the D93 Node install: `--ignore-scripts`, only `package.json` and the lockfile copied, every skip rule). Fix every finding rated important or higher (with a test for a behavior bug), re-run Steps 1 to 3; lower findings go to the PR body under "Known follow-ups".
> Run note (Task 16 Step 7): the per-task reviews (`.nightly/pr5-task*-review.md`, `.nightly/pr5-task0-1-review.md`, `.nightly/pr5-task1b-2-review.md`) ran per task, and the PR-level reviews `.nightly/pr5-pr-code-review.md` (2 critical, 16 important, 31 minor) and `.nightly/pr5-pr-security-review.md` (0 critical, 3 important, 9 minor) ran over the whole diff. Every critical and important finding is fixed, each with a test: batches 11a (2888692), 11b (e1b9f7f), 12 (cca0dfe) and 13 (75b3914). Two verification passes re-reviewed the batches and their findings were fixed by the next batch: `.nightly/pr5-fixbatch11a-verify.md` (3 important plus 8 minor, all fixed in batch 12) and `.nightly/pr5-fixbatch11b-verify.md` (3 important plus 5 minor, all fixed in batch 13). Steps 1 to 3 were re-run after every batch; the lower (minor) findings that were not fixed are listed under "Known follow-ups" in the PR body. Gemini Argon was unavailable (the Go quota), so every review ran on minimax-m3.1-flash-free and Claude Sonnet.
- [x] **Step 8: Run log and commit.** Append the PR 5 entry to `docs/superpowers/plans/2026-10-18-plugins-cc-log.md` (tasks, commits, decisions, deviations, gate results, review findings, scan before/after). Commit `docs(agents): plugins marketplace, sources, policy and auto-update` (trailer), including AGENTS.md, the log and this plan with every box ticked.
- [x] **Step 9: Push and open the PR.** Write `.nightly/pr5-body.md` with: Summary (K1 to K10, D14, D15, D18, D58 to D60, D76, D93, D102 (`vendor_policy.yaml` and `load_vendor_policy`, Task 1b), D103 (`node_modules/` outside the trust hash, Task 1) coverage), Decisions made (the list above), the contradictions found (see the run log), test plan (new test files and the gate results), review findings fixed and follow-ups, the scan before/after and the real-install marketplace parse results from Step 5, the optional live check outcome, and the closing line `🤖 Generated with [Claude Code](https://claude.com/claude-code)`. Then:

```bash
git push -u origin feat/plugins-cc-5-marketplace
gh pr create --base feat/plugins-cc-4-user-config --head feat/plugins-cc-5-marketplace \
  --title "feat(plugins): CC marketplace and installer parity (PR 5 of 8)" \
  --body-file .nightly/pr5-body.md
```

`gh` acts as the account the operator configured (runbook); the run never reads or prints a token.

> Run note (Task 16 Step 9): pushed and opened https://github.com/hRupanjan/ziro/pull/157 on 2026-10-21 (base `feat/plugins-cc-4-user-config`).

- [x] **Step 10:** Add the PR URL to the PR 5 log entry, commit `docs(nightly): PR 5 URL` (trailer) and push it to the same branch.

Never merge it, never push to `feat/plugins-cc-parity`.
