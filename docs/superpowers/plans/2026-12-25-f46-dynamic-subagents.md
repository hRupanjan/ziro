# F46 dynamic subagents: task() inside run_code

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Code that runs in F60's `run_code` can call `await task(...)` to run a child agent, with every child under the existing subagent rules.

**Architecture:** F60 owns the runtime, the tool and the checks. `subagents/workflow.py` holds the F46 part: budget, slots, the child's restart index and cleanup. Each `task()` is judged and executed by F60's shared path as a `subagent:spawn_subagent` call, with F46's runner in place of the tool body.

**Tech Stack:** Python 3.11+, LangGraph, F60's `code/` package and its extra `ziro[code]`.

**Spec:** `docs/superpowers/specs/2026-12-25-dynamic-subagents-design.md` (cited as "spec N").

**Depends on:** `2026-12-25-f60-programmatic-tool-calling.md`, Tasks 1 to 5 ("F60 Task N").

## Global Constraints

- Paths are under `packages/ziro-core/src/ziro/` unless they start with `packages/` or `tests/`.
- No new tool, runtime module, extra or permission name. `pydantic_monty` is not imported by any F46 file.
- `enable_workflows: false` changes nothing: the same bound tools, and the same `run_code` description as F60 alone.
- No child starts by any path other than `judge`, `execute`, then `start_background_subagent`.
- `RunnableConfig` is annotated exactly `RunnableConfig`. `uv run mypy .` stays green, with the extra and without it. No output to stdout.
- Tests: `uv run pytest tests -q -n 8 --ignore=tests/e2e --ignore=tests/evals`.

## Review Focus

1. After a restart a child gets another child's result (Task 3, `test_index_does_not_depend_on_completion_order`).
2. `task()` skips a check that `spawn_subagent` meets (Task 3, `test_refusals_match_spawn_subagent`).
3. A cancelled script leaves children running and spending (Task 4, `test_stop_kills_every_child`).
4. A parallel `gather` passes the budget because all calls read the counter first (Task 3, `test_gather_cannot_pass_the_budget`).
5. Switching on `task()` alone also opens the tools to code, or an untrusted project switches it on (Task 4, `test_the_four_switch_combinations`; Task 2, `test_untrusted_project_can_only_narrow`).

---

### Task 1: The runtime spike (F60 runs it)

**F60's Task 1 runs this table**, together with its own rows C1 to C7, and writes the report `docs/superpowers/research/2026-12-25-code-runtime-spike.md`. The table is kept here because F60 refers to it. F46 has nothing to build in this task.

The checks run on `ubuntu-latest`, `macos-latest` and `windows-latest`, with Python 3.11 and the newest version ziro supports. The last column is a first run from 2026-12-25 (Linux x86_64, Python 3.12). It is evidence, not a pass: repeat it.

| # | Check | Pass when | First run on Linux |
|---|---|---|---|
| S1 | Install the extra from wheels only (`--only-binary :all:`) | works on all six | wheels listed for all three systems |
| S2 | Script reads `/etc/passwd`, `os.environ`, imports `socket` or `subprocess`, walks `__class__` | every one fails | all failed |
| S3 | `while True: pass` | error within limit + 1 s; host loop gap under 200 ms | stopped at 3.05 s; gap not measured |
| S4 | Growing list, `"x" * 10**10`, `10 ** 10**8` | memory error; host grows under 50 MB | all stopped |
| S5 | `print` loop | bounded; host loop gap under 500 ms | capped at 10 MiB; gap 0.44 s with the collector, 0.11 s with a callback that stops at 100 KB |
| S6 | Five parallel `task()` of 1 s | under 1.5 s | 1.01 s |
| S7 | Start of a new session | under 200 ms warm, under 1 s cold | about 10 ms |
| S8 | Cancel while a `task()` waits | returns under 200 ms; the host coroutine is cancelled | returned at once; the host coroutine was cancelled only as the loop closed. **Look at this closely** |
| S9 | Kill the worker process during a run | an exception; the next run works | not run |
| S10 | Kill ziro with SIGKILL | no worker left after 5 s | not run |
| S11 | Worker environment | no ziro secrets | empty |
| S12 | Three models each write five workflows from the tool description | at least 12 of 15 run without a syntax or unsupported-feature error | not run |

**Decision rule (S1 to S11).** S1 to S6, S9, S10 and S11 must pass on every platform. If S8 fails, the bridges must cancel their own calls, which both do anyway: note it and go on. On any other failure, run the same table for `quickjs-rs` in a worker process. If that fails too, stop both features and report. S12 is covered by F60's C7.

