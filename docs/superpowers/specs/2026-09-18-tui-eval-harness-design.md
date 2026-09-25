# TUI-Driven Eval Harness (Deterministic + Judge Cascade)

Date: 2026-09-18
Status: Design, pending implementation plan
Branch context: fix/ext-projects__rerank

## Problem

The current eval harness (`tests/evals/`) runs real ziro turns through
`TurnRunner` with a DeepEval `CallbackHandler`, then judges the whole trace
plus every span with an LLM. Two gaps:

1. **Wrong path.** It uses the headless `interactive=False` path (the `ziro -p`
   path), whose HITL `ask` gate auto-denies (fail-closed). That is not the path
   a TUI user takes, so the harness never exercises real permission gating,
   approvals, or the interactive flow.
2. **Cost.** LLM-as-judge over the full trace and each span is expensive. Most
   of what we want to assert ("did it call the right tools, in a sane number of
   steps, without a forbidden tool") is deterministic and needs no judge at all.

We want the real user path AND a cheap scoring model that only spends judge
tokens where deterministic checks cannot decide.

## Background (verified this session)

- **Thread id pins at launch.** The TUI accepts `--thread <id>`
  (`app/main.py:57,593,617` builds `TurnRunner(thread_id=...)`). A fresh UUID
  pins a new thread; resuming an unknown/empty thread is a no-op, so there is no
  replay pollution.
- **Trace is already persisted, cross-process.** The checkpointer is a durable
  on-disk SQLite file at `<workspace_data_dir>/checkpoints.db`
  (`ziro/memory/checkpointer.py`; `AsyncSqliteSaver.from_conn_string`). A
  separate eval process can reopen it by `thread_id` and read the full message
  list: tool calls with args, `ToolMessage` outputs, the final reply. No screen
  scraping.
- **shell-use** drives the real TUI in a headless PTY: launch, `submit` keys,
  `wait text`, `expect snapshot`, close. This is Layer 1's engine.
- **Existing pieces to reuse:** the goldens in `.dataset.json`, the env-swappable
  judge (`metrics.py`: claude session or OpenRouter flash), the offline scoring
  pattern (`rescore.py`), and the cost env knobs (`ZIRO_EVAL_MODEL`,
  `ZIRO_RECURSION_LIMIT`, timeouts).

## Design

Two independent layers plus a scoring cascade.

### Layer 1: PTY driver

`tests/evals/tui_driver.py`. For each golden:

1. Mint a fresh `tid = uuid4().hex`.
2. Launch the real TUI under shell-use: `shell-use run ziro --thread <tid>`
   with eval env (cheap model preset, recursion cap, eval user/agent).
3. `submit` the golden's prompt as the user would type it.
4. If the golden scripts HITL, `wait text` for the modal prompt, then drive
   `approve`/`deny` per the script. This is the real permission gate the `-p`
   path never hits.
5. `wait` for the turn-complete marker; optional `expect snapshot <name>` on a
   render the golden names.
6. Close the session.

Output: a run manifest, one row per golden:
`{golden_id, thread_id, hitl_seen, hitl_ok, snapshot_ok, status}` where status is
`ok` / `error` (wedged or crashed turn).

**Layer 1 owns permission-ask assertions.** The driver literally sees the modal,
so "the gate fired when expected" is asserted here, not reconstructed from the
trace. This keeps Layer 2 independent of how the checkpoint encodes an interrupt.

### Layer 2: trace scorer

`tests/evals/trace_score.py`. Reads the manifest. For each `thread_id`:

1. Reopen `checkpoints.db` via `get_checkpointer()`, load the thread's messages.
2. Normalize a trajectory: ordered tool calls (name + args), tool outputs, final
   reply text.
3. Run the cascade (below).

Output: per-case `{golden_id, verdict, score, reason, judged: bool}` and an
aggregate pass count. Missing `thread_id` in the db is `error`, never a silent
pass.

### Cascade (the middle ground)

Deterministic floor runs first, for free, on the normalized trajectory:

- **Tool correctness:** called tool set/order vs the golden's `expected_tools`.
- **Step budget:** tool-step count vs a cap.
- **Forbidden tool:** none of a deny-list appears.
- **Reply sanity:** non-empty, and not a spurious refusal to an answerable
  golden.

Rules:

- A deterministic **FAIL is terminal.** A case already known bad on tools, steps,
  or a forbidden tool spends no judge tokens.
- **Judge fires only on the residual:** structure passes but reply correctness
  cannot be settled deterministically (the golden has an `expected_output` whose
  match needs semantic judgment). Then, and only then, one judge call on the
  compact trajectory, reusing the existing judge and a GEval-style correctness
  criterion. At most one judge call per case, never per span.
- A golden that is fully deterministic-decidable (for example a pure
  tool-routing case with no `expected_output`) never touches the judge.

### Golden schema additions

Extend `.dataset.json` cases with optional fields (all backward compatible):

- `hitl`: ordered script, for example
  `[{"expect": "ask", "action": "approve"}]`. Absent means no interactive gate.
- `snapshot`: a name to assert a TUI render against
  (`__snapshots__/<name>.snap`).
- `forbidden_tools`: optional deny-list for the forbidden-tool check.

`expected_tools` and `expected_output` already exist and keep their meaning.

## Data flow

```
goldens (.dataset.json)
      |
      v
Layer 1 driver  --shell-use-->  real TUI (--thread tid, real gating)
      |                              |
      | manifest {golden_id, tid,    +--> checkpoints.db (durable trace)
      |   hitl_ok, snapshot_ok}           |
      v                                   v
Layer 2 scorer  <---- reopen by tid ------+
      |
      | cascade: deterministic floor -> judge on residual only
      v
report (per-case verdict + score + reason, aggregate)
```

## Error handling

- Wedged/hung turn: driver timeout marks the case `error` (mirrors the existing
  `ZIRO_EVAL_TURN_TIMEOUT` behavior), does not freeze the run.
- `thread_id` absent from `checkpoints.db`: scorer marks `error`, never a silent
  pass.
- Judge exception: surfaced on the case, not swallowed.
- Snapshot mismatch: a Layer 1 failure on that case, distinct from a trace-score
  failure.

## Testing

The harness is itself the test tool, so the only new logic that needs its own
check is the cascade decision function. One small self-check: a fixture
trajectory in, assert the verdict and that a deterministic FAIL short-circuits
before any judge call (a fake judge that raises if called proves the
short-circuit). No framework, one `test_*` or `__main__` self-check.

## Reuse and scope

**Reuses:** checkpointer, existing judge modules (`metrics.py` backends), the
goldens, the eval env knobs.

**New:** `tui_driver.py`, `trace_score.py`, the cascade function, the golden
schema fields, a thin runner (extend `eval-smoke.ps1` with a TUI tier or a new
script).

**Skipped (YAGNI):** DeepEval span trace in this path, screen-scraping, any new
judge backend, any new config subsystem. If per-span timing or token accounting
is ever needed, the existing DeepEval `-p` harness still covers that as a
separate suite; this harness answers "real user path, right approach, cheap."

## Open questions

- **Turn-complete marker.** Layer 1 needs a reliable "turn finished" signal from
  the TUI to `wait` on (a prompt-ready render, a status line, or a known idle).
  Confirm the most stable one during implementation; fall back to `wait idle`
  plus a text anchor if no single marker is clean on Windows ConPTY.
- **Snapshot platform.** UI snapshots are Linux-only per project invariants;
  snapshot assertions in Layer 1 run on Linux/WSL, or are opt-in per golden and
  skipped elsewhere.
- **Which goldens get `hitl` scripts.** Start with a small curated set that
  actually triggers a permission gate; the rest run non-interactive and exercise
  only tools/reply.

## Future work

- A TUI tier in the cost-tiered runner alongside tier0..tier2.
- Reuse Layer 1 runs (checkpoints + snapshots) as fixtures for regression replay.
