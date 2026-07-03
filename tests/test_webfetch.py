"""Tests for F-webfetch — the ``web_fetch`` deferred tool, its policy model,
per-file config fallback, SSRF/scheme guards, truncation, and the bootstrap
registration gate (mirrors ``test_handoff.py``).
"""

from __future__ import annotations

import os
import tempfile

from app.webfetch.models import WebFetchConfig
from app.webfetch.tool import _html_to_text, _validate, make_webfetch_tools


# --------------------------------------------------------------------------- #
# WebFetchConfig
# --------------------------------------------------------------------------- #
def test_webfetch_config_defaults():
    cfg = WebFetchConfig()
    assert cfg.enabled is True
    assert cfg.block_private_hosts is True
    assert cfg.allowed_schemes == ["http", "https"]
    assert cfg.max_content_chars > 0


def test_webfetch_config_override():
    cfg = WebFetchConfig(enabled=False, max_content_chars=10)
    assert cfg.enabled is False
    assert cfg.max_content_chars == 10


# --------------------------------------------------------------------------- #
# load_webfetch_config — per-file fallback (mirrors load_handoff_config)
# --------------------------------------------------------------------------- #
def test_load_webfetch_config_missing_file_yields_defaults():
    from app.core.config import load_webfetch_config

    cfg = load_webfetch_config("definitely_missing_webfetch_policy.yaml")
    assert isinstance(cfg, WebFetchConfig)
    assert cfg.enabled is True


def test_load_webfetch_config_reads_file():
    from app.core.config import load_webfetch_config

    with tempfile.NamedTemporaryFile(
        "w", suffix=".yaml", delete=False, encoding="utf-8"
    ) as f:
        f.write("enabled: false\nmax_content_chars: 5\n")
        path = f.name
    try:
        cfg = load_webfetch_config(path)
        assert cfg.enabled is False
        assert cfg.max_content_chars == 5
    finally:
        os.unlink(path)


def test_profile_load_webfetch_config():
    from app.core.agent_profiles import get_agent_profile

    profile = get_agent_profile("researcher")
    cfg = profile.load_webfetch_config()
    assert isinstance(cfg, WebFetchConfig)
    assert cfg.enabled is True


# --------------------------------------------------------------------------- #
# HTML → text
# --------------------------------------------------------------------------- #
def test_html_to_text_strips_markup_and_script():
    html = "<html><head><style>x{}</style></head><body><h1>Hi</h1>" \
           "<script>evil()</script><p>Body text.</p></body></html>"
    text = _html_to_text(html)
    assert "Hi" in text
    assert "Body text." in text
    assert "evil" not in text
    assert "x{}" not in text


# --------------------------------------------------------------------------- #
# _validate — scheme + SSRF guards
# --------------------------------------------------------------------------- #
def test_validate_rejects_disallowed_scheme():
    cfg = WebFetchConfig()
    assert _validate("file:///etc/passwd", cfg) is not None
    assert _validate("ftp://example.com/x", cfg) is not None


def test_validate_rejects_loopback_when_blocking():
    cfg = WebFetchConfig(block_private_hosts=True)
    assert _validate("http://127.0.0.1/admin", cfg) is not None
    assert _validate("http://localhost/admin", cfg) is not None


def test_validate_allows_private_when_blocking_off():
    cfg = WebFetchConfig(block_private_hosts=False)
    assert _validate("http://127.0.0.1/x", cfg) is None


def test_validate_denylist_host():
    cfg = WebFetchConfig(block_private_hosts=False, denylist_hosts=["evil.test"])
    assert _validate("http://evil.test/path", cfg) is not None
    assert _validate("http://good.test/path", cfg) is None


# --------------------------------------------------------------------------- #
# web_fetch tool — refusal path is reachable without network
# --------------------------------------------------------------------------- #
def _get_tool(cfg=None):
    tools = make_webfetch_tools(cfg or WebFetchConfig())
    assert len(tools) == 1
    tool = tools[0]
    assert tool.name == "web_fetch"
    return tool


