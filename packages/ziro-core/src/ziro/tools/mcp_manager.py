"""F18 — McpManager: live MCP connection manager over a shared ToolRegistry.

Holds the per-server config + a ``ServerStatus`` snapshot and (re)ingests a
server's tools into the shared ``ToolRegistry`` on every (re)connect so discovery
(``search_tools`` / ``list_tools``) stays current. Its public async API
(``connect`` / ``disconnect`` / ``reconnect`` / ``status`` + ``connect_all`` /
``aclose``) is the contract the F17 MCP control panel drives.

Failure posture is non-fatal: a connect/auth/config error sets ``state="error"``
with ``last_error`` and is logged — it never raises out of the manager.

Session lifecycle: each connected server is held open by a dedicated **owner
task** that enters ``async with MultiServerMCPClient.session(name)`` and parks on a
shutdown event, keeping one live ``ClientSession`` for the whole connection. Tools
are bound to that session (``load_mcp_tools(session)``), so a tool call **reuses
the open connection** instead of reconnecting per call — the difference between
~38s and ~2s on a slow remote endpoint. The owner task opens *and* closes the
session in the same task (anyio cancel scopes are task-bound); tool calls run from
the graph task and only round-trip a request over the already-running connection.
If the persistent open fails, we fall back to the per-call ``_fetch_one`` path so a
connection never regresses to no-MCP. ``_close_session`` signals the owner to exit
and awaits its clean teardown; all teardown routes (disconnect / reconnect /
aclose) go through it.
"""

from __future__ import annotations

import asyncio
import contextvars
import functools
from typing import TYPE_CHECKING, Any

from loguru import logger

from ziro.tools.bootstrap import reingest_mcp_server
from ziro.tools.mcp_client import (
    _apply_allowlist,
    _build_connection,
    _fetch_one,
    _server_timeout,
    _wrap_timeout,
)
from ziro.tools.mcp_models import ServerStatus, ToolSpec, auth_kind_of
from ziro.tools.registry import ToolRegistry

if TYPE_CHECKING:
    from langchain_core.tools import BaseTool
    from langchain_mcp_adapters.client import MultiServerMCPClient

# Extra headroom for the one-time session open + tool listing (can be much slower
# than a single call — e.g. a remote server enumerating dozens of tools), on top
# of the per-call timeout that bounds individual invocations. Kept modest so a
# dead/unreachable server errors out and stops blocking the startup indicator
# quickly, rather than pinning "connecting MCP" for minutes; a server that needs
# more can raise its own per-call ``timeout_s`` (the connect budget is the max of
# the two).
_CONNECT_TIMEOUT_FLOOR_S = 15.0


def humanize_mcp_error(exc: BaseException, timeout_s: float) -> str:
    """Map a raw connect exception to a short, human-readable reason for the panel /
    settle summary. Unwraps ExceptionGroups; never raises."""
    inner: BaseException = exc
    while getattr(inner, "exceptions", None):
        inner = inner.exceptions[0]  # type: ignore[attr-defined]
    if isinstance(inner, asyncio.TimeoutError):
        return f"timed out ({int(timeout_s)}s)"
    # Strip BEFORE the fallback: a whitespace-only message is truthy, so
    # ``str(inner) or name`` would keep it, then ``"".splitlines()[0]`` would
    # IndexError — and since this is called inside _connect_locked's except, that
    # would escape before _mark(error), stranding the server in "connecting" (the
    # exact bug this feature fixes). A non-empty msg always yields ≥1 splitline.
    msg = str(inner).strip() or type(inner).__name__
    low = msg.lower()
    if isinstance(inner, FileNotFoundError) or "winerror 2" in low \
            or "no such file" in low or "not found" in low:
        return "command not found (is npx/uvx/docker installed?)"
    if "refused" in low or "econnrefused" in low:
        return "connection refused"
    return msg.splitlines()[0][:120]


