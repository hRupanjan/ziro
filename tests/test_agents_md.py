from pathlib import Path


def test_config_defaults():
    from ziro.agents_md import AgentsMdConfig

    c = AgentsMdConfig()
    assert c.enabled is True
    assert c.max_tokens == 2000
    assert c.fallback == ["AGENTS.md", "CLAUDE.md"]


def test_load_reads_agents_md(tmp_path: Path):
    from ziro.agents_md import AgentsMdConfig, load_agents_md

    (tmp_path / "AGENTS.md").write_text("# Project rules\nBe terse.", encoding="utf-8")
    out = load_agents_md(AgentsMdConfig(), root=tmp_path)
    assert "Be terse." in out


def test_load_falls_back_to_claude_md(tmp_path: Path):
    from ziro.agents_md import AgentsMdConfig, load_agents_md

    (tmp_path / "CLAUDE.md").write_text("claude rules", encoding="utf-8")
    out = load_agents_md(AgentsMdConfig(), root=tmp_path)
    assert out == "claude rules"


def test_load_disabled_returns_empty(tmp_path: Path):
    from ziro.agents_md import AgentsMdConfig, load_agents_md

    (tmp_path / "AGENTS.md").write_text("x", encoding="utf-8")
    assert load_agents_md(AgentsMdConfig(enabled=False), root=tmp_path) == ""


def test_load_caps_size(tmp_path: Path):
    from ziro.agents_md import AgentsMdConfig, load_agents_md

    (tmp_path / "AGENTS.md").write_text("A" * 100_000, encoding="utf-8")
    out = load_agents_md(AgentsMdConfig(max_tokens=10), root=tmp_path)  # ~40 chars
    assert len(out) < 200
    assert "truncated" in out


def test_config_loader_missing_file_defaults():
    from ziro.core.config import load_agents_md_config

    c = load_agents_md_config("does_not_exist_agents_md_policy.yaml")
    assert c.enabled is True and c.max_tokens == 2000


def test_config_loader_reads_yaml(tmp_path):
    import yaml
    from ziro.core.config import load_agents_md_config

    p = tmp_path / "agents_md_policy.yaml"
    p.write_text(yaml.safe_dump({"enabled": False, "max_tokens": 500}), encoding="utf-8")
    c = load_agents_md_config(p)
    assert c.enabled is False and c.max_tokens == 500


def test_profile_resolves_agents_md_config():
    from ziro.core.agent_profiles import get_agent_profile

    c = get_agent_profile("default").load_agents_md_config()
    assert c.enabled in (True, False)  # returns a real config (defaults when no file)
