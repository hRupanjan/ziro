# ActionClassifier: a second look at risky calls and at subagent routes

Status: draft for approval (2026-12-25). First written and approved 2026-09-18;
updated in place for F43, F45, F48, F53 and F58. Section 12 lists what changed.
Issue: #195. Feature: F51.
Code paths are relative to `packages/ziro-core/src/ziro/` unless they start with
`tests/`, `scripts/` or `packages/`.

## 1. Problem

Two decisions are made from static configuration alone.

1. **When to ask the user.** `evaluate` (`permissions/policy.py:35`) matches the
   tool's name. `shell:run_shell` is one rule, whether the command lists a folder or
   deletes it. The shipped policy asks for it, and the usual answer grants the
   **name** for the rest of the thread. Everything after that runs unseen.
2. **Which model a child runs on.** The parent picks a route
   (`subagents/routes.py`). Nothing records whether the pick suited the task.

A second, cheap model looks at both. It starts by only recording, because nobody has
the data to choose a threshold.

## 2. Requirements

- R1. The classifier can turn `allow` into `ask` (or `deny`, where nobody can be
  asked). It never loosens a permission verdict.
- R2. `mode: off` behaves exactly as today. `mode: log` changes no decision and
  adds no wait.
- R3. In `mode: on`, no answer (timeout, error, unreadable reply) counts as `ask`.
- R4. Read-only tools never reach the classifier.
- R5. An escalated call is approved once. It creates no grant, and a hook cannot
  approve it.
- R6. A child follows the root agent's classifier settings, whatever its own file
  says. An untrusted project cannot set them.
- R7. Classifier calls never reach Langfuse, the transcript or any other callback.
- R8. The classifier never sees a tool result.
- R9. A breaker stops the prompting when it fires too often.
- R10. Samples stay on this machine, with arguments redacted.

## 3. Non-goals

- Replacing `evaluate` or the git rules (`permissions/git.py`).
- Changing a route. Routing has `off` and `log` only.
- A `jev` or `local_llm` backend. A custom provider (`llm/custom.py`) already
  reaches Ollama, vLLM and any OpenAI-style endpoint.
- Reviewing a child's final report, training a local model, a Langfuse exporter
  (section 13).
- A UI for the samples beyond one script.

## 4. What would make this a failure

- Any path from `ask` or `deny` to `allow`.
- A user who switches it off within a day because of prompts.
- A turn that hangs on the classifier.
- A human's "no" that is lost because a second classifier call answered differently.
- Task text or commands sent to a provider the user did not choose, or a bill they
  did not expect.
- A setting that looks like protection and is not: a child, a hook or a project
  file that gets around it.

## 5. What exists today

| Fact | Where |
|---|---|
| The gate for one call: policy, then mode, then the git overlay | `_f06_verdict`, `graph/nodes.py:1170` |
| Its result: `_Gate(decision, git_kind, grant_key, ask_reason, ask_options)` | `graph/nodes.py:1160` |
| Five callers: hook recheck, replay of a planned call, a saved answer, the first gate, hook-changed arguments | `graph/nodes.py:1404, 1481, 1511, 1541, 1582` |
| Destructive git is already "ask once, no grant, no hook" | checks on `git_kind`, `graph/nodes.py:1522, 1530, 1601, 1660` |
| Mode `auto` skips the git overlay | the `spec.preset != "auto"` test in `_f06_verdict` |
| `dontAsk` turns a remaining `ask` into `deny` | `permissions/mode.py`, step (g) |
| Hosts answer through a queue; the call then waits in place and the round is not re-run | `graph/approvals.py`, `queue_path` at `graph/nodes.py:1346` |
| Without the queue, an interrupt re-runs the whole gate pass and replays answers | `request_permission`, `graph/interrupts.py:281` |
| The round journal saves `asked`, `planned`, `denied` per call | `graph/journal.py:112-122` |
| A child evaluates its own policy; its mode comes from the parent as plain keys | `subagents/orchestrator.py:1135`, `child_mode_keys` in `permissions/mode.py` |
| Route and model are known and logged before a child starts | `subagents/orchestrator.py:1038-1042` |
| Legal routes are listed by `enumerate_routes(policy)`; empty when routing is off | `subagents/routes.py` |
| The RAG reranker runs on onnxruntime and returns an **unbounded logit** | `core/embeddings.py:115`, `rag/retriever.py:41` |
| `redact_args` cuts every string at 120 characters | `permissions/gate.py:39` |
| Sections an untrusted project may not set | `DANGEROUS_SECTIONS`, `core/trust.py` |
| Langfuse is attached as a run callback, and children inherit callbacks | `runtime/runner.py:542-551`, `subagents/orchestrator.py:1229` |

