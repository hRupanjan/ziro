# Universal MCP Connectors + OAuth Plan

> Plan **18** · Track **F** · **Wave 5** · Hard deps: none · Size: **L**
>
> Roadmap card: **F18 — Universal MCP Connectors + OAuth** · new Track **F**
> (MCP & Connectivity). See [`../../ROADMAP.md`](../../ROADMAP.md) and the index
> [`README.md`](README.md). **Downstream:** plan 17
> ([`17-mcp-control-panel.md`](17-mcp-control-panel.md)) is the TUI panel that
> *drives* the live connection manager this plan ships — F18 is the backbone, F17
> is the front-end. The manager's public async API (see *Key abstractions*) is the
> contract F17 consumes; it is restated verbatim at the end of this document so a
> sibling plan can lock against it.

## Context

Today MCP support is **eager-list, stateless, and partial**.
[`app/tools/mcp_client.py`](../../app/tools/mcp_client.py) connects to every
enabled server declared in `mcp_servers.yaml`, fetches tool metadata once at
startup, and returns plain `BaseTool`s that
[`ingest_mcp_tools`](../../app/tools/bootstrap.py) registers under the server
namespace with `source="mcp"`. Three structural facts shape this plan:

1. **No persistent session.** `build_mcp_tools` builds one
   `MultiServerMCPClient` and calls `client.get_tools(server_name=…)` per server
   ([`mcp_client.py:137-141`](../../app/tools/mcp_client.py)); the adapter opens a
   fresh session and closes it for each call. The module docstring states this
   explicitly: *"no long-lived connections are held between turns."* There is no
   handle to connect/disconnect/reconnect a single server at runtime — the whole
   registry is rebuilt to change anything.

2. **Transport coverage is incomplete and auth is absent.**
   [`_build_connection`](../../app/tools/mcp_client.py) switches on `transport`
   over `stdio` / `sse` / `streamable_http` and **raises `ValueError` on anything
   else** — including `websocket`, even though the adapter ships a
   `WebsocketConnection` TypedDict (already imported at
   [`mcp_client.py:24-29`](../../app/tools/mcp_client.py) but never used in the
   switch). `sse` and `streamable_http` already accept a static `headers` dict
   ([`mcp_client.py:52-61`](../../app/tools/mcp_client.py)), but there is no OAuth:
   no token acquisition, no refresh, no `Authorization: Bearer` injection.

3. **Failures are non-fatal — and must stay that way.**
   [`_fetch_one`](../../app/tools/mcp_client.py) catches `BaseException`, unwraps
   `ExceptionGroup`/`BaseExceptionGroup` to surface the real cause, logs a warning,
   and returns `[]` so one dead server never breaks the rest. Every change below
   preserves this posture: a server that cannot connect (or cannot authenticate)
   logs and degrades to `state="error"` — it never raises out of the manager.

The consumers are uniform and few: [`app/cli/runner.py`](../../app/cli/runner.py),
[`app/commands/session.py`](../../app/commands/session.py),
[`app/queue/worker.py`](../../app/queue/worker.py), and
[`app/cli/run_scenarios.py`](../../app/cli/run_scenarios.py) all follow the same
two-line shape — `mcp_tools = await build_mcp_tools(profile.load_mcp_config())`
then `ingest_mcp_tools(registry, mcp_tools)`. That uniformity is what lets us slot
a stateful manager underneath without touching every call site.

This plan adds two things on top of the existing client without discarding it:

- **A live connection manager** (`app/tools/mcp_manager.py`) holding the
  `MultiServerMCPClient` and per-server state, exposing async
  `connect` / `disconnect` / `reconnect` / `status` so servers can be wired and
  unwired at runtime. On every (re)connect it (re)ingests that server's tools into
  the shared `ToolRegistry` so discovery (`search_tools`) stays current.
- **OAuth support** — an `auth:` overlay on a server entry that runs an OAuth2
  flow once (browser/loopback authorization-code+PKCE **or** headless device-code),
  caches the tokens under `data/mcp_oauth/`, injects `Authorization: Bearer` into
  the connection, and refreshes transparently. Where the adapter/SDK exposes a
  native auth provider it is used; otherwise the cached token is header-injected.

### Design decisions (locked)

| # | Decision | Choice |
|---|----------|--------|
| 1 | Manager vs rewrite | **Additive `McpManager`** wraps the existing `_build_connection` / `_fetch_one` / `ingest_mcp_tools`; the stateless `build_mcp_tools` stays for tests and offline runs. |
| 2 | Transport coverage | **All four** — `stdio`, `sse`, `streamable_http`, `websocket` (wire the already-imported `WebsocketConnection`) **plus** OAuth-protected HTTP/SSE. |
| 3 | Session lifecycle | **Long-lived per-server** sessions held by the manager (replacing open/close-per-call), with explicit teardown on disconnect and on process exit. |
| 4 | OAuth flows | **Both** — authorization-code+PKCE over a loopback redirect (interactive/TUI) **and** RFC 8628 device-code (headless). The flow is config-selected, with an auto fallback to device-code when no browser/redirect is possible. |
| 5 | Token storage | **`data/mcp_oauth/<server>.json`**, file-perms `0600`, scrubbed from logs/audit like `OPENROUTER_API_KEY`; never echoed in `status()`. |
| 6 | Adapter auth API | **Prefer native** (`StreamableHttpConnection.auth: httpx.Auth`, verified present — see *Risks*); **fall back** to static `Authorization` header injection if the installed adapter lacks it. |
| 7 | Failure posture | **Unchanged** — non-fatal. A connect/auth failure sets `state="error"`, records `last_error`, and is logged; it never raises out of the manager. |
| 8 | Idempotent re-ingest | A reconnect **replaces** that server's registry entries (unregister-then-register), so tools are never double-registered. |

