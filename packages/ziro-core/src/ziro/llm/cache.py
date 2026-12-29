"""Claude prompt caching (#208): whether to mark, which two messages, and what the reply says was cached.

A marker (``cache_control``) is only ever put on a request-time copy by an adapter; no message that is
persisted carries one. Every other provider caches prefixes by itself and gets no marker."""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from typing import Literal, cast

from langchain_core.messages import BaseMessage
from loguru import logger

CacheTtl = Literal["5m", "1h"]

# ``additional_kwargs`` tag of the request-only tail message. Its text changes on every call, so a marker
# on it would pay for a write nobody reads. Neither LangChain class sends the tag.
REQUEST_NOTE = "ziro_request_note"

_NEVER_MARKED = frozenset({"thinking", "redacted_thinking", "reasoning", "reasoning_content"})
_REJECTED = re.compile(
    r"cache_control"
    r"|content.{0,80}?(?:must|should|expected).{0,30}?\bstring\b"  # marking turns a string into a block list
    r"|expected.{0,20}?\bstring\b.{0,80}?content",
    re.IGNORECASE | re.DOTALL)
_warned_ttls: set[str] = set()


def cache_ttl() -> CacheTtl | None:
    """``models.yaml`` ``cache: {enabled, ttl}``: how long Claude keeps the prefix, ``None`` when off.
    On at ``5m`` by default."""
    from ziro.core.config import load_models_config

    cache = load_models_config().cache
    if cache.get("enabled", True) is not True:  # a quoted "false" reads as off, as routing_hints does
        return None
    ttl = cache.get("ttl", "5m")
    if ttl == "5m" or ttl == "1h":
        return cast(CacheTtl, ttl)
    if str(ttl) not in _warned_ttls:
        _warned_ttls.add(str(ttl))
        logger.warning("models.yaml cache.ttl {!r} is not 5m or 1h; using 5m", ttl)
    return "5m"


def is_claude(model: str) -> bool:
    """Is this OpenRouter model id a Claude model?"""
    return model.startswith(("anthropic/", "~anthropic/"))


def marker(ttl: CacheTtl) -> dict[str, str]:
    return {"type": "ephemeral", "ttl": "1h"} if ttl == "1h" else {"type": "ephemeral"}


def _last_block(content: object) -> int | None:
    """Index of the last block that can carry a marker (a string is one block); ``None`` when none can:
    the API refuses a marker on empty text and on thinking."""
    blocks = [content] if isinstance(content, str) else content if isinstance(content, list) else []
    for i in reversed(range(len(blocks))):
        block = blocks[i]
        if isinstance(block, str):
            block = {"type": "text", "text": block}
        kind = block.get("type")
        if str(block.get("text", "")).strip() if kind == "text" else kind not in _NEVER_MARKED:
            return i
    return None


def mark_content(content: object, ttl: CacheTtl) -> list[str | dict[str, object]] | None:
    """A copy of ``content`` as blocks, its last eligible block marked; ``None`` when none is."""
    i = _last_block(content)
    if i is None:
        return None
    blocks = cast("list[str | dict[str, object]]", [content] if isinstance(content, str) else list(cast(list, content)))
    block = blocks[i]
    blocks[i] = {**({"type": "text", "text": block} if isinstance(block, str) else block), "cache_control": marker(ttl)}
    return blocks


def breakpoints(messages: Sequence[BaseMessage], system_only: bool = False) -> tuple[int, ...]:
    """The messages to mark, at most two: the last leading system message, and the last one that will still
    be there, unchanged, on the next call. ``system_only`` leaves the history out: a call the model may not
    answer with a tool misses the cached history, and the next turn would miss what it wrote."""
    lead = 0
    while lead < len(messages) and messages[lead].type == "system":
        lead += 1
    system = (lead - 1,) if lead and _last_block(messages[lead - 1].content) is not None else ()
    if system_only:
        return system
    for i in reversed(range(lead, len(messages))):
        if not messages[i].additional_kwargs.get(REQUEST_NOTE) and _last_block(messages[i].content) is not None:
            return (*system, i)
    return system


def rejects_marker(exc: BaseException) -> bool:
    """A 400/422 that refuses the marker, or the block list a marked string became."""
    return getattr(exc, "status_code", None) in (400, 422) and _REJECTED.search(str(exc)) is not None


def cache_usage(message: BaseMessage) -> tuple[int, int]:
    """(read, written) cache tokens of a reply, 0 when the provider reports none.

    A service tier prefixes the keys (``priority_cache_read``). ``ChatAnthropic`` splits the writes into
    ``ephemeral_*`` and then zeroes ``cache_creation``: the same tokens, so the two are never added."""
    usage = getattr(message, "usage_metadata", None)
    details = usage.get("input_token_details") if isinstance(usage, Mapping) else None
    if not isinstance(details, Mapping):
        return 0, 0

    def total(*endings: str) -> int:
        return sum(v for k, v in details.items() if isinstance(v, int) and str(k).endswith(endings))

    return total("cache_read"), total("cache_creation") or total("ephemeral_5m_input_tokens", "ephemeral_1h_input_tokens")
