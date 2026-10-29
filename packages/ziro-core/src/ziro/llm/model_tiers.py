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


# Legacy tier env var names already warned about (once per process).
_LEGACY_WARNED: set[str] = set()


def _warn_legacy_name(provider: str, tier: str, name: str) -> None:
    """A custom label's tier var once kept the label verbatim
    (``OPENROUTER-TEAM_PLANNING_MODEL``); it is not read, so say which name is."""
    legacy = f"{provider.upper()}_{tier.upper()}_MODEL"
    if legacy == name or legacy in _LEGACY_WARNED or not os.getenv(legacy):
        return
    _LEGACY_WARNED.add(legacy)
    from loguru import logger

    logger.warning("{} is not read; rename it to {}", legacy, name)


def resolve_tier_model_source(tier: str, provider: str) -> tuple[str, str]:
    """``(model, source)``: ``<STEM>_<TIER>_MODEL`` env (source ``"env"``), else
    the most specific ``models.yaml`` ``tiers`` pin (``"config:<layer>"``), else
    ``<PROVIDER>_MODEL`` via ``config.get_default_model`` (``"default"``).
    Never raises."""
    from ziro.core.config import get_default_model, load_models_config

    name = tier_env_var(provider, tier)
    env = os.getenv(name)
    if env:
        return env, "env"
    _warn_legacy_name(provider, tier, name)
    cfg = load_models_config()
    pinned = cfg.tiers.get(provider, {}).get(tier)
    if pinned:
        return pinned, f"config:{cfg.tier_layers[(provider, tier)]}"
    return get_default_model(provider), "default"


def resolve_tier_model(tier: str, provider: str) -> str:
    """The model ``resolve_tier_model_source`` picks: env > ``models.yaml`` >
    ``<PROVIDER>_MODEL`` default, never raises."""
    return resolve_tier_model_source(tier, provider)[0]


def resolve_model_token(value: str | None, provider: str) -> str | None:
    """Whole-string token match only — ``"${EXECUTION_MODEL}"`` resolves, but a
    model id can't embed a token mid-string (unlike the MCP ``${VAR}``
    resolver). ``None`` or a literal model id passes through unchanged."""
    tier = TIER_TOKENS.get(value) if value else None
    return resolve_tier_model(tier, provider) if tier else value
