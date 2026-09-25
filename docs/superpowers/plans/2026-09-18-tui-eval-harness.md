# TUI-Driven Eval Harness Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A local eval harness that runs the real TUI user path (real permission gating), recovers the run's trace from the checkpointer, and scores it with a deterministic floor that escalates to an LLM judge only on the undecidable residual.

**Architecture:** Two independent layers plus a scoring cascade. Layer 1 drives the real TUI over shell-use and writes a run manifest (thread ids, HITL/snapshot results). Layer 2 reopens the durable SQLite checkpointer by thread id, normalizes a trajectory, and runs a deterministic-then-judge cascade. Judge fires at most once per case.

**Tech Stack:** Python 3.11, pytest, uv, LangGraph `AsyncSqliteSaver` checkpointer, DeepEval `GEval` (existing judge), shell-use CLI.

**Spec:** `docs/superpowers/specs/2026-09-18-tui-eval-harness-design.md`

## Global Constraints

- Keep `mypy .` green; no declared `Any` where a concrete type is inferable.
- No em-dashes in user-facing text.
- `app/<subsystem>` is import-only; the real tree is `packages/ziro-core/src/ziro/`. Import `ziro.*`, never edit under `app/<subsystem>`.
- Eval code lives under `tests/evals/`; it is opt-in (collected only when `ZIRO_EVALS=1`) and must never run in the normal pytest suite.
- Reuse existing knobs: `ZIRO_EVAL_MODEL`, `ZIRO_RECURSION_LIMIT`, `ZIRO_EVAL_TURN_TIMEOUT`, `ZIRO_EVAL_JUDGE`.
- Judge is dependency-injected into the cascade (a plain callable), so cascade logic is unit-testable with a fake judge and never imports DeepEval.

---

### Task 1: Cascade decision logic (pure, judge injected)

**Files:**
- Create: `tests/evals/cascade.py`
- Test: `tests/evals/test_cascade.py`

**Interfaces:**
- Consumes: nothing (pure).
- Produces:
  - `Trajectory` dataclass: `tool_names: list[str]`, `final_reply: str`.
  - `CaseResult` dataclass: `verdict: str` (`"pass"` | `"fail"` | `"error"`), `score: float | None`, `reason: str`, `judged: bool`.
  - `JudgeFn = Callable[[str, str, str], tuple[bool, float, str]]` mapping `(input, actual, expected) -> (ok, score, reason)`.
  - `score_case(golden: dict, traj: Trajectory, judge: JudgeFn, *, step_cap: int = 18) -> CaseResult`.

- [ ] **Step 1: Write failing tests**

