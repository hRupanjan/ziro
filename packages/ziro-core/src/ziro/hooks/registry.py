"""The hook registry: build hook callables from config, index by event, order once.

Ordering is resolved exactly once at ``from_config`` (config-declaration order,
ties broken by ``name``), so the per-event list returned by ``for_event`` is
already ordered — the runner never sorts on the hot path. A missing event key is
a dict-miss returning ``[]`` (the no-op fast path).
"""

from __future__ import annotations

import fnmatch
import threading
from collections.abc import Sequence

from ziro.hooks.callables import build_callable
from ziro.hooks.cc import cc_hook_matches
from ziro.hooks.models import (
    HookContext,
    HookDecision,
    HookEvent,
    HooksConfig,
    HookSpec,
    TOOL_EVENTS,
)


class BuiltHook:
    """A built, ready-to-run hook: spec + bound callable."""

    __slots__ = ("spec", "_fn")

    def __init__(self, spec: HookSpec) -> None:
        self.spec = spec
        self._fn = build_callable(spec)

    def matches(self, tool_name: str | None, qualified_name: str | None = None, bare_name: str | None = None) -> bool:
        """The matcher globs the called name, the qualified name and the tool's own bare name; any one is enough,
        so a hook on ``search`` still fires for a tool offered as ``gh_search``."""
        if self.spec.event not in TOOL_EVENTS:
            return True  # non-tool events ignore the matcher
        return any(n is not None and fnmatch.fnmatch(n, self.spec.matcher)
                   for n in (tool_name, qualified_name, bare_name))

    def matches_ctx(self, ctx: HookContext) -> bool:
        """Does this hook apply to the event in ``ctx``? A native hook never sees a failed tool call."""
        if self.spec.cc is not None:
            return cc_hook_matches(self.spec, ctx)
        if ctx.event is HookEvent.post_tool and ctx.tool_error:
            return False
        return self.matches(ctx.tool_name, ctx.qualified_name, ctx.bare_name)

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

    def __init__(self, by_event: dict[HookEvent, list[BuiltHook]]) -> None:
        self._by_event = by_event

    @classmethod
    def from_config(cls, cfg: HooksConfig) -> "HookRegistry":
        by_event: dict[HookEvent, list[BuiltHook]] = {}
        if not cfg.enabled:
            return cls(by_event)  # empty → every event is a no-op
        # config order first, then name (deterministic tie-break)
        ordered = sorted(
            (s for s in cfg.hooks if s.enabled),
            key=lambda s: (cfg.hooks.index(s), s.name),
        )
        for spec in ordered:
            by_event.setdefault(spec.event, []).append(BuiltHook(spec))
        return cls(by_event)

    def for_event(self, event: HookEvent, tool_name: str | None = None) -> list[BuiltHook]:
        hooks = self._by_event.get(event)
        if not hooks:
            return []  # HOT PATH: missing key → empty
        if event in TOOL_EVENTS:
            return [h for h in hooks if h.matches(tool_name)]
        return hooks

    def matching(self, event: HookEvent, ctx: HookContext) -> list[BuiltHook]:
        """The ordered hooks for ``event`` that apply to ``ctx`` (native and Claude Code alike)."""
        return [h for h in self._by_event.get(event) or () if h.matches_ctx(ctx)]

    def is_empty(self) -> bool:
        return not self._by_event


# Thread-scoped hooks (skill hooks, D35). Process-wide so a /model rebuild keeps them.
# shortcut: never pruned per thread, a few small objects per thread, upgrade if a host runs unbounded threads.
_LOCK = threading.Lock()
_THREAD_HOOKS: dict[str, dict[str, BuiltHook]] = {}
_THREAD_SKILLS: dict[str, set[str]] = {}


def add_thread_hooks(thread_id: str, specs: Sequence[HookSpec]) -> int:
    """Add hooks to a thread by ``spec.name``; a name already present is kept. Returns how many were added."""
    added = 0
    with _LOCK:
        mine = _THREAD_HOOKS.setdefault(thread_id, {})
        for spec in specs:
            if spec.name not in mine:
                mine[spec.name] = BuiltHook(spec)
                added += 1
    return added


def thread_hooks(thread_id: str) -> list[BuiltHook]:
    with _LOCK:
        return list(_THREAD_HOOKS.get(thread_id, {}).values())


def drop_thread_hook(thread_id: str, name: str) -> None:
    with _LOCK:
        _THREAD_HOOKS.get(thread_id, {}).pop(name, None)


def mark_skill_registered(thread_id: str, skill_key: str) -> bool:
    """``True`` the first time a skill registers for a thread."""
    with _LOCK:
        seen = _THREAD_SKILLS.setdefault(thread_id, set())
        first = skill_key not in seen
        seen.add(skill_key)
    return first


def unmark_skill_registered(thread_id: str, skill_key: str) -> None:
    """Forget a mark whose hooks never got added, so the skill can register again."""
    with _LOCK:
        _THREAD_SKILLS.get(thread_id, set()).discard(skill_key)


# Text a hook produced between turns (PostModelSwitch), delivered with the next turn's hook context.
# shortcut: a thread that never takes another turn keeps its small entry, upgrade if hosts run unbounded threads.
_PENDING_CONTEXT: dict[str, list[str]] = {}


MAX_PENDING_CONTEXT = 5  # queued texts per thread between turns; the oldest go first


def add_pending_context(thread_id: str, text: str) -> None:
    if text:
        with _LOCK:
            queue = _PENDING_CONTEXT.setdefault(thread_id, [])
            queue.append(text)
            del queue[:-MAX_PENDING_CONTEXT]


def pop_pending_context(thread_id: str) -> str:
    """The thread's queued texts joined by a blank line; the queue is cleared."""
    with _LOCK:
        return "\n\n".join(_PENDING_CONTEXT.pop(thread_id, []))


def forget_thread(thread_id: str) -> None:
    """Drop what hooks hold for a thread the user left with `/clear` (D96): its skill hooks, their
    registration marks and the text queued for its next turn. The thread itself stays resumable."""
    with _LOCK:
        _THREAD_HOOKS.pop(thread_id, None)
        _THREAD_SKILLS.pop(thread_id, None)
        _PENDING_CONTEXT.pop(thread_id, None)
