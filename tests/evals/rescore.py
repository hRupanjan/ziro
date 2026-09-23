"""Re-score the LAST agent run's Correctness [GEval] offline — no agent rerun.

Only the final-reply metric can be recovered this way: Task Completion and
Step Efficiency read the live DeepEval trace, which a finished run does not
persist in a re-scorable form, so those still need a real `deepeval test run`.

    python tests/evals/rescore.py

Reads the completed run in .deepeval/.latest_test_run.json, joins each case
back to its golden's expected_output (by golden index in the case name), and
runs GEval Correctness with the fixed claude judge.
"""

from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path

from deepeval.metrics import GEval
from deepeval.test_case import LLMTestCase, LLMTestCaseParams

# Run both as `python tests/evals/rescore.py` and `python -m tests.evals.rescore`;
# the flat sibling imports below need tests/evals on sys.path either way.
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

if os.getenv("ZIRO_EVAL_JUDGE", "claude").lower() == "openrouter":
    from judge import make_judge as make_claude_judge
else:
    from claude_session_model import make_claude_judge

_ROOT = Path(__file__).resolve().parents[2]
_RUN = _ROOT / ".deepeval" / ".latest_test_run.json"
_DATASET = Path(__file__).with_name(".dataset.json")


def _final_reply(case: dict) -> str:
    """Pull the last assistant message text out of a saved case."""
    out = (case.get("trace") or {}).get("output")
    msgs = out.get("messages") if isinstance(out, dict) else None
    if isinstance(msgs, list):
        for m in reversed(msgs):
            content = m.get("content") if isinstance(m, dict) else None
            if isinstance(content, str) and content.strip():
                return content
    # Fallback: last content='...' in the repr'd actualOutput string.
    hits = re.findall(r"content='((?:[^'\\]|\\.)*)'", str(case.get("actualOutput", "")))
    return hits[-1] if hits else str(case.get("actualOutput", ""))


def _golden_index(name: str) -> int | None:
    m = re.search(r"golden(\d+)", name or "")
    return int(m.group(1)) if m else None


def main() -> None:
    run = json.loads(_RUN.read_text(encoding="utf-8"))["testRunData"]
    cases = run["testCases"]
    goldens = json.loads(_DATASET.read_text(encoding="utf-8"))
    goldens = goldens if isinstance(goldens, list) else goldens.get("goldens", goldens)

    metric = GEval(
        name="Correctness",
        criteria=(
            "Determine whether the actual output answers the input accurately "
            "and consistently with the expected output. Penalize factual "
            "claims that contradict the expected output or refusals to answer "
            "an answerable question; do not penalize extra helpful detail or "
            "different phrasing."
        ),
        evaluation_params=[
            LLMTestCaseParams.INPUT,
            LLMTestCaseParams.ACTUAL_OUTPUT,
            LLMTestCaseParams.EXPECTED_OUTPUT,
        ],
        model=make_claude_judge(),
    )

    passed = scored = 0
    for case in cases:
        gi = _golden_index(case.get("name", ""))
        if gi is None or gi >= len(goldens):
            print(f"SKIP {case.get('name')}: no matching golden")
            continue
        g = goldens[gi]
        tc = LLMTestCase(
            input=g.get("input") or case.get("input") or "",
            actual_output=_final_reply(case),
            expected_output=g.get("expected_output") or "",
        )
        metric.measure(tc)
        scored += 1
        ok = bool(metric.success)
        passed += ok
        print(f"[{'PASS' if ok else 'FAIL'}] golden{gi} {metric.score:.2f} - {metric.reason}")

    print(f"\nCorrectness: {passed}/{scored} passed (threshold {metric.threshold})")
    assert scored, "no cases scored - is .latest_test_run.json a finished run?"


if __name__ == "__main__":
    main()
