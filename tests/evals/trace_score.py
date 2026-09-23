"""Layer 2: score each recovered trajectory with the deterministic->judge
cascade. Reads the Layer 1 manifest, recovers each thread's trajectory from the
checkpointer, and reuses the existing GEval Correctness judge only on the
residual the cheap checks cannot settle."""

from __future__ import annotations

import asyncio
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

# Ruling 1: under `python -m tests.evals.trace_score`, sys.path[0] is the repo
# root, NOT tests/evals/; the bare sibling imports below need this inserted first.
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from cascade import JudgeFn, score_case  # noqa: E402
from goldens import load_goldens  # noqa: E402
from trace_recover import recover_turns  # noqa: E402

_MANIFEST = Path(__file__).with_name(".tui_run.json")


def _report_path() -> Path:
    """One report per dataset: the `tui` tier scores two datasets back to back,
    so a single shared file would keep only the last pass."""
    dataset = Path(os.getenv("ZIRO_EVAL_DATASET") or ".dataset.json")
    return _MANIFEST.with_name(f".tui_score_{dataset.stem.lstrip('.')}.json")


def make_reply_judge() -> JudgeFn:
    from deepeval.test_case import LLMTestCase
    from metrics import SINGLE_TURN_TRACE_METRICS  # reuse; index the Correctness GEval

    correctness = next(
        m for m in SINGLE_TURN_TRACE_METRICS if getattr(m, "name", "") == "Correctness"
    )

    def judge(inp: str, actual: str, expected: str) -> tuple[bool, float, str]:
        tc = LLMTestCase(input=inp, actual_output=actual, expected_output=expected)
        correctness.measure(tc)
        return (bool(correctness.success), float(correctness.score or 0.0), correctness.reason or "")

    return judge


async def _score() -> int:
    rows = json.loads(_MANIFEST.read_text(encoding="utf-8"))
    goldens = load_goldens()
    judge = make_reply_judge()
    results: list[dict] = []

    def emit(name: str, turn: int | None, verdict: str, reason: str,
             score: float | None = None, judged: bool = False) -> None:
        results.append({"golden": name, "turn": turn, "verdict": verdict,
                        "reason": reason, "score": score, "judged": judged})
        where = f"{name} turn{turn}" if turn is not None else name
        num = f" {score:.2f}" if score is not None else ""
        tag = f"[{verdict.upper()}]".ljust(8)
        print(f"{tag}{where}{num}{' (judged)' if judged else ''} - {reason}")

    failures = 0
    for row in rows:
        gid = row["golden_id"]
        g = goldens[gid]
        name = g.get("id") or f"golden{gid}"
        if row["status"] != "ok":
            emit(name, None, "error", f"driver status {row['status']}")
            failures += 1
            continue
        trajs = await recover_turns(row["thread_id"])
        if trajs is None:
            emit(name, None, "error", f"thread {row['thread_id']} not in checkpointer")
            failures += 1
            continue
        g_turns: list[dict] = g.get("turns") or [g]
        if len(trajs) != len(g_turns):
            emit(name, None, "error", f"{len(trajs)} recovered turns != {len(g_turns)} golden turns")
            failures += 1
            continue
        conv_ok = True
        for j, (gt, traj) in enumerate(zip(g_turns, trajs)):
            mturn: dict = next((t for t in row["turns"] if t.get("index") == j), {})
            if not mturn.get("hitl_ok", True):
                emit(name, j, "fail", "expected HITL gate did not fire")
                conv_ok = False
                continue
            if mturn.get("snapshot_ok") is False:
                emit(name, j, "fail", "snapshot mismatch")
                conv_ok = False
                continue
            try:
                res = score_case(gt, traj, judge, files=mturn.get("files"))
            except Exception as exc:  # noqa: BLE001 -- one bad golden must not sink the run
                emit(name, j, "error", f"scoring raised {exc}")
                conv_ok = False
                continue
            emit(name, j, res.verdict, res.reason, res.score, res.judged)
            conv_ok = conv_ok and res.verdict == "pass"
        failures += not conv_ok
    total = len(rows)
    print(f"\nTUI eval: {total - failures}/{total} passed")
    report = _report_path()
    report.write_text(json.dumps({
        "dataset": os.getenv("ZIRO_EVAL_DATASET") or ".dataset.json",
        "scored_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "passed": total - failures,
        "total": total,
        "results": results,
    }, indent=2), encoding="utf-8")
    print(f"report -> {report}")
    return 1 if failures else 0


def main() -> None:
    sys.exit(asyncio.run(_score()))


if __name__ == "__main__":
    main()
