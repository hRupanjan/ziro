"""F18 — McpManager lifecycle + non-fatal posture + idempotent re-ingest.

Fully offline: ``_build_connection`` / ``_fetch_one`` and the client are stubbed,
``index_descriptions`` is patched to a no-op so no vector store is touched.
"""

from __future__ import annotations

import asyncio
import time
from unittest.mock import patch

import pytest
from langchain_core.tools import StructuredTool

from ziro.tools.bootstrap import reingest_mcp_server
from ziro.tools.mcp_manager import McpManager
from ziro.tools.registry import ToolRegistry


def _tool(name: str) -> StructuredTool:
    def fn(query: str) -> str:
        return f"r:{name}"

    return StructuredTool.from_function(fn, name=name, description=f"Does {name}.")


def _registry() -> ToolRegistry:
    r = ToolRegistry()
    # index_descriptions hits the vector store; stub it on the instance.
    r.index_descriptions = lambda collection="tools": 0  # type: ignore[method-assign]
    return r


def _config(*names: str) -> dict:
    return {
        "servers": {
            n: {"transport": "stdio", "command": "npx", "args": [], "enabled": True}
            for n in names
        }
    }


# ---------------------------------------------------------------------------
# reingest_mcp_server / registry unregister (idempotency primitive)
# ---------------------------------------------------------------------------

def test_reingest_replaces_idempotently():
    reg = ToolRegistry()
    removed, added = reingest_mcp_server(reg, "fs", [_tool("read"), _tool("write")])
    assert (removed, added) == (0, 2)
    # Re-run with the same set → still exactly 2 descriptors (no duplicates).
    removed2, added2 = reingest_mcp_server(reg, "fs", [_tool("read"), _tool("write")])
    assert added2 == 2
    assert removed2 == 2  # the prior two were removed first
    fs = [d for d in reg.all_descriptors() if d.namespace == "fs"]
    assert len(fs) == 2


def test_reingest_empty_removes_all():
    reg = ToolRegistry()
    reingest_mcp_server(reg, "fs", [_tool("read")])
    removed, added = reingest_mcp_server(reg, "fs", [])
    assert (removed, added) == (1, 0)
    assert [d for d in reg.all_descriptors() if d.namespace == "fs"] == []


def test_reingest_keeps_mcp_source():
    reg = ToolRegistry()
    reingest_mcp_server(reg, "fs", [_tool("read")])
    assert reg.source_of("fs:read") == "mcp"


def test_unregister_namespace_only_touches_its_namespace():
    reg = ToolRegistry()
    reg.register(_tool("local_a"), "local")
    reingest_mcp_server(reg, "fs", [_tool("read")])
    removed = reg.unregister_namespace("fs")
    assert removed == ["fs:read"]
    assert reg.resolve_qualified_name("local:local_a") == "local:local_a"


# ---------------------------------------------------------------------------
# Construction / status
# ---------------------------------------------------------------------------

def test_initial_status_is_disconnected():
    mgr = McpManager(_registry(), _config("alpha", "beta"))
    st = mgr.status()
    assert set(st) == {"alpha", "beta"}
    assert all(s.state == "disconnected" and s.tool_count == 0 for s in st.values())


def test_disabled_servers_excluded():
    cfg = {
        "servers": {
            "on": {"transport": "stdio", "command": "x", "args": [], "enabled": True},
            "off": {"transport": "stdio", "command": "x", "args": [], "enabled": False},
        }
    }
    mgr = McpManager(_registry(), cfg)
    assert set(mgr.status()) == {"on"}


def test_sync_servers_reconciles_added_and_removed():
    """F34.3 hot-load: sync_servers connects newly-appeared servers and
    disconnects+drops vanished ones (connect/disconnect stubbed offline)."""
    mgr = McpManager(_registry(), _config("keep", "gone"))
    connected: list[str] = []
    disconnected: list[str] = []

    async def _fake_connect(name):
        connected.append(name)

    async def _fake_disconnect(name):
        disconnected.append(name)

    mgr.connect = _fake_connect  # type: ignore[method-assign]
    mgr.disconnect = _fake_disconnect  # type: ignore[method-assign]

    new_cfg = _config("keep", "fresh")  # gone removed, fresh added, keep unchanged
    added, removed = asyncio.run(mgr.sync_servers(new_cfg))

    assert added == ["fresh"] and removed == ["gone"]
    assert connected == ["fresh"] and disconnected == ["gone"]
    assert set(mgr.status()) == {"keep", "fresh"}  # live set reconciled


