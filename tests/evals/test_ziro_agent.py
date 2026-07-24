"""Single-turn agent eval — the primary build-loop suite.

    $env:ZIRO_EVALS = "1"
    uv run deepeval test run tests/evals/test_ziro_agent.py
"""

import os
from pathlib import Path

import pytest
from deepeval import assert_test
from deepeval.dataset import EvaluationDataset, Golden

import ziro_app
from metrics import SINGLE_TURN_TRACE_METRICS

_DATASET = Path(__file__).with_name(".dataset.json")

dataset = EvaluationDataset()
dataset.add_goldens_from_json_file(file_path=str(_DATASET))

# Debug/cost knob: ZIRO_EVAL_LIMIT=N runs only the first N goldens (0 = all).
_LIMIT = int(os.getenv("ZIRO_EVAL_LIMIT", "0"))
_GOLDENS = dataset.goldens[:_LIMIT] if _LIMIT else dataset.goldens


@pytest.mark.parametrize("golden", _GOLDENS)
def test_ziro_agent(golden: Golden):
    ziro_app.run_traced(golden.input)
    assert_test(golden=golden, metrics=SINGLE_TURN_TRACE_METRICS)
