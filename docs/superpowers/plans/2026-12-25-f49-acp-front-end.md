# F49 ACP Front-End Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** An editor launches `ziro-acp`, speaks ACP v1 over stdio, and drives a normal ziro session: streaming, tool calls, permission prompts, cancel, load, list.

**Architecture:** A new distribution `packages/ziro-acp` on the official `agent-client-protocol` SDK. The process moves the protocol off descriptors 0 and 1 before anything else is imported, answers `initialize` without the engine, binds itself to the first session's `cwd`, then imports the engine. Each session is one worker task around one `TurnRunner`. Translation is pure functions.

**Tech Stack:** Python 3.11, `agent-client-protocol` 1.1, asyncio, `ziro-core`, pytest, mypy.

**Spec:** `docs/superpowers/specs/2026-12-25-acp-front-end-design.md` (cited as "spec N.M"). Read it with this plan.

## Global Constraints

- `ziro_acp` never imports `ziro_cli` or `textual`. The installed `ziro` may supply a secret store through the `ziro.secret_stores` entry point, which loads `ziro_cli.secrets_store` alone (no `textual`, no engine). `ziro` never imports `ziro_acp`, and imports `acp` nowhere in this feature.
- No module of `ziro_acp` imports an engine module at top level except `ziro._hf_bootstrap`, `translate.py` and `prompts.py`; those two are imported only after binding.
- Never write stdout or stderr from the graph background thread (AGENTS.md).
- No em-dashes in user-facing text (titles, refusals, notices, docs).
- `uv run mypy .` stays clean; no declared `Any` where a concrete type exists. Dicts from `on_event` are narrowed at the edge.
- `RunnableConfig` parameters are annotated exactly `RunnableConfig`.
- Provider and model resolve as one pair.
- Fail closed: any path that cannot produce a human's explicit allow is a deny. Never route a `tool_permission` through `render_non_interactive`, which honours `CHAT_ONCE_INTERRUPT_DEFAULT`.
- Check every SDK signature against the installed 1.1 wheel before use. Known traps: `RequestError.invalid_params()` has a fixed text, so use `RequestError(-32602, message)`; `RequestPermissionOutcome`, `ContentBlock` and `SessionConfigOption` are not SDK names, so define local aliases; `run_agent(input_stream=)` takes the writer and `output_stream=` the reader.
- Every task: `uv run pytest tests -q -n 8 --ignore=tests/e2e --ignore=tests/evals` and `uv run mypy .` clean.
- Branch `feat/f49-acp-front-end` off master. Before any push, map `git config user.email` to its gh account (hRupanjan or Nature-RupanjanHari), `gh auth switch -u <that account>`, confirm with `gh api user -q .login`.
- Do not merge before the owner has registered the PyPI and TestPyPI trusted publisher for `ziro-acp` (spec 4.11): the next tag would fail to publish.

## Review Focus

1. **A stray byte on the protocol pipe** from a print, a warning or a child process. Expected: it lands on stderr. Test: Task 2 `test_stray_writes_never_reach_protocol`, Task 8 `test_every_stdout_line_is_jsonrpc`.
2. **A permission granted without an explicit allow** (cancelled, unknown option, client error, disconnect, `CHAT_ONCE_INTERRUPT_DEFAULT=allow`). Expected: deny, also for a child's prompt that arrives between turns, when no turn has a consumer attached. Test: Task 6 `test_permission_fails_closed`, `test_child_prompt_between_turns_is_never_auto_answered`.
3. **The engine imported before the workspace is bound**, so files resolve against the launch directory. Expected: no engine module in `sys.modules` before the first session. Test: Task 4 `test_engine_not_imported_before_bind`.
4. **Closing one session kills another's shell or subagent.** Test: Task 1 `test_teardown_leaves_other_runner_processes`.
5. **A cancel that hangs or leaves a tool process**, with a prompt open or a tool running. Expected: `cancelled`, no process left, the next prompt works. Test: Task 5 `test_cancel_with_prompt_open`, Task 8 `test_cancel_kills_running_tool`.

