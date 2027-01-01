"""The hook runner: ordered execution, short-circuit, no-op fast path.

Order per event: code hooks, then deciding subscribers, then native hooks (all sequential, a deny or
interrupt stops the chain; hooks marked ``parallel`` run as one concurrent group, merged by ``merge_parallel``),
then every matching Claude Code hook at once on a thread pool, merged in declaration order (any deny wins).
Every decision is filtered through ``HONORED_VERBS`` and its text capped. Nothing here raises and nothing is
printed.

When no hook applies, ``run`` returns ``HookOutcome.allow`` before any thread work, so the foundation
costs nothing per turn until a feature registers a hook.
"""

from __future__ import annotations

import asyncio
import copy
import fnmatch
import inspect
import json
import math
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import Future, ThreadPoolExecutor, wait
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal, TypeVar

from loguru import logger

from ziro.plugins.text import clean_notice
from ziro.hooks.cc import MAX_REASON, CcHookResult, cap_hook_text, cc_decision, effective_timeout
from ziro.hooks.events import EventChannel, _in_thread, _Sub, lifecycle_event, run_coro_blocking
from ziro.hooks.models import (
    HONORED_VERBS,
    TOOL_EVENTS,
    CcHandler,
    Hook,
    HookContext,
    HookDecision,
    HookEvent,
    HookOutcome,
    coerce_decision,
)
from ziro.hooks.registry import (
    BuiltHook, HookRegistry, add_thread_hooks, drop_thread_hook, mark_skill_registered, thread_hooks, unmark_skill_registered,
)

if TYPE_CHECKING:
    from langchain_core.tools import BaseTool

    from ziro.secrets import SecretStore
    from ziro.usage import UsageListener

T = TypeVar("T")
_CC_POOL = ThreadPoolExecutor(max_workers=8, thread_name_prefix="ziro-hook")
# `fire_async` jobs get their own pool: `run` submits handler jobs to `_CC_POOL` and waits, so a job
# sitting on a `_CC_POOL` worker could starve itself of one. Four workers, so a slow InstructionsLoaded hook
# cannot hold up the resume PostModelSwitch context.
_ASYNC_POOL = ThreadPoolExecutor(max_workers=4, thread_name_prefix="ziro-hook-async")
_DEFAULT_HOOK_S = 30.0  # a parallel-step hook with no timeout of its own is given this long
_GRACE_S = 5.0  # a handler enforces its own timeout; this only stops a wedged one from hanging the turn
_warned: set[tuple[str, str, str]] = set()
# The one payload key a modify or allow may carry, per event; anything else is dropped. `hitl` only ever
# comes from an interrupt payload, and `tool_args`/`tool_result` travel in the folded context.
_PAYLOAD_KEY = {HookEvent.permission_request: "behavior", HookEvent.permission_denied: "retry",
                HookEvent.message_display: "display_content"}


@dataclass
class _Plan:
    native: list[BuiltHook]
    cc: list[BuiltHook]
    deciders: list[_Sub]
    code: list[Hook]

    def __bool__(self) -> bool:  # nothing to run: the runner's no-op fast path
        return bool(self.native or self.cc or self.deciders or self.code)


def code_hook_matches(h: Hook, ctx: HookContext) -> bool:
    """Tool events glob the qualified tool name (else the raw one); every other event ignores the matcher.
    Like a native hook, a code hook never sees a failed tool call."""
    if h.event is not ctx.event:
        return False
    if ctx.event is HookEvent.post_tool and ctx.tool_error:
        return False
    if ctx.event not in TOOL_EVENTS:
        return True
    name = ctx.qualified_name or ctx.tool_name
    return name is not None and fnmatch.fnmatch(name, h.matcher)


def run_code_hook(h: Hook, ctx: HookContext) -> HookDecision:
    """Run one code hook. An exception or timeout is ``h.on_error``, never an escape."""
    assert h.fn is not None
    fn = h.fn

    # a hook that outlives its timeout keeps running on its thread; give it a copy so it cannot change the live args
    hctx = ctx.model_copy(update={"tool_args": copy.deepcopy(ctx.tool_args)})

    def call() -> object:
        ret = fn(hctx)
        return run_coro_blocking(ret, h.timeout_s) if inspect.isawaitable(ret) else ret

    try:
        return coerce_decision(call() if h.timeout_s is None else _in_thread(call, h.timeout_s))
    except (Exception, asyncio.CancelledError) as exc:  # noqa: BLE001 - a broken guard is not consent when on_error is deny
        return HookDecision(verb=h.on_error, reason=f"hook error: {str(exc) or type(exc).__name__}", failed=True)


