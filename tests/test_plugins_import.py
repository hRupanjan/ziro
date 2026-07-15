import json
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


def test_command_fenced_bang_block_flagged_shell_exec(tmp_path: Path):
    """A command whose template carries a fenced ```! execution block (e.g.
    ralph-loop's setup-script call) must be tagged shell_exec so it is filtered out
    of the prompt-macro `#` surface — ziro never runs the block, so surfacing it
    would be a hollow/misleading command. Inline !`cmd` is still caught; a plain
    prompt command carries no grant."""
    from ziro.plugins.adapters.import_claude_code import import_claude_code

    cdir = tmp_path / "cmds" / "commands"
    cdir.mkdir(parents=True)
    (cdir / "fenced.md").write_text(
        "---\ndescription: d\n---\nRun it:\n\n```!\n./scripts/setup.sh $ARGUMENTS\n```\n",
        encoding="utf-8")
    (cdir / "inline.md").write_text(
        "---\ndescription: d\n---\nStatus: !`git status`\n", encoding="utf-8")
    (cdir / "plain.md").write_text(
        "---\ndescription: d\n---\nJust a prompt, no shell.\n", encoding="utf-8")

    plugin = import_claude_code(tmp_path / "cmds")
    by = {c.name: c for c in plugin.components if c.kind == "command"}
    assert any(g.kind == "shell_exec" for g in by["fenced"].grants)   # the fix
    assert any(g.kind == "shell_exec" for g in by["inline"].grants)   # still caught
    assert by["plain"].grants == []                                   # plain prompt


def test_import_skill_payload_has_frontmatter():
    from ziro.plugins.adapters.import_claude_code import import_claude_code

    plugin = import_claude_code(FIXTURE)
    skill = next(c for c in plugin.components if c.kind == "skill")
    assert skill.name == "summarize"
    assert "Summarize a git diff" in skill.payload["description"]


# --- Review-fix regression tests: malformed input must never raise ---------


def test_import_adversarial_git_locator_short_segments_no_index_error():
    """Git locators that reduce to <2 segments after stripping must not IndexError."""
    from ziro.plugins.adapters.import_claude_code import import_claude_code
    from ziro.plugins.models import PluginSource

    for locator in ("acme/", "/", "a///"):
        source = PluginSource(kind="git", locator=locator)
        plugin = import_claude_code(FIXTURE, source=source)
        assert plugin is not None
        # All three locators reduce to <2 non-trailing-slash segments, so owner
        # falls back to "local" (no IndexError).
        assert plugin.id.split("/")[0] == "local"


def test_import_normal_git_url_still_yields_expected_owner():
    """Normal git URLs (>=2 path segments) still resolve the owner correctly."""
    from ziro.plugins.adapters.import_claude_code import import_claude_code
    from ziro.plugins.models import PluginSource

    source = PluginSource(kind="git", locator="https://github.com/acme/git-tools")
    plugin = import_claude_code(FIXTURE, source=source)
    assert plugin.id.startswith("acme/")


def test_import_list_shaped_plugin_json_degrades_gracefully(tmp_path: Path):
    """A .claude-plugin/plugin.json that is a JSON array (not an object) must not raise."""
    from ziro.plugins.adapters.import_claude_code import import_claude_code

    plugin_dir = tmp_path / "weird-plugin"
    (plugin_dir / ".claude-plugin").mkdir(parents=True)
    (plugin_dir / ".claude-plugin" / "plugin.json").write_text(
        json.dumps(["not", "a", "dict"]), encoding="utf-8"
    )

    plugin = import_claude_code(plugin_dir)
    assert plugin is not None
    assert plugin.name == "weird-plugin"  # falls back to dir name
    assert plugin.components == []


def test_import_non_dict_hooks_field_degrades_gracefully(tmp_path: Path):
    """hooks/hooks.json with a non-dict `hooks` value must not raise."""
    from ziro.plugins.adapters.import_claude_code import import_claude_code

    plugin_dir = tmp_path / "weird-hooks"
    (plugin_dir / "hooks").mkdir(parents=True)
    (plugin_dir / "hooks" / "hooks.json").write_text(
        json.dumps({"hooks": ["not", "a", "dict"]}), encoding="utf-8"
    )

    plugin = import_claude_code(plugin_dir)
    assert plugin is not None
    assert [c for c in plugin.components if c.kind == "hook"] == []


def test_import_non_dict_mcp_servers_degrades_gracefully(tmp_path: Path):
    """.mcp.json with a non-dict `mcpServers` value must not raise."""
    from ziro.plugins.adapters.import_claude_code import import_claude_code

    plugin_dir = tmp_path / "weird-mcp"
    plugin_dir.mkdir(parents=True)
    (plugin_dir / ".mcp.json").write_text(
        json.dumps({"mcpServers": ["not", "a", "dict"]}), encoding="utf-8"
    )

    plugin = import_claude_code(plugin_dir)
    assert plugin is not None
    assert [c for c in plugin.components if c.kind == "mcp_server"] == []


def test_import_non_string_hook_command_degrades_gracefully(tmp_path: Path):
    """A hook entry whose `command` is not a string must not raise and yields no grant."""
    from ziro.plugins.adapters.import_claude_code import import_claude_code

    plugin_dir = tmp_path / "weird-hook-command"
    (plugin_dir / "hooks").mkdir(parents=True)
    (plugin_dir / "hooks" / "hooks.json").write_text(
        json.dumps({
            "hooks": {
                "PreToolUse": [
                    {"matcher": "Bash", "hooks": [{"type": "command", "command": 12345}]}
                ]
            }
        }),
        encoding="utf-8",
    )

    plugin = import_claude_code(plugin_dir)
    assert plugin is not None
    hooks = [c for c in plugin.components if c.kind == "hook"]
    assert len(hooks) == 1
    assert hooks[0].payload["command"] == ""
    assert hooks[0].grants == []


def test_import_command_with_inline_bash_yields_shell_exec_grant(tmp_path: Path):
    """A command whose body contains Claude-Code's `!`command`` inline-bash syntax
    should be flagged with a shell_exec grant; a plain command should not be."""
    from ziro.plugins.adapters.import_claude_code import import_claude_code

    plugin_dir = tmp_path / "cmd-plugin"
    (plugin_dir / "commands").mkdir(parents=True)
    (plugin_dir / "commands" / "risky.md").write_text(
        "---\ndescription: Show the diff.\n---\nCurrent diff: !`git diff`\n",
        encoding="utf-8",
    )
    (plugin_dir / "commands" / "plain.md").write_text(
        "---\ndescription: Say hi.\n---\nJust say hi.\n",
        encoding="utf-8",
    )

    plugin = import_claude_code(plugin_dir)
    commands = {c.name: c for c in plugin.components if c.kind == "command"}
    assert {g.kind for g in commands["risky"].grants} == {"shell_exec"}
    assert commands["plain"].grants == []


def test_import_changelog_fixture_command_yields_no_shell_exec_grant():
    """The plain fixture `changelog` command has no inline-bash and should yield no grants."""
    from ziro.plugins.adapters.import_claude_code import import_claude_code

    plugin = import_claude_code(FIXTURE)
    changelog = next(c for c in plugin.components if c.kind == "command" and c.name == "changelog")
    assert changelog.grants == []
