# Multi-Turn Extension for the TUI-Driven Eval Harness

Date: 2026-09-19
Status: Design, pending implementation plan
Branch context: fix/ext-projects__rerank
Extends: docs/superpowers/specs/2026-09-18-tui-eval-harness-design.md

## Problem

The TUI harness shipped single-turn: one golden drives one `submit` on a fresh
`thread_id`, and scoring collapses the thread to a single verdict. Real usage is
a conversation: a user asks, the agent acts (often behind a HITL gate), the user
follows up on that same context, and correctness depends on the agent carrying
state across turns. The DeepEval `-p` path already simulates multi-turn
conversations (tier2, three sim turns), but it runs the headless path whose HITL
`ask` gate auto-denies, so it never validates a multi-turn flow that includes a
real permission approval between turns.

We want multi-turn validation on the real TUI path, where turn N can approve a
gated tool and turn N+1 depends on that tool's effect, all on one pinned thread.

## Background (verified this session)

- **The recovery layer is already multi-turn-aware.** `recover_trajectory`
  (`tests/evals/trace_recover.py`) reopens `checkpoints.db` by `thread_id` and
  reads the FULL message list for the thread, every turn included. It is the
  driver and the scorer that currently flatten that history to one trajectory,
  not the recovery.
- **A thread persists across turns.** `ziro --thread <tid>` resumes the same
  checkpointer thread; submitting again on a live session appends to the same
  message channel. No new plumbing is needed to carry context between turns; the
  checkpointer already does it.
- **The cascade is turn-agnostic.** `score_case` (`tests/evals/cascade.py`)
  scores one `Trajectory(tool_names, final_reply)` against one golden. It does
  not need to change to score a single turn; it needs to be fed one turn at a
  time.
- **`normalize_messages` collapses.** It returns `final_reply` = last AIMessage
  and `tool_names` = every tool call in the whole thread. For multi-turn we need
  the same normalization applied to a per-turn slice, not the whole thread.

## Design

Additive. Single-turn goldens keep working unchanged; a golden becomes
multi-turn only by carrying a `turns` list.

### Golden schema additions (backward compatible)

A golden gains an optional `turns` array. When present it supersedes the
single `input` / `expected_output` pair:

```json
{
  "turns": [
    {"input": "Create hitl_probe.txt with the word approved",
     "expected_tools": [{"name": "write_file"}],
     "hitl": [{"expect": "ask", "action": "approve"}]},
    {"input": "Now read it back and tell me the word",
     "expected_tools": [{"name": "read_file"}],
     "expected_output": "approved"}
  ]
}
```

Each turn carries the fields a single-turn golden already understands (`input`,
`expected_output?`, `expected_tools?`, `hitl?`, `forbidden_tools?`,
`snapshot?`). A golden with no `turns` is treated as a one-element conversation,
so `load_goldens` and every consumer stay backward compatible.

### Layer 1 driver: submit-loop on one thread

`_drive_one` changes from one `submit` to a loop over the golden's turns, all on
the same pinned `tid` and the same live session:

1. Mint `tid`, launch once (`--thread <tid> --mode ask --flavour ...`).
2. For each turn: `wait text <ready>`, `submit` the turn input, run the turn's
   HITL script if any, `wait text <done>`, optional `expect snapshot`.
3. Record a per-turn outcome; a wedged turn N marks that turn `error` and stops
   the conversation (later turns depend on it, so they are `skipped`, not run).
4. Close once at the end.

The manifest row grows a `turns` array:
`{golden_id, thread_id, status, turns: [{index, hitl_seen, hitl_ok, snapshot_ok,
status}]}`. The top-level `status` is `ok` only if every turn is `ok`. This keeps
the existing single-turn shape as the one-element case.

### trace_recover: a turn splitter

Add `recover_turns(thread_id) -> list[Trajectory] | None` beside
`recover_trajectory`. It reads the same full message list, then segments it on
HumanMessage boundaries: each user message opens a new turn, and that turn's
`Trajectory` is the normalization of the messages from that HumanMessage up to
(not including) the next one. `recover_trajectory` stays as the single-turn
convenience (equivalent to the last turn, or the whole thread flattened) so
nothing that calls it today breaks.

