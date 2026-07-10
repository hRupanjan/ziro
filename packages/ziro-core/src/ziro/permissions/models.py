"""Data shapes for the Tool Permission System (F06).

The policy is *data* (Pydantic), evaluated by the pure ``evaluate`` function in
``policy.py``. Swapping policy = editing ``permissions.yaml``, not code — mirroring
the ``guardrails_policy.yaml`` / ``GuardrailBackend`` split.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, field_validator

Action = Literal["allow", "deny", "ask"]
Scope = Literal["once", "thread", "always"]


class PermissionRule(BaseModel):
    pattern: str  # glob over qualified name, e.g. "playwright:*", "*:browser_*"
    action: Action


class PermissionPolicy(BaseModel):
    """Per-agent permission policy loaded from ``permissions.yaml``.

    Defaults are intentionally backward-compatible: with no rules and no MCP/shell
    tools the net effect is "everything allowed" (today's behavior). The only
    teeth in the default policy is ``dangerous_default_deny=["shell:*"]`` — a
    precondition for plan 10 (Shell Execution).
    """

    version: str = "1"
    enabled: bool = True  # master flag: false → every tool allowed (today's behavior)
    default_action: Action = "allow"  # verdict when no rule and no grant matches
    deny: list[str] = []  # globs forced to deny (highest precedence)
    ask: list[str] = []  # globs requiring approval
    allow: list[str] = []  # globs explicitly allowed (lowest precedence)
    # always-deny unless explicitly allow-listed — even a remembered grant can't lift it
    dangerous_default_deny: list[str] = ["shell:*"]
    # MCP tools (third-party servers, untrusted per the threat model) default to
    # `ask` (HITL) instead of falling through to ``default_action`` — so a newly
    # connected server's tools can't run silently. An explicit ``allow`` glob still
    # allows a specific MCP tool; set false to restore old default_action behavior.
    mcp_default_ask: bool = True
    remember_default_scope: Scope = "thread"  # default remembered scope on approval

    @field_validator("deny", "ask", "allow", "dangerous_default_deny")
    @classmethod
    def _nonempty(cls, v: list[str]) -> list[str]:
        return [g for g in v if g and g.strip()]


class PermissionDecision(BaseModel):
    action: Action
    reason: str = ""
    scope: Scope = "once"  # only meaningful for the ask→approved path
    matched_pattern: str = ""


class PermissionRequest(BaseModel):
    """Interrupt payload describing the tool awaiting human approval."""

    qualified_name: str
    namespace: str
    source: Literal["local", "mcp"]
    args_preview: dict  # redacted/truncated tool args for the human


class PermissionResume(BaseModel):
    """Resume payload produced by the HITL driver (plan 02)."""

    approved: bool
    scope: Scope = "once"
