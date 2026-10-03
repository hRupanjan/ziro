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

import math
from collections.abc import Sequence
from functools import lru_cache
from typing import Any

from langchain_core.messages import BaseMessage

from ziro.graph.state import extract_text
from ziro.io.media import is_media_block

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


def _media_tokens(m: BaseMessage) -> int:
    """Rough per-block cost so the context badge and compaction trigger see media.
    ponytail: flat audio/video guesses; switch to duration-based if a provider
    reports real usage we can calibrate against."""
    content = getattr(m, "content", None)
    if not isinstance(content, list):
        return 0
    n = 0
    for b in content:
        if isinstance(b, dict) and b.get("type") == "image_url" and not is_media_block(b):
            url = b.get("image_url")
            if isinstance(url, dict) and str(url.get("url", "")).startswith("data:image/"):
                n += 1000  # legacy /img block
            continue
        if not is_media_block(b):
            continue
        kind = b.get("type")
        if kind == "image":
            dims = b.get("ziro_dims")
            if dims and isinstance(dims, list) and len(dims) >= 2:
                n += min(1600, math.ceil(int(dims[0]) * int(dims[1]) / 750))
            else:
                n += 1000
        elif kind == "audio":
            n += 1500
        elif kind == "video":
            n += 5000
        else:  # file (pdf)
            n += math.ceil(int(b.get("ziro_bytes", 0)) / 50)
    return n


# langchain_openai only implements the chat message formula for these families;
# for any other model name get_num_tokens_from_messages raises NotImplementedError.
_OPENAI_MESSAGE_FORMULA = ("gpt-3.5-turbo", "gpt-4", "gpt-5")


@lru_cache(maxsize=8)
def _encoding(model: str) -> Any:
    """The tiktoken encoding ``ChatOpenAI._get_encoding_model`` picks for ``model``
    (model-specific if tiktoken knows it, else o200k for gpt-4o/4.1/5, else
    cl100k), without building a ChatOpenAI and its HTTP clients."""
    import tiktoken

    try:
        return tiktoken.encoding_for_model(model)
    except KeyError:
        lower = model.lower()
        return tiktoken.get_encoding(
            "o200k_base" if lower.startswith(("gpt-4o", "gpt-4.1", "gpt-5")) else "cl100k_base"
        )


@lru_cache(maxsize=8)
def _openai_counter(model: str) -> Any:
    from langchain_openai import ChatOpenAI

    return ChatOpenAI(model=model)


def count_tokens(messages: Sequence[BaseMessage] | str, model: str) -> int:
    """Token count for a message list (or a raw string).

    Strings: tiktoken with the encoding ChatOpenAI would pick (cl100k_base for
    non-OpenAI OpenRouter models, an acceptable approximation). Message lists:
    ChatOpenAI's per-message formula for the GPT families it implements, else a
    chars/4 count (what the old ChatOpenAI path fell back to for them anyway).
    Never raises.

    Nothing here builds a client per call: constructing ChatOpenAI just to count
    cost ~0.5 s (SSL context + two httpx clients) on the graph build and on turns,
    and without OPENAI_API_KEY set it raised, silently forcing the heuristic.
    """
    if isinstance(messages, str):
        text = messages
        if not text:
            return 0
        try:
            return len(_encoding(model).encode(text))
        except Exception:
            return _heuristic_count(text)

    msg_list = list(messages)
    if not msg_list:
        return 0
    if model.startswith(_OPENAI_MESSAGE_FORMULA):
        try:
            return int(_openai_counter(model).get_num_tokens_from_messages(msg_list)) + sum(_media_tokens(m) for m in msg_list)
        except Exception:
            pass
    return sum(_heuristic_count(_message_text(m)) + _media_tokens(m) for m in msg_list)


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
