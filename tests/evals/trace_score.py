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
from trace_recover import recover_turns  # type: ignore[import-not-found]  # noqa: E402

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
        trajs = await recover_turns(row["thread_id"])
        if trajs is None:
            print(f"[ERROR] golden{gid}: thread {row['thread_id']} not in checkpointer")
            failures += 1
            continue
        g_turns: list[dict] = g.get("turns") or [g]
        if len(trajs) != len(g_turns):
            print(
                f"[ERROR] golden{gid}: {len(trajs)} recovered turns"
                f" != {len(g_turns)} golden turns"
            )
            failures += 1
            continue
        conv_ok = True
        for j, (gt, traj) in enumerate(zip(g_turns, trajs)):
            mturn: dict = next((t for t in row["turns"] if t.get("index") == j), {})
            if not mturn.get("hitl_ok", True):
                print(f"[FAIL]  golden{gid} turn{j}: expected HITL gate did not fire")
                conv_ok = False
                continue
            if mturn.get("snapshot_ok") is False:
                print(f"[FAIL]  golden{gid} turn{j}: snapshot mismatch")
                conv_ok = False
                continue
            try:
                res = score_case(gt, traj, judge)
            except Exception as exc:  # noqa: BLE001 -- one bad golden must not sink the run
                print(f"[ERROR] golden{gid} turn{j}: scoring raised {exc}")
                conv_ok = False
                continue
            tag = {"pass": "PASS", "fail": "FAIL", "error": "ERROR"}[res.verdict]
            judged = " (judged)" if res.judged else ""
            score = f" {res.score:.2f}" if res.score is not None else ""
            print(f"[{tag}]  golden{gid} turn{j}{score}{judged} - {res.reason}")
            conv_ok = conv_ok and res.verdict == "pass"
        failures += not conv_ok
    total = len(rows)
    print(f"\nTUI eval: {total - failures}/{total} passed")
    return 1 if failures else 0


def main() -> None:
    sys.exit(asyncio.run(_score()))


if __name__ == "__main__":
    main()
