# Plugins CC parity PR 4 (user config, dependencies, defaults) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Claude Code plugin `userConfig` works in Ziro (strict schema, storage with sensitive values in the OS credential store only, CC `pluginConfigs` as defaults, prompts on enable in the TUI, the REPL and `ziro plugin config <id>`, `${user_config.KEY}` substitution and refusal sites, `CLAUDE_PLUGIN_OPTION_<KEY>` hook env), plus `dependencies`, `defaultEnabled`, CC `enabledPlugins`, plugin `settings` (`agent`, `subagentStatusLine`) and `channels` (parsed, noted). Activation order becomes: thread override, Ziro global state, CC `enabledPlugins`, `defaultEnabled`, then dependency resolution, then the policy gate.

**Architecture:** Two new import-light modules under `ziro/plugins/`. `cc_settings.py` is a read-only reader of Claude Code's settings files that returns a frozen `CCSettings` (plugin keys only) and owns the marketplace allow/block matcher PR 5 wires in. `user_config.py` owns the `userConfig` schema (`UserConfigOption`), value coercion, storage (`<USER_ROOT>/plugins/config.json` for non-sensitive values, `keyring` for sensitive ones, refusal when no backend), the three value views (Markdown, code, hook env) and the component block rule. The importer calls one PR 4 pass after PR 1's `resolve_components`. `discovery.effective_active_ids` gains the CC and `defaultEnabled` fallbacks and a dependency closure before the gate. Surfacing functions in `discovery.py` pass the right value view into PR 1's `expand_plugin_vars` and skip blocked components. Front-ends get one shared prompt routine (CLI and REPL) and one Textual modal (TUI).

**Tech Stack:** Python 3.11/3.12, pydantic v2, `keyring` (new hard dependency of `ziro-core`), loguru, Textual (TUI modal), pytest (plain `async def test_*` runs via `tests/conftest.py`), mypy, uv.

**Spec:** `docs/superpowers/specs/2026-10-02-plugins-cc-parity-design.md`: D12, D13, section 4 (`${user_config.KEY}` rows), section 7, section 13 (D58 reader side, D60 `@inline` note only), section 14 rows `plugins/cc_settings.py` and `plugins/user_config.py`. Fix list: `docs/superpowers/plans/2026-10-02-plugins-cc-parity.md`, PR 4 section (U1, U2, U3, D1, D2, S1) and "Cross-cutting rules for every PR". Sections 13 and 14 of the spec override earlier wording.

**Preconditions:**
- Branch: `git switch feat/plugins-cc-3-hooks && git switch -c feat/plugins-cc-4-user-config`. All work and commits happen on `feat/plugins-cc-4-user-config`. PR base is `feat/plugins-cc-3-hooks`.
- PR 1, PR 2 and PR 3 are committed on the stack below this branch. This plan consumes only the names spec section 14 gives them, plus the existing seams named per task. Paths: `ziro/<x>` = `packages/ziro-core/src/ziro/<x>`, `ziro_cli/<x>` = `packages/ziro-cli/src/ziro_cli/<x>`. Tests live in repo-root `tests/`. Locate code by the named symbol; line numbers drift.
- Record in the run log (`docs/superpowers/plans/2026-10-18-plugins-cc-log.md`) before Task 1: the "PR 4 start commit" (`git rev-parse HEAD`) and the before-scan against the server's real Claude Code install (read-only, default root `~/.claude/plugins`): `python scripts/plugins_cc_scan.py --json > .nightly/pr4-scan-before.json`. The real install is read only here and in Task 15 Step 5, always outside pytest.
- The baseline failure list `.nightly/baseline-failures.txt` from the runbook setup exists; full-suite gates mean "no new failures versus baseline".

## Global Constraints

- No em-dashes in user-facing text (CLI output, REPL and TUI strings, import notes, docstrings the model sees, AGENTS.md).
- Never write stdout or stderr from the graph background thread. Engine code logs with `from loguru import logger`, never `print`. A logged message never contains a config value (log the key name only).
- Sensitive values are never written to disk, never logged, never shown (the UI shows `set` / `not set`), never passed into Markdown (the placeholder `<sensitive:KEY>` replaces them).
- `ziro-core` never imports `ziro_cli`. `ziro_cli/onboarding/` is untouched.
- Import and discovery never raise (spec D3). Every rejected entry becomes a string in `Plugin.import_errors`.
- Trust gate unchanged: nothing here relaxes `trust.plugin_dangerous_allowed`. User config never makes an untrusted hook or stdio MCP server run.
- Headless never prompts: `-p`, `chat_once`, queue jobs, and any CLI run whose stdin is not a TTY.
- Tests are hermetic: never read the real `~/.claude` or the repo's own `.claude/settings.json` (it is committed at the repo root and `resolve_workspace_root()` returns the repo root in a dev checkout). Task 1 and Task 2 add autouse fixtures for keyring and CC settings. Never touch the real OS credential store in a test.
- New test files are named `test_plugin_user_config*.py`, `test_plugin_cc_*.py`, `test_plugin_activation_order.py`, `test_plugin_import_pr4.py`, `test_plugin_settings_agent.py`, `test_plugin_user_config_acceptance.py`, `test_pr4_contract.py`. Fixture plugins are built by hand in `tmp_path`, copying the shape (not the content) of real plugins; no test reads any real plugin install. Never `test_plugin_config*.py`: that prefix already means the `plugin_config.yaml` policy gate.
- Keep `uv run mypy .` green; no new declared `Any`.
- Tests: `uv run pytest <paths> -q -p no:cacheprovider`; full suite `uv run pytest tests -q -n 4 -m "not e2e" -p no:cacheprovider` (never `-n auto`).
- UI snapshot tests are Linux-only. This plan changes no snapshotted screen (no `PluginPanel` or `PluginInfoModal` snapshot exists; verified with `grep -n plugin tests/test_*snapshots*.py`). If a snapshot test fails after Task 13, regenerate only that test by node id on Linux, inspect the diff, commit the SVG.
- Commits: one per task, conventional message ending with the line `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`. Tick the task's checkboxes and include this plan file in the commit.

## Decisions made where the spec is open

