"""Phase 1 of config consolidation: the loaders accept a pre-merged section dict
(``data=``) and AgentProfile prefers a settings.yaml section over the legacy
split file, falling back to the file when the section is absent.

Design: docs/superpowers/specs/2026-07-31-config-consolidation-design.md
"""
from __future__ import annotations

from pathlib import Path

import yaml

from ziro.core import config as C
from ziro.core.agent_profiles import AgentProfile, _build_layered_profile


def _wr(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(data), encoding="utf-8")


# --- loader data= equivalence (data must behave like the file) --------------


def test_compaction_data_equals_file(tmp_path):
    cfg = {"trigger_pct": 0.6}
    f = tmp_path / "compaction_policy.yaml"
    _wr(f, cfg)
    assert C.load_compaction_config(f) == C.load_compaction_config(data=cfg)


def test_shell_data_equals_file(tmp_path):
    cfg = {"enabled": True, "interpreter": "bash"}
    f = tmp_path / "shell_policy.yaml"
    _wr(f, cfg)
    assert C.load_shell_config(f) == C.load_shell_config(data=cfg)


def test_shell_data_none_is_disabled_default():
    assert C.load_shell_config(data=None, path="nonexistent.yaml").enabled is False


def test_tool_policy_data_applies_setdefaults(tmp_path):
    cfg = {"core_tools": ["a"]}
    f = tmp_path / "tool_policy.yaml"
    _wr(f, cfg)
    assert C.load_tool_policy(f) == C.load_tool_policy(data=cfg)
    assert C.load_tool_policy(data=cfg).search_k == 5


def test_mcp_data_interpolates_like_file(tmp_path, monkeypatch):
    monkeypatch.setenv("MY_TOKEN", "secret")
    cfg = {"servers": {"s": {"transport": "sse", "url": "http://x/${MY_TOKEN}"}}}
    f = tmp_path / "mcp_servers.yaml"
    _wr(f, cfg)
    assert C.load_mcp_config(f) == C.load_mcp_config(data=cfg)
    assert C.load_mcp_config(data=cfg).servers["s"].url.endswith("secret")  # type: ignore[union-attr]


def test_mcp_data_not_mutated(tmp_path):
    cfg = {"servers": {"s": {"url": "http://x"}}}
    C.load_mcp_config(data=cfg)
    assert cfg == {"servers": {"s": {"url": "http://x"}}}  # caller dict untouched


def test_webfetch_data_with_overrides(tmp_path):
    cfg = {"enabled": True}
    f = tmp_path / "webfetch_policy.yaml"
    _wr(f, cfg)
    assert C.load_webfetch_config(f, overrides={"enabled": False}) == C.load_webfetch_config(
        data=cfg, overrides={"enabled": False}
    )


def test_retry_data_reads_retry_block():
    cfg = {"retry": {"max_attempts": 9}}
    assert C.load_retry_config(data=cfg).max_attempts == 9


# --- AgentProfile dual-read behaviour ---------------------------------------


def _layers(monkeypatch, *layers: Path) -> None:
    monkeypatch.setattr(
        "ziro.core.agent_profiles.resolve_config_layers", lambda: list(layers)
    )
    monkeypatch.setattr("ziro.core.agent_profiles._untrusted_project_ziro", lambda: None)


def test_profile_prefers_section_over_legacy_file(tmp_path, monkeypatch):
    bundled = tmp_path / "bundled"
    agent = bundled / "agents" / "tester"
    _wr(agent / "settings.yaml", {"shell": {"enabled": True}})
    _wr(agent / "shell_policy.yaml", {"enabled": False})  # legacy, should lose
    _layers(monkeypatch, bundled)
    prof = AgentProfile(agent_id="tester", name="T", description="", config_dir=None)
    assert prof.load_shell_config().enabled is True


def test_profile_falls_back_to_legacy_file(tmp_path, monkeypatch):
    bundled = tmp_path / "bundled"
    agent = bundled / "agents" / "tester"
    _wr(agent / "shell_policy.yaml", {"enabled": True})  # only legacy present
    _layers(monkeypatch, bundled)
    prof = AgentProfile(agent_id="tester", name="T", description="", config_dir=None)
    assert prof.load_shell_config().enabled is True


def test_profile_absent_uses_default(tmp_path, monkeypatch):
    bundled = tmp_path / "bundled"
    (bundled / "agents" / "tester").mkdir(parents=True)
    _layers(monkeypatch, bundled)
    prof = AgentProfile(agent_id="tester", name="T", description="", config_dir=None)
    assert prof.load_shell_config().enabled is False  # ShellConfig default OFF


def test_meta_from_settings_section(tmp_path, monkeypatch):
    """A settings.yaml `meta:` section drives the profile fields (name/enabled/
    model), so an agent needs no separate meta.yaml."""
    bundled = tmp_path / "bundled"
    agent = bundled / "agents" / "tester"
    _wr(agent / "settings.yaml", {"meta": {"name": "From Settings", "model": "m1"}})
    _layers(monkeypatch, bundled)
    prof = _build_layered_profile("tester")
    assert prof.name == "From Settings"
    assert prof.model == "m1"