def test_web_fetch_refuses_loopback_without_network():
    tool = _get_tool()
    out = tool.invoke({"url": "http://127.0.0.1:8080/secret"})
    assert "refused" in out.lower()


def test_web_fetch_refuses_bad_scheme():
    tool = _get_tool()
    out = tool.invoke({"url": "file:///etc/passwd"})
    assert "refused" in out.lower()


# --------------------------------------------------------------------------- #
# SSRF hardening — IPv4-mapped IPv6 + redirect-chain validation
# --------------------------------------------------------------------------- #
def test_host_block_unwraps_ipv4_mapped_ipv6(monkeypatch):
    """`::ffff:127.0.0.1` must be classified as loopback (IPv6.is_loopback is False
    for it, so we unwrap to the mapped v4 address first)."""
    import socket as _socket

    from app.webfetch import tool as webtool

    def fake_getaddrinfo(host, *a, **k):
        # AF_INET6 sockaddr is (addr, port, flowinfo, scopeid)
        return [(_socket.AF_INET6, None, None, "", ("::ffff:127.0.0.1", 0, 0, 0))]

    monkeypatch.setattr(webtool.socket, "getaddrinfo", fake_getaddrinfo)
    assert _validate("http://mapped.test/x", WebFetchConfig()) is not None


def test_redirect_to_private_host_is_refused(monkeypatch):
    """A 30x to a private host must be refused — each hop is validated BEFORE the
    request fires, so the private target is never actually fetched."""
    from app.webfetch import tool as webtool

    class _FakeResp:
        is_redirect = True

        class _Next:
            url = "http://127.0.0.1/internal"

        next_request = _Next()

    class _FakeClient:
        def __init__(self, *a, **k):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def get(self, url):
            return _FakeResp()

    # httpx is imported lazily inside the tool, so patch the real module globally;
    # the tool's `import httpx` binds the same (patched) module object.
    monkeypatch.setattr("httpx.Client", _FakeClient)
    tool = _get_tool()
    # Start from a literal PUBLIC ip so the first hop passes validation without DNS;
    # the redirect target (127.0.0.1) is the one that must be refused.
    out = tool.invoke({"url": "http://93.184.216.34/redirector"})
    assert "refused" in out.lower()
    assert "127.0.0.1" in out


# --------------------------------------------------------------------------- #
# F-cache — successful payloads are memoized, errors/refusals are not
# --------------------------------------------------------------------------- #
class _CountingResp:
    """Stand-in for httpx.Response that records when it was instantiated."""

    instances = 0  # class-level counter for "how many responses were built"

    def __init__(self, *, status_code: int = 200, text: str = "", url: str,
                 headers: dict | None = None, is_redirect: bool = False,
                 next_url: str | None = None) -> None:
        _CountingResp.instances += 1
        self.status_code = status_code
        self.text = text
        self.url = url
        self.headers = headers or {"content-type": "text/plain"}
        self.is_redirect = is_redirect

        class _NextReq:
            def __init__(self, u: str) -> None:
                self.url = u

        self.next_request = _NextReq(next_url) if next_url else None

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            import httpx
            request = httpx.Request("GET", self.url)
            response = httpx.Response(self.status_code, request=request)
            raise httpx.HTTPStatusError(
                f"{self.status_code}", request=request, response=response
            )


class _CountingClient:
    """httpx.Client stand-in that records the call sequence and serves canned
    responses from a per-URL queue."""

    def __init__(self, *a, **k) -> None:
        self.calls: list[str] = []
        self._responses: dict[str, list] = {}

    def add_response(self, url: str, resp) -> None:
        self._responses.setdefault(url, []).append(resp)

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def get(self, url: str):
        self.calls.append(url)
        queue = self._responses.get(url, [])
        assert queue, f"no canned response for {url}"
        return queue.pop(0)


