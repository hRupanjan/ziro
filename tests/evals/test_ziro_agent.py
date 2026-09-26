"""Single-turn agent eval — the primary build-loop suite.

    $env:ZIRO_EVALS = "1"
    uv run deepeval test run tests/evals/test_ziro_agent.py
"""

import os
from pathlib import Path

import pytest
from deepeval import assert_test  # type: ignore[attr-defined]  # bound at runtime by deepeval._expose_public_api
from deepeval.dataset import EvaluationDataset, Golden
from deepeval.test_case import LLMTestCase, ToolCall

import ziro_app
from metrics import SINGLE_TURN_TRACE_METRICS, make_tool_metric

_DATASET = Path(__file__).with_name(".dataset.json")

dataset = EvaluationDataset()
dataset.add_goldens_from_json_file(file_path=str(_DATASET))

# Debug/cost knob: ZIRO_EVAL_LIMIT=N runs only the first N goldens (0 = all).
_LIMIT = int(os.getenv("ZIRO_EVAL_LIMIT", "0"))
_GOLDENS = dataset.goldens[:_LIMIT] if _LIMIT else dataset.goldens


@pytest.mark.parametrize("golden", _GOLDENS)
def test_ziro_agent(golden: Golden):
    reply = ziro_app.run_traced(golden.input)
    # Free, deterministic tool check — only for goldens that declare
    # expected_tools; runs before the LLM-judge metrics so a wrong tool set
    # fails cheap. No judge call: ToolCorrectnessMetric compares name sets.
    if golden.expected_tools:
        called = [
            ToolCall(name=n, input_parameters=None)  # mypy sees the aliased field as required
            for n in ziro_app.tools_called_from_trace()
        ]
        assert_test(
            test_case=LLMTestCase(
                input=golden.input,
                actual_output=reply,
                tools_called=called,
                expected_tools=list(golden.expected_tools),
            ),
            metrics=[make_tool_metric()],
        )
    assert_test(golden=golden, metrics=SINGLE_TURN_TRACE_METRICS)
