"""The hook runner: ordered execution, short-circuit, no-op fast path.

When no hooks are registered for an event, ``run`` returns ``HookOutcome.allow``
before any iteration — a single dict-miss in ``registry.for_event``. That keeps
the foundation at zero per-turn cost until a feature registers a hook.
"""

from __future__ import annotations

from ziro.hooks.models import HookContext, HookEvent, HookOutcome
from ziro.hooks.registry import HookRegistry


class HookRunner:
    def __init__(self, registry: HookRegistry) -> None:
        self._registry = registry

    def run(self, event: HookEvent, ctx: HookContext) -> HookOutcome:
        hooks = self._registry.for_event(event, ctx.tool_name)
        if not hooks:  # ← NO-OP FAST PATH
            return HookOutcome.allow(ctx)
        for hook in hooks:
            decision = hook.invoke(ctx)
            verb = decision.verb
            if verb == "deny":
                return HookOutcome.deny(decision)
            if verb == "interrupt":
                return HookOutcome.interrupt(decision)
            if verb == "modify":
                ctx = ctx.apply(decision)  # fold and keep going
        return HookOutcome.allow(ctx)
