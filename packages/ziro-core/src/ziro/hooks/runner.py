"""The hook runner: ordered execution, short-circuit, no-op fast path.

Order per event: native hooks (sequential, a deny or interrupt stops the chain), then every matching
Claude Code hook at once on a thread pool, merged in declaration order (any deny wins). Every decision is
filtered through ``HONORED_VERBS`` and its text capped. Nothing here raises and nothing is printed.

When no hook applies, ``run`` returns ``HookOutcome.allow`` before any thread work, so the foundation
costs nothing per turn until a feature registers a hook.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from typing import TYPE_CHECKING

from loguru import logger

from ziro.hooks.cc import _MAX_REASON, CcHookResult, cap_hook_text, cc_decision, effective_timeout
from ziro.hooks.models import HONORED_VERBS, CcHandler, HookContext, HookDecision, HookEvent, HookOutcome
from ziro.hooks.registry import BuiltHook, HookRegistry, drop_thread_hook, thread_hooks

if TYPE_CHECKING:
    from langchain_core.tools import BaseTool

_CC_POOL = ThreadPoolExecutor(max_workers=8, thread_name_prefix="ziro-hook")
_GRACE_S = 5.0  # a handler enforces its own timeout; this only stops a wedged one from hanging the turn
_warned: set[tuple[str, str, str]] = set()


def _honor(event: HookEvent, d: HookDecision, name: str) -> HookDecision:
    """Downgrade a verb the event's call site does not act on to ``allow`` (logged once per hook)."""
    honored = HONORED_VERBS.get(event, frozenset({"allow"}))
    update: dict[str, object] = {}
    if d.verb not in honored:
        key = (event.value, d.verb, name)
        if key not in _warned:
            _warned.add(key)
            logger.warning("hook {} returned {} on {}, which does not act on it; treated as allow", name, d.verb, event.value)
        update.update(verb="allow", reason="", payload=None)
    if d.context and "context" not in honored:
        update["context"] = ""
    return d.model_copy(update=update) if update else d


def _cap(d: HookDecision, name: str, ctx: HookContext, limit: int) -> HookDecision:
    """D46 cap on context and each notice, and a bound on the reason."""
    tid = ctx.config.get("thread_id")

    def cut(text: str) -> str:
        return cap_hook_text(text, hook_name=name, thread_id=tid if isinstance(tid, str) else None, limit=limit)

    return d.model_copy(update={"reason": d.reason[:_MAX_REASON], "context": cut(d.context),
                                "notices": [cut(n) for n in d.notices]})


def _fold(ctx: HookContext, d: HookDecision) -> HookContext:
    try:
        return ctx.apply(d)
    except Exception as exc:  # noqa: BLE001 - a malformed modify keeps the call as it was
        logger.debug("hook modify ignored: {}", type(exc).__name__)
        return ctx


def _handler_key(h: BuiltHook) -> tuple[object, ...]:
    c = h.spec.cc
    assert c is not None
    return (h.spec.plugin_id, c.hook_type, c.command, tuple(c.args or ()), c.url, c.server, c.tool, c.prompt)


class _Acc:
    """What the chain has gathered so far; becomes the outcome."""

    def __init__(self, ctx: HookContext) -> None:
        self.ctx = ctx
        self.texts: list[str] = []
        self.notices: list[str] = []
        self.payload: dict[str, object] = {}

    def add(self, d: HookDecision) -> None:
        if d.context:
            self.texts.append(d.context)
        self.notices.extend(d.notices)
        if d.verb == "modify" and isinstance(d.payload, dict) and "behavior" in d.payload:
            self.payload["behavior"] = d.payload["behavior"]
        elif d.verb == "allow" and isinstance(d.payload, dict):
            self.payload.update(d.payload)

    def outcome(self, d: HookDecision | None = None, by: str = "") -> HookOutcome:
        if d is None:
            out = HookOutcome.allow(self.ctx)
            out.payload = dict(self.payload) or None
        elif d.verb == "deny":
            out = HookOutcome.deny(d)
        else:
            out = HookOutcome.interrupt(d)
        if d is not None:
            out.context = self.ctx
        return out.model_copy(update={"context_text": "\n\n".join(self.texts), "notices": list(self.notices),
                                      "decided_by": by})


