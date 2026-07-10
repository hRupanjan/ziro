"""F18 — OAuth2 flows + token cache for MCP servers.

``OAuthBroker`` owns one server's tokens: discovery, an interactive
authorization-code+PKCE loopback flow OR a headless RFC 8628 device-code flow,
an on-disk token cache (``data/mcp_oauth/<server>.json``, perms 0600), and silent
refresh. ``BearerAuth`` is an ``httpx.Auth`` that injects the broker's *current*
access token per request, so a mid-session refresh applies without rebuilding the
MCP connection.

All network/browser interactions go through httpx + stdlib so the suite can mock
them; nothing here opens a real browser or socket without a stub in tests.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import os
import secrets
import time
import urllib.parse
import webbrowser
from pathlib import Path
from typing import Any, Generator

import httpx
from loguru import logger

from ziro.core.paths import resolve_user_data_dir
from ziro.tools.mcp_models import OAuthConfig

# OAuth tokens are secrets — per-user, never inside a repo (~/.ziro/mcp_oauth).
_OAUTH_DIR = resolve_user_data_dir() / "mcp_oauth"  # <root>/mcp_oauth/<server>.json, perms 0600
_EXPIRY_SKEW_S = 60  # refresh this many seconds before the token actually expires


class BearerAuth(httpx.Auth):
    """httpx.Auth that always injects the broker's *current* access token.

    Reading the live token (not a snapshot) means a refresh that happens between
    requests applies on the next call without rebuilding the MCP connection.
    """

    def __init__(self, broker: "OAuthBroker") -> None:
        self._broker = broker

    def auth_flow(
        self, request: httpx.Request
    ) -> Generator[httpx.Request, httpx.Response, None]:
        token = self._broker.current_token()
        if token:
            request.headers["Authorization"] = f"Bearer {token}"
        yield request


def _can_open_browser() -> bool:
    """True when an interactive browser/loopback flow is plausible.

    Headless hosts (CI/SSH/servers) have no DISPLAY and no usable browser; there
    the device-code flow is the only option. Conservative: any doubt → False.
    """
    if os.environ.get("MCP_OAUTH_FORCE_HEADLESS"):
        return False
    if os.name != "nt" and not os.environ.get("DISPLAY") and not os.environ.get("WAYLAND_DISPLAY"):
        return False
    try:
        webbrowser.get()
        return True
    except webbrowser.Error:
        return False


def _pkce_pair() -> tuple[str, str]:
    """Return (code_verifier, code_challenge) for PKCE S256."""
    verifier = base64.urlsafe_b64encode(secrets.token_bytes(32)).rstrip(b"=").decode("ascii")
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
    return verifier, challenge


def _verify_callback(captured: dict[str, str], expected_state: str) -> str:
    """Validate the OAuth redirect callback and return the authorization code.

    Raises ``ValueError`` if no code was captured, or if the returned ``state``
    does not match the one we sent — the anti-CSRF check. A blank/absent state
    from the callback never equals a real (non-empty) ``expected_state``, so a
    stripped-state response is rejected too. Extracted as a pure function so the
    security-critical check is unit-testable without the loopback server."""
    code = captured.get("code")
    if not code:
        raise ValueError("OAuth authorization-code flow did not capture a code")
    if captured.get("state") != expected_state:
        raise ValueError("OAuth state mismatch (possible CSRF)")
    return code


class OAuthBroker:
    """Owns one server's OAuth tokens: discovery, flow, cache, refresh."""

    def __init__(self, server_name: str, cfg: OAuthConfig) -> None:
        self.server = server_name
        self.cfg = cfg
        self._cache_path = _OAUTH_DIR / f"{server_name}.json"
        self._tok: dict[str, Any] | None = None  # {access_token, refresh_token, expires_at, ...}
        # Max seconds to wait for the PKCE loopback callback (lowered in tests).
        self._loopback_timeout_s = 300.0

    # ---- public ----------------------------------------------------------
    async def get_access_token(self) -> str:
        """Return a fresh access token, running a flow / refresh as needed."""
        self._tok = self._tok or self._load_cache()
        if self._tok and not self._near_expiry(self._tok):
            return str(self._tok["access_token"])
        if self._tok and self._tok.get("refresh_token"):
            try:
                self._tok = await self._refresh(str(self._tok["refresh_token"]))
                self._save_cache(self._tok)
                return str(self._tok["access_token"])
            except Exception as exc:  # refresh failed → fall through to a full flow
                logger.warning("OAuth refresh for '{}' failed: {}", self.server, exc)
        self._tok = await self._run_flow()  # interactive | device-code (once)
        self._save_cache(self._tok)
        return str(self._tok["access_token"])

    def current_token(self) -> str:
        return str((self._tok or {}).get("access_token", ""))

    # ---- token cache (0600) ---------------------------------------------
    def _load_cache(self) -> dict[str, Any] | None:
        if not self._cache_path.exists():
            return None
        try:
            import json

            with open(self._cache_path, encoding="utf-8") as fh:
                data: dict[str, Any] = json.load(fh)
            return data
        except Exception as exc:
            logger.warning("OAuth cache read for '{}' failed: {}", self.server, exc)
            return None

    def _save_cache(self, tok: dict[str, Any]) -> None:
        import json

        _OAUTH_DIR.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(_OAUTH_DIR, 0o700)
        except OSError:
            pass  # Windows has no POSIX perms; best-effort only.
        payload = json.dumps(tok).encode("utf-8")
        # Write 0600 atomically: open with restrictive mode, truncate, write.
        fd = os.open(str(self._cache_path), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            os.write(fd, payload)
        finally:
            os.close(fd)
        try:
            os.chmod(self._cache_path, 0o600)
        except OSError:
            pass

    @staticmethod
    def _near_expiry(tok: dict[str, Any]) -> bool:
        exp = tok.get("expires_at")
        if exp is None:
            return False  # no expiry info → assume usable
        return time.time() >= (float(exp) - _EXPIRY_SKEW_S)

    @staticmethod
    def _normalize(raw: dict[str, Any]) -> dict[str, Any]:
        """Add an absolute ``expires_at`` from a relative ``expires_in``."""
        tok = dict(raw)
        if "expires_in" in tok and "expires_at" not in tok:
            try:
                tok["expires_at"] = time.time() + float(tok["expires_in"])
            except (TypeError, ValueError):
                pass
        return tok

    # ---- discovery -------------------------------------------------------
    async def _discover(self) -> dict[str, Any]:
        """Resolve {authorization_endpoint, token_endpoint, device_authorization_endpoint}.

        Pinned endpoints in the config win; otherwise fetch the RFC 8414 document.
        """
        meta: dict[str, Any] = {}
        if self.cfg.discovery_url:
            async with httpx.AsyncClient() as client:
                resp = await client.get(self.cfg.discovery_url)
                resp.raise_for_status()
                meta = dict(resp.json())
        # Pinned endpoints override discovery.
        if self.cfg.authorization_url:
            meta["authorization_endpoint"] = self.cfg.authorization_url
        if self.cfg.token_url:
            meta["token_endpoint"] = self.cfg.token_url
        if self.cfg.device_authorization_url:
            meta["device_authorization_endpoint"] = self.cfg.device_authorization_url
        return meta

    # ---- flow selection --------------------------------------------------
    async def _run_flow(self) -> dict[str, Any]:
        meta = await self._discover()
        flow = self.cfg.flow
        if flow == "auto":
            flow = "authorization_code" if _can_open_browser() else "device_code"
        if flow == "device_code":
            return await self._device_code(meta)
        return await self._authorization_code_pkce(meta)

    # ---- refresh ---------------------------------------------------------
    async def _refresh(self, refresh_token: str) -> dict[str, Any]:
        meta = await self._discover()
        token_url = meta.get("token_endpoint")
        if not token_url:
            raise ValueError("no token endpoint for refresh")
        data = {
            "grant_type": "refresh_token",
            "refresh_token": refresh_token,
            "client_id": self.cfg.client_id,
        }
        if self.cfg.client_secret:
            data["client_secret"] = self.cfg.client_secret
        async with httpx.AsyncClient() as client:
            resp = await client.post(token_url, data=data)
            resp.raise_for_status()
            tok = self._normalize(dict(resp.json()))
        # Carry the refresh token forward if the server didn't return a new one.
        tok.setdefault("refresh_token", refresh_token)
        return tok

    # ---- authorization-code + PKCE (interactive, loopback) ---------------
    async def _authorization_code_pkce(self, meta: dict[str, Any]) -> dict[str, Any]:
        import http.server
        import threading

        auth_ep = meta.get("authorization_endpoint")
        token_ep = meta.get("token_endpoint")
        if not auth_ep or not token_ep:
            raise ValueError("authorization-code flow requires authorization+token endpoints")

        verifier, challenge = _pkce_pair()
        state = secrets.token_urlsafe(16)
        captured: dict[str, str] = {}

        class _Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self) -> None:  # noqa: N802
                parsed = urllib.parse.urlparse(self.path)
                params = urllib.parse.parse_qs(parsed.query)
                if "code" in params:
                    captured["code"] = params["code"][0]
                    captured["state"] = params.get("state", [""])[0]
                self.send_response(200)
                self.send_header("Content-Type", "text/html")
                self.end_headers()
                self.wfile.write(b"<html><body>You may close this window.</body></html>")

            def log_message(self, *args: Any) -> None:  # silence stdlib logging
                pass

        server = http.server.HTTPServer(("127.0.0.1", self.cfg.redirect_port), _Handler)
        port = server.server_address[1]
        redirect_uri = f"http://127.0.0.1:{port}/callback"
        try:
            query = urllib.parse.urlencode(
                {
                    "response_type": "code",
                    "client_id": self.cfg.client_id,
                    "redirect_uri": redirect_uri,
                    "scope": " ".join(self.cfg.scopes),
                    "state": state,
                    "code_challenge": challenge,
                    "code_challenge_method": "S256",
                }
            )
            auth_url = f"{auth_ep}?{query}"
            logger.info("OAuth '{}': opening browser for authorization", self.server)
            webbrowser.open(auth_url)
            # Serve exactly one request (the callback), then tear down in finally.
            server.timeout = self._loopback_timeout_s
            t = threading.Thread(target=server.handle_request, daemon=True)
            t.start()
            t.join(timeout=self._loopback_timeout_s)
        finally:
            server.server_close()

        code = _verify_callback(captured, state)

        data = {
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": redirect_uri,
            "client_id": self.cfg.client_id,
            "code_verifier": verifier,
        }
        if self.cfg.client_secret:
            data["client_secret"] = self.cfg.client_secret
        async with httpx.AsyncClient() as client:
            resp = await client.post(token_ep, data=data)
            resp.raise_for_status()
            return self._normalize(dict(resp.json()))

    # ---- device-code (RFC 8628, headless) --------------------------------
    async def _device_code(self, meta: dict[str, Any]) -> dict[str, Any]:
        device_ep = meta.get("device_authorization_endpoint")
        token_ep = meta.get("token_endpoint")
        if not device_ep or not token_ep:
            raise ValueError("device-code flow requires device-authorization+token endpoints")

        async with httpx.AsyncClient() as client:
            dev_resp = await client.post(
                device_ep,
                data={"client_id": self.cfg.client_id, "scope": " ".join(self.cfg.scopes)},
            )
            dev_resp.raise_for_status()
            dev = dict(dev_resp.json())

        verification_uri = dev.get("verification_uri") or dev.get("verification_url", "")
        user_code = dev.get("user_code", "")
        # Rendered to the operator (TUI modal / REPL line).
        logger.info(
            "OAuth '{}': visit {} and enter code {}",
            self.server,
            verification_uri,
            user_code,
        )
        print(f"[MCP OAuth] To authorize '{self.server}', visit {verification_uri} "
              f"and enter code: {user_code}")

        device_code = dev["device_code"]
        interval = int(dev.get("interval", 5))
        expires_in = int(dev.get("expires_in", 300))
        deadline = time.time() + expires_in

        async with httpx.AsyncClient() as client:
            while time.time() < deadline:
                await asyncio.sleep(interval)
                data = {
                    "grant_type": "urn:ietf:params:oauth:grant-type:device_code",
                    "device_code": device_code,
                    "client_id": self.cfg.client_id,
                }
                if self.cfg.client_secret:
                    data["client_secret"] = self.cfg.client_secret
                poll = await client.post(token_ep, data=data)
                body = dict(poll.json())
                err = body.get("error")
                if err is None:
                    return self._normalize(body)
                if err == "authorization_pending":
                    continue
                if err == "slow_down":
                    interval += 5
                    continue
                raise ValueError(f"device-code flow failed: {err}")
        raise TimeoutError("device-code flow expired before authorization")