### How it relates to existing work

- **Progressive tool loading.** MCP tools are deferred — listed eagerly so the
  `ToolRegistry` can embed/search them, but never bound until the model calls
  `load_tools()`. The manager preserves that: (re)ingest only refreshes the
  *descriptors* a reconnect produces; binding still happens via `load_tools`.
- **Tool Permission (F06).** `source="mcp"` and the `namespace:tool` qualified key
  are exactly what `permissions.yaml` globs over. Re-ingest under the same
  namespace means an existing `playwright:*` rule still governs a reconnected
  server with no policy change.
- **Profiles / config loaders.** OAuth config rides inside `mcp_servers.yaml` (an
  `auth:` overlay per server), so it flows through the existing
  `AgentProfile.load_mcp_config()`
  ([`app/core/agent_profiles.py:133-134`](../../app/core/agent_profiles.py)) and
  its `${VAR}` interpolation
  ([`app/core/config.py:40-`](../../app/core/config.py)) with no new loader
  symmetry to invent.

## Key abstractions

### `ServerStatus` — the observable per-server state (the F17 contract)

A single immutable snapshot the panel renders and the manager returns from every
mutating call. Tokens never appear here.

```python
# app/tools/mcp_models.py
from __future__ import annotations

from typing import Literal

from pydantic import BaseModel

ServerState = Literal["disconnected", "connecting", "connected", "error"]
Transport = Literal["stdio", "sse", "streamable_http", "websocket"]
AuthKind = Literal["none", "headers", "oauth"]


class ServerStatus(BaseModel):
    name: str
    state: ServerState = "disconnected"
    transport: Transport = "stdio"
    auth_kind: AuthKind = "none"
    tool_count: int = 0
    tools: list[str] = []          # qualified names: "<server>:<tool>"
    last_error: str | None = None
```

### `OAuthConfig` — the `auth:` overlay

```python
# app/tools/mcp_models.py (continued)
class OAuthConfig(BaseModel):
    type: Literal["oauth"] = "oauth"
    client_id: str
    client_secret: str | None = None          # confidential clients only; public clients use PKCE
    scopes: list[str] = []
    # Either provide an RFC 8414 discovery URL (preferred) …
    discovery_url: str | None = None           # …/.well-known/oauth-authorization-server
    # … or pin endpoints explicitly:
    authorization_url: str | None = None
    token_url: str | None = None
    device_authorization_url: str | None = None
    # Flow selection: "auto" picks device-code when headless (no browser/redirect).
    flow: Literal["auto", "authorization_code", "device_code"] = "auto"
    redirect_port: int = 0                      # 0 → OS picks a free loopback port (PKCE flow)
```

### `McpManager` — the live connection manager (the backbone)

One per session, constructed beside the `ToolRegistry`. It owns the
`MultiServerMCPClient`, a `dict[str, ServerStatus]`, and (when the SDK supports
persistent sessions) a per-server session/context handle. Its **public async API
is the contract plan 17 drives** (documented precisely in *Key abstractions —
public API* below and restated at the foot of this doc). The manager never
touches the LLM or the graph — it sits entirely upstream of `build_graph`,
mutating only the shared registry.

```
mcp_servers.yaml ──(load_mcp_config + ${VAR})──► McpManager(registry, config)
                                                     │  per-server ServerStatus
        ┌────────────────────────────────────────────┼─────────────────────────┐
        │ connect(name)   disconnect(name)   reconnect(name)   status()          │
        └───────┬─────────────────┬───────────────────┬───────────────┬─────────┘
                ▼                  ▼                   ▼               ▼
        _build_connection   close session +     disconnect+connect   snapshot
        (+ OAuth auth)      unregister tools                          dict
                │
                ▼
        fetch tools (_fetch_one posture) ──► reingest_mcp_server(registry, name, tools)
                                                  (unregister old → register new = idempotent)
```

### Re-ingest as the discovery-coherence primitive

`reingest_mcp_server` (new in [`app/tools/bootstrap.py`](../../app/tools/bootstrap.py))
is the one operation that keeps the registry/discovery surface (`search_tools`,
`list_tools`) coherent across runtime topology changes. It is the **idempotent**
counterpart to `ingest_mcp_tools`: it first removes any descriptors/tools already
registered under that server's namespace, then registers the freshly fetched set.
A reconnect therefore never leaves stale tools and never double-registers. A
disconnect calls it with an empty list (pure removal).

## Architecture

No graph topology change and no `AgentState` change. Everything lives in the MCP
client layer, upstream of `build_graph`. The manager replaces the *stateless*
two-line bootstrap (`build_mcp_tools` → `ingest_mcp_tools`) in the long-running
front-ends with a *stateful* one-liner (`await manager.connect_all()`), while the
stateless path remains for tests, the indexer, and one-shot scenarios.

```
                       startup (runner / session / worker)
  registry = build_local_registry(store, profile)
  manager  = McpManager(registry, profile.load_mcp_config())
  await manager.connect_all()          ← per-server connect; failures non-fatal
        │
        ├─ for each enabled server:
        │     status[name].state = "connecting"
        │     conn = _build_connection(cfg)                 ← + websocket + OAuth auth overlay
        │     tools = await _fetch_one(client, name)        ← non-fatal: [] on failure → "error"
        │     reingest_mcp_server(registry, name, tools)    ← idempotent (unregister→register)
        │     status[name] = ServerStatus(state="connected"|"error", tool_count=…, tools=…)
        │
  graph = build_graph(llm, store, checkpointer, registry=registry)
        │
        ▼  (runtime — driven by F17 panel or a /mcp command)
  await manager.disconnect("github")   → close session, reingest(name, []) → tools vanish from search
  await manager.reconnect("github")    → disconnect + connect → tools reappear, descriptors refreshed
  manager.status()                     → {name: ServerStatus}  (panel render source)
        │
        ▼  (process exit)
  await manager.aclose()               → close every live session; cancel pending OAuth servers
```

