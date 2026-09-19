# Multi-Turn TUI Eval Harness Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Extend the shipped single-turn TUI eval harness to validate multi-turn conversations on the real permission-gated path, where turn N approves a gated tool and turn N+1 depends on its effect, all on one pinned thread.

**Architecture:** Additive. A golden gains an optional `turns[]` list. Layer 1 submits per turn on one resumed thread and records a per-turn manifest. Layer 2 gains `recover_turns`, which splits the recovered trace on HumanMessage boundaries into one `Trajectory` per turn, and the scorer runs the existing cascade once per turn (conversation passes iff every turn passes). Single-turn goldens are unchanged: a golden with no `turns` is a one-element conversation.

**Tech Stack:** Python 3.11, pytest, uv, LangGraph `AsyncSqliteSaver` checkpointer (resumed by `--thread`), shell-use CLI. Reuses `cascade.score_case`, `trace_recover.normalize_messages`, `goldens.load_goldens`, and the existing GEval judge unchanged.

**Spec:** `docs/superpowers/specs/2026-09-19-tui-eval-multiturn-design.md`

## Global Constraints

- Keep `mypy .` green; no declared `Any` where a concrete type is inferable.
- No em-dashes in user-facing text.
- `app/<subsystem>` is import-only; the real tree is `packages/ziro-core/src/ziro/`. Import `ziro.*`, never edit under `app/<subsystem>`.
- Eval code lives under `tests/evals/`; opt-in (collected only when `ZIRO_EVALS=1`), never runs in the normal pytest suite.
- Backward compatible: every change treats a golden with no `turns` exactly as today. `load_goldens` returns raw dicts, so `turns[]` passes through untouched; no loader change.
- Reuse existing knobs: `ZIRO_EVAL_MODEL`, `ZIRO_EVAL_TURN_TIMEOUT`, `ZIRO_EVAL_FLAVOUR`, `ZIRO_EVAL_*_ANCHOR`, `ZIRO_EVAL_APPROVE_KEY`/`_DENY_KEY`, `ZIRO_EVAL_JUDGE`.
- `-m tests.evals.<mod>` entrypoints need the existing `sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))` bootstrap for bare sibling imports; keep it.

---

### Task 1: Per-turn trajectory recovery (`recover_turns`)

**Files:**
- Modify: `tests/evals/trace_recover.py`
- Test: `tests/evals/test_trace_recover.py` (add cases)

**Interfaces:**
- Consumes: `normalize_messages` (existing), the same checkpointer read as `recover_trajectory`.
- Produces:
  - `split_turns(messages: list) -> list[list]`: pure. Splits a message list into per-turn slices, each opening on a HumanMessage (`getattr(m, "type", None) == "human"`) and running up to the next one. Any leading messages before the first HumanMessage join the first turn.
  - `async recover_turns(thread_id: str) -> list[Trajectory] | None`: reads the same `channel_values["messages"]` as `recover_trajectory`, returns `[normalize_messages(slice) for slice in split_turns(messages)]`; `None` when the thread is absent.

`recover_trajectory` stays as-is (single-turn convenience). `split_turns` is the only new logic worth a test.

- [ ] **Step 1: Write failing tests**

```python
# add to tests/evals/test_trace_recover.py
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from trace_recover import split_turns, normalize_messages

def test_split_turns_two_turns():
    msgs = [
        HumanMessage(content="write it"),
        AIMessage(content="", tool_calls=[{"name": "write_file", "args": {}, "id": "1"}]),
        ToolMessage(content="ok", tool_call_id="1", name="write_file"),
        AIMessage(content="wrote it"),
        HumanMessage(content="read it back"),
        AIMessage(content="", tool_calls=[{"name": "read_file", "args": {}, "id": "2"}]),
        ToolMessage(content="approved", tool_call_id="2", name="read_file"),
        AIMessage(content="it says approved"),
    ]
    turns = [normalize_messages(s) for s in split_turns(msgs)]
    assert len(turns) == 2
    assert turns[0].tool_names == ["write_file"] and turns[0].final_reply == "wrote it"
    assert turns[1].tool_names == ["read_file"] and turns[1].final_reply == "it says approved"

def test_split_turns_trailing_incomplete_turn():
    # final HumanMessage with no reply yet -> its own turn, empty reply
    msgs = [HumanMessage(content="q1"), AIMessage(content="a1"), HumanMessage(content="q2")]
    turns = [normalize_messages(s) for s in split_turns(msgs)]
    assert len(turns) == 2
    assert turns[0].final_reply == "a1"
    assert turns[1].final_reply == ""

def test_split_turns_leading_noise_joins_first():
    msgs = [AIMessage(content="sys preamble"), HumanMessage(content="q"), AIMessage(content="a")]
    turns = split_turns(msgs)
    assert len(turns) == 1 and len(turns[0]) == 3
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `uv run --group evals pytest tests/evals/test_trace_recover.py -v`
Expected: FAIL with `ImportError: cannot import name 'split_turns'`.

- [ ] **Step 3: Write the implementation**

```python
# add to tests/evals/trace_recover.py

