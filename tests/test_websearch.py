"""Tests for the native ``web_search`` deferred tool — its policy model, per-file
config fallback, both backends (DuckDuckGo via a fake ``ddgs`` module, SearXNG via
a patched ``httpx.get``), error paths, and the bootstrap registration gate
(mirrors ``test_webfetch.py``).

Gotcha (same class as test_webfetch): both backends import their dependency
LAZILY inside the backend function — ``from ddgs import DDGS`` and ``import
httpx``. So patch the real module globally (``monkeypatch.setattr("httpx.get",
...)``) or inject a fake into ``sys.modules`` (``ddgs``); a ``setattr`` on the
``ziro.websearch.tool`` module object fails — the names aren't bound there.
"""

from __future__ import annotations

import os
import sys
import tempfile
import types

from ziro.websearch.models import WebSearchConfig
from ziro.websearch.tool import _Hit, _format, make_websearch_tools


# --------------------------------------------------------------------------- #
# WebSearchConfig
# --------------------------------------------------------------------------- #
def test_websearch_config_defaults():
    cfg = WebSearchConfig()
    assert cfg.enabled is True
    assert cfg.provider == "duckduckgo"
    assert cfg.max_results > 0


def test_websearch_config_override():
    cfg = WebSearchConfig(enabled=False, provider="searxng", searxng_url="http://x")
    assert cfg.enabled is False
    assert cfg.provider == "searxng"


# --------------------------------------------------------------------------- #
# load_websearch_config — per-file fallback (mirrors load_webfetch_config)
# --------------------------------------------------------------------------- #
def test_load_websearch_config_missing_file_yields_defaults():
    from ziro.core.config import load_websearch_config

    cfg = load_websearch_config("definitely_missing_websearch_policy.yaml")
    assert isinstance(cfg, WebSearchConfig)
    assert cfg.enabled is True


def test_load_websearch_config_reads_file():
    from ziro.core.config import load_websearch_config

    with tempfile.NamedTemporaryFile(
        "w", suffix=".yaml", delete=False, encoding="utf-8"
    ) as f:
        f.write("enabled: false\nprovider: searxng\nmax_results: 3\n")
        path = f.name
    try:
        cfg = load_websearch_config(path)
        assert cfg.enabled is False
        assert cfg.provider == "searxng"
        assert cfg.max_results == 3
    finally:
        os.unlink(path)


def test_profile_load_websearch_config():
    from ziro.core.agent_profiles import get_agent_profile

    profile = get_agent_profile("researcher")
    cfg = profile.load_websearch_config()
    assert isinstance(cfg, WebSearchConfig)
    assert cfg.enabled is True


# --------------------------------------------------------------------------- #
# _format — result rendering + snippet cap
# --------------------------------------------------------------------------- #
def test_format_renders_numbered_results():
    hits = [_Hit("Title A", "http://a", "snippet a"), _Hit("Title B", "http://b", "snippet b")]
    out = _format(hits, WebSearchConfig())
    assert "[1] Title A" in out
    assert "http://a" in out
    assert "[2] Title B" in out


def test_format_empty_is_readable():
    assert "no results" in _format([], WebSearchConfig()).lower()


def test_format_caps_snippet():
    hits = [_Hit("T", "http://u", "x" * 5000)]
    out = _format(hits, WebSearchConfig(max_snippet_chars=10))
    assert "…" in out
    assert out.count("x") == 10


# --------------------------------------------------------------------------- #
# web_search tool
# --------------------------------------------------------------------------- #
def _get_tool(cfg=None):
    tools = make_websearch_tools(cfg or WebSearchConfig())
    assert len(tools) == 1
    assert tools[0].name == "web_search"
    return tools[0]


def test_duckduckgo_backend_via_fake_module(monkeypatch):
    """Inject a fake ``ddgs`` module so the lazy ``from ddgs import DDGS`` binds it."""
    captured = {}

    class _FakeDDGS:
        def text(self, query, region=None, safesearch=None, max_results=None):
            captured["query"] = query
            captured["max_results"] = max_results
            return [
                {"title": "R1", "href": "http://r1", "body": "body1"},
                {"title": "R2", "href": "http://r2", "body": "body2"},
            ]

    fake = types.ModuleType("ddgs")
    fake.DDGS = _FakeDDGS
    monkeypatch.setitem(sys.modules, "ddgs", fake)

    out = _get_tool().invoke({"query": "python asyncio", "max_results": 2})
    assert captured["query"] == "python asyncio"
    assert captured["max_results"] == 2
    assert "[1] R1" in out and "http://r1" in out
    assert "[2] R2" in out


def test_duckduckgo_missing_lib_is_actionable(monkeypatch):
    """A missing ``ddgs`` becomes a readable error, not an import crash."""
    monkeypatch.setitem(sys.modules, "ddgs", None)  # forces ImportError on `from ddgs import ...`
    out = _get_tool().invoke({"query": "x"})
    assert "ddgs" in out.lower()
    assert "error" in out.lower()


def test_searxng_backend_via_patched_httpx(monkeypatch):
    cfg = WebSearchConfig(provider="searxng", searxng_url="http://searx.local/")
    seen = {}

    class _Resp:
        def raise_for_status(self):
            pass

        def json(self):
            return {"results": [{"title": "S1", "url": "http://s1", "content": "c1"}]}

    def fake_get(url, params=None, timeout=None, headers=None):
        seen["url"] = url
        seen["params"] = params
        return _Resp()

    monkeypatch.setattr("httpx.get", fake_get)
    out = _get_tool(cfg).invoke({"query": "quantum"})
    assert seen["url"] == "http://searx.local/search"  # trailing slash stripped
    assert seen["params"]["q"] == "quantum"
    assert seen["params"]["format"] == "json"
    assert "[1] S1" in out and "http://s1" in out


def test_searxng_without_url_errors():
    cfg = WebSearchConfig(provider="searxng", searxng_url="")
    out = _get_tool(cfg).invoke({"query": "x"})
    assert "error" in out.lower()
    assert "searxng_url" in out


def test_unknown_provider_errors():
    cfg = WebSearchConfig(provider="bogus")
    out = _get_tool(cfg).invoke({"query": "x"})
    assert "error" in out.lower()
    assert "bogus" in out


# --------------------------------------------------------------------------- #
# bootstrap registration — gated by enabled (mirrors webfetch)
# --------------------------------------------------------------------------- #
def test_bootstrap_registers_websearch_tool():
    from langgraph.store.memory import InMemoryStore

    from ziro.tools.bootstrap import build_local_registry

    registry = build_local_registry(InMemoryStore())
    names = [d.qualified_name for d in registry.all_descriptors()]
    assert "websearch:web_search" in names


def test_bootstrap_skips_websearch_tool_when_disabled(monkeypatch):
    from langgraph.store.memory import InMemoryStore

    from ziro.tools import bootstrap

    monkeypatch.setattr(
        bootstrap, "load_websearch_config", lambda: WebSearchConfig(enabled=False)
    )
    registry = bootstrap.build_local_registry(InMemoryStore())
    names = [d.qualified_name for d in registry.all_descriptors()]
    assert "websearch:web_search" not in names