class HookRunner:
    def __init__(self, registry: HookRegistry, *, max_context_chars: int = 10000,
                 headless: bool = False, top_level: bool = False) -> None:
        self._registry = registry
        self.max_context_chars = max_context_chars
        self.headless = headless
        self.top_level = top_level
        # Set by the graph builder: an MCP-tools-only lookup and the F06 allow check, for `mcp_tool` hooks.
        self.tool_lookup: Callable[[str], BaseTool | None] | None = None
        self.tool_allowed: Callable[[str], bool] | None = None
        self.tool_source: Callable[[str], str] | None = None  # registry.source_of: "mcp" | "local"
        self._last_loop: asyncio.AbstractEventLoop | None = None

    # --- planning (cheap, safe on the event loop) ---

    def _plan(self, event: HookEvent, ctx: HookContext) -> tuple[list[BuiltHook], list[BuiltHook]]:
        try:
            matched = self._registry.matching(event, ctx)
            tid = ctx.config.get("thread_id")
            thread = [h for h in thread_hooks(tid) if h.spec.enabled and h.spec.event is event
                      and h.matches_ctx(ctx)] if isinstance(tid, str) else []
        except Exception as exc:  # noqa: BLE001 - matching never takes a turn down
            logger.debug("hook planning failed: {}", type(exc).__name__)
            return [], []
        native = [h for h in matched if h.spec.cc is None]
        cc: list[BuiltHook] = []
        seen: set[tuple[object, ...]] = set()
        if not self.headless:  # plugin hooks are inert headless
            for h in [*(x for x in matched if x.spec.cc is not None), *thread]:
                if (key := _handler_key(h)) not in seen:
                    seen.add(key)
                    cc.append(h)
        return native, cc

    # --- entry points ---

    def run(self, event: HookEvent, ctx: HookContext, *,
            recheck: Callable[[HookContext], str | None] | None = None) -> HookOutcome:
        """Run ``event``'s hooks on the calling thread. ``recheck`` re-evaluates permission policy on the
        final (possibly hook-modified) tool args and returns a denial reason, or ``None`` to allow."""
        native, cc = self._plan(event, ctx)
        if not native and not cc:  # NO-OP FAST PATH
            return HookOutcome.allow(ctx)
        loop = self._last_loop
        return self._execute(event, ctx, native, cc, None if loop is None or _on(loop) else loop, recheck)

    async def arun(self, event: HookEvent, ctx: HookContext, *,
                   recheck: Callable[[HookContext], str | None] | None = None) -> HookOutcome:
        native, cc = self._plan(event, ctx)
        if not native and not cc:
            return HookOutcome.allow(ctx)
        loop = self._last_loop = asyncio.get_running_loop()
        return await asyncio.to_thread(self._execute, event, ctx, native, cc, loop, recheck)

    # --- execution (worker thread) ---

    def _execute(self, event: HookEvent, ctx: HookContext, native: list[BuiltHook], cc: list[BuiltHook],
                 loop: asyncio.AbstractEventLoop | None,
                 recheck: Callable[[HookContext], str | None] | None) -> HookOutcome:
        try:
            return self._chain(event, ctx, native, cc, loop, recheck)
        except Exception as exc:  # noqa: BLE001 - the runner never raises; fail closed where the event can deny
            logger.debug("hook runner failed for {}: {}", event.value, type(exc).__name__)
            if "deny" not in HONORED_VERBS.get(event, frozenset()):
                return HookOutcome.allow(ctx)
            return HookOutcome.deny(HookDecision(verb="deny", reason="hook runner error")).model_copy(
                update={"decided_by": "runner", "context": ctx})

    def _chain(self, event: HookEvent, ctx: HookContext, native: list[BuiltHook], cc: list[BuiltHook],
               loop: asyncio.AbstractEventLoop | None,
               recheck: Callable[[HookContext], str | None] | None) -> HookOutcome:
        acc = _Acc(ctx)
        original_args = ctx.tool_args
        for hook in native:
            d = self._finish(event, hook, hook.invoke(acc.ctx), acc.ctx)
            acc.add(d)
            if d.verb in ("deny", "interrupt"):
                return acc.outcome(d, "native")
            if d.verb == "modify":
                acc.ctx = _fold(acc.ctx, d)
        if cc:
            stop = self._cc_group(event, acc, cc, loop)
            if stop is not None:
                return stop
        if recheck is not None and acc.ctx.tool_args != original_args:
            try:
                reason = recheck(acc.ctx)
            except Exception as exc:  # noqa: BLE001 - cannot re-check, cannot allow
                logger.debug("hook policy re-check failed: {}", type(exc).__name__)
                reason = "policy re-check failed"
            if reason:
                return acc.outcome(HookDecision(verb="deny", reason=reason[:_MAX_REASON]), "policy")
        return acc.outcome()

    def _finish(self, event: HookEvent, hook: BuiltHook, d: HookDecision, ctx: HookContext) -> HookDecision:
        return _cap(_honor(event, d, hook.spec.name), hook.spec.name, ctx, self.max_context_chars)

    def _cc_group(self, event: HookEvent, acc: _Acc, cc: list[BuiltHook],
                  loop: asyncio.AbstractEventLoop | None) -> HookOutcome | None:
        """Run every Claude Code hook at once, then merge in declaration order (D50). Returns the stopping
        outcome on a deny or interrupt, else folds modifies into ``acc`` and returns ``None``."""
        runtime: dict[str, object] = {**acc.ctx.runtime, "loop": loop}
        if self.tool_lookup is not None:
            runtime["tool_lookup"] = self.tool_lookup
        if self.tool_allowed is not None:
            runtime["tool_allowed"] = self.tool_allowed
        if self.tool_source is not None:
            runtime["tool_source"] = self.tool_source
        cctx = acc.ctx.model_copy(update={"runtime": runtime})
        futures = [(h, _CC_POOL.submit(h.invoke, cctx)) for h in cc]
        decisions: list[tuple[BuiltHook, HookDecision]] = []
        for hook, fut in futures:  # declaration order, whatever order they finish in
            handler = hook.spec.cc
            assert handler is not None
            try:
                d = fut.result(effective_timeout(handler) + _GRACE_S)
            except Exception as exc:  # noqa: BLE001 - incl. timeout; the thread itself cannot be cancelled
                fut.cancel()
                d = _failure(event, hook, handler, type(exc).__name__)
            d = self._finish(event, hook, d, acc.ctx)
            decisions.append((hook, d))
            if hook.spec.plugin_id and handler.once and not d.failed:
                tid = acc.ctx.config.get("thread_id")
                if isinstance(tid, str):
                    drop_thread_hook(tid, hook.spec.name)
        for _, d in decisions:
            acc.add(d)
        for verb in ("deny", "interrupt"):  # fail closed: a deny anywhere beats everything else
            for hook, d in decisions:
                if d.verb == verb:
                    return acc.outcome(d, f"plugin:{hook.spec.plugin_id}")
        for _, d in decisions:
            if d.verb == "modify":
                acc.ctx = _fold(acc.ctx, d)
        return None


def _failure(event: HookEvent, hook: BuiltHook, handler: CcHandler, error: str) -> HookDecision:
    return cc_decision(event, CcHookResult(None, error=error, hook_name=hook.spec.name, on_failure=handler.on_failure))


def _on(loop: asyncio.AbstractEventLoop) -> bool:
    try:
        return asyncio.get_running_loop() is loop
    except RuntimeError:
        return False

