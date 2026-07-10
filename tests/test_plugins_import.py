from pathlib import Path

FIXTURE = Path(__file__).parent / "fixtures" / "cc_plugin"


def test_fixture_exists():
    assert (FIXTURE / ".claude-plugin" / "plugin.json").is_file()
    assert (FIXTURE / "skills" / "summarize" / "SKILL.md").is_file()
    assert (FIXTURE / "agents" / "reviewer.md").is_file()
    assert (FIXTURE / "commands" / "changelog.md").is_file()
    assert (FIXTURE / "hooks" / "hooks.json").is_file()
    assert (FIXTURE / ".mcp.json").is_file()
