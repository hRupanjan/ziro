from pathlib import Path

FIXTURE = Path(__file__).parent / "fixtures" / "cc_plugin"


def test_fixture_exists():
    assert (FIXTURE / ".claude-plugin" / "plugin.json").is_file()
    assert (FIXTURE / "skills" / "summarize" / "SKILL.md").is_file()
    assert (FIXTURE / "agents" / "reviewer.md").is_file()
    assert (FIXTURE / "commands" / "changelog.md").is_file()
    assert (FIXTURE / "hooks" / "hooks.json").is_file()
    assert (FIXTURE / ".mcp.json").is_file()


def test_import_parses_all_components():
    from ziro.plugins.adapters.import_claude_code import import_claude_code

    plugin = import_claude_code(FIXTURE)
    assert plugin.name == "git-tools"
    assert plugin.version == "1.2.0"
    assert plugin.author == "acme"

    kinds = sorted(c.kind for c in plugin.components)
    assert kinds.count("skill") == 1
    assert kinds.count("agent") == 1
    assert kinds.count("command") == 1
    assert kinds.count("mcp_server") == 1
    assert kinds.count("hook") >= 1


def test_import_extracts_grants():
    from ziro.plugins.adapters.import_claude_code import import_claude_code

    plugin = import_claude_code(FIXTURE)
    grant_kinds = {g.kind for c in plugin.components for g in c.grants}
    assert "shell_exec" in grant_kinds      # hook runs a shell command
    assert "process_spawn" in grant_kinds   # .mcp.json 'git' spawns uvx


def test_import_skill_payload_has_frontmatter():
    from ziro.plugins.adapters.import_claude_code import import_claude_code

    plugin = import_claude_code(FIXTURE)
    skill = next(c for c in plugin.components if c.kind == "skill")
    assert skill.name == "summarize"
    assert "Summarize a git diff" in skill.payload["description"]
