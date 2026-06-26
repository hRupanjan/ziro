"""F18 — McpManager: live MCP connection manager over a shared ToolRegistry.

Holds the per-server config + a ``ServerStatus`` snapshot and (re)ingests a
server's tools into the shared ``ToolRegistry`` on every (re)connect so discovery
(``search_tools`` / ``list_tools``) stays current. Its public async API
(``connect`` / ``disconnect`` / ``reconnect`` / ``status`` + ``connect_all`` /
``aclose``) is the contract the F17 MCP control panel drives.

Failure posture is non-fatal: a connect/auth/config error sets ``state="error"``
with ``last_error`` and is logged — it never raises out of the manager.

Session lifecycle: the installed ``langchain-mcp-adapters`` exposes
``MultiServerMCPClient.session(name)`` as a short-lived async context manager
(open/close per use), not a persistent handle. We therefore build a fresh client
per (re)connect and fetch tools through the existing non-fatal ``_fetch_one``
path; ``_close_session`` is a safe teardown hook (no leaked subprocess/socket to
hold). connect/disconnect/reconnect + idempotent re-ingest semantics are
identical regardless — only wire efficiency differs.
"""

from __future__ import annotations

import asyncio
from typing import Any

from loguru import logger

from app.tools.bootstrap import reingest_mcp_server
from app.tools.mcp_client import _apply_allowlist, _build_connection, _fetch_one
from app.tools.mcp_models import ServerStatus, auth_kind_of
from app.tools.registry import ToolRegistry


class McpManager:
    """Live MCP connection manager over a shared ToolRegistry (F18)."""

    def __init__(self, registry: ToolRegistry, mcp_config: dict[str, Any] | None) -> None:
        self._registry = registry
        cfg = mcp_config or {"servers": {}}
        self._servers: dict[str, dict[str, Any]] = {
            n: c
            for n, c in cfg.get("servers", {}).items()
            if c.get("enabled", True) is not False
        }
        self._status: dict[str, ServerStatus] = {
            n: ServerStatus(
                name=n,
                transport=c.get("transport", "stdio"),
                auth_kind=auth_kind_of(c),
            )
            for n, c in self._servers.items()
        }
        # Per-server live MultiServerMCPClient (built lazily on connect). The
        # adapter's session is short-lived, so this is mainly a teardown handle.
        self._clients: dict[str, Any] = {}
        self._lock = asyncio.Lock()  # serialize topology mutations

    # ---- public API (F17 contract) --------------------------------------
    async def connect(self, server_name: str) -> ServerStatus:
        async with self._lock:
            return await self._connect_locked(server_name)

    async def disconnect(self, server_name: str) -> ServerStatus:
        async with self._lock:
            st = self._status.get(server_name)
            if st is None:
                return ServerStatus(
                    name=server_name, state="error", last_error="unknown server"
                )
            await self._close_session(server_name)
            reingest_mcp_server(self._registry, server_name, [])  # pure removal
            self._safe_index()
            self._status[server_name] = st.model_copy(
                update={
                    "state": "disconnected",
                    "tool_count": 0,
                    "tools": [],
                    "last_error": None,
                }
            )
            return self._status[server_name]

    async def reconnect(self, server_name: str) -> ServerStatus:
        async with self._lock:
            await self._close_session(server_name)
            return await self._connect_locked(server_name)

    def status(self) -> dict[str, ServerStatus]:
        return dict(self._status)  # snapshot copy; tokens never present

    async def connect_all(self) -> dict[str, ServerStatus]:
        # Concurrent, each guarded — one failure never blocks the rest (non-fatal).
        await asyncio.gather(
            *(self.connect(n) for n in self._servers), return_exceptions=True
        )
        return self.status()

    async def aclose(self) -> None:
        for name in list(self._servers):
            try:
                await self._close_session(name)
            except Exception as exc:  # teardown is always best-effort
                logger.warning("MCP '{}' close error (ignored): {}", name, exc)

    # ---- internals -------------------------------------------------------
    async def _connect_locked(self, server_name: str) -> ServerStatus:
        cfg = self._servers.get(server_name)
        if cfg is None:
            return self._set(
                server_name,
                ServerStatus(name=server_name, state="error", last_error="unknown server"),
            )
        self._mark(server_name, state="connecting")
        try:
            cfg = {**cfg, "__server_name__": server_name}  # tells the OAuth broker its cache
            conn = await _build_connection(cfg)  # may run an OAuth flow (once)
            client = self._build_client({server_name: conn})
            self._clients[server_name] = client
            tools = await _fetch_one(client, server_name)  # [] on failure (non-fatal)
            tools = _apply_allowlist(tools, cfg.get("allowlist") or None)
            reingest_mcp_server(self._registry, server_name, tools)
            self._safe_index()
            return self._mark(
                server_name,
                state="connected",
                tool_count=len(tools),
                tools=[f"{server_name}:{t.name}" for t in tools],
                last_error=None,
            )
        except Exception as exc:  # auth/config error before fetch: stay non-fatal
            logger.warning("MCP '{}' connect failed: {}", server_name, exc)
            # Ensure no stale tools linger after a failed (re)connect.
            reingest_mcp_server(self._registry, server_name, [])
            self._safe_index()
            return self._mark(server_name, state="error", last_error=str(exc))

    def _build_client(self, connections: dict[str, Any]) -> Any:
        from langchain_mcp_adapters.client import MultiServerMCPClient

        return MultiServerMCPClient(connections)

    async def _close_session(self, server_name: str) -> None:
        """Best-effort teardown of a server's live client/session.

        The adapter's session is short-lived (no persistent handle to exit), so
        this drops our reference. If a future adapter exposes an explicit close,
        call it here.
        """
        client = self._clients.pop(server_name, None)
        if client is None:
            return
        close = getattr(client, "aclose", None) or getattr(client, "close", None)
        if close is not None:
            try:
                result = close()
                if asyncio.iscoroutine(result):
                    await result
            except Exception as exc:
                logger.warning("MCP '{}' session close error (ignored): {}", server_name, exc)

    def _safe_index(self) -> None:
        """Refresh the semantic search index; never let an index error escape."""
        try:
            self._registry.index_descriptions()
        except Exception as exc:
            logger.warning("MCP index refresh failed (ignored): {}", exc)

    def _mark(self, server_name: str, **fields: Any) -> ServerStatus:
        st = self._status.get(server_name) or ServerStatus(name=server_name)
        self._status[server_name] = st.model_copy(update=fields)
        return self._status[server_name]

    def _set(self, server_name: str, status: ServerStatus) -> ServerStatus:
        self._status[server_name] = status
        return status