def _publish(event: HookEvent, ctx: HookContext, out: HookOutcome) -> HookOutcome:
    """Hand the finished event to the channel's observers. Never raises, never blocks."""
    chan = ctx.channel
    try:
        if isinstance(chan, EventChannel) and chan.wants(event):
            chan.publish(lifecycle_event(event, ctx, out))
    except Exception as exc:  # noqa: BLE001 - observers never take a turn down
        logger.debug("event publication failed: {}", type(exc).__name__)
    return out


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
        # the text is cleaned once, here, before the REPL, the TUI, the log or the model sees it: ESC
        # sequences (a terminal reset, an OSC title), bidi overrides and other control characters go
        return cap_hook_text(clean_notice(text), hook_name=name, thread_id=tid if isinstance(tid, str) else None,
                             limit=limit)

    return d.model_copy(update={"reason": clean_notice(d.reason)[:MAX_REASON], "context": cut(d.context),
                                "notices": [cut(n) for n in d.notices]})


def _fold(ctx: HookContext, d: HookDecision) -> HookContext:
    try:
        return ctx.apply(d)
    except Exception as exc:  # noqa: BLE001 - a malformed modify keeps the call as it was
        logger.debug("hook modify ignored: {}", type(exc).__name__)
        return ctx


def parallel_plan(items: Sequence[T], is_parallel: Callable[[T], bool]) -> list[list[T]]:
    """Unmarked items stay one-element steps; every marked item joins one step at the first marked item's position."""
    steps: list[list[T]] = []
    group: list[T] | None = None
    for item in items:
        if not is_parallel(item):
            steps.append([item])
        elif group is None:
            group = [item]
            steps.append(group)
        else:
            group.append(item)
    return steps


def merge_parallel(decisions: Sequence[HookDecision]) -> HookDecision:
    """One decision for a concurrent group, in declaration order: the first deny, else the first interrupt, else
    the last modify (not folded with earlier ones), else allow. Contexts and notices concatenate."""
    chosen = next((d for verb in ("deny", "interrupt") for d in decisions if d.verb == verb), None)
    if chosen is None:
        mods = [d for d in decisions if d.verb == "modify"]
        chosen = mods[-1] if mods else HookDecision()
    return chosen.model_copy(update={
        "context": "\n\n".join(d.context for d in decisions if d.context),
        "notices": [n for d in decisions for n in d.notices],
        "failed": any(d.failed for d in decisions)})


def _handler_key(h: BuiltHook) -> tuple[object, ...]:
    c = h.spec.cc
    assert c is not None
    return (h.spec.plugin_id, c.hook_type, c.command, tuple(c.args or ()), c.url, c.server, c.tool, c.prompt,
            c.on_failure, c.shell, c.if_rule, tuple(sorted(c.headers.items())),
            json.dumps(c.input, sort_keys=True, default=str))


class _Acc:
    """What the chain has gathered so far; becomes the outcome."""

    def __init__(self, event: HookEvent, ctx: HookContext) -> None:
        self.event = event
        # deny and interrupt hand back what the policy saw; a hook may also mutate ctx.tool_args in place
        self.original = ctx.model_copy(update={"tool_args": copy.deepcopy(ctx.tool_args)})
        self.ctx = ctx
        self.texts: list[str] = []
        self.notices: list[str] = []
        self.payload: dict[str, object] = {}

    def add(self, d: HookDecision) -> None:
        if d.context:
            self.texts.append(d.context)
        self.notices.extend(d.notices)
        key = _PAYLOAD_KEY.get(self.event)
        if d.verb in ("allow", "modify") and key and isinstance(d.payload, dict) and key in d.payload:
            self.payload[key] = d.payload[key]

    def outcome(self, d: HookDecision | None = None, by: str = "") -> HookOutcome:
        if d is None:
            out = HookOutcome.allow(self.ctx)
            out.payload = dict(self.payload) or None
        elif d.verb == "deny":
            out = HookOutcome.deny(d)
        else:
            out = HookOutcome.interrupt(d)
        if d is not None:
            out.context = self.original
        return out.model_copy(update={"context_text": "\n\n".join(self.texts), "notices": list(self.notices),
                                      "decided_by": by})


