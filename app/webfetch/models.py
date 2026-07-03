"""WebFetchConfig — policy model for the ``web_fetch`` tool.

Loaded by ``load_webfetch_config()`` (per-file root fallback via ``AgentProfile``).
A missing ``webfetch_policy.yaml`` yields these defaults (feature on).
"""

from __future__ import annotations

from pydantic import BaseModel


class WebFetchConfig(BaseModel):
    enabled: bool = True  # master flag — off → web_fetch tool not registered
    timeout_seconds: float = 15.0
    max_content_chars: int = 20000  # cap fold-back text (truncated with a marker)
    max_redirects: int = 5
    allowed_schemes: list[str] = ["http", "https"]
    # SSRF guard: block requests whose resolved host is loopback / private / link-local.
    block_private_hosts: bool = True
    # Extra host/substring denylist (matched case-insensitively against the hostname).
    denylist_hosts: list[str] = []
    user_agent: str = "deepagent-webfetch/1.0 (+https://example.invalid/bot)"
    # --------------------------------------------------------------------------- #
    # Response cache (F-cache) — in-memory TTL keyed by the final URL.
    # --------------------------------------------------------------------------- #
    # Master switch. Off → no caching at all (the tool still works as before).
    cache_enabled: bool = True
    # Lifetime of a cached response. Pages can change, so the default is short
    # (5 min) — long enough to dedupe a multi-step agent re-reading the same
    # URL, short enough to avoid stale answers.
    cache_ttl_seconds: float = 300.0
    # Per-process cap on cached responses. Defaults to 256 — generous for a
    # session that visits a handful of pages, but bounded so a long-running
    # agent cannot grow memory without limit.
    cache_max_size: int = 256