# Set while a stale-call retry is running so the fresh tool's own reconnect wrapper
# doesn't reconnect again — guarantees at most ONE reconnect+retry per call. A
# ContextVar is per-task, so concurrent calls in different tasks don't interfere.
_MCP_IN_RETRY: contextvars.ContextVar[bool] = contextvars.ContextVar(
    "mcp_in_retry", default=False
)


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
        # Per-server live MultiServerMCPClient (built lazily on connect).
        self._clients: dict[str, "MultiServerMCPClient"] = {}
        # Per-server persistent-session machinery: an owner task holds the session
        # open and parks on its shutdown event until teardown.
        self._owner: dict[str, asyncio.Task] = {}
        self._shutdown: dict[str, asyncio.Event] = {}
        # Bumped on every successful (re)connect; tools bind to the generation they
        # were ingested at, so a stale-call retry can dedup concurrent reconnects.
        self._generation: dict[str, int] = {}
        self._lock = asyncio.Lock()  # serialize topology mutations
        # Serializes the (threaded) index refresh; see _safe_index. Distinct from
        # _lock: connect_all fans out _connect_locked concurrently under ONE hold of
        # _lock, so _lock does not serialize the siblings' index calls.
        self._index_lock = asyncio.Lock()
        # Coalesced background index refresh; see _index_soon.
        self._index_task: asyncio.Task | None = None
        self._index_dirty = False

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
            self._index_soon()
            self._status[server_name] = st.model_copy(
                update={
                    "state": "disconnected",
                    "tool_count": 0,
                    "tools": [],
                    "tool_specs": [],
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
        """Connect every enabled server **concurrently** so their slow network I/O
        (OAuth, persistent-session open, remote tool listing) OVERLAPS — startup
        waits on the *slowest* server, not the sum of all of them.

        The whole batch runs under a single hold of the topology lock, so a
        panel-driven ``connect``/``disconnect``/``reconnect`` still can't interleave
        with startup; the parallelism is *inside* the batch — the lock holder fans out
        ``_connect_locked`` for every server at once (NOT ``self.connect``, which would
        re-take the same non-reentrant lock and serialize the servers one-at-a-time as
        this method used to). Each server's connect is independently non-fatal, and
        ``return_exceptions=True`` keeps one failure from cancelling its siblings.
        Individual ``connect()`` calls keep serializing against each other (each takes
        the lock on its own) — only this batch path runs them in parallel.
        """
        async with self._lock:
            await asyncio.gather(
                *(self._connect_locked(n) for n in self._servers),
                return_exceptions=True,
            )
        return self.status()

    async def sync_servers(self, mcp_config: dict[str, Any] | None) -> tuple[list[str], list[str]]:
        """Reconcile the live server set against ``mcp_config`` (F34.3 hot-load):
        connect servers that newly appear, disconnect + drop servers that vanished.
        Used after a `/plugins` install/remove/enable/disable so a plugin's MCP
        servers come online (or go away) without a session rebuild. Returns
        ``(added, removed)`` server names. Each connect/disconnect is non-fatal."""
        cfg = mcp_config or {"servers": {}}
        new = {
            n: c for n, c in cfg.get("servers", {}).items()
            if c.get("enabled", True) is not False
        }
        added = [n for n in new if n not in self._servers]
        removed = [n for n in self._servers if n not in new]
        for name in removed:
            try:
                await self.disconnect(name)
            except Exception as exc:  # noqa: BLE001 — best-effort teardown
                logger.warning("MCP '{}' hot-unload error (ignored): {}", name, exc)
            self._servers.pop(name, None)
            self._status.pop(name, None)
        for name in added:
            self._servers[name] = new[name]
            self._status[name] = ServerStatus(
                name=name,
                transport=new[name].get("transport", "stdio"),
                auth_kind=auth_kind_of(new[name]),
            )
            try:
                await self.connect(name)
            except Exception as exc:  # noqa: BLE001 — a down server never breaks the rest
                logger.warning("MCP '{}' hot-load connect error (ignored): {}", name, exc)
        return added, removed

    async def aclose(self) -> None:
        if self._index_task is not None:
            self._index_task.cancel()  # the in-flight thread finishes on its own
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
        cfg = {**cfg, "__server_name__": server_name}  # tells the OAuth broker its cache
        timeout_s = _server_timeout(cfg)
        # Computed here (not only inside _open_persistent_session) so it is in scope for
        # the outer except's humanized reason AND bounds the per-call fallback below.
        connect_timeout = max(timeout_s, _CONNECT_TIMEOUT_FLOOR_S)
        try:
            conn = await _build_connection(cfg)  # may run an OAuth flow (once)
            client = self._build_client({server_name: conn})
            self._clients[server_name] = client
            persist_error: Exception | None = None
            try:
                tools = await self._open_persistent_session(server_name, client, timeout_s)
            except asyncio.TimeoutError:
                # Slow/unresponsive server: a per-call fetch would also be slow, so fail
                # fast instead of spending a SECOND full budget. Outer handler marks error.
                await self._stop_owner(server_name)
                raise
            except Exception as exc:
                logger.warning(
                    "MCP '{}' persistent session unavailable ({}: {}); using per-call fetch.",
                    server_name,
                    type(exc).__name__,
                    exc,
                )
                await self._stop_owner(server_name)
                persist_error = exc
                # BOUNDED: a hung per-call fetch must never pin the server in "connecting".
                tools = await asyncio.wait_for(
                    _fetch_one(client, server_name), timeout=connect_timeout
                )
            if persist_error is not None and not tools:
                # Both paths died — surface an honest error, not "connected, 0 tools".
                raise RuntimeError(
                    f"{type(persist_error).__name__}: {persist_error}"
                ) from persist_error
            tools = _apply_allowlist(tools, cfg.get("allowlist") or None)
            gen = self._generation.get(server_name, 0) + 1
            self._generation[server_name] = gen
            tools = [
                self._wrap_reconnect(_wrap_timeout(t, timeout_s), server_name, gen)
                for t in tools
            ]
            reingest_mcp_server(self._registry, server_name, tools)
            self._index_soon()
            return self._mark(
                server_name,
                state="connected",
                tool_count=len(tools),
                tools=[f"{server_name}:{t.name}" for t in tools],
                tool_specs=self._tool_specs(server_name),
                last_error=None,
            )
        except Exception as exc:  # auth/config error, timeout, or both-paths-dead: non-fatal
            logger.warning("MCP '{}' connect failed: {}", server_name, exc)
            await self._close_session(server_name)
            reingest_mcp_server(self._registry, server_name, [])
            self._index_soon()
            return self._mark(
                server_name,
                state="error",
                last_error=humanize_mcp_error(exc, connect_timeout),
            )

    def _build_client(self, connections: dict[str, Any]) -> "MultiServerMCPClient":
        from langchain_mcp_adapters.client import MultiServerMCPClient

        return MultiServerMCPClient(connections)

    async def _open_persistent_session(
        self, server_name: str, client: "MultiServerMCPClient", timeout_s: float
    ) -> list:
        """Spawn the owner task that holds ``client.session(name)`` open and return
        the session-bound tools it loads.

        Raises if the session can't open / list tools within the connect budget; the
        caller falls back to per-call fetch. On any failure here the owner task is
        already torn down (timeout path cancels it via ``_close_session``)."""
        loop = asyncio.get_running_loop()
        ready: asyncio.Future = loop.create_future()
        shutdown = asyncio.Event()
        self._shutdown[server_name] = shutdown
        task = asyncio.create_task(
            self._serve_session(server_name, client, ready, shutdown),
            name=f"mcp-session-{server_name}",
        )
        self._owner[server_name] = task
        connect_timeout = max(timeout_s, _CONNECT_TIMEOUT_FLOOR_S)
        # wait_for cancels only OUR future on timeout, not the owner task; the
        # except path in _connect_locked calls _close_session to stop the owner.
        return await asyncio.wait_for(ready, timeout=connect_timeout)

    async def _serve_session(
        self,
        server_name: str,
        client: "MultiServerMCPClient",
        ready: asyncio.Future,
        shutdown: asyncio.Event,
    ) -> None:
        """Owner coroutine: open one session, hand its tools to ``ready``, then park
        on ``shutdown`` so the connection stays live. Opens AND closes the session in
        this one task (anyio cancel scopes are task-bound)."""
        from langchain_mcp_adapters.tools import load_mcp_tools

        try:
            async with client.session(server_name) as session:
                tools = await load_mcp_tools(session, server_name=server_name)
                logger.info(
                    "MCP '{}': persistent session open, {} tool(s)", server_name, len(tools)
                )
                if not ready.done():
                    ready.set_result(tools)
                await shutdown.wait()  # keep the session open until teardown
        except asyncio.CancelledError:
            raise
        except BaseException as exc:  # unwrap ExceptionGroup so the real cause shows
            inner: BaseException = exc
            while getattr(inner, "exceptions", None):
                inner = inner.exceptions[0]  # type: ignore[attr-defined]
            if not ready.done():
                ready.set_exception(
                    inner if isinstance(inner, Exception) else RuntimeError(str(inner))
                )
            else:
                logger.warning(
                    "MCP '{}' persistent session ended early: {}", server_name, inner
                )
        # leaving the `async with` here (same task) closes the session/transport cleanly

    def _wrap_reconnect(self, tool: "BaseTool", server_name: str, bound_gen: int) -> "BaseTool":
        """Wrap an (already timeout-bounded) MCP tool so a dropped/stale connection
        is healed transparently: on a raised transport error, reconnect the server
        once and retry the call on the freshly-ingested tool.

        Safe to retry because MCP adapter tools run with ``handle_tool_errors=True``
        — a tool's *own* error comes back as content, so a raised exception is a
        transport/protocol failure, not bad arguments. Our own ``TimeoutError`` and
        ``CancelledError`` are never retried (a timeout already bounded the wait)."""
        own_call = getattr(tool, "coroutine", None)
        if own_call is None:  # sync-only tool (no async path) — nothing to wrap
            return tool
        tool_name = tool.name
        mgr = self

        @functools.wraps(own_call)
        async def _with_reconnect(*args: Any, **kwargs: Any) -> Any:
            # During a retry, call straight through — never reconnect a second time.
            if _MCP_IN_RETRY.get():
                return await own_call(*args, **kwargs)
            try:
                return await own_call(*args, **kwargs)
            except (asyncio.CancelledError, TimeoutError):
                raise
            except Exception as exc:  # transport/protocol failure → heal + retry once
                fresh = await mgr._reconnect_for_retry(server_name, tool_name, bound_gen, exc)
                fresh_call = getattr(fresh, "coroutine", None)
                if fresh_call is None:
                    raise  # reconnect failed / tool gone → surface the original error
                token = _MCP_IN_RETRY.set(True)
                try:
                    return await fresh_call(*args, **kwargs)
                finally:
                    _MCP_IN_RETRY.reset(token)

        tool.coroutine = _with_reconnect  # type: ignore[attr-defined]
        return tool

    async def _reconnect_for_retry(
        self, server_name: str, tool_name: str, bound_gen: int, exc: Exception
    ) -> "BaseTool | None":
        """Reconnect ``server_name`` (unless another call already did since this tool
        was bound) and return the freshly-ingested tool object, or ``None`` if the
        reconnect failed. Serialized under the topology lock like every (re)connect."""
        logger.warning(
            "MCP '{}' call '{}' failed ({}: {}); reconnecting and retrying once.",
            server_name,
            tool_name,
            type(exc).__name__,
            exc,
        )
        async with self._lock:
            # Dedup: only reconnect if nobody else already bumped the generation
            # (a concurrent stale call on the same dead session).
            if self._generation.get(server_name, 0) <= bound_gen:
                await self._close_session(server_name)
                await self._connect_locked(server_name)
        fresh = self._registry.get([f"{server_name}:{tool_name}"])
        return fresh[0] if fresh else None

    async def _stop_owner(self, server_name: str) -> None:
        """Signal the owner task to exit its session context and await its clean
        close (cancel if it overruns). Leaves the client reference untouched.
        Idempotent and never raises."""
        shutdown = self._shutdown.pop(server_name, None)
        if shutdown is not None:
            shutdown.set()
        task = self._owner.pop(server_name, None)
        if task is None:
            return
        try:
            await asyncio.wait_for(asyncio.shield(task), timeout=10.0)
        except asyncio.TimeoutError:
            task.cancel()
            try:
                await task
            except (asyncio.CancelledError, Exception):
                pass
        except (asyncio.CancelledError, Exception):
            pass

    async def _close_session(self, server_name: str) -> None:
        """Best-effort teardown: stop the owner task (closing its session), then drop
        the client reference. Idempotent and never raises. All teardown routes
        (disconnect / reconnect / aclose) call this."""
        await self._stop_owner(server_name)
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

    def _index_soon(self) -> None:
        """Refresh the tool index in the background instead of awaiting it on the
        connect path. ``index_descriptions`` waits for the embeddings provider to be
        READY (model + scheduled index tasks, incl. the reranker warm), so awaiting
        it held every server in "connecting" and ``connect_all`` open for seconds
        after the session was live. The registry already holds the new tools
        (reingest runs first), so search sees the same set either way.

        Coalesced: N servers connecting at once trigger one refresh, plus one more
        if tools changed while it ran, instead of N full re-embeds back to back."""
        self._index_dirty = True
        if self._index_task is None or self._index_task.done():
            self._index_task = asyncio.create_task(self._index_loop())

    async def _index_loop(self) -> None:
        while self._index_dirty:
            self._index_dirty = False
            await self._safe_index()

    async def _safe_index(self) -> None:
        """Refresh the semantic search index; never let an index error escape.

        Runs in a worker thread: ``index_descriptions`` is synchronous and blocks for
        as long as the embedding model takes to load (tens of seconds cold) plus the
        embed of every descriptor. On the event loop that freezes every SIBLING
        server's in-flight connect — their handshakes starve, blow their own timeouts,
        and land in state="error" — so the first server to connect used to knock the
        rest offline whenever it beat the background embedding warm (F24). That race
        is why startup MCP failures looked random.

        The dedicated lock keeps indexing one-at-a-time (it rewrites the whole
        collection; concurrent writers would race), which the blocking call used to
        get for free from the GIL. Held only around the index, never around a connect.
        """
        async with self._index_lock:
            try:
                await asyncio.to_thread(self._registry.index_descriptions)
            except Exception as exc:
                logger.warning("MCP index refresh failed (ignored): {}", exc)

    def _tool_specs(self, server_name: str) -> list[ToolSpec]:
        """Peekable per-tool metadata for ``server_name`` from this manager's own
        registry (name, arg signature, description). The F17 panel reads these off
        ``ServerStatus`` so it never has to touch the ToolRegistry itself."""
        return [
            ToolSpec(name=d.name, args=d.args_summary, description=d.description)
            for d in self._registry.all_descriptors()
            if d.namespace == server_name
        ]

    def _mark(self, server_name: str, **fields: Any) -> ServerStatus:
        st = self._status.get(server_name) or ServerStatus(name=server_name)
        self._status[server_name] = st.model_copy(update=fields)
        return self._status[server_name]

    def _set(self, server_name: str, status: ServerStatus) -> ServerStatus:
        self._status[server_name] = status
        return status
