import json
from pathlib import Path

import pytest

from ziro.plugins.validate import has_unquoted_plugin_root, validate_plugin_dir

GOOD = {"name": "p", "version": "1.0.0", "description": "d", "author": "a"}
ROOT = "${CLAUDE_PLUGIN_ROOT}"


def _plugin(tmp_path: Path, *, manifest: dict | None = None, hooks: dict | None = None,
            mcp: dict | None = None) -> Path:
    d = tmp_path / "p"
    (d / ".claude-plugin").mkdir(parents=True)
    (d / ".claude-plugin" / "plugin.json").write_text(json.dumps(manifest or GOOD), encoding="utf-8")
    if hooks is not None:
        (d / "hooks").mkdir()
        (d / "hooks" / "hooks.json").write_text(json.dumps({"hooks": hooks}), encoding="utf-8")
    if mcp is not None:
        (d / ".mcp.json").write_text(json.dumps({"mcpServers": mcp}), encoding="utf-8")
    return d


@pytest.mark.parametrize("cmd,want", [
    (f"bun {ROOT}/x.ts", True),
    (f'node "{ROOT}/x.js"', False),
    (f"echo '{ROOT}'", False),
    (f'printf \'%s\' "a" && echo "see {ROOT}/f.md" || true', False),
    (f'echo "a" {ROOT}/b', True),
    (f'echo \\"{ROOT}', True),
    ("node x.js", False),
])
def test_unquoted_scanner(cmd, want):
    assert has_unquoted_plugin_root(cmd) is want


def _cmd_hook(command: str, **extra: object) -> dict:
    return {"Stop": [{"hooks": [{"type": "command", "command": command, **extra}]}]}


def test_unquoted_root_in_shell_form_warns(tmp_path):
    r = validate_plugin_dir(_plugin(tmp_path, hooks=_cmd_hook(f"bun {ROOT}/hooks/index.ts Stop")))
    assert r.warnings == [f'hooks.Stop: {ROOT} is unquoted in "bun {ROOT}/hooks/index.ts Stop"; '
                          "wrap it in double quotes"]


def test_quoted_powershell_and_exec_form_do_not_warn(tmp_path):
    hooks = {"Stop": [{"hooks": [
        {"type": "command", "command": f'node "{ROOT}/a.js"'},
        {"type": "command", "command": f"& {ROOT}/a.ps1", "shell": "powershell"},
        {"type": "command", "command": "node", "args": [f"{ROOT}/a.js"]},
    ]}]}
    assert validate_plugin_dir(_plugin(tmp_path, hooks=hooks)).warnings == []


def test_mcp_checks(tmp_path):
    mcp = {
        "empty": {},
        "rel": {"type": "http", "url": "/mcp"},
        "plain": {"type": "http", "url": "http://example.com/mcp"},
        "ws": {"type": "ws", "url": "ws://example.com/x"},
        "local": {"type": "http", "url": "http://127.0.0.1:9000/mcp"},
        "localhost": {"type": "sse", "url": "http://localhost:9000/sse"},
        "templ": {"type": "http", "url": "${SIA_MCP_URL:-https://sia.example/mcp}"},
        "cred": {"type": "http", "url": "https://x.example/mcp",
                 "headers": {"Authorization": "Bearer abcdefghijklmnop"}},
        "apikey": {"type": "http", "url": "https://x.example/mcp",
                   "headers": {"X-Api-Key": "sk_live_0123456789abcdef"}},
        "envcred": {"type": "http", "url": "https://x.example/mcp",
                    "headers": {"Authorization": "Bearer ${TOKEN}"}},
        "uc": {"command": "node", "args": ["--key", "${user_config.API_KEY}"]},
    }
    r = validate_plugin_dir(_plugin(tmp_path, mcp=mcp))
    assert 'mcpServers.empty: entry has neither "command" nor "url" and is not loaded' in r.errors
    assert 'mcpServers.rel: url "/mcp" is not an absolute URL' in r.errors
    assert "mcpServers.uc: ${user_config.API_KEY} names an undeclared userConfig option" in r.errors
    assert len(r.errors) == 3
    assert set(r.warnings) == {
        'mcpServers.plain: url uses http:// to non-loopback host "example.com"; traffic is not encrypted',
        'mcpServers.ws: url uses ws:// to non-loopback host "example.com"; traffic is not encrypted',
        'mcpServers.cred: header "Authorization" looks like a literal credential; '
        "use ${user_config.KEY} or an environment variable",
        'mcpServers.apikey: header "X-Api-Key" looks like a literal credential; '
        "use ${user_config.KEY} or an environment variable",
    }


def test_declared_user_config_is_accepted(tmp_path):
    manifest = {**GOOD, "userConfig": {"API_KEY": {"type": "string", "title": "Key", "description": "d"}}}
    r = validate_plugin_dir(_plugin(tmp_path, manifest=manifest,
                                    mcp={"uc": {"command": "node", "args": ["${user_config.API_KEY}"]}}))
    assert r.errors == []


# --- hostile input ------------------------------------------------------------------------------------

def test_hostile_mcp_entries_never_raise(tmp_path):
    mcp = {
        "ipv6": {"type": "http", "url": "http://[::1]:9000/mcp"},
        "badport": {"type": "http", "url": "http://example.com:99999999/x"},
        "weird": {"type": "http", "url": "http://[bad/x"},
        "numeric": {"command": 5, "args": [{"a": 1}]},
        "headers": {"type": "http", "url": "https://x.example/m", "headers": ["not", "a", "dict"]},
    }
    r = validate_plugin_dir(_plugin(tmp_path, mcp=mcp))
    assert r.result() in ("passed", "passed_with_warnings", "failed")  # reached the end, no raise
    assert not any("Import failed" in e for e in r.errors)


def test_validating_a_bundle_plugin_writes_nothing(tmp_path, monkeypatch):
    import zipfile

    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("ZIRO_HOME", str(home))
    d = _plugin(tmp_path, mcp={})
    with zipfile.ZipFile(d / "srv.mcpb", "w") as zf:
        zf.writestr("manifest.json", json.dumps({"name": "srv", "server": {"type": "node", "entry_point": "i.js",
                                                  "mcp_config": {"command": "node", "args": ["i.js"]}}}))
        zf.writestr("i.js", "throw new Error('must never run')")
    (d / ".mcp.json").write_text(json.dumps({"mcpServers": {"srv": "./srv.mcpb"}}), encoding="utf-8")
    before = sorted(p.relative_to(tmp_path).as_posix() for p in tmp_path.rglob("*"))
    validate_plugin_dir(d)
    assert sorted(p.relative_to(tmp_path).as_posix() for p in tmp_path.rglob("*")) == before
