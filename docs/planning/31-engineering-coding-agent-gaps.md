# 31: Engineering flavour as a real coding agent (gap list, probe-validated)

Status: findings only, no fixes yet. Branch `docs/engineering-coding-agent-gaps`.

What stops the `engineering` flavour (`product_manager` / `architect` / `coder`)
from working the way Claude Code or Codex does on a real repo. Every item below
is tagged with how it was established:

- **[probe Pn]**: reproduced by running the installed release (see Method).
- **[direct]**: reproduced by calling the shipped tool function directly.
- **[code]**: read from source only, not exercised in a run.

## Method

- Installed release **ziro 0.3.2** (`~/.ziro/versions/0.3.2`, latest tag), run
  headless: `ziro --flavour engineering --agent coder -p "<task>" --json`.
- Provider `openrouter`, model `deepseek/deepseek-v4.1-flash` (the configured
  `OPENROUTER_MODEL`). The configured default provider (`OpenCode`) could not
  run at all, see G7.
- Two throwaway git repos built by `scripts/probe-engineering/build_fixtures.py`:
  `shop` (CRLF file with a bug, a bug at line 2405 of a 2405-line file, 12
  modules to rename across, on branch `feature/discounts`) and `calc` (20
  modules, one bug each, 20 failing tests). Each probe resets the repo first
  (`scripts/probe-engineering/run.sh`); the tool trace comes from the repo's
  checkpointer (`scripts/probe-engineering/trace.py`).

| Probe | Task | Result | Calls / rounds | Time |
|---|---|---|---|---|
| P1 | Fix `apply_discount` (CRLF file), run tests | pass | 9 | 33s |
| P2 | Fix `tax` at line 2405 of `big.py` | pass | 13 | 36s |
| P3 | "Which branch am I on, what did the last 2 commits change?" | pass | 2 | 10s |
| P4 | Rename `calc_total` across 14 files + docstrings, run tests | pass | 34 / 18 | 70s |
| P5 | Rewrite `apply_discount` with validation, add `Cart` + tests, go green, commit on `feat/cart` | pass, with workarounds | 24 / 12 | 52s |
| P6 | Fix 20 bugs, no codegen scripts | pass | 29 / 7 | 58s |
| P7 | Same 20 bugs, one module at a time, test each before the next | **fail: 12/20, cut off** | 64 / 39 | 92s |
| P8 | `--flavour engineering` with no `--agent`: "fix m00 and run its test" | **fail: nothing changed** | n/a | n/a |

The short version: with a decent model the coder handles small and medium
tasks. It breaks on **long sequential work** (P7), on **Windows line endings**
(P5), and at the **flavour entry point** (P8). Along the way it does **risky git
operations with no human in the loop** (P4, P5).

---

## P0: blocks real coding work

### G1. A turn dies after ~40 tool rounds, and reports it as the agent's fault [probe P7]

- `_DEFAULT_FOREGROUND_RECURSION_LIMIT = 80` (`ziro/runtime/runner.py:78`).
  One tool round costs 2 graph steps (agent + tools), so a turn ends near 40
  rounds. P7 stopped at round 39 with modules m12..m19 untouched.
- `coder` sets no `soft_/hard_tool_round_budget`, so the recursion limit is
  the only governor, and it's a hard crash rather than a graceful wrap-up.
- The cut-off reply says *"I was likely repeating an approach that wasn't working"*, which
  is false: the agent was making steady progress (one module per 3 rounds).
  The user is told to change approach when the right move is "continue".
- `ziro -p` exits **0** and the `--json` contract has no `recursion_limited`
  field, so scripts, CI and evals cannot tell a truncated turn from a finished one.
- Subagents are tighter still: `child_recursion_count_default: 25` (~12 rounds).

Fix:
1. Make the limit a per-agent setting (`tools.recursion_limit` or reuse the
   round budgets) and ship `coder` with a high ceiling (for example 400 steps)
   plus a soft budget that nudges a progress summary instead of a hard stop.