6. **"Allow once" becomes a standing grant.** Test: Task 1 `test_allow_once_saves_no_grant`, Task 8 `test_allow_once_asks_again`.
7. **A session runs under, or is relabelled to, another flavour or agent.** Test: Task 7 `test_load_keeps_stored_agent`, `test_other_flavour_refused`.

### Task 1: Core changes the front-end needs

Small seams in `ziro-core`. Each leaves the CLI unchanged.

**Files:**
- Modify: `packages/ziro-core/src/ziro/runtime/runner.py` (`__init__`, `session()`, `_rebuild`)
- Modify: `packages/ziro-core/src/ziro/state/threads_index.py` (`record_turn`)
- Modify: every `record_turn` caller found by `grep -rn "record_turn(" packages`
- Modify: `packages/ziro-core/src/ziro/graph/nodes.py` (the two permission-answer blocks, `:1514` and `:1644`; F60 lands first and moves the gate to `graph/tool_call.py`, so add `allow_once` wherever it left them, and check that a call from code honours it)
- Modify: `packages/ziro-core/src/ziro/core/flavour_runtime.py`, `packages/ziro-cli/src/ziro_cli/main.py` (`:128`), `cli/chat_once.py` (`:31`)
- Test: `tests/test_runner_multi_session.py`, `tests/test_threads_index.py`, `tests/test_allow_once.py`, `tests/test_headless_flavour.py`

**Interfaces:**
- Produces:

```python
# TurnRunner.__init__ gains
extra_mcp_servers: Mapping[str, dict[str, object]] | None = None
self.dropped_mcp_servers: list[str]   # client names that clashed with a configured one

# TurnRunner.switch_model gains `provider: str | None = None`; given, both change together.
# Today it sets only the model, and a stored provider_override wins (runner.py:657).

# io/turn_stream.py: StreamEvent gains optional fields
tool: str = ""                          # qualified name, from the runner's registry
raw_args: Mapping[str, object] | None   # redacted, full values; `args` stays the 40 to 60 character display text
result: str = ""                        # redacted result text, longer than the 80 character preview

# threads_index
def record_turn(thread_id, user_id, agent_id, content, flavour=None, *, workspace: str | None = None) -> None

# core/flavour_runtime.py: replaces the two identical copies in ziro_cli (main.py, cli/chat_once.py)
def resolve_headless_flavour(flag: str | None, user_id: str) -> str | None: ...

# graph/nodes.py: InterruptResponse.action "allow_once" approves this call and saves no grant
```