def test_sync_servers_noop_when_unchanged():
    mgr = McpManager(_registry(), _config("a", "b"))

    async def _boom(name):  # must not be called when nothing changed
        raise AssertionError("connect/disconnect called on a no-op sync")

    mgr.connect = _boom  # type: ignore[method-assign]
    mgr.disconnect = _boom  # type: ignore[method-assign]
    added, removed = asyncio.run(mgr.sync_servers(_config("a", "b")))
    assert added == [] and removed == []


def test_auth_kind_classified():
    cfg = {
        "servers": {
            "plain": {"transport": "stdio", "command": "x", "args": []},
            "hdr": {"transport": "streamable_http", "url": "u", "headers": {"k": "v"}},
            "oa": {
                "transport": "streamable_http",
                "url": "u",
                "auth": {"type": "oauth", "client_id": "c"},
            },
        }
    }
    st = McpManager(_registry(), cfg).status()
    assert st["plain"].auth_kind == "none"
    assert st["hdr"].auth_kind == "headers"
    assert st["oa"].auth_kind == "oauth"


# ---------------------------------------------------------------------------
# connect / disconnect / reconnect
# ---------------------------------------------------------------------------

def _patched(tools_by_server: dict[str, list]):
    """Patch _build_connection (→ dummy conn) and _fetch_one (→ stubbed tools)."""

    async def fake_build(cfg):
        return {"transport": "stdio"}

    async def fake_fetch(client, name):
        return list(tools_by_server.get(name, []))

    return (
        patch("ziro.tools.mcp_manager._build_connection", side_effect=fake_build),
        patch("ziro.tools.mcp_manager._fetch_one", side_effect=fake_fetch),
        patch("ziro.tools.mcp_manager.McpManager._build_client", return_value=object()),
    )


def test_connect_ingests_and_marks_connected():
    reg = _registry()
    mgr = McpManager(reg, _config("fs"))
    p1, p2, p3 = _patched({"fs": [_tool("read"), _tool("write")]})
    with p1, p2, p3:
        st = asyncio.run(mgr.connect("fs"))
    assert st.state == "connected"
    assert st.tool_count == 2
    assert set(st.tools) == {"fs:read", "fs:write"}
    assert {"fs:read", "fs:write"} <= {d.qualified_name for d in reg.all_descriptors()}


def test_connect_zero_tools_is_connected_not_error():
    """A HEALTHY server that genuinely exposes zero tools stays connected."""
    import contextlib

    reg = _registry()
    mgr = McpManager(reg, _config("empty"))

    class _Client:
        @contextlib.asynccontextmanager
        async def session(self, name, *, auto_initialize=True):
            yield object()

    async def fake_build(cfg):
        return {"transport": "stdio"}

    async def fake_load(session, *, server_name=None, **kw):
        return []

    with patch("ziro.tools.mcp_manager._build_connection", side_effect=fake_build), \
        patch("ziro.tools.mcp_manager.McpManager._build_client", return_value=_Client()), \
        patch("langchain_mcp_adapters.tools.load_mcp_tools", side_effect=fake_load):
        st = asyncio.run(mgr.connect("empty"))
        asyncio.run(mgr.aclose())
    assert st.state == "connected"
    assert st.tool_count == 0
    assert st.last_error is None


def test_persist_failure_with_empty_fallback_is_error():
    """Persistent session fails AND the per-call fallback comes back empty → the
    server is dead. This used to render as "connected, 0 tools" in the panel
    (the EBADF / 410-Gone mask) because _fetch_one swallows its own errors."""
    reg = _registry()
    mgr = McpManager(reg, _config("dead"))
    # _patched's object() client has no .session → persistent open fails; the
    # stubbed _fetch_one then returns [] — both paths dead.
    p1, p2, p3 = _patched({"dead": []})
    with p1, p2, p3:
        st = asyncio.run(mgr.connect("dead"))
    assert st.state == "error"
    assert st.last_error
    assert st.tool_count == 0
    assert reg.all_descriptors() == []


