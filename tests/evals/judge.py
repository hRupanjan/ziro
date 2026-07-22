"""DeepEval judge model — OpenRouter through its OpenAI-compatible endpoint.

Reuses the app's own OPENROUTER_API_KEY (layered ~/.ziro/.env), so evals need
no extra credentials. Override the judge with ZIRO_EVAL_JUDGE_MODEL.
"""

import os

from deepeval.models import GPTModel

from ziro.state.env_store import load_env_layers

load_env_layers()

OPENROUTER_BASE_URL = "https://openrouter.ai/api/v1"
# gpt-4.1-mini: solid judge quality at ~1/5 the cost — the whole loop (agent
# turn + 3 judge metrics per golden, several rounds) rides this model.
JUDGE_MODEL = os.getenv("ZIRO_EVAL_JUDGE_MODEL", "openai/gpt-4.1-mini")


def make_judge() -> GPTModel:
    key = os.getenv("OPENROUTER_API_KEY")
    if not key:
        raise RuntimeError(
            "OPENROUTER_API_KEY is not configured — run 'ziro setup' first"
        )
    return GPTModel(
        model=JUDGE_MODEL,
        base_url=OPENROUTER_BASE_URL,
        api_key=key,
        temperature=0,
        # deepeval can't price unknown model names and returns cost=None,
        # which crashes its cost accumulators — pin gpt-4.1-mini's prices.
        cost_per_input_token=0.0000004,
        cost_per_output_token=0.0000016,
    )