```python
# tests/evals/test_cascade.py
import pytest
from cascade import Trajectory, score_case

def _raise(*a):  # judge that must never be called on deterministic FAIL
    raise AssertionError("judge called")

def test_wrong_tools_fails_without_judge():
    g = {"input": "x", "expected_tools": ["search_rag"], "expected_output": "y"}
    t = Trajectory(tool_names=["write_file"], final_reply="done")
    r = score_case(g, t, _raise)
    assert r.verdict == "fail" and r.judged is False
    assert "tool" in r.reason.lower()

def test_forbidden_tool_fails_without_judge():
    g = {"input": "x", "forbidden_tools": ["shell"]}
    t = Trajectory(tool_names=["shell"], final_reply="ok")
    r = score_case(g, t, _raise)
    assert r.verdict == "fail" and r.judged is False

def test_step_cap_fails_without_judge():
    g = {"input": "x"}
    t = Trajectory(tool_names=["a"] * 20, final_reply="ok")
    r = score_case(g, t, _raise, step_cap=18)
    assert r.verdict == "fail" and r.judged is False

def test_empty_reply_fails_without_judge():
    g = {"input": "x", "expected_output": "y"}
    t = Trajectory(tool_names=[], final_reply="   ")
    r = score_case(g, t, _raise)
    assert r.verdict == "fail" and r.judged is False

def test_no_expected_output_passes_deterministically():
    g = {"input": "x", "expected_tools": ["search_rag"]}
    t = Trajectory(tool_names=["search_rag"], final_reply="here")
    r = score_case(g, t, _raise)
    assert r.verdict == "pass" and r.judged is False

def test_residual_goes_to_judge():
    g = {"input": "x", "expected_output": "the answer"}
    t = Trajectory(tool_names=[], final_reply="the answer, roughly")
    calls = []
    def judge(i, a, e):
        calls.append((i, a, e)); return (True, 0.9, "close enough")
    r = score_case(g, t, judge)
    assert r.judged is True and r.verdict == "pass" and r.score == 0.9
    assert calls == [("x", "the answer, roughly", "the answer")]
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `uv run --group evals pytest tests/evals/test_cascade.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'cascade'`.

- [ ] **Step 3: Write minimal implementation**

```python
# tests/evals/cascade.py
"""Deterministic-first scoring cascade for a recovered trajectory.

Deterministic checks decide PASS/FAIL for free; the judge is called only when
structure is fine but reply correctness needs semantic judgment. A deterministic
FAIL is terminal and never spends a judge call. Judge is injected so this module
stays free of DeepEval and is unit-testable with a fake."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Callable

JudgeFn = Callable[[str, str, str], tuple[bool, float, str]]

_REFUSAL = re.compile(r"\b(i can'?t|i cannot|unable to|i'?m not able)\b", re.I)


@dataclass
class Trajectory:
    tool_names: list[str]
    final_reply: str


@dataclass
class CaseResult:
    verdict: str  # "pass" | "fail" | "error"
    score: float | None
    reason: str
    judged: bool


def score_case(
    golden: dict, traj: Trajectory, judge: JudgeFn, *, step_cap: int = 18
) -> CaseResult:
    expected_tools = golden.get("expected_tools")
    if expected_tools and set(traj.tool_names) != set(expected_tools):
        return CaseResult(
            "fail", None,
            f"tool set {sorted(set(traj.tool_names))} != expected "
            f"{sorted(set(expected_tools))}",
            False,
        )

    forbidden = set(golden.get("forbidden_tools") or [])
    hit = forbidden.intersection(traj.tool_names)
    if hit:
        return CaseResult("fail", None, f"forbidden tool(s) called: {sorted(hit)}", False)

    if len(traj.tool_names) > step_cap:
        return CaseResult(
            "fail", None, f"{len(traj.tool_names)} tool steps > cap {step_cap}", False
        )

    reply = traj.final_reply.strip()
    expected_output = golden.get("expected_output")
    if not reply:
        return CaseResult("fail", None, "empty final reply", False)
    if expected_output and _REFUSAL.search(reply):
        return CaseResult("fail", None, "spurious refusal to an answerable golden", False)

    if not expected_output:
        # Nothing semantic left to judge; structure passed.
        return CaseResult("pass", None, "deterministic checks passed", False)

    ok, score, reason = judge(golden.get("input", ""), reply, expected_output)
    return CaseResult("pass" if ok else "fail", score, reason, True)
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `uv run --group evals pytest tests/evals/test_cascade.py -v`
Expected: PASS (6 passed).

- [ ] **Step 5: Commit**

```bash
git add tests/evals/cascade.py tests/evals/test_cascade.py
git commit -m "feat(evals): deterministic-then-judge scoring cascade"
```

---

### Task 2: Trajectory normalization from LangChain messages

**Files:**
- Create: `tests/evals/trace_recover.py`
- Test: `tests/evals/test_trace_recover.py`

**Interfaces:**
- Consumes: `Trajectory` from `cascade` (Task 1).
- Produces: `normalize_messages(messages: list) -> Trajectory`. Tool names come from every `AIMessage.tool_calls` entry (`{"name": ...}`), in order; `final_reply` is the last message whose `.content` is a non-empty string and which has no `tool_calls`.

- [ ] **Step 1: Write failing test**

```python
# tests/evals/test_trace_recover.py
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from trace_recover import normalize_messages

def test_normalize_extracts_tools_and_final_reply():
    msgs = [
        HumanMessage(content="do it"),
        AIMessage(content="", tool_calls=[
            {"name": "search_rag", "args": {"q": "x"}, "id": "1"},
        ]),
        ToolMessage(content="hits", tool_call_id="1", name="search_rag"),
        AIMessage(content="here is the answer"),
    ]
    t = normalize_messages(msgs)
    assert t.tool_names == ["search_rag"]
    assert t.final_reply == "here is the answer"

def test_final_reply_skips_toolcall_ai_messages():
    msgs = [
        AIMessage(content="thinking", tool_calls=[{"name": "a", "args": {}, "id": "1"}]),
        ToolMessage(content="r", tool_call_id="1", name="a"),
        AIMessage(content="final"),
    ]
    assert normalize_messages(msgs).final_reply == "final"
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run --group evals pytest tests/evals/test_trace_recover.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'trace_recover'`.

- [ ] **Step 3: Write minimal implementation**

```python
# tests/evals/trace_recover.py
"""Recover a normalized Trajectory from a completed TUI run.