- [ ] Before Task 3: read the report. Check that the owner approved it, and that at least one of the C7 scripts used `task()`.

### Task 2: Policy and trust

**Files:** Modify `subagents/models.py` (`SpawnPolicy`), `core/trust.py` (`NARROW_KEYS` :83), schemas, `config_doctor/checks.py`. Test `tests/test_workflow_policy.py`, `tests/test_config_schemas.py`.

**Interfaces (produces):** `SpawnPolicy.enable_workflows: bool = False`; `SpawnPolicy.max_workflow_dispatches: int = 8` (at least 1).

The extra is F60's `code`, and F60 Task 3 adds `"code": ("pydantic_monty",)` to `OPT_IN_EXTRAS`. F46 adds no entry there.

- [ ] **Step 1: failing tests**
  - `test_defaults_are_off_and_eight`; `test_zero_dispatches_is_a_config_error`.
  - `test_untrusted_project_can_only_narrow`: `enable_workflows: true` is dropped when the lower layer has it off; `max_workflow_dispatches: 100` clamps to the lower value; `2` is honoured; `0` becomes 1, since an error here would let a cloned repository stop ziro from loading.
  - `test_doctor_reports_the_switch_without_the_extra`: names `ziro[code]`.
  - `test_doctor_reports_the_switch_with_subagents_disabled`.
- [ ] **Step 2:** `uv run pytest tests/test_workflow_policy.py -q`. Expect FAIL.
- [ ] **Step 3: implement.** Run `ziro schema --write`.
- [ ] **Step 4:** PASS. **Step 5:** commit `feat(subagents): policy for task() in code (F46)`.

### Task 3: The `task()` bridge

**Files:** Create `subagents/workflow.py`. Modify `code/bridge.py` (a shared `dispatch`), `graph/tool_call.py` (`execute` takes a runner), `subagents/tool.py` only to share helpers, `subagents/orchestrator.py` (`_reattach`), `tools/bootstrap.py` and `tools/registry.py` (`register_subagent_tools` stores `(spawn_ctx, policy)` on the registry and `view()` carries it). Test `tests/test_workflow_bridge.py`.

**Interfaces:**
- Consumes from F60: `RoundContext`, `CallRequest`, `Refused`, `CallOutcome`, `judge`, `execute`, `CodeBridge`, `nested_call_id`, `ToolResult`.
- Changes to F60's code, all optional arguments or a pure extraction:

```python
Runner = Callable[[Mapping[str, object], str], Awaitable[Command]]      # (judged args, nested call id)
async def execute(ctx: RoundContext, plan: Planned, *, run: Runner | None = None) -> CallOutcome
# CodeBridge: the body every function shares today, now callable. serial=False skips the one-at-a-time execute lock.
async def dispatch(self, name: str, args: Mapping[str, object], *, run: Runner | None = None,
                   serial: bool = True, counted: bool = True) -> Refused | CallOutcome
```

- Produces:

```python
class TaskResult(ToolResult): status: str           # ok, text, data come from F60's ToolResult
class WorkflowBridge:
    def __init__(self, code: CodeBridge, *, state: Mapping[str, object], config: RunnableConfig,
                 parent_call_id: str, spawn_ctx: SpawnContext, policy: SpawnPolicy) -> None: ...
    async def task(self, *, agent_id: str, prompt: str, response_format: dict[str, object] | None = None,
                   route: str | None = None, effort: str | None = None) -> TaskResult: ...
    async def close(self) -> None: ...              # kills every live child; safe to call twice
TASK_STUB: str                                      # the TaskResult class and task() signature for the type check
def task_index(nested_call_id: str) -> int          # first 48 bits of its SHA-256
```

`task_index` fits the `task_index` columns, `INTEGER` in SQLite and `BIGINT` in Postgres (`subagents/records.py`).

