"""Generic per-mode permission overlay wrapping the pure F06 ``evaluate()``.

``evaluate()`` (``policy.py``) stays untouched — this module layers a mode's
preset behavior (readonly/confirm/auto) and custom deny/ask/allow globs on top
of its verdict. Precedence (security-critical, do not reorder):

  (a) custom mode.deny            → hard deny
  (b) preset readonly + mutating  → deny (above grants/evaluate entirely)
  ---- evaluate() runs here ----
  (c) custom mode.ask             → ask (unless evaluate already denied)
  (d) preset confirm + mutating + evaluate()==allow → ask
  (e) preset auto                 → lifts dangerous_default_deny + ask,
                                     but keeps an explicit ``policy.deny`` match
  (f) custom mode.allow           → allow (only overrides an ask)
"""

from __future__ import annotations

import fnmatch
from typing import Any, Mapping

from ziro.modes.models import ModeSpec, ModesConfig
from ziro.permissions.models import PermissionDecision, PermissionPolicy
from ziro.permissions.policy import _matches, evaluate

_PASSTHROUGH = ModeSpec(name="normal", preset="passthrough")


# A language server reads workspace source on the model's behalf, so an ``lsp:*`` call is
# never more permitted than ``read_file`` (deny > ask > allow).
_READ_QNAME = "fs:read_file"
_STRICTNESS = {"allow": 0, "ask": 1, "deny": 2}


def apply_mode(policy: PermissionPolicy, mode: ModeSpec, qname: str, source: str,
               thread_grants: set[str], durable_grants: set[str],
               mutating_globs: tuple[str, ...],
               session_grants: frozenset[str] = frozenset()) -> PermissionDecision:
    """The mode-overlaid F06 verdict. An ``lsp:*`` call is the stricter of its own
    verdict and ``fs:read_file``'s, so denying file reads also denies the language
    server's view of them (every front-end, mode and subagent goes through here)."""
    own = _apply_mode(policy, mode, qname, source, thread_grants, durable_grants, mutating_globs, session_grants)
    if not qname.startswith("lsp:") or own.action == "deny":
        return own
    read = _apply_mode(policy, mode, _READ_QNAME, "local", thread_grants, durable_grants, mutating_globs, session_grants)
    if read.action == "ask" and (qname in thread_grants or qname in durable_grants or qname in session_grants):
        return own  # the user already approved this very tool
    if _STRICTNESS[read.action] > _STRICTNESS[own.action]:
        return PermissionDecision(action=read.action, reason=f"{read.reason} (file reads: {_READ_QNAME})",
                                  scope=read.scope, matched_pattern=read.matched_pattern)
    return own


def _apply_mode(policy: PermissionPolicy, mode: ModeSpec, qname: str, source: str,
                thread_grants: set[str], durable_grants: set[str],
                mutating_globs: tuple[str, ...],
                session_grants: frozenset[str] = frozenset()) -> PermissionDecision:
    mutating = any(fnmatch.fnmatchcase(qname, g) for g in mutating_globs)

    if _matches(qname, mode.deny):
        return PermissionDecision(action="deny", reason=f"mode '{mode.name}' denies this")
    if mode.preset == "readonly" and mutating:
        return PermissionDecision(action="deny",
            reason=f"read-only in {mode.name} mode: use exit_plan_mode")

    d = evaluate(policy, qname, source, thread_grants, durable_grants, session_grants=session_grants)

    if _matches(qname, mode.ask) and d.action != "deny":
        return PermissionDecision(action="ask", reason=f"mode '{mode.name}' asks",
                                  scope=policy.remember_default_scope)
    if mode.preset == "confirm" and mutating and d.action == "allow":
        return PermissionDecision(action="ask", reason=f"{mode.name} mode: confirm mutation",
                                  scope=policy.remember_default_scope)
    if mode.preset == "auto":
        explicit_deny = d.action == "deny" and _matches(qname, policy.deny) is not None
        if not explicit_deny and (mutating or d.action == "ask"):
            return PermissionDecision(action="allow", reason=f"{mode.name} mode")
    if _matches(qname, mode.allow) and d.action == "ask":
        return PermissionDecision(action="allow", reason=f"mode '{mode.name}' allows this")

    return d


def resolve_mode(config: Mapping[str, Any] | None) -> str:
    from ziro.state.threads_index import thread_mode
    conf = (config or {}).get("configurable", {}) or {}
    explicit = conf.get("mode")
    if isinstance(explicit, str) and explicit:
        return explicit
    tid = conf.get("thread_id")
    return thread_mode(tid) if tid else "normal"


def resolve_spec(config: Mapping[str, Any] | None, modes_config: "ModesConfig | None") -> ModeSpec:
    conf = (config or {}).get("configurable", {}) or {}
    if "scoped_skills" in conf:                          # subagent → no overlay
        return _PASSTHROUGH
    if modes_config is None or not modes_config.enabled:
        return _PASSTHROUGH
    return modes_config.by_name(resolve_mode(config)) or _PASSTHROUGH
