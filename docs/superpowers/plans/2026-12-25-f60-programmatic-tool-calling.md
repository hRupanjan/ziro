# F60 programmatic tool calling: run_code

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** The agent writes Python that calls ziro's tools, with every call under the same checks as a direct call.

**Architecture:** The tool node's gate and run code moves to `graph/tool_call.py` and serves both direct and nested calls. `code/runtime.py` is the only module that knows the interpreter. `code/bridge.py` turns bound tools into functions and sends each call through the shared path. The tool in `code/tool.py` joins them.

**Tech Stack:** Python 3.11+, `pydantic-monty~=1.7` (optional extra), LangGraph, pytest, mypy.

**Spec:** `docs/superpowers/specs/2026-12-25-programmatic-tool-calling-design.md` (cited as "spec N"). Issue: #296.

## Global Constraints

- Paths are under `packages/ziro-core/src/ziro/` unless they start with `packages/` or `tests/`.
- `mode: off`, or a missing extra, leaves bound tools and prompt byte-identical to today.
- No nested call runs except through `judge` and `execute`.
- `pydantic_monty` is imported lazily, only in `code/runtime.py`, and always gets a `print_callback`: its default writes to stdout, which breaks the TUI. That is not enough: when the worker hits its hard memory limit, it writes to the parent's stderr itself (seen with 1.7.0). See C8.
- Constants: `MAX_CODE_BYTES = 32_768`, `MAX_RUN_S = 10.0`, `MAX_MEMORY = 64_000_000`, `MAX_RESULT_BYTES = 1_000_000`, `MAX_DATA_BYTES = 100_000`, `MAX_TOTAL_RESULT_BYTES = 16_000_000`, `MAX_DENIALS = 3`, `MAX_PARALLEL_READS = 8`, `MAX_PRINTED_BYTES = 100_000`, `MAX_CALLS_CEILING = 200`, `MAX_LISTED_CALLS = 20`.
- `RunnableConfig` is annotated exactly `RunnableConfig`. `uv run mypy .` stays green with and without the extra. No em-dashes in user-facing text.
- Every task: `uv run pytest tests -q -n 8 --ignore=tests/e2e --ignore=tests/evals`.
- Lane: after correctness Task 4, prompt caching, local guardrails and F47, and **before** F55 Task 3, F51, F46 and F49 in `graph/nodes.py`. F55 and F51 then add their checks once, in `judge`. Never build Task 2 in parallel with another plan that edits that file.

## Review Focus

0. Code catches the exception that should have stopped it (Task 4, `test_code_cannot_catch_its_way_past_a_stop`).
1. A nested call skips a check (Task 4, `test_refusals_match_direct_calls`).
2. After a crash a write runs twice because the code used the clock (Task 4, `test_restart_with_clock_in_arguments_does_not_repeat_a_write`).
3. Twenty parallel calls raise twenty prompts (Task 4, `test_parallel_asks_raise_one_prompt`).
4. A script swallows a failed write and the model reports success (Task 5, `test_every_failure_is_listed`).
5. One script approval leaks into later calls, or covers a call that must ask on its own (Task 4, `test_script_approval_ends_with_the_script`, `test_script_approval_still_asks_for`).
6. A result carries a secret, the code encodes it, and the filter misses it (Task 4, `test_result_is_redacted_before_code_sees_it`).

---

### Task 1: Runtime spike (a gate; no product code)

**Files:** Create `docs/superpowers/research/2026-12-25-code-runtime-spike.md`; throwaway script and CI branch, not merged.

This is F46's spike table (F46 plan, Task 1, checks S1 to S11) plus the rows below. One spike serves both features. Run it on Linux, macOS and Windows, Python 3.11 and the newest supported version.

| # | Check | Pass when | First run on Linux |
|---|---|---|---|
| C1 | Wrong argument name; wrong result key | rejected before any tool runs, message names the line | passed |
| C2 | Three parallel keyword-only async functions of 0.3 s | under 0.5 s | 0.31 s |
| C3 | `json`, `re`, `sorted`, f-strings | work | worked |
| C4 | Fix the clock and the random seed from the host | two runs give equal values | not run; both are live by default |
| C5 | Fifty results in one `gather`, 16 MB together, all kept | works, under 2 s | five 1 MB results sent as `text` and parsed `data` hit the 64 MB limit; fifty in sequence, not kept, passed |
| C6 | Signatures of 40 real tools as stubs | type check under 300 ms | not run |
| C7 | Four models each write 10 scripts from the draft description, three of them using `task()` | at least 32 of 40 run on the first try, 38 after one retry | not run |

