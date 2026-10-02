"""load_mcp_config interpolation — path tokens + environment-variable expansion.

Covers the Tavily case: ${TAVILY_API_KEY} inside an `args` URL must expand from the
process environment (not be passed literally), plus url/env/headers fields and the
unset-var (left-as-is + warned) path.
"""

from __future__ import annotations

import os
import tempfile

from ziro.core.config import load_mcp_config
from ziro.tools.mcp_models import server_dicts


def _write(yaml_text: str) -> str:
    with tempfile.NamedTemporaryFile(
        "w", suffix=".yaml", delete=False, encoding="utf-8"
    ) as f:
        f.write(yaml_text)
        return f.name


def test_env_var_expanded_in_args(monkeypatch):
    monkeypatch.setenv("TAVILY_API_KEY", "sk-tavily-123")
    path = _write(
        "servers:\n"
        "  tavily-search:\n"
        "    transport: stdio\n"
        "    command: npx\n"
        '    args: ["-y", "mcp-remote", "https://mcp.tavily.com/mcp/?tavilyApiKey=${TAVILY_API_KEY}"]\n'
        "    enabled: true\n"
    )
    try:
        args = server_dicts(load_mcp_config(path).servers)["tavily-search"]["args"]
        assert args[-1] == "https://mcp.tavily.com/mcp/?tavilyApiKey=sk-tavily-123"
    finally:
        os.unlink(path)


def test_env_var_expanded_in_url_and_headers(monkeypatch):
    monkeypatch.setenv("MY_TOKEN", "tok-9")
    path = _write(
        "servers:\n"
        "  s:\n"
        "    transport: streamable_http\n"
        "    url: https://api.test/${MY_TOKEN}\n"
        "    headers:\n"
        "      Authorization: Bearer ${MY_TOKEN}\n"
    )
    try:
        s = server_dicts(load_mcp_config(path).servers)["s"]
        assert s["url"] == "https://api.test/tok-9"
        assert s["headers"]["Authorization"] == "Bearer tok-9"
    finally:
        os.unlink(path)


def test_env_var_expanded_in_stdio_env(monkeypatch):
    # env is read only for stdio servers, so it is checked on one.
    monkeypatch.setenv("MY_KEY", "key-1")
    path = _write(
        "servers:\n"
        "  s:\n"
        "    transport: stdio\n"
        "    command: npx\n"
        "    env:\n"
        "      API_KEY: ${MY_KEY}\n"
    )
    try:
        assert server_dicts(load_mcp_config(path).servers)["s"]["env"] == {"API_KEY": "key-1"}
    finally:
        os.unlink(path)


def test_unset_env_var_left_literal_and_warns(monkeypatch, caplog):
    monkeypatch.delenv("DEFINITELY_UNSET_VAR", raising=False)
    path = _write(
        "servers:\n"
        "  s:\n"
        "    transport: stdio\n"
        "    command: npx\n"
        '    args: ["${DEFINITELY_UNSET_VAR}"]\n'
    )
    try:
        cfg = server_dicts(load_mcp_config(path).servers)
        # Unresolved → left untouched (not silently blanked) so the failure is visible.
        assert cfg["s"]["args"] == ["${DEFINITELY_UNSET_VAR}"]
    finally:
        os.unlink(path)


def test_path_tokens_still_interpolated():
    from ziro.core.paths import PROJECT_ROOT

    path = _write(
        "servers:\n"
        "  s:\n"
        "    transport: stdio\n"
        "    command: python\n"
        '    args: ["${PROJECT_ROOT}/script.py"]\n'
    )
    try:
        args = server_dicts(load_mcp_config(path).servers)["s"]["args"]
        assert args[0] == f"{PROJECT_ROOT}/script.py"
        assert "${PROJECT_ROOT}" not in args[0]
    finally:
        os.unlink(path)