OAuth threads in at the `_build_connection` step:

```
_build_connection(cfg):
    base = {stdio|sse|streamable_http|websocket}      ← existing switch, + websocket arm
    if cfg.get("auth", {}).get("type") == "oauth":
        token = await OAuthBroker(server, OAuthConfig(**cfg["auth"])).get_access_token()
        #   cache hit → return cached (refresh if near-expiry)
        #   cache miss → run flow (authorization_code+PKCE | device_code) once, persist
        if adapter_supports_native_auth:                 ← VERIFY (see Risks)
            base["auth"] = BearerAuth(token)             ← httpx.Auth on StreamableHttpConnection
        else:
            base.setdefault("headers", {})["Authorization"] = f"Bearer {token}"
    return base
```

## File-level changes

```
app/tools/mcp_models.py        # NEW — ServerStatus, OAuthConfig, ServerState/Transport/AuthKind literals
app/tools/mcp_manager.py       # NEW — McpManager (connect/disconnect/reconnect/status + lifecycle)
app/tools/oauth.py             # NEW — OAuthBroker: PKCE + device-code flows, token cache, refresh
app/tools/mcp_client.py        # CHANGED — websocket arm in _build_connection; OAuth auth overlay
app/tools/bootstrap.py         # CHANGED — reingest_mcp_server (idempotent unregister→register)
app/tools/registry.py          # CHANGED — unregister(qname) / unregister_namespace(ns) helpers
app/cli/runner.py              # CHANGED — own an McpManager instead of build_mcp_tools/ingest_mcp_tools
app/commands/session.py        # CHANGED — same; expose self.mcp_manager for a future /mcp command + F17
app/queue/worker.py            # CHANGED — same (long-running worker holds a manager)
tests/test_mcp_manager.py      # NEW
tests/test_mcp_oauth.py        # NEW
```

> `build_mcp_tools` / `ingest_mcp_tools` are **kept** — `run_scenarios.py` and the
> tool indexer stay on the stateless path (no live management needed there).

### `app/tools/registry.py` — unregister helpers (idempotency primitive)

Re-ingest needs to *remove* a server's tools, which the registry cannot do today
(it only `register`s). Two small additions, mirroring `register`:

```python
def unregister(self, qualified_name: str) -> None:
    """Remove a single tool by qualified name (no-op if absent)."""
    self._tools.pop(qualified_name, None)
    self._descriptors.pop(qualified_name, None)

def unregister_namespace(self, namespace: str) -> list[str]:
    """Remove every tool under a namespace. Returns the removed qualified names.

    Used by reingest_mcp_server so a reconnect replaces a server's tools wholesale
    rather than accumulating duplicates."""
    removed = [q for q, d in self._descriptors.items() if d.namespace == namespace]
    for q in removed:
        self.unregister(q)
    return removed
```

> Note: removal touches only `_tools` / `_descriptors`. The vector-store index
> (`index_descriptions`) is refreshed by the manager after a re-ingest batch so a
> removed tool stops surfacing in semantic `search_tools` too (see
> *Integration points*). A `view()` facade shares `_tools` by reference, so live
> changes propagate to any restricted child views automatically.

### `app/tools/bootstrap.py` — `reingest_mcp_server` (idempotent)

```python
def reingest_mcp_server(
    registry: ToolRegistry,
    server_name: str,
    tools: list[BaseTool],
) -> tuple[int, int]:
    """Replace a single MCP server's tools in the registry, idempotently.

    Unregisters every tool currently under ``server_name`` then registers the
    freshly fetched ``tools`` under the same namespace with ``source="mcp"``.
    Re-runnable: calling twice with the same tools yields the same registry state
    (no duplicates). Pass ``tools=[]`` to disconnect (pure removal).

    Returns (removed_count, added_count).
    """
    removed = registry.unregister_namespace(server_name)
    for tool in tools:
        registry.register(tool, namespace=server_name, source="mcp")
    if tools:
        logger.info(
            "Re-ingested {} MCP tool(s) for server '{}' (removed {} stale)",
            len(tools), server_name, len(removed),
        )
    return len(removed), len(tools)
```

### `app/tools/mcp_client.py` — websocket arm + OAuth overlay

Add the missing `websocket` branch (the `WebsocketConnection` TypedDict is
*already imported* at [`mcp_client.py:24-29`](../../app/tools/mcp_client.py)) and
make `_build_connection` **async** so it can acquire a token before returning the
connection dict. The existing `stdio` / `sse` / `streamable_http` arms are
unchanged except for the shared OAuth overlay at the end.

