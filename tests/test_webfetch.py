"""Tests for F-webfetch — the ``web_fetch`` deferred tool, its policy model,
per-file config fallback, SSRF/scheme guards, truncation, and the bootstrap
registration gate (mirrors ``test_handoff.py``).

Two gotchas that have already been rediscovered the hard way in a past session
(langfuse ``test-104``) when adding new tests to this file — read this before
writing another one instead of re-deriving them from scratch:

1. ``httpx`` is imported LAZILY inside ``web_fetch`` (``app/webfetch/tool.py``),
   not at module scope. ``monkeypatch.setattr(webtool.httpx, "Client", ...)``
   fails with ``AttributeError: module 'ziro.webfetch.tool' has no attribute
   'httpx'``. Patch the real module globally instead — the lazy ``import httpx``
   binds the same object: ``monkeypatch.setattr("httpx.Client", ...)`` (see
   ``test_redirect_to_private_host_is_refused`` below).
2. The SSRF guard (``_host_is_blocked``) does a REAL ``socket.getaddrinfo`` DNS
   lookup. Fictional test domains (``example.test``, ``redir.test``, ...) get
   refused with "could not be resolved" instead of exercising the logic under
   test. Use literal public IPs, or monkeypatch
   ``webtool.socket.getaddrinfo`` when you need a specific resolved address
   (see ``test_host_block_unwraps_ipv4_mapped_ipv6`` below).
"""

from __future__ import annotations

import os
import tempfile

from ziro.webfetch.models import WebFetchConfig
from ziro.webfetch.tool import _html_to_text, _validate, make_webfetch_tools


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
    from ziro.core.config import load_webfetch_config

    cfg = load_webfetch_config("definitely_missing_webfetch_policy.yaml")
    assert isinstance(cfg, WebFetchConfig)
    assert cfg.enabled is True


def test_load_webfetch_config_reads_file():
    from ziro.core.config import load_webfetch_config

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
    from ziro.core.agent_profiles import get_agent_profile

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

    from ziro.webfetch import tool as webtool

    def fake_getaddrinfo(host, *a, **k):
        # AF_INET6 sockaddr is (addr, port, flowinfo, scopeid)
        return [(_socket.AF_INET6, None, None, "", ("::ffff:127.0.0.1", 0, 0, 0))]

    monkeypatch.setattr(webtool.socket, "getaddrinfo", fake_getaddrinfo)
    assert _validate("http://mapped.test/x", WebFetchConfig()) is not None


def test_redirect_to_private_host_is_refused(monkeypatch):
    """A 30x to a private host must be refused — each hop is vetted BEFORE the
    request fires, so the private target is never actually fetched."""

    class _FakeResp:
        is_redirect = True
        headers = {"location": "http://127.0.0.1/internal"}

    class _FakeClient:
        def __init__(self, *a, **k):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def get(self, url, headers=None, extensions=None):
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


def test_pinned_get_connects_to_vetted_ip(monkeypatch):
    """R5: the request connects to the vetted IP literal (Host + SNI preserved),
    NOT the hostname — so no second DNS lookup at connect time can rebind."""
    import socket as _socket

    from ziro.webfetch import tool as webtool

    monkeypatch.setattr(
        webtool.socket,
        "getaddrinfo",
        lambda host, port, **k: [(_socket.AF_INET, None, None, "", ("93.184.216.34", port))],
    )

    seen = {}

    class _Resp:
        is_redirect = False
        headers = {"content-type": "text/plain"}
        text = "hello"

        def raise_for_status(self):
            pass

    class _FakeClient:
        def __init__(self, *a, **k):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def get(self, url, headers=None, extensions=None):
            seen["url"] = url
            seen["headers"] = headers or {}
            seen["ext"] = extensions or {}
            return _Resp()

    monkeypatch.setattr("httpx.Client", _FakeClient)
    out = _get_tool().invoke({"url": "https://example.com/path?q=1"})
    assert "hello" in out
    # connected to the IP:port literal, not example.com
    assert seen["url"] == "https://93.184.216.34:443/path?q=1"
    assert seen["headers"].get("Host") == "example.com"
    assert seen["ext"].get("sni_hostname") == "example.com"  # TLS still verifies the hostname


def test_dns_rebind_second_lookup_cannot_change_target(monkeypatch):
    """Even if resolution flips public→private between calls, the vetted IP from the
    single lookup is what we connect to; a private IP surfaced later is unused."""
    import socket as _socket

    from ziro.webfetch import tool as webtool

    calls = {"n": 0}

    def flipping(host, port, **k):
        calls["n"] += 1
        # first lookup public, any later lookup private (the rebind)
        addr = "93.184.216.34" if calls["n"] == 1 else "127.0.0.1"
        return [(_socket.AF_INET, None, None, "", (addr, port))]

    monkeypatch.setattr(webtool.socket, "getaddrinfo", flipping)

    class _Resp:
        is_redirect = False
        headers = {"content-type": "text/plain"}
        text = "ok"

        def raise_for_status(self):
            pass

    seen = {}

    class _FakeClient:
        def __init__(self, *a, **k):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def get(self, url, headers=None, extensions=None):
            seen["url"] = url
            return _Resp()

    monkeypatch.setattr("httpx.Client", _FakeClient)
    out = _get_tool().invoke({"url": "http://example.com/x"})
    assert "ok" in out
    assert "93.184.216.34" in seen["url"]  # connected to the vetted public IP
    assert "127.0.0.1" not in seen["url"]  # the rebind IP was never used


# --------------------------------------------------------------------------- #
# bootstrap registration — gated by enabled (mirrors handoff)
# --------------------------------------------------------------------------- #
def test_bootstrap_registers_webfetch_tool():
    from langgraph.store.memory import InMemoryStore

    from ziro.tools.bootstrap import build_local_registry

    registry = build_local_registry(InMemoryStore())
    names = [d.qualified_name for d in registry.all_descriptors()]
    assert "webfetch:web_fetch" in names


def test_bootstrap_skips_webfetch_tool_when_disabled(monkeypatch):
    from langgraph.store.memory import InMemoryStore

    from ziro.tools import bootstrap

    monkeypatch.setattr(
        bootstrap, "load_webfetch_config", lambda: WebFetchConfig(enabled=False)
    )
    registry = bootstrap.build_local_registry(InMemoryStore())
    names = [d.qualified_name for d in registry.all_descriptors()]
    assert "webfetch:web_fetch" not in names


def test_classify_refuses_the_shared_address_range_python_calls_not_private():
    from ziro.webfetch.tool import _classify

    assert _classify("100.100.100.200") and _classify("100.64.0.1") and _classify("::ffff:100.100.100.200")
    assert not _classify("93.184.216.34")


def test_classify_unwraps_ipv6_forms_that_embed_ipv4():
    from ziro.webfetch.tool import _classify

    for addr in ("2002:7f00:1::1", "2002:a9fe:a9fe::1", "2001:0:4136:e378:8000:63bf:80ff:fffe",  # 6to4, Teredo (127.0.0.1)
                 "64:ff9b::7f00:1", "64:ff9b::a9fe:a9fe", "::7f00:1", "::ffff:7f00:1"):  # NAT64, compatible, mapped
        assert _classify(addr), addr
    assert not _classify("2002:5db8:d822::1")  # 6to4 of 93.184.216.34
    assert not _classify("64:ff9b::5db8:d822")