def test_web_fetch_second_call_returns_cached_body_without_network(monkeypatch):
    """A repeat fetch of the same URL should be served from the in-memory cache
    and must not construct a second httpx.Response (the network call site)."""
    from app.webfetch import tool as webtool

    # Reset the class-level counter so other tests don't bleed in.
    _CountingResp.instances = 0
    client = _CountingClient()
    client.add_response(
        "https://example.com/page",
        _CountingResp(
            url="https://example.com/page",
            text="Hello cached world",
            headers={"content-type": "text/plain"},
        ),
    )
    # httpx is imported lazily inside the tool, so patch the real module
    # globally — the tool's `import httpx` binds the same (patched)
    # module object.
    monkeypatch.setattr("httpx.Client", lambda *a, **k: client)

    tool = _get_tool(WebFetchConfig(cache_enabled=True, cache_ttl_seconds=60.0))

    out1 = tool.invoke({"url": "https://example.com/page"})
    out2 = tool.invoke({"url": "https://example.com/page"})

    assert "Hello cached world" in out1
    assert out1 == out2  # the cached payload is byte-for-byte the same
    # The network was hit exactly ONCE — the second call was served from cache.
    assert _CountingResp.instances == 1, (
        f"expected 1 response built, got {_CountingResp.instances}"
    )
    assert client.calls == ["https://example.com/page"]


def test_web_fetch_cache_disabled_hits_network_each_time(monkeypatch):
    """With ``cache_enabled=False`` the second fetch must reach httpx again."""
    from app.webfetch import tool as webtool

    _CountingResp.instances = 0
    client = _CountingClient()
    client.add_response(
        "https://example.com/no-cache",
        _CountingResp(
            url="https://example.com/no-cache",
            text="hi",
            headers={"content-type": "text/plain"},
        ),
    )
    client.add_response(
        "https://example.com/no-cache",
        _CountingResp(
            url="https://example.com/no-cache",
            text="hi",
            headers={"content-type": "text/plain"},
        ),
    )
    # httpx is imported lazily inside the tool, so patch the real module
    # globally — the tool's `import httpx` binds the same (patched)
    # module object.
    monkeypatch.setattr("httpx.Client", lambda *a, **k: client)

    tool = _get_tool(WebFetchConfig(cache_enabled=False))
    out1 = tool.invoke({"url": "https://example.com/no-cache"})
    out2 = tool.invoke({"url": "https://example.com/no-cache"})
    assert "hi" in out1
    assert "hi" in out2
    assert client.calls == [
        "https://example.com/no-cache",
        "https://example.com/no-cache",
    ]


def test_web_fetch_cache_keyed_by_final_url_after_redirect(monkeypatch):
    """A redirector → final URL pattern should populate the cache under the
    final URL (the post-redirect URL the server actually served)."""
    from app.webfetch import tool as webtool

    # Use literal public IPs so the SSRF guard (which calls getaddrinfo) does
    # not trip before we ever reach the redirect walk.
    REDIR = "http://93.184.216.34/jump"
    FINAL = "http://93.184.216.35/landed"

    _CountingResp.instances = 0
    client = _CountingClient()
    client.add_response(
        REDIR,
        _CountingResp(
            url=REDIR,
            is_redirect=True,
            next_url=FINAL,
        ),
    )
    client.add_response(
        FINAL,
        _CountingResp(
            url=FINAL,
            text="landed content",
            headers={"content-type": "text/plain"},
        ),
    )
    # httpx is imported lazily inside the tool, so patch the real module
    # globally — the tool's `import httpx` binds the same (patched)
    # module object.
    monkeypatch.setattr("httpx.Client", lambda *a, **k: client)

    tool = _get_tool(WebFetchConfig(cache_enabled=True))
    out1 = tool.invoke({"url": REDIR})
    out2 = tool.invoke({"url": REDIR})

    assert "landed content" in out1
    assert out1 == out2
    # First call: 2 network hits (redir + final). Second call: 0 (cached under
    # the final URL, so the second invocation short-circuits before even
    # opening an httpx.Client).
    assert client.calls == [REDIR, FINAL]
    assert _CountingResp.instances == 2  # only the first pass built responses


