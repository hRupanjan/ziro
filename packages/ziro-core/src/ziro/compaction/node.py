"""The compaction node + boundary-safe split logic (the safety core).

Runs at turn entry (between ``input_guard`` and ``agent``) and after any tool
round that pushed the request over the trigger (``tools`` → ``compaction`` →
``agent``, routed by ``needs_compaction``), so one long coding turn can compact
its own earlier rounds instead of overflowing the window. It token-counts
the *whole request* (system + running summary + bound schemas + messages); if
under ``trigger_tokens`` it is a near-free no-op. If over, it picks a clean split,
summarizes the dropped span into the running summary, and emits ``RemoveMessage``
for the dropped IDs — shrinking the persisted checkpoint too. The latest human
message (the request in progress) is pinned and never dropped.

It only runs when no tool call is pending (the last message is a human turn, a
completed assistant turn, or a tool result), and the cut is snapped so no
``ToolMessage`` is ever orphaned from its parent.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import TYPE_CHECKING

from langchain_core.messages import BaseMessage, RemoveMessage
from langchain_core.runnables import RunnableConfig
from loguru import logger

from ziro.compaction.models import CompactionConfig
from ziro.compaction.summarizer import SummarizeFn
from ziro.compaction.tokenizer import count_request_tokens, count_tokens
from ziro.compaction.window import target_tokens, trigger_tokens
from ziro.graph.state import STOP_CONTINUE_TAG, AgentState, is_turn_boundary_human

if TYPE_CHECKING:
    from langgraph.graph.state import CompiledStateGraph

    from ziro.hooks.runner import HookRunner

COMPACTION_OFF_NOTICE = "Compaction is off for this agent (compaction_policy.yaml enabled: false)."
MANUAL_KEY = "compact_manual"  # configurable key `/compact` sets; routes START -> compaction -> END (D96)


def _is_tool_message(m: BaseMessage) -> bool:
    return getattr(m, "type", None) == "tool"


def _has_tool_calls(m: BaseMessage) -> bool:
    return bool(getattr(m, "tool_calls", None))


def _is_clean_boundary(msgs: Sequence[BaseMessage], split: int) -> bool:
    """A split is clean iff it never orphans a ToolMessage from its parent.

    Invalid if the first *kept* message is a ToolMessage (its parent AIMessage
    would be dropped) or the last *dropped* message is an AIMessage with pending
    tool_calls (its ToolMessage replies would be kept).
    """
    if split <= 0 or split >= len(msgs):
        return True
    if _is_tool_message(msgs[split]):
        return False
    if _has_tool_calls(msgs[split - 1]):
        return False
    return True


def _snap_boundary(msgs: Sequence[BaseMessage], split: int) -> int:
    """Move the split earlier (keep more) until it lands on a clean boundary.

    Moving earlier is the safe direction — it can only retain context, never
    orphan it. Returns 0 if no clean split exists without dropping anything.
    """
    while split > 0 and not _is_clean_boundary(msgs, split):
        split -= 1
    return split


def last_human_index(msgs: Sequence[BaseMessage]) -> int:
    """Index of the latest message that begins a turn (the request being worked
    on), or -1. A steer (F58) is part of that turn, so it is not the request."""
    for i in range(len(msgs) - 1, -1, -1):
        if getattr(msgs[i], "type", None) == "human" and is_turn_boundary_human(msgs[i]):
            return i
    return -1


def pick_split(
    msgs: Sequence[BaseMessage],
    cfg: CompactionConfig,
    target: int,
    model: str,
    pinned: int = -1,
) -> int:
    """Index such that ``msgs[:split]`` is dropped and ``msgs[split:]`` is kept.

    - Walk oldest→newest, dropping the *fewest* messages that bring the kept set
      under ``target`` tokens.
    - Never let ``keep`` fall below ``keep_recent_min`` messages. **Precedence:**
      if honoring ``keep_recent_min`` keeps the request above ``target``, that is
      accepted — recent context is never sacrificed to hit the target.
    - Snap both ends of the cut to a clean (non-orphaning) boundary.
    - Return ``0`` when nothing can be safely dropped (e.g. one oversized recent
      message); the ``max_tool_message_tokens`` ingestion cap handles that case.
    - ``pinned`` (an index, or -1) is kept even when it falls inside the dropped
      span: mid-turn, the request being worked on is never summarized away.
    """
    n = len(msgs)
    max_split = n - cfg.keep_recent_min
    if max_split <= 0:
        return 0
    pinned_tokens = count_tokens([msgs[pinned]], model) if 0 <= pinned < n else 0

    split = max_split  # fallback: drop as much as keep_recent_min allows
    for s in range(1, max_split + 1):
        kept = count_tokens(msgs[s:], model) + (pinned_tokens if 0 <= pinned < s else 0)
        if kept <= target:
            split = s
            break

    return _snap_boundary(msgs, split)


def _with_notices(state: AgentState, notices: list[str]) -> list[str]:
    """``state`` notices plus the new ones, minus any the turn already shows (a PreCompact hook that denies
    on every tool round would otherwise repeat its notice each round)."""
    have = list(state.get("turn_notices") or [])
    return have + [n for n in notices if n not in have]


def make_compaction_node(
    summarizer: SummarizeFn | None,
    cfg: CompactionConfig,
    model: str,
    window: int,
    schema_bytes_fn: Callable[[list[str]], int],
    store=None,
    base_system_tokens: int = 0,
    runner: "HookRunner | None" = None,
) -> Callable[[AgentState, RunnableConfig], dict]:
    """Factory for the compaction node.

    ``window``, ``trig``, and ``targ`` are computed once at graph build via
    ``compaction/window.py``; the per-turn path stays count-only when under
    threshold. ``schema_bytes_fn`` wraps the registry + ``_schema_bytes()`` so
    the trigger sees the same schema cost the agent will actually bind.
    ``base_system_tokens`` is the token cost of the rendered persona/system
    prompt (BASE_SYSTEM + soul + custom instructions), counted once at build so
    the trigger sees the *whole* request — not just the running summary. Without
    it the largest fixed component is invisible and the trigger fires late.
    ``runner`` (F30) is an optional ``HookRunner``: when set, ``pre_compact``
    fires right after a non-empty drop set is confirmed, before the
    summarizer/``RemoveMessage`` emission. ``None`` (the default) is the
    pre-existing fast path — zero overhead, nothing fires.
    """
    trig = trigger_tokens(window, cfg, model)
    targ = target_tokens(window, cfg, model)

    def request_tokens(state: AgentState) -> int | None:
        """Whole-request token count, or None when compaction must not run now
        (disabled, empty, or a tool call is still pending)."""
        if not cfg.enabled:
            return None  # master flag off → today's behavior, exactly
        msgs = state["messages"]
        if not msgs:
            return None
        # Defer if mid-tool-cycle: last msg is an AIMessage with pending tool_calls.
        if _has_tool_calls(msgs[-1]):
            return None
        summary = state.get("running_summary", "") or ""
        try:
            schema_bytes = schema_bytes_fn(state.get("active_tools", []) or [])
        except Exception:
            schema_bytes = 0
        return base_system_tokens + count_request_tokens(summary, schema_bytes, msgs, model)

    def needs_compaction(state: AgentState) -> bool:
        """Router predicate for the after-tools edge: visit the node only when it
        would actually fire, so an ordinary tool round still costs two graph
        steps and the per-turn step limits keep their meaning."""
        total = request_tokens(state)
        return total is not None and total > trig

    def compaction_node(state: AgentState, config: RunnableConfig) -> dict:
        manual = (config.get("configurable") or {}).get(MANUAL_KEY)  # `{}` is still a manual run
        is_manual = manual is not None
        instructions = str(manual.get("instructions") or "") if isinstance(manual, dict) else ""
        trigger = "manual" if is_manual else "auto"
        total = request_tokens(state)
        nothing = {"turn_notices": _with_notices(state, ["Nothing to compact."])} if is_manual else {}
        if total is None or (total <= trig and not is_manual):
            return nothing  # cheap no-op (count only)
        msgs = state["messages"]
        summary: str = state.get("running_summary", "") or ""

        # `/compact` drops as much as keep_recent_min allows; nothing is the request in progress.
        human = -1 if is_manual else last_human_index(msgs)
        split = pick_split(msgs, cfg, 0 if is_manual else targ, model, pinned=human)
        if split == 0:
            return nothing  # nothing safely droppable this turn

        # The current request stays verbatim even when the cut passes it (a long
        # single turn compacting its own earlier tool rounds).
        # Its Stop-hook continuations stay too: the continuation cap counts them in state, and a summary that
        # swallowed them would reset the count.
        to_drop = [m for i, m in enumerate(msgs[:split])
                   if i != human and getattr(m, "id", None)
                   and not (i > human >= 0 and (getattr(m, "additional_kwargs", None) or {}).get(STOP_CONTINUE_TAG))]
        if not to_drop:
            return nothing  # no removable IDs (defensive)

        notices: list[str] = []
        if runner is not None:
            try:
                from ziro.hooks.models import HookEvent, hook_context

                # sync node on LangGraph's executor thread, so the sync run is off the event loop
                pre = runner.run(HookEvent.pre_compact, hook_context(
                    HookEvent.pre_compact, config, state=state, tool_result={"drop_count": len(to_drop)},
                    event_data={"trigger": trigger}))
                notices.extend(pre.notices)
                if pre.verb == "deny":
                    logger.info("compaction skipped by a PreCompact hook: {}", (pre.reason or "no reason given")[:200])
                    if is_manual:  # fixed text: the hook's reason is plugin output and stays out of the notice
                        notices.append("Compaction was blocked by a PreCompact hook.")
                    return {"turn_notices": _with_notices(state, notices)} if notices else {}
            except Exception:  # noqa: BLE001 - a hook must never break compaction
                pass

        new_summary: str = summary
        if cfg.strategy == "hybrid" and summarizer is not None:
            try:
                new_summary = summarizer(summary, to_drop, instructions) if instructions else summarizer(summary, to_drop)
            except Exception as exc:  # noqa: BLE001 — never fail the user's turn
                logger.warning(
                    "compaction summarizer failed; falling back to trim-only: {}", exc
                )
                new_summary = summary

        logger.info(
            "compaction fired: dropped={} tokens_before={} trigger={} target={} "
            "summarized={} summary_len={}",
            len(to_drop),
            total,
            trig,
            targ,
            cfg.strategy == "hybrid" and summarizer is not None,
            len(new_summary),
        )

        if runner is not None:
            try:
                from ziro.hooks.models import HookEvent, hook_context

                post = runner.run(HookEvent.post_compact, hook_context(
                    HookEvent.post_compact, config, state=state, tool_result={"drop_count": len(to_drop)},
                    event_data={"trigger": trigger, "compact_summary": new_summary}))
                notices.extend(post.notices)
            except Exception:  # noqa: BLE001 - a hook must never break compaction
                pass

        prev_index: int = state.get("last_compaction_index", 0) or 0
        if is_manual:
            notices.append(f"Compacted {len(to_drop)} messages.")
        return {
            **({"turn_notices": _with_notices(state, notices)} if notices else {}),
            "messages": [RemoveMessage(id=str(m.id)) for m in to_drop],
            "running_summary": new_summary,
            "last_compaction_index": prev_index + len(to_drop),
            "context_reset": True,
        }

    compaction_node.needs_compaction = needs_compaction  # type: ignore[attr-defined]
    return compaction_node


async def run_manual_compaction(
    graph: "CompiledStateGraph", config: RunnableConfig, *, enabled: bool, instructions: str = ""
) -> list[str]:
    """`/compact [instructions]`: run the graph's own compaction node now, with no model call (D96).

    ``config`` is copied, so ``compact_manual`` never reaches the session's own config and a later turn is
    routed as usual. Returns the run's ``turn_notices``."""
    if not enabled:
        return [COMPACTION_OFF_NOTICE]
    run_config: RunnableConfig = {**config, "configurable": {**(config.get("configurable") or {}),
                                                              MANUAL_KEY: {"instructions": instructions}}}
    out = await graph.ainvoke({"messages": [], "turn_notices": [], "steers_delivered": []}, run_config)
    return list(out.get("turn_notices") or [])
