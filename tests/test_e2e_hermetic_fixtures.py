"""The hermetic e2e plugin fixtures stay valid under `ziro plugin validate --strict`, and their pieces work."""
from __future__ import annotations

import json
import subprocess
import sys

import pytest

from tests.e2e.hermetic import plugin_fixtures as fx


@pytest.mark.parametrize("kind", sorted(fx.KINDS))
def test_each_fixture_plugin_validates_strictly(tmp_path, kind):
    from ziro.plugins.validate import overall, validate_path

    d = fx.KINDS[kind](tmp_path)
    reports = validate_path(d)
    assert overall(reports, strict=True) == "passed", [(r.errors, r.warnings) for r in reports]


def test_marketplace_fixture_validates_strictly(tmp_path):
    from ziro.plugins.validate import overall, validate_path

    m = fx.marketplace(tmp_path, "mk", [fx.skills_plugin(tmp_path / "src"), fx.hooks_plugin(tmp_path / "src")])
    reports = validate_path(m)
    assert overall(reports, strict=True) == "passed", [(r.errors, r.warnings) for r in reports]


def test_mcp_server_answers_the_protocol(tmp_path):
    d = fx.mcp_stdio_plugin(tmp_path)
    reqs = [{"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2024-11-05"}},
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
            {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "echo", "arguments": {"text": "hi"}}}]
    out = subprocess.run([sys.executable, str(d / "server.py")], input="\n".join(map(json.dumps, reqs)) + "\n",
                         capture_output=True, text=True, timeout=30, check=True).stdout.splitlines()
    replies = [json.loads(line) for line in out]
    assert [r["id"] for r in replies] == [1, 2, 3]
    assert replies[1]["result"]["tools"][0]["name"] == "echo"
    assert replies[2]["result"]["content"][0]["text"] == "echo: hi"