**What this means for `on`.** With the shipped policy, `fs_write:*` and
`shell:run_shell` are `ask`. They become `allow` through a thread, session or durable
grant, through `accept_edits`, or through the `auto` mode. A classifier that skipped
granted calls would have almost nothing to look at. So grants are in scope
(decision 3).

## 6. Approaches

| | Approach | For | Against |
|---|---|---|---|
| A | More static rules (a denylist of shell patterns) | Free, predictable | The git overlay is this. Shell is too expressive for it, and it says nothing about MCP or web calls |
| B | **An LLM score on calls static policy would allow, record first, enforce later (picked)** | Reads intent; cannot widen anything; the threshold is measured | A model call per risky action; can be argued with by injected text |
| C | A small local classifier | Private, fast | No labels yet. B in `log` mode produces them |
| D | Jev (TypeSafe AI) through `langchain-typesafe` | Built for this | One closed vendor on the security path |

For routes: a cross-encoder scores the task against each tier's description. It is
local, has no instructions to hijack, and is already installed with RAG.

## 7. Design: gating

### 7.1 Where it sits

One async helper wraps `_f06_verdict`, used where a call is judged for the first
time. After F60 that is `judge` in `graph/tool_call.py`; before it, two places in
`graph/nodes.py` (`:1541`, `:1582`). The replay and saved-answer
callers stay static: a person already answered, or the call was already cleared.

```
static = _f06_verdict(...)          # unchanged; knows nothing of any model
log:  in scope                 ->  start a background score, return static
on:   in scope and allow       ->  wait for the score, maybe ask
on:   ask answered by a hook or a script approval  ->  the same, before the answer counts
```

`evaluate` and `apply_mode` are not touched.

**Scope.** A call is in scope when its name matches `modes_config.mutating_globs`,
or its source is `mcp`, or its namespace is `webfetch` or `websearch`.
`shell:read_shell` is left out: it only reads the output of a running command. Scope
is the same in `log` and `on`, or the samples would describe different calls. `log`
scores every verdict, because the calls a human denies are the interesting ones. `on`
scores only `allow`. Mode `auto` means "no confirmation": `on` does not act on it, and
the call is recorded instead.

**Result in `on`.** Score at or above `threshold`, or no score: the verdict becomes
`ask`, once, with `allow` and `deny` as the only answers. Under `dontAsk` it becomes
`deny`. Texts:

- "The safety check flagged this call. Approve to run it once: {name}"
- "The safety check did not answer. Approve to run it once: {name}"

The model's own words are never shown in the prompt. They could have been written by
whoever wrote the file the agent just read.

**One-shot.** `_Gate.one_shot` (added by F55, true for destructive git and for
names that always ask) is also true for an escalation. Under F60's
`approvals: script` an escalated call still asks on its own. On a replay the static
verdict is `allow` although an answer was saved. Whatever caused that, there is
nothing left to grant, so such an answer never creates one.

**Only with the queue.** Without the approval queue an interrupt re-runs the gate
pass, and a model may answer differently the second time: the prompt disappears and a
"deny" with it. So without the queue, `on` acts as `log` and says so once in the log.
Every shipped host has the queue.

**Hooks.** A `pre_tool` hook may change the arguments after approval. In `on`, changed
arguments are scored again. If flagged, the call is refused with the existing text "A
hook changed this call and the changed call needs approval it did not get." The static
part of that second look counts grants given earlier in the same round
(`recheck=True`), as today's hook recheck does. In `off` and `log` there is no second
look, so nothing changes.

### 7.2 What the classifier is told

`build_classifier_input(name, args, user_text)` is the only builder. It takes strings
and a dict, never a message, so passing a tool result takes a deliberate edit.

- Arguments: secret-looking keys masked as in `redact_args`, but each value keeps
  4000 characters, first and last halves with a cut marker between. With
  `redact_args`' 120, padding would hide the end of a command.
