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
