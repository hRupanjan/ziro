"""Native ``web_search`` deferred tool — query the web, return ranked results.

Replaces the Tavily MCP server with an in-harness tool. Gated by per-agent
``websearch_policy.yaml`` (``enabled`` flag), exactly like F-webfetch: ``enabled:
false`` → the tool is never registered, so it is invisible to discovery and the
permission view. That absence IS the disable.

Backend is configurable (``provider``): ``duckduckgo`` (keyless, via the ``ddgs``
lib) or ``searxng`` (points at your own SearXNG instance over plain httpx). Drop
in another backend by adding a branch in ``tool.py`` and a ``provider`` value.
"""
