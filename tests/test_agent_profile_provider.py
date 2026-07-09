"""Tests for AgentProfile.provider — the per-agent LLM-provider switch."""

from __future__ import annotations

import yaml


def test_profile_loads_provider_from_meta(tmp_path):
    from ziro.core.agent_profiles import _load_profile_dir

    agent_dir = tmp_path / "myagent"
    agent_dir.mkdir()
    (agent_dir / "meta.yaml").write_text(yaml.dump({"name": "X", "provider": "openrouter"}))
    profile = _load_profile_dir(agent_dir)
    assert profile.provider == "openrouter"


def test_profile_provider_absent_is_none(tmp_path):
    from ziro.core.agent_profiles import _load_profile_dir

    agent_dir = tmp_path / "myagent"
    agent_dir.mkdir()
    (agent_dir / "meta.yaml").write_text(yaml.dump({"name": "X"}))
    profile = _load_profile_dir(agent_dir)
    assert profile.provider is None


def test_subagent_md_loads_provider(tmp_path):
    from ziro.core.agent_profiles import _load_subagent_md

    md_path = tmp_path / "scout.agent.md"
    md_path.write_text("---\nname: Scout\nprovider: openrouter\n---\nBody text.\n")
    profile = _load_subagent_md(md_path)
    assert profile.provider == "openrouter"


def test_subagent_md_provider_absent_is_none(tmp_path):
    from ziro.core.agent_profiles import _load_subagent_md

    md_path = tmp_path / "scout.agent.md"
    md_path.write_text("---\nname: Scout\n---\nBody text.\n")
    profile = _load_subagent_md(md_path)
    assert profile.provider is None