def test_web_fetch_does_not_cache_http_error(monkeypatch):
    """An HTTP 500 should NOT be cached — a retry should reach the network."""
    from app.webfetch import tool as webtool

    _CountingResp.instances = 0
    client = _CountingClient()
    bad = _CountingResp(
        url="http://93.184.216.34/x",
        text="",
        headers={"content-type": "text/plain"},
    )
    bad.status_code = 500
    client.add_response("http://93.184.216.34/x", bad)
    # Second call: succeed. If the first 500 had been cached, we would see
    # the cached error message instead of the new success body.
    client.add_response(
        "http://93.184.216.34/x",
        _CountingResp(
            url="http://93.184.216.34/x",
            text="now ok",
            headers={"content-type": "text/plain"},
        ),
    )
    # httpx is imported lazily inside the tool, so patch the real module
    # globally — the tool's `import httpx` binds the same (patched)
    # module object.
    monkeypatch.setattr("httpx.Client", lambda *a, **k: client)

    tool = _get_tool(WebFetchConfig(cache_enabled=True))
    out1 = tool.invoke({"url": "http://93.184.216.34/x"})
    out2 = tool.invoke({"url": "http://93.184.216.34/x"})

    assert "error" in out1.lower()  # first call saw the 500
    assert "now ok" in out2  # second call reached the network again
    assert client.calls == ["http://93.184.216.34/x", "http://93.184.216.34/x"]


def test_web_fetch_does_not_cache_empty_content(monkeypatch):
    """A page that returns no extractable text should not be cached — it may
    load later, and caching the empty result would pin a stale empty answer."""
    from app.webfetch import tool as webtool

    URL = "http://93.184.216.34/y"  # literal public IP avoids DNS lookup

    _CountingResp.instances = 0
    client = _CountingClient()
    client.add_response(
        URL,
        _CountingResp(
            url=URL,
            text="",
            headers={"content-type": "text/plain"},
        ),
    )
    client.add_response(
        URL,
        _CountingResp(
            url=URL,
            text="real content",
            headers={"content-type": "text/plain"},
        ),
    )
    # httpx is imported lazily inside the tool, so patch the real module
    # globally — the tool's `import httpx` binds the same (patched)
    # module object.
    monkeypatch.setattr("httpx.Client", lambda *a, **k: client)

    tool = _get_tool(WebFetchConfig(cache_enabled=True))
    out1 = tool.invoke({"url": URL})
    out2 = tool.invoke({"url": URL})

    assert "no extractable text" in out1.lower()
    assert "real content" in out2
    assert client.calls == [URL, URL]


# --------------------------------------------------------------------------- #
# bootstrap registration — gated by enabled (mirrors handoff)
# --------------------------------------------------------------------------- #
def test_bootstrap_registers_webfetch_tool():
    from langgraph.store.memory import InMemoryStore

    from app.tools.bootstrap import build_local_registry

    registry = build_local_registry(InMemoryStore())
    names = [d.qualified_name for d in registry.all_descriptors()]
    assert "webfetch:web_fetch" in names


def test_bootstrap_skips_webfetch_tool_when_disabled(monkeypatch):
    from langgraph.store.memory import InMemoryStore

    from app.tools import bootstrap

    monkeypatch.setattr(
        bootstrap, "load_webfetch_config", lambda: WebFetchConfig(enabled=False)
    )
    registry = bootstrap.build_local_registry(InMemoryStore())
    names = [d.qualified_name for d in registry.all_descriptors()]
    assert "webfetch:web_fetch" not in names
