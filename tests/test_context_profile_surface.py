def test_frontmatter_field_default_false_and_alias(tmp_path):
    from ziro.core.agent_profiles import _load_subagent_md, subagent_profile
    (tmp_path / "a.agent.md").write_text("---\nname: a\n---\nbody", encoding="utf-8")
    (tmp_path / "b.agent.md").write_text("---\nname: b\nomit_agents_md: true\n---\nbody", encoding="utf-8")
    (tmp_path / "c.md").write_text("---\nname: c\nomitClaudeMd: true\n---\nbody", encoding="utf-8")
    assert _load_subagent_md(tmp_path / "a.agent.md").omit_agents_md is False
    assert _load_subagent_md(tmp_path / "b.agent.md").omit_agents_md is True
    assert subagent_profile("p:c", {"omitClaudeMd": True}).omit_agents_md is True


def test_only_scout_opts_out():
    from ziro.core.agent_profiles import all_subagent_profiles
    assert sorted(p.agent_id for p in all_subagent_profiles() if p.omit_agents_md) == ["scout"]


def test_spec_profile_agents_md_default_off_and_override():
    from ziro.agents_md import AgentsMdConfig
    from ziro.profiles.spec_profile import SpecProfile
    from ziro.spec import AgentSpec
    assert SpecProfile(AgentSpec()).load_agents_md_config().enabled is False
    assert SpecProfile(AgentSpec(agents_md=AgentsMdConfig())).load_agents_md_config().enabled is True
    assert SpecProfile(AgentSpec()).omit_agents_md is False


def test_create_agent_context_kwarg_exclusive_with_spec():
    import pytest
    from ziro.agent import create_agent
    from ziro.spec import AgentSpec
    with pytest.raises(ValueError):
        create_agent(spec=AgentSpec(), context=[])