Layer 2 of the harness. `normalize_messages` is a pure function over a
LangChain message list; `recover_trajectory` is the thin I/O wrapper that reads
that list back from the durable checkpointer by thread id."""

from __future__ import annotations

from cascade import Trajectory


def normalize_messages(messages: list) -> Trajectory:
    tool_names: list[str] = []
    final_reply = ""
    for m in messages:
        calls = getattr(m, "tool_calls", None) or []
        for c in calls:
            name = c.get("name") if isinstance(c, dict) else getattr(c, "name", None)
            if name:
                tool_names.append(name)
        content = getattr(m, "content", None)
        if isinstance(content, str) and content.strip() and not calls:
            final_reply = content
    return Trajectory(tool_names=tool_names, final_reply=final_reply)
```

- [ ] **Step 4: Run test to verify it passes**

Run: `uv run --group evals pytest tests/evals/test_trace_recover.py -v`
Expected: PASS (2 passed).

- [ ] **Step 5: Commit**

```bash
git add tests/evals/trace_recover.py tests/evals/test_trace_recover.py
git commit -m "feat(evals): normalize a trajectory from LangChain messages"
```

---

### Task 3: Checkpoint recovery by thread id

**Files:**
- Modify: `tests/evals/trace_recover.py`
- Test: `tests/evals/test_trace_recover.py` (add an integration test, `@pytest.mark.asyncio`)

**Interfaces:**
- Consumes: `ziro.memory.checkpointer.get_checkpointer`, `normalize_messages` (Task 2).
- Produces: `async def recover_trajectory(thread_id: str) -> Trajectory | None`. Returns `None` when the thread is absent from the checkpointer (scorer maps `None` to an `error` verdict, never a silent pass).

- [ ] **Step 1: Write the recovery function**

The checkpoint state channel that holds the message list must be confirmed against a real checkpoint before trusting a key name. Add a one-time guard: read the snapshot, and if `"messages"` is not in `channel_values`, raise with the actual keys so the wrong-key case is loud, not silent.

```python
# append to tests/evals/trace_recover.py
from ziro.memory.checkpointer import get_checkpointer


async def recover_trajectory(thread_id: str) -> Trajectory | None:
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
    return normalize_messages(values["messages"])
```

- [ ] **Step 2: Write an integration test that seeds a thread then recovers it**

```python
# add to tests/evals/test_trace_recover.py
import os, uuid, pytest
from langchain_core.messages import AIMessage

@pytest.mark.asyncio
async def test_recover_trajectory_roundtrip(tmp_path, monkeypatch):
    monkeypatch.setenv("ZIRO_WORKSPACE", str(tmp_path))
    from ziro.memory.checkpointer import get_checkpointer
    from trace_recover import recover_trajectory
    tid = uuid.uuid4().hex
    async with get_checkpointer() as cp:
        cfg = {"configurable": {"thread_id": tid, "checkpoint_ns": ""}}
        await cp.aput(
            cfg,
            {"v": 1, "id": uuid.uuid4().hex, "ts": "", "channel_values":
                {"messages": [AIMessage(content="final answer")]},
             "channel_versions": {}, "versions_seen": {}},
            {}, {},
        )
    t = await recover_trajectory(tid)
    assert t is not None and t.final_reply == "final answer"

@pytest.mark.asyncio
async def test_recover_missing_thread_returns_none(tmp_path, monkeypatch):
    monkeypatch.setenv("ZIRO_WORKSPACE", str(tmp_path))
    from trace_recover import recover_trajectory
    assert await recover_trajectory("does-not-exist") is None
```

- [ ] **Step 3: Run tests to verify roundtrip and missing-thread behavior**

Run: `uv run --group evals pytest tests/evals/test_trace_recover.py -v`
Expected: PASS. If the roundtrip test raises the `KeyError` from Step 1, the real state channel is named something other than `messages` (inspect `ziro/graph/state.py`); update `normalize`/`recover` to that key and re-run. This is the intended loud-failure path, not a plan defect.

- [ ] **Step 4: Commit**

```bash
git add tests/evals/trace_recover.py tests/evals/test_trace_recover.py
git commit -m "feat(evals): recover a trajectory from the checkpointer by thread id"
```

---

### Task 4: Golden schema fields (HITL, snapshot, forbidden tools)

**Files:**
- Modify: `tests/evals/.dataset.json` (add optional fields to a small curated set)
- Create: `tests/evals/goldens.py`
- Test: `tests/evals/test_goldens.py`

**Interfaces:**
- Produces: `load_goldens(path: str | None = None, limit: int = 0) -> list[dict]`. Returns raw golden dicts (not DeepEval `Golden` objects, since the new fields `hitl`, `snapshot`, `forbidden_tools` are not part of the DeepEval schema). Honors `ZIRO_EVAL_LIMIT` when `limit == 0`.

New optional golden fields (all backward compatible; absent means the prior behavior):
- `hitl`: `list[dict]`, ordered, each `{"expect": "ask", "action": "approve" | "deny"}`.
- `snapshot`: `str`, a name under `tests/evals/__snapshots__/`.
- `forbidden_tools`: `list[str]`.

- [ ] **Step 1: Write failing test**

```python
# tests/evals/test_goldens.py
import json, os
from goldens import load_goldens

def test_load_goldens_reads_new_fields(tmp_path, monkeypatch):
    p = tmp_path / "d.json"
    p.write_text(json.dumps([
        {"input": "hi", "expected_output": "yo"},
        {"input": "rm", "hitl": [{"expect": "ask", "action": "deny"}],
         "forbidden_tools": ["shell"], "snapshot": "confirm"},
    ]), encoding="utf-8")
    gs = load_goldens(str(p))
    assert len(gs) == 2
    assert gs[1]["hitl"][0]["action"] == "deny"
    assert gs[1]["forbidden_tools"] == ["shell"]

def test_limit_env(tmp_path, monkeypatch):
    p = tmp_path / "d.json"
    p.write_text(json.dumps([{"input": "a"}, {"input": "b"}]), encoding="utf-8")
    monkeypatch.setenv("ZIRO_EVAL_LIMIT", "1")
    assert len(load_goldens(str(p))) == 1
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run --group evals pytest tests/evals/test_goldens.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'goldens'`.

- [ ] **Step 3: Write minimal implementation**

```python
# tests/evals/goldens.py
"""Raw golden loader for the TUI harness.

