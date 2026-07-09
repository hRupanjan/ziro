"""Tool Permission System (F06): per-agent call-time permission gate.

A tool call is classified ``allow | deny | ask`` by a per-agent policy keyed on
the resolved qualified name (``namespace:tool``). The gate lives inside the single
dispatch choke point (``make_dynamic_tool_node``), builds on the F01 hooks
framework and the F02 shared HITL interrupt, and is **default-deny** for anything
flagged dangerous (``dangerous_default_deny: ["shell:*"]``).
"""

from ziro.permissions.gate import check_permission, redact_args
from ziro.permissions.hook import make_permission_pre_tool_hook
from ziro.permissions.models import (
    Action,
    PermissionDecision,
    PermissionPolicy,
    PermissionRequest,
    PermissionResume,
    PermissionRule,
    Scope,
)
from ziro.permissions.policy import evaluate
from ziro.permissions.store import (
    load_durable_grants,
    revoke_durable_grant,
    save_durable_grant,
)

__all__ = [
    "Action",
    "Scope",
    "PermissionRule",
    "PermissionPolicy",
    "PermissionDecision",
    "PermissionRequest",
    "PermissionResume",
    "evaluate",
    "check_permission",
    "redact_args",
    "make_permission_pre_tool_hook",
    "load_durable_grants",
    "save_durable_grant",
    "revoke_durable_grant",
]