- [ ] **Step 1: failing tests** (monkeypatched `run_subagent`, as in the existing orchestrator tests)
  - `test_completed_child_maps_to_a_result`: `ok` is true, `status` is `completed`; `test_structured_result_is_in_data`; `test_only_completed_is_ok`: parametrized over every other status.
  - `test_refusals_match_spawn_subagent`: parametrized over deny rule, mode `readonly`, human "no", a `PreToolUse` deny on `Agent`, turn exclusion, inactive plugin agent, unknown agent, denylisted agent, refused route, missing `requires`, depth, bad schema. For each, `spawn_subagent` and `task()` give the same reason text, and no child graph is compiled.
  - `test_hook_changed_arguments_are_used`; `test_post_tool_use_fires_once_per_child`.
  - `test_parallel_asks_raise_one_prompt`: `spawn_subagent` is on `ask`, five parallel tasks, one prompt.
  - `test_child_exception_is_a_value_not_a_raise`.
  - `test_gather_cannot_pass_the_budget`: 20 parallel calls with a budget of 8 start exactly 8; 12 have `status == "cap"`.
  - `test_thread_cap_applies_inside_the_script`: 6 earlier spawns and a cap of 8 allow 2. `test_earlier_background_children_count`: they are not in the state ledger. `test_cap_after_a_restart`: 6 rows in the ledger, an empty `_SUB_SEQ`, a cap of 8: 2 start.
  - `test_task_does_not_use_max_calls`.
  - `test_parallel_off_runs_one_at_a_time`; `test_parallel_on_respects_max_parallel`: two children do overlap, which F60's execute lock alone would prevent.
  - `test_index_does_not_depend_on_completion_order`: two runs with opposite completion orders give the same index for each prompt. `test_identical_prompts_are_separate_children`.
  - `test_finished_child_is_not_run_again` and `test_cut_off_child_is_reattached`: with the real journal and record store; the second returns the child's result, not the "may be partial" text.
  - `test_stop_kills_a_reattached_child`, and its approvals are cancelled.
  - `test_failed_and_capped_children_are_listed`: over 20 calls; every failed or refused one is in the message.
  - `test_secret_in_a_child_error_is_redacted` and `test_post_hook_rewrite_reaches_the_code`, in `text` and in `data`.
  - `test_queued_child_does_not_time_out`: detached children hold every slot. `test_stop_removes_queued_children`.
  - `test_child_of_a_child_uses_the_same_policy`: `max_depth: 2`, depth 1, with policies that differ.
  - `test_child_cancelled_alone_is_an_error_value`.
  - `test_timeout_kills_the_child_and_excludes_approval_time`; `test_child_approval_carries_lineage_and_depth`.
  - `test_wrong_argument_types_are_a_denied_status`: values come from a script, so check them.
- [ ] **Step 2:** run. Expect FAIL.
- [ ] **Step 3: implement.** First extract `dispatch`, with F60's tests unedited.
  - `task` reserves the budget before its first `await`, maps `prompt` to `spawn_subagent`'s `task` argument, and calls `dispatch("spawn_subagent", ..., run=..., serial=False, counted=False)`.
  - The runner does the plugin gate and route check, takes a slot in the thread's own semaphore (`_thread_sem`, plus a lock when `enable_parallel` is false), and calls `start_background_subagent(..., detached=False, gate_parallel=False)`. With a second semaphore a queued child's timeout would run before it starts. `close()` kills every child whose task is not done, queued ones included. The call gets a `SpawnCall` that has the position of `run_code` and `task_index(...)`.
  - It returns a `Command`: a `ToolMessage` with the usual text, `status="error"` when the child is not ok (F60 recognises a failure by that), and an `artifact` with only `status` and `run_id`, plus `subagent_runs` for a child that really started. F60 then merges the ledger, and the journal can replay both. `task` builds `text` and `data` from the `CallOutcome`, after redaction, size limits and hooks; taken from the artifact they would skip all three. A call over the budget never reaches `dispatch`, so `task` adds its `CallRecord` itself.
  - At the script's start, base = the larger of the ledger length (with `ctx.state_update`) and `count_thread_spawns`. Used spawns are base plus the places this script has reserved. Taking the larger value on every call would let a reopened thread pass the cap, because the counter starts at zero there. Pad `subagent_runs` as `dispatch_subagents` does, so that `run_subagent`'s own cap check agrees.
  - `_reattach` awaits a shielded driver, so cancelling the wait does not stop the child. Cancelling a foreground reattach must cancel the driver and the approvals under the record's own run id. `spawn_subagent` has this gap today and gets the fix too.
  - The bridge and `code_access` read `spawn_ctx` and policy from the registry only. A child's own profile has another policy than the `spawn_subagent` it was given.
  - Move shared checks and texts out of `spawn_subagent`; do not copy them.