2. On hitting the ceiling, write a truthful status ("stopped at the step limit
   after N rounds; progress so far: ...; say continue to resume") and make
   "continue" pick up on the same thread.
3. Add `recursion_limited` (and a non-zero exit code for `-p`) to the headless
   contract.
4. Raise the subagent default, or derive it from the parent's.

Acceptance: P7 completes all 20 modules in one turn on the same model.

### G2. Multi-line edits on CRLF files can never match; `write_file` silently converts files to LF [probe P5, direct]

- `read_file` returns CRLF files with `\n` line breaks (direct call on a CRLF
  file: `'1\tdef f():\n2\t    return 1'`). The model copies that text into
  `edit_file(old=...)`, which does an exact substring match against the raw
  CRLF bytes, so any `old` spanning a line break fails with
  `` `old` not found ``. Single-line edits work, which hides the bug (P1, P2).
- P5: both multi-line edits failed. The agent spent a `cat -A` call figuring
  it out, then fell back to `write_file` for the whole file.
- `write_file` then wrote LF, converting `shop/pricing.py` from CRLF to LF
  (whole-file line-ending churn in the diff).
- On Windows with `core.autocrlf=true` (this machine), every checked-out text
  file is CRLF, so this hits nearly every multi-line edit.

Fix (in `ziro/fs/tools.py`): detect the file's dominant EOL; match `old`
against an EOL-normalized view; write `new` back in the file's EOL. Make
`write_file` keep an existing file's EOL (and BOM). Also stop decoding with
`"replace"` on edit, which can silently corrupt non-UTF-8 bytes on write-back:
refuse instead.

Acceptance: a multi-line `edit_file` on a CRLF file succeeds and `git diff`
shows only the changed lines.

### G3. The flavour's entry point can't write code, and there is no handoff to the coder [probe P8]

- `flavour.yaml` sets `default_agent: product_manager`. `--flavour engineering`
  with no `--agent` (and the TUI launch path once the flavour is picked) lands
  on the PM, whose `permissions` deny `fs_write:*` and `shell:*`.
- P8: asked to fix a one-line bug, the PM produced a polished bug report
  ("routing it rather than patching it myself... owned by the Coder") and
  changed nothing.
- There is no peer handoff tool between team agents. The personas tell agents
  to "say which teammate should take it next", which leaves the user to switch
  manually (`/agent coder` in the TUI, relaunch with `--agent` headless).
  `spawn_subagent` can't solve it: child rights are the intersection with the
  parent, so a read-only PM can't delegate writes (correctly).

Fix: either make `coder` the default agent, or add a `transfer_to_agent(agent,
brief)` tool that ends the turn and resumes the same thread on a teammate
(flavour members only), carrying the brief. Rights change to the target
agent's own policy, and the user sees the switch. Headless should follow the
transfer within the same `-p` call.

Acceptance: P8 fixes the bug with no `--agent` flag.

### G4. Risky git and file operations run with no human in the loop [probe P4, P5]

- P4: to check whether two test failures were pre-existing, the agent ran
  `git stash; ...; git stash pop` on the user's working tree, unprompted. A
  conflicting pop or an interrupted turn at that point leaves the user's
  changes stranded in the stash.
- P5: the agent created a branch and committed (as asked) under the user's own
  git identity, with no confirmation and no diff shown first.
- P4: 12 source files were rewritten by a shell-run Python script, not
  `edit_file`. So `FsConfig.deny_paths`, `max_write_bytes` and any
  `fs_write:*` gate don't apply, and the edits are invisible to anything that
  watches `fs_write`.
- `coder` runs `default_action: allow` with `ask: []` on `shell:*`. The
  shell deny regex covers exfil shapes (`git push`, `nc`, `scp`), not
  destructive local git.

Fix: add a git-aware rule to the shell gate (or a `pre_tool` hook next to
`egress_guard`) that classifies commands. `ask` for working-tree-destructive or
history-rewriting git (`stash`, `reset --hard`, `checkout -- `, `restore`,
`clean`, `rebase`, `commit --amend`, `branch -D`, `push`). `commit` should be
`ask` by default with a diff preview, `allow` once granted for the thread.
Separately, nudge file mutation through `edit_file`/`write_file` in the
persona and flag shell commands that write into the workspace
(redirects/`sed -i`/scripts) in the audit log.

Acceptance: P4 asks before `git stash`; P5 asks before `git commit` and shows
the staged diff.

---

## P1: measurably costs quality, time or tokens

### G5. Every tool result is truncated at 16 KB, including file reads [probe P2, P4, P5]

- `max_tool_message_tokens: 4000` (chars/4, so 16,000 chars) caps every
  `ToolMessage`. The largest tool message in P4 and P5 is exactly 16,082
  chars: the whole-file read of `big.py` truncated mid-file.
- `read_file`'s own default is 2000 lines, so a normal read is cut by a cap the
  tool doesn't know about. The model only recovered because it then tried
  `grep` + `read_file(offset=...)`, wasting a call and 16 KB of context each time.

Fix: have `read_file` size its window to the cap and end with an explicit
`[lines 1-412 of 2405; next: offset=413]` footer, so truncation is never
silent. Scale the cap with the model's context window (`max_tool_message_pct`
exists; make it the governing value for coding agents).

### G6. Tool calls in one round run one at a time [probe P6, code]

- P6 issued 20 `edit_file` calls in a single round, and they ran sequentially
  (`for tc in last.tool_calls: ... await ...ainvoke` in
  `ziro/graph/nodes.py`, ~line 685/820). For fast local tools that's fine;
  for parallel reads, greps, test runs on different targets, or MCP calls, it
  multiplies wall time.

