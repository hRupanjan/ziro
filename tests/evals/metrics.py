"""Metric definitions for the ziro eval suites.

Kept out of the test files so thresholds/criteria are edited in one place.

Judge backend is env-selectable so the cheap smoke path needs no code edit:
  ZIRO_EVAL_JUDGE=claude (default) -> claude_session_model ($0 API, Claude quota)
  ZIRO_EVAL_JUDGE=openrouter        -> judge.py (OpenRouter flash, ~$0.10/M)
"""

import os

from deepeval.metrics import (
    ConversationCompletenessMetric,
    GEval,
    StepEfficiencyMetric,
    TaskCompletionMetric,
    ToolCorrectnessMetric,
    TurnRelevancyMetric,
)
from deepeval.test_case import LLMTestCaseParams

if os.getenv("ZIRO_EVAL_JUDGE", "claude").lower() == "openrouter":
    from .judge import make_judge
else:
    from .claude_session_model import make_claude_judge as make_judge

_judge = make_judge()

# Trace-level metrics for the single-turn agent eval (test_ziro_agent.py).
# TaskCompletion + StepEfficiency read the DeepEval trace (agent/LLM/tool
# spans from the LangGraph CallbackHandler); Correctness compares the final
# reply against the golden's expected_output.
SINGLE_TURN_TRACE_METRICS = [
    TaskCompletionMetric(model=_judge),
    StepEfficiencyMetric(model=_judge),
    GEval(
        name="Correctness",
        criteria=(
            "Determine whether the actual output answers the input accurately "
            "and consistently with the expected output. Penalize factual "
            "claims that contradict the expected output or refusals to "
            "answer an answerable question; do not penalize extra helpful "
            "detail or different phrasing."
        ),
        evaluation_params=[
            LLMTestCaseParams.INPUT,
            LLMTestCaseParams.ACTUAL_OUTPUT,
            LLMTestCaseParams.EXPECTED_OUTPUT,
        ],
        model=_judge,
    ),
]

# Conversational metrics for the multi-turn chat eval (test_ziro_chat.py).
MULTI_TURN_METRICS = [
    TurnRelevancyMetric(model=_judge),
    ConversationCompletenessMetric(model=_judge),
]


# Opt-in Jev scorer (TypeSafe "System One" model via OpenRouter). It answers
# typed questions and returns calibrated probabilities, so it rides alongside the
# text judge rather than replacing it. ZIRO_EVAL_JEV=1 to enable; pick the flavor
# with ZIRO_EVAL_JEV_METRIC:
#   noul   (default) -> JevCorrectness, one yes/no probability
#   rubric           -> JevRubric, graded correctness over an ordered rubric
#   checks           -> JevChecks, correctness+faithfulness+safety in one call
if os.getenv("ZIRO_EVAL_JEV", "0") == "1":
    from .jev_metric import JevChecks, JevCorrectness, JevRubric

    _JEV_METRICS: dict[str, type[JevCorrectness | JevRubric | JevChecks]] = {
        "noul": JevCorrectness,
        "rubric": JevRubric,
        "checks": JevChecks,
    }
    _jev_cls = _JEV_METRICS[os.getenv("ZIRO_EVAL_JEV_METRIC", "noul").lower()]
    SINGLE_TURN_TRACE_METRICS.append(_jev_cls())


def make_tool_metric() -> ToolCorrectnessMetric:
    """Deterministic tool-selection check — NO judge/LLM call, so it is free.

    Compares the tool names the agent called (from the trace) against a golden's
    expected_tools by name. Only used for goldens that declare expected_tools;
    lets the smoke tier catch wrong-tool regressions without spending on a judge.

    The model is passed only so deepeval's __init__ does not build a default
    OpenAI client (which errors without OPENAI_API_KEY); scoring is a pure
    name-set comparison and never calls it, since we pass no available_tools.
    """
    return ToolCorrectnessMetric(model=_judge, include_reason=False)
