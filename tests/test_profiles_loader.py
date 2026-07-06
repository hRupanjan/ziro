"""Monorepo phase 3 — ziro.profiles.load: YAML agents parse into AgentSpec, and a
SpecProfile over the loaded spec matches the real AgentProfile (spec §5's
YAML-loader equivalence for the shipped agents)."""
from __future__ import annotations

import pytest


SHIPPED = ["default", "researcher", "researcher_docker"]


@pytest.mark.parametrize("agent_id", SHIPPED)
def test_loader_equivalence_shipped_agents(agent_id):
    from ziro.core.agent_profiles import get_agent_profile
    from ziro.profiles import load
    from ziro.profiles.spec_profile import SpecProfile

    real = get_agent_profile(agent_id)
    sp = SpecProfile(load(agent_id))

    real_pol = real.load_tool_policy()
    spec_pol = sp.load_tool_policy()
    for key in ("core_tools", "search_k", "max_active", "denylist"):
        assert spec_pol[key] == real_pol[key], key

    assert sp.load_policies() == real.load_policies()
    assert sp.load_compaction_config() == real.load_compaction_config()
    assert sp.load_permissions() == real.load_permissions()
    assert sp.load_subagent_policy() == real.load_subagent_policy()
    assert sp.load_hooks_config() == real.load_hooks_config()
    assert sp.load_mcp_config()["servers"] == real.load_mcp_config()["servers"]

    real_cfg = real.load_agent_config()
    spec_cfg = sp.load_agent_config()
    for key in ("system_prompt", "soul_prompt", "intro"):
        assert spec_cfg.get(key) == real_cfg.get(key) or (
            not spec_cfg.get(key) and not real_cfg.get(key)
        ), key
    assert list(spec_cfg.get("fallback_messages", [])) == list(
        real_cfg.get("fallback_messages", []) or []
    )


def test_loader_carries_identity_and_model():
    from ziro.core.agent_profiles import get_agent_profile
    from ziro.profiles import load

    real = get_agent_profile("default")
    spec = load("default")
    assert spec.name == "default"
    assert spec.llm == real.model  # model id string or None → env default
    assert spec.reasoning_effort == real.reasoning_effort


def test_loader_accepts_a_folder_path(tmp_path):
    from ziro.profiles import load

    agent_dir = tmp_path / "myagent"
    agent_dir.mkdir()
    (agent_dir / "meta.yaml").write_text("name: My Agent\ndescription: d\nmodel: m/x\n")
    (agent_dir / "agent_config.yaml").write_text("system_prompt: FROM_FOLDER\n")
    spec = load(agent_dir)
    assert spec.name == "myagent"
    assert spec.llm == "m/x"
    assert spec.system_prompt == "FROM_FOLDER"


def test_loaded_spec_round_trips_through_create_agent():
    from ziro import create_agent
    from ziro.profiles import load

    agent = create_agent(spec=load("default"))
    try:
        assert agent._spec.name == "default"
    finally:
        agent.close()


def test_agent_id_wins_over_cwd_dir_shadow(tmp_path, monkeypatch):
    """A cwd-relative dir named like a registry id must not shadow the
    registry — the registry is authoritative for str ids."""
    from ziro.profiles import load

    shadow_dir = tmp_path / "default"
    shadow_dir.mkdir()
    (shadow_dir / "meta.yaml").write_text("name: SHADOW\n")
    (shadow_dir / "agent_config.yaml").write_text("system_prompt: SHADOWED\n")

    monkeypatch.chdir(tmp_path)
    spec = load("default")
    assert spec.system_prompt != "SHADOWED"
    assert spec.name == "default"


def test_str_path_fallback_for_unregistered_dir(tmp_path, monkeypatch):
    """A str that isn't a known registry id but does resolve to a cwd-relative
    dir should still fall back to the folder branch."""
    from ziro.profiles import load

    agent_dir = tmp_path / "notanagent"
    agent_dir.mkdir()
    (agent_dir / "meta.yaml").write_text("name: N\n")
    (agent_dir / "agent_config.yaml").write_text("system_prompt: FROM_STR_PATH\n")

    monkeypatch.chdir(tmp_path)
    spec = load("notanagent")
    assert spec.system_prompt == "FROM_STR_PATH"


def test_unknown_id_raises(tmp_path, monkeypatch):
    from ziro.profiles import load

    monkeypatch.chdir(tmp_path)
    with pytest.raises(ValueError):
        load("no-such-agent-anywhere")


def test_folder_missing_meta_yaml(tmp_path):
    """A folder Path with no meta.yaml should degrade to library defaults,
    not raise."""
    from ziro.profiles import load

    agent_dir = tmp_path / "bare"
    agent_dir.mkdir()
    (agent_dir / "agent_config.yaml").write_text("system_prompt: FROM_BARE_FOLDER\n")

    spec = load(agent_dir)
    assert spec.name == "bare"
    assert spec.llm is None
    assert spec.system_prompt == "FROM_BARE_FOLDER"
