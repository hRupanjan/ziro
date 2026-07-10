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