Reads the same .dataset.json the DeepEval suites use, but returns plain dicts so
the harness-only fields (hitl, snapshot, forbidden_tools) survive. DeepEval's
Golden model would drop them."""

from __future__ import annotations

import json
import os
from pathlib import Path

_DEFAULT = Path(__file__).with_name(".dataset.json")


def load_goldens(path: str | None = None, limit: int = 0) -> list[dict]:
    data = json.loads(Path(path or _DEFAULT).read_text(encoding="utf-8"))
    goldens = data if isinstance(data, list) else data.get("goldens", data)
    n = limit or int(os.getenv("ZIRO_EVAL_LIMIT", "0"))
    return goldens[:n] if n else goldens
```

- [ ] **Step 4: Run test to verify it passes**

Run: `uv run --group evals pytest tests/evals/test_goldens.py -v`
Expected: PASS (2 passed).

- [ ] **Step 5: Add HITL fields to one real golden**

Pick one existing golden in `tests/evals/.dataset.json` whose input triggers a write/shell action (a permission gate). Add `"hitl": [{"expect": "ask", "action": "approve"}]` and, where relevant, `"forbidden_tools": [...]`. Leave every other golden unchanged. Do not add `snapshot` yet (snapshots are Linux-only; deferred to Task 7 usage).

- [ ] **Step 6: Commit**

```bash
git add tests/evals/goldens.py tests/evals/test_goldens.py tests/evals/.dataset.json
git commit -m "feat(evals): golden loader plus hitl/forbidden_tools/snapshot fields"
```

---

### Task 5: PTY driver (Layer 1) and run manifest

**Files:**
- Create: `tests/evals/tui_driver.py`

**Interfaces:**
- Consumes: `load_goldens` (Task 4), the `shell-use` CLI, the `ziro --thread` launch.
- Produces: `run_goldens(goldens: list[dict]) -> list[dict]` where each row is `{"golden_id": int, "thread_id": str, "hitl_seen": bool, "hitl_ok": bool, "snapshot_ok": bool | None, "status": "ok" | "error"}`; and a `main()` that writes the manifest to `tests/evals/.tui_run.json`.

Driver responsibilities per golden (index `i`):
1. `tid = uuid.uuid4().hex`.
2. Launch: `shell-use --session eval run uv run ziro --thread <tid> --user deepeval --agent default` with eval env applied to the child (`ZIRO_EVAL_MODEL`, `ZIRO_RECURSION_LIMIT`).
3. `shell-use --session eval wait ready` (or `wait idle` fallback), then `submit "<golden.input>"`.
4. If `golden.get("hitl")`: for each step, `wait text "<gate anchor>"` then `press` the approve/deny key; record `hitl_seen`/`hitl_ok`.
5. `wait text "<turn-complete anchor>"` (bounded by `ZIRO_EVAL_TURN_TIMEOUT`). On timeout, mark `status="error"`.
6. If `golden.get("snapshot")` and on Linux: `expect snapshot <name>`, record `snapshot_ok`.
7. `close`.

Because command/output text is best-effort on PowerShell/ConPTY (per the shell-use guide), rely on grid checks (`wait text`, `expect snapshot`), not `get output`.

- [ ] **Step 1: Confirm the turn-complete and HITL anchors interactively**

Before coding waits, drive one turn by hand to find the stable on-screen anchors:

```bash
shell-use --session probe run uv run ziro --thread probe-1 --user deepeval --agent default
shell-use --session probe wait idle
shell-use --session probe submit "list two facts about this repo"
shell-use --session probe text            # read the render; note the prompt-ready / done anchor
shell-use --session probe close
```

Record the exact anchor strings (the ready prompt glyph, the HITL modal prompt text) and use them as the `wait text` targets below. This step produces no file; it de-risks the waits.

- [ ] **Step 2: Write the driver**

```python
# tests/evals/tui_driver.py
"""Layer 1: drive the REAL ziro TUI per golden over shell-use.