- [ ] **Step 1: Failing tests**
  - `test_teardown_leaves_other_runner_processes`: two injected-LLM runners open; each has a registered bash session and a detached subagent; leave the first; assert the second's are alive and the first's are gone.
  - `test_last_runner_teardown_closes_everything`: with one runner open, a shell registered under a child thread id is closed too (today's behaviour).
  - `test_extra_mcp_servers_merge`: `extra_mcp_servers={"a": ..., "b": ...}` with `a` configured; `McpManager` (patched) receives the configured `a` and the client `b`; `dropped_mcp_servers == ["a"]`.
  - `test_record_turn_stores_workspace`, and `test_record_turn_without_workspace_keeps_existing`: a later call with `None` does not erase the field.
  - `test_allow_once_saves_no_grant`: a scripted turn calls `shell:run_shell` twice; both answers are `allow_once` with source `human`. Two prompts are raised, both commands run, and `tool_permissions`, the session grants and the durable store are empty.
  - `test_allow_once_replayed_from_journal`: the same through the `saved_answer` path after a restart; the call runs and no grant is saved.
  - `test_allow_still_grants_thread`: a plain `allow` asks once for two calls (today's behaviour).
  - `test_switch_model_with_provider_changes_the_pair`; `test_stream_event_carries_full_redacted_args`.
  - `test_teardown_leaves_other_runners_memory_extraction`: today `drain_extractions()` waits for, then cancels, every task on the loop (`memory/extract.py:115`).
  - `test_thread_is_indexed_when_a_turn_starts`: cancel the first turn; the entry has user, agent, flavour and workspace. Today `record_turn` runs only after a finished turn, so such a thread could never be loaded.
  - `test_headless_flavour_rule`: flag, last used, only one configured, none; both CLI entry points use the core function.
- [ ] **Step 2: Run, expect FAIL** (`unexpected keyword argument`, and the second runner's shell closed).
- [ ] **Step 3: Implement.** A module set of open runners, added after `_rebuild` succeeds and removed in the `finally`. If others remain: `close_bash_session(self.thread_id)`, `close_subagent_bg(self.thread_id)` and `drain_extractions` for this thread only. If none: the two `close_all_*` calls as today. Leave a comment: `shortcut: a closed session's CHILD shells live until the last runner closes; key shells by root thread if that leaks`. The merge happens after `merge_plugin_mcp_servers`. In both answer blocks add `allow_once` to the approved set and a branch that saves nothing, before the `decision.scope == "thread"` branch. Do not add it to any request's `options`, so the CLI prompts stay as they are. Both callers (`runner.py:1687`, `ziro_cli/main.py:774`) pass `workspace=str(resolve_workspace_root())`.
- [ ] **Step 4: Run, expect PASS**, with the whole suite.
- [ ] **Step 5: Commit** `feat(runtime): scoped teardown, extra MCP servers, thread workspace, allow_once (F49)`

### Task 2: Package skeleton and the protocol pipe

**Files:**
- Create: `packages/ziro-acp/pyproject.toml`, `README.md`, `LICENSE` (as the sibling package ships it), `src/ziro_acp/{__init__,__main__,stdio}.py`, `src/ziro_acp/py.typed`
- Modify: root `pyproject.toml` (mypy paths and dev install, as `ziro-cli` is listed), `uv.lock`
- Test: `tests/acp/test_stdio.py`, `tests/acp/test_imports.py`

**Interfaces:**
- Produces:

```python
@dataclass(frozen=True)
class ProtocolStdio:
    stdin_fd: int
    stdout_fd: int

def take_over_stdio() -> ProtocolStdio: ...
async def protocol_streams(io: ProtocolStdio, *, limit: int) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]: ...
def main(argv: Sequence[str] | None = None) -> int: ...   # console script ziro-acp
```

- `pyproject.toml` mirrors `packages/ziro-cli/pyproject.toml`: hatch-vcs with `root = "../.."`, `requires-python = ">=3.11.9"`, dependencies `ziro-core`, `agent-client-protocol>=1.1,<2`, `loguru~=0.7.3`, script `ziro-acp = "ziro_acp.__main__:main"`. It also copies `hatch_build.py` from `packages/ziro-cli` (F52 Task 1), so the wheel pins `ziro-core` to its own version (#136).
- `ziro_acp/secrets.py`: `open_store() -> SecretStore`, called by `bind` before the engine is used. It returns `ChainSecretStore([EnvSecretStore(), *sources])`; the sources are the names in `ZIRO_SECRET_STORES` (default `file`), each found as a `ziro.secret_stores` entry point and called with the home. A missing `file` entry point means `ziro` is not installed beside it: environment only, no warning. `bind` passes the result to `set_default_secret_store` and installs a loguru patcher that runs `ziro.redact.redact` on each message.
- Modify `packages/ziro-cli/pyproject.toml` (entry point `file = "ziro_cli.secrets_store:open_file_store"` in group `ziro.secret_stores`) and `secrets_store.py`: `open_file_store(home: Path) -> SecretStore` calls `capture_env_key()` and returns that home's `EncryptedFileStore`. Core does not change.

- [ ] **Step 1: Failing tests**
  - `test_stray_writes_never_reach_protocol`: a subprocess calls `take_over_stdio()`, then `print("x")`, `os.write(1, b"y")`, `warnings.warn`, and `subprocess.run([sys.executable, "-c", "print('z')"])`, then writes `{"ok":1}` through `protocol_streams`. Its stdout is exactly that one line; stderr holds x, y and z.
  - `test_child_cannot_read_protocol_stdin`: a child's `sys.stdin.read()` returns empty and the parent still reads the next protocol line.
  - `test_large_message_round_trip`: a 2 MB line passes both ways.
  - `test_import_ziro_acp_pulls_no_cli`: in a subprocess, import every `ziro_acp` module; no `ziro_cli`, no `textual`.
  - `test_core_does_not_import_acp`: import `ziro` and `ziro.runtime.runner`; neither `acp` nor `ziro_acp` in `sys.modules`.
  - `test_import_ziro_cli_pulls_no_acp`: importing `ziro_cli` and `ziro_cli.main` loads neither `acp` nor `ziro_acp`.
  - `test_stored_key_is_found_through_the_entry_point`: a key saved by the CLI in a temporary home reaches `get_secret`; an exported key wins over it; without the entry point only the environment is read.
  - `test_store_never_prompts`: with the passphrase source and no `ZIRO_SECRETS_PASSPHRASE`, the key is reported missing and nothing is read from the protocol pipe.
  - `test_log_line_is_redacted`; `test_log_file_setting`: with `ZIRO_ACP_LOG_FILE` set, logs go there and not to stderr.
- [ ] **Step 2: Run, expect FAIL** (`No module named ziro_acp`).
- [ ] **Step 3: Implement** as spec 4.3. `__init__.py` holds only the `configure_hf_offline()` call, as `ziro_cli/__init__.py` does. On POSIX use `connect_read_pipe`/`connect_write_pipe` on the private descriptors, falling back to a reader thread when stdin is a regular file. On Windows use a reader thread and a small transport that writes to the private descriptor. Private descriptors are not inheritable.
- [ ] **Step 4: Run, expect PASS.** Run `uv build --all-packages` and check that three wheels appear.
- [ ] **Step 5: Commit** `feat(acp): ziro-acp package with a private protocol pipe (F49)`

### Task 3: Pure translation

**Files:**
- Create: `packages/ziro-acp/src/ziro_acp/translate.py`
- Test: `tests/acp/test_translate.py`

**Interfaces:**
- Consumes: `StreamEvent` (`ziro/io/turn_stream.py`), `TurnResult`, `Todo`, `PluginInvocable`, `acp.schema` models.
- Produces (`SessionUpdate` is a local alias of the SDK's update union):

```python
def event_updates(event: StreamEvent, *, workspace: Path, notices: bool) -> list[SessionUpdate]: ...
def plan_update(todos: Sequence[Todo]) -> AgentPlanUpdate: ...
def stop_reason(result: TurnResult) -> StopReason: ...
def history_updates(messages: Sequence[BaseMessage], *, workspace: Path) -> list[SessionUpdate]: ...
def tool_kind(tool_name: str) -> ToolKind: ...
def commands_update(items: Sequence[PluginInvocable]) -> AvailableCommandsUpdate: ...
def prompt_text(blocks: Sequence[ContentBlock], *, workspace: Path) -> PromptInput: ...

@dataclass(frozen=True)
class PromptInput:
    text: str                    # what the user typed, plus links; `@path` is parsed here only
    embedded: str                # quoted resources, added after the references are parsed
    images: tuple[ImageContentBlock, ...]
    notices: tuple[str, ...]
```

- [ ] **Step 1: Failing tests**, table-driven:
  - tool status: ziro's `StreamEvent` says `success`, not `ok`; only `error` becomes `failed`;
  - an `@path` inside an embedded resource is not read: `parse_refs` scans plain text and does not skip fences (`io/references.py:27`). References come only from text blocks and links, so `PromptInput` keeps the embedded text apart;
  - each row of spec 4.6, asserting the serialized `sessionUpdate` value and the id pairing of start and end;
  - `args` already redacted by `TurnStream` pass through unchanged, and unparsable `args` become a string `rawInput`;
  - `history_updates`: human, AI with two tool calls, two tool results, AI, with one synthetic human between; the order is kept, the synthetic one is absent, every tool call ends `completed` or `failed`; a tool call with no result ends `failed`;
  - `prompt_text`: an embedded resource is quoted with its URI and a closing fence inside its text cannot end the quote; a `file://` link inside the workspace becomes `@relative/path`; one outside, and an `https` link, stay text; an unsupported block gives a notice.
- [ ] **Step 2: Run, expect FAIL.**
- [ ] **Step 3: Implement.** No I/O and no connection. Reuse `is_synthetic_human` (`graph/state.py:114`) and the redaction `TurnStream` uses for live arguments.
- [ ] **Step 4: Run, expect PASS.**
- [ ] **Step 5: Commit** `feat(acp): translate ziro events and history to ACP updates (F49)`

### Task 4: `initialize`, binding and session creation

**Files:**
- Create: `packages/ziro-acp/src/ziro_acp/server.py`, `session.py`
- Modify: `__main__.py`
- Test: `tests/acp/test_server.py`, `tests/acp/conftest.py` (an in-memory client pair through the SDK's connection classes and a scripted LLM)

**Interfaces:**
- Consumes: Task 1 seams, Task 2 streams.
- Produces:

```python
class ZiroAcpAgent:                      # satisfies acp.interfaces.Agent
    def __init__(self, options: LaunchOptions, *, runner_factory: RunnerFactory | None = None) -> None: ...

@dataclass(frozen=True)
class LaunchOptions:
    agent: str | None
    flavour: str | None                  # --flavour, as given
    user_id: str
    max_sessions: int = 8

class Workspace:
    path: Path | None
    flavour: str | None                  # resolved once by bind, then fixed
    async def bind(self, cwd: str) -> Path: ...   # raises RequestError.invalid_params

class AcpSession:
    session_id: str
    async def open(self) -> None: ...
    async def close(self) -> None: ...
    @property
    def busy(self) -> bool: ...
```

- [ ] **Step 1: Failing tests**
  - `test_initialize_shape`: protocol version 1, `agentInfo.name == "ziro"`, `loadSession` true, prompt capabilities image and embeddedContext, MCP http and sse, session capabilities `list`, `resume`, `close`. A client asking for version 2 gets 1.
  - `test_engine_not_imported_before_bind`: subprocess; after `initialize`, `ziro.core.paths` is not in `sys.modules`; after `session/new`, `WORKSPACE_ROOT == cwd`.
  - `test_bind_rejects`: relative, missing and file `cwd` give `-32602`; the process stays unbound and a later valid `cwd` works.
  - `test_threads_are_shared_with_the_cli`: a folder with no `.ziro` gets none, and both use the same data directory.
  - `test_subfolder_uses_its_project`: the workspace is the project, its deny rules and hooks apply, its CLI threads are listed, and the subfolder gets no `.ziro`. `test_two_subfolders_share_one_process`. A subfolder with a `.ziro` of its own is its own project, as in the CLI.
  - `test_second_workspace_refused`: message exactly as spec 4.4; the first session still works.
  - `test_two_names_for_one_workspace_accepted`: a symlink to the bound directory is the same workspace.
  - `test_concurrent_first_sessions_bind_once`: two `session/new` at once with different `cwd`; one succeeds, one is refused.
  - `test_flavour_fixed_at_bind`: with `--flavour a`, two sessions both build their runner with `flavour="a"` and `active_flavour()` is `a` after each; changing the user's last flavour between them changes nothing.
  - `test_flavour_default_rule` (via `resolve_headless_flavour`) and `test_unknown_flavour_refused`: the error lists the names. The process stays on that path: finding the flavours imports the engine, which freezes `WORKSPACE_ROOT`. `test_failed_flavour_keeps_the_path`: afterwards the same `cwd` may be tried again and another one is refused.
  - `test_session_cap_closes_oldest_idle` and `test_session_cap_refused_when_all_busy`; `ZIRO_ACP_MAX_SESSIONS` changes the cap, and a value that is not a positive number stops the start with a message.
  - `test_missing_key_names_variable_only`: the error names the environment variable and holds no value.
- [ ] **Step 2: Run, expect FAIL.**
- [ ] **Step 3: Implement.** `bind` holds an `asyncio.Lock`, does `os.chdir`, imports `ziro.core.paths` alone, and compares `WORKSPACE_ROOT` with `cwd`. If it is neither `cwd` nor a parent of it (a source checkout) it sets `ZIRO_WORKSPACE` to `cwd` and reloads that one module, before any other engine module is imported. Then it imports the engine in `asyncio.to_thread` and resolves the flavour. A later `cwd` goes through the same search and must give the bound workspace. From the start of that import `path` is fixed for the life of the process, also when a later step fails. `AcpSession` always passes that flavour to `TurnRunner`, never `None` by omission. A failed engine import is fatal for the process and reported as `-32603`. `AcpSession` runs one worker task that enters `TurnRunner(..., interactive=True, monitors=False).session()`, signals ready, waits for turns, and leaves the context in the same task. `open()` re-raises a startup failure to the caller.
- [ ] **Step 4: Run, expect PASS.**
- [ ] **Step 5: Commit** `feat(acp): initialize, workspace binding and session lifecycle (F49)`

### Task 5: Prompt, streaming and cancel

**Files:**
- Modify: `session.py`, `server.py`
- Test: `tests/acp/test_prompt.py`

**Interfaces:**
- Produces:

```python
# AcpSession
async def prompt(self, blocks: Sequence[ContentBlock]) -> PromptResponse: ...
def cancel(self) -> None: ...
```

- [ ] **Step 1: Failing tests** with the scripted LLM:
  - `test_updates_precede_response`: every `session/update` of the turn is received before the prompt response.
  - `test_token_order_kept`: 200 chunks arrive in order.
  - `test_stop_reasons`: normal, recursion limit, guardrail block (reply sent, then `refusal`), provider error (`-32603`, no traceback text).
  - `test_second_prompt_refused_while_busy`: `-32600`; the first is unaffected.
  - `test_cancel_mid_stream`, `test_cancel_with_prompt_open`: stop reason `cancelled`, the approval queue is empty, and a following prompt succeeds.
  - `test_cancel_when_idle_is_noop`.
  - `test_second_turn_sends_no_old_tool_calls`.
  - `test_cancelled_request_stops_the_turn`: `$/cancel_request` cancels only the SDK's handler task, so `prompt` must cancel the turn on `CancelledError`; the session is free afterwards.
  - `test_plan_update_only_on_change`: two identical `state` events give one `plan`.
  - `test_plugin_command_prompt`: `/plugin:cmd args` runs the rendered invocable; an unknown `/x` is sent as plain text.
- [ ] **Step 2: Run, expect FAIL.**
- [ ] **Step 3: Implement.** `on_event` is a sync callback, so it feeds one `TurnStream(baseline=await runner.get_state_messages())` per turn (without the baseline the old tool calls are sent again, as `tui/app.py:3890` shows) and puts updates on an `asyncio.Queue`; one sender task awaits `conn.session_update` in order and is drained before the response. The turn is a child task of the worker, so the interrupt hook runner's context variable is visible. Build the message with `make_human(text, attach=<image files>)`; do not set `outside_media`. Images are written to the thread scratch first. Invocables go through `render_invocable`, `fill_shell_outputs` and `turn_overrides`; follow how `ziro_cli` runs them, and put anything needed from `ziro_cli` into core rather than copying it.
- [ ] **Step 4: Run, expect PASS.**
- [ ] **Step 5: Commit** `feat(acp): prompt turns with ordered streaming and cancel (F49)`

### Task 6: Permission prompts and questions

**Files:**
- Create: `packages/ziro-acp/src/ziro_acp/prompts.py`
- Modify: `session.py` (the renderer)
- Test: `tests/acp/test_prompts.py`

**Interfaces:**
- Produces:

```python
def permission_options(req: InterruptRequest) -> list[PermissionOption]: ...
def permission_tool_call(req: InterruptRequest) -> ToolCallUpdate: ...
def response_from_outcome(req: InterruptRequest, outcome: RequestPermissionOutcome | None) -> InterruptResponse: ...
def question_form(req: InterruptRequest) -> ElicitationSchema: ...
def make_renderer(conn: Client, session_id: str, *, elicitation: bool) -> Renderer: ...
```

- [ ] **Step 1: Failing tests**
  - `test_permission_options_match_request`: the table of spec 4.7 for the ordinary gate, a destructive git command and a plugin hook question; names state the scope and the tool.
  - `test_allow_once_answer`: `allow_once` for the ordinary gate, `allow` for a request without `allow_session`; ziro's thread-wide `allow` is never sent for the ordinary gate.
  - `test_permission_fails_closed`, parametrized over cancelled, unknown `optionId`, `RequestError`, connection closed, and `CHAT_ONCE_INTERRUPT_DEFAULT=allow` set: action `deny`, and the source is never `human`.
  - `test_child_prompt_between_turns_is_never_auto_answered`: a background child asks while no turn runs, and again just as a turn ends, with `CHAT_ONCE_INTERRUPT_DEFAULT=allow`. The first reaches the editor; with the connection closed both are denied.
  - `test_plan_approval_round_trip`: approve and reject; the plan text is in the content; after approve a `current_mode_update` is sent.
  - `test_child_prompt_is_labelled`.
  - `test_args_redacted`: an argument named `api_key` shows no value.
  - `test_question_with_and_without_elicitation`: a form with one property per question returns `payload["answers"]` keyed by header, including multi-select; decline and no capability give `__best_effort__`.
  - `test_resume_turn_default_is_leave`.
  - `test_handoff_and_validation_with_and_without_elicitation`: one text field when advertised; otherwise the `render_non_interactive` answer.
- [ ] **Step 2: Run, expect FAIL.**
- [ ] **Step 3: Implement.** `run_turn` attaches a consumer only for its own turn (`runner.py:1587`); without one the `ApprovalQueue` answers from `render_non_interactive`, which honours the variable. So the worker calls `runner.open_session(renderer)` for the whole session, and sets `runner.queue.default` to a function that denies every `tool_permission`. The renderer is async and catches every exception except `CancelledError`, logs its type, and returns the row's "no usable answer". The elicitation call is one function, since the SDK marks it unstable.
- [ ] **Step 4: Run, expect PASS.**
- [ ] **Step 5: Commit** `feat(acp): permission prompts and questions in the editor (F49)`

### Task 7: Load, resume, list, close and config options

**Files:**
- Modify: `server.py`, `session.py`
- Test: `tests/acp/test_sessions.py`

**Interfaces:**
- Produces the SDK agent methods `load_session`, `resume_session`, `close_session`, `list_sessions`, `set_session_mode`, `set_config_option`, and:

```python
def config_options(runner: TurnRunner) -> list[SessionConfigOption]: ...   # mode, model, thought_level
```

- [ ] **Step 1: Failing tests**
  - `test_load_replays_then_responds`, `test_resume_does_not_replay`.
  - `test_load_unknown_or_foreign_session`: unknown id, another user's thread, another workspace's thread, and an id holding `::` or a path separator all give `-32002`, and create no index entry.
  - `test_load_of_live_session`: the same session is replayed, not opened twice.
  - `test_other_flavour_refused`: load and resume of a thread stored under another flavour, or under one when the process has none and the reverse, give `-32002` with the text of spec 4.5; the index entry is unchanged.
  - `test_load_keeps_stored_agent`: launched with `--agent b`, a thread stored with agent `a` runs `a`, and after a turn the entry still says `a`. `test_load_missing_agent_refused`: also when the agent left the flavour.
  - `test_list_hides_other_flavours`, including a process with no flavour.
  - `test_list_filters_by_workspace_and_user`, `test_list_legacy_entry_rule` (spec 4.5), `test_list_pagination`, `test_list_before_bind_without_cwd_is_empty`.
  - `test_close_idempotent`, `test_close_while_running_returns_cancelled_to_prompt`.
  - `test_set_mode_unknown_is_invalid_params`; `test_set_model_changes_pair`: provider and model change together; `test_config_change_refused_while_busy`.
  - `test_client_mcp_server_used_and_clash_reported`.
  - `test_untrusted_project_notice_once`.
  - `test_title_and_commands_updates_are_sent`: `session_info_update` when the title is set, `available_commands_update` after opening and after a plugin change.
  - `test_load_after_a_cancelled_first_turn`.
  - `test_cut_off_turn_continues_after_the_load_answer`: the load response arrives first, the continued turn makes the session busy, and `session/cancel` stops it. The same for `session/resume`.
- [ ] **Step 2: Run, expect FAIL.**
- [ ] **Step 3: Implement.** Compare flavours yourself: `threads_for(user, None)` returns every flavour. Check user, workspace, flavour and agent before a runner is built. Model values are `provider/model`, split on the first `/`. The model list is the current one plus the tier models of the active provider; do not fetch a catalog. After a load or resume, answer the request first, then run `resume_pending` on the worker as an ordinary busy, cancellable turn; waiting for it inside the load would block the answer. Model changes go through `switch_model(..., provider=...)` on the worker task; `switch_provider` would write the user's global setting.
- [ ] **Step 4: Run, expect PASS.**
- [ ] **Step 5: Commit** `feat(acp): load, resume, list, close and config options (F49)`

### Task 8: End to end, conformance, docs and release

**Files:**
- Create: `tests/e2e/hermetic/test_acp.py`, `docs/acp.md`
- Modify: `packages/ziro-cli/src/ziro_cli/cli/upgrade.py` (`OWN_DISTS`) and its tests, `core/install_layout.py:38` (`SHIMS`) and both install scripts (a `ziro-acp` shim and an option to install it; without the shim an editor would name a versioned path that a later upgrade deletes), `AGENTS.md` (package map, dependency rule), `README.md`, `ROADMAP.md` (F49 row; the file moves in #286, so edit whichever path exists), `.github/workflows/tests.yml` only if the new package needs a job entry

- [ ] **Step 1: Failing tests**, driving the real `ziro-acp` process with the hermetic `ScriptedModel` and `Sandbox` environment:
  - `test_every_stdout_line_is_jsonrpc`: a turn with a shell call, a skill load and a RAG warning; every line parses with `jsonrpc == "2.0"`.
  - `test_permission_allow_and_deny`: the shell side effect exists only after allow.
  - `test_allow_once_asks_again`: the second identical shell call in the turn sends a second permission request; denied, it does not run.
  - `test_cancel_kills_running_tool`: `sleep 60` is running; after cancel no descendant is left (`Sandbox.leftovers()`).
  - `test_restart_and_load`.
  - `test_stdin_eof_exits_clean`: exit within 10 s, no process left.
  - `test_upgrade_moves_acp_when_installed`: `OWN_DISTS` handling includes `ziro-acp` only when it is installed.
- [ ] **Step 2: Run, expect FAIL.**
- [ ] **Step 3: Implement** what fails, and write `docs/acp.md`: install, the editor configuration block (command, args, env), trusting a project, keys, limits (one workspace and one flavour per process, no slash commands), setting `--flavour`, logs.
- [ ] **Step 4: Run, expect PASS**, on Linux and on the Windows CI job.
- [ ] **Step 5: Conformance.** Run the protocol's test kit at a pinned tag with `--protocol-version 1` against the hermetic environment and put the report in the PR. Fix real failures; list each skipped or disputed case. Not a CI gate.
- [ ] **Step 6: Live check** in one real editor with a real key: open, prompt, approve, deny, cancel, reload. Record whether the editor opens two projects on one connection, and update spec section 6.
- [ ] **Step 7: Commit** `feat(acp): end-to-end tests, docs and upgrade support (F49)`

## Out of scope

The multi-workspace router, ACP v2, the trust prompt, diff content blocks, sensitive plugin options (they live in the CLI's keyring store; `docs/acp.md` says so), and F50.
