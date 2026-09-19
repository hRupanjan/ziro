"""Layer 2: score each recovered trajectory with the deterministic->judge
cascade. Reads the Layer 1 manifest, recovers each thread's trajectory from the
checkpointer, and reuses the existing GEval Correctness judge only on the
residual the cheap checks cannot settle."""

from __future__ import annotations

import asyncio
import json
import os
import sys
from pathlib import Path

# Ruling 1: under `python -m tests.evals.trace_score`, sys.path[0] is the repo
# root, NOT tests/evals/; the bare sibling imports below need this inserted first.
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from cascade import JudgeFn, score_case  # type: ignore[import-not-found]  # noqa: E402
from goldens import load_goldens  # type: ignore[import-not-found]  # noqa: E402
from trace_recover import recover_trajectory  # type: ignore[import-not-found]  # noqa: E402

_MANIFEST = Path(__file__).with_name(".tui_run.json")


def make_reply_judge() -> JudgeFn:
    from deepeval.test_case import LLMTestCase
    from metrics import SINGLE_TURN_TRACE_METRICS  # type: ignore[import-not-found]  # reuse; index the Correctness GEval

    correctness = next(
        m for m in SINGLE_TURN_TRACE_METRICS if getattr(m, "name", "") == "Correctness"
    )

    def judge(inp: str, actual: str, expected: str) -> tuple[bool, float, str]:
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
        if row.get("snapshot_ok") is False:
            print(f"[FAIL]  golden{gid}: snapshot mismatch")
            failures += 1
            continue
        traj = await recover_trajectory(row["thread_id"])
        if traj is None:
            print(f"[ERROR] golden{gid}: thread {row['thread_id']} not in checkpointer")
            failures += 1
            continue
        try:
            res = score_case(g, traj, judge)
        except Exception as exc:  # noqa: BLE001 -- one bad golden must not sink the run
            print(f"[ERROR] golden{gid}: scoring raised {exc}")
            failures += 1
            continue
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