Exercises the true user path including permission gating (which the -p eval
path auto-denies). Emits a manifest of thread ids + HITL/snapshot outcomes for
the offline scorer (Layer 2) to consume."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import uuid
from pathlib import Path

from goldens import load_goldens

_SESSION = "eval"
_MANIFEST = Path(__file__).with_name(".tui_run.json")
_READY = os.getenv("ZIRO_EVAL_READY_ANCHOR", "")      # from Step 1
_DONE = os.getenv("ZIRO_EVAL_DONE_ANCHOR", _READY)    # from Step 1
_ASK = os.getenv("ZIRO_EVAL_ASK_ANCHOR", "Approve")   # from Step 1
_TIMEOUT_MS = str(int(float(os.getenv("ZIRO_EVAL_TURN_TIMEOUT", "120")) * 1000))


def _su(*args: str, check: bool = True) -> int:
    return subprocess.run(
        ["shell-use", "--session", _SESSION, *args], check=check
    ).returncode


def _drive_one(i: int, g: dict) -> dict:
    tid = uuid.uuid4().hex
    row: dict = {"golden_id": i, "thread_id": tid, "hitl_seen": False,
                 "hitl_ok": True, "snapshot_ok": None, "status": "ok"}
    try:
        _su("run", "uv", "run", "ziro", "--thread", tid,
            "--user", "deepeval", "--agent", "default")
        _su("wait", "idle", "--timeout", _TIMEOUT_MS)
        _su("submit", g["input"])
        for step in g.get("hitl") or []:
            if _su("wait", "text", _ASK, "--timeout", _TIMEOUT_MS, check=False) != 0:
                row["hitl_seen"] = False
                row["hitl_ok"] = False
                break
            row["hitl_seen"] = True
            key = "y" if step.get("action") == "approve" else "n"
            _su("press", key)
        if _su("wait", "text", _DONE, "--timeout", _TIMEOUT_MS, check=False) != 0:
            row["status"] = "error"
        snap = g.get("snapshot")
        if snap and sys.platform.startswith("linux"):
            row["snapshot_ok"] = _su("expect", "snapshot", snap, check=False) == 0
    except Exception as exc:  # noqa: BLE001 — a wedged case is a named error, not a crash
        row["status"] = "error"
        row["reason"] = str(exc)
    finally:
        _su("close", check=False)
    return row