class HookRunner:
    def __init__(self, registry: HookRegistry, *, code_hooks: Sequence[Hook] = (), max_context_chars: int = 10000,
                 headless: bool = False, top_level: bool = False) -> None:
        self._registry = registry
        self._code_hooks = tuple(code_hooks)
        self.max_context_chars = max_context_chars
        self.headless = headless
        self.top_level = top_level
        # Set by the graph builder: an MCP-tools-only lookup and the F06 allow check, for `mcp_tool` hooks.
        self.tool_lookup: Callable[[str], BaseTool | None] | None = None
        self.tool_allowed: Callable[[str], bool] | None = None
        self.tool_source: Callable[[str], str] | None = None  # registry.source_of: "mcp" | "local"
        self.secret_store: SecretStore | None = None  # the agent's store, for a prompt hook's LLM (F57)
        self.on_usage: UsageListener | None = None
        self._last_loop: asyncio.AbstractEventLoop | None = None
        # Per-thread SessionStart state of `HooksContextProvider`. It lives here, not on the provider, because the
        # runner is the session's and the provider is rebuilt with the graph (`/model`, effort, plugin toggles).
        # shortcut: unbounded, keyed by thread id (tiny entries), bound if sessions get long-lived
        self.session_text: dict[str, str] = {}
        self.pending_session: dict[str, tuple[str, str]] = {}  # (source, text) of a refused turn

    @property
    def code_hooks(self) -> tuple[Hook, ...]:
        """The host's own hooks; a child's runner is built from the root's (8.2)."""
        return self._code_hooks

    def adopt_session(self, prev: "HookRunner | None") -> None:
        """Carry the thread SessionStart state over from the runner this one replaces (a graph rebuild)."""
        if prev is not None:
            self.session_text, self.pending_session = prev.session_text, prev.pending_session

    def register_skill_hooks(self, configurable: Mapping[str, object], *, skill_id: str | None = None,
                             command_name: str | None = None, plugin_id: str | None = None) -> int:
        """Register a plugin skill's frontmatter hooks for this thread the first time it runs (D35). Only the
        top-level runner does, never headless; trust, activation and strict mode are checked by
        ``plugin_skill_hook_specs``. Returns how many hooks were added; never raises."""
        thread = configurable.get("thread_id")
        if not self.top_level or self.headless or not isinstance(thread, str) or not thread:
            return 0
        try:
            from ziro.plugins.discovery import active_ids_from_configurable, plugin_skill_hook_specs

            found = plugin_skill_hook_specs(
                skill_id=skill_id, command_name=command_name, plugin_id=plugin_id,
                active_ids=active_ids_from_configurable(dict(configurable)), headless=self.headless)
            if found is None or not found[1]:
                return 0
            key, specs = found
            if not mark_skill_registered(thread, key):
                return 0
            added = 0
            try:
                added = add_thread_hooks(thread, specs)
            finally:
                if not added:  # nothing was added: leave the skill free to retry
                    unmark_skill_registered(thread, key)
            return added
        except Exception as exc:  # noqa: BLE001 - registering never takes a turn down
            logger.debug("skill hook registration failed: {}", type(exc).__name__)
            return 0

    # --- planning (cheap, safe on the event loop) ---

    def _plan(self, event: HookEvent, ctx: HookContext) -> _Plan | None:
        """The hooks and deciding subscribers to run, or ``None`` when matching itself failed."""
        try:
            code = [h for h in self._code_hooks if code_hook_matches(h, ctx)]
            matched = self._registry.matching(event, ctx)
            tid = ctx.config.get("thread_id")
            thread = [h for h in thread_hooks(tid) if h.spec.enabled and h.spec.event is event
                      and h.matches_ctx(ctx)] if isinstance(tid, str) else []
            chan = ctx.channel
            deciders = chan.deciders(event, ctx) if isinstance(chan, EventChannel) else []
        except Exception as exc:  # noqa: BLE001 - matching never takes a turn down
            logger.debug("hook planning failed: {}", type(exc).__name__)
            return None
        native = [h for h in matched if h.spec.cc is None]
        cc: list[BuiltHook] = []
        seen: set[tuple[object, ...]] = set()
        if not self.headless:  # plugin hooks are inert headless
            for h in [*(x for x in matched if x.spec.cc is not None), *thread]:
                if (key := _handler_key(h)) not in seen:
                    seen.add(key)
                    cc.append(h)
        return _Plan(native, cc, deciders, code)

    # --- entry points ---

    def run(self, event: HookEvent, ctx: HookContext, *,
            recheck: Callable[[HookContext], str | None] | None = None) -> HookOutcome:
        """Run ``event``'s hooks on the calling thread. ``recheck`` re-evaluates permission policy on the
        final (possibly hook-modified) tool args and returns a denial reason, or ``None`` to allow."""
        return _publish(event, ctx, self._run(event, ctx, recheck))

    async def arun(self, event: HookEvent, ctx: HookContext, *,
                   recheck: Callable[[HookContext], str | None] | None = None) -> HookOutcome:
        return _publish(event, ctx, await self._arun(event, ctx, recheck))

    def fire_async(self, event: HookEvent, ctx: HookContext, on_done: Callable[[HookOutcome], None] | None = None) -> None:
        """Run ``event``'s hooks on a worker thread and return at once; ``on_done`` gets the outcome there.
        Every failure is logged, never raised."""
        def job() -> None:
            try:
                out = self.run(event, ctx)
                if on_done is not None:
                    on_done(out)
            except Exception as exc:  # noqa: BLE001 - a fire-and-forget hook never takes anything down
                logger.debug("async hook {} failed: {}", event.value, type(exc).__name__)

        try:
            _ASYNC_POOL.submit(job)
        except Exception as exc:  # noqa: BLE001 - e.g. the pool is shut down at interpreter exit
            logger.debug("async hook {} not started: {}", event.value, type(exc).__name__)

    def _run(self, event: HookEvent, ctx: HookContext, recheck: Callable[[HookContext], str | None] | None) -> HookOutcome:
        plan = self._plan(event, ctx)
        if plan is None:
            return _runner_error(event, ctx)
        if not plan:  # NO-OP FAST PATH
            return HookOutcome.allow(ctx)
        loop = self._last_loop
        return self._execute(event, ctx, plan, None if loop is None or _on(loop) else loop, recheck,
                             threading.Event())

    async def _arun(self, event: HookEvent, ctx: HookContext,
                    recheck: Callable[[HookContext], str | None] | None) -> HookOutcome:
        plan = self._plan(event, ctx)
        if plan is None:
            return _runner_error(event, ctx)
        if not plan:
            return HookOutcome.allow(ctx)
        loop = self._last_loop = asyncio.get_running_loop()
        cancel = threading.Event()
        try:
            return await asyncio.to_thread(self._execute, event, ctx, plan, loop, recheck, cancel)
        except asyncio.CancelledError:  # a user abort: running command hooks are killed, not left to time out
            cancel.set()
            raise

    # --- execution (worker thread) ---

    def _execute(self, event: HookEvent, ctx: HookContext, plan: _Plan, loop: asyncio.AbstractEventLoop | None,
                 recheck: Callable[[HookContext], str | None] | None, cancel: threading.Event) -> HookOutcome:
        try:
            return self._chain(event, ctx, plan, loop, recheck, cancel)
        except Exception as exc:  # noqa: BLE001 - the runner never raises; fail closed where the event can deny
            logger.debug("hook runner failed for {}: {}", event.value, type(exc).__name__)
            return _runner_error(event, ctx)

    def _chain(self, event: HookEvent, ctx: HookContext, plan: _Plan, loop: asyncio.AbstractEventLoop | None,
               recheck: Callable[[HookContext], str | None] | None, cancel: threading.Event) -> HookOutcome:
        acc = _Acc(event, ctx)
        native, cc = plan.native, plan.cc
        stop: tuple[HookDecision, str] | None = None
        stop = self._segment(event, acc, plan.code, lambda h: h.parallel, run_code_hook,  # the host's own hooks go first (D30)
                             lambda h: h.name, lambda h: h.on_error, "code", cancel)
        chan = ctx.channel
        if isinstance(chan, EventChannel) and stop is None:
            for sub in plan.deciders:  # same rules as a hook: honored verbs, capped text, deny/interrupt stop the chain
                d = self._finish(event, sub.name, chan.decide(sub, lifecycle_event(event, acc.ctx, None)), acc.ctx)
                acc.add(d)
                if d.verb in ("deny", "interrupt"):
                    stop = (d, "subscriber")
                    break
                if d.verb == "modify":
                    acc.ctx = _fold(acc.ctx, d)
        if stop is None:
            stop = self._segment(event, acc, native, lambda h: h.spec.parallel, lambda h, c: h.invoke(c),
                                 lambda h: h.spec.name, lambda h: h.spec.on_error, "native", cancel)
        if stop is None and cc and not cancel.is_set():
            stop = self._cc_group(event, acc, cc, loop, cancel)
        if stop is not None and stop[0].verb == "deny":
            return acc.outcome(*stop)
        # an interrupt is rechecked too: the human approves the call the policy saw, not a folded modify
        if recheck is not None and acc.ctx.tool_args != acc.original.tool_args:
            try:
                reason = recheck(acc.ctx)
            except Exception as exc:  # noqa: BLE001 - cannot re-check, cannot allow
                logger.debug("hook policy re-check failed: {}", type(exc).__name__)
                reason = "policy re-check failed"
            if reason:
                return acc.outcome(HookDecision(verb="deny", reason=reason[:MAX_REASON]), "policy")
        return acc.outcome(*stop) if stop is not None else acc.outcome()

    def _segment(self, event: HookEvent, acc: _Acc, items: Sequence[T], is_parallel: Callable[[T], bool],
                 call: Callable[[T, HookContext], HookDecision], name_of: Callable[[T], str],
                 on_error_of: Callable[[T], Literal["allow", "deny"]], by: str,
                 cancel: threading.Event) -> tuple[HookDecision, str] | None:
        """Walk one chain segment step by step (D100). A one-element step is one sequential hook; a multi-element
        step runs concurrently on the shared pool and enters the chain as one merged decision."""
        for step in parallel_plan(items, is_parallel):
            if cancel.is_set():  # an aborted turn starts nothing new
                return None
            if len(step) == 1:
                d = self._finish(event, name_of(step[0]), call(step[0], acc.ctx), acc.ctx)
                acc.add(d)
            else:
                decisions = self._parallel_step(event, acc.ctx, step, call, name_of, on_error_of, cancel)
                for one in decisions:
                    acc.add(one)
                d = merge_parallel(decisions)
            if d.verb in ("deny", "interrupt"):
                return d, by
            if d.verb == "modify":
                acc.ctx = _fold(acc.ctx, d)
        return None

    def _parallel_step(self, event: HookEvent, ctx: HookContext, step: list[T],
                       call: Callable[[T, HookContext], HookDecision], name_of: Callable[[T], str],
                       on_error_of: Callable[[T], Literal["allow", "deny"]],
                       cancel: threading.Event) -> list[HookDecision]:
        dead = threading.Event()  # set when the group outlives its deadline, so native shell hooks kill their process
        runtime = {**ctx.runtime, "cancelled": lambda: dead.is_set() or cancel.is_set()}
        group_start = [time.monotonic()]  # one clock for the group; shortcut: queueing behind a full pool (8) counts against it
        jobs: list[tuple[T, Future[HookDecision]]] = []
        for h in step:  # each hook gets its own tool_args: one hook mutating in place must not race another
            hctx = ctx.model_copy(update={"tool_args": copy.deepcopy(ctx.tool_args), "runtime": runtime})
            jobs.append((h, _CC_POOL.submit(call, h, hctx)))
        limit = max(_own_timeout(h) for h in step) + _GRACE_S
        decisions: list[HookDecision] = []
        for h, fut in jobs:  # declaration order, whatever order they finish in
            try:
                d = _await(fut, group_start, limit, cancel)
            except Exception as exc:  # noqa: BLE001 - a hook that blew up, timed out or was cancelled is its on_error, never an escape
                dead.set()
                d = HookDecision(verb=on_error_of(h), reason=f"hook error: {type(exc).__name__}", failed=True)
            decisions.append(self._finish(event, name_of(h), d, ctx))
        return decisions

    def _finish(self, event: HookEvent, name: str, d: HookDecision, ctx: HookContext) -> HookDecision:
        return _cap(_honor(event, d, name), name, ctx, self.max_context_chars)

    def _cc_group(self, event: HookEvent, acc: _Acc, cc: list[BuiltHook], loop: asyncio.AbstractEventLoop | None,
                  cancel: threading.Event) -> tuple[HookDecision, str] | None:
        """Run every Claude Code hook at once, then merge in declaration order (D50). Returns the stopping
        decision and who made it on a deny or interrupt, else folds modifies into ``acc`` and returns ``None``."""
        runtime: dict[str, object] = {**acc.ctx.runtime, "loop": loop}
        if self.tool_lookup is not None:
            runtime["tool_lookup"] = self.tool_lookup
        if self.tool_allowed is not None:
            runtime["tool_allowed"] = self.tool_allowed
        if self.tool_source is not None:
            runtime["tool_source"] = self.tool_source
        if self.secret_store is not None:
            runtime["secret_store"] = self.secret_store
        if self.on_usage is not None:
            runtime["on_usage"] = self.on_usage
        jobs: list[tuple[BuiltHook, Future[HookDecision], list[float], threading.Event]] = []
        for h in cc:
            mine = threading.Event()  # set when this hook outlives its grace
            started: list[float] = []
            cctx = acc.ctx.model_copy(update={"runtime": {
                **runtime, "cancelled": lambda mine=mine: mine.is_set() or cancel.is_set()}})
            jobs.append((h, _CC_POOL.submit(_timed, _invoke, h, cctx, started), started, mine))
        decisions: list[tuple[BuiltHook, HookDecision]] = []
        for hook, fut, started, mine in jobs:  # declaration order, whatever order they finish in
            handler = hook.spec.cc
            assert handler is not None
            try:
                d = _await(fut, started, effective_timeout(handler) + _GRACE_S, cancel)
            except Exception as exc:  # noqa: BLE001 - incl. timeout; a running thread cannot be cancelled
                mine.set()  # but a command hook's process tree can be killed
                d = _failure(event, hook, handler, type(exc).__name__)
            d = self._finish(event, hook.spec.name, d, acc.ctx)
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
                    return d, f"plugin:{hook.spec.plugin_id or ''}"
        for _, d in decisions:
            if d.verb == "modify":
                acc.ctx = _fold(acc.ctx, d)
        return None


