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
import sys

# deepeval's end-of-run summary table prints non-ASCII (⚠, …); on Windows the
# redirected stdout defaults to cp1252 and the whole run dies with
# UnicodeEncodeError *after* scoring — taking the results-json write with it.
# Force UTF-8 so the summary renders and results persist.
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8")
    except Exception:
        pass

if not os.getenv("ZIRO_EVALS"):
    collect_ignore_glob = ["test_*"]
