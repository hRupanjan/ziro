# F56 Harness Children Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A declared `*.agent.md` child can run on Claude Code, Codex, Gemini CLI, OpenCode or a user-defined ACP agent, sandboxed, killable, and only for a parent that already has ungated shell and write.

**Architecture:** `run_subagent` keeps all its gates and branches once, after them, into a `ChildBackend` for children that are not in-process graphs. The one backend is an ACP client on the official SDK, behind an optional extra. The process is started through the F53 sandbox and tracked in `core/proctree`.

**Tech Stack:** Python 3.11, `agent-client-protocol` 1.1 (optional extra), asyncio, `srt`, pytest, mypy.

**Spec:** `docs/superpowers/specs/2026-12-25-harness-children-design.md` (cited as "spec N.M"). Read it with this plan.

## Global Constraints

- `ziro-core` imports `acp` only inside functions of `subagents/backends/acp.py`. It never imports `ziro_acp`.
- The model never supplies a command, path, environment name, harness id or profile. It supplies an `agent_id` and a task.
- Fail closed: any missing check, answer or sandbox is a refusal or a rejection.
- A subagent evaluates its own permission policy (AGENTS.md); a harness cannot, so rights are checked before it starts.
- Existing subagent tests pass **unmodified**.
- Never write stdout or stderr from the graph background thread.
- No em-dashes in user-facing text (refusals, menu marks, notices, docs).
- `uv run mypy .` clean, including with the extra not installed; no declared `Any` where a concrete type exists. `RunnableConfig` annotated exactly.
- After changing a config model run `ziro schema --write`; `config_doctor/effects.py` must follow the loader.
- Text from a harness goes through `clean_text` or `printable_ascii` before display.
- Every task: `uv run pytest tests -q -n 8 --ignore=tests/e2e --ignore=tests/evals` clean.
- Branch `feat/f56-harness-children` off master. Before any push, map `git config user.email` to its gh account (hRupanjan or Nature-RupanjanHari), `gh auth switch -u <that account>`, confirm with `gh api user -q .login`.

## Review Focus

1. **A gated parent gets shell or write through a harness.** Test: Task 3 `test_gated_parent_refused`, across `ask`, `deny`, plan mode, turn exclusions and a nested parent.
2. **An untrusted repository starts a program.** Test: Task 2 `test_untrusted_layer_cannot_widen`, Task 3 `test_untrusted_file_refused`.
3. **A process outlives its run.** Test: Task 5 `test_nothing_left_running`, across kill, cancel, a cancelling timeout, crash and an agent that ignores cancel.
4. **A permission approved without a human.** Test: Task 6 `test_never_approved_without_human`.
5. **A key leaks into the child.** Test: Task 5 `test_environment_is_scrubbed`.

6. **The child plants code that the user's own harness runs later, outside the sandbox.** Test: Task 4 `test_harness_config_not_writable`, `test_deny_survives_other_sandbox_exit`, `test_symlink_in_state_dir_refused`.

### Task 1: Feasibility gate

No product code. Settles the unknowns that could change the design.

**Files:**
- Modify: root `pyproject.toml` (dev group gains `agent-client-protocol>=1.1,<2`), `uv.lock`
- Create: `tests/fixtures/acp/fake_agent.py` (kept; an ACP agent on the SDK, driven by a JSON scenario file)
- Create: `docs/superpowers/specs/<date>-harness-srt-findings.md`