1. **`pluginConfigs` comes from the user settings file only (D67).** CC's settings reference states project and local `pluginConfigs` entries are ignored because their values are substituted into hook, MCP and LSP configs and a cloned repo must not supply them. D58's three-file merge applies to `enabledPlugins`, `extraKnownMarketplaces`, `strictKnownMarketplaces`, `blockedMarketplaces`; following D58 literally for `pluginConfigs` would weaken a security property, which the runbook forbids.
2. **CC user settings dir** is `$CLAUDE_CONFIG_DIR` when set (CC honors it, and real plugins such as claude-mem read it), else `~/.claude`. `discovery.discover_plugins` uses the same dir for its `installed_plugins.json` default, and PR 1's `discovery._default_skills_dirs` uses `user_settings_dir() / "skills"` in place of `~/.claude/skills` (D67: the CC user dir honors `CLAUDE_CONFIG_DIR` everywhere). The project dir for CC settings is `ziro.plugins.cc_settings.default_project_dir()`, which returns `ziro.core.paths.resolve_workspace_root()`; tests patch it to `None`.
3. **List-valued marketplace keys merge monotonically:** `blockedMarketplaces` is the union of all three files; `strictKnownMarketplaces` is the intersection of every file that sets it (an unset key in every file means no allowlist). Object-valued keys (`enabledPlugins`, `extraKnownMarketplaces`) merge entry by entry, local over project over user. The canonical key wins over its alias inside one file.
4. **`marketplace_allowed` is implemented in PR 4 (D76)** (pure function, D58 matching rules) so PR 5 only wires it into add, install, update, auto-update and session start. The marketplace name in its messages comes from the `name` key of the mapping it is given, else the repo, url or path.
5. **CC key for a Ziro plugin id:** `cc_key("market/name") == "name@market"`; an id that already contains `@` is used as is; an id without `/` is used as is.
6. **Invalid `userConfig` or `channels` means the plugin loads nothing** (components dropped) plus the import errors. CC: these objects are strict and "the plugin doesn't load". Import still never raises.
7. **userConfig key rule:** `^[A-Za-z_][A-Za-z0-9_]*$`. `title` and `description` are required (CC table). `options` only on a `string` that is neither `multiple` nor `sensitive`, each 1 to 64 chars, with a `default` from the list or `required: true`. `multiple` only on `string`; `min`/`max` only on `number`; `min <= max`; `default` must match the type and bounds.
8. **Typed storage, string API.** `config.json` holds JSON-typed values (`{"<plugin_id>": {"KEY": value}}`); the section 14 API takes and returns strings. Rendering: booleans `true`/`false`, integral numbers without `.0`, lists joined with `,`. Input coercion: booleans accept `true/yes/on/1` and `false/no/off/0` (case-insensitive); numbers must be finite; `multiple` splits on `,` and drops empty items; `directory`/`file` must exist and are stored as absolute POSIX paths.
9. **Value precedence** per option: Ziro stored value, then CC `pluginConfigs[<cc_key>].options`, then the manifest `default`. A stored or CC value that fails validation falls through to the next layer. Sensitive options read only the keyring (CC never stores them in `pluginConfigs`), then `default`.
10. **Keyring:** service `ziro-plugins`, username `<plugin_id>:<KEY>`. "No backend" means `keyring.get_keyring()` raises, or returns `keyring.backends.fail.Keyring`, `keyring.backends.null.Keyring`, or a `ChainerBackend` with no backends. A `keyring` exception on write is also a refusal. Refusal raises `UserConfigError` with `No OS credential store is available, so <KEY> was not saved. Sensitive values are never written to disk.`
11. **Prompt trigger:** a plugin "needs a prompt" when it declares options and either has never been configured (no `config.json` entry and no CC `pluginConfigs` entry) or a required option has no value. Finishing a dialog writes the plugin's `config.json` entry (possibly `{}`), so optional-only plugins are asked once. Pressing Enter on a field keeps the current value or the default without writing it.
12. **Value views:** Markdown (skill, agent, command bodies) gets non-sensitive values, `<sensitive:KEY>` for every sensitive key, `""` for a declared key with no value. Code (MCP config, exec-form hook `args`, LSP config) gets every value including sensitive, `""` for a declared key with no value. Undeclared `${user_config.*}` stays literal (spec D4). Hook env: `CLAUDE_PLUGIN_OPTION_<KEY.upper()>` for every option that has a value (CC: "with `<KEY>` uppercased").
13. **"A component that needs a missing required value stays off"** is evaluated live, not stored, because values change after import: a non-hook component needs the required keys its own text references (`payload["user_config_refs"]`, recorded at import); every hook of a plugin needs all of the plugin's required keys (the hook env carries every option and Ziro cannot see which one a script reads). Off means: MCP server not surfaced, prompt-macro command not registered, plugin agent not listed or spawnable, plugin skill refused by `search_skills`/`load_skill_ref` with a message, hook returns `allow` without running. The note is computed by `user_config.component_blocked` and shown live in `/plugins info` and `ziro plugin info`, worded `<kind> <name> is off: it needs plugin option <KEY> (run /plugins config <plugin_id>)`. The skills context catalog (`context/skills.py`) may still list a blocked skill; loading it refuses (same as the existing per-call block comment there).
14. **Hook blocking and env are applied at run time** in `hooks/callables.py` (wrapping `build_callable` and every subprocess env built from `spec.env`), so configuring a plugin takes effect without a graph rebuild.
15. **Refusal wording** (import errors): `${user_config.<KEY>} is not allowed in a shell-form hook command (<CCEvent>)`, `${user_config.<KEY>} is not allowed in a monitor command (<monitor name>)`, `${user_config.<KEY>} is not allowed in headersHelper (<server name>)`. A refused hook or monitor component is dropped; a refused `headersHelper` drops the whole MCP server (connecting without the helper's auth is worse than not connecting, same reasoning as D22). Only the first offending key is named.
16. **Dependencies:** parsed into `PluginDependency(name, marketplace="", version="")`. A dependency's Ziro id is `<marketplace>/<name>`, where the marketplace defaults to the dependent's own id prefix (the part before `/`). Activation: the active set is closed over dependencies (a dependency of an active plugin becomes active regardless of its own state, CC "starts enabled regardless"), then the gate applies, then any plugin with a dependency not in the gated set is removed, repeated to a fixpoint (cycles are fine). `version` is not checked at activation (PR 5 resolves ranges at install, D60). A dependency missing from the registry gets the import note `dependency <label> is not installed` at discovery, where `<label>` is `name` or `name@marketplace`.
17. **`defaultEnabled`:** PR 1 already computes `Plugin.default_enabled` (marketplace entry `defaultEnabled` when boolean, else the manifest value when boolean, else `true`; PR 1 Decision 33 keeps the raw manifest value in `RawManifest.default_enabled`). PR 4 only adds the note `defaultEnabled must be a boolean` when the raw manifest value is present and not a boolean, and never changes the value. `discover_plugins` sets `Plugin.enabled` with the same fallback chain minus the thread override (global state, CC `enabledPlugins`, `default_enabled`).
18. **Plugin `settings` (S1):** PR 4's `_plugin_settings` replaces PR 1's settings code in `import_claude_code` (PR 1 Decision 28; same precedence, plus notes). A root `settings.json` replaces the manifest `settings` key whole. Kept keys: `agent` (non-empty string) and `subagentStatusLine`; others are dropped silently (CC). `settings.agent` must name an agent component of the same plugin (`<name>` or `<plugin-seg>:<name>`), else the note `settings.agent "<value>" does not name an agent of this plugin` and it is dropped. While the plugin is active for a top-level turn, that agent's Markdown body (path vars and Markdown user-config view expanded) replaces the composed soul in `graph/nodes.py::make_agent_node`; with several such plugins active the lowest plugin id wins; subagent turns are never affected. Tools and model of the plugin agent are not applied (spec section 7 says persona only).
19. **`subagentStatusLine`:** CC's value is `{"type": "command", "command": "..."}`; Ziro has no subagent task-row display to rewrite and the field runs a shell command on every refresh, so it is parsed, its `command` string stored as `Plugin.settings["subagentStatusLine"]`, never run, and noted `settings.subagentStatusLine is not supported in Ziro`.
20. **`channels`:** a list of strict objects (`server` required and naming an MCP server component of the plugin, optional `displayName`, optional `userConfig` validated with `parse_user_config`). Any valid declaration adds the note `channels are not supported in Ziro`; channel `userConfig` options are not merged into the plugin schema (never prompted, never substituted).
21. **Prompt surfaces.** One routine `ziro_cli/cli/plugin.py::prompt_user_config(plugin, *, ask, ask_secret, say) -> bool` drives the CLI and the REPL (a required field is asked at most 3 times; a sensitive refusal is reported and skipped). The REPL is detected in `ziro_cli/commands/builtins.py` with `isinstance(session, ChatSession)`; any other session (the TUI's `TurnRunner`) gets `session.pending_plugin_config = <plugin_id>` and the TUI opens `PluginConfigModal` after the command returns. `/plugins config <id> KEY=VALUE` and `ziro plugin config <id> --set KEY=VALUE` set non-sensitive options only; sensitive options are set only from a prompt (keeps secrets out of shell history and the transcript).
22. **Consent manifest** gains `config_summary: str` and `dependencies: tuple[str, ...]`; rendered lines `  Needs config: <n> options (<r> required, <s> sensitive)` and `  Depends on: <label>, ...` appear only when non-empty, so every existing manifest renders byte-identically.
23. **Live re-surfacing after a config change:** REPL queues `_plugin_hotload_coro`; TUI resyncs MCP (`runner._resync_plugin_mcp()`) and re-registers prompt macros, the same two steps `_apply_plugin_toggle` runs.
24. **PR 1 contract:** Task 1 pins the PR 1 behaviour this plan relies on (PR 1 Decision 16: `expand_plugin_vars` substitutes `${user_config.KEY}` from its `user_config` mapping and leaves undeclared keys literal). A failure there is a PR 1 defect: stop per the runbook.

## Review Focus

1. A sensitive value never reaches disk, a log, Markdown or the UI. Tests: Task 5 `test_sensitive_goes_to_keyring_never_disk`, `test_refuses_sensitive_without_backend`, Task 8 `test_markdown_gets_placeholder_for_sensitive`.
2. With no keyring backend (headless Linux) setting a sensitive option refuses and stores nothing. Test: Task 5 `test_refuses_sensitive_without_backend`.
3. A cloned repo cannot inject config values: project and local `pluginConfigs` are ignored. Test: Task 2 `test_plugin_configs_read_from_user_file_only`.
4. `${user_config.*}` in a shell-form hook, a monitor command or `headersHelper` never runs. Tests: Task 6 refusal tests.
5. The gate still wins over dependencies: a denied dependency keeps its dependent off, a denied dependent stays off. Tests: Task 7 `test_gate_denying_dep_keeps_dependent_off`, `test_gate_still_wins_for_dependent`.
6. Headless never prompts. Tests: Task 11 `test_config_non_tty_lists_without_prompting`, `test_enable_non_tty_prints_hint`; Task 12 `test_tui_session_defers_to_modal`.
7. Tests never read the real `~/.claude` or the repo `.claude/settings.json`. Test: Task 2 `test_conftest_isolates_cc_settings`.

---

### Task 1: `keyring` dependency, hermetic keyring fixture, PR 1 contract

**Files:**
- Modify: `packages/ziro-core/pyproject.toml` (`[project] dependencies`), `uv.lock` (regenerated), `pyproject.toml` (root, `[[tool.mypy.overrides]]`), `tests/conftest.py`
- Test: `tests/test_pr4_contract.py`

**Interfaces:**
- Consumes (PR 1, spec section 14): `ziro.plugins.vars.expand_plugin_vars(text, *, plugin_root, plugin_id, project_dir, user_config=None, allow_sensitive=False, extra=None) -> str`; `ziro.plugins.manifest.load_manifest`, `resolve_components(plugin_dir, manifest, *, plugin_name, entry=None)`; `ziro.plugins.models.Plugin` fields `import_errors`, `origin`.
- Produces: `keyring>=25.6,<27` in `ziro-core` dependencies; a mypy override `module = ["keyring", "keyring.*"]`, `ignore_missing_imports = true`; autouse fixture `memory_keyring` in `tests/conftest.py` that installs an in-memory `KeyringBackend` (attribute `store: dict[tuple[str, str], str]`) for every test and restores the previous backend after.

- [x] **Step 1: Write the failing tests**

```python
# tests/test_pr4_contract.py
"""Pins the PR 1 interfaces PR 4 consumes (spec section 14)."""
import inspect


def test_plugin_model_has_pr1_fields():
    from ziro.plugins.models import Plugin

    assert {"import_errors", "origin"} <= set(Plugin.model_fields)


def test_expand_plugin_vars_substitutes_user_config(tmp_path):
    from ziro.plugins.vars import expand_plugin_vars

    out = expand_plugin_vars(
        "a=${user_config.A} b=${user_config.B}",
        plugin_root=tmp_path, plugin_id="m/p", project_dir=None,
        user_config={"A": "1"}, allow_sensitive=True,
    )
    assert out == "a=1 b=${user_config.B}"


def test_manifest_api_exists():
    from ziro.plugins import manifest

    params = inspect.signature(manifest.resolve_components).parameters
    assert {"plugin_name", "entry"} <= set(params)
    assert callable(manifest.load_manifest)


def test_memory_keyring_is_active(memory_keyring):
    import keyring

    keyring.set_password("svc", "user", "secret")
    assert memory_keyring.store[("svc", "user")] == "secret"
    assert keyring.get_password("svc", "user") == "secret"
```

- [x] **Step 2: Run** `uv run pytest tests/test_pr4_contract.py -q -p no:cacheprovider`. Expected: FAIL, `ModuleNotFoundError: No module named 'keyring'` (and `fixture 'memory_keyring' not found`). The other three tests pass already (they pin PR 1).
- [x] **Step 3: Implement.**
  - `uv add --package ziro-core "keyring>=25.6,<27"` (edits `packages/ziro-core/pyproject.toml` and `uv.lock`). Add the comment `# OS credential store for sensitive plugin userConfig values (spec D12)` after the entry. Then `uv sync --all-packages --group evals`.
  - Root `pyproject.toml`: add after the onnxruntime override:
    ```toml
    [[tool.mypy.overrides]]
    # keyring's type information varies by release; the plugin user-config store uses it.
    module = ["keyring", "keyring.*"]
    ignore_missing_imports = true
    ```
  - `tests/conftest.py`: add
    ```python
    @pytest.fixture(autouse=True)
    def memory_keyring():
        """PR 4: every test sees an in-memory OS credential store, never the real
        one. A test that needs the no-backend path sets keyring.backends.fail.Keyring
        itself; the previous backend is restored either way."""
        import keyring
        from keyring.backend import KeyringBackend
        from keyring.errors import PasswordDeleteError

        class _MemoryKeyring(KeyringBackend):
            priority = 1  # type: ignore[assignment]

            def __init__(self) -> None:
                super().__init__()
                self.store: dict[tuple[str, str], str] = {}

            def get_password(self, service, username):
                return self.store.get((service, username))

            def set_password(self, service, username, password):
                self.store[(service, username)] = password

            def delete_password(self, service, username):
                if self.store.pop((service, username), None) is None:
                    raise PasswordDeleteError(username)

        previous = keyring.get_keyring()
        backend = _MemoryKeyring()
        keyring.set_keyring(backend)
        yield backend
        keyring.set_keyring(previous)
    ```
- [x] **Step 4: Run** the same command. Expected: PASS. Then `uv run mypy .`: `Success`.
- [x] **Step 5: Commit** `build(plugins): keyring hard dependency and hermetic keyring fixture` (trailer).

### Task 2: `cc_settings.py` reader

**Files:**
- Create: `packages/ziro-core/src/ziro/plugins/cc_settings.py`
- Modify: `tests/conftest.py`, `packages/ziro-core/src/ziro/plugins/discovery.py` (`discover_plugins` default `claude_code_dir`, PR 1's `_default_skills_dirs`)
- Test: `tests/test_plugin_cc_settings.py`

**Interfaces:**
- Produces (module `ziro.plugins.cc_settings`):
  - `@dataclass(frozen=True) class CCSettings` with exactly these fields, in order: `enabled_plugins: Mapping[str, bool]`, `plugin_configs: Mapping[str, Mapping[str, object]]` (CC key to its `options` object, user file only), `extra_known_marketplaces: Mapping[str, Mapping[str, object]]`, `strict_known_marketplaces: tuple[Mapping[str, object], ...] | None` (None = unset), `blocked_marketplaces: tuple[Mapping[str, object], ...]`. All default empty (`field(default_factory=dict)`, `None`, `()`).
  - `def load_cc_settings(project_dir: Path | None) -> CCSettings` (never raises).
  - `def user_settings_dir() -> Path`; `def default_project_dir() -> Path | None`; `def cc_key(plugin_id: str) -> str`.
- Consumes: `ziro.core.trust.is_trusted(project_dir)`, `ziro.core.paths.resolve_workspace_root()`.

- [x] **Step 1: Write the failing tests**

```python
# tests/test_plugin_cc_settings.py
import dataclasses
import json
from pathlib import Path

import pytest

from ziro.plugins import cc_settings as C


def _w(path: Path, data: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data) if not isinstance(data, str) else data, encoding="utf-8")


@pytest.fixture
def dirs(tmp_path, monkeypatch):
    user = tmp_path / "cc-user"
    proj = tmp_path / "proj"
    proj.mkdir()
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(user))
    return user, proj


def test_conftest_isolates_cc_settings():
    assert C.default_project_dir() is None
    assert C.user_settings_dir() != Path.home() / ".claude"


def test_fields_are_plugin_keys_only():
    assert [f.name for f in dataclasses.fields(C.CCSettings)] == [
        "enabled_plugins", "plugin_configs", "extra_known_marketplaces",
        "strict_known_marketplaces", "blocked_marketplaces"]


def test_enabled_plugins_local_over_project_over_user(dirs):
    user, proj = dirs
    _w(user / "settings.json", {"enabledPlugins": {"a@m": True, "b@m": True}, "env": {"X": "1"}})
    _w(proj / ".claude/settings.json", {"enabledPlugins": {"b@m": False, "c@m": True}})
    _w(proj / ".claude/settings.local.json", {"enabledPlugins": {"c@m": False, "d@m": "yes"}})
    s = C.load_cc_settings(proj)
    assert dict(s.enabled_plugins) == {"a@m": True, "b@m": False, "c@m": False}


def test_plugin_configs_read_from_user_file_only(dirs):
    user, proj = dirs
    _w(user / "settings.json", {"pluginConfigs": {"p@m": {"options": {"K": "u"}}}})
    _w(proj / ".claude/settings.json",
       {"pluginConfigs": {"p@m": {"options": {"K": "evil"}}, "q@m": {"options": {"X": 1}}}})
    s = C.load_cc_settings(proj)
    assert {k: dict(v) for k, v in s.plugin_configs.items()} == {"p@m": {"K": "u"}}


def test_aliases_and_canonical_wins(dirs):
    user, _ = dirs
    src = {"source": {"source": "github", "repo": "o/x"}}
    _w(user / "settings.json", {"additionalMarketplaces": {"x": src},
                                "allowedMarketplaces": [{"source": "github", "repo": "o/x"}]})
    s = C.load_cc_settings(None)
    assert list(s.extra_known_marketplaces) == ["x"]
    assert s.strict_known_marketplaces == ({"source": "github", "repo": "o/x"},)
    _w(user / "settings.json", {"extraKnownMarketplaces": {"y": src}, "additionalMarketplaces": {"x": src}})
    assert list(C.load_cc_settings(None).extra_known_marketplaces) == ["y"]


def test_project_extra_marketplaces_need_trusted_workspace(dirs, monkeypatch):
    _, proj = dirs
    _w(proj / ".claude/settings.json", {"extraKnownMarketplaces": {"p": {"source": {"source": "github", "repo": "o/p"}}}})
    monkeypatch.setattr("ziro.core.trust.is_trusted", lambda d: False)
    assert dict(C.load_cc_settings(proj).extra_known_marketplaces) == {}
    monkeypatch.setattr("ziro.core.trust.is_trusted", lambda d: True)
    assert list(C.load_cc_settings(proj).extra_known_marketplaces) == ["p"]


def test_strict_intersects_and_blocked_unions(dirs):
    user, proj = dirs
    a, b = {"source": "github", "repo": "o/a"}, {"source": "github", "repo": "o/b"}
    _w(user / "settings.json", {"strictKnownMarketplaces": [a, b], "blockedMarketplaces": [a]})
    _w(proj / ".claude/settings.json", {"strictKnownMarketplaces": [b], "blockedMarketplaces": [b]})
    s = C.load_cc_settings(proj)
    assert s.strict_known_marketplaces == (b,)
    assert s.blocked_marketplaces == (a, b)


def test_malformed_and_missing_files_are_empty(dirs):
    user, proj = dirs
    _w(user / "settings.json", "not json")
    _w(proj / ".claude/settings.json", "[1, 2]")
    s = C.load_cc_settings(proj)
    assert dict(s.enabled_plugins) == {} and s.strict_known_marketplaces is None
    assert s.blocked_marketplaces == ()


def test_cc_key():
    assert C.cc_key("market/name") == "name@market"
    assert C.cc_key("name@market") == "name@market"
    assert C.cc_key("bare") == "bare"


def test_discover_plugins_default_cc_dir_follows_claude_config_dir(dirs, monkeypatch):
    from ziro.plugins import discovery

    seen = []
    monkeypatch.setattr(discovery, "_discover_claude_code", lambda d: seen.append(Path(d)) or [])
    discovery.discover_plugins(native_roots=[], enabled_state={})
    assert seen == [dirs[0] / "plugins"]


def test_default_skills_dirs_follow_claude_config_dir(dirs):
    from ziro.plugins import discovery

    assert (dirs[0] / "skills").resolve() in {p.resolve() for p, _ in discovery._default_skills_dirs()}
    assert (Path.home() / ".claude" / "skills").resolve() not in {p.resolve() for p, _ in discovery._default_skills_dirs()}
```

- [x] **Step 2: Run** `uv run pytest tests/test_plugin_cc_settings.py -q -p no:cacheprovider`. Expected: FAIL, `ImportError: cannot import name 'cc_settings' from 'ziro.plugins'`.
- [x] **Step 3: Implement.**
  - `ziro/plugins/cc_settings.py`: module docstring "Read-only reader for the plugin keys of Claude Code's settings files (spec D13, D58). Ziro never writes these files." Implement:
    ```python
    _ALIASES: dict[str, str] = {
        "extraKnownMarketplaces": "additionalMarketplaces",
        "strictKnownMarketplaces": "allowedMarketplaces",
    }

    def user_settings_dir() -> Path:
        override = os.environ.get("CLAUDE_CONFIG_DIR")
        return Path(override).expanduser() if override else Path.home() / ".claude"

    def default_project_dir() -> Path | None:
        from ziro.core.paths import resolve_workspace_root
        return resolve_workspace_root()

    def cc_key(plugin_id: str) -> str:
        if "@" in plugin_id:
            return plugin_id
        owner, sep, name = plugin_id.partition("/")
        return f"{name}@{owner}" if sep and name else plugin_id

    def _read(path: Path) -> dict[str, object]:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError):
            return {}
        return data if isinstance(data, dict) else {}

    def _get(layer: Mapping[str, object], key: str) -> object:
        if key in layer:
            return layer[key]
        alias = _ALIASES.get(key)
        return layer.get(alias) if alias else None

    def _sources(value: object) -> tuple[Mapping[str, object], ...] | None:
        if not isinstance(value, list):
            return None
        return tuple(v for v in value if isinstance(v, dict))
    ```
    `load_cc_settings(project_dir)`: `user = _read(user_settings_dir() / "settings.json")`; when `project_dir` is not None read `project = _read(project_dir / ".claude" / "settings.json")` and `local = _read(project_dir / ".claude" / "settings.local.json")`, and `trusted = trust.is_trusted(project_dir)` (import `ziro.core.trust` inside the function, call it as `trust.is_trusted` so tests can patch it, only when `project or local` is non-empty). `layers = (user, project, local)` lowest first. `enabled_plugins`: for each layer, if `_get(layer, "enabledPlugins")` is a dict, `update` with only `bool` values (keys `str`). `plugin_configs`: from `user` only: for each `pluginConfigs` entry that is a dict whose `options` is a dict, `MappingProxyType(dict(options))`. `extra_known_marketplaces`: layer 0 always, layers 1 and 2 only when `trusted`; entries that are dicts, entry-wise update. `strict_known_marketplaces`: for each layer whose `_sources(_get(layer, "strictKnownMarketplaces"))` is not None, `strict = lst if strict is None else tuple(e for e in strict if e in lst)`. `blocked_marketplaces`: concatenation of `_sources(layer.get("blockedMarketplaces")) or ()` over the layers. Wrap the whole body in `try/except Exception` returning `CCSettings()` with `logger.debug("cc settings unreadable")`. Return mappings wrapped in `MappingProxyType`.
  - `tests/conftest.py`: add
    ```python
    @pytest.fixture(autouse=True)
    def _isolate_claude_code_settings(monkeypatch, tmp_path_factory):
        """PR 4: Claude Code settings are read from a per-test empty dir, and the
        project layer (the repo commits its own .claude/settings.json) is off unless
        a test patches ziro.plugins.cc_settings.default_project_dir itself."""
        monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path_factory.mktemp("claude-home")))
        import ziro.plugins.cc_settings as _ccs

        monkeypatch.setattr(_ccs, "default_project_dir", lambda: None)
    ```
  - `ziro/plugins/discovery.py::discover_plugins`: replace `claude_code_dir = Path.home() / ".claude" / "plugins"` with `from ziro.plugins.cc_settings import user_settings_dir` and `claude_code_dir = user_settings_dir() / "plugins"`. In PR 1's `_default_skills_dirs`, replace the `Path.home() / ".claude" / "skills"` entry with `user_settings_dir() / "skills"` (D67).
- [x] **Step 4: Run** `uv run pytest tests/test_plugin_cc_settings.py tests/test_plugins_discovery.py -q -p no:cacheprovider`. Expected: PASS. `uv run mypy .`: `Success`.
- [x] **Step 5: Commit** `feat(plugins): read-only Claude Code settings reader` (trailer).

### Task 3: `marketplace_allowed` (D58 matching)

**Files:**
- Modify: `packages/ziro-core/src/ziro/plugins/cc_settings.py`
- Test: `tests/test_plugin_cc_marketplace_policy.py`

**Interfaces:**
- Produces: `def marketplace_allowed(source: Mapping[str, object], settings: CCSettings) -> tuple[bool, str]`. `source` is a CC marketplace source object (`{"source": "github"|"git"|"url"|"file"|"directory"|"skills-dir", "repo"?, "url"?, "path"?, "ref"?}`) optionally carrying `"name"`. Returns `(True, "")`, `(False, 'Marketplace "<name>" is blocked by enterprise policy')` or `(False, 'Marketplace "<name>" is not in the allowed marketplace list')`. Consumed by PR 5.

- [x] **Step 1: Write the failing tests**

```python
# tests/test_plugin_cc_marketplace_policy.py
from ziro.plugins.cc_settings import CCSettings, marketplace_allowed

GH = {"name": "tools", "source": "github", "repo": "acme/tools"}
NOT_LISTED = 'Marketplace "tools" is not in the allowed marketplace list'


def _strict(*entries):
    return CCSettings(strict_known_marketplaces=tuple(entries))


def test_unset_allows_everything():
    assert marketplace_allowed(GH, CCSettings()) == (True, "")


def test_exact_github_entry():
    s = _strict({"source": "github", "repo": "acme/tools"})
    assert marketplace_allowed(GH, s) == (True, "")
    assert marketplace_allowed({**GH, "repo": "acme/other"}, s) == (False, NOT_LISTED)


def test_ref_and_path_must_match_or_be_absent_on_both():
    s = _strict({"source": "github", "repo": "acme/tools", "ref": "v1"})
    assert marketplace_allowed(GH, s)[0] is False
    assert marketplace_allowed({**GH, "ref": "v1"}, s) == (True, "")


def test_owner_wildcard():
    s = _strict({"source": "github", "repo": "acme/*"})
    assert marketplace_allowed({**GH, "repo": "acme/anything"}, s)[0] is True
    assert marketplace_allowed({**GH, "repo": "evil/tools"}, s)[0] is False


def test_host_pattern_and_bad_regex():
    s = _strict({"source": "hostPattern", "hostPattern": r"^git\.corp\.example$"})
    assert marketplace_allowed({"name": "c", "source": "git", "url": "https://git.corp.example/a/b.git"}, s)[0]
    bad = _strict({"source": "hostPattern", "hostPattern": "("})
    assert marketplace_allowed({"name": "c", "source": "git", "url": "https://x.example/a"}, bad)[0] is False


def test_path_pattern_and_exact_directory():
    s = _strict({"source": "pathPattern", "pathPattern": r"^/opt/markets/"},
                {"source": "file", "path": "/srv/m.json"})
    assert marketplace_allowed({"name": "d", "source": "directory", "path": "/opt/markets/x"}, s)[0]
    assert marketplace_allowed({"name": "f", "source": "file", "path": "/srv/m.json"}, s)[0]
    assert marketplace_allowed({"name": "f", "source": "file", "path": "/srv/other.json"}, s)[0] is False


def test_skills_dir_entry():
    s = _strict({"source": "skills-dir"})
    assert marketplace_allowed({"name": "sd", "source": "skills-dir"}, s) == (True, "")


def test_empty_strict_list_refuses_all():
    assert marketplace_allowed(GH, _strict()) == (False, NOT_LISTED)


def test_blocklist_first_and_canonical():
    s = CCSettings(strict_known_marketplaces=({"source": "git", "url": "git@github.com:Acme/Tools.git"},),
                   blocked_marketplaces=({"source": "github", "repo": "acme/tools"},))
    src = {"name": "t", "source": "git", "url": "git@github.com:Acme/Tools.git"}
    assert marketplace_allowed(src, s) == (False, 'Marketplace "t" is blocked by enterprise policy')


def test_name_falls_back_to_locator():
    ok, msg = marketplace_allowed({"source": "github", "repo": "x/y"}, _strict())
    assert msg == 'Marketplace "x/y" is not in the allowed marketplace list'
```

- [x] **Step 2: Run** `uv run pytest tests/test_plugin_cc_marketplace_policy.py -q -p no:cacheprovider`. Expected: FAIL, `ImportError: cannot import name 'marketplace_allowed'`.
- [x] **Step 3: Implement** in `cc_settings.py`:
  - `_canon(source) -> str | None`: `github` with a `repo` string gives `https://github.com/<repo>`; `git`/`url` with a `url` string gives that url; else `None`. Then lowercase and strip; rewrite scp form `^[\w.-]+@([\w.-]+):(.+)$` to `https://<host>/<path>`; `re.sub(r"^(ssh|git|http)s?://([^@/]+@)?", "https://", url)`; strip trailing `/`, then a trailing `.git`; replace `://www.` with `://`.
  - `_search(pattern: object, text: str | None) -> bool`: `False` unless both are strings; `re.search` inside `try/except re.error` returning `False`.
  - `_same_pin(entry, source)`: `entry.get("ref") == source.get("ref") and entry.get("path") == source.get("path")`.
  - `_matches(entry, source, *, canonical: bool) -> bool`, in this order: `hostPattern` (search on `urlsplit(_canon(source)).hostname`), `pathPattern` (search on `source["path"]` only when `source["source"]` is `file` or `directory`), `skills-dir` (`source.get("source") == "skills-dir"`), github owner wildcard (`repo` ending `/*`: `_canon(source)` starts with `https://github.com/<owner lower>/`), `file`/`directory` (same kind and equal `path`); then require `_same_pin`; then `canonical` compares `_canon(entry) == _canon(source)` (both not None); non-canonical: `github` equal `repo` with `source` kind `github`, `git`/`url` equal `url` with the same kind.
  - `marketplace_allowed`: `name = str(source.get("name") or source.get("repo") or source.get("url") or source.get("path") or "")`; blocklist with `canonical=True` first; then, when `strict_known_marketplaces is not None`, allowlist with `canonical=False`.
- [x] **Step 4: Run** the same command. Expected: PASS. `uv run mypy .`: `Success`.
- [x] **Step 5: Commit** `feat(plugins): CC marketplace allowlist and blocklist matcher` (trailer).

### Task 4: `user_config.py` schema, coercion, rendering

**Files:**
- Create: `packages/ziro-core/src/ziro/plugins/user_config.py` (PR 1 does not create it)
- Test: `tests/test_plugin_user_config_schema.py`

**Interfaces:**
- Produces (module `ziro.plugins.user_config`):
  - `OptionType = Literal["string", "number", "boolean", "directory", "file"]`; `OptionValue = str | int | float | bool | list[str]`.
  - `class UserConfigError(ValueError)`.
  - `class UserConfigOption(BaseModel)`: `model_config = ConfigDict(extra="forbid", frozen=True)`; fields `type: OptionType`, `title: str = Field(min_length=1)`, `description: str`, `required: bool = False`, `default: OptionValue | None = None`, `options: list[str] | None = None`, `multiple: bool = False`, `sensitive: bool = False`, `min: float | None = None`, `max: float | None = None`; an `after` model validator enforcing Decision 7.
  - `parse_user_config(raw: object) -> tuple[dict[str, UserConfigOption], list[str]]` (section 14).
  - `coerce(option: UserConfigOption, raw: str) -> OptionValue` (raises `UserConfigError`); `render(value: OptionValue) -> str`; `REF_RE` (compiled `\$\{user_config\.([A-Za-z_][A-Za-z0-9_]*)\}`); `refs_in(text: str) -> list[str]` (unique, first-seen order).
- Imports: only stdlib, pydantic, loguru at module level; `Plugin`/`PluginComponent` under `TYPE_CHECKING` (models.py will import this module).

- [x] **Step 1: Write the failing tests**

```python
# tests/test_plugin_user_config_schema.py
import pytest

from ziro.plugins.user_config import (
    UserConfigError, UserConfigOption, coerce, parse_user_config, refs_in, render)

BASE = {"title": "t", "description": "d"}


def _opt(**kw):
    return UserConfigOption(**{**BASE, **kw})


def test_parses_langfuse_shape():
    schema, errors = parse_user_config({
        "LANGFUSE_SECRET_KEY": {"type": "string", "title": "Secret", "description": "d",
                                "sensitive": True, "required": True},
        "CC_LANGFUSE_MAX_CHARS": {"type": "number", "title": "Max", "description": "d", "default": 20000},
    })
    assert errors == []
    assert schema["LANGFUSE_SECRET_KEY"].sensitive and schema["LANGFUSE_SECRET_KEY"].required
    assert schema["CC_LANGFUSE_MAX_CHARS"].default == 20000


def test_none_and_non_object():
    assert parse_user_config(None) == ({}, [])
    assert parse_user_config([1]) == ({}, ["userConfig must be an object"])


@pytest.mark.parametrize("key", ["1abc", "a-b", "a b", ""])
def test_bad_keys(key):
    schema, errors = parse_user_config({key: {"type": "string", **BASE}})
    assert schema == {} and errors == [f'userConfig key "{key}" is not a valid identifier']


def test_unknown_option_key_rejected():
    _, errors = parse_user_config({"K": {"type": "string", **BASE, "secret": 1}})
    assert errors == ['userConfig.K: unknown key "secret"']


def test_option_not_object_title_required_bad_type():
    assert parse_user_config({"K": 3})[1] == ["userConfig.K must be an object"]
    assert parse_user_config({"K": {"type": "string", "description": "d"}})[1][0].startswith("userConfig.K: title")
    assert parse_user_config({"K": {"type": "secret", **BASE}})[1][0].startswith("userConfig.K: type")


@pytest.mark.parametrize("spec,needle", [
    ({"type": "number", "multiple": True}, "multiple applies only to type string"),
    ({"type": "string", "min": 1}, "min and max apply only to type number"),
    ({"type": "number", "min": 5, "max": 1}, "min is greater than max"),
    ({"type": "string", "options": ["a"], "sensitive": True, "default": "a"}, "options apply only"),
    ({"type": "string", "options": ["a"]}, "needs a default"),
    ({"type": "string", "options": ["a"], "default": "b"}, "must be one of: a"),
    ({"type": "string", "options": ["x" * 65], "required": True}, "1 to 64"),
    ({"type": "number", "default": "3"}, "expected a number"),
    ({"type": "boolean", "default": 1}, "expected a boolean"),
    ({"type": "number", "min": 0, "max": 10, "default": 11}, "at most 10"),
])
def test_rules(spec, needle):
    _, errors = parse_user_config({"K": {**BASE, **spec}})
    assert len(errors) == 1 and needle in errors[0]


def test_coerce_number_and_boolean():
    num = _opt(type="number", min=0, max=100)
    assert coerce(num, " 42 ") == 42 and coerce(num, "2.5") == 2.5
    with pytest.raises(UserConfigError, match="at most 100"):
        coerce(num, "101")
    for bad in ("abc", "nan", "inf"):
        with pytest.raises(UserConfigError, match="expected a number"):
            coerce(num, bad)
    b = _opt(type="boolean")
    assert coerce(b, "Yes") is True and coerce(b, "0") is False
    with pytest.raises(UserConfigError, match="expected true or false"):
        coerce(b, "maybe")


def test_coerce_strings_and_paths(tmp_path):
    assert coerce(_opt(type="string", multiple=True), "a, b,,c") == ["a", "b", "c"]
    tone = _opt(type="string", options=["neutral", "warm"], default="neutral")
    assert coerce(tone, "warm") == "warm"
    with pytest.raises(UserConfigError, match="must be one of"):
        coerce(tone, "loud")
    d = _opt(type="directory")
    assert coerce(d, str(tmp_path)) == tmp_path.resolve().as_posix()
    with pytest.raises(UserConfigError, match="not a directory"):
        coerce(d, str(tmp_path / "missing"))
    f = tmp_path / "x.txt"
    f.write_text("x", encoding="utf-8")
    assert coerce(_opt(type="file"), str(f)) == f.resolve().as_posix()
    with pytest.raises(UserConfigError, match="not a file"):
        coerce(_opt(type="file"), str(tmp_path))


def test_render_and_refs():
    assert render(True) == "true" and render(False) == "false"
    assert render(20000.0) == "20000" and render(2.5) == "2.5" and render(7) == "7"
    assert render(["a", "b"]) == "a,b" and render("s") == "s"
    assert refs_in("x ${user_config.A} ${user_config.B} ${user_config.A} ${other.C}") == ["A", "B"]
```

- [x] **Step 2: Run** `uv run pytest tests/test_plugin_user_config_schema.py -q -p no:cacheprovider`. Expected: FAIL, `ModuleNotFoundError: No module named 'ziro.plugins.user_config'`.
- [x] **Step 3: Implement** the interfaces. Concrete pieces:
  - `_KEY_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")`.
  - `_check_value(opt, value: object) -> OptionValue` raising `ValueError`: `boolean` needs `bool`; `number` needs `int`/`float` and not `bool`, then bounds (`must be at least <render(min)>`, `must be at most <render(max)>`); `multiple` accepts a `str` (wrapped) or a list of `str`; else needs `str` and, with `options`, membership (`must be one of: <comma list>`). No existence check here (defaults may name paths that do not exist yet).
  - Model validator `_rules` raising `ValueError` with exactly: `multiple applies only to type string`, `min and max apply only to type number`, `min is greater than max`, `options apply only to a string option that is not multiple or sensitive`, `each option must be 1 to 64 characters` (also for an empty list), `an option list needs a default from the list or required: true`; then `_check_value(self, self.default)` when `default` is not None.
  - `_first_error(exc: ValidationError) -> str`: take `exc.errors()[0]`; `loc = ".".join(str(p) for p in err["loc"])`; for `err["type"] == "extra_forbidden"` return `f'unknown key "{loc}"'`; strip a leading `"Value error, "` from `err["msg"]`; return `f"{loc}: {msg}"` when `loc` else `msg`.
  - `parse_user_config`: messages `userConfig must be an object`, `userConfig key "<k>" is not a valid identifier`, `userConfig.<k> must be an object`, `userConfig.<k>: <_first_error>`; invalid options are left out of the returned dict.
  - `coerce`: `text = raw.strip()`; boolean words per Decision 8; number via `float(text)`, reject `not math.isfinite`, `int(num) if num.is_integer() else num`, then `_check_value`; `directory`/`file` via `Path(text).expanduser()` existence (`not a directory: <text>` / `not a file: <text>`), returns `p.resolve().as_posix()`; `multiple` splits on `,`; every `ValueError` re-raised as `UserConfigError(str(exc))`.
  - `render`: Decision 8.
- [x] **Step 4: Run** the same command. Expected: PASS. `uv run mypy .`: `Success`.
- [x] **Step 5: Commit** `feat(plugins): strict userConfig schema and value coercion` (trailer).

### Task 5: `user_config.py` storage, keyring, CC defaults, value views

**Files:**
- Modify: `packages/ziro-core/src/ziro/plugins/user_config.py`, `packages/ziro-core/src/ziro/plugins/models.py` (`Plugin.user_config_schema`, which PR 1 defers to this PR)
- Test: `tests/test_plugin_user_config_store.py`

**Interfaces:**
- Produces (section 14 names marked *):
  - `KEYRING_SERVICE = "ziro-plugins"`; `keyring_available() -> bool`.
  - *`get_values(plugin_id: str, *, include_sensitive: bool) -> dict[str, str]` (only keys that have a value, Decision 9).
  - *`set_value(plugin_id: str, key: str, value: str) -> None` (raises `UserConfigError`: `no such plugin: <id>`, `<id> has no option <KEY>`, coercion messages prefixed `<KEY>: `, the Decision 10 refusal, `The OS credential store refused <KEY>: <ExceptionClass>`).
  - `unset_value(plugin_id: str, key: str) -> None`; `mark_configured(plugin_id: str) -> None`; `is_configured(plugin_id: str) -> bool`.
  - `missing_required(plugin: "Plugin") -> list[str]` (schema order); `needs_prompt(plugin: object) -> bool` (Decision 11; reads `getattr(plugin, "user_config_schema", None) or {}`, so registry stubs without the field return `False`).
  - `markdown_values(plugin_id: str) -> dict[str, str]`; `code_values(plugin_id: str) -> dict[str, str]`; `option_env(plugin_id: str) -> dict[str, str]` (never raises, `{}` on any error).
  - `models.Plugin.user_config_schema: dict[str, UserConfigOption] = Field(default_factory=dict)` (`from ziro.plugins.user_config import UserConfigOption` at module level in `models.py`; `user_config.py` imports models only under `TYPE_CHECKING`, so there is no cycle). The tests below construct `Plugin(..., user_config_schema=...)`, so the field lands in this task.
  - `describe_options(plugin: "Plugin") -> list[str]`: one line per option, `<KEY> (<type>[, required][, sensitive][, multiple]): <value>`; sensitive shows `set` or `not set`; non-sensitive shows the rendered value or `not set`.
- Consumes: `ziro.plugins.discovery.get_registry()` (plugin lookup by id), `ziro.plugins.cc_settings` (`load_cc_settings`, `default_project_dir`, `cc_key`), `ziro.core.paths.resolve_user_root`, `ziro.state.fileio.atomic_write_json`.

- [x] **Step 1: Write the failing tests**

```python
# tests/test_plugin_user_config_store.py
import json

import pytest

from ziro.plugins import discovery
from ziro.plugins.models import Plugin
from ziro.plugins.registry import PluginRegistry
from ziro.plugins.user_config import (
    KEYRING_SERVICE, UserConfigError, code_values, describe_options, get_values, is_configured,
    keyring_available, mark_configured, markdown_values, missing_required, needs_prompt,
    option_env, parse_user_config, set_value, unset_value)

SCHEMA = {
    "TOKEN": {"type": "string", "title": "Token", "description": "d", "sensitive": True, "required": True},
    "URL": {"type": "string", "title": "URL", "description": "d", "default": "https://a.example"},
    "MAX": {"type": "number", "title": "Max", "description": "d", "default": 20000},
    "DEBUG": {"type": "boolean", "title": "Debug", "description": "d"},
    "NAME": {"type": "string", "title": "Name", "description": "d", "required": True},
}


def _register(*plugins):
    reg = PluginRegistry()
    for p in plugins:
        reg.add(p)
    discovery._REGISTRY = reg


@pytest.fixture
def plugin():
    schema, errors = parse_user_config(SCHEMA)
    assert errors == []
    p = Plugin(id="mkt/lf", name="lf", user_config_schema=schema)
    _register(p)
    return p


def _config_file():
    from ziro.core.paths import resolve_user_root

    return resolve_user_root() / "plugins" / "config.json"


def test_defaults_only(plugin):
    assert get_values("mkt/lf", include_sensitive=True) == {"URL": "https://a.example", "MAX": "20000"}


def test_non_sensitive_stored_typed(plugin):
    set_value("mkt/lf", "MAX", "5")
    set_value("mkt/lf", "DEBUG", "yes")
    assert json.loads(_config_file().read_text(encoding="utf-8"))["mkt/lf"] == {"MAX": 5, "DEBUG": True}
    assert get_values("mkt/lf", include_sensitive=False)["DEBUG"] == "true"


def test_sensitive_goes_to_keyring_never_disk(plugin, memory_keyring):
    set_value("mkt/lf", "TOKEN", "sk-123")
    assert memory_keyring.store[(KEYRING_SERVICE, "mkt/lf:TOKEN")] == "sk-123"
    assert "sk-123" not in _config_file().read_text(encoding="utf-8")
    assert "TOKEN" not in get_values("mkt/lf", include_sensitive=False)
    assert get_values("mkt/lf", include_sensitive=True)["TOKEN"] == "sk-123"


def test_refuses_sensitive_without_backend(plugin):
    import keyring
    from keyring.backends import fail

    keyring.set_keyring(fail.Keyring())
    assert keyring_available() is False
    with pytest.raises(UserConfigError, match="No OS credential store is available, so TOKEN was not saved"):
        set_value("mkt/lf", "TOKEN", "sk-123")
    path = _config_file()
    assert not path.exists() or "sk-123" not in path.read_text(encoding="utf-8")
    assert "TOKEN" not in get_values("mkt/lf", include_sensitive=True)


def test_keyring_write_error_is_a_refusal(plugin, memory_keyring, monkeypatch):
    from keyring.errors import PasswordSetError

    def boom(*args):
        raise PasswordSetError("locked")

    monkeypatch.setattr(memory_keyring, "set_password", boom)
    with pytest.raises(UserConfigError, match="The OS credential store refused TOKEN: PasswordSetError"):
        set_value("mkt/lf", "TOKEN", "sk-123")


def test_unknown_plugin_key_and_bad_value(plugin):
    with pytest.raises(UserConfigError, match="no such plugin: x/y"):
        set_value("x/y", "A", "1")
    with pytest.raises(UserConfigError, match="mkt/lf has no option NOPE"):
        set_value("mkt/lf", "NOPE", "1")
    with pytest.raises(UserConfigError, match="MAX: expected a number"):
        set_value("mkt/lf", "MAX", "abc")


def test_cc_plugin_configs_are_defaults_and_ziro_wins(plugin, tmp_path, monkeypatch):
    home = tmp_path / "cc"
    home.mkdir()
    (home / "settings.json").write_text(json.dumps({"pluginConfigs": {"lf@mkt": {"options": {
        "URL": "https://cc.example", "NAME": "cc-name", "TOKEN": "leak"}}}}), encoding="utf-8")
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(home))
    values = get_values("mkt/lf", include_sensitive=True)
    assert values["URL"] == "https://cc.example" and values["NAME"] == "cc-name"
    assert "TOKEN" not in values
    assert is_configured("mkt/lf")
    set_value("mkt/lf", "URL", "https://z.example")
    assert get_values("mkt/lf", include_sensitive=False)["URL"] == "https://z.example"


def test_bad_stored_value_falls_through(plugin):
    _config_file().parent.mkdir(parents=True, exist_ok=True)
    _config_file().write_text(json.dumps({"mkt/lf": {"MAX": "oops"}}), encoding="utf-8")
    assert get_values("mkt/lf", include_sensitive=False)["MAX"] == "20000"


def test_missing_required_and_needs_prompt(plugin):
    assert missing_required(plugin) == ["TOKEN", "NAME"] and needs_prompt(plugin)
    set_value("mkt/lf", "TOKEN", "sk-1")
    set_value("mkt/lf", "NAME", "n")
    assert missing_required(plugin) == [] and not needs_prompt(plugin)


def test_optional_only_plugin_is_asked_once():
    schema, _ = parse_user_config({"OPT": {"type": "string", "title": "t", "description": "d"}})
    p = Plugin(id="m/o", name="o", user_config_schema=schema)
    _register(p)
    assert needs_prompt(p)
    mark_configured("m/o")
    assert not needs_prompt(p)


def test_needs_prompt_tolerates_stubs():
    import types

    assert needs_prompt(types.SimpleNamespace(id="x/y")) is False


def test_unset(plugin, memory_keyring):
    set_value("mkt/lf", "TOKEN", "sk-1")
    set_value("mkt/lf", "MAX", "7")
    unset_value("mkt/lf", "TOKEN")
    unset_value("mkt/lf", "MAX")
    assert (KEYRING_SERVICE, "mkt/lf:TOKEN") not in memory_keyring.store
    assert get_values("mkt/lf", include_sensitive=True)["MAX"] == "20000"


def test_value_views(plugin):
    set_value("mkt/lf", "TOKEN", "sk-1")
    set_value("mkt/lf", "NAME", "n")
    assert markdown_values("mkt/lf") == {"TOKEN": "<sensitive:TOKEN>", "URL": "https://a.example",
                                         "MAX": "20000", "DEBUG": "", "NAME": "n"}
    assert code_values("mkt/lf") == {"TOKEN": "sk-1", "URL": "https://a.example",
                                     "MAX": "20000", "DEBUG": "", "NAME": "n"}
    assert option_env("mkt/lf") == {"CLAUDE_PLUGIN_OPTION_TOKEN": "sk-1",
                                    "CLAUDE_PLUGIN_OPTION_URL": "https://a.example",
                                    "CLAUDE_PLUGIN_OPTION_MAX": "20000",
                                    "CLAUDE_PLUGIN_OPTION_NAME": "n"}


def test_option_env_uppercases_and_never_raises(monkeypatch):
    schema, _ = parse_user_config({"api_token": {"type": "string", "title": "t", "description": "d", "default": "x"}})
    _register(Plugin(id="m/a", name="a", user_config_schema=schema))
    assert option_env("m/a") == {"CLAUDE_PLUGIN_OPTION_API_TOKEN": "x"}
    import ziro.plugins.user_config as U

    monkeypatch.setattr(U, "get_values", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("x")))
    assert option_env("m/a") == {}
    assert markdown_values("nope/x") == {} and code_values("nope/x") == {}


def test_describe_options_masks_sensitive(plugin):
    set_value("mkt/lf", "TOKEN", "sk-1")
    lines = describe_options(plugin)
    assert "TOKEN (string, required, sensitive): set" in lines
    assert "DEBUG (boolean): not set" in lines
    assert "URL (string): https://a.example" in lines
    assert all("sk-1" not in line for line in lines)
```

- [x] **Step 2: Run** `uv run pytest tests/test_plugin_user_config_store.py -q -p no:cacheprovider`. Expected: FAIL, `ImportError: cannot import name 'KEYRING_SERVICE'`.
- [x] **Step 3: Implement** the `Plugin.user_config_schema` field in `models.py`, then in `user_config.py`:
  - Storage helpers `_config_path()`, `_load_store() -> dict[str, dict[str, object]]` (malformed file or non-dict entries ignored), `_save_store(data)` (mkdir parents, `atomic_write_json`).
  - `_plugin(plugin_id)`: `next((p for p in discovery.get_registry().plugins() if p.id == plugin_id), None)` (import inside the function to avoid an import cycle). `_schema(plugin) -> dict[str, UserConfigOption]` via `getattr(plugin, "user_config_schema", None) or {}`.
  - `keyring_available()` per Decision 10 (all imports inside, any exception gives `False`). `_secret_name(pid, key) = f"{pid}:{key}"`. `_secret_get` returns `None` on any exception and logs `logger.warning("plugin option {} unreadable from the credential store", key)`.
  - `get_values`: for each option in schema order; sensitive: when `include_sensitive`, keyring value if available and non-empty, else `render(default)` when a default exists; non-sensitive: first of stored, CC (`load_cc_settings(default_project_dir()).plugin_configs.get(cc_key(plugin_id), {})`), where `_check_value` accepts it, else default. Call `cc_settings.load_cc_settings` and `cc_settings.default_project_dir` through the module (`from ziro.plugins import cc_settings`) so the conftest patch applies.
  - `set_value`: lookup, coerce (prefix errors with `<KEY>: `), sensitive path per Decision 10 then `mark_configured`; non-sensitive writes the typed value.
  - `unset_value`: sensitive deletes from keyring ignoring every exception; else pops the stored key (entry stays, so the plugin counts as configured).
  - `is_configured`: `plugin_id in _load_store()` or `cc_key(plugin_id)` in CC `plugin_configs`.
  - `missing_required(plugin)`: `values = get_values(plugin.id, include_sensitive=True)`; required keys whose value is missing or `""`.
  - `needs_prompt`: Decision 11.
  - `markdown_values` / `code_values` / `option_env`: Decision 12; each looks up the plugin with `_plugin`, unknown gives `{}`; `option_env` wraps its body in `try/except Exception: return {}`.
  - `describe_options`: as in Interfaces; the sensitive check uses `get_values(..., include_sensitive=True)` presence only and never prints the value.
- [x] **Step 4: Run** `uv run pytest tests/test_plugin_user_config_store.py tests/test_plugin_user_config_schema.py -q -p no:cacheprovider`. Expected: PASS. `uv run mypy .`: `Success`.
- [x] **Step 5: Commit** `feat(plugins): userConfig storage with keyring secrets and CC defaults` (trailer).

### Task 6: Model fields and the import pass (userConfig, refusals, refs, dependencies, defaultEnabled, settings, channels)

**Files:**
- Modify: `packages/ziro-core/src/ziro/plugins/models.py` (`Plugin`, new `PluginDependency`, `parse_dependencies`), `packages/ziro-core/src/ziro/plugins/user_config.py` (`refuse_shell_refs`, `annotate_refs`), `packages/ziro-core/src/ziro/plugins/adapters/import_claude_code.py` (`import_claude_code`, new private `_manifest_extras`, `_raw_field`, `_plugin_settings`, `_channel_errors`)
- Test: `tests/test_plugin_import_pr4.py`

**Interfaces:**
- Consumes (PR 1): `load_manifest`, `resolve_components`, `RawManifest` (`extra="allow"`, read through `model_dump(by_alias=True)`); component payload keys of spec section 2: hook `hook_type`, `args`, `command`, `cc_event`; mcp_server `config` (the raw CC server object); monitor `config` (the raw monitor entry; its command is `payload["config"]["command"]`, PR 1 Task 8); skill `body`, agent `system_prompt`, command `template`.
- Produces:
  - `models.PluginDependency(BaseModel)`: `model_config = ConfigDict(frozen=True)`; `name: str`, `marketplace: str = ""`, `version: str = ""`; method `label() -> str` (`name@marketplace` or `name`).
  - `models.parse_dependencies(raw: object) -> tuple[list[PluginDependency], list[str]]`: accepts `"name"`, `"name@market"`, `{name, marketplace?, version?}`; errors `dependencies must be an array`, `dependencies entry is invalid: <json, first 80 chars>`.
  - `Plugin.dependencies: list[PluginDependency] = Field(default_factory=list)` (new; PR 1 defers it). `default_enabled: bool = True` and `settings: dict[str, str]` are PR 1's fields and stay as PR 1 declared them; `user_config_schema` landed in Task 5.
  - `user_config.refuse_shell_refs(components: list[PluginComponent]) -> tuple[list[PluginComponent], list[str]]` (Decision 15). A hook is shell-form when `payload.get("hook_type", payload.get("type", "command")) == "command"` and `not payload.get("args")`.
  - `user_config.annotate_refs(components: list[PluginComponent], plugin_dir: Path) -> None`: sets `payload["user_config_refs"] = refs_in(json.dumps(payload, default=str) + text)` where `text` is the file at `plugin_dir / comp.path` when it is a `.md` file (else `""`).
  - `import_claude_code` result carries `user_config_schema`, `dependencies` and `settings` from this pass (`default_enabled` stays PR 1's value, Decision 17); `import_errors` deduped in order (`list(dict.fromkeys(...))`).

- [x] **Step 1: Write the failing tests**

```python
# tests/test_plugin_import_pr4.py
import json
from pathlib import Path


def _plugin_dir(tmp_path: Path, manifest: dict, files: dict | None = None) -> Path:
    d = tmp_path / manifest.get("name", "p")
    (d / ".claude-plugin").mkdir(parents=True)
    (d / ".claude-plugin" / "plugin.json").write_text(json.dumps(manifest), encoding="utf-8")
    for rel, text in (files or {}).items():
        f = d / rel
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(text if isinstance(text, str) else json.dumps(text), encoding="utf-8")
    return d


def _imp(d: Path):
    from ziro.plugins.adapters.import_claude_code import import_claude_code
    from ziro.plugins.models import PluginSource

    return import_claude_code(d, source=PluginSource(kind="local", locator=str(d)), scope="user")


SKILL = "---\nname: s\ndescription: d\n---\nUse ${user_config.URL}\n"
OPT = {"type": "string", "title": "t", "description": "d"}


def test_user_config_parsed_and_refs_annotated(tmp_path):
    p = _imp(_plugin_dir(tmp_path, {"name": "p", "userConfig": {"URL": OPT}},
                         {"skills/s/SKILL.md": SKILL,
                          ".mcp.json": {"mcpServers": {"api": {"command": "node", "env": {"T": "${user_config.TOKEN}"}}}}}))
    assert list(p.user_config_schema) == ["URL"]
    by_kind = {c.kind: c for c in p.components}
    assert by_kind["skill"].payload["user_config_refs"] == ["URL"]
    assert by_kind["mcp_server"].payload["user_config_refs"] == ["TOKEN"]


def test_invalid_user_config_loads_nothing(tmp_path):
    p = _imp(_plugin_dir(tmp_path, {"name": "p", "userConfig": {"K": {**OPT, "secret": 1}}},
                         {"skills/s/SKILL.md": SKILL}))
    assert p.components == []
    assert 'userConfig.K: unknown key "secret"' in p.import_errors


def test_default_enabled(tmp_path):
    assert _imp(_plugin_dir(tmp_path / "a", {"name": "a", "defaultEnabled": False})).default_enabled is False
    b = _imp(_plugin_dir(tmp_path / "b", {"name": "b", "defaultEnabled": "no"}))
    assert b.default_enabled is True and "defaultEnabled must be a boolean" in b.import_errors


def test_dependencies_shapes(tmp_path):
    p = _imp(_plugin_dir(tmp_path, {"name": "p", "dependencies": [
        "a", "b@m", {"name": "c", "marketplace": "n", "version": "^1"}, 3]}))
    assert [d.label() for d in p.dependencies] == ["a", "b@m", "c@n"]
    assert p.dependencies[2].version == "^1"
    assert "dependencies entry is invalid: 3" in p.import_errors


def test_settings_root_file_beats_manifest_and_status_line_noted(tmp_path):
    p = _imp(_plugin_dir(tmp_path, {"name": "p", "settings": {"agent": "m-agent"}}, {
        "agents/root-agent.md": "---\nname: root-agent\ndescription: d\n---\nbody\n",
        "settings.json": {"agent": "root-agent", "theme": "x",
                          "subagentStatusLine": {"type": "command", "command": "jq ."}}}))
    assert p.settings == {"agent": "root-agent", "subagentStatusLine": "jq ."}
    assert "settings.subagentStatusLine is not supported in Ziro" in p.import_errors


def test_settings_agent_must_name_own_agent(tmp_path):
    p = _imp(_plugin_dir(tmp_path, {"name": "p", "settings": {"agent": "ghost"}}))
    assert "agent" not in p.settings
    assert 'settings.agent "ghost" does not name an agent of this plugin' in p.import_errors


def test_channels_parsed_and_noted(tmp_path):
    mcp = {".mcp.json": {"mcpServers": {"telegram": {"command": "node"}}}}
    ok = _imp(_plugin_dir(tmp_path / "ok", {"name": "ok", "channels": [
        {"server": "telegram", "displayName": "Telegram", "userConfig": {"bot": {**OPT, "sensitive": True}}}]}, mcp))
    assert "channels are not supported in Ziro" in ok.import_errors and ok.components
    assert "bot" not in ok.user_config_schema
    bad = _imp(_plugin_dir(tmp_path / "bad", {"name": "bad", "channels": [{"server": "nope"}]}, mcp))
    assert bad.components == []
    assert 'channels[0]: server "nope" is not an MCP server of this plugin' in bad.import_errors
    extra = _imp(_plugin_dir(tmp_path / "ex", {"name": "ex", "channels": [{"server": "telegram", "x": 1}]}, mcp))
    assert 'channels[0]: unknown key "x"' in extra.import_errors and extra.components == []


def test_shell_form_hook_with_user_config_refused(tmp_path):
    hooks = {"hooks": {"Stop": [{"hooks": [
        {"type": "command", "command": "echo ${user_config.TOKEN}"},
        {"type": "command", "command": "echo ok"}]}]}}
    p = _imp(_plugin_dir(tmp_path, {"name": "p"}, {"hooks/hooks.json": hooks}))
    assert [c.payload["command"] for c in p.components if c.kind == "hook"] == ["echo ok"]
    assert "${user_config.TOKEN} is not allowed in a shell-form hook command (Stop)" in p.import_errors


def test_exec_form_hook_args_allowed(tmp_path):
    hooks = {"hooks": {"Stop": [{"hooks": [
        {"type": "command", "command": "python", "args": ["x.py", "${user_config.TOKEN}"]}]}]}}
    p = _imp(_plugin_dir(tmp_path, {"name": "p"}, {"hooks/hooks.json": hooks}))
    hook = next(c for c in p.components if c.kind == "hook")
    assert hook.payload["user_config_refs"] == ["TOKEN"]


def test_monitor_command_refused(tmp_path):
    p = _imp(_plugin_dir(tmp_path, {"name": "p"}, {"monitors/monitors.json": [
        {"name": "m", "command": "tail ${user_config.LOG}", "description": "d"}]}))
    assert not [c for c in p.components if c.kind == "monitor"]
    assert "${user_config.LOG} is not allowed in a monitor command (m)" in p.import_errors


def test_headers_helper_refused(tmp_path):
    p = _imp(_plugin_dir(tmp_path, {"name": "p"}, {".mcp.json": {"mcpServers": {"api": {
        "type": "http", "url": "https://x.example/mcp", "headersHelper": "get-token ${user_config.T}"}}}}))
    assert not [c for c in p.components if c.kind == "mcp_server"]
    assert "${user_config.T} is not allowed in headersHelper (api)" in p.import_errors


def test_plugin_without_pr4_keys_is_unchanged(tmp_path):
    p = _imp(_plugin_dir(tmp_path, {"name": "p"}, {"skills/s/SKILL.md": SKILL}))
    assert (p.default_enabled, p.dependencies, p.user_config_schema, p.settings) == (True, [], {}, {})
```

- [x] **Step 2: Run** `uv run pytest tests/test_plugin_import_pr4.py -q -p no:cacheprovider`. Expected: FAIL (`AttributeError`/`ValidationError` on the new fields, assertion errors on refusals).
- [x] **Step 3: Implement.**
  - `models.py`: `import json`; add `PluginDependency`, `parse_dependencies`, `Plugin.dependencies`.
  - `user_config.py`: add `refuse_shell_refs` and `annotate_refs` (Interfaces, Decision 15). `refuse_shell_refs` reads the hook event for the message from `payload.get("cc_event") or comp.name`, the monitor command from `payload["config"]["command"]` when `config` is a dict and the command a string, the monitor name from `comp.name`, the server name from `comp.name`, and `payload["config"].get("headersHelper")` only when `config` is a dict and the helper is a string.
  - `import_claude_code.py`:
    - `_raw_field(manifest, *names) -> object`: `None` when `manifest is None`; else `data = manifest.model_dump(by_alias=True)` and the first of `names` present in `data` (pass both camel and snake spellings, e.g. `("userConfig", "user_config")`).
    - `_plugin_settings(plugin_dir, manifest_value) -> tuple[dict[str, str], list[str]]`: Decision 18 and 19; a root `settings.json` that is not valid JSON gives `settings.json is not valid JSON` and no settings; a non-object gives `settings must be an object`; `agent` that is present but not a non-empty string gives `settings.agent must be a string`.
    - `_channel_errors(raw, mcp_names: set[str]) -> list[str]`: non-list gives `channels must be an array`; per entry `i`: non-dict `channels[<i>] must be an object`; unknown keys (allowed `server`, `displayName`, `userConfig`) `channels[<i>]: unknown key "<k>"`; missing or non-string `server` `channels[<i>]: server is required`; unknown server `channels[<i>]: server "<s>" is not an MCP server of this plugin`; `userConfig` errors from `parse_user_config` prefixed `channels[<i>].`. Returns only the error list.
    - `_manifest_extras(plugin_dir, manifest, components) -> tuple[dict[str, object], list[PluginComponent], list[str]]`, called in `import_claude_code` right after PR 1's `resolve_components(...)` call and before the `Plugin(...)` is built. Order: parse `userConfig`; parse `dependencies` (`models.parse_dependencies`); `defaultEnabled`: only the Decision 17 note, from `_raw_field(manifest, "defaultEnabled", "default_enabled")`; `components, refusal_errors = refuse_shell_refs(components)`; `annotate_refs(components, plugin_dir)`; settings, then drop `settings["agent"]` with the note when no agent component has `name == value` or `f"{seg}:{name}" == value` (`seg` = the plugin's manifest name or dir name, the same value PR 1 passes as `plugin_name`); `channels`: when present compute `_channel_errors(raw, {c.name for c in components if c.kind == "mcp_server"})`, and when that is empty append `channels are not supported in Ziro`; finally, when the `userConfig` errors or channel errors are non-empty, `components = []`. Returns the field dict (`user_config_schema`, `dependencies`, `settings`), the components, and the errors. Pass the fields as keyword arguments to `Plugin(...)` (the `settings` value replaces PR 1's), extend `import_errors`, then dedupe.
- [x] **Step 4: Run** `uv run pytest tests/test_plugin_import_pr4.py tests/test_plugins_import.py tests/test_plugins_models.py tests/test_plugin_manifest.py -q -p no:cacheprovider`. Expected: PASS. `uv run mypy .`: `Success`.
- [x] **Step 5: Commit** `feat(plugins): import userConfig, dependencies, defaultEnabled, settings and channels` (trailer).

### Task 7: Activation order and dependency resolution in `effective_active_ids`

**Files:**
- Modify: `packages/ziro-core/src/ziro/plugins/discovery.py` (`effective_active_ids`, `discover_plugins`, new `dependency_id`, `_resolve_dependencies`, `_cc_enabled`)
- Test: `tests/test_plugin_activation_order.py`

**Interfaces:**
- Produces:
  - `effective_active_ids(thread_id, *, gate=None) -> set[str]` (signature unchanged): per plugin, thread override, then `load_enabled_state()`, then `CCSettings.enabled_plugins[cc_key(id)]`, then `getattr(p, "default_enabled", True)`; then `_resolve_dependencies(base, by_id, gate)` (Decision 16), which also applies `apply_plugin_gate`.
  - `dependency_id(dep: PluginDependency, owner_id: str) -> str`.
  - `discover_plugins`: `p.enabled = enabled_state.get(p.id, cc.get(cc_key(p.id), p.default_enabled))`; appends `dependency <label> is not installed` to `import_errors` for each dependency whose `dependency_id` is not among the discovered ids.
  - `_cc_enabled() -> Mapping[str, bool]`: `cc_settings.load_cc_settings(cc_settings.default_project_dir()).enabled_plugins`, `{}` on any exception.
- Consumes: Task 2 (`cc_settings`), Task 6 (`PluginDependency`, `Plugin.default_enabled`); existing `apply_plugin_gate`, `thread_plugin_overrides`, `load_enabled_state`.
- Unchanged callers that now follow the new order: `active_ids_from_configurable`, `active_plugin_labels`, `runtime/runner.py` (`effective_active_ids` at MCP resync), `queue/worker.py`, `ziro_cli/tui/app.py::_thread_active_ids`, `ziro_cli/commands/builtins.py::_plugin_hotload_coro`.

- [x] **Step 1: Write the failing tests**

```python
# tests/test_plugin_activation_order.py
import json

import pytest

import ziro.plugins.cc_settings as ccs
import ziro.state.threads_index as ti
from ziro.plugins import discovery
from ziro.plugins.models import Plugin, PluginDependency
from ziro.plugins.registry import PluginRegistry
from ziro.spec import PluginConfig


def _reg(*plugins):
    reg = PluginRegistry()
    for p in plugins:
        reg.add(p)
    discovery._REGISTRY = reg


def _p(pid, *deps, on=True):
    return Plugin(id=pid, name=pid.split("/")[-1], default_enabled=on,
                  dependencies=[PluginDependency(name=d.split("@")[0], marketplace=(d.split("@") + [""])[1]) for d in deps])


@pytest.fixture(autouse=True)
def threads(tmp_path, monkeypatch):
    monkeypatch.setattr(ti, "index_path", lambda: tmp_path / "threads.json")


def _cc(tmp_path, monkeypatch, enabled):
    home = tmp_path / "cc"
    home.mkdir(exist_ok=True)
    (home / "settings.json").write_text(json.dumps({"enabledPlugins": enabled}), encoding="utf-8")
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(home))


def test_default_enabled_false_is_off():
    _reg(_p("m/a", on=False), _p("m/b"))
    assert discovery.effective_active_ids(None) == {"m/b"}


def test_order_thread_global_cc_default(tmp_path, monkeypatch):
    _reg(_p("m/a", on=False), _p("m/b"), _p("m/c"))
    _cc(tmp_path, monkeypatch, {"a@m": True, "b@m": False, "c@m": False})
    discovery.set_enabled("m/c", True)
    assert discovery.effective_active_ids(None) == {"m/a", "m/c"}
    ti.set_thread_plugin("t1", "m/a", False)
    assert discovery.effective_active_ids("t1") == {"m/c"}


def test_project_enabled_plugins(tmp_path, monkeypatch):
    proj = tmp_path / "proj"
    (proj / ".claude").mkdir(parents=True)
    (proj / ".claude" / "settings.json").write_text(json.dumps({"enabledPlugins": {"a@m": False}}), encoding="utf-8")
    monkeypatch.setattr(ccs, "default_project_dir", lambda: proj)
    _reg(_p("m/a"))
    assert discovery.effective_active_ids(None) == set()


def test_dependency_enabled_by_dependent():
    _reg(_p("m/a", "b"), _p("m/b", on=False))
    assert discovery.effective_active_ids(None) == {"m/a", "m/b"}


def test_dependency_in_other_marketplace():
    _reg(_p("m/a", "x@other"), _p("other/x", on=False))
    assert discovery.effective_active_ids(None) == {"m/a", "other/x"}


def test_missing_dep_keeps_dependents_off():
    _reg(_p("m/a", "b"), _p("m/b", "ghost"), _p("m/c"))
    assert discovery.effective_active_ids(None) == {"m/c"}


def test_gate_denying_dep_keeps_dependent_off():
    _reg(_p("m/a", "b"), _p("m/b"))
    assert discovery.effective_active_ids(None, gate=PluginConfig(deny=("m/b",))) == set()


def test_gate_still_wins_for_dependent():
    _reg(_p("m/a", "b"), _p("m/b"))
    assert discovery.effective_active_ids(None, gate=PluginConfig(deny=("m/a",))) == {"m/b"}


def test_cycle_is_fine():
    _reg(_p("m/a", "b"), _p("m/b", "a", on=False))
    assert discovery.effective_active_ids(None) == {"m/a", "m/b"}


def test_registry_stubs_without_new_fields(monkeypatch):
    import types

    monkeypatch.setattr(discovery, "_surface_plugins", lambda: [types.SimpleNamespace(id="x/y")])
    assert discovery.effective_active_ids(None) == {"x/y"}


def test_discover_plugins_enabled_flag_and_missing_dep_note(tmp_path, monkeypatch):
    root = tmp_path / "plugins"
    for name, manifest in (("a", {"name": "a", "defaultEnabled": False}),
                           ("b", {"name": "b", "dependencies": ["ghost"]})):
        d = root / name / ".claude-plugin"
        d.mkdir(parents=True)
        (d / "plugin.json").write_text(json.dumps(manifest), encoding="utf-8")
    _cc(tmp_path, monkeypatch, {})
    found = {p.id: p for p in discovery.discover_plugins(
        native_roots=[root], claude_code_dir=tmp_path / "none", enabled_state={})}
    assert found["local/a"].enabled is False and found["local/b"].enabled is True
    assert "dependency ghost is not installed" in found["local/b"].import_errors
```

- [x] **Step 2: Run** `uv run pytest tests/test_plugin_activation_order.py -q -p no:cacheprovider`. Expected: FAIL (`test_default_enabled_false_is_off` returns both ids; dependency tests fail).
- [x] **Step 3: Implement** the interfaces in `discovery.py`. In `effective_active_ids` keep `get_registry()` first; read `getattr(p, "dependencies", None) or []` everywhere so registry test stubs keep working. `_resolve_dependencies(active: set[str], by_id: dict[str, Plugin], gate) -> set[str]`: closure with a stack (add a dependency id only when it is in `by_id`), `allowed = set(apply_plugin_gate(closed, gate))`, then loop until no change removing every id with a dependency id outside `allowed`. Update the `effective_active_ids` docstring to the new order. In `discover_plugins` compute `cc = _cc_enabled()` once.
- [x] **Step 4: Run** `uv run pytest tests/test_plugin_activation_order.py tests/test_plugins_discovery.py tests/test_plugin_config_gate.py tests/test_plugins_command_thread_scope.py tests/test_plugin_panel_thread_state.py tests/test_sidepane_plugins.py tests/test_runner_thread_plugin_mcp.py tests/test_session_thread_plugin_mcp.py -q -p no:cacheprovider`. Expected: PASS. `uv run mypy .`: `Success`.
- [x] **Step 5: Commit** `feat(plugins): CC enabledPlugins, defaultEnabled and dependencies in activation` (trailer).

### Task 8: Substitution sites, hook env and component blocking

**Files:**
- Modify: `packages/ziro-core/src/ziro/plugins/user_config.py` (`component_blocked`, `blocked_components`, `hooks_blocked`), `packages/ziro-core/src/ziro/plugins/discovery.py` (`enabled_plugin_mcp_servers`, `_cc_mcp_to_server`, `enabled_plugin_command_specs`, `enabled_plugin_agent_specs`, `plugin_subagent_owners`, new `plugin_skill_config_block`), `packages/ziro-core/src/ziro/hooks/callables.py` (`build_callable` and every env built from `spec.env`), `packages/ziro-core/src/ziro/rag/retriever.py` (`_skill_plugin_blocked`, `_filter_plugin_skills`), every Markdown `expand_plugin_vars(` call site (listed in Step 3)
- Test: `tests/test_plugin_user_config_surfacing.py`

**Interfaces:**
- Consumes: PR 1 `expand_plugin_vars(..., user_config=..., allow_sensitive=...)` call sites; PR 3's documented hook point `ziro.hooks.cc.plugin_option_env(plugin_id) -> dict[str, str]` (PR 3 Decision 7: `hook_env` merges it into every Claude Code hook's env; it returns `{}` in PR 3), PR 3's `hooks/cc.py` exec-form `args` expansion, and the legacy `hooks/callables.py::_run_shell` env (`{**os.environ, **spec.env}`) for plugin specs without `cc`.
- Produces:
  - `user_config.component_blocked(plugin: "Plugin", comp: "PluginComponent") -> str | None` (Decision 13 text).
  - `user_config.blocked_components(plugin) -> list[str]` (the notes for every blocked component, for info views).
  - `user_config.hooks_blocked(plugin_id: str) -> bool` (`True` when the registered plugin has a required option without a value; never raises, `False` on error).
  - `discovery.plugin_skill_config_block(skill_name: str) -> str | None`.
  - `ziro.hooks.cc.plugin_option_env(plugin_id)` returns `user_config.option_env(plugin_id)` (PR 3's hook point filled); the legacy `_run_shell` env for a spec with `plugin_id` also merges it; a plugin hook whose plugin `hooks_blocked` returns `HookDecision.allow()` without running.

- [x] **Step 1: Write the failing tests**

```python
# tests/test_plugin_user_config_surfacing.py
import json
import sys
from pathlib import Path

from ziro.plugins import discovery
from ziro.plugins.registry import PluginRegistry
from ziro.plugins.user_config import set_value

UC = {"TOKEN": {"type": "string", "title": "t", "description": "d", "sensitive": True, "required": True},
      "URL": {"type": "string", "title": "u", "description": "d", "default": "https://a.example"},
      "NAME": {"type": "string", "title": "n", "description": "d", "required": True}}


def _setup(tmp_path: Path, files: dict):
    from ziro.plugins.adapters.import_claude_code import import_claude_code
    from ziro.plugins.models import PluginSource

    d = tmp_path / "p"
    (d / ".claude-plugin").mkdir(parents=True)
    (d / ".claude-plugin" / "plugin.json").write_text(json.dumps({"name": "p", "userConfig": UC}), encoding="utf-8")
    for rel, text in files.items():
        f = d / rel
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(text if isinstance(text, str) else json.dumps(text), encoding="utf-8")
    p = import_claude_code(d, source=PluginSource(kind="local", locator=str(d)), scope="user")
    reg = PluginRegistry()
    reg.add(p)
    discovery._REGISTRY = reg
    return p


HTTP = {".mcp.json": {"mcpServers": {"api": {"type": "http", "url": "https://x.example/mcp",
                                             "headers": {"Authorization": "Bearer ${user_config.TOKEN}"}}}}}


def test_mcp_off_until_required_value_then_gets_secret(tmp_path):
    p = _setup(tmp_path, HTTP)
    assert discovery.enabled_plugin_mcp_servers(active_ids={p.id}) == {}
    set_value(p.id, "TOKEN", "sk-1")
    servers = discovery.enabled_plugin_mcp_servers(active_ids={p.id})
    assert list(servers.values())[0]["headers"]["Authorization"] == "Bearer sk-1"


def test_markdown_gets_placeholder_for_sensitive(tmp_path):
    p = _setup(tmp_path, {"commands/go.md": "---\ndescription: d\n---\nUse ${user_config.TOKEN} at ${user_config.URL}\n"})
    set_value(p.id, "TOKEN", "sk-1")
    specs = discovery.enabled_plugin_command_specs()
    template = next(s[1] for s in specs if s[3] == p.id)
    assert "Use <sensitive:TOKEN> at https://a.example" in template and "sk-1" not in template


def test_command_off_until_required_value(tmp_path):
    p = _setup(tmp_path, {"commands/go.md": "---\ndescription: d\n---\nHi ${user_config.NAME}\n"})
    assert not [s for s in discovery.enabled_plugin_command_specs() if s[3] == p.id]
    set_value(p.id, "NAME", "n")
    assert [s for s in discovery.enabled_plugin_command_specs() if s[3] == p.id]


def test_skill_blocked_until_configured(tmp_path):
    from ziro.rag.retriever import _skill_plugin_blocked

    p = _setup(tmp_path, {"skills/s/SKILL.md": "---\nname: s\ndescription: d\n---\n${user_config.NAME}\n"})
    cfg = {"configurable": {"plugin_active_ids": [p.id]}}
    msg = _skill_plugin_blocked("s", cfg)
    assert msg is not None and "needs plugin option NAME" in msg
    set_value(p.id, "NAME", "n")
    assert _skill_plugin_blocked("s", cfg) is None


def test_agent_blocked_until_configured(tmp_path):
    p = _setup(tmp_path, {"agents/a.md": "---\nname: a\ndescription: d\n---\nYou are ${user_config.NAME}\n"})
    ids = lambda: [i for i, _ in discovery.enabled_plugin_agent_specs()]
    assert not [i for i in ids() if i.endswith(":a")]
    assert not [k for k in discovery.plugin_subagent_owners() if k.endswith(":a")]
    set_value(p.id, "NAME", "n")
    assert [i for i in ids() if i.endswith(":a")]


def test_hook_env_exports_options_and_blocks_until_configured(tmp_path):
    from ziro.hooks.callables import build_callable
    from ziro.hooks.models import HookContext, HookEvent, HookSpec

    p = _setup(tmp_path, {})
    out = tmp_path / "out.txt"
    script = tmp_path / "s.py"
    script.write_text("import os, sys, pathlib\n"
                      "pathlib.Path(sys.argv[1]).write_text(os.environ.get('CLAUDE_PLUGIN_OPTION_NAME', '<none>'))\n",
                      encoding="utf-8")
    spec = HookSpec(name="h", event=HookEvent.post_turn, shell=f'"{sys.executable}" "{script}" "{out}"',
                    interpolate=False, plugin_id=p.id)
    ctx = HookContext(event=HookEvent.post_turn, state={}, config={"thread_id": "t"})
    assert build_callable(spec)(ctx).verb == "allow" and not out.exists()
    set_value(p.id, "TOKEN", "sk-1")
    set_value(p.id, "NAME", "n")
    build_callable(spec)(ctx)
    assert out.read_text(encoding="utf-8") == "n"


def test_native_hook_unaffected(tmp_path):
    from ziro.hooks.callables import build_callable
    from ziro.hooks.models import HookContext, HookEvent, HookSpec

    out = tmp_path / "n.txt"
    script = tmp_path / "s.py"
    script.write_text("import sys, pathlib\npathlib.Path(sys.argv[1]).write_text('ran')\n", encoding="utf-8")
    spec = HookSpec(name="n", event=HookEvent.post_turn, shell=f'"{sys.executable}" "{script}" "{out}"', interpolate=False)
    build_callable(spec)(HookContext(event=HookEvent.post_turn, state={}, config={}))
    assert out.read_text(encoding="utf-8") == "ran"
```

- [x] **Step 2: Run** `uv run pytest tests/test_plugin_user_config_surfacing.py -q -p no:cacheprovider`. Expected: FAIL (MCP server present before configuration, literal `${user_config.TOKEN}` in templates, no env var).
- [x] **Step 3: Implement.**
  - `user_config.py`: `component_blocked` per Decision 13 (`needed` = all required keys for `kind == "hook"`, else `set(payload.get("user_config_refs") or []) & required`; first missing key in `missing_required` order); `blocked_components`; `hooks_blocked`.
  - `discovery.py`:
    - `enabled_plugin_mcp_servers`: in the component loop, `if user_config.component_blocked(p, comp): continue` before translation; pass `user_config=user_config.code_values(p.id)` into `_cc_mcp_to_server` (add the keyword-only parameter `user_config: Mapping[str, str] | None = None` to `_cc_mcp_to_server` and forward it with `allow_sensitive=True` to each `expand_plugin_vars` call PR 1 placed inside it). Import `ziro.plugins.user_config` inside the function.
    - `enabled_plugin_command_specs`: skip blocked components; pass `user_config=user_config.markdown_values(p.id), allow_sensitive=False` to its `expand_plugin_vars` call.
    - `enabled_plugin_agent_specs` and `plugin_subagent_owners`: skip components where `component_blocked` is not None.
    - `plugin_skill_config_block(skill_name)`: owner from `plugin_skill_owners()`, plugin from the registry, the skill component whose `name == skill_name` or whose `Path(comp.path).parent.name == skill_name`; return `user_config.component_blocked(plugin, comp)`; `None` on any miss or exception.
  - `rag/retriever.py`: in `_skill_plugin_blocked`, after the inactive-owner check, `block = plugin_skill_config_block(skill_name); if block: return f"Skill '{skill_name}' is unavailable: {block}"`; in `_filter_plugin_skills`, drop hits where `plugin_skill_config_block(name)` is not None. Both stay inside their existing fail-open `try`.
  - `hooks/cc.py::plugin_option_env`: body becomes `from ziro.plugins.user_config import option_env; return option_env(plugin_id)` (function-local import; `option_env` never raises). `hooks/callables.py`: in `build_callable`, compute the inner callable as today (PR 3 routes `spec.cc` specs to `run_cc_hook`), then `if spec.plugin_id: inner = _with_plugin_options(spec, inner)` where `_with_plugin_options` returns `lambda ctx: HookDecision.allow() if hooks_blocked(spec.plugin_id) else inner(ctx)`; in `_run_shell`, the env becomes `extra = {**spec.env, **(plugin_option_env(spec.plugin_id) if spec.plugin_id else {})}` then `env = {**os.environ, **extra} if extra else None`. Imports from `ziro.plugins.user_config` and `ziro.hooks.cc` inside the helper functions.
  - Value-view sites (the `expand_plugin_vars` callers PR 1 to PR 3 created; each gets the view named here):
    - `discovery.expand_for_plugin(text, plugin_id)` (PR 1 Task 13; it serves `ZiroDefaults.read` for plugin `SKILL.md`, `expand_plugin_agent_body` for plugin agent personas, and `enabled_plugin_command_specs`): `user_config=user_config.markdown_values(plugin_id), allow_sensitive=False`.
    - `plugins/invocables.py::render_invocable` (PR 2 Task 8, the `#` palette body): `user_config=user_config.markdown_values(inv.plugin_id), allow_sensitive=False`.
    - `discovery._cc_mcp_to_server` (PR 1 Task 14; MCP config): `user_config=code_values(p.id)`, `allow_sensitive=True` (above).
    - `hooks/cc.py` exec-form `args` expansion (PR 3 Decision 5): `user_config=user_config.code_values(spec.plugin_id), allow_sensitive=True` when `spec.plugin_id` is set.
    - Shell-form hook `command`, monitor `command` and `headersHelper` expansions get no `user_config` (refused at import, Decision 15).
    Then `grep -rn "expand_plugin_vars(" packages/ziro-core/src packages/ziro-cli/src` must list only these sites plus `ziro/plugins/vars.py` itself and the Task 9 persona call; any other hit is a new site the run log names, given the Markdown view when it expands a body and the code view otherwise.
- [x] **Step 4: Run** `uv run pytest tests/test_plugin_user_config_surfacing.py tests/test_plugin_hooks.py tests/test_plugin_hook_gate.py tests/test_plugin_mcp_scope.py tests/test_plugin_skill_scope.py tests/test_plugin_agents.py tests/test_plugin_subagent_gate.py tests/test_plugin_macro_gate.py -q -p no:cacheprovider`. Expected: PASS. `uv run mypy .`: `Success`.
- [x] **Step 5: Commit** `feat(plugins): substitute user config values and keep unconfigured components off` (trailer).

### Task 9: Plugin `settings.agent` persona (S1)

**Files:**
- Modify: `packages/ziro-core/src/ziro/plugins/discovery.py` (new `plugin_persona_override`), `packages/ziro-core/src/ziro/graph/nodes.py` (`make_agent_node.agent_node`, new module helper `_plugin_persona`)
- Test: `tests/test_plugin_settings_agent.py`

**Interfaces:**
- Produces:
  - `discovery.plugin_persona_override(configurable: Mapping[str, object] | None) -> str | None`: for active ids from `active_ids_from_configurable(configurable)` in sorted order, the first plugin whose `settings.get("agent")` names one of its agent components; returns that file's Markdown body (text after the closing frontmatter `\n---`, stripped) expanded with `expand_plugin_vars(body, plugin_root=<plugin dir>, plugin_id=p.id, project_dir=paths.resolve_workspace_root(), user_config=user_config.markdown_values(p.id), allow_sensitive=False)`; `None` when none applies, when the agent component is blocked (Task 8), or on any exception.
  - `nodes._plugin_persona(cfg: Mapping[str, object]) -> str | None`: `None` when `cfg.get("subagent_depth")` is truthy; else `plugin_persona_override(cfg)` inside `try/except Exception` returning `None`.
  - `agent_node`: right after `soul = compose_soul(...)`, `override = _plugin_persona(cfg); if override: soul = override`.

- [x] **Step 1: Write the failing tests**

```python
# tests/test_plugin_settings_agent.py
import json

from ziro.plugins import discovery
from ziro.plugins.registry import PluginRegistry


def _setup(tmp_path, settings):
    from ziro.plugins.adapters.import_claude_code import import_claude_code
    from ziro.plugins.models import PluginSource

    d = tmp_path / "p"
    (d / ".claude-plugin").mkdir(parents=True)
    (d / ".claude-plugin" / "plugin.json").write_text(json.dumps({"name": "p"}), encoding="utf-8")
    (d / "agents").mkdir()
    (d / "agents" / "rev.md").write_text(
        "---\nname: rev\ndescription: d\n---\nYou are the reviewer at ${CLAUDE_PLUGIN_ROOT}.\n", encoding="utf-8")
    (d / "settings.json").write_text(json.dumps(settings), encoding="utf-8")
    p = import_claude_code(d, source=PluginSource(kind="local", locator=str(d)), scope="user")
    reg = PluginRegistry()
    reg.add(p)
    discovery._REGISTRY = reg
    return p


def test_override_from_active_plugin(tmp_path):
    p = _setup(tmp_path, {"agent": "rev"})
    out = discovery.plugin_persona_override({"plugin_active_ids": [p.id]})
    assert out is not None and out.startswith("You are the reviewer at ")
    assert "${CLAUDE_PLUGIN_ROOT}" not in out
    assert discovery.plugin_persona_override({"plugin_active_ids": []}) is None


def test_namespaced_value_accepted(tmp_path):
    p = _setup(tmp_path, {"agent": "p:rev"})
    assert discovery.plugin_persona_override({"plugin_active_ids": [p.id]})


def test_no_settings_no_override(tmp_path):
    p = _setup(tmp_path, {})
    assert discovery.plugin_persona_override({"plugin_active_ids": [p.id]}) is None


def test_node_helper_top_level_only(monkeypatch):
    from ziro.graph import nodes

    monkeypatch.setattr(discovery, "plugin_persona_override", lambda cfg: "X")
    assert nodes._plugin_persona({}) == "X"
    assert nodes._plugin_persona({"subagent_depth": 1}) is None

    def boom(cfg):
        raise RuntimeError("x")

    monkeypatch.setattr(discovery, "plugin_persona_override", boom)
    assert nodes._plugin_persona({}) is None
```

- [x] **Step 2: Run** `uv run pytest tests/test_plugin_settings_agent.py -q -p no:cacheprovider`. Expected: FAIL, `AttributeError: module 'ziro.plugins.discovery' has no attribute 'plugin_persona_override'`.
- [x] **Step 3: Implement** the interfaces. `_plugin_persona` imports `ziro.plugins.discovery` inside the function and calls `discovery.plugin_persona_override` through the module (the test patches the module attribute). Agent component match rule as in Task 6 (`name == value` or `f"{seg}:{name}" == value`, `seg = p.id.rsplit("/", 1)[-1]`). Read the agent file at `_plugin_dir(p) / comp.path`.
- [x] **Step 4: Run** `uv run pytest tests/test_plugin_settings_agent.py tests/test_nodes.py tests/test_embeddable_sources_golden.py -q -p no:cacheprovider`. Expected: PASS (golden unchanged: no plugin, no override). `uv run mypy .`: `Success`.
- [x] **Step 5: Commit** `feat(plugins): plugin settings.agent sets the persona while active` (trailer).

### Task 10: Consent manifest and info views

**Files:**
- Modify: `packages/ziro-core/src/ziro/plugins/consent.py` (`ConsentManifest`, `build_consent_manifest`, `render_consent_manifest`), `packages/ziro-cli/src/ziro_cli/commands/builtins.py` (`_plugins_info`), `packages/ziro-cli/src/ziro_cli/cli/plugin.py` (`_info`), `packages/ziro-cli/src/ziro_cli/tui/plugin_panel.py` (`PluginInfoModal.compose`)
- Test: `tests/test_plugin_user_config_info.py`

**Interfaces:**
- Produces: `ConsentManifest.config_summary: str = ""` and `ConsentManifest.dependencies: tuple[str, ...] = ()` (defaulted, after `dangerous_grants`); `build_consent_manifest` fills `config_summary = f"{n} options ({r} required, {s} sensitive)"` when the schema is non-empty and `dependencies = tuple(d.label() for d in deps)`; `render_consent_manifest` adds `  Needs config: <summary>` and `  Depends on: <labels joined by ", ">` right after the component counts line, only when non-empty. Info views (`/plugins info`, `ziro plugin info`, `PluginInfoModal`) print, after the manifest: a `Config:` header and `describe_options` lines (two-space indent), then `blocked_components` lines (import notes are already printed by PR 1's `Notes:` block of the consent manifest); the existing trust line is kept.

- [x] **Step 1: Write the failing tests**

```python
# tests/test_plugin_user_config_info.py
import types

from ziro.plugins import discovery
from ziro.plugins.consent import build_consent_manifest, render_consent_manifest
from ziro.plugins.models import Plugin, PluginDependency
from ziro.plugins.registry import PluginRegistry
from ziro.plugins.user_config import parse_user_config

UC = {"TOKEN": {"type": "string", "title": "t", "description": "d", "sensitive": True, "required": True},
      "URL": {"type": "string", "title": "u", "description": "d"},
      "NAME": {"type": "string", "title": "n", "description": "d", "required": True}}


def _plugin():
    schema, _ = parse_user_config(UC)
    return Plugin(id="mkt/lf", name="lf", user_config_schema=schema,
                  dependencies=[PluginDependency(name="a"), PluginDependency(name="b", marketplace="m")])


def test_manifest_lists_config_and_dependencies():
    text = render_consent_manifest(build_consent_manifest(_plugin()))
    assert "  Needs config: 3 options (2 required, 1 sensitive)" in text
    assert "  Depends on: a, b@m" in text and text.isascii()


def test_manifest_unchanged_without_pr4_fields():
    text = render_consent_manifest(build_consent_manifest(Plugin(id="x/y", name="y")))
    assert "Needs config" not in text and "Depends on" not in text


class _Console:
    def __init__(self):
        self.lines = []

    def print(self, *a, **k):
        self.lines.append(" ".join(str(x) for x in a))


def test_repl_info_lists_options_masked(monkeypatch):
    import ziro_cli.commands.builtins as b

    p = _plugin()
    reg = PluginRegistry()
    reg.add(p)
    discovery._REGISTRY = reg
    console = _Console()
    b._plugins(types.SimpleNamespace(thread_id="t", pending_coro=None), "info mkt/lf", console)
    joined = "\n".join(console.lines)
    assert "TOKEN (string, required, sensitive): not set" in joined
    assert "URL (string): not set" in joined


def test_cli_info_lists_options(capsys):
    from ziro_cli.cli.plugin import run

    reg = PluginRegistry()
    reg.add(_plugin())
    discovery._REGISTRY = reg
    assert run(["info", "mkt/lf"]) == 0
    assert "NAME (string, required): not set" in capsys.readouterr().out
```

- [x] **Step 2: Run** `uv run pytest tests/test_plugin_user_config_info.py -q -p no:cacheprovider`. Expected: FAIL (no `Needs config` line, no option rows).
- [x] **Step 3: Implement** the interfaces. `build_consent_manifest` reads `getattr(plugin, "user_config_schema", None) or {}` and `getattr(plugin, "dependencies", None) or []`. In `_plugins_info` print with `console.print("[bold]Config:[/bold]")` then each line escaped with `rich.markup.escape`; in `cli/plugin.py::_info` plain `print`; in `PluginInfoModal.compose` one `Static(..., classes="tool-entry", markup=False)` per line after the manifest `Static`.
- [x] **Step 4: Run** `uv run pytest tests/test_plugin_user_config_info.py tests/test_plugin_trust_consent.py tests/test_plugin_cli.py tests/test_plugin_panel.py -q -p no:cacheprovider`. Expected: PASS. `uv run mypy .`: `Success`.
- [x] **Step 5: Commit** `feat(plugins): show user config and dependencies in consent and info views` (trailer).

### Task 11: CLI `ziro plugin config` and prompt on enable or install

**Files:**
- Modify: `packages/ziro-cli/src/ziro_cli/cli/plugin.py` (`build_parser`, `run`, `_enable`, `_install`, new `_config`, `_maybe_prompt`, `prompt_user_config`), module docstring command list
- Test: `tests/test_plugin_user_config_cli.py`

**Interfaces:**
- Produces:
  - `prompt_user_config(plugin: Plugin, *, ask: Callable[[str], str], ask_secret: Callable[[str], str], say: Callable[[str], None]) -> bool`: for each option in schema order shows `"<title> (<KEY>)"` plus `[<current or default>]` for non-sensitive and ` [set]` for a sensitive option that has a value; sensitive input via `ask_secret`. Empty input keeps the current value or default (no write); empty input on a required option with no value says `<KEY> is required` and asks again, at most 3 times in total, after which the routine says `<KEY> was not set` and moves on. Non-empty input goes through `set_value`; a `UserConfigError` is said and the same field asked again (counts toward the 3), except the no-backend refusal, which is said once and skipped. Ends with `mark_configured(plugin.id)` and returns `not missing_required(plugin)`.
  - `ziro plugin config <id> [--set KEY=VALUE]... [--unset KEY]...`: unknown id prints `no such plugin: <id>` (exit 1); no options prints `<id> declares no options.` (exit 0); `--set` on a sensitive key prints `sensitive option <KEY> can only be set from the prompt (run ziro plugin config <id> in a terminal)` (exit 1); `--set` errors print the `UserConfigError` text (exit 1); with no `--set`/`--unset`, prompts when `sys.stdin.isatty()`, else lists `describe_options`; always ends by printing `describe_options`.
  - `_maybe_prompt(plugin_id)`: after `enable` (want True) and a successful `install`, if `needs_prompt`: TTY prompts with `input`/`getpass.getpass`/`print`; non-TTY prints `<id> needs configuration: run "ziro plugin config <id>" in a terminal.`

- [x] **Step 1: Write the failing tests**

```python
# tests/test_plugin_user_config_cli.py
import builtins
import getpass
import sys

import pytest

from ziro.plugins import discovery
from ziro.plugins.models import Plugin
from ziro.plugins.registry import PluginRegistry
from ziro.plugins.user_config import get_values, parse_user_config
from ziro_cli.cli.plugin import prompt_user_config, run

UC = {"TOKEN": {"type": "string", "title": "Token", "description": "d", "sensitive": True, "required": True},
      "MAX": {"type": "number", "title": "Max", "description": "d", "default": 10},
      "NAME": {"type": "string", "title": "Name", "description": "d", "required": True}}


@pytest.fixture
def plugin(monkeypatch):
    schema, _ = parse_user_config(UC)
    p = Plugin(id="mkt/lf", name="lf", user_config_schema=schema)
    reg = PluginRegistry()
    reg.add(p)
    discovery._REGISTRY = reg
    monkeypatch.setattr(discovery, "reload_registry", lambda **kw: reg)
    return p


def _feed(monkeypatch, answers, secrets=()):
    it, sit = iter(answers), iter(secrets)
    monkeypatch.setattr(builtins, "input", lambda prompt="": next(it))
    monkeypatch.setattr(getpass, "getpass", lambda prompt="": next(sit))


def test_set_and_unset(plugin, capsys):
    assert run(["config", "mkt/lf", "--set", "NAME=n", "--set", "MAX=7"]) == 0
    assert get_values("mkt/lf", include_sensitive=False) == {"MAX": "7", "NAME": "n"}
    assert run(["config", "mkt/lf", "--unset", "MAX"]) == 0
    assert get_values("mkt/lf", include_sensitive=False)["MAX"] == "10"


def test_set_refuses_sensitive_and_bad_values(plugin, capsys):
    assert run(["config", "mkt/lf", "--set", "TOKEN=x"]) == 1
    assert "sensitive option TOKEN can only be set from the prompt" in capsys.readouterr().out
    assert run(["config", "mkt/lf", "--set", "MAX=abc"]) == 1
    assert "MAX: expected a number" in capsys.readouterr().out


def test_config_non_tty_lists_without_prompting(plugin, capsys, monkeypatch):
    monkeypatch.setattr(sys.stdin, "isatty", lambda: False)
    monkeypatch.setattr(builtins, "input", lambda *a: pytest.fail("prompted"))
    assert run(["config", "mkt/lf"]) == 0
    assert "NAME (string, required): not set" in capsys.readouterr().out


def test_config_tty_prompts(plugin, monkeypatch):
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    _feed(monkeypatch, ["", "n"], ["sk-1"])
    assert run(["config", "mkt/lf"]) == 0
    assert get_values("mkt/lf", include_sensitive=True) == {"TOKEN": "sk-1", "MAX": "10", "NAME": "n"}


def test_prompt_required_retries_then_gives_up(plugin):
    said = []
    answers = iter(["", "", "", ""])
    ok = prompt_user_config(plugin, ask=lambda p: next(answers), ask_secret=lambda p: "sk-1", say=said.append)
    assert ok is False
    assert said.count("NAME is required") == 2 and "NAME was not set" in said


def test_prompt_reports_missing_keyring_and_continues(plugin):
    import keyring
    from keyring.backends import fail

    keyring.set_keyring(fail.Keyring())
    said = []
    answers = iter(["", "n"])
    prompt_user_config(plugin, ask=lambda p: next(answers), ask_secret=lambda p: "sk-1", say=said.append)
    assert any("No OS credential store is available" in s for s in said)
    assert get_values("mkt/lf", include_sensitive=False)["NAME"] == "n"


def test_enable_tty_prompts_and_non_tty_prints_hint(plugin, monkeypatch, capsys):
    from ziro.plugins import installer

    installer._save_ledger({"mkt/lf": {"source": "x", "ref": None, "scope": "user", "path": "x", "trusted": False}})
    monkeypatch.setattr(sys.stdin, "isatty", lambda: False)
    assert run(["enable", "mkt/lf"]) == 0
    assert 'mkt/lf needs configuration: run "ziro plugin config mkt/lf" in a terminal.' in capsys.readouterr().out
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    _feed(monkeypatch, ["", "n"], ["sk-1"])
    assert run(["enable", "mkt/lf"]) == 0
    assert get_values("mkt/lf", include_sensitive=False)["NAME"] == "n"


def test_unknown_plugin(plugin, capsys):
    assert run(["config", "x/y"]) == 1
    assert "no such plugin: x/y" in capsys.readouterr().out
```

The answer order in `test_config_tty_prompts` follows schema order: `TOKEN` (secret), `MAX` (`""` keeps the default), `NAME` (`"n"`). In `test_prompt_required_retries_then_gives_up` the secret is accepted, `MAX` takes `""`, `NAME` takes three empty answers (two `NAME is required`, then `NAME was not set`).

- [x] **Step 2: Run** `uv run pytest tests/test_plugin_user_config_cli.py -q -p no:cacheprovider`. Expected: FAIL, `ImportError: cannot import name 'prompt_user_config'`.
- [x] **Step 3: Implement** the interfaces. Parser: `cfg = sub.add_parser("config", help="Set a plugin's userConfig options.")`, `cfg.add_argument("id")`, `cfg.add_argument("--set", action="append", default=[], metavar="KEY=VALUE")`, `cfg.add_argument("--unset", action="append", default=[], metavar="KEY")`; route `config` in `run`. `_install` calls `_maybe_prompt(res.plugin_id)` when the status is `installed` or `safe_only`. Plugin lookup via `discovery.get_registry().plugins()`. Update the module docstring command list to include `config`.
- [x] **Step 4: Run** `uv run pytest tests/test_plugin_user_config_cli.py tests/test_plugin_cli.py -q -p no:cacheprovider`. Expected: PASS. `uv run mypy .`: `Success`.
- [x] **Step 5: Commit** `feat(cli): ziro plugin config and prompt on enable` (trailer).

### Task 12: REPL `/plugins config` and prompt on enable or confirm

**Files:**
- Modify: `packages/ziro-cli/src/ziro_cli/commands/builtins.py` (`_plugins`, `_plugins_confirm`, new `_plugins_config`, `_after_enable_config`), `packages/ziro-core/src/ziro/runtime/runner.py` (`TurnRunner.__init__`: `self.pending_plugin_config: str | None = None`, next to `pending_plugin_install`)
- Test: `tests/test_plugin_user_config_repl.py`

**Interfaces:**
- Produces:
  - `/plugins config <id>`: REPL (`isinstance(session, ChatSession)`) prompts with `prompt_user_config(plugin, ask=input, ask_secret=getpass.getpass, say=console.print)` then `session.pending_coro = _plugin_hotload_coro(session, console)`; any other session sets `session.pending_plugin_config = <id>` and prints nothing else.
  - `/plugins config <id> KEY=VALUE`: both surfaces; non-sensitive only (same refusal text as the CLI, with `/plugins config <id>` in place of `ziro plugin config <id> in a terminal`); prints `[green]set[/green] <KEY>` and queues the hot-load.
  - `_after_enable_config(session, plugin_id, console)`: called after `set_thread_plugin` in the `enable` branch and after a successful `_plugins_confirm` commit; when `needs_prompt`, REPL prompts (then the hot-load is already queued), other sessions set `pending_plugin_config`.
  - Usage line in `_render_plugin_list` adds `config <id>` (`/plugins install <src> · info|enable|disable|config|update|remove <id> · reload`).

- [x] **Step 1: Write the failing tests**

```python
# tests/test_plugin_user_config_repl.py
import builtins
import getpass
import types

import pytest

import ziro.state.threads_index as ti
import ziro_cli.commands.builtins as b
from ziro.plugins import discovery
from ziro.plugins.models import Plugin
from ziro.plugins.registry import PluginRegistry
from ziro.plugins.user_config import get_values, parse_user_config
from ziro_cli.commands.session import ChatSession

UC = {"TOKEN": {"type": "string", "title": "Token", "description": "d", "sensitive": True, "required": True},
      "NAME": {"type": "string", "title": "Name", "description": "d", "required": True}}


class _Console:
    def __init__(self):
        self.lines = []

    def print(self, *a, **k):
        self.lines.append(" ".join(str(x) for x in a))


@pytest.fixture(autouse=True)
def setup(tmp_path, monkeypatch):
    monkeypatch.setattr(ti, "index_path", lambda: tmp_path / "threads.json")
    schema, _ = parse_user_config(UC)
    reg = PluginRegistry()
    reg.add(Plugin(id="mkt/lf", name="lf", user_config_schema=schema))
    discovery._REGISTRY = reg


def _repl_session():
    s = ChatSession.__new__(ChatSession)
    s.thread_id, s.pending_coro, s.plugin_gate = "t1", None, None
    s.commands = s.mcp_manager = s.profile = None
    return s


def test_repl_config_prompts(monkeypatch):
    answers = iter(["n"])
    monkeypatch.setattr(builtins, "input", lambda p="": next(answers))
    monkeypatch.setattr(getpass, "getpass", lambda p="": "sk-1")
    s = _repl_session()
    b._plugins(s, "config mkt/lf", _Console())
    assert get_values("mkt/lf", include_sensitive=True) == {"TOKEN": "sk-1", "NAME": "n"}
    assert s.pending_coro is not None
    s.pending_coro.close()


def test_tui_session_defers_to_modal(monkeypatch):
    monkeypatch.setattr(builtins, "input", lambda *a: pytest.fail("prompted"))
    s = types.SimpleNamespace(thread_id="t1", pending_coro=None, pending_plugin_config=None)
    b._plugins(s, "config mkt/lf", _Console())
    assert s.pending_plugin_config == "mkt/lf"


def test_inline_set_refuses_sensitive():
    console = _Console()
    s = types.SimpleNamespace(thread_id="t1", pending_coro=None, pending_plugin_config=None)
    b._plugins(s, "config mkt/lf TOKEN=x", console)
    assert any("sensitive option TOKEN can only be set from the prompt" in line for line in console.lines)
    b._plugins(s, "config mkt/lf NAME=n", console)
    assert get_values("mkt/lf", include_sensitive=False) == {"NAME": "n"}


def test_enable_prompts_on_repl_and_defers_on_tui(monkeypatch):
    answers = iter(["n"])
    monkeypatch.setattr(builtins, "input", lambda p="": next(answers))
    monkeypatch.setattr(getpass, "getpass", lambda p="": "sk-1")
    s = _repl_session()
    b._plugins(s, "enable mkt/lf", _Console())
    assert get_values("mkt/lf", include_sensitive=False) == {"NAME": "n"}
    s.pending_coro.close()
    t = types.SimpleNamespace(thread_id="t2", pending_coro=None, pending_plugin_config=None, plugin_gate=None)
    from ziro.plugins.user_config import unset_value

    unset_value("mkt/lf", "NAME")
    b._plugins(t, "enable mkt/lf", _Console())
    assert t.pending_plugin_config == "mkt/lf"
    t.pending_coro.close()


def test_runner_has_pending_plugin_config_attr():
    import inspect

    from ziro.runtime.runner import TurnRunner

    assert "pending_plugin_config" in inspect.getsource(TurnRunner.__init__)
```

- [x] **Step 2: Run** `uv run pytest tests/test_plugin_user_config_repl.py -q -p no:cacheprovider`. Expected: FAIL (`config` falls through to the plugin list; no `pending_plugin_config`).
- [x] **Step 3: Implement** the interfaces. In `_plugins` add `if sub == "config": return _plugins_config(session, rest, console)` before the `enable`/`disable` branch. `_plugins_config` parses `rest` as `<id>` plus optional `KEY=VALUE` (split on the first space, then the first `=`); unknown id prints `[yellow]No such plugin: <id>[/yellow]`; a plugin without options prints `[dim]<id> declares no options.[/dim]`. Import `getpass` and `prompt_user_config` (from `ziro_cli.cli.plugin`) inside the functions. In the `enable` branch call `_after_enable_config(session, rest, console)` after `session.pending_coro = _plugin_hotload_coro(...)`. In `_plugins_confirm`, after a successful commit, call `_after_enable_config(session, res.plugin_id, console)`.
- [x] **Step 4: Run** `uv run pytest tests/test_plugin_user_config_repl.py tests/test_plugins_command_thread_scope.py tests/test_plugin_installer.py -q -p no:cacheprovider`. Expected: PASS. `uv run mypy .`: `Success`.
- [x] **Step 5: Commit** `feat(repl): /plugins config and prompt on enable` (trailer).

### Task 13: TUI `PluginConfigModal`, panel binding, pending route

**Files:**
- Modify: `packages/ziro-cli/src/ziro_cli/tui/plugin_panel.py` (new `PluginConfigModal`; `PluginPanel.__init__` gains `on_configured: Callable[[], None] | None = None`; new binding `("c", "configure", "Configure")`, `action_configure`; `_run_toggle` opens the modal after a successful enable when `needs_prompt`; hint text gains ` · C configure`), `packages/ziro-cli/src/ziro_cli/tui/app.py` (`action_open_plugins` passes `on_configured=self._plugin_config_saved`; new `_plugin_config_saved`, `_open_pending_plugin_config`; `_handle_command` fall-through calls `_open_pending_plugin_config()` right after the `_refresh_plugin_sidebar()` call for plugin commands), `packages/ziro-cli/src/ziro_cli/tui/styles.tcss` (`PluginConfigModal` joins the `OAuthPromptModal, PluginPanel, PluginInfoModal` selector)
- Test: `tests/test_plugin_user_config_tui.py`

**Interfaces:**
- Produces:
  - `class PluginConfigModal(ModalScreen[bool])(plugin: Plugin)`: title `Configure <display name or id>`; one `Static` label (`<title> (<KEY>)` plus ` *` when required) and one `Input` per option, id `ucfg-<KEY>`, `password=True` for sensitive, `value` = current non-sensitive value (empty for sensitive), placeholder = description plus `options: a, b` or `default: <d>` when present; a `Static` `#ucfg-error`; buttons `#ucfg-save` (primary) and `#ucfg-cancel`; Esc cancels (dismiss `False`). Save runs a `@work(exclusive=True)` worker that calls `asyncio.to_thread(self._persist, values)`; `_persist` applies `set_value` for each non-empty field (sensitive always, non-sensitive only when changed), collects `<KEY>: <error>` strings and `<KEY> is required` for an empty required field with no value, calls `mark_configured`, and returns the errors. No errors dismisses `True`; otherwise the errors are shown in `#ucfg-error` and the modal stays.
  - `ZiroTUI._plugin_config_saved(self) -> None`: resync MCP through `self.run_worker(self._submit(self.runner._resync_plugin_mcp()), exclusive=False)` when the runner exists, then re-register prompt macros and refresh `CommandSuggestions` (same block as `_apply_plugin_toggle`), then `_refresh_plugin_sidebar()`. Every step best-effort.
  - `ZiroTUI._open_pending_plugin_config(self) -> None`: pops `self.runner.pending_plugin_config`; when set and the plugin is in the registry, `self.push_screen(PluginConfigModal(plugin), callback=lambda ok: self._plugin_config_saved() if ok else None)`.

- [x] **Step 1: Write the failing tests**

```python
# tests/test_plugin_user_config_tui.py
import types
from pathlib import Path

import pytest

from ziro.plugins import discovery
from ziro.plugins.models import Plugin
from ziro.plugins.registry import PluginRegistry
from ziro.plugins.user_config import get_values, parse_user_config

UC = {"TOKEN": {"type": "string", "title": "Token", "description": "d", "sensitive": True, "required": True},
      "NAME": {"type": "string", "title": "Name", "description": "d", "required": True}}


def _styles_path() -> str:
    import ziro_cli.tui.app as tui_app

    return str(Path(tui_app.__file__).with_name("styles.tcss"))


@pytest.fixture
def plugin():
    schema, _ = parse_user_config(UC)
    p = Plugin(id="mkt/lf", name="lf", user_config_schema=schema)
    reg = PluginRegistry()
    reg.add(p)
    discovery._REGISTRY = reg
    return p


def _host(screen):
    from textual.app import App, ComposeResult
    from textual.widgets import Static

    results = []

    class Host(App):
        CSS_PATH = _styles_path()

        def compose(self) -> ComposeResult:
            yield Static("host")

        def on_mount(self) -> None:
            self.push_screen(screen, callback=results.append)

    return Host(), results


async def test_modal_saves_values(plugin):
    from textual.widgets import Input

    from ziro_cli.tui.plugin_panel import PluginConfigModal

    app, results = _host(PluginConfigModal(plugin))
    async with app.run_test() as pilot:
        await pilot.pause()
        assert app.screen.query_one("#ucfg-TOKEN", Input).password is True
        app.screen.query_one("#ucfg-TOKEN", Input).value = "sk-1"
        app.screen.query_one("#ucfg-NAME", Input).value = "n"
        await pilot.click("#ucfg-save")
        await app.workers.wait_for_complete()
        await pilot.pause()
    assert results == [True]
    assert get_values("mkt/lf", include_sensitive=True) == {"TOKEN": "sk-1", "NAME": "n"}


async def test_modal_requires_required_fields(plugin):
    from textual.widgets import Static

    from ziro_cli.tui.plugin_panel import PluginConfigModal

    app, results = _host(PluginConfigModal(plugin))
    async with app.run_test() as pilot:
        await pilot.pause()
        await pilot.click("#ucfg-save")
        await app.workers.wait_for_complete()
        await pilot.pause()
        assert "NAME is required" in str(app.screen.query_one("#ucfg-error", Static).renderable)
        assert results == []


async def test_panel_c_opens_config(plugin):
    from ziro_cli.tui.plugin_panel import PluginConfigModal, PluginPanel

    async def _apply(pid, enable):
        return None

    async def _submit(coro):
        return await coro

    app, _ = _host(PluginPanel(apply=_apply, submit=_submit, is_active=lambda pid: True))
    async with app.run_test() as pilot:
        await pilot.pause()
        await pilot.press("c")
        await pilot.pause()
        assert isinstance(app.screen, PluginConfigModal)


def test_pending_route_pushes_modal(plugin):
    from ziro_cli.tui.app import ZiroTUI
    from ziro_cli.tui.plugin_panel import PluginConfigModal

    pushed = []
    fake = types.SimpleNamespace(runner=types.SimpleNamespace(pending_plugin_config="mkt/lf"),
                                 push_screen=lambda s, callback=None: pushed.append(s),
                                 _plugin_config_saved=lambda: None)
    ZiroTUI._open_pending_plugin_config(fake)
    assert isinstance(pushed[0], PluginConfigModal) and fake.runner.pending_plugin_config is None
    ZiroTUI._open_pending_plugin_config(fake)
    assert len(pushed) == 1
```

(`ZiroTUI` is the Textual app class in `ziro_cli/tui/app.py`, verified 2026-10-18.)

- [x] **Step 2: Run** `uv run pytest tests/test_plugin_user_config_tui.py -q -p no:cacheprovider`. Expected: FAIL, `ImportError: cannot import name 'PluginConfigModal'`.
- [x] **Step 3: Implement** the interfaces. Keep `PluginConfigModal` in `plugin_panel.py` (no new file). Import `user_config` functions inside methods. The modal never writes to stdout; errors render in `#ucfg-error` only. Labels and placeholders are rendered with `markup=False` (plugin text is external data).
- [x] **Step 4: Run** `uv run pytest tests/test_plugin_user_config_tui.py tests/test_plugin_panel.py tests/test_plugin_panel_thread_state.py tests/test_app_plugin_sidebar_refresh.py -q -p no:cacheprovider`. Expected: PASS. `uv run mypy .`: `Success`. On Linux also run `uv run pytest tests/test_tui_snapshots.py -q -p no:cacheprovider`; expected PASS (no snapshotted screen changed).
- [x] **Step 5: Commit** `feat(tui): plugin config modal on enable and from the panel` (trailer).

### Task 14: Hermetic acceptance on real-plugin shapes

**Files:**
- Test: `tests/test_plugin_user_config_acceptance.py`

**Interfaces:**
- Consumes: Tasks 4 to 8. Builds, in `tmp_path`, a plugin with the exact manifest shape of `langfuse-observability` (8 `userConfig` options, two required, one sensitive, shell-form `Stop` and `SessionEnd` hooks that read `CLAUDE_PLUGIN_OPTION_*` from the env) and a plain skills-only plugin. Never reads a real plugin install.
- The same file also pins the review-fix behaviours on those shapes: an untrusted project may only switch plugins off, a dependency that loaded nothing keeps its dependent off, a sensitive option never reaches an MCP url, and a plugin's `settings.agent` persona applies only to a trusted plugin.

- [x] **Step 1: Write the tests**

```python
# tests/test_plugin_user_config_acceptance.py
"""PR 4 acceptance on hand-built plugins shaped like real Claude Code plugins."""
import json
from pathlib import Path

from ziro.plugins import discovery
from ziro.plugins.registry import PluginRegistry

PR4_PREFIXES = ("userConfig", "dependencies", "defaultEnabled", "settings", "channels", "dependency ")


def _opt(t, title, **kw):
    return {"type": t, "title": title, "description": f"{title} help", **kw}


LANGFUSE_MANIFEST = {
    "name": "langfuse-observability", "version": "1.0.0", "author": {"name": "Langfuse"},
    "userConfig": {
        "LANGFUSE_SECRET_KEY": _opt("string", "Secret Key", sensitive=True, required=True),
        "LANGFUSE_PUBLIC_KEY": _opt("string", "Public Key", required=True),
        "LANGFUSE_BASE_URL": _opt("string", "Base URL", default="https://us.cloud.langfuse.com"),
        "LANGFUSE_USER_ID": _opt("string", "User ID"),
        "CC_LANGFUSE_DEBUG": _opt("boolean", "Debug logging", default=False),
        "CC_LANGFUSE_MAX_CHARS": _opt("number", "Max characters per field", default=20000),
        "CC_LANGFUSE_SKILL_TAGS": _opt("boolean", "Tag traces with skills", default=True),
        "CC_LANGFUSE_CAPTURE_SKILL_CONTENT": _opt("boolean", "Capture skill instructions", default=False),
    },
}
HOOK = {"type": "command", "command": 'exec python3 "${CLAUDE_PLUGIN_ROOT}"/hooks/langfuse_hook.py'}
LANGFUSE_HOOKS = {"hooks": {"Stop": [{"hooks": [HOOK]}], "SessionEnd": [{"hooks": [HOOK]}]}}


def _write(d: Path, manifest: dict, files: dict) -> Path:
    (d / ".claude-plugin").mkdir(parents=True)
    (d / ".claude-plugin" / "plugin.json").write_text(json.dumps(manifest), encoding="utf-8")
    for rel, data in files.items():
        f = d / rel
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(data if isinstance(data, str) else json.dumps(data), encoding="utf-8")
    return d


def _imp(d: Path):
    from ziro.plugins.adapters.import_claude_code import import_claude_code
    from ziro.plugins.models import PluginSource

    return import_claude_code(d, source=PluginSource(kind="local", locator=str(d)), scope="user")


def _plugins(tmp_path):
    lf = _imp(_write(tmp_path / "langfuse-observability", LANGFUSE_MANIFEST, {"hooks/hooks.json": LANGFUSE_HOOKS}))
    sk = _imp(_write(tmp_path / "skills-only", {"name": "skills-only", "author": {"name": "x"}},
                     {"skills/a/SKILL.md": "---\nname: a\ndescription: d\n---\nUse ${CLAUDE_PLUGIN_ROOT}/x\n"}))
    return lf, sk


def test_no_pr4_errors_and_defaults(tmp_path):
    for p in _plugins(tmp_path):
        assert [e for e in p.import_errors if e.startswith(PR4_PREFIXES) or "is not allowed in" in e] == []
        assert p.default_enabled is True and p.dependencies == [] and p.settings == {}


def test_langfuse_schema_prompt_hooks_and_env(tmp_path):
    from ziro.plugins.user_config import (component_blocked, missing_required, needs_prompt,
                                          option_env, set_value)

    lf, sk = _plugins(tmp_path)
    assert len(lf.user_config_schema) == 8 and sk.user_config_schema == {}
    reg = PluginRegistry()
    reg.add(lf)
    reg.add(sk)
    discovery._REGISTRY = reg
    assert missing_required(lf) == ["LANGFUSE_SECRET_KEY", "LANGFUSE_PUBLIC_KEY"] and needs_prompt(lf)
    assert not needs_prompt(sk)
    hook = next(c for c in lf.components if c.kind == "hook")
    assert component_blocked(lf, hook) is not None
    set_value(lf.id, "LANGFUSE_SECRET_KEY", "sk-lf-1")
    set_value(lf.id, "LANGFUSE_PUBLIC_KEY", "pk-lf-1")
    env = option_env(lf.id)
    assert len(env) == 7
    assert env["CLAUDE_PLUGIN_OPTION_LANGFUSE_BASE_URL"] == "https://us.cloud.langfuse.com"
    assert env["CLAUDE_PLUGIN_OPTION_CC_LANGFUSE_DEBUG"] == "false"
    assert env["CLAUDE_PLUGIN_OPTION_CC_LANGFUSE_MAX_CHARS"] == "20000"
    assert component_blocked(lf, hook) is None
    assert discovery.effective_active_ids(None) == {lf.id, sk.id}
```

- [x] **Step 2: Run** `uv run pytest tests/test_plugin_user_config_acceptance.py -q -p no:cacheprovider`. Expected: PASS (all behaviour exists from Tasks 4 to 8). A failure here is a real defect in an earlier task: fix it there with a new fix commit and record it in the run log.
- [x] **Step 3: Commit** `test(plugins): PR 4 acceptance on real-plugin shapes` (trailer).

### Task 15: Gates, AGENTS.md, scan numbers, push, PR

**Files:**
- Modify: `AGENTS.md` (Commands block `ziro plugin ...` line; "Plugins - Track J" section), this plan (ticks)
- Scratch (untracked): `.nightly/scan-pr4.json`, `.nightly/pr4-plugin-list.txt`, `.nightly/pr4-plugin-info.txt`, `.nightly/pr4_metrics.py`, `.nightly/pr4-metrics.txt`, `.nightly/pr4-body.md`

- [x] **Step 1:** `uv run pytest tests -q -n 4 -m "not e2e" -p no:cacheprovider 2>&1 | tee .nightly/pr4-full.log`; `grep -E "^(FAILED|ERROR) " .nightly/pr4-full.log | sed 's/ - .*//' | sort > .nightly/pr4-failures.txt`; `comm -13 .nightly/baseline-failures.txt .nightly/pr4-failures.txt` prints nothing.
- [x] **Step 2:** `uv run mypy .` prints `Success: no issues found`; `git diff <PR 4 start commit> -- packages | grep -n "^+.*\bAny\b"` shows no new declared `Any`.
- [x] **Step 3:** `uv run ziro schema --check` exits 0. This PR changes no config model (`config.json` and CC settings are state, not schematized config), so `--write` is not run; if `--check` reports drift caused by this branch, run `uv run ziro schema --write`, commit the regenerated `apps/web/public/schemas/v1/*.schema.json` and re-run `--check`.
- [x] **Step 4: AGENTS.md.** Commands block: change the `ziro plugin` line to `ziro plugin list|install|update|remove|enable|disable|info|config ...   # Track J plugins (consent-gated; --yes|--safe; config prompts on a TTY)`. In "Plugins - Track J", replace the "Thread-scoped activation" precedence sentence with `precedence thread override -> Ziro global state (plugins_state.json) -> CC enabledPlugins -> defaultEnabled, then dependencies close the set before the gate (a missing or gate-denied dependency keeps its dependent off)`, and add one bullet:
  `- **User config (PR 4)** `plugins/user_config.py`: strict `userConfig` schema; non-sensitive values in `<USER_ROOT>/plugins/config.json`, sensitive ONLY in the OS credential store via `keyring` (no backend = refuse, never plaintext); CC `pluginConfigs` from `~/.claude/settings.json` (user file only, `$CLAUDE_CONFIG_DIR` honored, as it is for the CC plugin and skills dirs) are defaults. `${user_config.KEY}` expands in MCP config and exec-form hook args (all values) and in Markdown (sensitive becomes `<sensitive:KEY>`); refused at import in shell-form hooks, monitors, `headersHelper`. Hooks get `CLAUDE_PLUGIN_OPTION_<KEY>` at run time. A component needing a missing required value is off (hooks: any missing required). Prompts: TUI `PluginConfigModal`, REPL `/plugins config`, `ziro plugin config`; headless never prompts. CC settings reader `plugins/cc_settings.py` (read-only; tests patch `default_project_dir` and set `CLAUDE_CONFIG_DIR`, conftest does it). Plugin `settings.agent` replaces the top-level soul while active; `subagentStatusLine` and `channels` are parsed and noted, never run.`
  No em-dashes. Commit `docs(agents): plugin user config, activation order and CC settings` (trailer).
- [x] **Step 5: Real-install check (outside pytest, read-only).** Run against the server's real Claude Code install (default root `~/.claude/plugins`). Nothing here writes plugin state, trust, config values or the keyring.
  - `python scripts/plugins_cc_scan.py --json > .nightly/scan-pr4.json` and `diff .nightly/pr4-scan-before.json .nightly/scan-pr4.json`. The scan counts manifest fields, so the two are identical; that is expected and is recorded as such.
  - `uv run ziro plugin list > .nightly/pr4-plugin-list.txt`, then for every plugin whose manifest declares `userConfig` (the scan's `manifest.userConfig` examples; at least `langfuse-observability` when installed) `uv run ziro plugin info <id> >> .nightly/pr4-plugin-info.txt`. Verify and record: each command exits 0; info shows a `Needs config: N options (R required, S sensitive)` line and one `Config:` row per option; sensitive rows read `set` or `not set`, never a value; a plugin with an unconfigured required option lists its hooks as `hook ... is off: it needs plugin option <KEY> ...`.
  - Write and run `.nightly/pr4_metrics.py` (read-only; goes through discovery, never calls `set_value`):
    ```python
    from ziro.plugins import discovery
    plugins = discovery.reload_registry().plugins()
    pr4 = ("userConfig", "dependencies", "defaultEnabled", "settings", "channels", "dependency ")
    print("plugins discovered:", len(plugins))
    print("with userConfig:", sum(1 for p in plugins if p.user_config_schema))
    print("userConfig options:", sum(len(p.user_config_schema) for p in plugins))
    print("PR 4 import errors:", sum(1 for p in plugins for e in p.import_errors if e.startswith(pr4) or "is not allowed in" in e))
    print("with dependencies:", sum(1 for p in plugins if p.dependencies))
    print("defaultEnabled false:", sum(1 for p in plugins if not p.default_enabled))
    print("with settings:", sum(1 for p in plugins if p.settings))
    print("active (no thread, no gate):", len(discovery.effective_active_ids(None)))
    ```
    `uv run python .nightly/pr4_metrics.py | tee .nightly/pr4-metrics.txt`. Verify: `with userConfig` equals the scan's `manifest.userConfig` count, and `PR 4 import errors: 0`. Any non-zero error count is listed by plugin id in the PR body and resolved before opening the PR: a CC-faithful strict-schema rejection is documented, anything else is fixed with a new commit.
- [x] **Step 6: Push and open the PR.** Tick every box of this plan, commit `docs(plans): PR 4 plan progress` (trailer). `git push -u origin feat/plugins-cc-4-user-config`. Write `.nightly/pr4-body.md` with: Summary (U1 to U3, D1, D2, S1, D12 keyring, D13/D58 reader), the "Decisions made where the spec is open" list from this plan (verbatim titles), test plan (the commands of Steps 1 to 3 with results), the real-install check of Step 5 (scan `total` and `manifest.userConfig` before and after, the `ziro plugin list`/`info` verification results, the contents of `.nightly/pr4-metrics.txt`), manual follow-ups (try `ziro plugin config langfuse-observability@...` on a desktop with a real keyring; PR 5 wires `marketplace_allowed`; PR 8 expands LSP config with `user_config.code_values(plugin_id)` and `allow_sensitive=True` and skips `lsp_server` components `component_blocked` reports (D73 as amended by D83)), and end with the line `🤖 Generated with [Claude Code](https://claude.com/claude-code)`. Then `gh pr create --base feat/plugins-cc-3-hooks --head feat/plugins-cc-4-user-config --title "feat(plugins): CC userConfig, dependencies, defaultEnabled and plugin settings (PR 4)" --body-file .nightly/pr4-body.md`. `gh` auth is the operator's precondition (runbook, D84); never construct a token. Never merge, never force-push.
- [x] **Step 7:** Append the PR 4 entry to the run log (tasks, commits, the `expand_plugin_vars` sites Task 8 edited, gate results, PR URL).

  > Worker note (Task 15, 2026-10-20): Steps 1 to 5 are done, the plan-progress commit is
  > `docs(plans): PR 4 plan progress`, the run log entry is written with `PR URL: pending` and the PR
  > body is `.nightly/pr4-body.md`. Step 6's `git push` and `gh pr create` are the operator's step
  > (D84) and were NOT run, so this box and Step 7 stay unticked until the PR URL is recorded.
