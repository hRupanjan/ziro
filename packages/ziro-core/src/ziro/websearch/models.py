"""WebSearchConfig — policy model for the ``web_search`` tool.

Loaded by ``load_websearch_config()`` (per-file root fallback via ``AgentProfile``).
A missing ``websearch_policy.yaml`` yields these defaults (feature on, DuckDuckGo).
"""

from __future__ import annotations

from pydantic import BaseModel


class WebSearchConfig(BaseModel):
    enabled: bool = True  # master flag — off → web_search tool not registered
    # Backend: "duckduckgo" (keyless, needs the `ddgs` lib) or "searxng" (needs
    # searxng_url). Add a branch in tool.py to support more.
    provider: str = "duckduckgo"
    max_results: int = 5
    timeout_seconds: float = 15.0
    max_snippet_chars: int = 500  # cap each result's snippet in the fold-back text

    # --- DuckDuckGo (ddgs) knobs ---
    region: str = "wt-wt"  # ddgs region code, e.g. "us-en"; "wt-wt" = no region
    safesearch: str = "moderate"  # on | moderate | off

    # --- SearXNG knobs ---
    searxng_url: str = ""  # base URL of a SearXNG instance; REQUIRED for provider=searxng
    searxng_categories: str = "general"  # comma-separated SearXNG categories
