"""DeepEval judge model — OpenRouter through its OpenAI-compatible endpoint.

Reuses the app's own OPENROUTER_API_KEY (layered ~/.ziro/.env), so evals need
no extra credentials. Override the judge with ZIRO_EVAL_JUDGE_MODEL.
"""

import os

from deepeval.models import DeepEvalBaseLLM, OpenRouterModel

from ziro.state.env_store import load_env_layers

load_env_layers()

OPENROUTER_BASE_URL = "https://openrouter.ai/api/v1"
# deepseek-v4-flash: ~$0.10/$0.20 per M (4-8x cheaper than gpt-4.1-mini),
# 1M context (fits clamped traces), reasoning-capable — the whole loop
# (agent turn + 3 judge metrics per golden, several rounds) rides this model.
JUDGE_MODEL = os.getenv("ZIRO_EVAL_JUDGE_MODEL", "deepseek/deepseek-v4-flash")
# OpenRouter reasoning effort for the judge: high|medium|low, or "off" to
# send no reasoning knob at all (for models that reject the parameter).
JUDGE_REASONING = os.getenv("ZIRO_EVAL_JUDGE_REASONING", "high").lower()


def make_judge() -> DeepEvalBaseLLM:
    from ziro.secrets import get_secret
    from ziro_cli.secrets_store import CliSecretStore

    key = get_secret("OPENROUTER_API_KEY", CliSecretStore())  # env first, then the home secret store (F57)
    if not key:
        raise RuntimeError(
            "OPENROUTER_API_KEY is not configured — run 'ziro setup' first"
        )
    return OpenRouterModel(
        model=JUDGE_MODEL,
        base_url=OPENROUTER_BASE_URL,
        api_key=key,
        temperature=0,
        # deepeval can't price unknown model names and returns cost=None,
        # which crashes its cost accumulators — pin the default's prices
        # (override alongside ZIRO_EVAL_JUDGE_MODEL if you switch models).
        cost_per_input_token=float(
            os.getenv("ZIRO_EVAL_JUDGE_COST_IN", "0.000000098")
        ),
        cost_per_output_token=float(
            os.getenv("ZIRO_EVAL_JUDGE_COST_OUT", "0.000000196")
        ),
        # OpenRouter reasoning knob — judge thinks before scoring
        # (ZIRO_EVAL_JUDGE_REASONING; "off" omits the parameter entirely).
        generation_kwargs=(
            {"extra_body": {"reasoning": {"effort": JUDGE_REASONING}}}
            if JUDGE_REASONING != "off"
            else None
        ),
    )
