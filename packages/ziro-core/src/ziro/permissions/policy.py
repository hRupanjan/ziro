"""Pure permission evaluation — no I/O, fully unit-testable offline.

The 8-step precedence (the safety core):

  1. ``enabled is False``                                 → allow (feature bypassed)
  2. dangerous_default_deny match AND not in ``allow``    → deny (deny-unless-allowlisted)
  3. ``deny`` glob match                                  → deny
  4. qname in durable, thread, or session grants           → allow (remembered approval)
  5. ``ask`` glob match                                   → ask
  6. ``allow`` glob match                                 → allow
  7. source is ``mcp`` AND ``mcp_default_ask``            → ask (untrusted third-party server)
  8. otherwise                                            → ``default_action``

``deny > ask > allow`` so a broad ``ask`` can't be silently overridden by a narrow
``allow``. Deny rules are *above* remembered grants. Step 2 is *above* the grant check so a dangerous tool can
never be permanently allow-always'd unless it is **also** explicitly allow-listed.
Step 7 keeps a freshly-connected MCP server's tools out of the silent-``allow``
default: an explicit ``allow`` glob (step 6) opts a specific MCP tool back in.
"""

from __future__ import annotations

import fnmatch

from ziro.permissions.models import PermissionDecision, PermissionPolicy


def _matches(qname: str, globs: list[str]) -> str | None:
    for g in globs:
        if fnmatch.fnmatchcase(qname, g):
            return g
    return None


def evaluate(
    policy: PermissionPolicy,
    qname: str,
    source: str,  # "local" | "mcp"
    thread_grants: set[str],
    durable_grants: set[str],
    *,
    session_grants: frozenset[str] = frozenset(),
) -> PermissionDecision:
    # (1) feature fully bypassed
    if not policy.enabled:
        return PermissionDecision(action="allow", reason="permissions disabled")

    # (2) dangerous-default-deny unless explicitly allow-listed
    dpat = _matches(qname, policy.dangerous_default_deny)
    if dpat and _matches(qname, policy.allow) is None:
        return PermissionDecision(
            action="deny",
            reason=f"'{qname}' is default-deny (dangerous); not in allow list",
            matched_pattern=dpat,
        )

    # (3) deny rules cannot be lifted by any grant
    if (p := _matches(qname, policy.deny)):
        return PermissionDecision(action="deny", reason=f"denied by rule '{p}'", matched_pattern=p)

    # (4) remembered grants short-circuit the ask
    if qname in durable_grants:
        return PermissionDecision(action="allow", reason="allow-always (durable grant)")
    if qname in thread_grants:
        return PermissionDecision(action="allow", reason="allow-this-thread (thread grant)")
    if qname in session_grants:
        return PermissionDecision(action="allow", reason="allow-this-session (session grant)")

    # (5) ask > (6) allow
    if (p := _matches(qname, policy.ask)):
        return PermissionDecision(
            action="ask",
            reason=f"approval required by rule '{p}'",
            scope=policy.remember_default_scope,
            matched_pattern=p,
        )
    if (p := _matches(qname, policy.allow)):
        return PermissionDecision(action="allow", reason=f"allowed by rule '{p}'", matched_pattern=p)

    # (7) untrusted MCP tool with no explicit rule → ask, don't silently allow
    if source == "mcp" and policy.mcp_default_ask:
        return PermissionDecision(
            action="ask",
            reason="MCP tool (third-party server) defaults to ask",
            scope=policy.remember_default_scope,
        )

    # (8) default
    return PermissionDecision(
        action=policy.default_action, reason=f"default action ({policy.default_action})"
    )
