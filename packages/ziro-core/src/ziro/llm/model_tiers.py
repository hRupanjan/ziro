"""Model tiers: role-based per-provider default models (PLANNING/EXECUTION/
FAST_EXECUTION). A ``${TIER_MODEL}`` token is a whole-value match resolved
against whichever provider is active at build time — usable in a main
agent's ``meta.yaml`` ``model:`` field, a subagent's ``*.agent.md`` ``model:``
field, or ``subagent_policy.yaml``'s ``model_defaults``.
"""
from __future__ import annotations

import os

from ziro.state.env_store import MODEL_TIERS, tier_env_var

TIER_TOKENS: dict[str, str] = {
    f"${{{tier.upper()}_MODEL}}": tier for tier in MODEL_TIERS
}


def resolve_tier_model(tier: str, provider: str) -> str:
    """``<PROVIDER>_<TIER>_MODEL`` env; unset -> collapses to ``<PROVIDER>_MODEL``
    (``config.get_default_model``), never raises."""
    from ziro.core.config import get_default_model

    return os.getenv(tier_env_var(provider, tier)) or get_default_model(provider)


def resolve_model_token(value: str | None, provider: str) -> str | None:
    """Whole-string token match only — ``"${EXECUTION_MODEL}"`` resolves, but a
    model id can't embed a token mid-string (unlike the MCP ``${VAR}``
    resolver). ``None`` or a literal model id passes through unchanged."""
    tier = TIER_TOKENS.get(value) if value else None
    return resolve_tier_model(tier, provider) if tier else value