- [ ] **Step 1: Long-lived stdio through `srt`.** Run the fake agent under `srt --settings ... --` with the settings `render_srt_settings` gives for a normal policy. Send `initialize`, `session/new` and two prompts. Record: do both directions stream without buffering; does closing stdin end it; does killing the process group leave anything.
- [ ] **Step 2: Real harnesses.** For each one installed on the machine: version, program name, whether it starts under `srt`, the domains it needs, the narrowest directories it must write, every path in them that can run code or change its behaviour (settings, hooks, plugins, skills, commands, agents, MCP servers, instruction files) and its workspace equivalents, whether it still works with those read-only, and whether its own command sandbox works inside `srt`. Also check that `srt` on Linux blocks creating a denied path that does not exist yet; if it does not, stop and report, because the preset denies would not hold. Run that check with **two sandboxes that overlap** as well: `srt` puts a stub on the host for an absent denied path and deletes it on exit, and its source says that this detaches the mount in any other sandbox that still runs. For each harness find the variable that moves its home (`CLAUDE_CONFIG_DIR`, `CODEX_HOME`, ...) and its `login`, `logout` and `status` commands, and check that two directories hold two sign-ins side by side. Known on 2026-12-26 on Linux: `claude auth status` and `codex login status` exit with 0 for a signed-in home and 1 for an empty one; Codex needs the directory to exist. T3 Code's source says that Claude names its macOS keychain entry after the directory and that a second Codex home needs file storage (`auth.json`): confirm both, and that a child inside `srt` can use a keychain sign-in. Check also that the harness then leaves its default directory alone, and that it also runs on the user's own directory with the denies in place. Use a machine where `srt` starts: Ubuntu's AppArmor rule on user namespaces blocks it. Use a throwaway repository and one small prompt. Ask the owner before spending on a paid account.
- [ ] **Step 3: SDK check.** Against the installed 1.1 wheel, confirm the signatures of `connect_to_agent`, `initialize`, `new_session`, `prompt`, `cancel` and the `Client` protocol, and what happens to a pending `prompt` when the stream closes. Set the stream limit explicitly; asyncio's default is 64 KB.
- [ ] **Step 4: Decide.** Step 1 failing stops the plan: report to the owner. A harness failing in Step 2 is left out of the presets (spec decision 7).
- [ ] **Step 5: Commit** `docs(f56): harness and srt findings` with the fake agent.

### Task 2: Declaration and policy

**Files:**
- Modify: `packages/ziro-core/src/ziro/subagents/models.py` (`SpawnPolicy`)
- Create: `packages/ziro-core/src/ziro/subagents/backends/__init__.py`, `presets.py`
- Modify: `core/agent_profiles.py` (`subagent_profile`, `:874`, and `AgentProfile`), `plugins/agents.py`, `core/trust.py`, `config_doctor/checks.py` (`check_subagent`), `config_doctor/effects.py`, generated schemas
- Create: `packages/ziro-core/src/ziro/subagents/backends/profiles.py`, `packages/ziro-cli/src/ziro_cli/cli/harness.py`; modify the router in `ziro_cli/main.py`
- Test: `tests/test_harness_config.py`, `tests/test_harness_profiles.py`, `tests/test_config_schemas.py`

**Interfaces:**
- Produces:

```python
class HarnessSpec(BaseModel):
    command: list[str] = Field(min_length=1)
    home: str = ""                      # the user's own directory, e.g. ~/.claude
    home_env: str = ""                  # the variable that moves it; empty: only the profile `current`
    login: list[str] = []               # the program's own commands; status: exit 0 means signed in
    logout: list[str] = []
    status: list[str] = []
    env_passthrough: list[str] = []
    allowed_domains: list[str] = []
    state_dirs: list[str] = []          # absolute, ~ or {home}
    deny_write: list[str] = []          # a name ending in "/" is a directory; absolute, ~, {home} or workspace-relative; no globs (Linux drops them)
    install_hint: str = ""

# SpawnPolicy
harness_children: bool = False
require_sandbox: bool = True
harnesses: dict[str, HarnessSpec] = {}

# AgentProfile
harness: str | None = None              # None: an ordinary child
harness_profile: str = "current"
harness_error: str | None = None        # set when the declaration is unusable

PRESETS: dict[str, HarnessSpec]
def harness_spec(harness: str, policy: SpawnPolicy) -> HarnessSpec | None: ...

# profiles.py; store: resolve_user_root() / "harnesses" / "profiles.json", {harness: {name: {"home": str, "made_by_ziro": bool}}},
# written with file_lock and atomic_write_json (state/fileio.py) as core/trust.py does; an unreadable file is an error, not an empty store
CURRENT = "current"
@dataclass(frozen=True)
class ProfileHome: path: Path | None; env: dict[str, str]     # env: home_env when it must be set, else empty
def add_profile(harness: str, spec: HarnessSpec, name: str, *, home: Path | None = None) -> Path: ...   # own directory: mode 0700; ValueError on a bad or taken name or directory
def list_profiles(harness: str) -> list[str]: ...             # `current` first
def remove_profile(harness: str, name: str) -> None: ...      # never `current`; deletes a directory only when made_by_ziro, never through a symlink
def signed_in(spec: HarnessSpec, home: ProfileHome) -> bool | None: ...   # exit code of `status` in the child's environment, 30 s; None: unknown
def resolve_profile(harness: str, spec: HarnessSpec, name: str) -> ProfileHome: ...   # ValueError: unknown
def with_home(spec: HarnessSpec, home: ProfileHome) -> HarnessSpec: ...               # fills in {home}
```