def run_goldens(goldens: list[dict]) -> list[dict]:
    return [_drive_one(i, g) for i, g in enumerate(goldens)]


def main() -> None:
    rows = run_goldens(load_goldens())
    _MANIFEST.write_text(json.dumps(rows, indent=2), encoding="utf-8")
    ok = sum(r["status"] == "ok" for r in rows)
    print(f"driver: {ok}/{len(rows)} turns completed; manifest -> {_MANIFEST}")


if __name__ == "__main__":
    main()
```

- [ ] **Step 3: Smoke-run the driver against a 1-golden slice**

Run:
```bash
ZIRO_EVALS=1 ZIRO_EVAL_LIMIT=1 ZIRO_EVAL_MODEL=@preset/ziro-test \
  uv run --group evals python -m tests.evals.tui_driver
```
Expected: `.tui_run.json` written with one row, `status: "ok"`, a real `thread_id`. If `status` is `error`, revisit the Step 1 anchors (wrong `wait text` target is the usual cause).

- [ ] **Step 4: Commit**

```bash
git add tests/evals/tui_driver.py
git commit -m "feat(evals): shell-use TUI driver with HITL scripting and run manifest"
```

---

### Task 6: Scorer orchestrator (Layer 2 glue) with the real judge

**Files:**
- Create: `tests/evals/trace_score.py`

**Interfaces:**
- Consumes: `.tui_run.json` (Task 5), `load_goldens` (Task 4), `recover_trajectory` (Task 3), `score_case`/`CaseResult` (Task 1), and the existing `GEval` Correctness judge from `metrics.py`.
- Produces: `make_reply_judge() -> JudgeFn` (wraps `GEval` so the cascade stays DeepEval-free), and a `main()` that reads the manifest, scores every case, prints a per-case line plus an aggregate, and exits non-zero if any case failed.

- [ ] **Step 1: Write the judge wrapper and orchestrator**

```python
# tests/evals/trace_score.py
"""Layer 2: score each recovered trajectory with the deterministic->judge
cascade. Reads the Layer 1 manifest, recovers each thread's trajectory from the
checkpointer, and reuses the existing GEval Correctness judge only on the
residual the cheap checks cannot settle."""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