def test_disconnect_removes_tools():
    reg = _registry()
    mgr = McpManager(reg, _config("fs"))
    p1, p2, p3 = _patched({"fs": [_tool("read")]})
    with p1, p2, p3:
        asyncio.run(mgr.connect("fs"))
        assert reg.all_descriptors()
        st = asyncio.run(mgr.disconnect("fs"))
    assert st.state == "disconnected"
    assert st.tool_count == 0
    assert reg.all_descriptors() == []


def test_connect_populates_tool_specs_from_registry():
    reg = _registry()
    mgr = McpManager(reg, _config("fs"))
    p1, p2, p3 = _patched({"fs": [_tool("read"), _tool("write")]})
    with p1, p2, p3:
        st = asyncio.run(mgr.connect("fs"))
    by_name = {s.name: s for s in st.tool_specs}
    assert set(by_name) == {"read", "write"}
    # args signature + description come straight off the registry descriptor
    assert "query" in by_name["read"].args
    assert by_name["read"].description == "Does read."


def test_disconnect_clears_tool_specs():
    reg = _registry()
    mgr = McpManager(reg, _config("fs"))
    p1, p2, p3 = _patched({"fs": [_tool("read")]})
    with p1, p2, p3:
        asyncio.run(mgr.connect("fs"))
        st = asyncio.run(mgr.disconnect("fs"))
    assert st.tool_specs == []


def test_reconnect_roundtrips():
    reg = _registry()
    mgr = McpManager(reg, _config("fs"))
    p1, p2, p3 = _patched({"fs": [_tool("read")]})
    with p1, p2, p3:
        asyncio.run(mgr.connect("fs"))
        st = asyncio.run(mgr.reconnect("fs"))
    assert st.state == "connected"
    assert st.tools == ["fs:read"]


def test_reconnect_n_times_no_duplicates():
    reg = _registry()
    mgr = McpManager(reg, _config("fs"))
    p1, p2, p3 = _patched({"fs": [_tool("read"), _tool("write")]})
    with p1, p2, p3:
        asyncio.run(mgr.connect("fs"))
        for _ in range(5):
            asyncio.run(mgr.reconnect("fs"))
    # Exactly two descriptors after N reconnects (idempotent).
    fs_descs = [d for d in reg.all_descriptors() if d.namespace == "fs"]
    assert len(fs_descs) == 2


# ---------------------------------------------------------------------------
# Non-fatal posture
# ---------------------------------------------------------------------------

def test_unknown_server_is_error_not_raise():
    mgr = McpManager(_registry(), _config("fs"))
    st = asyncio.run(mgr.connect("nope"))
    assert st.state == "error"
    assert st.last_error == "unknown server"


def test_build_connection_failure_is_non_fatal():
    reg = _registry()
    mgr = McpManager(reg, _config("bad"))

    async def boom(cfg):
        raise ValueError("bad oauth config")

    with patch("ziro.tools.mcp_manager._build_connection", side_effect=boom):
        st = asyncio.run(mgr.connect("bad"))
    assert st.state == "error"
    assert "bad oauth config" in (st.last_error or "")
    assert reg.all_descriptors() == []


def test_connect_all_one_failure_others_connect():
    reg = _registry()
    mgr = McpManager(reg, _config("good", "bad"))

    async def fake_build(cfg):
        if cfg["__server_name__"] == "bad":
            raise ValueError("nope")
        return {"transport": "stdio"}

    async def fake_fetch(client, name):
        return [_tool("ok")] if name == "good" else []

    with patch("ziro.tools.mcp_manager._build_connection", side_effect=fake_build), \
        patch("ziro.tools.mcp_manager._fetch_one", side_effect=fake_fetch), \
        patch("ziro.tools.mcp_manager.McpManager._build_client", return_value=object()):
        st = asyncio.run(mgr.connect_all())
    assert st["good"].state == "connected"
    assert st["bad"].state == "error"


def test_status_carries_no_token_material():
    cfg = {
        "servers": {
            "oa": {
                "transport": "streamable_http",
                "url": "u",
                "auth": {"type": "oauth", "client_id": "c", "client_secret": "SECRET123"},
            }
        }
    }
    mgr = McpManager(_registry(), cfg)
    blob = mgr.status()["oa"].model_dump_json()
    assert "SECRET123" not in blob
    assert "access_token" not in blob


# ---------------------------------------------------------------------------
# aclose
# ---------------------------------------------------------------------------

