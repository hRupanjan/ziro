"""F18 — MCP connection models.

``ServerStatus`` is the observable per-server snapshot the F17 control panel
renders and ``McpManager`` returns from every mutating call. Tokens never appear
here. ``OAuthConfig`` is the ``auth:`` overlay on a server entry in
``mcp_servers.yaml``.
"""

from __future__ import annotations

import copy
from collections.abc import Mapping
from typing import Annotated, Literal, TypeVar, Union

from pydantic import BaseModel, BeforeValidator, Field, StringConstraints, ValidationError

from ziro.core.agent_models import _StrList
from ziro.schemas.lenient import logger, validate_lenient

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


# The spec allows a ``${VAR}`` token in a non-string field. The loader expands
# tokens only in ``args``, ``url``, ``env``, ``headers`` and ``command``, so in
# ``timeout_s`` / ``enabled`` it is accepted but read as before: the timeout
# falls back to its default and the server stays enabled.
EnvToken = Annotated[str, StringConstraints(pattern=r"^\$\{[A-Za-z_][A-Za-z0-9_]*\}$")]


def _is_not_false(value: object) -> bool:
    # The runtime reads ``enabled`` as ``value is not False``: 0 and "false" are on.
    return value is not False


class _ServerBase(BaseModel):
    enabled: Annotated[bool | EnvToken, BeforeValidator(_is_not_false)] = Field(
        default=True, description="false skips this server."
    )
    timeout_s: float | EnvToken | None = Field(
        default=None, description="Per-call timeout in seconds. Invalid or unset uses the default."
    )
    allowlist: _StrList | None = Field(
        default=None, description="Only these tool names from the server are exposed."
    )


def _args(value: object) -> object:
    # Positional, so an item is never dropped: YAML ``8080`` means "8080". A
    # shape that cannot be argv removes the whole server (see validate_mcp).
    if isinstance(value, str):
        return [value]
    if isinstance(value, list):
        return [v if isinstance(v, str) else str(v) for v in value]
    return value


class StdioServer(_ServerBase):
    transport: Literal["stdio"] = "stdio"
    command: str | None = Field(default=None, description="Executable to spawn.")
    args: Annotated[
        list[str], BeforeValidator(_args, json_schema_input_type=list[str | int | float] | str)
    ] = Field(default_factory=list, description="Arguments for command.")
    env: dict[str, str] = Field(
        default_factory=dict, description="Extra environment variables for the process."
    )
    inherit_env: bool = Field(
        default=False,
        description="Migration opt-out: pass the whole environment (keys included), as before F57. "
        "Prefer listing what the server needs under secrets.",
    )
    secrets: _StrList = Field(
        default_factory=list,
        description="Secret names granted to the process: each value is read from the secret store "
        "into its environment. Nothing else from the store or the shell's keys reaches it.",
    )


def _oauth_type(value: object) -> object:
    # OAuthConfig defaults ``type`` to oauth, but the runtime checks the dict for
    # ``type: oauth``; setting it here keeps it in the dumped entry, so written
    # auth is always applied, never silently skipped.
    if isinstance(value, Mapping) and "type" not in value:
        return {**value, "type": "oauth"}
    return value


class _RemoteServer(_ServerBase):
    url: str | None = Field(default=None, description="Server endpoint.")
    headers: dict[str, str] = Field(default_factory=dict, description="HTTP headers sent on every request.")
    auth: Annotated[OAuthConfig | None, BeforeValidator(_oauth_type)] = Field(
        default=None, description="OAuth settings for this server."
    )


class SseServer(_RemoteServer):
    transport: Literal["sse"]


class HttpServer(_RemoteServer):
    transport: Literal["streamable_http"]


class WebsocketServer(_ServerBase):
    transport: Literal["websocket"]
    url: str | None = Field(default=None, description="Server endpoint.")


def _default_transport(value: object) -> object:
    # A missing transport has always meant stdio.
    if isinstance(value, Mapping) and "transport" not in value:
        return {**value, "transport": "stdio"}
    return value


McpServerSpec = Annotated[
    Union[StdioServer, SseServer, HttpServer, WebsocketServer],
    Field(discriminator="transport"),
    BeforeValidator(_default_transport),
]


class McpSelector(BaseModel):
    """An agent's ``mcp`` section: which catalog servers it uses, plus private ones."""

    enable: _StrList | None = Field(
        default=None, description="Globs over catalog server ids. Unset uses no catalog server."
    )
    deny: _StrList = Field(default_factory=list, description="Globs over catalog server ids to skip.")
    servers: dict[str, McpServerSpec] = Field(
        default_factory=dict, description="Servers private to this agent; they win an id clash."
    )


class McpCatalog(BaseModel):
    """The layer-root ``mcp`` section: servers any agent can enable by id."""

    servers: dict[str, McpServerSpec] = Field(
        default_factory=dict, description="Server definitions keyed by id."
    )


M = TypeVar("M", McpSelector, McpCatalog)


def _auth_ok(entry: Mapping[str, object]) -> bool:
    # OAuth exists only on sse / streamable_http, and the whole block must be
    # valid: a partly valid auth is not trusted to authenticate.
    if entry.get("transport", "stdio") not in ("sse", "streamable_http"):
        return False
    try:
        OAuthConfig.model_validate(entry["auth"])
    except ValidationError:
        return False
    return True


def _unusable(entry: Mapping[str, object]) -> str | None:
    """Why a server must be removed whole rather than partly dropped, if so."""
    if entry.get("auth") is not None and not _auth_ok(entry):
        return "invalid auth"
    if "args" in entry and not isinstance(entry["args"], (str, list)):
        return "args is not a list"
    return None


def validate_mcp(model: type[M], data: object, *, source: str) -> M:
    """``validate_lenient`` for an MCP section, failing closed where dropping one
    value would change what the server does: written ``auth`` that is not valid
    (it would connect unauthenticated) or ``args`` that cannot be argv removes
    the server whole. ``auth: null`` counts as unset."""
    if isinstance(data, Mapping) and isinstance(data.get("servers"), Mapping):
        data = copy.deepcopy(dict(data))
        servers = data["servers"]
        for name, entry in list(servers.items()):
            reason = _unusable(entry) if isinstance(entry, Mapping) else None
            if reason:
                logger.warning("ignoring %s.servers.%s: %s, server not used", source, name, reason)
                del servers[name]
    return validate_lenient(model, data, source=source)


def server_dicts(servers: Mapping[str, BaseModel]) -> dict[str, dict[str, object]]:
    """The plain dicts the MCP runtime consumes, holding only what the config set
    (plus the default ``transport``), so a partial layer overlay stays partial."""
    return {name: spec.model_dump(exclude_unset=True) for name, spec in servers.items()}
