"""Claude Code model aliases and effort levels (D11, D12, D88)."""
from __future__ import annotations

import re

from ziro.llm.model_tiers import TIER_TOKENS
from ziro.state.env_store import MODEL_TIERS

_ALIAS: dict[str, str] = {
    "opus": "planning",
    "fable": "planning",
    "sonnet": "execution",
    "haiku": "fast_execution",
}
if not set(_ALIAS.values()) <= set(MODEL_TIERS):
    raise RuntimeError("model_map alias names an unknown tier")

_TOKEN_BY_TIER = {tier: token for token, tier in TIER_TOKENS.items()}


def cc_model_to_token(value: str | None) -> str | None:
    """Map a Claude Code model alias or family name to a Ziro tier token."""
    if not value:
        return None
    normalized = re.sub(r"\[[^\]]*\]$", "", value.strip().lower())
    tier = _ALIAS.get(normalized)
    if tier is None and normalized.startswith("claude-"):
        parts = normalized.split("-")
        tier = next((family for family in ("opus", "fable", "sonnet", "haiku") if family in parts), None)
        if tier is not None:
            tier = _ALIAS[tier]
    return _TOKEN_BY_TIER.get(tier) if tier is not None else None


def cc_effort_to_ziro(value: str | None) -> str | None:
    """Map a supported Claude Code effort to the same Ziro level."""
    if value is None:
        return None
    normalized = value.strip().lower()
    return normalized if normalized in ("low", "medium", "high", "xhigh", "max") else None
