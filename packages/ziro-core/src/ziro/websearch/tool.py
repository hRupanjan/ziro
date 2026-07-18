"""The ``web_search`` deferred tool — query the web and return ranked results.

Registered like ``web_fetch`` (``ziro/tools/bootstrap.py``) under the
``websearch`` namespace, gated by ``websearch_policy.yaml`` ``enabled``. Deferred:
discoverable via ``search_tools`` and activated with
``load_tools(["websearch:web_search"])`` — never bound until then.

Backends (``WebSearchConfig.provider``):
  * ``duckduckgo`` — keyless, via the ``ddgs`` library (imported lazily so a core
    install without it still imports this module; the tool returns an actionable
    error if the lib is missing).
  * ``searxng`` — points at your own SearXNG instance over plain ``httpx`` (already
    a dependency); returns its JSON results. No key, results as good as the
    instance's upstreams.

Pair with ``web_fetch`` to read a result's full page. Add a backend by writing one
``_search_<provider>`` function and a branch in ``_dispatch``.
"""

from __future__ import annotations

from typing import NamedTuple

from langchain_core.tools import tool

from ziro.websearch.models import WebSearchConfig


class _Hit(NamedTuple):
    title: str
    url: str
    snippet: str


def _format(hits: list[_Hit], cfg: WebSearchConfig) -> str:
    if not hits:
        return "web_search: no results."
    lines: list[str] = []
    for i, h in enumerate(hits, 1):
        snippet = h.snippet.strip()
        if len(snippet) > cfg.max_snippet_chars:
            snippet = snippet[: cfg.max_snippet_chars] + "…"
        lines.append(f"[{i}] {h.title.strip() or '(untitled)'}\n    {h.url}\n    {snippet}")
    return "\n\n".join(lines)


def _search_duckduckgo(query: str, n: int, cfg: WebSearchConfig) -> list[_Hit]:
    # Lazy import: the dep only loads when this backend actually runs, and a
    # missing lib becomes an actionable message rather than an import crash.
    try:
        from ddgs import DDGS
    except ImportError:
        raise RuntimeError(
            "the 'ddgs' package is required for the duckduckgo backend "
            "(install it, or set websearch provider to 'searxng')"
        )
    rows = DDGS().text(
        query,
        region=cfg.region,
        safesearch=cfg.safesearch,
        max_results=n,
    )
    return [
        _Hit(r.get("title", ""), r.get("href", ""), r.get("body", ""))
        for r in (rows or [])
    ]


def _search_searxng(query: str, n: int, cfg: WebSearchConfig) -> list[_Hit]:
    if not cfg.searxng_url:
        raise RuntimeError("searxng provider requires 'searxng_url' in websearch_policy.yaml")
    import httpx

    base = cfg.searxng_url.rstrip("/")
    resp = httpx.get(
        f"{base}/search",
        params={
            "q": query,
            "format": "json",
            "categories": cfg.searxng_categories,
        },
        timeout=cfg.timeout_seconds,
        headers={"User-Agent": "ziro-websearch/1.0"},
    )
    resp.raise_for_status()
    results = resp.json().get("results", [])[:n]
    return [
        _Hit(r.get("title", ""), r.get("url", ""), r.get("content", ""))
        for r in results
    ]


def _dispatch(query: str, n: int, cfg: WebSearchConfig) -> list[_Hit]:
    provider = cfg.provider.lower()
    if provider == "duckduckgo":
        return _search_duckduckgo(query, n, cfg)
    if provider == "searxng":
        return _search_searxng(query, n, cfg)
    raise RuntimeError(f"unknown web_search provider '{cfg.provider}' (use duckduckgo | searxng)")


def make_websearch_tools(cfg: WebSearchConfig | None = None) -> list:
    """Build the ``web_search`` deferred tool bound to ``cfg``."""
    wcfg = cfg or WebSearchConfig()

    @tool
    def web_search(query: str, max_results: int | None = None) -> str:
        """Search the web for a query and return ranked results (title, url, snippet).

        Use to find current information, sources, or pages to read. Returns a
        numbered list; pair with web_fetch to read a result's full page. Snippets
        are short — fetch the URL when you need the full content."""
        n = max_results if max_results and max_results > 0 else wcfg.max_results
        try:
            hits = _dispatch(query, n, wcfg)
        except Exception as e:  # network / backend / import errors → readable message
            return f"web_search error ({wcfg.provider}): {type(e).__name__}: {e}"
        return _format(hits, wcfg)

    return [web_search]