def test_aclose_does_not_raise():
    reg = _registry()
    mgr = McpManager(reg, _config("fs"))
    p1, p2, p3 = _patched({"fs": [_tool("read")]})
    with p1, p2, p3:
        asyncio.run(mgr.connect("fs"))
    asyncio.run(mgr.aclose())  # no raise


def test_close_session_awaits_client_aclose():
    reg = _registry()
    mgr = McpManager(reg, _config("fs"))
    closed = {"n": 0}

    class _Client:
        async def aclose(self):
            closed["n"] += 1

    async def fake_build(cfg):
        return {"transport": "stdio"}

    async def fake_fetch(client, name):
        return [_tool("read")]

    with patch("ziro.tools.mcp_manager._build_connection", side_effect=fake_build), \
        patch("ziro.tools.mcp_manager._fetch_one", side_effect=fake_fetch), \
        patch("ziro.tools.mcp_manager.McpManager._build_client", return_value=_Client()):
        asyncio.run(mgr.connect("fs"))
        asyncio.run(mgr.disconnect("fs"))
    assert closed["n"] == 1


# ---------------------------------------------------------------------------
# Persistent session — owner task holds the session open; calls run cross-task;
# teardown exits the session context exactly once with no leaked tasks.
# ---------------------------------------------------------------------------

def test_persistent_session_holds_open_and_tears_down_clean():
    import contextlib

    reg = _registry()
    mgr = McpManager(reg, _config("fs"))
    events = {"entered": 0, "exited": 0}

    class _Session:
        pass

    class _Client:
        @contextlib.asynccontextmanager
        async def session(self, name, *, auto_initialize=True):
            events["entered"] += 1
            try:
                yield _Session()
            finally:
                events["exited"] += 1

    async def fake_build(cfg):
        return {"transport": "stdio"}

    async def fake_load(session, *, server_name=None, **kw):
        return [_tool("read")]

    async def scenario():
        await mgr.connect("fs")
        # owner task is alive and parked on its shutdown event while connected
        assert "fs" in mgr._owner and not mgr._owner["fs"].done()
        # invoke from THIS task — a different task than the owner holding the session
        tool = {t.name: t for t in reg.get(["fs:read"])}["read"]
        out = await tool.ainvoke(
            {"type": "tool_call", "name": "read", "id": "1", "args": {"query": "q"}}
        )
        await mgr.aclose()
        return out

    # load_mcp_tools is imported inside _serve_session from the adapter package.
    with patch("ziro.tools.mcp_manager._build_connection", side_effect=fake_build), \
        patch("ziro.tools.mcp_manager.McpManager._build_client", return_value=_Client()), \
        patch("langchain_mcp_adapters.tools.load_mcp_tools", side_effect=fake_load):
        out = asyncio.run(scenario())

    assert mgr.status()["fs"].tool_count == 1          # session-bound tool ingested
    assert out.content == "r:read"                      # cross-task call succeeded
    assert events == {"entered": 1, "exited": 1}        # opened + closed exactly once
    assert len(mgr._owner) == 0 and len(mgr._shutdown) == 0  # no leaked owner task


def test_stale_call_reconnects_and_retries_once():
    import contextlib

    reg = _registry()
    mgr = McpManager(reg, _config("fs"))
    state = {"alive": False, "loads": 0}

    class _Session:
        pass

    class _Client:
        @contextlib.asynccontextmanager
        async def session(self, name, *, auto_initialize=True):
            yield _Session()

    async def fake_build(cfg):
        return {"transport": "stdio"}

    def _make_tool() -> StructuredTool:
        async def _call(**kwargs):
            if not state["alive"]:
                raise ConnectionError("stale session")  # transport-level → retryable
            return "ok"

        return StructuredTool(
            name="read",
            description="read",
            args_schema={"type": "object", "properties": {"query": {"type": "string"}}},
            coroutine=_call,
        )

    async def fake_load(session, *, server_name=None, **kw):
        state["loads"] += 1
        if state["loads"] >= 2:
            state["alive"] = True  # the reconnect heals the connection
        return [_make_tool()]

    async def scenario():
        await mgr.connect("fs")  # load #1, connection "dead"
        tool = {t.name: t for t in reg.get(["fs:read"])}["read"]
        out = await tool.ainvoke(
            {"type": "tool_call", "name": "read", "id": "1", "args": {"query": "q"}}
        )
        await mgr.aclose()
        return out

    with patch("ziro.tools.mcp_manager._build_connection", side_effect=fake_build), \
        patch("ziro.tools.mcp_manager.McpManager._build_client", return_value=_Client()), \
        patch("langchain_mcp_adapters.tools.load_mcp_tools", side_effect=fake_load):
        out = asyncio.run(scenario())

    assert out.content == "ok"            # retry on the freshly-reconnected tool succeeded
    assert state["loads"] == 2           # exactly one reconnect (initial connect + one heal)
    assert mgr._generation["fs"] == 2    # generation bumped once