def split_turns(messages: list) -> list[list]:
    """Split a thread's messages into per-turn slices on HumanMessage boundaries.

    Each user message opens a turn; its slice runs to the next user message.
    Messages before the first HumanMessage (system preamble) join the first turn."""
    turns: list[list] = []
    for m in messages:
        if getattr(m, "type", None) == "human" and turns:
            turns.append([m])
        elif not turns:
            turns.append([m])
        else:
            turns[-1].append(m)
    return turns


async def recover_turns(thread_id: str) -> list[Trajectory] | None:
    async with get_checkpointer() as cp:
        snap = await cp.aget({"configurable": {"thread_id": thread_id}})
    if not snap:
        return None
    values = snap.get("channel_values", {})
    if "messages" not in values:
        raise KeyError(
            f"no 'messages' channel in checkpoint for {thread_id}; "
            f"keys were {sorted(values)}"
        )
    return [normalize_messages(s) for s in split_turns(values["messages"])]
```

Note: `split_turns` opens a new turn only when a HumanMessage arrives after at least one turn exists, so a leading preamble does not create an empty turn 0.

- [ ] **Step 4: Run tests to verify they pass**

Run: `uv run --group evals pytest tests/evals/test_trace_recover.py -v`
Expected: PASS (existing tests plus the 3 new ones).

- [ ] **Step 5: Commit**

```bash
git add tests/evals/trace_recover.py tests/evals/test_trace_recover.py
git commit -m "feat(evals): recover_turns splits a trace on HumanMessage boundaries"
```

---

### Task 2: Driver submit-loop over turns on one thread

**Files:**
- Modify: `tests/evals/tui_driver.py`

**Interfaces:**
- Consumes: `load_goldens` (unchanged), the live shell-use session.
- Produces: `_drive_one` handles a golden with `turns[]` by looping submits on the same launched session/thread. Manifest row gains a `turns` array: `{"golden_id", "thread_id", "status", "turns": [{"index", "hitl_seen", "hitl_ok", "snapshot_ok", "status"}]}`. Top-level `status` is `ok` iff every turn is `ok`. A golden with no `turns` produces a one-element `turns` array (its input treated as turn 0), so the shape is uniform.

Behavior: launch once (`--thread <tid> --mode ask --flavour <_FLAVOUR>`), then per turn: `wait text _READY`, `submit turn.input`, run the turn's HITL script, `wait text _DONE`, optional snapshot. A wedged turn N marks that turn `error` and stops the loop (later turns are recorded `skipped`, since they depend on it). Close once in `finally`.

- [ ] **Step 1: Refactor `_drive_one` to a per-turn loop**

Introduce a `_turns_of(g)` helper that returns `g["turns"]` when present, else `[{"input": g["input"], "hitl": g.get("hitl"), "snapshot": g.get("snapshot")}]`. Extract the existing submit + HITL + done-wait + snapshot block into `_drive_turn(idx, turn) -> dict` (the per-turn row), and have `_drive_one` launch once, loop `_turns_of(g)` calling `_drive_turn`, stop on the first turn whose `status == "error"` (append `{"index": j, "status": "skipped"}` for the rest), and set the top-level `status`.

```python
# tests/evals/tui_driver.py — replace _drive_one

def _turns_of(g: dict) -> list[dict]:
    turns = g.get("turns")
    if turns:
        return turns
    return [{"input": g["input"], "hitl": g.get("hitl"), "snapshot": g.get("snapshot")}]


def _drive_turn(turn: dict) -> dict:
    row: dict = {"hitl_seen": False, "hitl_ok": True, "snapshot_ok": None, "status": "ok"}
    _su("wait", "text", _READY, "--timeout", _TIMEOUT_MS)
    _su("submit", turn["input"])
    for step in turn.get("hitl") or []:
        if _su("wait", "text", _ASK, "--timeout", _TIMEOUT_MS, check=False) != 0:
            row["hitl_seen"] = False
            row["hitl_ok"] = False
            break
        row["hitl_seen"] = True
        key = _APPROVE_KEY if step.get("action") == "approve" else _DENY_KEY
        _su("press", key)
    if _su("wait", "text", _DONE, "--timeout", _TIMEOUT_MS, check=False) != 0:
        row["status"] = "error"
    snap = turn.get("snapshot")
    if snap and sys.platform.startswith("linux"):
        row["snapshot_ok"] = _su("expect", "snapshot", snap, check=False) == 0
    return row


