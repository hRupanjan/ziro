"""mcp loaders: the effective server dicts match the old dict reader."""
from __future__ import annotations

import logging
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from ziro.core import agent_profiles as ap


def _servers(cfg: object) -> dict:
    """Runtime server dicts from either the old dict or the new model."""
    if isinstance(cfg, dict):
        return cfg.get("servers", {})
    from ziro.tools.mcp_models import server_dicts

    return server_dicts(cfg.servers)  # type: ignore[attr-defined]


def _norm(servers: dict) -> dict:
    # The new loader always writes the transport; the runtime defaults it anyway.
    return {n: {"transport": "stdio", **s} for n, s in servers.items()}


@pytest.mark.parametrize("agent_id", sorted(p.parent.name for p in ap.AGENTS_DIR.glob("*/settings.yaml")))
def test_bundled_mcp_characterization(agent_id: str) -> None:
    from ziro.core.config import load_mcp_config

    profile = ap._load_profile_dir(ap.AGENTS_DIR / agent_id)
    raw = profile._section("mcp")
    expected: object = load_mcp_config(data=raw) if raw is not None else {"servers": {}}
    assert _norm(_servers(profile.load_mcp_config())) == _norm(_servers(expected))


ODD = [
    {"servers": {"s": {"command": "npx", "args": ["-y", "pkg"], "env": {"K": "v"}}}},
    {"servers": {"h": {"transport": "streamable_http", "url": "https://x", "headers": {"A": "b"}, "timeout_s": 15}}},
    {"servers": {"o": {"transport": "sse", "url": "u", "auth": {"type": "oauth", "client_id": "c", "scopes": ["r"]}}}},
    {"servers": {"w": {"transport": "websocket", "url": "ws://x", "enabled": False, "allowlist": ["t"]}}},
    {"enable": ["gh*"], "deny": ["gh-old"], "servers": {}},
]


@pytest.mark.parametrize("raw", ODD)
def test_odd_but_valid_mcp(tmp_path: Path, raw: dict) -> None:
    from ziro.core.config import load_mcp_config

    f = tmp_path / "mcp_servers.yaml"
    f.write_text(yaml.safe_dump(raw), encoding="utf-8")
    assert _norm(_servers(load_mcp_config(f))) == _norm(raw.get("servers", {}))


from ziro.tools.mcp_models import McpSelector  # noqa: E402


def test_returns_model(tmp_path: Path) -> None:
    from ziro.core.config import load_mcp_config

    assert load_mcp_config(tmp_path / "missing.yaml") == McpSelector()


def test_unknown_server_key_dropped(tmp_path: Path) -> None:
    from ziro.core.config import load_mcp_config
    from ziro.tools.mcp_models import server_dicts

    f = tmp_path / "mcp_servers.yaml"
    f.write_text("servers:\n  s: {command: c, unknown: 1}\n", encoding="utf-8")
    assert server_dicts(load_mcp_config(f).servers) == {"s": {"transport": "stdio", "command": "c"}}


def test_interpolation_before_validation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from ziro.core.config import load_mcp_config

    monkeypatch.setenv("GH_TOKEN", "secret")
    f = tmp_path / "mcp_servers.yaml"
    f.write_text(
        "servers:\n  g:\n    transport: streamable_http\n    url: https://x\n"
        "    headers: {Authorization: 'Bearer ${GH_TOKEN}'}\n",
        encoding="utf-8",
    )
    sel = load_mcp_config(f)
    assert sel.servers["g"].headers == {"Authorization": "Bearer secret"}  # type: ignore[union-attr]


def test_yaml_error_still_raises(tmp_path: Path) -> None:
    from ziro.core.config import load_mcp_config

    f = tmp_path / "mcp_servers.yaml"
    f.write_text("servers: [unclosed\n", encoding="utf-8")
    with pytest.raises(yaml.YAMLError):
        load_mcp_config(f)


def test_partial_server_overlay_keeps_lower_layer(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    low, high = tmp_path / "low" / "agents" / "a", tmp_path / "high" / "agents" / "a"
    low.mkdir(parents=True)
    high.mkdir(parents=True)
    (low / "settings.yaml").write_text(
        "mcp:\n  servers:\n    g:\n      transport: streamable_http\n      url: https://x\n"
        "      headers: {A: b}\n",
        encoding="utf-8",
    )
    (high / "settings.yaml").write_text("mcp:\n  servers:\n    g:\n      enabled: false\n", encoding="utf-8")
    monkeypatch.setattr(ap, "resolve_config_layers", lambda: [tmp_path / "high", tmp_path / "low"])
    from ziro.tools.mcp_models import server_dicts

    prof = ap.AgentProfile(agent_id="a", name="a", description="", config_dir=high)
    assert server_dicts(prof.load_mcp_config().servers)["g"] == {
        "transport": "streamable_http", "url": "https://x", "headers": {"A": "b"}, "enabled": False,
    }


def test_resolver_on_models(caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch) -> None:
    from ziro.tools import mcp_catalog

    monkeypatch.setattr(
        mcp_catalog, "load_mcp_catalog",
        lambda: {"gh": {"transport": "streamable_http", "url": "u"}, "gh-old": {"transport": "sse", "url": "o"}},
    )
    prof = SimpleNamespace(load_mcp_config=lambda: McpSelector(enable=["gh*"], deny=["gh-old"]))
    assert mcp_catalog.resolve_agent_mcp(prof) == {"servers": {"gh": {"transport": "streamable_http", "url": "u"}}}


def test_catalog_drops_bad_entry(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    from ziro.tools import mcp_catalog

    (tmp_path / "settings.yaml").write_text(
        "mcp:\n  servers:\n    ok: {command: c}\n    bad: {transport: grpc}\n", encoding="utf-8"
    )
    monkeypatch.setattr(mcp_catalog, "resolve_config_layers", lambda: [tmp_path])
    monkeypatch.setattr(mcp_catalog, "_untrusted_project_ziro", lambda: None)
    with caplog.at_level(logging.WARNING, logger="ziro.config"):
        cat = mcp_catalog.load_mcp_catalog()
    assert cat == {"ok": {"transport": "stdio", "command": "c"}}


def test_spec_profile_mcp() -> None:
    from ziro.profiles.spec_profile import SpecProfile
    from ziro.spec import AgentSpec
    from ziro.tools.mcp_models import server_dicts

    sel = SpecProfile(AgentSpec(mcp_servers={"srv": {"transport": "sse", "url": "u"}})).load_mcp_config()
    assert server_dicts(sel.servers) == {"srv": {"transport": "sse", "url": "u"}}
