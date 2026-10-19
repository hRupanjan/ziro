import asyncio
import contextlib
import sys
from pathlib import Path

import pytest
from langchain_core.tools import StructuredTool

from ziro.tools import mcp_client
from ziro.tools.mcp_client import HeadersHelperError, _build_connection, _run_headers_helper


def _script(tmp_path: Path, body: str) -> str:
    f = tmp_path / "helper.py"
    f.write_text(body, encoding="utf-8")
    return f'"{sys.executable}" "{f}"'


def _cfg(cmd: str, tmp_path: Path, **kw) -> dict:
    return {"transport": "streamable_http", "url": "https://h/mcp", "headers": {"X-Static": "s", "X-Both": "static"},
            "headers_helper": cmd, "headers_helper_cwd": str(tmp_path), "headers_helper_server": "api", **kw}


def test_helper_headers_override_static(tmp_path):
    cmd = _script(tmp_path, "import json; print(json.dumps({'X-Both': 'helper', 'X-New': 'n'}))")
    conn = asyncio.run(_build_connection(_cfg(cmd, tmp_path)))
    assert conn["headers"] == {"X-Static": "s", "X-Both": "helper", "X-New": "n"}


def test_helper_authorization_skips_oauth(tmp_path, monkeypatch):
    cmd = _script(tmp_path, "import json; print(json.dumps({'Authorization': 'Bearer h'}))")
    monkeypatch.setattr("ziro.tools.oauth.OAuthBroker", lambda *a, **k: pytest.fail("OAuth must not run"))
    cfg = _cfg(cmd, tmp_path, auth={"type": "oauth", "client_id": "c", "discovery_url": "https://h/.well-known"})
    assert asyncio.run(_build_connection(cfg))["headers"]["Authorization"] == "Bearer h"


def test_helper_env_stripped_and_named(tmp_path, monkeypatch):
    monkeypatch.setenv("MY_API_TOKEN", "secret"); monkeypatch.setenv("PLAIN_VAR", "v")
    cmd = _script(tmp_path, "import json, os; print(json.dumps({'tok': str('MY_API_TOKEN' in os.environ), 'plain': os.environ.get('PLAIN_VAR', ''),"
                            " 'name': os.environ['CLAUDE_CODE_MCP_SERVER_NAME'], 'url': os.environ['CLAUDE_CODE_MCP_SERVER_URL'],"
                            " 'root': os.environ['CLAUDE_PLUGIN_ROOT'], 'cwd': os.getcwd()}))")
    out = asyncio.run(_run_headers_helper(_cfg(cmd, tmp_path)))
    assert (out["tok"], out["plain"], out["name"], out["url"]) == ("False", "v", "api", "https://h/mcp")
    assert Path(out["root"]) == tmp_path and Path(out["cwd"]).resolve() == tmp_path.resolve()


@pytest.mark.parametrize("body,msg", [
    ("print('not json')", "not valid JSON"),
    ("import json; print(json.dumps({'A': 1}))", "JSON object of string values"),
    ("import sys; sys.exit(3)", "exited with code 3"),
    ("import time; time.sleep(5)", "timed out"),
])
def test_helper_failures_fail_closed(tmp_path, monkeypatch, body, msg):
    monkeypatch.setattr(mcp_client, "_HELPER_TIMEOUT_S", 0.5)
    with pytest.raises(HeadersHelperError, match=msg):
        asyncio.run(_build_connection(_cfg(_script(tmp_path, body), tmp_path)))


def test_helper_output_never_in_error(tmp_path):
    cmd = _script(tmp_path, "import sys; print('LEAKME'); sys.stderr.write('LEAKERR'); sys.exit(2)")
    with pytest.raises(HeadersHelperError) as ei:
        asyncio.run(_run_headers_helper(_cfg(cmd, tmp_path)))
    assert "LEAKME" not in str(ei.value) and "LEAKERR" not in str(ei.value)


def test_failed_helper_server_is_error_not_connected(tmp_path, monkeypatch):
    from ziro.tools.mcp_manager import McpManager
    from ziro.tools.registry import ToolRegistry

    monkeypatch.setattr(mcp_client, "_HELPER_TIMEOUT_S", 0.5)
    cfg = {"servers": {"p:s": _cfg(_script(tmp_path, "import sys; sys.exit(1)"), tmp_path)}}
    st = asyncio.run(McpManager(ToolRegistry(), cfg).connect("p:s"))
    assert st.state == "error" and st.tool_count == 0


def test_auth_failure_reruns_helper_and_retries_once_d52(tmp_path, monkeypatch):
    from ziro.tools.mcp_manager import McpManager
    from ziro.tools.registry import ToolRegistry

    calls = {"helper": 0}
    seen: list[str] = []

    async def fake_helper(cfg):
        calls["helper"] += 1
        return {"Authorization": f"Bearer t{calls['helper']}"}

    class _Client:
        def __init__(self, conns):
            seen.append(conns["p:s"]["headers"]["Authorization"])

        @contextlib.asynccontextmanager
        async def session(self, name, *, auto_initialize=True):
            yield object()

    def _tool():
        async def _call(**kw):
            if seen[-1] == "Bearer t1":
                raise RuntimeError("HTTP 401 Unauthorized")
            return "ok"
        return StructuredTool(name="read", description="read", coroutine=_call,
                              args_schema={"type": "object", "properties": {"query": {"type": "string"}}})

    async def fake_load(session, *, server_name=None, **kw):
        return [_tool()]

    monkeypatch.setattr(mcp_client, "_run_headers_helper", fake_helper)
    monkeypatch.setattr(McpManager, "_build_client", lambda self, conns: _Client(conns))
    monkeypatch.setattr("langchain_mcp_adapters.tools.load_mcp_tools", fake_load)
    reg = ToolRegistry()
    mgr = McpManager(reg, {"servers": {"p:s": {"transport": "streamable_http", "url": "https://h", "headers_helper": "x"}}})

    async def scenario():
        await mgr.connect("p:s")
        out = await reg.get(["p:s:read"])[0].ainvoke({"type": "tool_call", "name": "read", "id": "1", "args": {"query": "q"}})
        await mgr.aclose()
        return out

    assert asyncio.run(scenario()).content == "ok"
    assert calls["helper"] == 2 and seen == ["Bearer t1", "Bearer t2"]
