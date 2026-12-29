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
  (e') preset accept_edits        → a local ``fs_write:*`` ask becomes allow
  (f) custom mode.allow           → allow (only overrides an ask)
  (g) ask_denies (dontAsk)        → a remaining ask becomes deny
"""

from __future__ import annotations

import fnmatch
from typing import Any, Mapping

from ziro.code.config import RUN_CODE_QNAME
from ziro.modes.models import ModeSpec, ModesConfig
from ziro.permissions.models import PermissionDecision, PermissionPolicy
from ziro.permissions.policy import _matches, evaluate

_PASSTHROUGH = ModeSpec(name="normal", preset="passthrough")

# A subagent's mode (F45 8.1): Claude Code's ``permissionMode`` values as ziro mode tokens. ``bypassPermissions``
# is deliberately absent, so it is ignored. Tokens run from the loosest to the strictest.
CHILD_MODE_TOKENS = {"default": "passthrough", "manual": "passthrough", "plan": "readonly",
                     "dontAsk": "dont_ask", "acceptEdits": "accept_edits", "auto": "auto"}
_LOOSE_TO_STRICT = ("auto", "accept_edits", "passthrough", "confirm", "dont_ask", "readonly")
_CHILD_SPECS = {
    "passthrough": _PASSTHROUGH,
    "readonly": ModeSpec(name="plan", preset="readonly"),
    "confirm": ModeSpec(name="confirm", preset="confirm"),
    "auto": ModeSpec(name="auto", preset="auto"),
    "accept_edits": ModeSpec(name="acceptEdits", preset="accept_edits"),
    "dont_ask": ModeSpec(name="dontAsk", preset="passthrough", ask_denies=True),
}


def mode_token(spec: ModeSpec) -> str:
    """``spec`` as the token a child inherits."""
    return "dont_ask" if spec.ask_denies else spec.preset


def child_mode_keys(parent: ModeSpec, own: str | None, *, untrusted: bool) -> dict[str, object]:
    """The child-config keys ``resolve_spec`` reads (plain JSON, so a spawn record keeps them). ``parent`` is the
    parent's RESOLVED spec: its token, and its custom ``deny``/``ask`` rules, which bind the child whatever mode
    the child runs in. Its ``allow`` list (and name) travel only when the child inherits the parent's token."""
    keys: dict[str, object] = {
        "parent_mode": mode_token(parent),
        "parent_mode_rules": {"name": parent.name, "deny": list(parent.deny), "ask": list(parent.ask),
                              "allow": list(parent.allow)}}
    if own:
        keys["child_mode"] = own
        if untrusted:
            keys["child_mode_untrusted"] = True
    return keys


def _child_spec(conf: Mapping[str, Any]) -> ModeSpec:
    parent = str(conf.get("parent_mode") or "passthrough")
    token = child_mode_token(parent, conf.get("child_mode"), trusted=not conf.get("child_mode_untrusted"))
    spec = _CHILD_SPECS[token]
    rules = conf.get("parent_mode_rules")
    if not isinstance(rules, Mapping):  # a child recorded before the rules were carried
        return spec
    inherits = token == (parent if parent in _CHILD_SPECS else "passthrough")
    return spec.model_copy(update={
        "deny": [*spec.deny, *rules.get("deny", ())], "ask": [*spec.ask, *rules.get("ask", ())],
        **({"name": str(rules.get("name") or spec.name), "allow": [*spec.allow, *rules.get("allow", ())]}
           if inherits else {})})


def child_mode_token(parent: str, own: str | None, *, trusted: bool = True) -> str:
    """The mode a child runs in. The parent's ``readonly`` pins it and the parent's ``auto`` gives it ``auto``;
    otherwise the file's ``permissionMode`` applies (an untrusted project's only when stricter), else the
    parent's. An unknown token for the parent reads as ``passthrough``."""
    parent = parent if parent in _CHILD_SPECS else "passthrough"
    token = CHILD_MODE_TOKENS.get(own or "")
    if parent in ("readonly", "auto") or token is None:
        return parent
    if not trusted and _LOOSE_TO_STRICT.index(token) < _LOOSE_TO_STRICT.index(parent):
        return parent
    return token


# A language server reads workspace source on the model's behalf, so an ``lsp:*`` call is
# never more permitted than ``read_file`` (deny > ask > allow).
_READ_QNAME = "fs:read_file"
_STRICTNESS = {"allow": 0, "ask": 1, "deny": 2}


def _names_run_code(rule: str) -> bool:
    """Whether a rule is about ``run_code``, and not one that takes in any tool at all (``*``, ``*:*``)."""
    return fnmatch.fnmatchcase(RUN_CODE_QNAME, rule) and not fnmatch.fnmatchcase("any:other", rule)


def apply_mode(policy: PermissionPolicy, mode: ModeSpec, qname: str, source: str,
               thread_grants: set[str], durable_grants: set[str],
               mutating_globs: tuple[str, ...],
               session_grants: frozenset[str] = frozenset()) -> PermissionDecision:
    """The mode-overlaid F06 verdict. An ``lsp:*`` call is the stricter of its own
    verdict and ``fs:read_file``'s, so denying file reads also denies the language
    server's view of them (every front-end, mode and subagent goes through here)."""
    if qname == RUN_CODE_QNAME:
        # A script changes nothing but through its calls, and each is judged by itself: only a rule that is about
        # `run_code` counts here. A general `ask: ["*"]` would ask twice, or for the wrong thing.
        named = {rules: [g for g in getattr(policy, rules) if _names_run_code(g)]
                 for rules in ("deny", "ask", "allow", "dangerous_default_deny")}
        policy = policy.model_copy(update={**named, "default_action": "allow"})
        mode = mode.model_copy(update={rules: [g for g in getattr(mode, rules) if _names_run_code(g)]
                                       for rules in ("deny", "ask", "allow")})
        mutating_globs = ()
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
            reason=f"read-only in {mode.name} mode" + (": use exit_plan_mode" if mode.plan_gate else ""))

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
    if mode.preset == "accept_edits" and d.action == "ask" and source == "local" and fnmatch.fnmatchcase(qname, "fs_write:*"):
        return PermissionDecision(action="allow", reason=f"{mode.name} mode")
    if _matches(qname, mode.allow) and d.action == "ask":
        return PermissionDecision(action="allow", reason=f"mode '{mode.name}' allows this")
    if mode.ask_denies and d.action == "ask":
        return PermissionDecision(action="deny", reason=f"{mode.name} mode: nobody to ask")

    return d


def resolve_mode(config: Mapping[str, Any] | None, default: str = "normal") -> str:
    from ziro.state.threads_index import thread_mode
    conf = (config or {}).get("configurable", {}) or {}
    explicit = conf.get("mode")
    if isinstance(explicit, str) and explicit:
        return explicit
    tid = conf.get("thread_id")
    return thread_mode(tid, default) if tid else default


def resolve_spec(config: Mapping[str, Any] | None, modes_config: "ModesConfig | None") -> ModeSpec:
    conf = (config or {}).get("configurable", {}) or {}
    if "scoped_skills" in conf:                          # a subagent: its own mode, never the thread's
        return _child_spec(conf)
    if modes_config is None or not modes_config.enabled:
        return _PASSTHROUGH
    return modes_config.by_name(resolve_mode(config, modes_config.start_name())) or _PASSTHROUGH