| C8 | Hard memory kill of the worker, watched at file-descriptor level | nothing on ziro's stdout or stderr | fails: `monty worker: allocation of ...` on stderr. Try a wrapper through `binary_path` |
| C9 | A script waits on a function that runs another script, on a machine with one CPU | both end | hangs with `max_processes=1` and the default `checkout_timeout` |

- [ ] Run everything; record versions, numbers and scripts.
- [ ] **Decision rule.** F46's rule for S1 to S11. C1, C2, C5, C8 and C9 must pass everywhere; tune the size constants for C5. If C4 fails, remove `datetime` and `random` from the code's reach and say so in the description. If C7 fails, improve the description and repeat once, then report to the owner.
- [ ] Commit `docs(research): code runtime spike`. **Stop and show the owner the table.**

### Task 2: One path for every call

**Files:** Create `graph/tool_call.py`. Modify `graph/nodes.py:1160-1989`. Test `tests/test_tool_call_path.py`.

**Interfaces (produces):**

```python
@dataclass(frozen=True)
class CallRequest: name: str; args: dict[str, object]; call_id: str; origin: Literal["model", "code"] = "model"
@dataclass
class RoundContext: ...   # built once per round: state, config, offered tools, policy, modes, grants, journal, hook runner, redactor, notices, state_update
@dataclass(frozen=True)
class Refused: message: str; kind: Literal["policy", "human", "hook", "excluded", "inactive", "interrupted"]
@dataclass(frozen=True)
class Planned: request: CallRequest; qname: str; source: str; args: dict[str, object]; pre_context: str | None; git_check: tuple[Path, str] | None
@dataclass
class CallOutcome: ok: bool; result: object; text: str; extra: str; artifact: object | None
async def judge(ctx: RoundContext, call: CallRequest) -> Refused | Planned     # origin "code": grants given this round count
async def execute(ctx: RoundContext, plan: Planned) -> CallOutcome              # LeaseLost and GraphBubbleUp propagate
```

`text` is the tool's own text; `extra` is what hooks and the language server attached. The node joins and caps them as today.

`ok` is false for an exception, a `ToolMessage` with `status="error"`, an MCP tool that reports an error, a built-in result that starts with `[error:` or `[refused:`, and a shell exit code other than 0. Ziro's own tools return failures as text (`fs/tools.py:674,706,747`), so without this a failed edit would count as a success. The MCP error flag is lost before the node sees the result (`tools/mcp_manager.py:362`): carry it through.

- [ ] **Step 1: failing tests** `test_judge_refuses_a_denied_call`, `test_judge_applies_hook_changed_args`, `test_execute_reports_a_tool_error_as_not_ok` (an exception, and through the real tools: `edit_file` with no match, `write_file` refused, `run_shell` exit 1, an MCP error), `test_state_update_from_a_command_is_merged`, `test_lost_lease_propagates_through_execute`, `test_round_grants_count_for_code_calls_only` (five parallel direct calls still raise five prompts). Run; expect FAIL (module missing).
- [ ] **Step 2: move the code.** Move, do not rewrite: same order of checks, same messages, same journal keys. `GraphBubbleUp` and `LeaseLost` still propagate; today `LeaseLost` is raised outside the tool's `try` (`graph/nodes.py:1783`), so `execute` must not catch it either. `run_code` itself runs inside that `try` and raises `LeaseLost` for a child: put `except LeaseLost: raise` before its `except Exception`, and test it through the node. The node keeps the round-level parts: two passes, grant saving, `PostToolBatch`, media follow-up, notices. The path without an approval queue keeps working for direct calls.
- [ ] **Step 3:** the full suite passes **with no existing test edited**. `uv run mypy .`.
- [ ] **Step 4: commit** `refactor(graph): one path to judge and run a tool call`. Ship as its own PR.

