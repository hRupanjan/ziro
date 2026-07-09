"""F18 — MCP connection models.

``ServerStatus`` is the observable per-server snapshot the F17 control panel
renders and ``McpManager`` returns from every mutating call. Tokens never appear
here. ``OAuthConfig`` is the ``auth:`` overlay on a server entry in
``mcp_servers.yaml``.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel

ServerState = Literal["disconnected", "connecting", "connected", "error"]
Transport = Literal["stdio", "sse", "streamable_http", "websocket"]
AuthKind = Literal["none", "headers", "oauth"]


class ToolSpec(BaseModel):
    """One tool's peekable surface for the F17 panel: function name, argument
    signature, and description. Filled by ``McpManager`` from its registry on
    connect; carries no token material."""

    name: str
    args: str = ""  # e.g. "query: str, k?: int" (from the registry args_summary)
    description: str = ""


class ServerStatus(BaseModel):
    """Immutable per-server snapshot. Returned from connect/disconnect/reconnect
    and ``status()``. Carries no token material."""

    name: str
    state: ServerState = "disconnected"
    transport: Transport = "stdio"
    auth_kind: AuthKind = "none"
    tool_count: int = 0
    tools: list[str] = []  # qualified names: "<server>:<tool>"
    tool_specs: list[ToolSpec] = []  # richer per-tool metadata for the peek modal
    last_error: str | None = None


class OAuthConfig(BaseModel):
    """The ``auth:`` overlay for an OAuth-protected MCP server.

    Either provide an RFC 8414 ``discovery_url`` (preferred) or pin the endpoints
    explicitly. ``flow: auto`` picks device-code when headless (no browser/redirect).
    """

    type: Literal["oauth"] = "oauth"
    client_id: str
    client_secret: str | None = None  # confidential clients only; public clients use PKCE
    scopes: list[str] = []
    # Either provide an RFC 8414 discovery URL (preferred) …
    discovery_url: str | None = None  # …/.well-known/oauth-authorization-server
    # … or pin endpoints explicitly:
    authorization_url: str | None = None
    token_url: str | None = None
    device_authorization_url: str | None = None
    # Flow selection: "auto" picks device-code when headless (no browser/redirect).
    flow: Literal["auto", "authorization_code", "device_code"] = "auto"
    redirect_port: int = 0  # 0 → OS picks a free loopback port (PKCE flow)


def auth_kind_of(cfg: dict) -> AuthKind:
    """Classify a server entry's auth: 'oauth', 'headers', or 'none'."""
    auth = cfg.get("auth")
    if isinstance(auth, dict) and auth.get("type") == "oauth":
        return "oauth"
    if cfg.get("headers"):
        return "headers"
    return "none"