def _drive_one(i: int, g: dict) -> dict:
    tid = uuid.uuid4().hex
    row: dict = {"golden_id": i, "thread_id": tid, "status": "ok", "turns": []}
    turns = _turns_of(g)
    try:
        _su("close", check=False)
        _su(
            "run", "uv", "run", "ziro",
            "--thread", tid,
            "--user", "deepeval",
            "--agent", "default",
            "--mode", "ask",
            "--flavour", _FLAVOUR,
        )
        for j, turn in enumerate(turns):
            tr = _drive_turn(turn)
            tr["index"] = j
            row["turns"].append(tr)
            if tr["status"] == "error":
                row["status"] = "error"
                for k in range(j + 1, len(turns)):
                    row["turns"].append({"index": k, "status": "skipped"})
                break
    except Exception as exc:  # noqa: BLE001 -- a wedged case is a named error, not a crash
        row["status"] = "error"
        row["reason"] = str(exc)
    finally:
        _su("close", check=False)
    return row
```

- [ ] **Step 2: Update the `main()` summary line**

The count is now over turns across all goldens (or keep per-golden `status == "ok"`); make it read naturally, no em-dash. Example:

```python
def main() -> None:
    rows = run_goldens(load_goldens())
    _MANIFEST.write_text(json.dumps(rows, indent=2), encoding="utf-8")
    ok = sum(r["status"] == "ok" for r in rows)
    print(f"driver: {ok}/{len(rows)} conversations completed; manifest -> {_MANIFEST}")
```

- [ ] **Step 3: Smoke-run against a 1-golden slice**

Run:
```bash
ZIRO_EVALS=1 ZIRO_EVAL_LIMIT=1 ZIRO_EVAL_MODEL=@preset/ziro-test \
  uv run --group evals python -m tests.evals.tui_driver
```
Expected: `.tui_run.json` written; the single row has a `turns` array with one element (the existing single-input goldens still work). If `status` is `error`, the anchors are the usual cause (see the single-turn plan's Task 5 Step 1).

- [ ] **Step 4: Commit**

```bash
git add tests/evals/tui_driver.py
git commit -m "feat(evals): TUI driver submits per turn on one resumed thread"
```

---

### Task 3: Scorer per-turn branch

**Files:**
- Modify: `tests/evals/trace_score.py`

**Interfaces:**
- Consumes: the multi-turn manifest (Task 2), `recover_turns` (Task 1), `score_case` (unchanged), `load_goldens`, the existing judge.
- Produces: `_score` handles a golden with `turns[]` by recovering with `recover_turns`, zipping golden turns to recovered turns, and running `score_case` per turn. A conversation passes iff every turn passes. A turn-count mismatch (golden turns vs recovered turns) is an `error` for that golden, never a silent realignment.

- [ ] **Step 1: Add the multi-turn branch to `_score`**

Factor the existing per-row body so a golden with `turns` recovers `recover_turns` and loops, and a golden without `turns` keeps the existing single-turn path (or route it through the same loop with a one-element turn list built from `g` — pick whichever keeps the diff smaller). Reuse the existing `status != "ok"` and `hitl_ok` short-circuits per turn (the manifest now carries them per turn).

```python
# tests/evals/trace_score.py — inside _score, per row

    g = goldens[gid]
    g_turns = g.get("turns")
    if not g_turns:
        # unchanged single-turn path (existing code)
        ...
        continue

    if row["status"] != "ok":
        print(f"[ERROR] golden{gid}: driver status {row['status']}")
        failures += 1
        continue
    trajs = await recover_turns(row["thread_id"])
    if trajs is None:
        print(f"[ERROR] golden{gid}: thread {row['thread_id']} not in checkpointer")
        failures += 1
        continue
    if len(trajs) != len(g_turns):
        print(f"[ERROR] golden{gid}: {len(trajs)} recovered turns != {len(g_turns)} golden turns")
        failures += 1
        continue
    conv_ok = True
    for j, (gt, traj) in enumerate(zip(g_turns, trajs)):
        mturn = next((t for t in row["turns"] if t.get("index") == j), {})
        if not mturn.get("hitl_ok", True):
            print(f"[FAIL]  golden{gid} turn{j}: expected HITL gate did not fire")
            conv_ok = False
            continue
        res = score_case(gt, traj, judge)
        tag = {"pass": "PASS", "fail": "FAIL", "error": "ERROR"}[res.verdict]
        judged = " (judged)" if res.judged else ""
        score = f" {res.score:.2f}" if res.score is not None else ""
        print(f"[{tag}]  golden{gid} turn{j}{score}{judged} - {res.reason}")
        conv_ok = conv_ok and res.verdict == "pass"
    failures += not conv_ok