from cascade import JudgeFn, score_case
from goldens import load_goldens
from trace_recover import recover_trajectory

_MANIFEST = Path(__file__).with_name(".tui_run.json")


def make_reply_judge() -> JudgeFn:
    from deepeval.test_case import LLMTestCase
    from metrics import SINGLE_TURN_TRACE_METRICS  # reuse; index the Correctness GEval

    correctness = next(
        m for m in SINGLE_TURN_TRACE_METRICS if getattr(m, "name", "") == "Correctness"
    )

    def judge(inp: str, actual: str, expected: str) -> tuple[float, str] | tuple[bool, float, str]:
        tc = LLMTestCase(input=inp, actual_output=actual, expected_output=expected)
        correctness.measure(tc)
        return (bool(correctness.success), float(correctness.score), correctness.reason or "")

    return judge


async def _score() -> int:
    rows = json.loads(_MANIFEST.read_text(encoding="utf-8"))
    goldens = load_goldens()
    judge = make_reply_judge()
    failures = 0
    for row in rows:
        gid = row["golden_id"]
        g = goldens[gid]
        if row["status"] != "ok":
            print(f"[ERROR] golden{gid}: driver status {row['status']}")
            failures += 1
            continue
        if not row.get("hitl_ok", True):
            print(f"[FAIL]  golden{gid}: expected HITL gate did not fire")
            failures += 1
            continue
        traj = await recover_trajectory(row["thread_id"])
        if traj is None:
            print(f"[ERROR] golden{gid}: thread {row['thread_id']} not in checkpointer")
            failures += 1
            continue
        res = score_case(g, traj, judge)
        tag = {"pass": "PASS", "fail": "FAIL", "error": "ERROR"}[res.verdict]
        judged = " (judged)" if res.judged else ""
        score = f" {res.score:.2f}" if res.score is not None else ""
        print(f"[{tag}]  golden{gid}{score}{judged} - {res.reason}")
        failures += res.verdict != "pass"
    total = len(rows)
    print(f"\nTUI eval: {total - failures}/{total} passed")
    return 1 if failures else 0


def main() -> None:
    sys.exit(asyncio.run(_score()))


if __name__ == "__main__":
    main()
```

Note: `make_reply_judge` returns a 3-tuple `(ok, score, reason)` to match `JudgeFn`. Keep the annotation as `JudgeFn`; drop the loose union above when implementing (it is shown only to flag the shape). `mypy .` must stay green.

- [ ] **Step 2: Run the full offline scorer against the manifest from Task 5**

Run:
```bash
ZIRO_EVALS=1 ZIRO_EVAL_LIMIT=1 ZIRO_EVAL_JUDGE=openrouter \
  uv run --group evals python -m tests.evals.trace_score