- [ ] **Step 1: Failing tests**
  - `test_parse_harness_frontmatter`: valid; `harness` without `backend`; `backend: harness` without `harness`; `backend: other`; a harness id holding `:` or a path separator. Every unusable one sets `harness_error`, never a plain ziro child.
  - `test_user_entry_replaces_preset`: the result has none of the preset's domains.
  - `test_user_entry_keeps_preset_denies`: an entry for `claude-code` without `deny_write` still has all of the preset's; one with its own has both.
  - `test_every_preset_denies_its_config`: each preset with a state directory has at least settings, hooks or plugins, and instruction files under `deny_write`, matching the Task 1 findings.
  - `test_deny_write_glob_rejected`.
  - `test_untrusted_layer_cannot_widen`: from an untrusted project, `harnesses` is dropped, `harness_children: true` and `require_sandbox: false` have no effect, `harness_children: false` and `require_sandbox: true` apply.
  - `test_state_dirs_validated`: a relative path, `/`, the home directory itself and ziro's user root are rejected.
  - `test_current_profile`: `home_env` unset gives `home` and an empty `env`; set by the user, it gives that directory; set to `/`, the home directory, ziro's user root or a relative path, it is refused.
  - `test_named_profile`: its own directory, `home_env` set to it. `test_unknown_profile_names_the_add_command`. `test_profile_on_a_harness_without_home_env`: refused.
  - `test_profile_names`: `current`, `..`, `A`, `a/b` and an empty name are refused.
  - `test_add_with_home`: an existing directory is used as it is; `/`, the home directory, ziro's user root, the workspace, a relative path and a missing directory are refused.
  - `test_profile_store`: two writers at once lose nothing; a damaged file is an error and stays as it is.
  - `test_profile_commands`, with a fake program: `add` starts `login` with `home_env` set and the terminal's own streams; it does not when `status` exits with 0; without a terminal it prints the command. Words after `--` reach the program. The exit code of `login` is passed on.
  - `test_login_reads_no_credentials`: the fake program writes `auth.json` with mode 000; every command still works.
  - `test_status_uses_the_child_environment`: `ANTHROPIC_API_KEY` is exported and the fake program does not see it.
  - `test_list_shows_status`: `signed in`, `signed out` and `unknown`, `current` first.
  - `test_remove`: asks; deletes a directory ziro made, keeps one given with `--home`. `logout` and `remove` refuse `current`.
  - `test_doctor_findings`: an unknown profile, ignored keys (`tools`, `model`, `skills`, `response_format`), unknown harness, program not found, `require_sandbox: false`, an untrusted file, a state directory with no `deny_write` below it, and a `template` sandbox launcher.
- [ ] **Step 2: Run, expect FAIL.**
- [ ] **Step 3: Implement.** Trust: add `harnesses` to `DANGEROUS_KEYS["subagents"]`, `harness_children` to `NARROW_KEYS["subagents"]`, `{"require_sandbox": True}` to `TIGHTEN_ONLY_VALUES` under `subagents`. Check that `narrow_untrusted` and `strip_untrusted` both run for that section. Presets hold only what Task 1 confirmed, each with its date in a comment. `login` and `logout` run the argv directly, without a shell, with the user's own environment plus `home_env` (a sign-in needs the display and the browser), and inherit the terminal; nothing is captured or logged. They are plain CLI commands: the TUI only shows the text that names them.
- [ ] **Step 4: Run, expect PASS.** Run `ziro schema --write`.
- [ ] **Step 5: Commit** `feat(subagents): declare harness children and their profiles (F56)`

### Task 3: The seam and its gates

