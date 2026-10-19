import asyncio
from pathlib import Path

import ziro.plugins.discovery as disc
from ziro.plugins.models import Grant, Plugin, PluginComponent, PluginSource
from ziro.plugins.registry import PluginRegistry


def _plug(tmp_path: Path, servers: dict, pid: str = "claude-plugins-official/telegram") -> Plugin:
    root = tmp_path / "plug"
    root.mkdir(exist_ok=True)
    comps = [PluginComponent(kind="mcp_server", name=n, path=".mcp.json", payload={"config": c}) for n, c in servers.items()]
    return Plugin(id=pid, name=pid.rsplit("/", 1)[-1], source=PluginSource(kind="local", locator=str(root)), components=comps)


def test_telegram_args_and_env_expanded(tmp_path):
    root = tmp_path / "plug"; root.mkdir()
    cfg = {"command": "bun", "args": ["run", "--cwd", "${CLAUDE_PLUGIN_ROOT}", "start"], "env": {"X": "${CLAUDE_PLUGIN_DATA}/c"}}
    s = disc._cc_mcp_to_server(cfg, name="telegram", plugin_root=root, plugin_id="mk/telegram")
    assert s["args"] == ["run", "--cwd", root.as_posix(), "start"]
    assert s["env"]["CLAUDE_PLUGIN_ROOT"] == root.as_posix() and s["env"]["X"].endswith("/plugins/data/mk-telegram/c")


def test_remote_headers_carried_and_ws_mapping(tmp_path):
    root = tmp_path
    http = disc._cc_mcp_to_server({"type": "http", "url": "https://h/${CLAUDE_PLUGIN_ROOT}", "headers": {"A": "b"}},
                                  name="h", plugin_root=root, plugin_id="m/p")
    assert http == {"transport": "streamable_http", "url": f"https://h/{root.as_posix()}", "headers": {"A": "b"}}
    assert disc._cc_mcp_to_server({"type": "sse", "url": "https://s"}, name="s", plugin_root=root, plugin_id="m/p")["transport"] == "sse"
    assert disc._cc_mcp_to_server({"type": "ws", "url": "ws://w"}, name="w", plugin_root=root, plugin_id="m/p") == {"transport": "websocket", "url": "ws://w"}
    assert disc._cc_mcp_to_server({"type": "ws", "url": "ws://w", "headers": {"A": "b"}}, name="w", plugin_root=root, plugin_id="m/p") is None


def test_ws_connection_dict_builds():
    from ziro.tools.mcp_client import _build_connection

    conn = asyncio.run(_build_connection({"transport": "websocket", "url": "ws://127.0.0.1:1/mcp"}))
    assert conn == {"transport": "websocket", "url": "ws://127.0.0.1:1/mcp"}


def test_helper_only_when_trusted(tmp_path, monkeypatch):
    from ziro.core import trust

    p = _plug(tmp_path, {"api": {"type": "http", "url": "https://h", "headers": {"S": "1"},
                                  "headersHelper": "${CLAUDE_PLUGIN_ROOT}/auth.sh"}}, pid="mk/api")
    reg = PluginRegistry(); reg.add(p)
    monkeypatch.setattr(disc, "_REGISTRY", reg)
    monkeypatch.delenv("ZIRO_STRICT_SECURITY", raising=False)
    untrusted = disc.enabled_plugin_mcp_servers(active_ids={"mk/api"})["api:api"]
    assert "headers_helper" not in untrusted and untrusted["headers"] == {"S": "1"}
    assert disc.plugin_runtime_notes(p) == ["headersHelper not run (plugin not trusted)"]
    trust.record_plugin_trust("mk/api", Path(p.source.locator))
    trusted = disc.enabled_plugin_mcp_servers(active_ids={"mk/api"})["api:api"]
    root = Path(p.source.locator)
    assert trusted["headers_helper"] == f"{root.as_posix()}/auth.sh" and trusted["headers_helper_cwd"] == str(root)
    assert trusted["headers_helper_server"] == "api" and disc.plugin_runtime_notes(p) == []
    assert "headers_helper" not in disc.enabled_plugin_mcp_servers(headless=True, active_ids={"mk/api"})["api:api"]
    monkeypatch.setenv("ZIRO_STRICT_SECURITY", "1")
    assert "headers_helper" not in disc.enabled_plugin_mcp_servers(active_ids={"mk/api"})["api:api"]


def test_untrusted_stdio_server_creates_no_data_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("ZIRO_HOME", str(tmp_path / "zh"))
    monkeypatch.delenv("ZIRO_STRICT_SECURITY", raising=False)
    p = _plug(tmp_path, {"srv": {"command": "bun", "args": ["run"]}}, pid="mk/srv")
    p.components[0].grants = [Grant(kind="process_spawn", detail="bun")]
    reg = PluginRegistry(); reg.add(p)
    monkeypatch.setattr(disc, "_REGISTRY", reg)
    assert disc.enabled_plugin_mcp_servers(active_ids={"mk/srv"}) == {}
    assert not (tmp_path / "zh" / "plugins" / "data").exists()


def test_long_name_and_failing_translation_never_block_the_merge(tmp_path, monkeypatch):
    monkeypatch.setenv("ZIRO_HOME", str(tmp_path / "home"))
    monkeypatch.delenv("ZIRO_STRICT_SECURITY", raising=False)
    cfg = {"type": "http", "url": "https://e/${CLAUDE_PLUGIN_DATA}/x"}
    p = _plug(tmp_path, {"s": cfg, "t": cfg}, pid="mk/" + "n" * 300)
    reg = PluginRegistry(); reg.add(p)
    monkeypatch.setattr(disc, "_REGISTRY", reg)
    assert len(disc.merge_plugin_mcp_servers({})["servers"]) == 2

    real = disc._cc_mcp_to_server

    def flaky(cfg, *, name, **kw):
        if name == "s":
            raise OSError("boom")
        return real(cfg, name=name, **kw)

    monkeypatch.setattr(disc, "_cc_mcp_to_server", flaky)
    assert list(disc.merge_plugin_mcp_servers({})["servers"]) == [f"{'n' * 300}:t"]