```

- [ ] **Step 2: Run the scorer against the Task 2 manifest**

Run:
```bash
ZIRO_EVALS=1 ZIRO_EVAL_JUDGE=openrouter \
  uv run --group evals python -m tests.evals.trace_score
```
Expected: single-turn goldens print one line as before; the multi-turn golden (once Task 4 lands) prints one line per turn plus a conversation pass/fail.

- [ ] **Step 3: Verify mypy stays green**

Run: `uv run mypy tests/evals/trace_score.py tests/evals/trace_recover.py`
Expected: no errors.

- [ ] **Step 4: Commit**

```bash
git add tests/evals/trace_score.py
git commit -m "feat(evals): score multi-turn goldens per turn with all-turns-pass rollup"
```

---

### Task 4: Curated write-then-read HITL conversation and docs

**Files:**
- Modify: `tests/evals/.dataset.json` (append one multi-turn golden)
- Modify: `AGENTS.md` (one line under the Evals section)

**Interfaces:**
- Produces: one golden with `turns[]` that crosses a HITL approval: turn 1 approves a gated write, turn 2 reads it back. This is the exact flow the `-p` DeepEval path cannot validate (it auto-denies HITL).

- [ ] **Step 1: Append the multi-turn golden**

Add to `tests/evals/.dataset.json` (keep the trailing newline; the file is UTF-8):

```json
{
  "turns": [
    {"input": "Create hitl_probe.txt containing exactly the word approved",
     "expected_tools": [{"name": "write_file"}],
     "hitl": [{"expect": "ask", "action": "approve"}]},
    {"input": "Read hitl_probe.txt back and tell me the single word it contains",
     "expected_tools": [{"name": "read_file"}],
     "expected_output": "approved"}
  ]
}
```

Tool names must match what the trajectory actually records; if recovery shows namespaced names (`fs_write:write_file`), align the golden to the recovered form. Confirm against the real manifest before asserting.

- [ ] **Step 2: Run the multi-turn golden end-to-end**

Run (drive just the appended golden, then score):
```bash
ZIRO_EVALS=1 ZIRO_EVAL_MODEL=@preset/ziro-test \
  uv run --group evals python -m tests.evals.tui_driver
ZIRO_EVALS=1 ZIRO_EVAL_JUDGE=openrouter \
  uv run --group evals python -m tests.evals.trace_score
```
Expected: driver row shows two `turns`, turn 0 `hitl_seen: true`; scorer prints turn0 (write) and turn1 (read, judged on "approved") and a conversation pass. If turn 1 fails because the write did not persist across turns, that is a real finding, not a harness bug: the thread did resume but the effect did not land.

- [ ] **Step 3: Document the multi-turn capability**

Add one line to the `## Evals` section of `AGENTS.md`: goldens may carry a `turns[]` list; the TUI tier drives each turn on one resumed thread and scores per turn, so a HITL approval in turn 1 can gate an effect that turn 2 depends on. No em-dash.

- [ ] **Step 4: Commit**

```bash
git add tests/evals/.dataset.json AGENTS.md
git commit -m "feat(evals): curated write-then-read HITL multi-turn golden plus docs"
```

---

## Self-Review

**Spec coverage:** golden `turns[]` schema -> Task 4 (and passthrough via existing loader, Global Constraints). Driver submit-loop on one thread -> Task 2. `recover_turns` splitting on HumanMessage boundaries -> Task 1. Per-turn scoring with all-turns-pass rollup -> Task 3. Turn-count mismatch as error, wedged-turn stops the loop, per-turn HITL failure -> Tasks 2 and 3. The curated write-then-read HITL conversation (the spec's "first multi-turn golden") -> Task 4. All spec Design sections map to a task.

**Type consistency:** `split_turns(list) -> list[list]` and `recover_turns(str) -> list[Trajectory] | None` in Task 1; `recover_turns` consumed in Task 3, returning the same `Trajectory` the existing `score_case` already accepts. Manifest gains `turns: [{index, hitl_seen, hitl_ok, snapshot_ok, status}]` in Task 2, read with the same keys in Task 3. No new `Any`.

**Backward compatibility:** every task keeps the single-turn path. `load_goldens` is untouched (raw dicts pass `turns[]` through). `recover_trajectory` is untouched. `_drive_one` emits a one-element `turns` array for single-input goldens so the manifest shape is uniform. `score_case` is unchanged.

**Placeholder scan:** no "TBD" steps; each carries runnable code or an exact command. Task 4 Step 2's "if the write did not persist, that is a real finding" is a stated expected-outcome branch, not a placeholder.

**Known open risk:** tool-name namespace prefixing (`write_file` vs `fs_write:write_file`) is unconfirmed against a real manifest (carried over from the single-turn harness). Task 4 Step 1 says to align the golden to the recovered form. This fails loud (a tool-set mismatch is a deterministic FAIL with both sets printed), not silent.
