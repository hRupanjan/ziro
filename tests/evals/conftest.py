"""DeepEval eval suite — NOT part of the regular pytest run.

Every test here drives the REAL agent (LLM calls, tool use) and scores it with
LLM-judge metrics, so it is opt-in: collection is skipped unless ZIRO_EVALS=1.

Run it with deepeval (never raw pytest):

    $env:ZIRO_EVALS = "1"          # PowerShell (POSIX: export ZIRO_EVALS=1)
    uv run deepeval test run tests/evals/test_ziro_agent.py

Dataset lives in tests/evals/.dataset.json (single-turn) and
.dataset_multiturn.json (conversational), generated via `deepeval generate`.
"""

import os

if not os.getenv("ZIRO_EVALS"):
    collect_ignore_glob = ["test_*"]
