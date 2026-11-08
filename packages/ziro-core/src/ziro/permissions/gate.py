"""Standalone permission gate used inline by ``dynamic_tool_node``.

The dispatch loop in ``ziro/graph/nodes.py`` resolves each tool call to its
canonical qualified name and asks :func:`check_permission` for a verdict before
``await tool.ainvoke``. The verdict is a plain :class:`PermissionDecision`:

  * ``allow`` → fall through to dispatch
  * ``deny``  → error ``ToolMessage`` (same shape as the "not active" path)
  * ``ask``   → the node raises the shared F02 interrupt (``request_permission``)

Keeping the gate a pure function (the store read happens once per turn in the
node and is passed in) makes it trivial to unit-test and leaves the node loop's
structure intact.
"""

from __future__ import annotations

import re

from ziro.permissions.models import PermissionDecision, PermissionPolicy
from ziro.permissions.policy import evaluate

_SECRET_KEY_RE = re.compile(r"(token|key|secret|password|passwd|api[_-]?key)", re.IGNORECASE)
_MAX_VALUE_LEN = 120


def check_permission(
    policy: PermissionPolicy,
    qname: str,
    source: str,
    thread_grants: set[str],
    durable_grants: set[str],
    session_grants: frozenset[str] = frozenset(),
) -> PermissionDecision:
    """Thin wrapper over :func:`evaluate` (kept for a stable node-side import)."""
    return evaluate(policy, qname, source, thread_grants, durable_grants, session_grants=session_grants)


def redact_args(args: dict) -> dict:
    """Mask secret-looking keys and truncate long values before they reach a human/log."""
    redacted: dict = {}
    for k, v in (args or {}).items():
        if isinstance(k, str) and _SECRET_KEY_RE.search(k):
            redacted[k] = "***"
            continue
        if isinstance(v, str) and len(v) > _MAX_VALUE_LEN:
            redacted[k] = v[:_MAX_VALUE_LEN] + "…"
        else:
            redacted[k] = v
    return redacted
