"""Permission as a F01 ``pre_tool`` hook (the plan-01 integration contract).

This factory builds a callable matching the F01 hook protocol
(``HookContext -> HookDecision``). It maps a :class:`PermissionDecision` onto the
F01 ``allow | deny | interrupt`` verbs.

NOTE on the ``ask`` path: the F01 ``HookRunner`` *degrades* an ``interrupt`` verb
to a deny-notice (it cannot itself call LangGraph ``interrupt()`` — that must
happen from inside the node, on the resumable code path). So for the real
HITL-approval flow, ``dynamic_tool_node`` runs the gate **inline** (see
``ziro/graph/tool_call.py``) and raises the shared F02 interrupt directly. This hook is
provided for callers that register permission purely as a deny/allow ``pre_tool``
hook (Phase 3 parity) where the interrupt is acceptably degraded.

The hook keys on the resolved qualified name placed on the context by the node
(``ctx.tool_args['__qualified_name__']``) when present, falling back to
``ctx.tool_name``.
"""

from __future__ import annotations

from ziro.permissions.gate import redact_args
from ziro.permissions.models import PermissionRequest
from ziro.permissions.store import load_durable_grants, load_session_grants, session_of


def make_permission_pre_tool_hook(policy, store):
    """Return a ``pre_tool`` hook callable (F01 protocol)."""
    from ziro.hooks.models import HookDecision

    def pre_tool(ctx):
        args = dict(ctx.tool_args or {})
        qname = args.pop("__qualified_name__", None) or ctx.tool_name or ""
        source = args.pop("__source__", "local")
        cfg = ctx.config or {}
        user_id = cfg.get("user_id") or "default"
        agent_id = cfg.get("agent_id") or "default"
        thread = set((ctx.state or {}).get("tool_permissions", []))
        durable = load_durable_grants(store, user_id, agent_id) if store is not None else set()
        session_id = session_of(cfg)
        session = load_session_grants(store, session_id) if store is not None and session_id else set()

        from ziro.permissions.mode import apply_mode, resolve_spec

        # The pre_tool hook has no modes_config handle → passthrough unless the node
        # gate already applied the overlay (the node is the authoritative overlay
        # site — see ziro/graph/tool_call.py). This hook keeps deny/allow parity for
        # callers that use it standalone (Phase 3 parity, see module docstring).
        # WARNING: this hook is currently unregistered (dead). If you ever wire it
        # as a real pre_tool hook, thread modes_config through here first — a
        # passthrough spec re-denies/re-asks exactly what the node's auto/plan mode
        # just lifted, silently breaking auto and plan modes.
        spec = resolve_spec({"configurable": cfg}, None)
        d = apply_mode(policy, spec, qname, source, thread, durable, ("fs_write:*", "shell:*"),
                       frozenset(session))
        if d.action == "allow":
            return HookDecision(verb="allow", reason=d.reason)
        if d.action == "deny":
            return HookDecision(verb="deny", reason=d.reason)
        # ask → hand off (degraded to a notice by the runner; the inline node gate
        # raises the real interrupt).
        req = PermissionRequest(
            qualified_name=qname,
            namespace=qname.split(":", 1)[0] if ":" in qname else "",
            source=source if source in ("local", "mcp") else "local",
            args_preview=redact_args(args),
        )
        return HookDecision(verb="interrupt", reason=d.reason, payload=req.model_dump())

    return pre_tool
