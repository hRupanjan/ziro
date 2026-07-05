"""Best-effort token counting for the compaction trigger.

The whole request — ``messages`` + the running summary (which rides in the
system prompt) + bound tool schemas — must be counted, not ``messages`` alone;
counting only ``messages`` is the classic bug that lets a "75%" trigger overflow
at runtime. Counts are approximate, so ``schema_headroom_pct`` +
``reserved_output_tokens`` (in ``window.py``) are the safety margin that absorbs
any under-estimate.

Never feed the prior response's ``usage_metadata`` into the trigger: it reflects
the *previous* request (before the new human message and before any compaction)
and is meaningless immediately after a compaction. Use it for telemetry only.
"""

from __future__ import annotations

from collections.abc import Sequence

from langchain_core.messages import BaseMessage

from ziro.graph.state import extract_text

# Heuristic when no real tokenizer is available: ~4 chars per token (cl100k-ish).
_CHARS_PER_TOKEN = 4


def _heuristic_count(text: str) -> int:
    return -(-len(text) // _CHARS_PER_TOKEN)  # ceil division


def _message_text(m: BaseMessage) -> str:
    """Flatten a message to countable text, including tool-call payloads."""
    parts: list[str] = [extract_text(m.content)]
    tool_calls = getattr(m, "tool_calls", None)
    if tool_calls:
        parts.append(str(tool_calls))
    return "\n".join(p for p in parts if p)


def count_tokens(messages: Sequence[BaseMessage] | str, model: str) -> int:
    """Token count for a message list (or a raw string).

    Prefers the model tokenizer via ``ChatOpenAI.get_num_tokens_from_messages``
    (for non-OpenAI OpenRouter models it falls back to a ``cl100k_base``
    approximation — acceptable as a heuristic); degrades to a chars/4 count if
    the tokenizer is unavailable so it stays model-agnostic and never raises.
    """
    if isinstance(messages, str):
        text = messages
        if not text:
            return 0
        try:
            from langchain_openai import ChatOpenAI

            return ChatOpenAI(model=model).get_num_tokens(text)
        except Exception:
            return _heuristic_count(text)

    msg_list = list(messages)
    if not msg_list:
        return 0
    try:
        from langchain_openai import ChatOpenAI

        return ChatOpenAI(model=model).get_num_tokens_from_messages(msg_list)
    except Exception:
        return sum(_heuristic_count(_message_text(m)) for m in msg_list)


def count_request_tokens(
    system: str,
    schema_bytes: int,
    messages: Sequence[BaseMessage],
    model: str,
) -> int:
    """Whole-request count used for the trigger decision.

    ``count_tokens(system) + schema_bytes // 4 + count_tokens(messages)``.
    ``schema_bytes`` comes from the existing ``_schema_bytes()`` in
    ``app/graph/nodes.py`` (bytes/4 as a token proxy), so the trigger sees the
    same schema cost the agent will actually bind.
    """
    return (
        count_tokens(system, model)
        + (schema_bytes // _CHARS_PER_TOKEN)
        + count_tokens(messages, model)
    )
