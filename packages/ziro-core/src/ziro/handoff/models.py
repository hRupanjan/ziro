"""Handoff policy config — mirrors CompactionConfig / AttachmentConfig.

Loaded by ``load_handoff_config()`` (per-file root fallback via ``AgentProfile``).
A missing ``handoff_policy.yaml`` yields these defaults (feature on).
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel


class HandoffConfig(BaseModel):
    enabled: bool = True  # master flag — off → request_handoff tool not registered
    operator_prompt: str = (  # shown to the human operator (Dev: CLI). {reason} interpolated.
        "[HUMAN HANDOFF] The agent escalated this conversation.\n"
        "Reason: {reason}\n"
        "Type your reply to the user (blank = use fallback):"
    )
    timeout_seconds: int | None = None  # None → wait indefinitely (Dev CLI). Prod: bound it.
    on_timeout: Literal["fallback", "refuse", "keep_waiting"] = "fallback"
    fallback_message: str = (  # used when no human answers (blank reply / __queue__)
        "A team member will follow up with you shortly. "
        "In the meantime, is there anything else I can help with?"
    )
    inject_as: Literal["assistant", "tool"] = "assistant"
