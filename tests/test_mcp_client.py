"""Unit tests for tools/mcp_client.py — mocks MultiServerMCPClient entirely."""

import asyncio
import logging
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from langchain_core.tools import StructuredTool
from loguru import logger as _loguru_logger

from ziro.tools.mcp_client import _apply_allowlist, _build_connection, build_mcp_tools


@pytest.fixture
def caplog(caplog):
    """Bridge loguru → pytest's caplog. mcp_client logs via loguru, which does NOT
    propagate to the stdlib logging that caplog hooks, so without this sink
    caplog.text is always empty. The sink forwards each loguru record into the
    stdlib logging tree under its real module name (``ziro.tools.mcp_client``)."""

    class _PropagateHandler(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            logging.getLogger(record.name).handle(record)

    sink_id = _loguru_logger.add(_PropagateHandler(), level=0, format="{message}")
    try:
        yield caplog
    finally:
        _loguru_logger.remove(sink_id)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _make_tool(name: str) -> StructuredTool:
    def fn(query: str) -> str:
        return f"result from {name}"
    return StructuredTool.from_function(fn, name=name, description=f"Does {name} things.")


# ---------------------------------------------------------------------------
# _build_connection
# ---------------------------------------------------------------------------

def test_build_connection_stdio_minimal():
    cfg = {"transport": "stdio", "command": "npx", "args": ["-y", "some-server"]}
    conn = asyncio.run(_build_connection(cfg))
    assert conn["transport"] == "stdio"
    assert conn["command"] == "npx"
    assert conn["args"] == ["-y", "some-server"]


def test_build_connection_stdio_with_env(monkeypatch):
    # F57 item 8: the stdio subprocess inherits the allowlist (PATH, APPDATA, ...), not the
    # whole environment, with the server's configured env merged on top.
    monkeypatch.setenv("PATH", "from-os-environ")
    monkeypatch.setenv("OTHER_SENTINEL", "from-os-environ")
    cfg = {"transport": "stdio", "command": "npx", "args": [], "env": {"TOKEN": "abc"}}
    conn = asyncio.run(_build_connection(cfg))
    assert conn["env"]["TOKEN"] == "abc"
    assert conn["env"]["PATH"] == "from-os-environ"  # the allowlist passes through
    assert "OTHER_SENTINEL" not in conn["env"]       # nothing else does


def test_build_connection_sse():
    cfg = {"transport": "sse", "url": "http://localhost:9000/sse"}
    conn = asyncio.run(_build_connection(cfg))
    assert conn["transport"] == "sse"
    assert conn["url"] == "http://localhost:9000/sse"


def test_build_connection_sse_with_headers():
    cfg = {"transport": "sse", "url": "http://host/sse", "headers": {"Auth": "Bearer x"}}
    conn = asyncio.run(_build_connection(cfg))
    assert conn["headers"] == {"Auth": "Bearer x"}


def test_build_connection_streamable_http():
    cfg = {"transport": "streamable_http", "url": "http://localhost:8080/mcp"}
    conn = asyncio.run(_build_connection(cfg))
    assert conn["transport"] == "streamable_http"
    assert conn["url"] == "http://localhost:8080/mcp"


def test_build_connection_streamable_http_with_headers():
    cfg = {"transport": "streamable_http", "url": "http://host/mcp", "headers": {"X-Key": "v"}}
    conn = asyncio.run(_build_connection(cfg))
    assert conn["headers"] == {"X-Key": "v"}


def test_build_connection_websocket():
    cfg = {"transport": "websocket", "url": "wss://host/ws"}
    conn = asyncio.run(_build_connection(cfg))
    assert conn["transport"] == "websocket"
    assert conn["url"] == "wss://host/ws"


def test_build_connection_unknown_transport_raises():
    with pytest.raises(ValueError, match="Unknown MCP transport"):
        asyncio.run(_build_connection({"transport": "websocket_custom", "url": "ws://x"}))


# ---------------------------------------------------------------------------
# _apply_allowlist
# ---------------------------------------------------------------------------

def test_apply_allowlist_none_returns_all():
    tools = [_make_tool("a"), _make_tool("b")]
    assert _apply_allowlist(tools, None) is tools


def test_apply_allowlist_empty_list_returns_all():
    tools = [_make_tool("a"), _make_tool("b")]
    result = _apply_allowlist(tools, [])
    assert result == tools


def test_apply_allowlist_filters_to_matching():
    tools = [_make_tool("read_file"), _make_tool("write_file"), _make_tool("list_dir")]
    result = _apply_allowlist(tools, ["read_file", "list_dir"])
    assert [t.name for t in result] == ["read_file", "list_dir"]


def test_apply_allowlist_missing_name_logs_warning(caplog):
    import logging
    tools = [_make_tool("read_file")]
    with caplog.at_level(logging.WARNING, logger="ziro.tools.mcp_client"):
        result = _apply_allowlist(tools, ["read_file", "no_such_tool"])
    assert [t.name for t in result] == ["read_file"]
    assert "no_such_tool" in caplog.text


# ---------------------------------------------------------------------------
# build_mcp_tools — happy path
# ---------------------------------------------------------------------------

def _make_mock_client(tools_by_server: dict[str, list]) -> MagicMock:
    async def fake_get_tools(server_name):
        return tools_by_server.get(server_name, [])

    instance = MagicMock()
    instance.get_tools = AsyncMock(side_effect=fake_get_tools)
    return instance


_MOCK_TARGET = "langchain_mcp_adapters.client.MultiServerMCPClient"


def test_build_mcp_tools_returns_tools_per_server():
    mcp_config = {
        "servers": {
            "filesystem": {
                "transport": "stdio",
                "command": "npx",
                "args": ["-y", "@modelcontextprotocol/server-filesystem", "."],
                "enabled": True,
            }
        }
    }
    fs_tools = [_make_tool("read_file"), _make_tool("list_dir")]

    with patch(_MOCK_TARGET) as MockClient:
        MockClient.return_value = _make_mock_client({"filesystem": fs_tools})
        result = asyncio.run(build_mcp_tools(mcp_config=mcp_config))

    assert "filesystem" in result
    assert len(result["filesystem"]) == 2
    assert {t.name for t in result["filesystem"]} == {"read_file", "list_dir"}


def test_build_mcp_tools_applies_allowlist():
    mcp_config = {
        "servers": {
            "github": {
                "transport": "stdio",
                "command": "npx",
                "args": ["-y", "@modelcontextprotocol/server-github"],
                "allowlist": ["search_repositories"],
                "enabled": True,
            }
        }
    }
    all_tools = [_make_tool("search_repositories"), _make_tool("create_issue"), _make_tool("delete_repo")]

    with patch(_MOCK_TARGET) as MockClient:
        MockClient.return_value = _make_mock_client({"github": all_tools})
        result = asyncio.run(build_mcp_tools(mcp_config=mcp_config))

    assert len(result["github"]) == 1
    assert result["github"][0].name == "search_repositories"


def test_build_mcp_tools_multiple_servers():
    mcp_config = {
        "servers": {
            "fs": {"transport": "stdio", "command": "npx", "args": [], "enabled": True},
            "gh": {"transport": "stdio", "command": "npx", "args": [], "enabled": True},
        }
    }
    tools_map = {
        "fs": [_make_tool("read_file")],
        "gh": [_make_tool("search_repositories")],
    }

    with patch(_MOCK_TARGET) as MockClient:
        MockClient.return_value = _make_mock_client(tools_map)
        result = asyncio.run(build_mcp_tools(mcp_config=mcp_config))

    assert "fs" in result and "gh" in result
    assert result["fs"][0].name == "read_file"
    assert result["gh"][0].name == "search_repositories"


# ---------------------------------------------------------------------------
# build_mcp_tools — disabled servers
# ---------------------------------------------------------------------------

def test_build_mcp_tools_skips_disabled_server():
    mcp_config = {
        "servers": {
            "enabled_srv": {"transport": "stdio", "command": "npx", "args": [], "enabled": True},
            "disabled_srv": {"transport": "stdio", "command": "npx", "args": [], "enabled": False},
        }
    }

    with patch(_MOCK_TARGET) as MockClient:
        MockClient.return_value = _make_mock_client({"enabled_srv": [_make_tool("alpha")]})
        result = asyncio.run(build_mcp_tools(mcp_config=mcp_config))

    assert "enabled_srv" in result
    assert "disabled_srv" not in result
    connections_arg = MockClient.call_args[0][0]
    assert "disabled_srv" not in connections_arg


def test_build_mcp_tools_no_enabled_servers_returns_empty():
    mcp_config = {
        "servers": {
            "srv": {"transport": "stdio", "command": "npx", "args": [], "enabled": False},
        }
    }
    # Early-return path — MultiServerMCPClient import is never reached
    result = asyncio.run(build_mcp_tools(mcp_config=mcp_config))
    assert result == {}


def test_build_mcp_tools_empty_servers_returns_empty():
    result = asyncio.run(build_mcp_tools(mcp_config={"servers": {}}))
    assert result == {}


# ---------------------------------------------------------------------------
# build_mcp_tools — non-fatal failure behavior
# ---------------------------------------------------------------------------

def test_build_mcp_tools_server_failure_is_non_fatal(caplog):
    """A server that raises on get_tools is skipped; other servers still return tools."""
    import logging

    mcp_config = {
        "servers": {
            "bad_srv": {"transport": "stdio", "command": "npx", "args": [], "enabled": True},
            "good_srv": {"transport": "stdio", "command": "npx", "args": [], "enabled": True},
        }
    }

    async def fake_get_tools(server_name):
        if server_name == "bad_srv":
            raise ConnectionRefusedError("server not running")
        return [_make_tool("alpha")]

    instance = MagicMock()
    instance.get_tools = AsyncMock(side_effect=fake_get_tools)

    with patch(_MOCK_TARGET, return_value=instance):
        with caplog.at_level(logging.WARNING, logger="ziro.tools.mcp_client"):
            result = asyncio.run(build_mcp_tools(mcp_config=mcp_config))

    assert "good_srv" in result
    assert len(result["good_srv"]) == 1
    assert result.get("bad_srv", []) == []
    assert "bad_srv" in caplog.text


def test_build_mcp_tools_all_servers_fail_returns_empty(caplog):
    import logging

    mcp_config = {
        "servers": {
            "srv1": {"transport": "stdio", "command": "npx", "args": [], "enabled": True},
            "srv2": {"transport": "stdio", "command": "npx", "args": [], "enabled": True},
        }
    }

    instance = MagicMock()
    instance.get_tools = AsyncMock(side_effect=Exception("down"))

    with patch(_MOCK_TARGET, return_value=instance):
        with caplog.at_level(logging.WARNING, logger="ziro.tools.mcp_client"):
            result = asyncio.run(build_mcp_tools(mcp_config=mcp_config))

    for tools in result.values():
        assert tools == []


# ---------------------------------------------------------------------------
# stdio errlog binding — Textual's _PrintCapture has fileno() == -1, which kills
# the stdio server spawn with EBADF; _build_connection must bind a real-fd errlog.
# ---------------------------------------------------------------------------

def test_stdio_connection_binds_real_fd_errlog(monkeypatch):
    import functools as ft

    import ziro.tools.mcp_client as mc
    from langchain_mcp_adapters import sessions as adapter_sessions

    monkeypatch.setattr(mc, "_STDIO_ERRLOG_BOUND", False)
    asyncio.run(_build_connection({"transport": "stdio", "command": "npx", "args": []}))
    bound = adapter_sessions.stdio_client
    assert isinstance(bound, ft.partial)
    assert bound.keywords["errlog"].fileno() >= 0  # a real fd, not Textual's -1


def test_stdio_errlog_binding_idempotent():
    from langchain_mcp_adapters import sessions as adapter_sessions

    asyncio.run(_build_connection({"transport": "stdio", "command": "npx", "args": []}))
    first = adapter_sessions.stdio_client
    asyncio.run(_build_connection({"transport": "stdio", "command": "npx", "args": []}))
    assert adapter_sessions.stdio_client is first  # bound once, not re-wrapped


def test_build_mcp_tools_invalid_config_skips_server(caplog):
    """A server with missing 'command' for stdio is skipped without crashing."""
    import logging

    mcp_config = {
        "servers": {
            "broken": {"transport": "stdio", "args": [], "enabled": True},  # missing 'command'
            "good": {"transport": "stdio", "command": "npx", "args": [], "enabled": True},
        }
    }

    with patch(_MOCK_TARGET) as MockClient:
        MockClient.return_value = _make_mock_client({"good": [_make_tool("beta")]})
        with caplog.at_level(logging.WARNING, logger="ziro.tools.mcp_client"):
            result = asyncio.run(build_mcp_tools(mcp_config=mcp_config))

    assert "broken" not in result
    assert "good" in result


def test_fetch_one_reraises_cancelled():
    """_fetch_one must NOT swallow CancelledError, so a wait_for() timeout around it
    actually fires (the fix for the never-ending 'connecting')."""
    import asyncio

    from ziro.tools.mcp_client import _fetch_one

    class _HangingClient:
        async def get_tools(self, server_name=None):
            await asyncio.Event().wait()  # hang forever
            return []

    async def go():
        with pytest.raises(asyncio.TimeoutError):
            await asyncio.wait_for(_fetch_one(_HangingClient(), "s"), timeout=0.05)

    asyncio.run(go())