def _own_timeout(h: object) -> float:
    """The time a parallel-step hook (native ``.spec`` or code ``Hook``) allows itself, a default when it has none."""
    t = getattr(getattr(h, "spec", h), "timeout_s", None)
    return float(t) if t is not None else _DEFAULT_HOOK_S


def _invoke(hook: BuiltHook, ctx: HookContext) -> HookDecision:
    return hook.invoke(ctx)


def _timed(call: Callable[[T, HookContext], HookDecision], item: T, ctx: HookContext,
           started: list[float]) -> HookDecision:
    started.append(time.monotonic())  # the grace clock starts here, not at submit (the pool may queue it)
    return call(item, ctx)


def _await(fut: Future[HookDecision], started: list[float], limit: float, cancel: threading.Event) -> HookDecision:
    while not fut.done():
        if cancel.is_set() or (started and time.monotonic() - started[0] > limit):
            raise TimeoutError
        wait([fut], timeout=0.1)
    return fut.result()


def _runner_error(event: HookEvent, ctx: HookContext) -> HookOutcome:
    """The runner itself failed: deny where the event can, so a broken guard never reads as consent."""
    if "deny" not in HONORED_VERBS.get(event, frozenset()):
        return HookOutcome.allow(ctx)
    return HookOutcome.deny(HookDecision(verb="deny", reason="hook runner error")).model_copy(
        update={"decided_by": "runner", "context": ctx})


def _failure(event: HookEvent, hook: BuiltHook, handler: CcHandler, error: str) -> HookDecision:
    return cc_decision(event, CcHookResult(None, error=error, hook_name=hook.spec.name, on_failure=handler.on_failure))


def _on(loop: asyncio.AbstractEventLoop) -> bool:
    try:
        return asyncio.get_running_loop() is loop
    except RuntimeError:
        return False