def test_non_transport_failure_after_reconnect_surfaces():
    """If the reconnect can't heal it (tool still raises), the error surfaces — the
    retry is one-shot, it does not loop."""
    import contextlib

    reg = _registry()
    mgr = McpManager(reg, _config("fs"))
    loads = {"n": 0}

    class _Client:
        @contextlib.asynccontextmanager
        async def session(self, name, *, auto_initialize=True):
            yield object()

    async def fake_build(cfg):
        return {"transport": "stdio"}

    async def fake_load(session, *, server_name=None, **kw):
        loads["n"] += 1

        async def _call(**kwargs):
            raise ConnectionError("still dead")

        return [
            StructuredTool(
                name="read",
                description="read",
                args_schema={"type": "object", "properties": {}},
                coroutine=_call,
            )
        ]

    async def scenario():
        await mgr.connect("fs")
        tool = {t.name: t for t in reg.get(["fs:read"])}["read"]
        with pytest.raises(ConnectionError):
            await tool.ainvoke({"type": "tool_call", "name": "read", "id": "1", "args": {}})
        await mgr.aclose()

    with patch("ziro.tools.mcp_manager._build_connection", side_effect=fake_build), \
        patch("ziro.tools.mcp_manager.McpManager._build_client", return_value=_Client()), \
        patch("langchain_mcp_adapters.tools.load_mcp_tools", side_effect=fake_load):
        asyncio.run(scenario())

    assert loads["n"] == 2  # initial + exactly one reconnect attempt, then give up


# ---------------------------------------------------------------------------
# F06 continuity — source/qname preserved across reconnect
# ---------------------------------------------------------------------------

def test_reconnect_preserves_source_and_qname():
    reg = _registry()
    mgr = McpManager(reg, _config("fs"))
    p1, p2, p3 = _patched({"fs": [_tool("read")]})
    with p1, p2, p3:
        asyncio.run(mgr.connect("fs"))
        asyncio.run(mgr.reconnect("fs"))
    assert reg.source_of("fs:read") == "mcp"
    desc = next(d for d in reg.all_descriptors() if d.qualified_name == "fs:read")
    assert desc.namespace == "fs"


# ---------------------------------------------------------------------------
# Concurrency under the lock
# ---------------------------------------------------------------------------

def test_concurrent_connects_serialize_under_lock():
    reg = _registry()
    mgr = McpManager(reg, _config("a", "b"))
    order: list[str] = []

    async def fake_build(cfg):
        name = cfg["__server_name__"]
        order.append(f"start:{name}")
        await asyncio.sleep(0.01)
        order.append(f"end:{name}")
        return {"transport": "stdio"}

    async def fake_fetch(client, name):
        return [_tool("t")]

    async def run():
        with patch("ziro.tools.mcp_manager._build_connection", side_effect=fake_build), \
            patch("ziro.tools.mcp_manager._fetch_one", side_effect=fake_fetch), \
            patch("ziro.tools.mcp_manager.McpManager._build_client", return_value=object()):
            await asyncio.gather(mgr.connect("a"), mgr.connect("b"))

    asyncio.run(run())
    # Under the lock, one server's connect fully completes before the next starts:
    # no interleaving (start:a, start:b, end:a, end:b would be interleaved).
    pairs = [order[i:i + 2] for i in range(0, len(order), 2)]
    for start, end in pairs:
        assert start.split(":")[1] == end.split(":")[1]