```python
async def _build_connection(cfg: dict[str, Any]) -> _MCPConnection:
    transport = cfg.get("transport", "stdio")
    if transport == "stdio":
        ...                                   # unchanged (full env merge, mcp_client.py:37-51)
    elif transport == "sse":
        conn: _MCPConnection = {"transport": "sse", "url": cfg["url"]}
        if "headers" in cfg:
            conn["headers"] = dict(cfg["headers"])
    elif transport == "streamable_http":
        conn = {"transport": "streamable_http", "url": cfg["url"]}
        if "headers" in cfg:
            conn["headers"] = dict(cfg["headers"])
    elif transport == "websocket":            # NEW — wires the already-imported TypedDict
        conn = {"transport": "websocket", "url": cfg["url"]}
    else:
        raise ValueError(f"Unknown MCP transport: {transport!r}")

    # --- OAuth overlay (sse / streamable_http only) -------------------------
    auth = cfg.get("auth")
    if auth and auth.get("type") == "oauth":
        if transport not in ("sse", "streamable_http"):
            raise ValueError(f"OAuth is only supported on sse/streamable_http, not {transport!r}")
        from app.tools.oauth import OAuthBroker
        from app.tools.mcp_models import OAuthConfig

        broker = OAuthBroker(cfg["__server_name__"], OAuthConfig(**auth))
        token = await broker.get_access_token()        # cache hit / refresh / interactive flow
        if _adapter_supports_native_auth():            # VERIFY against installed adapter (Risks)
            from app.tools.oauth import BearerAuth
            conn["auth"] = BearerAuth(broker)          # httpx.Auth → refreshes per request
        else:
            conn.setdefault("headers", {})["Authorization"] = f"Bearer {token}"
    return conn
```

