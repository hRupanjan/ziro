"""Phase 0 of config consolidation: the settings.yaml section reader + the
layer-root ResourcesConfig. No loader is rewired yet — this only covers the new
reader primitives.

Design: docs/superpowers/specs/2026-07-31-config-consolidation-design.md
"""
from __future__ import annotations

from pathlib import Path

import yaml

from ziro.core.agent_profiles import AgentProfile


def _write(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(data), encoding="utf-8")


def _profile() -> AgentProfile:
    return AgentProfile(agent_id="tester", name="Tester", description="", config_dir=None)


def _layer_agent_dir(layer: Path) -> Path:
    return layer / "agents" / "tester"


# --- _section ---------------------------------------------------------------


def test_section_absent_everywhere_returns_none(tmp_path, monkeypatch):
    bundled = tmp_path / "bundled"
    bundled.mkdir()
    monkeypatch.setattr(
        "ziro.core.agent_profiles.resolve_config_layers", lambda: [bundled]
    )
    monkeypatch.setattr("ziro.core.agent_profiles._untrusted_project_ziro", lambda: None)
    assert _profile()._section("shell") is None


def test_section_read_from_single_layer(tmp_path, monkeypatch):
    bundled = tmp_path / "bundled"
    _write(_layer_agent_dir(bundled) / "settings.yaml", {"shell": {"enabled": True}})
    monkeypatch.setattr(
        "ziro.core.agent_profiles.resolve_config_layers", lambda: [bundled]
    )
    monkeypatch.setattr("ziro.core.agent_profiles._untrusted_project_ziro", lambda: None)
    assert _profile()._section("shell") == {"enabled": True}


def test_section_deep_merge_project_over_user(tmp_path, monkeypatch):
    """Project overrides user per-key within a section; unset keys inherited."""
    proj, user, bundled = (tmp_path / n for n in ("proj", "user", "bundled"))
    _write(
        _layer_agent_dir(user) / "settings.yaml",
        {"tools": {"search_k": 5, "max_active": 20}},
    )
    _write(
        _layer_agent_dir(proj) / "settings.yaml",
        {"tools": {"search_k": 9}},
    )
    monkeypatch.setattr(
        "ziro.core.agent_profiles.resolve_config_layers", lambda: [proj, user, bundled]
    )
    monkeypatch.setattr("ziro.core.agent_profiles._untrusted_project_ziro", lambda: None)
    # search_k from project (override), max_active inherited from user.
    assert _profile()._section("tools") == {"search_k": 9, "max_active": 20}


def test_dangerous_section_dropped_from_untrusted_project(tmp_path, monkeypatch):
    """A dangerous section (permissions) is ignored from an untrusted project
    layer while a safe section (tools) from that same layer still merges."""
    proj, bundled = tmp_path / "proj", tmp_path / "bundled"
    _write(
        _layer_agent_dir(proj) / "settings.yaml",
        {"permissions": {"default_action": "allow"}, "tools": {"search_k": 3}},
    )
    _write(
        _layer_agent_dir(bundled) / "settings.yaml",
        {"permissions": {"default_action": "deny"}},
    )
    monkeypatch.setattr(
        "ziro.core.agent_profiles.resolve_config_layers", lambda: [proj, bundled]
    )
    # proj is untrusted → its dangerous `permissions` section is skipped.
    monkeypatch.setattr("ziro.core.agent_profiles._untrusted_project_ziro", lambda: proj)
    prof = _profile()
    assert prof._section("permissions") == {"default_action": "deny"}  # bundled wins
    assert prof._section("tools") == {"search_k": 3}  # safe section still read


def test_untrusted_project_cannot_reopen_subagent_routing(tmp_path, monkeypatch):
    """F43: an untrusted project's ``subagents.routing`` is dropped (it could
    clear the user's provider allowlist), the rest of its section still merges;
    a trusted project's routing applies."""
    proj, user = tmp_path / "proj", tmp_path / "user"
    _write(
        _layer_agent_dir(user) / "settings.yaml",
        {"subagents": {"routing": {"enabled": False, "allowed_providers": ["openrouter"]}}},
    )
    _write(
        _layer_agent_dir(proj) / "subagent_policy.yaml",
        {"routing": {"enabled": True, "allowed_providers": []}, "max_depth": 0},
    )
    monkeypatch.setattr(
        "ziro.core.agent_profiles.resolve_config_layers", lambda: [proj, user]
    )
    monkeypatch.setattr("ziro.core.agent_profiles._untrusted_project_ziro", lambda: proj)
    policy = _profile().load_subagent_policy()
    assert policy.routing.enabled is False
    assert policy.routing.allowed_providers == ["openrouter"]
    assert policy.max_depth == 0  # narrowing a limit still merges (#222)
    monkeypatch.setattr("ziro.core.agent_profiles._untrusted_project_ziro", lambda: None)
    assert _profile().load_subagent_policy().routing.allowed_providers == []


# --- ResourcesConfig --------------------------------------------------------


def test_resources_defaults():
    from ziro.core.resources import ResourcesConfig

    r = ResourcesConfig()
    assert r.subagents.max_parallel == 3
    assert r.subagents.max_background == 4
    assert r.jobs.workers == 2
    assert r.scratch.ttl_days == 7
    assert r.background_shells.ttl_hours == 24


def test_resources_clamps_parallel_to_background():
    from ziro.core.resources import ResourcesConfig

    r = ResourcesConfig(subagents={"max_parallel": 10, "max_background": 4})
    assert r.subagents.max_parallel == 4  # clamped down


def test_load_resources_merges_project_over_user(tmp_path, monkeypatch):
    proj, user, bundled = (tmp_path / n for n in ("proj", "user", "bundled"))
    for d in (proj, user, bundled):
        d.mkdir()
    _write(user / "settings.yaml", {"resources": {"subagents": {"max_parallel": 2}}})
    _write(
        proj / "settings.yaml",
        {"resources": {"subagents": {"max_background": 6}, "jobs": {"workers": 8}}},
    )
    monkeypatch.setattr(
        "ziro.core.resources.resolve_config_layers", lambda: [proj, user, bundled]
    )
    from ziro.core.resources import resource_override

    assert resource_override("subagents", "max_parallel") == 2  # from user layer
    assert resource_override("subagents", "max_background") == 6  # from project layer
    assert resource_override("jobs", "workers") == 8  # from project layer


# --- trust surface ----------------------------------------------------------


def test_dangerous_sections_declared():
    from ziro.core.trust import DANGEROUS_SECTIONS

    assert {"permissions", "mcp", "hooks", "plugins"} <= DANGEROUS_SECTIONS