### Task 3: Runtime and signatures

**Files:** Create `code/__init__.py`, `code/runtime.py`, `code/stubs.py`. Modify `packages/ziro-core/pyproject.toml`, `packages/ziro-cli/pyproject.toml` (extra `code = ["pydantic-monty~=1.7"]`), added to `all`, and `OPT_IN_EXTRAS` in `packages/ziro-cli/src/ziro_cli/cli/upgrade.py` if F52 Task 2 has landed (`"code": ("pydantic_monty",)`). Test `tests/test_code_runtime.py` (skipped without the extra, required in one CI job per OS), `tests/test_code_stubs.py`.

**Interfaces (produces):**

```python
class ToolResult(TypedDict): ok: bool; text: str; data: object
ToolFn = Callable[..., Awaitable[ToolResult]]
@dataclass(frozen=True)
class CodeOutcome: value: object; printed: str; error: str | None
def available() -> bool
async def run_script(code: str, functions: Mapping[str, ToolFn], stubs: str, *, started_at: datetime, seed: int) -> CodeOutcome
async def close_pool() -> None
def function_names(offered: Iterable[str]) -> dict[str, str]          # bound name -> Python name
def stub_for(py_name: str, tool: BaseTool) -> str                     # "async def grep(*, pattern: str, path: str = ...) -> ToolResult: ..."
```

