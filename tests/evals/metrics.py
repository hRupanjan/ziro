"""Metric definitions for the ziro eval suites.

Kept out of the test files so thresholds/criteria are edited in one place.
All metrics run on the OpenRouter judge (judge.py) — no OpenAI key needed.
"""

from deepeval.metrics import (
    ConversationCompletenessMetric,
    GEval,
    StepEfficiencyMetric,
    TaskCompletionMetric,
    TurnRelevancyMetric,
)
from deepeval.test_case import LLMTestCaseParams

from claude_session_model import make_claude_judge as make_judge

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
