"""ToolPolicy / MCP server models: coercions equal to the old dict reads."""
from __future__ import annotations

import logging

import pytest

from ziro.core.agent_models import ToolPolicy
from ziro.schemas.lenient import validate_lenient
from ziro.tools.mcp_models import McpCatalog, McpSelector, server_dicts, validate_mcp


def _messages(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [r.getMessage() for r in caplog.records if r.name == "ziro.config"]


def test_tool_policy_defaults() -> None:
    p = ToolPolicy()
    assert (p.core_tools, p.search_k, p.max_active, p.denylist) == ([], 5, 20, [])
    assert (p.soft_tool_round_budget, p.hard_tool_round_budget) == (None, None)


def test_tool_policy_coercions(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.WARNING, logger="ziro.config"):
        p = validate_lenient(
            ToolPolicy,
            {"search_k": "7", "denylist": None, "soft_tool_round_budget": "3", "x": 1},
            source="t",
        )
    assert (p.search_k, p.denylist, p.soft_tool_round_budget) == (7, [], 3)
    assert _messages(caplog) == []


def test_tool_policy_invalid_falls_back(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.WARNING, logger="ziro.config"):
        p = validate_lenient(ToolPolicy, {"core_tools": None, "max_active": "x"}, source="t")
    assert (p.core_tools, p.max_active) == ([], 20)
    assert len(_messages(caplog)) == 2


def test_restrictive_lists_accept_one_string() -> None:
    assert validate_lenient(ToolPolicy, {"denylist": "web_fetch"}, source="t").denylist == ["web_fetch"]
    sel = validate_mcp(
        McpSelector,
        {"deny": "gh*", "servers": {"s": {"command": "c", "allowlist": "search"}}},
        source="m",
    )
    assert sel.deny == ["gh*"]
    assert server_dicts(sel.servers)["s"]["allowlist"] == ["search"]


def test_missing_transport_is_stdio() -> None:
    sel = validate_mcp(McpSelector, {"servers": {"s": {"command": "npx", "args": ["x"]}}}, source="m")
    assert server_dicts(sel.servers) == {"s": {"transport": "stdio", "command": "npx", "args": ["x"]}}


def test_dump_keeps_only_what_was_written() -> None:
    raw = {"servers": {"g": {"transport": "streamable_http", "url": "u", "headers": {"A": "b"}}}}
    sel = validate_mcp(McpSelector, raw, source="m")
    assert server_dicts(sel.servers) == raw["servers"]


def test_partial_entry_stays_partial() -> None:
    # A layer overlay that only flips `enabled` must not gain defaults.
    sel = validate_mcp(McpSelector, {"servers": {"g": {"enabled": False}}}, source="m")
    assert server_dicts(sel.servers) == {"g": {"transport": "stdio", "enabled": False}}


@pytest.mark.parametrize(("value", "expected"), [(False, False), (0, True), ("false", True), (None, True)])
def test_enabled_matches_is_not_false(value: object, expected: bool) -> None:
    sel = validate_mcp(McpSelector, {"servers": {"s": {"command": "c", "enabled": value}}}, source="m")
    assert server_dicts(sel.servers)["s"]["enabled"] is expected


def test_env_tokens_pass_through() -> None:
    sel = validate_mcp(
        McpSelector,
        {"servers": {"s": {"command": "c", "timeout_s": "${T}", "enabled": "${ON}"}}},
        source="m",
    )
    d = server_dicts(sel.servers)["s"]
    assert (d["timeout_s"], d["enabled"]) == ("${T}", True)


def test_timeout_number_kept() -> None:
    sel = validate_mcp(McpSelector, {"servers": {"s": {"command": "c", "timeout_s": 30}}}, source="m")
    assert server_dicts(sel.servers)["s"]["timeout_s"] == 30


def test_bad_value_inside_entry_drops_only_that_value(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.WARNING, logger="ziro.config"):
        sel = validate_mcp(
            McpSelector,
            {"servers": {"s": {"transport": "sse", "url": "u", "headers": {"A": 1, "B": "ok"}}}},
            source="settings.yaml[mcp]",
        )
    assert server_dicts(sel.servers)["s"] == {"transport": "sse", "url": "u", "headers": {"B": "ok"}}
    assert len(_messages(caplog)) == 1


@pytest.mark.parametrize("entry", [["not", "a", "map"], {"transport": "grpc", "url": "u"}])
def test_bad_entry_removed(entry: object, caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.WARNING, logger="ziro.config"):
        sel = validate_mcp(
            McpSelector, {"servers": {"bad": entry, "ok": {"command": "c"}}}, source="m"
        )
    assert set(sel.servers) == {"ok"}
    assert len(_messages(caplog)) == 1


@pytest.mark.parametrize(
    "entry",
    [
        {"transport": "sse", "url": "u", "auth": {"type": "oauth"}},  # no client_id
        {"transport": "sse", "url": "u", "auth": "token"},
        {"command": "c", "auth": {"type": "oauth", "client_id": "x"}},  # stdio has no auth
    ],
)
def test_invalid_auth_removes_server(entry: dict, caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.WARNING, logger="ziro.config"):
        sel = validate_mcp(McpSelector, {"servers": {"s": entry}}, source="m")
    assert sel.servers == {}
    assert any("auth" in m for m in _messages(caplog))


def test_valid_auth_kept() -> None:
    entry = {"transport": "streamable_http", "url": "u", "auth": {"type": "oauth", "client_id": "x"}}
    sel = validate_mcp(McpSelector, {"servers": {"s": entry}}, source="m")
    assert server_dicts(sel.servers)["s"]["auth"] == {"type": "oauth", "client_id": "x"}


def test_selector_and_catalog_defaults() -> None:
    assert McpSelector() == validate_mcp(McpSelector, None, source="m")
    assert (McpSelector().enable, McpSelector().deny) == (None, [])
    assert McpCatalog().servers == {}
    assert validate_mcp(McpSelector, ["x"], source="m") == McpSelector()


@pytest.mark.parametrize(
    ("value", "expected"),
    [([1], ["1"]), ([None], ["None"]), ({"search": True}, ["search"]), (5, ["5"])],
)
def test_bad_restrictive_list_fails_closed(value: object, expected: list[str]) -> None:
    # Dropping it would mean "no allowlist" (every tool) or "nothing denied".
    sel = validate_mcp(
        McpSelector, {"deny": value, "servers": {"s": {"command": "c", "allowlist": value}}}, source="m"
    )
    assert sel.deny == expected
    assert server_dicts(sel.servers)["s"]["allowlist"] == expected
    assert validate_lenient(ToolPolicy, {"denylist": value}, source="t").denylist == expected


def test_enable_one_string_matches_old_reading() -> None:
    assert validate_mcp(McpSelector, {"enable": "*"}, source="m").enable == ["*"]


def test_args_scalars_become_strings() -> None:
    sel = validate_mcp(
        McpSelector, {"servers": {"s": {"command": "c", "args": ["--port", 8080, "--v"]}}}, source="m"
    )
    assert server_dicts(sel.servers)["s"]["args"] == ["--port", "8080", "--v"]
    one = validate_mcp(McpSelector, {"servers": {"s": {"command": "c", "args": "--flag"}}}, source="m")
    assert server_dicts(one.servers)["s"]["args"] == ["--flag"]


def test_unusable_args_remove_server(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.WARNING, logger="ziro.config"):
        sel = validate_mcp(McpSelector, {"servers": {"s": {"command": "c", "args": {"a": 1}}}}, source="m")
    assert sel.servers == {}
    assert any("args" in m for m in _messages(caplog))


def test_auth_without_type_is_oauth() -> None:
    sel = validate_mcp(
        McpSelector,
        {"servers": {"s": {"transport": "sse", "url": "u", "auth": {"client_id": "c"}}}},
        source="m",
    )
    assert server_dicts(sel.servers)["s"]["auth"] == {"type": "oauth", "client_id": "c"}