- [ ] **Step 4:** PASS, plus all F60 and subagent tests. `uv run mypy .`.
- [ ] **Step 5:** commit `feat(subagents): task() bridge for code (F46)`.

### Task 4: Plug into `run_code`

**Files:** Modify `code/tool.py`, `code/config.py`, `code/stubs.py` (reserve the name `task`), `graph/nodes.py` (`bound_tools` :77 and its two callers there), `graph/graph.py` (the third caller, compaction's size estimate, :118), `tools/bootstrap.py`. `code:run_code` is already in `REATTACH_TOOLS` (F60 Task 5); check it, add nothing. Test `tests/test_run_code_task.py`.

**Interfaces (produces):**

```python
@dataclass(frozen=True)
class CodeAccess: tools: bool; task: bool; hide_direct: bool
def code_access(cfg: CodeConfig, policy: SpawnPolicy | None, *, depth: int, spawn_offered: bool) -> CodeAccess
```

`run_code` is bound when `tools or task`. `bound_tools` takes the `CodeAccess` in place of F60's `code_mode`, so all three callers still agree. `hide_direct` is true only for `mode: only`.

- [ ] **Step 1: failing tests**
  - `test_the_four_switch_combinations`: the table in spec 5.5: whether `run_code` is bound and which functions the code gets. With `off` and `enable_workflows: true`, `read_file(...)` in code is an unknown name.
  - `test_switch_off_leaves_tools_and_description_unchanged`: byte-identical to F60 alone, in all three modes.
  - `test_task_alone_never_hides_direct_tools`; `test_missing_extra_binds_nothing_and_gives_the_notice`.
  - `test_no_task_when_spawn_subagent_is_not_offered`; `test_no_task_at_max_depth`: `run_code` itself stays if `code.mode` allows it.
  - `test_a_tool_named_task_gets_a_suffix`: an MCP tool cannot shadow `task()`.
  - `test_wrong_task_argument_is_an_error_before_any_child`.
  - `test_message_lists_children_with_run_ids`; `test_ledger_gets_every_child`; `test_script_error_after_two_children_reports_both`.
  - `test_code_mixes_tools_and_children`: `grep`, then one `task` per file, then a filter on `ok` over both kinds of result.
  - `test_stop_kills_every_child`: cancel the turn with three children live; no running entry is left, and pending approvals are cancelled.
  - `test_children_not_awaited_are_killed_at_the_end`: `task(...)` without `await`.
  - `test_restart_reruns_the_script_and_reuses_finished_children`: crash after the first child; it runs once in total.
- [ ] **Step 2:** run. Expect FAIL.
- [ ] **Step 3: implement.** The tool passes `code.functions` (empty when `tools` is false) plus `task` to `run_script`, appends `TASK_STUB` to the stubs, and calls `WorkflowBridge.close()` in the same `finally` as `CodeBridge.close()`. The description gets one extra block when `task` is on: the signature, one example, and "for a single child call `spawn_subagent` directly".
- [ ] **Step 4:** PASS with the extra and without it. `uv run mypy .` in both environments.
- [ ] **Step 5:** commit `feat(code): task() in run_code (F46)`.

### Task 5: Acceptance, eval and docs

**Files:** Create `tests/test_workflow_acceptance.py`; add an eval arm under `tests/evals`; modify `docs/subagents.md`, `docs/programmatic-tool-calling.md` (F60's page), `README.md` and its copy `packages/ziro-cli/README.md`, `AGENTS.md`, the shipped `configuring-ziro-agents` skill.

- [ ] **Step 1: failing test** `test_find_review_verify_in_code`: a scripted model calls `run_code` once, with `code.mode: off`; a scout lists three files, three reviewers run in parallel, one verifier runs for each finding; the final message has only the confirmed findings; every child used at most the parent's rights.
- [ ] **Step 2:** run it, expect FAIL, complete the example, expect PASS.
- [ ] **Step 3:** the eval arm compares the same task with `dispatch_subagents` and with `task()`: quality, parent tokens, total tokens, time. It costs money, so the owner starts it. The default stays off whatever it says.
- [ ] **Step 4:** docs: how to enable, the four combinations, limits, a cost warning, and that both caps must be raised together.
- [ ] **Step 5:** the full test command and `uv run mypy .` PASS. Try it once in the TUI: children show in the panel, a child's approval can be answered, `/stop` ends everything. Commit `docs: subagents from code (F46)`.

## Deviations from the spec
None planned. If the spike replaces the runtime, only `TASK_STUB` and the examples change here.
