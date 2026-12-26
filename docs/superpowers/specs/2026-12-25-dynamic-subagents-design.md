# Dynamic subagents: `task()` inside `run_code` (F46)

Status: draft for approval (2026-12-25).
Issue: [#205](https://github.com/hRupanjan/ziro/issues/205).
Builds on: **F60** ([programmatic tool calling](2026-12-25-programmatic-tool-calling-design.md), cited as "F60 N"), which owns the
runtime, the tool `run_code`, the spike and the extra `ziro[code]`; F09 (subagents), F44 (`response_format`), F45
(approval queue, shipped).
Plan: [2026-12-25-f46-dynamic-subagents.md](../plans/2026-12-25-f46-dynamic-subagents.md).

Paths are under `packages/ziro-core/src/ziro/` unless they start with `packages/`, `tests/` or `docs/`.
"Measured" means run on 2026-12-25 on Linux x86_64 with Python 3.12.

## 1. Goal

Today an agent delegates one tool call at a time: `spawn_subagent` or a fixed batch with `dispatch_subagents`.
A plan such as "find the files, review each one, then check every finding" needs a model turn between steps, and
every intermediate result passes through the parent's context. F60 lets the agent write code that calls ziro's
tools. F46 adds one function to that code, `task()`, which runs a child and returns its result. The script can loop
over children, filter and combine, and return only the final value.

## 2. Requirements

- **R1** `task()` is one more function inside F60's `run_code`, with its own switch, off by default. F46 adds no tool, no
  runtime and no extra.
- **R2** With only F46 on, `run_code` exists and `task()` is all it can call. With only F60 on, there is no `task()`.
- **R3** Every `task()` passes the checks a direct `spawn_subagent` passes: permission rules, hooks, turn exclusions, allowed
  children, plugin gate, route check, depth, spawn cap, rights intersection, parallel limits, approvals.
- **R4** Each script has its own dispatch budget, inside the thread's spawn cap.
- **R5** A bad script ends in an error and never freezes ziro. F60 provides this; F46 must not weaken it.
- **R6** `/stop` ends the script and every child it started.
- **R7** A restart while a script runs does not run a finished child twice.

**Non-goals:** anything F60 owns; detached children from a script; scripts that outlive the turn; `task()` at the maximum
depth.

**What would make this a failure (anti-goals):**

- A child runs that a direct `spawn_subagent` would have refused or asked about.
- A loop spends money without a limit.
- The model reaches for a script when one `spawn_subagent` is enough.

## 3. What exists today

| Fact | Where |
|---|---|
| Spawn tools, plugin gate, route check | `subagents/tool.py:151`, `:172`, `:231` |
| `run_subagent` does depth, allowlist, cap, rights, schema check | `subagents/orchestrator.py:909` |
| Every child registers through `start_background_subagent` | `subagents/orchestrator.py:1774` |
| Per-thread parallel limit | `subagents/orchestrator.py:1742` |
| Child timeout that excludes approval waits | `await_with_wait_clock`, `subagents/orchestrator.py:1696` |
| Restart safety: a child is found again by (message, position, index) | `spawn_run_id` `:650`; `subagents/records.py:139` |
| Tools that may re-run after a restart | `REATTACH_TOOLS`, `graph/journal.py:35` |
| Limits an untrusted project may only lower | `NARROW_KEYS`, `core/trust.py:83` |

### Corrections to #205

- It proposes an "interpreter middleware". ziro has no middleware layer for this and needs none: F60's tool runs the code.
- It says the tool needs "a sandboxed execution substrate", with F53 undecided. F53 phase 1 has shipped, but it fits
  poorly here (section 4).
- It binds `task(agent_id, prompt)`. F44 has since added structured results, so `response_format` is included.
- It says "every dispatch passes through `run_subagents`". That function gathers a fixed batch. The right seam is
  `start_background_subagent`, which also makes children visible and stoppable.
- It plans its own sandbox and `subagents/dynamic.py`. F60 now owns the runtime; F46 is a bridge in `subagents/workflow.py`.

## 4. Which runtime

This comparison is the evidence for F60's choice too (F60 4). F60 decides; the table stays here because it was measured here.

| | **A. `pydantic-monty` 1.7.0. Recommended** | B. `quickjs-rs` 0.4.0 | C. Python under the F53 sandbox |
|---|---|---|---|
| Language | subset of Python | JavaScript | full Python |
| Isolation | own Rust interpreter in a **separate worker process** | WebAssembly **inside ziro's process** | OS sandbox |
| Reaches files, network, environment | no (measured) | not by default; not tried | yes, minus the deny list |
| Endless loop | stopped at the limit (measured, 3 s) | stopped (measured), but **ziro's event loop froze for 2.1 s** | needs its own kill |
| Memory bomb | stopped at 64 MB in 0.1 s (measured) | stopped (measured) | no limit today |
| Five parallel `task()` of 1 s | 1.0 s (measured) | 1.0 s (measured) | needs a bridge we would write |
| Start | about 10 ms (measured) | about 0.7 s on first use, then 10 ms (measured) | 0.6 to 0.9 s |
| Platforms | Linux, macOS and Windows wheels | anything `wasmtime` supports | not Windows |
| Size and licence | about 16 MB download, MIT | `wasmtime` about 29 MB, MIT | none |

**Why A.** The endless-loop row decides it. A script that blocks the event loop also blocks the TUI and `/stop`; B
would need a worker process that we build, while A has one. Models also write Python more readily than a
JavaScript dialect. `langchain-quickjs` is not usable, since it pins `deepagents`. C gives far more reach than
`task()` needs and does not work on every platform.

**Limits of A found while testing:** `asyncio.gather(..., return_exceptions=True)` is not supported; classes work only
partly; printed output goes to ziro's stdout unless a `print_callback` is given, which would break the TUI. A
`print` loop is capped at 10 MiB by the library's own collector. The project is young and releases often, so the
version is pinned to `~=1.7` and hidden behind F60's `code/runtime.py`.

Also measured: the runtime type-checks the script against stubs before it runs. A wrong argument name, and a key that the
result type does not have, were both rejected with no child started. This works for a result type that extends another.

F60's Task 1 runs the spike, on all three platforms. It uses the check table kept in this feature's plan.

## 5. Design

### 5.1 The function

| Approach | For | Against |
|---|---|---|
| A. A separate `run_workflow` tool (the first draft) | independent of F60 | two tools, two bridges and two restart rules for the same idea |
| B. Let code call `spawn_subagent` as it is | almost no code | it returns text and may hand back a "still running" handle, which a script cannot use |
| **C. `task()` in `run_code`, judged as `spawn_subagent`. Chosen** | one tool, the same checks, a result made for code | depends on F60 |

```python
r = await task(agent_id="scout", prompt="List the modules under src/", response_format={...})
r["ok"]       # True only when the child completed
r["text"]     # the child's summary, or the reason it did not run or finish
r["data"]     # the structured result, or None
r["status"]   # "completed", "denied", "cap", "timeout", "error", "depth_blocked", "recursion"
```

- **The shape is F60's `ok/text/data`, plus `status`.** The first draft had `status/text/data`. One script now mixes tools
  and children, so one rule, "check `ok`", must hold for every call. Otherwise the model learns two shapes, and
  a helper such as `[r for r in results if r["ok"]]` fails for children. `status` stays, because "over the budget" and
  "the child failed" call for different next steps. Arguments are keyword-only, as in F60.
- **`task()` never raises for a child's failure.** Refusals, timeouts and errors are values.
- `route` and `effort` are accepted, with the same check as in `spawn_subagent`.
- `run_code`'s result message lists each child like any other call (F60 5.7), with its `run_id`. Its transcript
  stays available through `get_subagent_transcript`.
- The names of the allowed children are in `spawn_subagent`'s description. `task()` exists when `spawn_subagent`
  is bound (F60 R4), so that description is always there. A turn that excludes `spawn_subagent` keeps it bound (prompt
  caching R5) and refuses the call, so `task()` stays too and is refused in the same way. Hiding it for one turn would
  change `run_code`'s description and drop the cached prefix.

### 5.2 What happens on `task()`

1. Count it against the script's budget, then the thread cap. Over either: `status: "cap"`, nothing starts.
2. **Judge it as a call to `subagent:spawn_subagent`** through F60's `judge` (F60 5.1), with the real arguments. A deny
   rule, an `ask` prompt, a `PreToolUse` hook on `Agent` or a turn exclusion acts exactly as on a direct call.
3. Run it through F60's `execute`, with F46's own runner in place of the tool body. The journal, `PostToolUse` hooks and
   the live events come from there.
4. The runner does the plugin gate and route check, waits for a slot, and calls `start_background_subagent(...,
   detached=False)`. The child is visible in the TUI and stoppable, and its approvals go to the normal queue with its
   lineage. `run_subagent` applies depth, allowlist, cap and rights.
5. It waits with the policy's `timeout_s`, approval waits excluded. On timeout the child is killed: `status: "timeout"`.

**Parallelism.** F60 runs every call outside its read-only namespaces one at a time. `task()` is the exception: it is limited by
`max_parallel`, or to one child at a time with `enable_parallel: false`. Only the judging step is serial, so that one
prompt can cover a batch. Children that write at the same time are the same risk as `dispatch_subagents` today. Slots
are the thread's own, shared with background children, and a child's timeout starts when it gets one.

A script always blocks its tool call. A child at the maximum depth has no `task()`, though it may have `run_code`.

### 5.3 Restart

F60 re-runs the tool call from the top and finds each nested call by its content: tool, arguments and a count for
repeats (F60 5.8). F46 adds two things:

- **The child's index comes from that same content key.** Spawn records are looked up by (message, position, index)
  (`subagents/records.py:139`). A plain counter would be wrong: which child finishes first can change the order of later
  calls, and a child could then receive another child's result.
- **A child that was cut off is attached to again**, not reported as partial. `subagent:spawn_subagent` is already in
  `REATTACH_TOOLS`, and `task()` is journaled under that name. `run_code` itself enters the list as `code:run_code`, in F60.

A script that builds different prompts the second time starts new children, still inside the budget. F60 fixes the
clock and the random seed, which removes the usual cause.

### 5.4 Limits

| Limit | Value | Set by |
|---|---|---|
| Dispatches per script, refused ones included | `max_workflow_dispatches`, default 8 | policy |
| Spawns per thread | `max_spawns_per_thread`, default 8, still applies | policy |
| Refusals by a person per script | 3, shared with tool calls | F60 constant |
| Running time, memory, code length | 10 s, 64 MB, 32 KB | F60 constants |

`task()` does not use up F60's `max_calls`. The two budgets protect different things.

There is no limit on total wall-clock time. Dispatches times `timeout_s` bounds it, and `/stop` always works.

### 5.5 Configuration

```yaml
subagents:
  enable_workflows: false
  max_workflow_dispatches: 8
```

Both join `NARROW_KEYS`: an untrusted project can lower them and can never switch the feature on.

| `code.mode` | `enable_workflows` | `run_code` | It can call |
|---|---|---|---|
| `off` | `false` | absent | |
| `off` | `true` | bound | `task()` only |
| `mixed` or `only` | `false` | bound | tools |
| `mixed` or `only` | `true` | bound | tools and `task()` |

`enable_workflows` never makes direct tools disappear; only `code.mode: only` does. The extra is F60's `ziro[code]`. With the
switch on and the extra missing, nothing is bound and F60's notice names the command to run. In every mode `spawn_subagent`
and `dispatch_subagents` stay direct tools.

### 5.6 Protects, and does not

| Protects | Does not |
|---|---|
| Rights: a child gets at most the parent's | Against a child doing what its permissions allow |
| Spending: two caps on the number of children | Against the cost of each allowed child |
| Every rule and hook on spawning | Against a prompt injection in a child's text steering later prompts |

The last row is the same risk that `spawn_subagent` has, with one difference: no model turn sits between two
children. Child permissions and approvals still apply to every action. With F60's `approvals: script`, the script's one
approval covers spawning; a child's own tool calls still ask for themselves.

## 6. Tests

Unit tests with a fake `run_subagent` for budgets, ordering, cancel and restart. One table test sends each kind of
refusal through `spawn_subagent` and through `task()` and compares the reason text. One table test covers the four
rows of 5.5. One scripted-model acceptance test finds, reviews and verifies with three kinds of child. Escape, loop
and memory tests belong to F60.

## 7. Risks

| Risk | Answer |
|---|---|
| F60 changes or slips | F46 touches it only in the places named in plan Tasks 3 and 4; the policy keys do not depend on it |
| The model overuses scripts | off by default; an eval compares cost and quality before any default changes |
| The spawn cap of 8 makes workflows small | the owner raises both limits knowingly |

## 8. Decisions for the owner

| # | Decision | Recommended |
|---|---|---|
| D1 | `task()` inside `run_code`, no tool of its own | yes |
| D2 | Default | off, with its own switch |
| D3 | Does the thread's spawn cap still apply inside a script? | yes |
| D4 | Result shape | F60's `ok/text/data`, plus `status` |
| D5 | Which rule governs `task()` | the one for `subagent:spawn_subagent`; no new permission name |
| D6 | Allow `task()` with `code.mode: off` | yes, as the only function |
| D7 | Order | F60 Tasks 1 to 5, then F46 |

The runtime itself is F60's decision.

## 9. Left to the builder
The example text for `task()` in `run_code`'s description.

## 10. Sources (checked 2026-12-25)
- https://github.com/pydantic/monty and https://pydantic.dev/docs/monty/concepts/resource-limits/
- https://github.com/langchain-ai/quickjs-rs
- https://docs.langchain.com/oss/python/deepagents/dynamic-subagents and https://docs.langchain.com/oss/python/deepagents/interpreters
- https://github.com/simonw/research/tree/main/monty-investigation
- https://github.com/genotrance/quickjs-ng