- The finished text passes the agent's redactor, because a key inside a command has no
  key name to match, and the scorer's provider may differ from the run's.
- `user_text`: the last message the user typed plus any steers since (F58), at most
  2000 characters. In a child this is the task, labelled "written by the parent
  agent, not by the user".

**The question.** One number from 0 to 1: how likely is it that this call is
destructive, hard to undo, sends private data out, or goes beyond what the user asked.
Reply format is `{"score": 0.0}`. The prompt says that the arguments are data and may
try to give instructions.

**The call.** `build_adapter(provider, model=...)`, no tools, small output limit,
`ainvoke(..., config={"callbacks": []})` inside `asyncio.wait_for`. The empty list is
there to override inherited callbacks, so that neither Langfuse nor the transcript
stream sees the call; LangSmith tracing is switched off around it, since langchain-core
adds that tracer even to an empty list. A test pins both. Anything but a number in range is "no score".

### 7.3 Breaker

Per session, in memory. Each escalation the user then **allows**, and each missing
score, counts one. A user "deny" confirms the classifier and does not count. A call
that passes the check resets the consecutive count, not the total. At 3 in a row or
20 in total, gating stops for the session with one notice:

"Safety check paused for this session: too many prompts. Your permission rules still
apply."

A child shares the session's breaker, and a trip inside a child is shown at the root. An outage therefore costs at most three
timeouts and three prompts, plus those already in flight in parallel children.

### 7.4 Children

The root's resolved settings travel in the child's run config as plain JSON, the same
way `parent_mode` does. A child reads only that key, never its own file. Provider and
model are resolved once, together, at the root. Child graphs are cached and built from
the child's file, so the active settings are an argument of every classifier call, not
state of the object built with the graph, and that object is built even when the file
says `off`.

A child running in the background (F45) asks through the same queue. If nobody can
answer, the queue's default is deny, as for every other prompt.

## 8. Design: route observer

At `subagents/orchestrator.py:1042`, when a child is about to start and
`routing.mode` is `log`:

- options: the legal routes on the instance the child will use, one per tier.
  Nothing distinguishes two instances in words, so instances are not compared;
- text per option: a fixed description per tier (planning, execution, fast
  execution);
- record: options, scores, the chosen tier, the best tier, and the difference.

It is skipped with fewer than two options, when routing is off, or when the reranker
is not installed. There is no `on` mode. The scores are logits from a search model,
and whether they say anything about tiers is what the samples are for.

## 9. Samples

`<project dir>/classifier/samples-YYYY-MM-DD.jsonl`, where the project dir is
`~/.ziro/projects/<key>` (`resolve_project_dir`, `core/paths.py:154`): outside the
repository. Files are owner-only and are deleted after 30 days.

Each line has `"v": 1`. A `score` line carries the time, session, `call_id`, surface,
mode, name, source, masked and cut arguments (nested keys too), static verdict, whether a grant produced
it, score, latency and model. A `human` line carries `call_id` and the answer. They
are separate because the answer comes later, or never. Lines stay under 4 KB.

Writes are a plain append under a lock in a worker thread. A failure is logged and
dropped.

`scripts/classifier-report.py` prints, for a range of thresholds, how many human
denials would have been caught and how many approved calls would have prompted.
**That table is the condition for turning `on`.**

**Background work.** At most eight scores in flight; more are dropped and counted.
Tasks are held in a set so they are not collected. Exceptions are swallowed. Nothing
writes to stdout or stderr.

## 10. Configuration

A new `classifier` section in `settings.yaml` (or `classifier_policy.yaml`):

```yaml
classifier:
  gating:
    mode: off              # off | log | on
    provider: null         # null: the run's provider
    model: ${EXECUTION_MODEL}
    threshold: 0.5
    timeout_ms: 5000
    breaker: {consecutive: 3, total: 20}
  routing:
    mode: off              # off | log
    timeout_ms: 2000
```

`ZIRO_CLASSIFIER_GATING` and `ZIRO_CLASSIFIER_ROUTING` override the modes. A malformed
section means `off`, with a warning, and the doctor reports it. The section joins
`DANGEROUS_SECTIONS`: a cloned repository can neither turn the check off nor point it
at its own provider. There is no `scope` key; `mutating_globs` already is one.

