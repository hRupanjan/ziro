"""F18 — OAuth flows + token cache + connection overlay.

Fully offline: httpx is driven through a MockTransport against a fake auth server;
the browser launch and the loopback callback are stubbed; the device-poll sleep is
patched to 0. No real network, browser, or socket.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import os
import time
from pathlib import Path

import httpx
import pytest

from ziro.tools import oauth as oauth_mod
from ziro.tools.mcp_models import OAuthConfig
from ziro.tools.oauth import BearerAuth, OAuthBroker, _pkce_pair


@pytest.fixture(autouse=True)
def _tmp_oauth_dir(tmp_path, monkeypatch):
    """Point the token cache at a tmp dir so tests never touch data/mcp_oauth/."""
    d = tmp_path / "mcp_oauth"
    monkeypatch.setattr(oauth_mod, "_OAUTH_DIR", d)
    return d


def _mock_client_factory(handler):
    """Return a patched httpx.AsyncClient whose transport routes through ``handler``."""
    transport = httpx.MockTransport(handler)

    class _Client(httpx.AsyncClient):
        def __init__(self, *a, **k):
            k["transport"] = transport
            super().__init__(*a, **k)

    return _Client


# ---------------------------------------------------------------------------
# PKCE primitive
# ---------------------------------------------------------------------------

def test_pkce_challenge_is_s256_of_verifier():
    verifier, challenge = _pkce_pair()
    expected = base64.urlsafe_b64encode(
        hashlib.sha256(verifier.encode()).digest()
    ).rstrip(b"=").decode()
    assert challenge == expected
    assert "=" not in verifier and "=" not in challenge


# ---------------------------------------------------------------------------
# state (anti-CSRF) verification — the callback check (advisory R3)
# ---------------------------------------------------------------------------

def test_verify_callback_state_match_returns_code():
    from ziro.tools.oauth import _verify_callback

    assert _verify_callback({"code": "abc", "state": "S"}, "S") == "abc"


def test_verify_callback_state_mismatch_rejected():
    from ziro.tools.oauth import _verify_callback

    with pytest.raises(ValueError, match="state mismatch"):
        _verify_callback({"code": "abc", "state": "ATTACKER"}, "S")


def test_verify_callback_missing_state_rejected():
    """A callback that dropped the state param must not pass against a real state."""
    from ziro.tools.oauth import _verify_callback

    with pytest.raises(ValueError, match="state mismatch"):
        _verify_callback({"code": "abc", "state": ""}, "S")
    with pytest.raises(ValueError, match="state mismatch"):
        _verify_callback({"code": "abc"}, "S")


def test_verify_callback_missing_code_rejected():
    from ziro.tools.oauth import _verify_callback

    with pytest.raises(ValueError, match="did not capture a code"):
        _verify_callback({"state": "S"}, "S")


# ---------------------------------------------------------------------------
# Token cache
# ---------------------------------------------------------------------------

def test_save_cache_then_load_roundtrip(_tmp_oauth_dir):
    broker = OAuthBroker("srv", OAuthConfig(client_id="c"))
    tok = {"access_token": "abc", "expires_at": time.time() + 9999}
    broker._save_cache(tok)
    assert (_tmp_oauth_dir / "srv.json").exists()
    loaded = broker._load_cache()
    assert loaded["access_token"] == "abc"


@pytest.mark.skipif(os.name == "nt", reason="POSIX file perms only")
def test_cache_file_is_0600(_tmp_oauth_dir):
    broker = OAuthBroker("srv", OAuthConfig(client_id="c"))
    broker._save_cache({"access_token": "x"})
    mode = (_tmp_oauth_dir / "srv.json").stat().st_mode & 0o777
    assert mode == 0o600


def test_get_access_token_returns_cached_when_fresh(_tmp_oauth_dir):
    broker = OAuthBroker("srv", OAuthConfig(client_id="c"))
    broker._save_cache({"access_token": "cached", "expires_at": time.time() + 9999})
    assert asyncio.run(broker.get_access_token()) == "cached"


def test_near_expiry_detection():
    assert OAuthBroker._near_expiry({"expires_at": time.time() + 10}) is True
    assert OAuthBroker._near_expiry({"expires_at": time.time() + 9999}) is False
    assert OAuthBroker._near_expiry({}) is False  # no expiry → usable


# ---------------------------------------------------------------------------
# Refresh
# ---------------------------------------------------------------------------

def test_near_expiry_triggers_refresh(monkeypatch, _tmp_oauth_dir):
    cfg = OAuthConfig(client_id="c", token_url="https://auth/token")
    broker = OAuthBroker("srv", cfg)
    broker._save_cache(
        {"access_token": "old", "refresh_token": "rt", "expires_at": time.time() - 5}
    )

    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        seen["body"] = request.content.decode()
        return httpx.Response(200, json={"access_token": "new", "expires_in": 3600})

    monkeypatch.setattr(oauth_mod.httpx, "AsyncClient", _mock_client_factory(handler))
    tok = asyncio.run(broker.get_access_token())
    assert tok == "new"
    assert "grant_type=refresh_token" in seen["body"]


def test_failed_refresh_falls_back_to_full_flow(monkeypatch, _tmp_oauth_dir):
    cfg = OAuthConfig(
        client_id="c",
        token_url="https://auth/token",
        device_authorization_url="https://auth/device",
        flow="device_code",
    )
    broker = OAuthBroker("srv", cfg)
    broker._save_cache(
        {"access_token": "old", "refresh_token": "rt", "expires_at": time.time() - 5}
    )

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url.endswith("/token") and b"refresh_token" in request.content:
            return httpx.Response(400, json={"error": "invalid_grant"})
        if url.endswith("/device"):
            return httpx.Response(
                200,
                json={
                    "device_code": "dc",
                    "user_code": "WXYZ",
                    "verification_uri": "https://auth/activate",
                    "interval": 0,
                    "expires_in": 60,
                },
            )
        # token poll → success
        return httpx.Response(200, json={"access_token": "fresh", "expires_in": 3600})

    monkeypatch.setattr(oauth_mod.httpx, "AsyncClient", _mock_client_factory(handler))
    monkeypatch.setattr(oauth_mod.asyncio, "sleep", _async_noop)
    tok = asyncio.run(broker.get_access_token())
    assert tok == "fresh"


async def _async_noop(*a, **k):
    return None


# ---------------------------------------------------------------------------
# Device-code flow
# ---------------------------------------------------------------------------

def test_device_code_flow_polls_and_succeeds(monkeypatch, _tmp_oauth_dir):
    cfg = OAuthConfig(
        client_id="c",
        token_url="https://auth/token",
        device_authorization_url="https://auth/device",
        flow="device_code",
    )
    broker = OAuthBroker("srv", cfg)
    state = {"polls": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url.endswith("/device"):
            return httpx.Response(
                200,
                json={
                    "device_code": "dc",
                    "user_code": "ABCD",
                    "verification_uri": "https://auth/activate",
                    "interval": 0,
                    "expires_in": 60,
                },
            )
        # token endpoint: pending twice, then success
        state["polls"] += 1
        if state["polls"] < 3:
            return httpx.Response(400, json={"error": "authorization_pending"})
        return httpx.Response(200, json={"access_token": "dev-token", "expires_in": 3600})

    monkeypatch.setattr(oauth_mod.httpx, "AsyncClient", _mock_client_factory(handler))
    monkeypatch.setattr(oauth_mod.asyncio, "sleep", _async_noop)
    tok = asyncio.run(broker.get_access_token())
    assert tok == "dev-token"
    assert state["polls"] >= 3


def test_device_code_honors_slow_down(monkeypatch, _tmp_oauth_dir):
    cfg = OAuthConfig(
        client_id="c",
        token_url="https://auth/token",
        device_authorization_url="https://auth/device",
        flow="device_code",
    )
    broker = OAuthBroker("srv", cfg)
    state = {"polls": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url.endswith("/device"):
            return httpx.Response(
                200,
                json={"device_code": "dc", "user_code": "X", "verification_uri": "u",
                      "interval": 0, "expires_in": 60},
            )
        state["polls"] += 1
        if state["polls"] == 1:
            return httpx.Response(400, json={"error": "slow_down"})
        return httpx.Response(200, json={"access_token": "ok", "expires_in": 3600})

    monkeypatch.setattr(oauth_mod.httpx, "AsyncClient", _mock_client_factory(handler))
    monkeypatch.setattr(oauth_mod.asyncio, "sleep", _async_noop)
    assert asyncio.run(broker.get_access_token()) == "ok"


def test_device_code_expiry_raises(monkeypatch, _tmp_oauth_dir):
    cfg = OAuthConfig(
        client_id="c",
        token_url="https://auth/token",
        device_authorization_url="https://auth/device",
        flow="device_code",
    )
    broker = OAuthBroker("srv", cfg)

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url.endswith("/device"):
            return httpx.Response(
                200,
                json={"device_code": "dc", "user_code": "X", "verification_uri": "u",
                      "interval": 0, "expires_in": 0},  # already expired
            )
        return httpx.Response(400, json={"error": "authorization_pending"})

    monkeypatch.setattr(oauth_mod.httpx, "AsyncClient", _mock_client_factory(handler))
    monkeypatch.setattr(oauth_mod.asyncio, "sleep", _async_noop)
    with pytest.raises(TimeoutError):
        asyncio.run(broker.get_access_token())


# ---------------------------------------------------------------------------
# Authorization-code + PKCE flow
# ---------------------------------------------------------------------------

def test_authorization_code_pkce_flow(monkeypatch, _tmp_oauth_dir):
    cfg = OAuthConfig(
        client_id="c",
        authorization_url="https://auth/authorize",
        token_url="https://auth/token",
        flow="authorization_code",
        redirect_port=0,
    )
    broker = OAuthBroker("srv", cfg)
    broker._loopback_timeout_s = 10.0  # fail fast instead of the 300s default

    # Stub the loopback callback: when the broker "opens the browser", emulate the
    # provider redirecting back with code+state by hitting the running loopback
    # server over a *real* socket (urllib — independent of the mocked httpx).
    import threading
    import urllib.parse
    import urllib.request

    def fake_open(url):
        q = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)
        redirect = q["redirect_uri"][0]
        port = urllib.parse.urlparse(redirect).port

        def _hit():
            time.sleep(0.1)  # let the broker's handle_request begin listening
            try:
                urllib.request.urlopen(
                    f"http://127.0.0.1:{port}/callback?code=AUTHCODE&state={q['state'][0]}",
                    timeout=5,
                )
            except Exception:
                pass

        threading.Thread(target=_hit, daemon=True).start()

    monkeypatch.setattr(oauth_mod.webbrowser, "open", fake_open)

    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["body"] = request.content.decode()
        return httpx.Response(200, json={"access_token": "pkce-token", "expires_in": 3600})

    monkeypatch.setattr(oauth_mod.httpx, "AsyncClient", _mock_client_factory(handler))
    tok = asyncio.run(broker.get_access_token())
    assert tok == "pkce-token"
    assert "code=AUTHCODE" in seen["body"]
    assert "code_verifier=" in seen["body"]


# ---------------------------------------------------------------------------
# Discovery
# ---------------------------------------------------------------------------

def test_discovery_fetches_well_known(monkeypatch, _tmp_oauth_dir):
    cfg = OAuthConfig(
        client_id="c",
        discovery_url="https://auth/.well-known/oauth-authorization-server",
    )
    broker = OAuthBroker("srv", cfg)

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "authorization_endpoint": "https://auth/authorize",
                "token_endpoint": "https://auth/token",
            },
        )

    monkeypatch.setattr(oauth_mod.httpx, "AsyncClient", _mock_client_factory(handler))
    meta = asyncio.run(broker._discover())
    assert meta["token_endpoint"] == "https://auth/token"


def test_pinned_endpoints_override_discovery(monkeypatch, _tmp_oauth_dir):
    cfg = OAuthConfig(
        client_id="c",
        discovery_url="https://auth/.well-known/oauth-authorization-server",
        token_url="https://pinned/token",
    )
    broker = OAuthBroker("srv", cfg)

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"token_endpoint": "https://discovered/token"})

    monkeypatch.setattr(oauth_mod.httpx, "AsyncClient", _mock_client_factory(handler))
    meta = asyncio.run(broker._discover())
    assert meta["token_endpoint"] == "https://pinned/token"


# ---------------------------------------------------------------------------
# BearerAuth
# ---------------------------------------------------------------------------

def test_bearer_auth_injects_current_token():
    cfg = OAuthConfig(client_id="c")
    broker = OAuthBroker("srv", cfg)
    broker._tok = {"access_token": "live-token"}
    auth = BearerAuth(broker)
    req = httpx.Request("GET", "https://x")
    flow = auth.auth_flow(req)
    out = next(flow)
    assert out.headers["Authorization"] == "Bearer live-token"


def test_bearer_auth_reads_refreshed_token():
    """A refresh between requests applies without rebuilding the connection."""
    cfg = OAuthConfig(client_id="c")
    broker = OAuthBroker("srv", cfg)
    broker._tok = {"access_token": "t1"}
    auth = BearerAuth(broker)
    r1 = next(auth.auth_flow(httpx.Request("GET", "https://x")))
    assert r1.headers["Authorization"] == "Bearer t1"
    broker._tok = {"access_token": "t2"}  # simulate refresh
    r2 = next(auth.auth_flow(httpx.Request("GET", "https://x")))
    assert r2.headers["Authorization"] == "Bearer t2"


# ---------------------------------------------------------------------------
# Connection overlay (mcp_client)
# ---------------------------------------------------------------------------

def test_build_connection_oauth_native_auth(monkeypatch):
    from ziro.tools import mcp_client

    async def fake_token(self):
        return "TOK"

    monkeypatch.setattr(OAuthBroker, "get_access_token", fake_token)
    monkeypatch.setattr(mcp_client, "_adapter_supports_native_auth", lambda: True)

    cfg = {
        "transport": "streamable_http",
        "url": "https://mcp/x",
        "auth": {"type": "oauth", "client_id": "c"},
        "__server_name__": "linear",
    }
    conn = asyncio.run(mcp_client._build_connection(cfg))
    assert isinstance(conn["auth"], BearerAuth)
    assert "Authorization" not in conn.get("headers", {})


def test_build_connection_oauth_header_fallback(monkeypatch):
    from ziro.tools import mcp_client

    async def fake_token(self):
        return "TOK"

    monkeypatch.setattr(OAuthBroker, "get_access_token", fake_token)
    monkeypatch.setattr(mcp_client, "_adapter_supports_native_auth", lambda: False)

    cfg = {
        "transport": "streamable_http",
        "url": "https://mcp/x",
        "auth": {"type": "oauth", "client_id": "c"},
        "__server_name__": "linear",
    }
    conn = asyncio.run(mcp_client._build_connection(cfg))
    assert conn["headers"]["Authorization"] == "Bearer TOK"
    assert "auth" not in conn


def test_build_connection_oauth_on_stdio_raises():
    from ziro.tools import mcp_client

    cfg = {
        "transport": "stdio",
        "command": "x",
        "args": [],
        "auth": {"type": "oauth", "client_id": "c"},
        "__server_name__": "bad",
    }
    with pytest.raises(ValueError, match="OAuth is only supported"):
        asyncio.run(mcp_client._build_connection(cfg))


def test_token_never_in_logs(monkeypatch, caplog, _tmp_oauth_dir):
    """The access token must not be logged during a flow."""
    import logging

    from loguru import logger as _loguru

    cfg = OAuthConfig(
        client_id="c",
        token_url="https://auth/token",
        device_authorization_url="https://auth/device",
        flow="device_code",
    )
    broker = OAuthBroker("srv", cfg)

    def handler(request: httpx.Request) -> httpx.Response:
        if str(request.url).endswith("/device"):
            return httpx.Response(
                200,
                json={"device_code": "dc", "user_code": "X", "verification_uri": "u",
                      "interval": 0, "expires_in": 60},
            )
        return httpx.Response(200, json={"access_token": "SUPERSECRET", "expires_in": 3600})

    monkeypatch.setattr(oauth_mod.httpx, "AsyncClient", _mock_client_factory(handler))
    monkeypatch.setattr(oauth_mod.asyncio, "sleep", _async_noop)

    class _H(logging.Handler):
        def emit(self, record):
            logging.getLogger(record.name).handle(record)

    sink = _loguru.add(_H(), level=0, format="{message}")
    try:
        with caplog.at_level(logging.DEBUG):
            tok = asyncio.run(broker.get_access_token())
    finally:
        _loguru.remove(sink)
    assert tok == "SUPERSECRET"
    assert "SUPERSECRET" not in caplog.text


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
