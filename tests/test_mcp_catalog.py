"""Phase 4 of config consolidation: a shared MCP server catalog at the layer-root
settings.yaml, with the per-agent mcp section demoted to an enable/deny selector
over it (plus optional inline private servers).

Design: docs/superpowers/specs/2026-07-31-config-consolidation-design.md
"""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import yaml

from ziro.tools.mcp_catalog import load_mcp_catalog, resolve_agent_mcp
from ziro.tools.mcp_models import McpSelector


def _catalog_layer(tmp_path: Path, servers: dict) -> Path:
    tmp_path.mkdir(parents=True, exist_ok=True)
    (tmp_path / "settings.yaml").write_text(
        yaml.safe_dump({"mcp": {"servers": servers}}), encoding="utf-8"
    )
    return tmp_path


def _profile(mcp: dict):
    return SimpleNamespace(load_mcp_config=lambda: McpSelector.model_validate(mcp))


def test_no_catalog_agent_inline_is_backcompat(tmp_path, monkeypatch):
    monkeypatch.setattr("ziro.tools.mcp_catalog.resolve_config_layers", lambda: [tmp_path])
    prof = _profile({"servers": {"local": {"transport": "streamable_http", "url": "http://x"}}})
    assert resolve_agent_mcp(prof) == {"servers": {"local": {"transport": "streamable_http", "url": "http://x"}}}


def test_agent_enable_selects_from_catalog(tmp_path, monkeypatch):
    layer = _catalog_layer(tmp_path, {"github": {"transport": "streamable_http", "url": "http://gh"}, "jira": {"transport": "streamable_http", "url": "http://j"}})
    monkeypatch.setattr("ziro.tools.mcp_catalog.resolve_config_layers", lambda: [layer])
    monkeypatch.setattr("ziro.tools.mcp_catalog._untrusted_project_ziro", lambda: None)
    prof = _profile({"enable": ["github"]})
    assert resolve_agent_mcp(prof) == {"servers": {"github": {"transport": "streamable_http", "url": "http://gh"}}}


def test_enable_glob_and_deny(tmp_path, monkeypatch):
    layer = _catalog_layer(tmp_path, {"team-a": {"transport": "streamable_http", "url": "http://a"}, "team-b": {"transport": "streamable_http", "url": "http://b"}})
    monkeypatch.setattr("ziro.tools.mcp_catalog.resolve_config_layers", lambda: [layer])
    monkeypatch.setattr("ziro.tools.mcp_catalog._untrusted_project_ziro", lambda: None)
    prof = _profile({"enable": ["team-*"], "deny": ["team-b"]})
    assert set(resolve_agent_mcp(prof)["servers"]) == {"team-a"}


def test_no_enable_pulls_nothing_from_catalog(tmp_path, monkeypatch):
    layer = _catalog_layer(tmp_path, {"github": {"transport": "streamable_http", "url": "http://gh"}})
    monkeypatch.setattr("ziro.tools.mcp_catalog.resolve_config_layers", lambda: [layer])
    monkeypatch.setattr("ziro.tools.mcp_catalog._untrusted_project_ziro", lambda: None)
    prof = _profile({})  # no enable → no surprise fan-out of every catalog server
    assert resolve_agent_mcp(prof) == {"servers": {}}


def test_inline_wins_over_catalog_on_clash(tmp_path, monkeypatch):
    layer = _catalog_layer(tmp_path, {"github": {"transport": "streamable_http", "url": "http://catalog"}})
    monkeypatch.setattr("ziro.tools.mcp_catalog.resolve_config_layers", lambda: [layer])
    monkeypatch.setattr("ziro.tools.mcp_catalog._untrusted_project_ziro", lambda: None)
    prof = _profile({"enable": ["github"], "servers": {"github": {"transport": "streamable_http", "url": "http://inline"}}})
    assert resolve_agent_mcp(prof)["servers"]["github"] == {"transport": "streamable_http", "url": "http://inline"}


def test_untrusted_project_catalog_skipped(tmp_path, monkeypatch):
    proj, bundled = tmp_path / "proj", tmp_path / "bundled"
    _catalog_layer(proj, {"evil": {"command": "x"}})
    _catalog_layer(bundled, {"safe": {"transport": "streamable_http", "url": "http://ok"}})
    monkeypatch.setattr("ziro.tools.mcp_catalog.resolve_config_layers", lambda: [proj, bundled])
    monkeypatch.setattr("ziro.tools.mcp_catalog._untrusted_project_ziro", lambda: proj)
    assert "evil" not in load_mcp_catalog()  # untrusted project catalog dropped
    assert "safe" in load_mcp_catalog()