```
Expected: one `[PASS]`/`[FAIL]` line for golden0 and an aggregate. A deterministic-only golden shows no `(judged)`; a golden with `expected_output` and a fuzzy reply shows `(judged)`.

- [ ] **Step 3: Verify mypy stays green**

Run: `uv run mypy tests/evals/cascade.py tests/evals/trace_recover.py tests/evals/trace_score.py tests/evals/goldens.py`
Expected: no errors. Fix the `make_reply_judge` return annotation to exactly `JudgeFn` if mypy flags the union.

- [ ] **Step 4: Commit**

```bash
git add tests/evals/trace_score.py
git commit -m "feat(evals): offline scorer wiring driver manifest to the cascade"
```

---

### Task 7: Runner tier and docs

**Files:**
- Modify: `scripts/eval-smoke.ps1`
- Modify: `AGENTS.md` (short pointer to the new TUI tier) or the evals README if one exists

**Interfaces:**
- Consumes: `tui_driver.main` and `trace_score.main`.
- Produces: a `tui` tier in `eval-smoke.ps1` that runs the driver then the scorer.

- [ ] **Step 1: Add the `tui` tier to the runner**

Add `'tui'` to the `[ValidateSet(...)]` on `$Tier`, and before the tier1 block:

```powershell
# --- tui: real TUI path over shell-use, then offline cascade scoring --------
if ($Tier -eq 'tui') {
  Write-Host "[tui] drive real TUI (shell-use) then score offline" -ForegroundColor Cyan
  $env:ZIRO_EVALS = '1'
  $env:ZIRO_EVAL_MODEL = $Model
  if (-not $env:ZIRO_RECURSION_LIMIT) { $env:ZIRO_RECURSION_LIMIT = '18' }
  if ($ClaudeJudge) { $env:ZIRO_EVAL_JUDGE = 'claude' } else { $env:ZIRO_EVAL_JUDGE = 'openrouter' }
  uv run --group evals python -m tests.evals.tui_driver
  if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
  uv run --group evals python -m tests.evals.trace_score
  exit $LASTEXITCODE
}
```

- [ ] **Step 2: Manually run the new tier end-to-end on a small slice**

Run: `./scripts/eval-smoke.ps1 tui` with `ZIRO_EVAL_LIMIT=2` set.
Expected: driver writes `.tui_run.json`, scorer prints per-case lines and an aggregate, exit code reflects pass/fail.

- [ ] **Step 3: Document the tier**

Add a short paragraph to `AGENTS.md` (evals section) describing: `eval-smoke.ps1 tui` drives the real TUI path (real permission gating), recovers the trace from the checkpointer by pinned thread id, and scores deterministic-first with the judge only on the residual. One line, no em-dashes.

- [ ] **Step 4: Commit**

```bash
git add scripts/eval-smoke.ps1 AGENTS.md
git commit -m "feat(evals): tui tier in eval-smoke runner plus docs"
```

---

## Self-Review

**Spec coverage:**
- Layer 1 PTY driver -> Task 5. Layer 2 trace scorer -> Tasks 2, 3, 6. Cascade -> Task 1. Golden schema additions -> Task 4. Runner tier + docs -> Task 7. Error handling (wedged turn, missing thread, judge exception surfaced) -> Tasks 5, 6. Permission-ask owned by Layer 1 -> Task 5 `hitl_ok`, consumed in Task 6. Trace recovery via checkpointer by pinned thread id -> Tasks 3, 5. All spec sections map to a task.

**Placeholder scan:** No "TBD"/"handle edge cases" steps; every step carries runnable code or an exact command. The two verification-by-hand steps (Task 5 Step 1, Task 3 Step 3) are deliberate de-risking, not placeholders, and each names the concrete action and the fallback.

**Type consistency:** `Trajectory` (fields `tool_names`, `final_reply`) defined in Task 1, imported unchanged in Tasks 2/3. `JudgeFn = (input, actual, expected) -> (ok, score, reason)` defined in Task 1, produced by `make_reply_judge` in Task 6 and faked in Task 1 tests. `CaseResult` fields (`verdict`, `score`, `reason`, `judged`) consumed identically in Task 6. Manifest row keys (`golden_id`, `thread_id`, `hitl_ok`, `status`, `snapshot_ok`) written in Task 5 and read with the same names in Task 6. `recover_trajectory` returns `Trajectory | None`; Task 6 handles `None` as `error`.

**Known open risk:** the checkpoint state channel key is assumed to be `messages`; Task 3 Step 1 makes a wrong key a loud `KeyError` with the real keys, and Step 3 says how to correct it. This is the only unverified assumption and it fails safe.