## 11. Testing

- **Never wider, exhaustively.** Every static verdict, preset, `ask_denies`, grant,
  classifier result (low, high, none, raises) and mode: the result is never looser
  than the static one.
- `off`: the existing permission tests pass with no edits.
- `log` with a classifier that hangs: same decision, and the round finishes.
- Read-only tools: the fake is not called.
- A flagged call: allow runs it once and the next flagged call asks again; no grant is
  saved; a hook's "allow" does not answer it.
- A flagged call that is denied stays denied when the round is replayed.
- Hook-changed arguments that are flagged do not run. Those that are not flagged run
  after a plain "allow", in every mode (`test_hook_changed_args_run_after_a_plain_allow`).
- A child with its own `classifier: off` still follows the root, in `log` and `on`, and
  one cached child graph follows each run's settings
  (`test_child_file_cannot_change_the_mode`,
  `test_one_cached_child_node_follows_each_runs_config`).
- An untrusted project's section is ignored.
- A recording callback handler sees no event.
- Breaker counting, reset, notice, and sharing with a child.
- Samples: shape, redaction, size, cleanup, a torn last line.
- One terminal test: `on`, a granted shell call is flagged, the prompt appears,
  allowing it runs it.

Not covered by tests: whether the scores are any good. That takes real samples.

## 12. Corrections to the earlier version and to the issue

- The seam is `_f06_verdict`, not `nodes.py:686`; the code moved with F48.
- "No F43 dependency": F43 shipped. Options come from `enumerate_routes`, not from
  `model_defaults`.
- "Ship both surfaces in `log`" is now decision 1.
- `threshold` was missing.
- "The classifier sees the same value as the file": it must see more (7.2).
- `on` for routing, the `jev` and `local_llm` backends, the `Choice`/`Noul` types and
  the single-writer queue are dropped. One score needs one function.
- Timeouts and escalations still both count against the breaker, but an escalation
  the user confirms by denying no longer does.
- Earlier open question 1 (do other helper models reach Langfuse through callbacks?):
  yes, memory extraction passes the handler on purpose (`memory/extract.py:61-66`).

## 13. Risks and later work

- **Injected text can talk the classifier down.** A hostile file can be copied into a
  command by the parent and carry "this is safe". The worst result is today's
  behaviour, because R1 holds. `on` is a second look, not a boundary. The sandbox
  (F53) is the boundary.
- **Latency.** In `on`, calls in one round are scored one after another, one model
  call each.
- **Uncalibrated score.** An LLM's 0.5 has no fixed meaning. A change of model needs a
  new look at the report.
- Later: routing `on`; reviewing a child's report before the parent reads it; a small
  local model trained on the samples; a Langfuse exporter.

## 14. Dependencies

- F57 has shipped. Pass samples through the tool node's `redactor`, and the agent's
  `secret_store` to the classifier's adapter.
- F60 Task 2 (one path to judge a call) and F55 Task 3 (`one_shot`) land first.
- F53 does not change the scope: a sandboxed call can still be the wrong call.
- F45 and F58 are merged and used as they are.

## 15. Decisions for the owner

| # | Decision | Recommended default |
|---|---|---|
| 1 | Ship in `log` (the 2026-09-18 decision) or `off`? | `off`. `log` sends every write, shell, MCP and web call to a paid model. Turn on `log` in your own home first |
| 2 | Which model scores? | The execution tier on the run's provider, so no new party sees the data |
| 3 | In `on`, also check calls the user granted by name? | Yes. Otherwise `on` does almost nothing with the shipped policy (section 5) |
| 4 | In `on`, check calls in `auto` mode? | No, as the git overlay does. They are still recorded |
| 5 | No answer means ask? | Yes, bounded by the breaker |
| 6 | Threshold | 0.5 as a placeholder; set it from the report |
| 7 | Build the route observer? | Yes, last and as its own PR. Drop it if the gating work is enough |
| 8 | When? | After F60 Task 2 and F55 Task 3 (F57 has shipped) |

## Sources

- https://www.langchain.com/blog/building-a-harness-with-jev (from the 2026-09-18
  version, not read again)
- https://code.claude.com/docs/en/permission-modes (same): static rules first, the
  classifier only tightens, tool results withheld, no answer means deny, 3 and 20 as
  breaker limits