def test_connect_all_runs_servers_concurrently():
    """connect_all overlaps every server's (slow) network connect instead of
    serializing them one-at-a-time — the fix for startup waiting on the *sum* of
    all servers' connect times rather than the slowest. (Individual connect() calls
    still serialize — see test_concurrent_connects_serialize_under_lock.)"""
    reg = _registry()
    mgr = McpManager(reg, _config("a", "b", "c"))
    order: list[str] = []

    async def fake_build(cfg):
        name = cfg["__server_name__"]
        order.append(f"start:{name}")
        await asyncio.sleep(0.05)  # stand-in for the real OAuth / session-open latency
        order.append(f"end:{name}")
        return {"transport": "stdio"}

    async def fake_fetch(client, name):
        return [_tool("t")]

    async def run():
        with patch("ziro.tools.mcp_manager._build_connection", side_effect=fake_build), \
            patch("ziro.tools.mcp_manager._fetch_one", side_effect=fake_fetch), \
            patch("ziro.tools.mcp_manager.McpManager._build_client", return_value=object()):
            st = await mgr.connect_all()
        return st

    st = asyncio.run(run())
    # All three connects START before any of them END → genuinely concurrent. The old
    # lock-serialized path produced [start:a, end:a, start:b, end:b, start:c, end:c].
    assert order[:3] == ["start:a", "start:b", "start:c"]
    assert all(s.state == "connected" for s in st.values())


# ---------------------------------------------------------------------------
# Bounded fallback + fail fast + humanized errors
# ---------------------------------------------------------------------------

def test_humanize_mcp_error_maps_common_causes():
    import asyncio

    from ziro.tools.mcp_manager import humanize_mcp_error

    assert humanize_mcp_error(asyncio.TimeoutError(), 15) == "timed out (15s)"
    assert "command not found" in humanize_mcp_error(FileNotFoundError("npx"), 15)
    assert humanize_mcp_error(RuntimeError("Connection refused by host"), 15) == "connection refused"
    long = humanize_mcp_error(RuntimeError("x" * 500), 15)
    assert len(long) <= 120
    # A whitespace-only message must NOT IndexError (it would escape _connect_locked's
    # except and strand the server in "connecting" — the exact bug this feature fixes).
    assert humanize_mcp_error(RuntimeError("   "), 15) == "RuntimeError"
    assert humanize_mcp_error(Exception("\n\n"), 15) == "Exception"


def test_persistent_timeout_marks_error_without_calling_fetch(monkeypatch):
    """A persistent-session TIMEOUT must fail fast: NO per-call fallback, state=error."""
    import asyncio

    reg = _registry()
    mgr = McpManager(reg, {"servers": {"slow": {"transport": "stdio", "command": "npx",
                                                 "timeout_s": 0.05, "enabled": True}}})
    fetch_called = {"n": 0}

    async def fake_build(cfg):
        return {"transport": "stdio"}

    async def never(self, server_name, client, timeout_s):  # patched onto the class → self first
        raise asyncio.TimeoutError

    async def fake_fetch(client, name):
        fetch_called["n"] += 1
        return [_tool("x")]

    monkeypatch.setattr("ziro.tools.mcp_manager._build_connection", fake_build)
    monkeypatch.setattr("ziro.tools.mcp_manager.McpManager._build_client", lambda self, c: object())
    monkeypatch.setattr("ziro.tools.mcp_manager.McpManager._open_persistent_session", never)
    monkeypatch.setattr("ziro.tools.mcp_manager._fetch_one", fake_fetch)

    st = asyncio.run(mgr.connect("slow"))
    assert st.state == "error"
    assert "timed out" in (st.last_error or "")
    assert fetch_called["n"] == 0  # fallback skipped on timeout


def test_bounded_fallback_never_hangs(monkeypatch):
    """A fast persistent error → per-call fallback; if that fallback HANGS it is
    bounded by the connect budget and the server ends in 'error', never 'connecting'."""
    import asyncio

    reg = _registry()
    mgr = McpManager(reg, {"servers": {"h": {"transport": "stdio", "command": "npx",
                                             "timeout_s": 0.05, "enabled": True}}})

    async def fake_build(cfg):
        return {"transport": "stdio"}

    async def fast_error(self, server_name, client, timeout_s):  # patched onto class → self first
        raise RuntimeError("persistent transport unsupported")

    async def hang(client, name):
        await asyncio.Event().wait()  # would hang forever if unbounded
        return []

    monkeypatch.setattr("ziro.tools.mcp_manager._build_connection", fake_build)
    monkeypatch.setattr("ziro.tools.mcp_manager.McpManager._build_client", lambda self, c: object())
    monkeypatch.setattr("ziro.tools.mcp_manager.McpManager._open_persistent_session", fast_error)
    monkeypatch.setattr("ziro.tools.mcp_manager._fetch_one", hang)
    # The real connect budget is max(timeout_s, _CONNECT_TIMEOUT_FLOOR_S) = 15s (the
    # floor dominates a tiny per-server timeout_s like 0.05 here) — shrink the floor
    # for this test only so it stays fast while exercising the identical bounding
    # code path (asyncio.wait_for(_fetch_one(...), timeout=connect_timeout)).
    monkeypatch.setattr("ziro.tools.mcp_manager._CONNECT_TIMEOUT_FLOOR_S", 0.1)

    st = asyncio.run(asyncio.wait_for(mgr.connect("h"), timeout=5))  # test-level guard
    assert st.state == "error"
    assert "timed out" in (st.last_error or "")