`_adapter_supports_native_auth()` probes the installed adapter once
(`"auth" in StreamableHttpConnection.__annotations__`) and caches the result —
present in current `langchain-mcp-adapters`
([`sessions.py` `StreamableHttpConnection.auth: httpx.Auth`](https://github.com/langchain-ai/langchain-mcp-adapters/blob/main/langchain_mcp_adapters/sessions.py)),
absent in older pins. `BearerAuth` is an `httpx.Auth` whose `auth_flow` reads the
broker's *current* token (so a mid-session refresh applies without rebuilding the
connection). When native auth is unavailable, the static header path is used and a
near-expiry token is refreshed at `reconnect` time.

> `__server_name__` is injected by the manager into the per-server cfg before
> calling `_build_connection`, so the broker knows which token-cache file to use.

### `app/tools/oauth.py` — flows + token cache

```python
# app/tools/oauth.py  (NEW)
from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import os
import secrets
import time
from pathlib import Path

import httpx
from loguru import logger

from app.core.paths import DATA_DIR
from app.tools.mcp_models import OAuthConfig

_OAUTH_DIR = DATA_DIR / "mcp_oauth"          # data/mcp_oauth/<server>.json, perms 0600


class BearerAuth(httpx.Auth):
    """httpx.Auth that always injects the broker's *current* access token.

    Reading the live token (not a snapshot) means a refresh that happens between
    requests applies on the next call without rebuilding the MCP connection."""

    def __init__(self, broker: "OAuthBroker"):
        self._broker = broker

    def auth_flow(self, request):
        request.headers["Authorization"] = f"Bearer {self._broker.current_token()}"
        yield request


class OAuthBroker:
    """Owns one server's OAuth tokens: discovery, flow, cache, refresh."""

    def __init__(self, server_name: str, cfg: OAuthConfig):
        self.server = server_name
        self.cfg = cfg
        self._cache_path = _OAUTH_DIR / f"{server_name}.json"
        self._tok: dict | None = None        # {access_token, refresh_token, expires_at, ...}

    # ---- public ----------------------------------------------------------
    async def get_access_token(self) -> str:
        self._tok = self._tok or self._load_cache()
        if self._tok and not self._near_expiry(self._tok):
            return self._tok["access_token"]
        if self._tok and self._tok.get("refresh_token"):
            try:
                self._tok = await self._refresh(self._tok["refresh_token"])
                self._save_cache(self._tok)
                return self._tok["access_token"]
            except Exception as exc:                 # refresh failed → fall through to full flow
                logger.warning("OAuth refresh for '{}' failed: {}", self.server, exc)
        self._tok = await self._run_flow()           # interactive | device-code (once)
        self._save_cache(self._tok)
        return self._tok["access_token"]

    def current_token(self) -> str:
        return (self._tok or {}).get("access_token", "")

    # ---- flow selection --------------------------------------------------
    async def _run_flow(self) -> dict:
        meta = await self._discover()                # endpoints from discovery_url or pinned
        flow = self.cfg.flow
        if flow == "auto":
            flow = "authorization_code" if _can_open_browser() else "device_code"
        if flow == "device_code":
            return await self._device_code(meta)     # RFC 8628 — headless/TUI-safe
        return await self._authorization_code_pkce(meta)   # loopback redirect + PKCE
    ...
```

The two flows in brief:

- **`_authorization_code_pkce`** — generate a PKCE `code_verifier`/`code_challenge`
  (`S256`), start a one-request loopback `http.server` on `redirect_port` (0 → OS
  picks a port), open the browser to the authorization URL, capture `code` on the
  callback, exchange `code`+`code_verifier` at the token endpoint. The loopback
  server is bound to `127.0.0.1`, accepts exactly one request, and is torn down in
  a `finally`.
- **`_device_code`** — POST to the device-authorization endpoint, print the
  `verification_uri` + `user_code` (rendered by the caller — TUI modal or REPL
  line), then poll the token endpoint at `interval` honoring
  `authorization_pending` / `slow_down` until success or `expires_in`. No browser
  or open port on the agent host — the only flow that works headless and over SSH.

Token-cache hygiene mirrors secret handling elsewhere: `_OAUTH_DIR` is created
`0700`, each file written `0600` (`os.open(..., 0o600)` then `json.dump`), and the
token dict is **never** included in `ServerStatus`, logs, Langfuse spans, or the
F10 audit sink. `_near_expiry` uses a 60-second skew so refresh happens before a
401, not after.

### `app/tools/mcp_manager.py` — the manager

```python
# app/tools/mcp_manager.py  (NEW)
from __future__ import annotations

import asyncio
from typing import Any

from loguru import logger

from app.tools.bootstrap import reingest_mcp_server
from app.tools.mcp_client import _build_connection, _apply_allowlist, _fetch_one
from app.tools.mcp_models import ServerStatus
from app.tools.registry import ToolRegistry


class McpManager:
    """Live MCP connection manager over a shared ToolRegistry.

    Holds a MultiServerMCPClient and per-server ServerStatus. (Re)connecting a
    server fetches its tools (non-fatal) and re-ingests them idempotently into the
    registry so discovery stays current. Public async API is the F17 contract."""

    def __init__(self, registry: ToolRegistry, mcp_config: dict[str, Any] | None):
        self._registry = registry
        cfg = mcp_config or {"servers": {}}
        self._servers: dict[str, dict] = {
            n: c for n, c in cfg.get("servers", {}).items() if c.get("enabled", True) is not False
        }
        self._status: dict[str, ServerStatus] = {
            n: ServerStatus(name=n, transport=c.get("transport", "stdio"),
                            auth_kind=_auth_kind(c))
            for n, c in self._servers.items()
        }
        self._client = None            # lazily built MultiServerMCPClient
        self._lock = asyncio.Lock()    # serialize topology mutations

    # ---- public API (F17 contract) --------------------------------------
    async def connect(self, server_name: str) -> ServerStatus:
        async with self._lock:
            return await self._connect_locked(server_name)

    async def disconnect(self, server_name: str) -> ServerStatus:
        async with self._lock:
            st = self._status.get(server_name)
            if st is None:
                return ServerStatus(name=server_name, state="error",
                                    last_error="unknown server")
            await self._close_session(server_name)
            reingest_mcp_server(self._registry, server_name, [])    # pure removal
            self._registry.index_descriptions()                    # refresh search index
            self._status[server_name] = st.model_copy(
                update={"state": "disconnected", "tool_count": 0, "tools": [], "last_error": None})
            return self._status[server_name]

    async def reconnect(self, server_name: str) -> ServerStatus:
        async with self._lock:
            await self._close_session(server_name)
            return await self._connect_locked(server_name)

    def status(self) -> dict[str, ServerStatus]:
        return dict(self._status)          # snapshot copy; tokens never present

    async def connect_all(self) -> dict[str, ServerStatus]:
        # Concurrent, each guarded — one failure never blocks the rest (non-fatal).
        await asyncio.gather(*(self.connect(n) for n in self._servers), return_exceptions=True)
        return self.status()

    async def aclose(self) -> None:
        for name in list(self._servers):
            try:
                await self._close_session(name)
            except Exception as exc:
                logger.warning("MCP '{}' close error (ignored): {}", name, exc)

    # ---- internals -------------------------------------------------------
    async def _connect_locked(self, server_name: str) -> ServerStatus:
        cfg = self._servers.get(server_name)
        if cfg is None:
            return ServerStatus(name=server_name, state="error", last_error="unknown server")
        self._mark(server_name, state="connecting")
        try:
            cfg = {**cfg, "__server_name__": server_name}     # tell the OAuth broker which cache
            conn = await _build_connection(cfg)               # may run an OAuth flow (once)
            client = self._ensure_client({server_name: conn})
            tools = await _fetch_one(client, server_name)     # [] on failure (non-fatal)
            tools = _apply_allowlist(tools, cfg.get("allowlist") or None)
            reingest_mcp_server(self._registry, server_name, tools)
            self._registry.index_descriptions()
            state = "connected" if tools or _fetch_succeeded(tools) else "error"
            return self._mark(server_name, state="connected",
                              tool_count=len(tools),
                              tools=[f"{server_name}:{t.name}" for t in tools],
                              last_error=None)
        except Exception as exc:                               # auth/config error: stay non-fatal
            logger.warning("MCP '{}' connect failed: {}", server_name, exc)
            return self._mark(server_name, state="error", last_error=str(exc))
    ...
```

> `_fetch_one` already returns `[]` rather than raising, so the only way
> `_connect_locked` reaches its `except` is a config/OAuth error before the fetch —
> which is exactly where we want a non-fatal `state="error"`. A server that *connects
> but exposes zero tools* is `connected` with `tool_count=0` (distinguish the empty
> server from the broken one via `last_error`). Session lifecycle: where the
> installed adapter exposes a persistent `client.session(server)` context, the
> manager holds it open per server and `_close_session` exits it; where it does not,
> the manager degrades to the existing fetch-per-call behavior and `_close_session`
> is a no-op — connect/disconnect/reconnect semantics (and re-ingest) are identical
> either way, only the wire efficiency differs. **Verify the persistent-session API
> against the installed adapter** (see *Risks*).

## Config examples

`mcp_servers.yaml` gains an optional `auth:` overlay and the `websocket`
transport. Existing entries are unchanged — `${VAR}` interpolation
([`config.py:40-`](../../app/core/config.py)) already covers the new fields.

```yaml
# app/agents/<id>/mcp_servers.yaml
servers:
  # --- existing stdio server, unchanged ---
  filesystem:
    transport: stdio
    command: npx
    args: ["-y", "@modelcontextprotocol/server-filesystem", "${PROJECT_ROOT}"]
    enabled: true

  # --- NEW: websocket transport (now supported) ---
  realtime:
    transport: websocket
    url: "wss://mcp.example.com/ws"
    enabled: true

  # --- NEW: OAuth-protected streamable_http, interactive PKCE flow ---
  linear:
    transport: streamable_http
    url: "https://mcp.linear.app/mcp"
    auth:
      type: oauth
      client_id: "${LINEAR_CLIENT_ID}"
      scopes: ["read", "write"]
      discovery_url: "https://mcp.linear.app/.well-known/oauth-authorization-server"
      flow: auto                # browser if available, else device-code
      redirect_port: 0          # OS picks a free loopback port
    enabled: true

  # --- NEW: OAuth, headless device-code (servers, CI, SSH) ---
  github-oauth:
    transport: streamable_http
    url: "https://api.githubcopilot.com/mcp/"
    auth:
      type: oauth
      client_id: "${GH_OAUTH_CLIENT_ID}"
      client_secret: "${GH_OAUTH_CLIENT_SECRET}"     # confidential client
      scopes: ["repo", "read:org"]
      authorization_url: "https://github.com/login/oauth/authorize"
      token_url: "https://github.com/login/oauth/access_token"
      device_authorization_url: "https://github.com/login/device/code"
      flow: device_code
    enabled: true

  # --- existing static-header server still works (no OAuth) ---
  tavily-search:
    transport: streamable_http
    url: "https://mcp.tavily.com/mcp/?tavilyApiKey=${TAVILY_API_KEY}"
    enabled: true
```

The token cache lands at `data/mcp_oauth/linear.json`,
`data/mcp_oauth/github-oauth.json` — gitignored alongside the other `data/`
artifacts, `0600` perms.

## Integration points

| Where | File:line (current) | Change |
|-------|---------------------|--------|
| Connection builder | [`mcp_client.py:34-63`](../../app/tools/mcp_client.py) | Make `_build_connection` async; add the `websocket` arm; append the OAuth overlay (token → `auth`/`headers`). |
| Non-fatal fetch | [`mcp_client.py:66-86`](../../app/tools/mcp_client.py) | **No change** — `_fetch_one`'s `[]`-on-error posture is reused verbatim by the manager. |
| Allowlist filter | [`mcp_client.py:89-97`](../../app/tools/mcp_client.py) | **No change** — `_apply_allowlist` reused by `_connect_locked`. |
| Stateless builder | [`mcp_client.py:100-149`](../../app/tools/mcp_client.py) | **Kept** for `run_scenarios` / indexer; gains `await _build_connection` (now async). |
| Ingest | [`bootstrap.py:97-112`](../../app/tools/bootstrap.py) | **Kept**; add `reingest_mcp_server` beside it. |
| Registry | [`registry.py:69-79`](../../app/tools/registry.py) | Add `unregister` / `unregister_namespace`; `view()` shares `_tools` so changes propagate. |
| Search-index refresh | [`registry.py:81-106`](../../app/tools/registry.py) | Manager calls `index_descriptions()` after each (dis)connect so semantic `search_tools` drops removed tools. |
| Runner bootstrap | [`runner.py:145-146`](../../app/cli/runner.py) | Replace `build_mcp_tools`+`ingest_mcp_tools` with `McpManager(...).connect_all()`; hold `self.mcp_manager`; `aclose()` on teardown. |
| Session bootstrap | [`session.py:122-123`](../../app/commands/session.py) | Same; expose `self.mcp_manager` for a `/mcp` command and the F17 panel. |
| Worker bootstrap | [`worker.py:163`](../../app/queue/worker.py) | Same; long-running worker holds a manager (server topology can change between jobs). |
| Profile config | [`agent_profiles.py:133-134`](../../app/core/agent_profiles.py) | **No change** — `load_mcp_config()` already carries the new `auth:` block through `${VAR}`. |
| F06 permissions | (policy, no file) | **No change** — re-ingest keeps `source="mcp"` + `namespace:tool`; existing globs still govern reconnected servers. |

### Public API — the F17 contract (documented precisely)

Plan 17's panel calls **only** these; it never touches `mcp_client` or the
registry directly. All mutating calls return the resulting `ServerStatus` so the
panel can render immediately without a follow-up `status()`.

```python
async def connect(self, server_name: str) -> ServerStatus
    # Establish/refresh the session, fetch tools, idempotently re-ingest them.
    # Runs the OAuth flow on first connect for an oauth server (cache miss).
    # Never raises: a failure returns ServerStatus(state="error", last_error=...).

async def disconnect(self, server_name: str) -> ServerStatus
    # Close the session and remove the server's tools from the registry
    # (reingest with []). Returns ServerStatus(state="disconnected", tool_count=0).
    # Idempotent: disconnecting an already-disconnected server is a no-op snapshot.

async def reconnect(self, server_name: str) -> ServerStatus
    # disconnect() then connect(). Refreshes a near-expiry OAuth token in the
    # process. Tools are re-ingested (descriptors refreshed), never duplicated.

def status(self) -> dict[str, ServerStatus]
    # Snapshot of every known server. ServerStatus carries:
    #   state:      "disconnected" | "connecting" | "connected" | "error"
    #   tool_count: int
    #   tools:      list[str]  (qualified "<server>:<tool>" names)
    #   last_error: str | None
    #   transport:  "stdio" | "sse" | "streamable_http" | "websocket"
    #   auth_kind:  "none" | "headers" | "oauth"
    # Tokens are NEVER present in this snapshot.

# (convenience, not part of the minimal F17 contract)
async def connect_all(self) -> dict[str, ServerStatus]   # used at startup
async def aclose(self) -> None                           # session teardown at exit
```

## Risks

- **Adapter/SDK OAuth API drift — VERIFY BEFORE CODING.** This plan assumes
  `StreamableHttpConnection` exposes `auth: httpx.Auth` (confirmed present in
  current `langchain-mcp-adapters` `sessions.py`, and the MCP Python SDK ships an
  OAuth client provider). **Before implementing, re-verify the installed adapter
  and SDK auth surface** (via Context7 — query
  `/langchain-ai/langchain-mcp-adapters` for "OAuth auth provider" and the MCP
  Python SDK for `OAuthClientProvider`). *Mitigation:* `_adapter_supports_native_auth()`
  probes `StreamableHttpConnection.__annotations__` at runtime and **falls back to
  static `Authorization` header injection** when native auth is absent — both paths
  ship, so an older pin still authenticates. Prefer the native provider when present
  (it handles refresh/401-retry); use header injection + `reconnect`-time refresh
  otherwise.
- **OAuth needs a browser/callback or device code — must work headless.** The
  authorization-code+PKCE flow needs a browser and a loopback port; neither exists
  on a server/CI/SSH host or inside the TUI event loop. *Mitigation:* the
  device-code (RFC 8628) flow is fully headless (print `verification_uri` +
  `user_code`, poll), and `flow: auto` selects it when `_can_open_browser()` is
  false. The TUI renders the device prompt in a modal; the REPL prints a line. The
  PKCE loopback server binds `127.0.0.1`, accepts one request, and is torn down in
  `finally`.
- **Token storage security.** Cached tokens are sensitive. *Mitigation:*
  `data/mcp_oauth/` created `0700`, files written `0600`; tokens are scrubbed from
  logs, Langfuse spans, the F10 audit sink, and `ServerStatus`; `client_secret`
  is read from `${VAR}` (env), never persisted to the cache file.
- **Reconnect must not double-register tools (idempotency).** A naive re-ingest
  would accumulate duplicate `namespace:tool` entries. *Mitigation:*
  `reingest_mcp_server` does `unregister_namespace` → `register`, so the registry
  state is identical no matter how many times a server reconnects. A dedicated test
  asserts the descriptor count is stable across N reconnects.
- **Long-lived session lifecycle / cleanup.** Holding sessions open risks leaked
  subprocesses (stdio) or sockets (ws/http) if not closed. *Mitigation:* the
  manager serializes topology changes under an `asyncio.Lock`, `_close_session`
  runs in `disconnect`/`reconnect`, and `aclose()` (called from the front-end's
  teardown / the worker shutdown path) closes every session and cancels pending
  OAuth servers. Where the adapter lacks a persistent-session API, the manager
  degrades to fetch-per-call and `_close_session` is a no-op — no leak possible.
- **Search index staleness after disconnect.** Removing from `_tools` alone leaves
  the vector index able to surface a gone tool via semantic `search_tools`.
  *Mitigation:* the manager calls `index_descriptions()` after each (dis)connect,
  which re-embeds the live descriptor set and pops the retriever cache
  ([`registry.py:103-106`](../../app/tools/registry.py)).
- **OAuth flow blocking the event loop.** A synchronous browser/poll wait would
  freeze the TUI. *Mitigation:* the loopback callback and device-poll are `async`
  (httpx + `asyncio`); the manager's `connect` is awaited off the render path, and
  the lock means concurrent panel clicks queue rather than race.
- **Per-call dynamic auth (alternative).** The adapter exposes `tool_interceptors`
  that can set per-call headers — a viable route if connection-level `auth` proves
  insufficient for a given server. Noted as a fallback; not the primary design.

## Acceptance criteria

1. **All four transports connect.** `stdio`, `sse`, `streamable_http`, and
   `websocket` each load tools through `McpManager.connect` (websocket via the new
   arm). An unknown transport still raises a clean config error and is skipped
   non-fatally.
2. **OAuth server authenticates and loads tools.** An `auth: {type: oauth}` server
   runs the configured flow once, caches the token, injects `Authorization: Bearer`
   (native `auth` or header), and its tools appear in the registry and
   `search_tools`.
3. **Headless works.** With `flow: device_code` (or `auto` on a no-browser host),
   the device-code flow completes and tools load — no browser, no open port on the
   agent host.
4. **Token refresh.** A near-expiry cached token is refreshed via `refresh_token`
   on the next `get_access_token` / `reconnect` with no re-prompt; a failed refresh
   falls back to a fresh flow.
5. **Live disconnect/reconnect.** `disconnect("X")` removes X's tools from the
   registry and `search_tools`; `reconnect("X")` brings them back, with descriptors
   refreshed and **no duplicates**. `status()` reflects each transition.
6. **Idempotent re-ingest.** Reconnecting a server N times leaves exactly one
   descriptor per tool (registry descriptor count is invariant across reconnects).
7. **Failures stay non-fatal.** A down server, a bad OAuth config, or a refused
   token sets `state="error"` + `last_error` and is logged; the rest of the
   registry and the session are unaffected; nothing raises out of the manager.
8. **`status()` contract.** Returns a `dict[str, ServerStatus]` with exactly the
   documented fields; **no token material** anywhere in the snapshot.
9. **Permission continuity.** A reconnected server's tools keep `source="mcp"` and
   their `namespace:tool` qualified names, so an existing F06 `permissions.yaml`
   glob governs them unchanged.
10. **No regression.** `mypy .` clean; `run_scenarios` (stateless path) and all
    existing MCP-using flows behave identically when no `auth:` block is present.

## Testing

Network and browser interactions are stubbed; flows are tested against a fake
authorization server (httpx transport mock), so the suite is deterministic and
CI-safe.

- **Registry idempotency (offline):** `reingest_mcp_server` with a fixed tool list
  twice → descriptor count stable; `unregister_namespace` removes exactly the
  namespace's entries; `tools=[]` removes all. Reconnect-N loop asserts no
  duplicates.
- **Connection builder:** each transport (`stdio`/`sse`/`streamable_http`/`websocket`)
  yields the correct connection dict; unknown transport raises; OAuth on a
  non-HTTP transport raises a clear error; OAuth overlay sets `auth` (native-present
  stub) or `Authorization` header (native-absent stub).
- **OAuth — PKCE:** `code_challenge` is `S256` of the verifier; the loopback server
  captures `code` and exchanges it; one request then teardown (port freed in
  `finally`). Browser launch is stubbed.
- **OAuth — device-code:** posts to the device endpoint, renders `user_code`, polls
  honoring `authorization_pending`/`slow_down`, succeeds on the token response;
  gives up at `expires_in`.
- **Token cache:** write → file is `0600`; `get_access_token` returns cached when
  fresh; near-expiry triggers refresh; failed refresh triggers a full flow; tokens
  absent from any log/`status()` (assert via a log-capture + a `status()` field
  scan).
- **Manager lifecycle:** `connect` sets `connecting`→`connected` and ingests;
  `disconnect` sets `disconnected` and clears tools; `reconnect` round-trips;
  `connect_all` with one failing server still connects the rest (non-fatal);
  `aclose` closes sessions without raising. Concurrency: two `connect` calls under
  the lock serialize (no interleaved registry mutation).
- **Non-fatal posture:** a server whose `_fetch_one` returns `[]` → `state` reflects
  it, registry unaffected; a bad-OAuth-config server → `state="error"`,
  `last_error` set, others connected.
- **F06 continuity:** after `reconnect`, a tool's `source`/qualified name unchanged;
  a stub `permissions.yaml` glob still classifies it identically.
- **Verification gate:** `mypy .` + `pytest tests/test_mcp_manager.py
  tests/test_mcp_oauth.py` + `python -m app.cli.run_scenarios` (no regression) + a
  manual smoke: connect a real OAuth server (e.g. Linear) interactively, then
  device-code on a no-browser shell; disconnect/reconnect from a `/mcp` command and
  confirm `search_tools` reflects the change.

## Phased task checklist

- [ ] **Phase 1 — Manager + lifecycle over existing transports (no OAuth yet).**
  - [ ] `app/tools/mcp_models.py` — `ServerStatus`, `ServerState`/`Transport`/`AuthKind`
        literals (OAuth model added in Phase 3).
  - [ ] `app/tools/mcp_client.py` — make `_build_connection` async; add the
        `websocket` arm (wire the already-imported `WebsocketConnection`).
  - [ ] `app/tools/mcp_manager.py` — `McpManager` with `connect`/`disconnect`/
        `reconnect`/`status`/`connect_all`/`aclose`; `asyncio.Lock`; session
        lifecycle (persistent where the adapter supports it, fetch-per-call
        fallback). **Verify the persistent-session API against the installed
        adapter first.**
  - [ ] Wire `runner.py` / `session.py` / `worker.py` to own a manager; `aclose`
        on teardown. Keep `build_mcp_tools`/`ingest_mcp_tools` for `run_scenarios`
        + indexer.
  - [ ] Manager lifecycle + non-fatal tests (no network: stub `_fetch_one`).

- [ ] **Phase 2 — Re-ingest + registry idempotency.**
  - [ ] `app/tools/registry.py` — `unregister` / `unregister_namespace`.
  - [ ] `app/tools/bootstrap.py` — `reingest_mcp_server` (unregister→register).
  - [ ] Manager calls `index_descriptions()` after each (dis)connect (search-index
        coherence).
  - [ ] Idempotency tests: reconnect-N → stable descriptor count; disconnect drops
        from `search_tools`; F06 continuity (source/qname preserved).

- [ ] **Phase 3 — OAuth flows + token cache.**
  - [ ] **Re-verify the adapter/SDK auth API (Context7)** before coding; decide
        native-`auth` vs header-injection per the probe.
  - [ ] `app/tools/mcp_models.py` — `OAuthConfig`.
  - [ ] `app/tools/oauth.py` — `OAuthBroker` (discovery, PKCE loopback flow,
        device-code flow, token cache `0600`, refresh) + `BearerAuth(httpx.Auth)`.
  - [ ] `_build_connection` OAuth overlay (native `auth` or header) +
        `_adapter_supports_native_auth()` probe; `__server_name__` injection from
        the manager.
  - [ ] `status()` sets `auth_kind`; assert tokens never leak.
  - [ ] OAuth config example in a shipped agent's `mcp_servers.yaml`;
        `data/mcp_oauth/` gitignored.

- [ ] **Phase 4 — Tests, hardening, docs.**
  - [ ] `tests/test_mcp_oauth.py` — PKCE, device-code, cache/refresh, no-leak
        (against a fake auth server).
  - [ ] `tests/test_mcp_manager.py` — full lifecycle, **default-non-fatal**,
        **idempotent-reingest**, concurrency-under-lock.
  - [ ] Headless smoke (device-code on a no-browser shell) + interactive smoke
        (PKCE) documented.
  - [ ] `mypy .` clean; `run_scenarios` regression-free; security review of token
        storage + log/`status()` scrub.
  - [ ] Cross-link this plan from [`17-mcp-control-panel.md`](17-mcp-control-panel.md)
        as the manager-API source of truth; note the contention point in
        [`README.md`](README.md) (mcp_client → stateful) is now resolved.
