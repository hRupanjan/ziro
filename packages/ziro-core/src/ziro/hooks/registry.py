"""The hook registry: build hook callables from config, index by event, order once.

Ordering is resolved exactly once at ``from_config`` (config-declaration order,
ties broken by ``name``), so the per-event list returned by ``for_event`` is
already ordered — the runner never sorts on the hot path. A missing event key is
a dict-miss returning ``[]`` (the no-op fast path).
"""

from __future__ import annotations

import fnmatch

from ziro.hooks.callables import build_callable
from ziro.hooks.models import (
    HookContext,
    HookDecision,
    HookEvent,
    HooksConfig,
    HookSpec,
    TOOL_EVENTS,
)


class Hook:
    """A built, ready-to-run hook: spec + bound callable."""

    __slots__ = ("spec", "_fn")

    def __init__(self, spec: HookSpec) -> None:
        self.spec = spec
        self._fn = build_callable(spec)

    def matches(self, tool_name: str | None) -> bool:
        if self.spec.event not in TOOL_EVENTS:
            return True  # non-tool events ignore the matcher
        if tool_name is None:
            return False
        return fnmatch.fnmatch(tool_name, self.spec.matcher)

    def invoke(self, ctx: HookContext) -> HookDecision:
        if self.spec.plugin_id and not self._plugin_active(ctx):
            return HookDecision.allow()  # plugin inactive for this thread → no-op
        try:
            return self._fn(ctx)
        except Exception as exc:  # a buggy hook must never crash a turn
            return HookDecision(verb=self.spec.on_error, reason=f"hook error: {exc}")

    def _plugin_active(self, ctx: HookContext) -> bool:
        try:
            from ziro.plugins.discovery import active_ids_from_configurable

            return self.spec.plugin_id in active_ids_from_configurable(ctx.config)
        except Exception:  # noqa: BLE001 — never let gating crash a turn
            return True  # fail-open: a gate error must not silently kill a hook


class HookRegistry:
    """Event → ordered list of Hook. Built once; cheap to query per turn."""

    def __init__(self, by_event: dict[HookEvent, list[Hook]]) -> None:
        self._by_event = by_event

    @classmethod
    def from_config(cls, cfg: HooksConfig) -> "HookRegistry":
        by_event: dict[HookEvent, list[Hook]] = {}
        if not cfg.enabled:
            return cls(by_event)  # empty → every event is a no-op
        # config order first, then name (deterministic tie-break)
        ordered = sorted(
            (s for s in cfg.hooks if s.enabled),
            key=lambda s: (cfg.hooks.index(s), s.name),
        )
        for spec in ordered:
            by_event.setdefault(spec.event, []).append(Hook(spec))
        return cls(by_event)

    def for_event(self, event: HookEvent, tool_name: str | None = None) -> list[Hook]:
        hooks = self._by_event.get(event)
        if not hooks:
            return []  # HOT PATH: missing key → empty
        if event in TOOL_EVENTS:
            return [h for h in hooks if h.matches(tool_name)]
        return hooks

    def is_empty(self) -> bool:
        return not self._by_event