Turn count from the trace must line up with the golden's turn count; a mismatch
(agent asked a clarifying question that added a HumanMessage, or a turn never
completed) is a scorer `error` for that golden, never a silent realignment.

### Layer 2 scorer: score per turn

`_score` gains a branch: when a golden has `turns`, recover with `recover_turns`,
zip golden turns to trajectory turns, and run the existing `score_case` once per
turn. A conversation passes only if every turn passes. The judge still fires at
most once per turn and only on the residual (a turn with an `expected_output`
whose match needs semantics), so a three-turn golden with one judged turn spends
one judge call, not three.

Per-turn results roll up: `{golden_id, verdict, turns: [{index, verdict, score,
reason, judged}]}` plus the aggregate. A single-turn golden reports exactly as it
does today.

## Data flow

```
golden with turns[]
      |
      v
Layer 1 driver  --shell-use-->  real TUI (one --thread tid, submit per turn)
      |                              |
      | manifest {tid, turns[]}      +--> checkpoints.db (full multi-turn trace)
      v                                   |
Layer 2 scorer  <-- recover_turns(tid) ---+   (split on HumanMessage boundaries)
      |
      | per turn: cascade (deterministic floor -> judge on residual only)
      v
report (per-turn verdicts, conversation passes iff all turns pass)
```

## Error handling

- A wedged turn N: that turn is `error`, turns N+1.. are `skipped`, the
  conversation is `error`. The run does not freeze (same `ZIRO_EVAL_TURN_TIMEOUT`
  bound, now per turn).
- Turn-count mismatch between golden and recovered trace: scorer `error`, never a
  silent realignment or truncation.
- A HITL gate that does not fire on a turn that scripted one: that turn's
  `hitl_ok` is false, which fails the conversation (unchanged Layer 1 semantics,
  now per turn).

## Testing

`score_case` is unchanged and already covered. The one genuinely new piece of
logic is `recover_turns`: one self-check that seeds a two-turn message list
(Human, AI+toolcall, Tool, AI, Human, AI) into a fixture and asserts it splits
into two `Trajectory` objects with the right `final_reply` and `tool_names` per
turn, plus the boundary case of a trailing HumanMessage with no reply yet
(incomplete final turn). No framework; one `test_*` or `__main__` self-check,
matching the existing eval-test style.

## Reuse and scope

**Reuses:** the whole single-turn harness. Driver launch, `--mode ask` gating,
the cascade, the judge backends, the manifest-then-recover-then-score shape, and
the env knobs are all unchanged; only the loop boundary moves.

**New:** `turns` golden field, the driver submit-loop, `recover_turns`, and the
scorer's per-turn branch.

**Skipped (YAGNI):** cross-turn semantic judging (judging a whole conversation as
one unit) is not planned; per-turn scoring with an all-turns-pass rollup is
enough and keeps judge spend proportional. No conversation-level GEval, no new
judge backend, no context-window assertions.

## Open questions

- **Default scoring granularity.** Per-turn (proposed) versus final-turn-only.
  Per-turn is stricter and localizes the failure; confirm no golden actually
  wants only the end state judged.
- **Clarifying questions.** If the agent legitimately asks the user a question
  mid-conversation, that inserts an extra AIMessage before the next HumanMessage,
  which is fine, but a golden that did not expect it will hit a turn-count check.
  Decide whether scripted turns tolerate an interposed agent question or treat it
  as a turn.
- **Which goldens go multi-turn first.** Start with one curated write-then-read
  conversation that crosses a HITL approval (turn 1 approves the write, turn 2
  reads it back), since that is the exact flow the DeepEval path cannot validate.

## Future work

- Promote the curated write-then-read HITL conversation into a regression
  fixture once it is green.
- A `tui-multi` slice or flag on `eval-smoke.ps1 tui` if multi-turn goldens want
  a separate, slower tier from the single-turn sweep.