- [ ] **Step 1: failing tests**
  - Runtime: `test_last_expression_is_the_value`; `test_wrong_argument_name_is_an_error_before_any_call` (the function's call count is 0); `test_no_files_env_network_or_imports`; `test_endless_loop_ends_and_the_event_loop_stays_responsive`; `test_memory_bomb_is_an_error`; `test_nothing_reaches_stdout_or_stderr` (`capfd`, including a hard memory kill); `test_nested_scripts_do_not_deadlock`; `test_no_free_worker_is_a_script_error`; `test_printed_output_stops_at_the_limit`; `test_clock_and_random_repeat_for_the_same_start_and_seed`; `test_worker_crash_is_an_error_and_the_next_script_works`; `test_cancel_cancels_the_waiting_function`.
  - Stubs: `test_required_optional_enum_list_and_nested_arguments`; `test_injected_arguments_are_hidden` (`state`, `tool_call_id`, `config`); `test_name_that_is_not_an_identifier`; `test_two_names_that_become_equal_get_a_stable_suffix`; `test_argument_named_like_a_keyword` (an MCP argument `from` is accepted as `from_` and sent as `from`); `test_unknown_schema_falls_back_to_any`; `test_order_is_stable`.
- [ ] **Step 2:** run, expect FAIL. **Step 3: implement.** One lazy pool per event loop, `min_processes=0`. A script keeps its worker while it waits for an approval or a child, and the defaults (`max_processes` = CPU count, `checkout_timeout=None`) would let waiting scripts block all others for ever. Set `max_processes` to the most scripts that can be live at once (root, plus `max_parallel` children per depth) and `checkout_timeout` to 60 s, returned as a script error. `run_script` cancels its own waiting functions when it is cancelled; close it where subagents are closed at shutdown.
- [ ] **Step 4:** PASS with and without the extra. **Step 5:** commit `feat(code): script runtime and tool signatures (F60)`.

### Task 4: The bridge

**Files:** Create `code/bridge.py`. Modify `graph/journal.py` (:35, and nested keys). Test `tests/test_code_bridge.py`.

**Interfaces:**
- Consumes: `judge`, `execute`, `RoundContext`, `ToolResult`, `function_names`.
- Produces:

```python
DIRECT_ONLY: frozenset[str]          # qualified names from spec 5.2
PARALLEL_NAMESPACES = frozenset({"fs", "rag", "webfetch", "websearch", "lsp", "system"})
@dataclass(frozen=True)
class CallRecord: name: str; args: str; ok: bool; reason: str; result: str   # shell calls: full command, and the exit line with the failure text
class CodeBridge:
    def __init__(self, ctx: RoundContext, parent_call_id: str, *, max_calls: int,
                 approvals: Literal["call", "script"], code: str) -> None: ...
    functions: dict[str, ToolFn]
    records: list[CallRecord]
    extras: list[str]
    stop_error: BaseException | None              # latched; once set, every later call is refused
    state_update: dict[str, object]               # nested updates and grants, returned by run_code's Command
    async def close(self) -> None: ...            # cancels calls in flight itself; the runtime does it late. Safe twice
def nested_call_id(parent: str, qname: str, args: Mapping[str, object], occurrence: int) -> str
```

- [ ] **Step 1: failing tests**
  - `test_refusals_match_direct_calls`: parametrized over deny rule, mode `readonly`, human "no", `PreToolUse` deny, turn exclusion, untrusted-project rule. Verdict and reason text equal the direct call's.
  - `test_code_cannot_catch_its_way_past_a_stop`: a script wraps every call in `try/except` and loops; after the third denial nothing more runs. `test_lost_lease_stops_the_child`: `run_code` raises `LeaseLost`, no later call runs.
  - `test_only_offered_tools_are_functions`: a deferred tool that is not loaded is absent; `DIRECT_ONLY` tools are absent.
  - `test_parallel_asks_raise_one_prompt`: 20 calls in a `gather`, answer "allow", one prompt, 20 runs. `test_destructive_git_asks_each_time`.
  - `test_grant_from_code_reaches_the_thread`: a direct call in the next round does not ask. `test_grant_survives_a_crash_after_the_script`.
  - `test_nested_command_message_becomes_text`: no `ToolMessage` with an unknown id reaches the thread.
  - `test_prompt_shows_real_arguments_and_origin`.
  - With `approvals="script"`: `test_one_prompt_covers_the_script` (calls to three different `ask` tools, one prompt, all run); `test_script_prompt_shows_the_code_and_the_first_call` (the code has its own payload field, whole, passed through the node's `redactor`; `redact_args` would cut it at 120 characters, `permissions/gate.py`; the call's arguments use `redact_args` as today; options are `allow` and `deny` only); `test_script_prompt_shows_a_call_after_character_120`, in the TUI, the REPL and the headless renderer; `test_script_prompt_lists_granted_secrets` (what a shell prompt adds today, `graph/nodes.py:1609`); `test_script_denied_ends_the_script`; `test_script_without_asks_raises_no_prompt`.
  - `test_script_approval_ends_with_the_script`: the next script and the next direct call ask again; no thread, session or durable grant is written.
  - `test_script_approval_still_asks_for`: parametrized over destructive git and a hook's `ask`; F55 and F51 add their own row when they land. `test_script_approval_never_passes_a_deny`: deny rule, `readonly` mode, hook deny.
  - `test_restart_after_script_approval_does_not_ask_again`.
  - `test_nobody_to_ask_is_a_refusal`; `test_third_denial_ends_the_script`.
  - `test_reads_run_together_and_writes_in_order`.
  - `test_call_limit_counts_parallel_calls`: 60 in a `gather` with a limit of 50 run exactly 50.
  - `test_finished_call_is_not_repeated_after_a_restart`; `test_cut_off_call_reports_partial`; `test_restart_with_clock_in_arguments_does_not_repeat_a_write`; `test_saved_results_do_not_depend_on_completion_order`; `test_unsaved_parent_result_does_not_repeat_writes` (saving `run_code`'s result fails, then a restart). All with the real journal.
  - `test_result_is_redacted_before_code_sees_it`: a granted secret in the text, in hook text (`extra`), in an error, and inside JSON that becomes `data`. `execute` uses the `redactor` the tool node already holds (`make_dynamic_tool_node`), in a thread, before `data` is parsed.
  - `test_nested_arguments_pass_the_output_guard`: with an active output rule, a blocked string built inside the script and passed to `write_file` is refused and nothing is written; the same under `check_tool_calls: all` for a read tool, and not checked under `writes`.
  - `test_large_result_is_not_cut_to_the_message_cap`; `test_result_over_one_megabyte_is_marked`; `test_gathered_results_stay_under_the_total`: past `MAX_TOTAL_RESULT_BYTES` a result is cut and says so, and the script goes on; `test_media_result_is_text_only_for_code`; `test_json_text_is_parsed_into_data`, up to `MAX_DATA_BYTES`; above it `data` is `None` and code can call `json.loads`.
  - `test_restart_with_more_than_a_thousand_journal_rows`: three scripts of 200 calls in one round, then a crash; no finished write runs again.
- [ ] **Step 2:** run, expect FAIL.
- [ ] **Step 3: implement.** The guardrails plan (Task 16b) checks tool arguments in the agent node, where nested calls never appear. Move its per-call rule into one helper and call it from the bridge before `judge`; a block is a `Refused` with kind `policy`. Script approval lives in `RoundContext` keyed by the parent call id and is journaled as that call's `asked` row; `judge` consults it only where a permission rule returned `ask`. One lock around `judge`; one lock around `execute` for everything outside `PARALLEL_NAMESPACES`; a semaphore for the rest. Reserve the call count before the first `await`. The nested id is a hash of canonical JSON, so journal and approval keys follow from it. Each call writes two rows, and `CallJournal.open` reads 1,000 per round, so page its search until it is empty. `close_round` turns a finished `Command` into text and drops its grants: handle `run_code`'s there. Nested rows are never deleted early; `CallJournal.open` drops them at the next round. A function may bring its own lock and runner, which F46's `task()` needs to run children side by side and to reattach them.
- [ ] **Step 4:** PASS, and mypy. **Step 5:** commit `feat(code): call ziro's tools from code (F60)`.

### Task 5: The tool, the setting and `only`

**Files:** Create `code/tool.py`, `code/config.py`. Modify `graph/nodes.py` (`bound_tools` :77, the agent node's binding :609-740, `BASE_SYSTEM` and `render_system_prompt` :369), `graph/graph.py` (compaction's `schema_bytes_fn` :118, and building the tool per graph), `subagents/orchestrator.py` (:253-265, `run_code` stays outside the rights intersection), `permissions/policy.py`, `hooks/guards.py` (:77), `tools/bootstrap.py`, `tools/meta_tools.py` (signatures in the `load_tools` reply), `tools/namespaces.py` (reserve `code`), `graph/journal.py` (`code:run_code` in `REATTACH_TOOLS`), `core/config.py`, `core/trust.py` (`NARROW_KEYS`), `config_doctor/`, `plugins/tool_map.py`, schemas. Test `tests/test_run_code_tool.py`, `tests/test_code_config.py`.

**Interfaces (produces):** `CodeConfig(mode: Literal["off", "mixed", "only"] = "off", approvals: Literal["call", "script"] = "call", max_calls: int = 50)`; `load_code_config(profile) -> CodeConfig`; tool `run_code(code: str) -> Command` as `code:run_code`; `bound_tools(..., code_mode: str = "off")`, used by all three callers (agent node, tool node, compaction's size estimate) so they agree. F46 later replaces the argument with a small access object. `run_code` is dispatched by the tool node, which hands it the live `RoundContext`; it does not rebuild one from `config`.

- [ ] **Step 1: failing tests**
  - `test_off_binds_exactly_what_today_binds` (names, order and schema bytes); the same for a missing extra under `only`, plus one notice.
  - `test_only_binds_direct_only_tools_and_run_code`; `test_only_refuses_a_direct_call_with_the_hint`.
  - `test_loading_a_tool_in_only_mode_keeps_the_bound_list_identical`; `test_load_reply_has_the_signatures`; `test_signatures_return_after_compaction`.
  - `test_description_is_stable_across_turns`.
  - `test_every_failure_is_listed`: 40 good calls and 2 refused; both refusals are in the message, 20 successes are listed, the rest counted.
  - `test_script_error_after_two_calls_reports_the_calls`.
  - `test_hook_text_and_diagnostics_reach_the_message`.
  - `test_image_read_from_code_reaches_the_model` in `only` mode: the bridge keeps each `CallOutcome.artifact`, and the node adds its usual media follow-up after `run_code`.
  - `test_code_counts_as_one_round`; `test_hard_budget_makes_run_code_uncallable`: the bound list is unchanged (`bind_tools_uncallable`, prompt caching Tasks 5 and 6).
  - `test_untrusted_project_can_only_narrow`: order is `off < mixed < only`; `script` becomes `call`, never the reverse; `max_calls` takes the lower value.
  - `test_child_code_reaches_only_the_childs_tools`; `test_child_with_code_under_a_parent_without_it`; `test_no_queue_no_tool`.
  - `test_run_code_is_allowed_under_ask_everything_and_nested_calls_still_ask`; `test_deny_rule_naming_code_blocks_it`.
  - `test_only_prompt_and_load_reply_say_call_from_code`; `test_off_prompt_is_byte_identical`.
  - `test_shell_loop_guard_counts_nested_calls`, within one script and across rounds; the same for `verification_loop_guard`.
  - `test_compaction_budget_uses_the_bound_tools_of_only_mode`; `test_max_calls_above_200_is_a_config_error`.
  - `test_stop_ends_code_and_running_tools`: a shell started by the code is gone.
- [ ] **Step 2:** run, expect FAIL. **Step 3: implement.** The call records are stored in one place, `additional_kwargs["ziro_code_calls"]` on the `run_code` message. `hooks/guards.py` reads commands and their output from messages, so it reads these too, and `judge` hands hooks the records of the script that is still running. `narrow_untrusted` knows only the fields of `SpawnPolicy` and compares only numbers (`core/trust.py`): give `NARROW_KEYS` a model per section and an order for named values. Run `ziro schema --write`. The description states: when to prefer code, that calls need `await`, the result shape, the unsupported features found in Task 1, and one example.
- [ ] **Step 4:** PASS. **Step 5:** commit `feat(code): run_code and the code setting (F60)`.

### Task 6: On the screen

**Files:** Modify `runtime/runner.py` (:1852; the guardrails plan, Task 17, adds the `custom` stream mode and passes it to `on_event`: reuse it, or add it the same way if that plan has not landed), `io/turn_stream.py`, `code/bridge.py` (write through LangGraph's stream writer), `packages/ziro-cli/src/ziro_cli/tui/app.py` and its transcript widget, `packages/ziro-cli/src/ziro_cli/main.py`, `graph/interrupts.py` (origin line in the prompt), thread replay. Test `tests/test_code_stream.py`, one TUI snapshot (Linux only).

**Interfaces (produces):** `StreamEvent` kinds `code_call_start` and `code_call_end`, with `parent_call_id`; `on_event` gains `{"type": "custom", "data": ...}`. `event_channel` is not used: it is unset in the TUI. Consumers of `on_event` that do not know the type ignore it; check each one.

- [ ] **Step 1: failing tests** `test_nested_calls_show_under_run_code_in_order`; `test_refused_call_shows_its_reason`; `test_code_block_is_collapsed_and_opens`; `test_prompt_says_called_from_code`; `test_reopened_thread_shows_the_call_list` (from the saved message, since events are not saved); `test_events_never_touch_stdout`; `test_print_mode_json_includes_nested_calls`.
- [ ] **Step 2:** FAIL. **Step 3: implement. Step 4:** PASS. **Step 5:** commit `feat(tui): show tool calls made from code (F60)`.

### Task 7: Eval, docs and the default

**Files:** Eval arms under `tests/evals` and `evals/harbor/ziro_agent.py` (`--ak code=off|mixed|only`); hermetic test in `tests/e2e/hermetic`; `docs/programmatic-tool-calling.md`, `README.md` (and its copy), `AGENTS.md`, `apps/docs`, the shipped `configuring-ziro-agents` skill.

- [ ] **Step 1: hermetic test** `test_code_edits_files_after_one_approval`: a scripted model sends one `run_code` that greps, reads three files and edits two in `only` mode; the user approves once; both edits are on disk and five nested calls are on screen.
- [ ] **Step 2: eval** with `off`, `mixed`, `only` on at least three models. It costs money, so the owner starts it. Report success, billed tokens, model turns and time.
- [ ] **Step 3: docs:** how to turn it on, when it helps and when it does not, the two approval settings and what `script` gives up, and what code cannot do.
- [ ] **Step 4:** full suite, mypy, and one live TUI run with `/stop` in the middle. Commit `docs: programmatic tool calling (F60)`.
- [ ] **Step 5: the default** stays `off`. Changing it is a separate owner decision, with the numbers from step 2.

## Deviations from the spec
None planned. If Task 1 replaces the runtime, only Task 3 and the extra change.