# ---------------------------------------------------------------------------
# Index refresh must not starve the event loop
# ---------------------------------------------------------------------------

def test_safe_index_does_not_block_the_event_loop():
    """``index_descriptions`` is synchronous and can take tens of seconds on a cold
    start (it loads the embedding model, then embeds every descriptor). Running it
    directly on the event loop freezes every SIBLING server's in-flight connect —
    their HTTP/stdio handshakes starve and blow their own timeouts, so the first
    server to connect knocks the rest into state="error". This is the startup
    "some MCPs randomly fail to connect" bug: it reproduces only when an MCP server
    connects before the background embedding warm finishes.

    Assert the loop keeps breathing while the (slow, blocking) index runs.
    """
    reg = _registry()
    blocking_index_s = 0.5

    def slow_index(collection: str = "tools") -> int:
        time.sleep(blocking_index_s)  # stands in for the cold embedding-model load
        return 0

    reg.index_descriptions = slow_index  # type: ignore[method-assign]
    mgr = McpManager(reg, _config("a"))

    async def run() -> float:
        worst = 0.0

        async def watchdog() -> None:
            nonlocal worst
            last = time.monotonic()
            while True:
                await asyncio.sleep(0.01)
                now = time.monotonic()
                worst = max(worst, now - last - 0.01)
                last = now

        wd = asyncio.create_task(watchdog())
        with patch("ziro.tools.mcp_manager._build_connection", side_effect=_fake_build), \
            patch("ziro.tools.mcp_manager._fetch_one", side_effect=_fake_fetch_one), \
            patch("ziro.tools.mcp_manager.McpManager._build_client", return_value=object()):
            await mgr.connect_all()
            assert mgr._index_task is not None
            await mgr._index_task  # the refresh runs in the background now
        wd.cancel()
        return worst

    worst = asyncio.run(run())
    assert worst < blocking_index_s / 2, (
        f"event loop stalled {worst:.2f}s on index_descriptions — sibling MCP "
        "connects would starve and time out"
    )


def test_connect_does_not_wait_for_index_and_refreshes_are_coalesced():
    """connect_all must return (servers "connected") without waiting on the index,
    which blocks until the embeddings provider is READY; and N servers connecting
    together must trigger one refresh, not N back-to-back full re-embeds."""
    import threading

    reg = _registry()
    gate = threading.Event()
    calls = {"n": 0}

    def gated_index(collection: str = "tools") -> int:
        calls["n"] += 1
        gate.wait(5)  # stands in for waiting on embeddings READY
        return 0

    reg.index_descriptions = gated_index  # type: ignore[method-assign]
    mgr = McpManager(reg, _config("a", "b", "c"))

    async def run() -> None:
        with patch("ziro.tools.mcp_manager._build_connection", side_effect=_fake_build),             patch("ziro.tools.mcp_manager._fetch_one", side_effect=_fake_fetch_one),             patch("ziro.tools.mcp_manager.McpManager._build_client", return_value=object()):
            st = await asyncio.wait_for(mgr.connect_all(), timeout=2)
        assert all(s.state == "connected" for s in st.values())
        gate.set()
        assert mgr._index_task is not None
        await mgr._index_task

    asyncio.run(run())
    assert 1 <= calls["n"] <= 2  # one refresh, plus at most one catch-up


async def _fake_build(cfg):
    return {"transport": "stdio"}


async def _fake_fetch_one(client, name):
    return [_tool("t")]


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
