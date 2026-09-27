"""Multi-turn conversational eval — simulated user drives real ziro threads.

    $env:ZIRO_EVALS = "1"
    uv run deepeval test run tests/evals/test_ziro_chat.py
"""

from pathlib import Path

import pytest
from deepeval import assert_test  # type: ignore[attr-defined]  # bound at runtime by deepeval._expose_public_api
from deepeval.dataset import ConversationalGolden, EvaluationDataset
from deepeval.simulator import ConversationSimulator
from deepeval.test_case import ConversationalTestCase

import ziro_app
from judge import make_judge
from metrics import MULTI_TURN_METRICS

import os

MAX_TURNS = int(os.getenv("ZIRO_EVAL_MAX_TURNS", "6"))  # lower = cheaper
_DATASET = Path(__file__).with_name(".dataset_multiturn.json")

simulator = ConversationSimulator(
    # deepeval annotates Callable[[str], str] but inspects the callback at runtime
    # (iscoroutinefunction, parameter names) and passes turns/thread_id to it.
    model_callback=ziro_app.chatbot_callback,  # type: ignore[arg-type]
    simulator_model=make_judge(),
)
dataset = EvaluationDataset()
dataset.add_goldens_from_json_file(file_path=str(_DATASET))


@pytest.mark.parametrize(
    "test_case",
    simulator.simulate(
        conversational_goldens=[g for g in dataset.goldens if isinstance(g, ConversationalGolden)],
        max_user_simulations=MAX_TURNS,
    ),
)
def test_ziro_chat(test_case: ConversationalTestCase):
    assert_test(test_case=test_case, metrics=MULTI_TURN_METRICS)