**Files:**
- Create: `packages/ziro-core/src/ziro/subagents/backends/base.py` (types exactly as spec 4.2)
- Modify: `packages/ziro-core/src/ziro/subagents/orchestrator.py`, `subagents/tool.py` (`_enumerate_children`, `_check_route`, `read_subagent`), `runtime/runner.py` (`:863`, the `SpawnContext`), `packages/ziro-cli/src/ziro_cli/commands/session.py` (`:417`, the REPL's own `SpawnContext`)
- Modify, when already merged: F47's `_steerable` (orchestrator) and F59's `spawn_teammate` (`teams/tools.py`)
- Test: `tests/test_child_backend.py` (with an in-memory `FakeBackend`)

**Interfaces:**
- Produces:

```python
HARNESS_RIGHTS = frozenset({"shell:run_shell", "fs_write:write_file", "fs_write:edit_file"})

def harness_refusal(profile, policy, *, ceiling_rights: set[str], headless: bool, route, effort, fmt) -> str | None: ...
def child_backend(profile, policy, shell_cfg: ShellConfig) -> ChildBackend: ...     # tests patch this

# SpawnContext
shell_cfg: ShellConfig | None = None    # the PARENT's; None refuses a harness child
async def _run_backend_child(backend, job, first_message, *, ...) -> SubagentRunResult: ...

# BackgroundSubagent
progress: str = ""
def note_progress(thread_id: str, run_id: str, line: str) -> None: ...
```

- [ ] **Step 1: Failing tests**
  - `test_gated_parent_refused`, parametrized as in Review Focus 1: status `denied`, `withheld` lists the missing tools, `backend.open` never called.
  - `test_ungated_parent_runs`: result `completed`, summary is the reply text, one `ToolMessage`.
  - `test_untrusted_file_refused`, `test_plugin_agent_refused`, `test_harness_error_refused`, `test_flag_off_refused`, `test_headless_refused` (through `print_once` too, which sets `tui_parity=True`, so `_plugins_headless()` is false there).
  - `test_route_effort_and_format_refused`: from the tool and from a direct `run_subagent` call; an inherited `cfg["route"]` is ignored.
  - `test_counts_against_caps`: depth, spawn budget, `max_background`.
  - `test_stop_hook_sends_again`: a denying `SubagentStop` hook causes a second `send` on the same session, bounded by `MAX_SUBAGENT_STOP_CONTINUATIONS`.
  - `test_backend_error_is_one_error_result`: one attempt, no failover.
  - `test_cancel_leaves_context`: killing the handle runs the backend's exit and settles the record.
  - `test_recovered_harness_child_is_not_restarted`: the message of spec 4.7.
  - `test_progress_shown_by_read_subagent`, `test_menu_marks_harness`, with the profile.
  - `test_parent_shell_config_reaches_backend`: a parent profile with its own `deny_read` is what `child_backend` receives, not the child profile's; a `SpawnContext` without one is refused.
  - `test_repl_session_can_start_a_harness_child`: a `ChatSession`'s `SpawnContext` carries its profile's shell config.
  - `test_foreground_timeout_detaches`: interactive, over `timeout_s`; the result names a handle, the backend is still open, and `kill_subagent` closes it. `test_foreground_timeout_kills_when_background_never`: the backend is closed.
  - `test_harness_child_not_steerable`: profiles with `harness` and with `harness_error` both give F47's `not_steerable`.
  - `test_spawn_teammate_refuses_harness`: both profiles are refused and no member is created.
  - The last two belong to whichever feature lands second. If F47 or F59 is not merged yet, leave its test out, say so in the PR, and that feature adds the check and the test.
- [ ] **Step 2: Run, expect FAIL.**
- [ ] **Step 3: Implement.**
  - "A human is there" is a new `attended` key in `configurable`: true only when the TUI or the REPL sets it, and missing means no.
  - Session end: `runtime/runner.py:959` only cancels background children. Await the cancelled backend children, at most `CLOSE_GRACE_S` plus 5 s, then `kill_tree` what is left. Test through `TurnRunner.session()`: `test_session_end_waits_for_cleanup`.
  - `ChildJob.scratch` is `resolve_scratch_dir` of the parent's thread and workspace.
  - The refusal for missing rights says `load it with load_tools` for a tool the parent may use but has not loaded: `default` does not list `shell:run_shell` in its core tools.
  - Treat a harness like `compiled` where the model is resolved (`:1009`): one candidate, no model, no `requires`.
  - Branch after the `SubagentStart` hook and before the attempt loop.
  - Pull the hook-running part of `_stop_continuations` into a helper both paths call; the graph path's behaviour does not change.
  - The spawn record needs a minimal `child_config` for `_record_fields`, with `harness_child: True`; check that flag beside `compiled_child` in `_run_recovered` (`:1366`).
  - `TurnRunner` sets `shell_cfg=self.profile.load_shell_config()` where it builds the `SpawnContext`, and so does the REPL's `ChatSession` (`commands/session.py:417`). The queue worker does not (harnesses are refused there).
  - `_steerable` returns `False` and `spawn_teammate` refuses when the profile has `harness` or `harness_error`, beside their `compiled` check. `spawn_teammate`'s text: `'<id>' runs on an external harness and cannot be a teammate.`
  - Persist `ChildReply.transcript` under the same store key as `_persist_transcript`.
- [ ] **Step 4: Run, expect PASS**, and every existing subagent test unmodified.
- [ ] **Step 5: Commit** `feat(subagents): ChildBackend seam with harness gates (F56)`

### Task 4: Starting a sandboxed long-lived process

**Files:**
- Create: `packages/ziro-core/src/ziro/subagents/backends/process.py`
- Test: `tests/test_harness_process.py`

**Interfaces:**
- Consumes: `build_policy`, `resolve_backend`, `SandboxUnavailable`, `proctree.track/untrack/kill_tree`, `allowed_env`.
- Produces:

```python
def harness_sandbox(spec: HarnessSpec, home: ProfileHome, parent: SandboxConfig) -> SandboxConfig: ...   # spec 4.6 "Policy" and "Which profile"

async def sandbox_refusal(spec: HarnessSpec, home: ProfileHome, shell_cfg: ShellConfig, *, workspace: Path, scratch: Path) -> str | None: ...

@asynccontextmanager
async def harness_process(spec: HarnessSpec, home: ProfileHome, shell_cfg: ShellConfig, *, sandboxed: bool, workspace: Path, scratch: Path, stream_limit: int) -> AsyncIterator[HarnessProcess]: ...

@dataclass
class HarnessProcess:
    stdin: asyncio.StreamWriter
    stdout: asyncio.StreamReader
    def stderr_tail(self, max_chars: int = 2000) -> str: ...
```

- [ ] **Step 1: Failing tests**
  - `test_sandbox_required_and_missing`: the refusal carries the backend's reason; no process is started.
  - `test_policy_contents`: domains and state directories present, `.git/hooks` and ziro's user root still protected.
  - `test_parent_denies_kept`: the parent's `deny_read` and `deny_write` are in the policy with the harness's; the parent's `allowed_domains` and `extra_write_roots` are not.
  - `test_template_backend_refused`: a `ShellConfig` with `sandbox_launcher`, and one with `backend: template`, give the text of spec 4.6 and start nothing.
  - `test_argv_is_not_a_shell_string`: an argument holding `; touch x` stays one argument.
  - `test_exit_kills_grandchildren`, on normal exit, exception and cancellation, with a grandchild in its **own session**, and also when the leader exits by itself in time.
  - `test_deny_survives_other_sandbox_exit`: A and B run, A exits, B still cannot create a denied path that was absent at the start.
  - `test_symlink_in_state_dir_refused`: a `deny_write` path, or a directory above it inside the state directory, is a symlink.
  - `test_kill_leaves_no_invalid_config`: after SIGKILL no empty `settings.local.json` is left.
  - `test_program_in_a_write_root_refused`: also when only the resolved target lies there.
  - `test_symlinked_home`: `~/.claude` is a link to a dotfiles directory: `home_env` keeps the path as written, the policy has the resolved one.
  - `test_profiles_are_separate`, under `srt`: a child on `work` writes its own directory and can read neither profile `private` nor the user's own directory.
  - `test_stderr_is_bounded`: 10 MB on stderr does not block the child or grow the file past the cap.
  - `test_missing_program`: the refusal holds the install hint.
  - Linux with `srt`: `test_write_outside_roots_fails`.
  - Linux and macOS with `srt`: `test_harness_config_not_writable`, per preset with `HOME` pointing at a temporary directory: a write to each `deny_write` path fails when the path exists and when it does not, including by renaming its parent directory; a write elsewhere in the state directory succeeds.
- [ ] **Step 2: Run, expect FAIL.**
- [ ] **Step 3: Implement.** `spec` has gone through `with_home`, and `harness_process` adds the profile's `env` to the scrubbed environment. Build the policy with `build_policy(harness_sandbox(spec, home, shell_cfg.sandbox), root=workspace, scratch=scratch, data_dir=resolve_workspace_data_dir(), user_root=resolve_user_root(), home=Path.home())`, as `tools/shell.py:1038` does. Take the backend from `resolve_backend(shell_cfg)` and refuse it when `applies_policy` is false, before `ready()`. The parent's `mode: host` does not matter: `require_sandbox` decides. Resolve the program with `shutil.which` on the scrubbed PATH and refuse a result, or its resolved target, inside any write root: the child could replace a program the user runs later. Before wrapping, create every absent `deny_write` path as an empty directory or a valid empty file, and refuse if that fails; `srt` then makes no stubs that another sandbox's exit can remove. Refuse symlinks there: the policy denies only the link's target, so the link itself could be replaced. Use `asyncio.create_subprocess_exec` in a new session or process group. The exit path is shielded from a second cancel. It records `tree_pids` before it closes stdin, waits up to 5 s, sends SIGTERM so that `srt` can clean up, then calls `kill_tree` and kills every recorded process that is still alive: on POSIX `kill_tree` reaches one group only. F53 stage 1 may have landed: its `wrap_spawn` applies the shell's own policy, and a harness needs a different one (its domains and state directories), so do not route through it. Add `subagents/backends/process.py` to the table of `test_every_spawn_site_is_classified` as `wrapped`.
- [ ] **Step 4: Run, expect PASS.**
- [ ] **Step 5: Commit** `feat(subagents): sandboxed harness process with tree cleanup (F56)`

### Task 5: The ACP backend

**Files:**
- Create: `packages/ziro-core/src/ziro/subagents/backends/acp.py`
- Modify: `packages/ziro-core/pyproject.toml` (extra `harness = ["agent-client-protocol>=1.1,<2"]`, added to `all`), `packages/ziro-cli/pyproject.toml` (forward it, also in `all`), `OPT_IN_EXTRAS` in `packages/ziro-cli/src/ziro_cli/cli/upgrade.py` (`"harness": ("acp",)`, or `ziro upgrade` drops the extra), `uv.lock`
- Test: `tests/test_acp_backend.py`, using `tests/fixtures/acp/fake_agent.py`

**Interfaces:**
- Consumes: Task 3 types, Task 4 process.
- Produces:

```python
class AcpBackend:                      # satisfies ChildBackend
    name = "acp"
    def __init__(self, harness: str, spec: HarnessSpec, home: ProfileHome, policy: SpawnPolicy, shell_cfg: ShellConfig) -> None: ...

INITIALIZE_TIMEOUT_S = 60.0
CLOSE_GRACE_S = 5.0
MAX_REPLY_CHARS = 200_000
MAX_LINE_BYTES = 8 * 1024 * 1024
```

- [ ] **Step 1: Failing tests**
  - `test_happy_path`: the text after the last tool call is the reply; the transcript holds the tool titles; progress lines arrive in order.
  - `test_initialize_advertises_nothing`: no `fs`, no `terminal`; `session/new` has the workspace and an empty `mcpServers`.
  - `test_stop_reasons`: the table of spec 4.5.
  - `test_environment_is_scrubbed`: the fake agent reports its environment; `OPENROUTER_API_KEY` and `ZIRO_HOME` are absent, a name in `env_passthrough` is present.
  - `test_auth_required_message` (names harness, profile and the `login` command), `test_wrong_protocol_version`, `test_initialize_timeout`.
  - `test_broken_agents`: exits at once, garbage on stdout, a 50 MB line, a stream closed in mid prompt. Each gives one `error` with a readable cause within the limit.
  - `test_unadvertised_client_call_rejected`: `fs/read_text_file` from the agent gets `-32601`.
  - `test_nothing_left_running`, as Review Focus 3, on Linux, macOS and Windows with `require_sandbox: false`.
  - `test_usage_and_cost_recorded`, `test_missing_usage_is_none`.
  - `test_extra_missing`: with `acp` not importable, the refusal is `Harness children need an extra. Run: pip install "ziro[harness]"`.
  - `test_core_import_does_not_load_acp`.
- [ ] **Step 2: Run, expect FAIL.**
- [ ] **Step 3: Implement** spec 4.5. Put a reader that fails above `MAX_LINE_BYTES` between the process and the SDK. The SDK joins the pieces of a line that is over its stream limit, so a 50 MB message arrives whole. Until Task 6, every permission request is rejected. Replies over `MAX_REPLY_CHARS` keep the end, with a note.
- [ ] **Step 4: Run, expect PASS.**
- [ ] **Step 5: Commit** `feat(subagents): ACP harness backend (F56)`

### Task 6: Permission requests from the harness

**Files:**
- Modify: `packages/ziro-core/src/ziro/subagents/backends/acp.py`
- Test: `tests/test_acp_backend.py`

**Interfaces:**
- Produces:

```python
def permission_request(harness: str, tool_call: ToolCallUpdate) -> InterruptRequest: ...
def chosen_option(options: Sequence[PermissionOption], resp: InterruptResponse) -> str | None: ...   # None: cancelled
```

- [ ] **Step 1: Failing tests**
  - `test_allow_and_deny_reach_harness`: `allow` selects the `allow_once` id, `deny` the `reject_once` id.
  - `test_never_approved_without_human`: `ask` is `None`; the response source is not `human`; the cap is reached; the queue is closed; no `allow_once` is offered; `CHAT_ONCE_INTERRUPT_DEFAULT=allow` is set. No case returns an allow id.
  - `test_allow_always_never_selected`.
  - `test_prompt_is_labelled_and_redacted`: the child's name, harness and profile are shown, a `token` argument has no value, escape codes are gone.
  - `test_kill_while_waiting`: the queue entry disappears and the process is gone.
  - `test_wait_clock_paused`: time spent waiting for the user does not count against `timeout_s`.
  - `test_no_grant_stored`.
- [ ] **Step 2: Run, expect FAIL.**
- [ ] **Step 3: Implement.** Push through `job.ask` and await with `asyncio.wrap_future`. Payload `tool` is `harness:<id>:<kind>`, options are exactly `["allow", "deny"]`. An automatic answer adds a note to the reply, as `automatic_note` does for ziro children.
- [ ] **Step 4: Run, expect PASS.**
- [ ] **Step 5: Commit** `feat(subagents): ask the user for a harness child's permissions (F56)`

### Task 7: Tracing, docs and the live check

**Files:**
- Modify: `subagents/orchestrator.py` (trace span), `AGENTS.md`, `ROADMAP.md` (F56 row; the file moves in #286)
- Create: `docs/harness-children.md`
- Test: `tests/test_child_backend.py`, one hermetic end-to-end test

- [ ] **Step 1: Failing tests**
  - `test_span_recorded`: one span with harness id, stop reason, tokens and cost, and no task text beyond what other children record.
  - `test_hermetic_harness_child`: real `ziro`, scripted model, fake agent; the parent spawns, reads progress, gets the result; no process is left.
- [ ] **Step 2: Run, expect FAIL, implement, run, expect PASS.**
- [ ] **Step 3: Docs.** Turning it on, the sandbox and what it does not cover, why a parent on `ask` is refused, profiles (adding one, signing in, what `current` risks), adding your own harness, and what is not supported.
- [ ] **Step 4: Live check.** One real run per harness from Task 1: a small edit, a permission prompt, a kill. Record versions and results in the PR.
- [ ] **Step 5: Security review.** Run the review on the full diff with spec sections 4.3 to 4.6 as the checklist, before the PR leaves draft.
- [ ] **Step 6: Commit** `feat(subagents): trace, docs and end-to-end check for harness children (F56)`

## Out of scope

Steering, structured output, crash recovery, headless CLIs, worktrees, unattended runs, another ziro as a child (#299), and the F47 remote backend.
