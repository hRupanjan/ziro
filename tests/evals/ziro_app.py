"""Eval harness — run one REAL ziro turn through TurnRunner with DeepEval
tracing attached.

Uses the same engine path every front-end uses (profile -> build_graph ->
interrupt-aware run_turn), headless: an `ask` HITL gate auto-denies
(fail-closed), exactly like `ziro -p` / chat_once.

DeepEval's LangGraph/LangChain CallbackHandler rides the TurnRunner
`callbacks=` seam, so every agent node, LLM call, and tool call becomes an
evaluable span — no @observe decorators in app code.
"""

from __future__ import annotations

import asyncio
import os

from deepeval.integrations.langchain import CallbackHandler
from deepeval.test_case import Turn
from langchain_core.callbacks import BaseCallbackHandler

from ziro.state.env_store import load_env_layers

load_env_layers()

EVAL_USER = os.getenv("ZIRO_EVAL_USER", "deepeval")
EVAL_AGENT = os.getenv("ZIRO_EVAL_AGENT", "default")
# Optional model override for eval turns (e.g. an OpenRouter @preset/... id).
# Empty/unset = the agent's own pinned model — the normal system under test.
EVAL_MODEL = os.getenv("ZIRO_EVAL_MODEL") or None
# Hard bound per turn — a wedged turn (lost future, hung remote) becomes a
# named test failure instead of freezing the whole suite.
TURN_TIMEOUT_S = float(os.getenv("ZIRO_EVAL_TURN_TIMEOUT", "300"))


async def _run_turn(
    message: str,
    callbacks: list[BaseCallbackHandler],
    thread_id: str | None = None,
):
    from ziro.graph.interrupts import render_non_interactive
    from ziro.runtime.runner import TurnRunner

    runner = TurnRunner(
        EVAL_USER,
        agent=EVAL_AGENT,
        thread_id=thread_id,
        interactive=False,
        model=EVAL_MODEL,
        callbacks=callbacks,
    )
    async with runner.session():
        human, _ = runner.make_human(message, None)
        return await asyncio.wait_for(
            runner.run_turn(human, renderer=render_non_interactive),
            timeout=TURN_TIMEOUT_S,
        )


async def _bounded(coro):
    # Outer bound covers engine build + session teardown too (an MCP
    # disconnect or lost future must not freeze the whole suite).
    return await asyncio.wait_for(coro, timeout=TURN_TIMEOUT_S + 120)


# Per-string cap inside trace spans. Ziro spans repeat a large system prompt
# and full tool outputs on every LLM call; a flailing turn serializes past the
# judge's 8 MB / 1M-token request limits. Structure is kept, strings clamped.
_SPAN_TEXT_CAP = int(os.getenv("ZIRO_EVAL_SPAN_TEXT_CAP", "2000"))
# LLM spans carry the full message history per call, so trace size grows
# quadratically with turn length — cap list lengths too (keep head + tail).
_SPAN_LIST_CAP = int(os.getenv("ZIRO_EVAL_SPAN_LIST_CAP", "12"))


def _clamp(value, cap: int = _SPAN_TEXT_CAP):
    if isinstance(value, str) and len(value) > cap:
        return value[:cap] + "…[truncated for eval]"
    if isinstance(value, list):
        if len(value) > _SPAN_LIST_CAP:
            head, tail = value[:3], value[-(_SPAN_LIST_CAP - 3):]
            marker = f"…[{len(value) - _SPAN_LIST_CAP} items truncated for eval]"
            return [_clamp(v, cap) for v in head] + [marker] + [
                _clamp(v, cap) for v in tail
            ]
        return [_clamp(v, cap) for v in value]
    if isinstance(value, dict):
        return {k: _clamp(v, cap) for k, v in value.items()}
    if hasattr(value, "content") and isinstance(getattr(value, "content"), str):
        # langchain message objects — clamp in place
        if len(value.content) > cap:
            value.content = value.content[:cap] + "…[truncated for eval]"
        return value
    return value


def _shrink_latest_trace() -> None:
    """Clamp span input/output strings on every recorded trace so the
    TaskCompletion/StepEfficiency judge request stays under provider limits."""
    from deepeval.tracing import trace_manager

    def walk(span):
        span.input = _clamp(span.input)
        span.output = _clamp(span.output)
        for child in span.children or []:
            walk(child)

    for trace in trace_manager.traces:
        trace.input = _clamp(trace.input)
        trace.output = _clamp(trace.output)
        for root in trace.root_spans or []:
            walk(root)


def tools_called_from_trace() -> list[str]:
    """Names of every tool span in the recorded traces, in call order.

    Free, deterministic signal for ToolCorrectnessMetric — no judge call.
    Call right after run_traced(), before the next turn clears the manager."""
    from deepeval.tracing import trace_manager
    from deepeval.tracing.tracing import ToolSpan

    names: list[str] = []

    def walk(span: object) -> None:
        if isinstance(span, ToolSpan):
            names.append(span.name)
        for child in getattr(span, "children", None) or []:
            walk(child)

    for trace in trace_manager.traces:
        for root in trace.root_spans or []:
            walk(root)
    return names


def run_traced(message: str) -> str:
    """One fresh-thread agent turn, traced end-to-end for DeepEval."""
    res = asyncio.run(_bounded(_run_turn(message, [CallbackHandler()])))
    _shrink_latest_trace()
    return res.reply


async def chatbot_callback(
    input: str, turns: list[Turn] | None = None, thread_id: str | None = None
) -> Turn:
    """ConversationSimulator callback: one ziro turn on a persistent thread,
    so conversation history rides the real checkpointer between turns."""
    tid = f"deepeval-mt-{thread_id}" if thread_id else None
    res = await _bounded(_run_turn(input, [], thread_id=tid))
    return Turn(role="assistant", content=res.reply)