Fix: execute read-only / concurrency-safe tools (`fs:*` reads, `rag:*`,
`web*`) with `asyncio.gather`, keep writes to the same path and `shell:*`
serial, preserve result order, and keep the permission gate per call.

### G7. The configured default provider fails headless [probe, setup]

- With `ZIRO_LLM_PROVIDER=OpenCode` (custom `openai`-style provider,
  `https://opencode.ai/zen/go/v1`), the first call failed:
  `400 MissingSessionID: Request is missing x-opencode-session`. All probes
  had to be forced onto `openrouter`.

Fix: let a custom provider declare per-request headers derived from the
session (`x-opencode-session: {thread_id}`) in `custom_providers.json`, and
have `ziro config doctor` flag known gateways that need it.

### G8. The headless contract is too thin to evaluate or script a coding agent [probe, all]

- `TurnResult.to_json()` returns the reply and guardrail/interrupt fields only.
  No tool calls, rounds, files changed, token usage, or the G1 flag. Every
  number in the table above had to be recovered from the checkpointer.

Fix: add an opt-in `--json=full` (or a `stats` block) with `tool_calls`,
`tool_rounds`, `recursion_limited`, `files_changed`, `usage`, `duration_s`.
Keep the existing keys and order, since it is a back-compat contract.

### G9. Shell state does not persist between calls [probe P5]

- Every shell call in P5 starts `cd "$ZIRO_PROJECT_ROOT" && ...`: the agent
  learned that `cwd`/env don't survive. `session: persistent`
  (`PersistentBashSession`) exists but `coder` doesn't enable it, so venv
  activation, `cd` into a package, and exported env vars are lost each call.

Fix: ship `coder` with `shell.session: persistent` and `interpreter: bash`,
after checking it with the background-shell and timeout paths.

---

## P2: parity gaps found in code, not exercised by the probes

| # | Gap | Where | Note |
|---|---|---|---|
| G10 | No prompt caching (`cache_control` appears nowhere) | `ziro/llm/` | Long coding turns re-send the full system prompt + tool schemas + history every round. Biggest cost lever on Anthropic. |
| G11 | No environment block (cwd, OS, shell, git branch/status, recent commits) in the system prompt | `ziro/graph/nodes.py` | P3 and P5 show the model compensates with 1-2 shell calls (`ls; git status; git log`) per task. Cheap to add, low risk. |
| G12 | No undo/checkpoint of file edits, no diff view of edits in the TUI or the approval modal | `app/tui/`, `ziro/fs/` | Claude Code's rewind and diff-on-approve. Needed before G4's `ask` is pleasant to use. |
| G13 | No code intelligence (LSP diagnostics, go-to-definition, references) | none | The coder has only `grep`. A diagnostics-after-edit hook would catch type errors before the test run. |
| G14 | No multi-edit (several edits to one file atomically) and no read-before-edit / stale-file check | `ziro/fs/tools.py` | P6's 20 single edits would collapse; a stale check prevents clobbering a file the user changed mid-turn. |
| G15 | `coder` start-up logs two `insecure agent config` warnings ([R1], [R2/R4]) on every run | `ziro/permissions/validate.py` | By design for an autonomous agent, but it's noise on every `-p` call. Silence once acknowledged in config. |

## Not gaps (worked in the probes)

- Reading before editing, locating code with `grep` + offset reads, and
  verifying with the test suite, unprompted (P1, P2, P4, P6).
- Batching independent edits in one round (P6: 20 edits, 7 rounds total).
- Honest reporting: P4 correctly identified two failures as pre-existing.
- Scratch scripts via `tmp://` + `$ZIRO_SCRATCH` (P4).
- Todo tracking with `write_todos` / `update_todo` across a multi-step task (P4, P6).

## Not covered by these probes

Each probe ran once, headless, on one model, against small Python repos on
Windows. Untested, so absent from the list above rather than cleared:

- The TUI path: approval modals, mode switching, plan mode, live rendering.
- Resuming after a G1 cut-off ("continue" on the same thread).
- Subagent delegation: the coder never spawned one, so the 25-step child
  limit and the HITL-boundary rules were not exercised.
- Compaction: no probe came near the context window.
- Long-running commands (`timeout_s: 120`), background shells, MCP tools.
- Other models (including the user's default provider once G7 is fixed),
  non-Python stacks, large real repos, Linux/macOS.
- Run-to-run variance (one sample per probe).

## Suggested order

1. G1 + G8 (one PR: limit, truthful cut-off message, `recursion_limited`, exit code).
2. G2 (fs tools EOL handling; pure, well-tested, Windows-critical).
3. G4 (git-aware gate), then G12 so the new `ask` prompts show diffs.
4. G3 (handoff or default agent).
5. G5, G9, G6, G11, G10.
6. G7 is independent and small; take it whenever.

Re-run the probe table after each step; P7 and P8 are the regression probes
for G1 and G3, and P5 for G2 and G4.
