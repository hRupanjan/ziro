from ziro.plugins.frontmatter import (
    _substitute, parse_agent_frontmatter, parse_skill_frontmatter,
    substitute_arguments, tool_list,
)


def test_skill_frontmatter_honored_keys():
    fm = parse_skill_frontmatter({
        "name": "x", "description": "d", "when_to_use": "w", "argument-hint": "[file]",
        "arguments": "src dst", "disable-model-invocation": True, "user-invocable": False,
        "allowed-tools": "Read Write Bash(git add:*)", "disallowed-tools": ["Bash"],
        "model": "opus", "effort": "max", "context": "fork", "agent": "Explore",
        "background": False, "shell": "powershell", "paths": ["src/**"],
        "hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": [{"type": "command", "command": "x", "once": True}]}]},
        "metadata": {"a": 1}, "license": "MIT", "compatibility": "any",
    })
    assert (fm.name, fm.description, fm.argument_hint, fm.arguments) == ("x", "d", "[file]", ("src", "dst"))
    assert fm.disable_model_invocation is True and fm.user_invocable is False
    assert fm.allowed_tools == ("Read", "Write", "Bash(git add:*)") and fm.disallowed_tools == ("Bash",)
    assert (fm.model, fm.effort, fm.context, fm.agent, fm.background, fm.shell) == (
        "opus", "max", "fork", "Explore", False, "powershell")
    assert fm.paths == ("src/**",) and fm.hooks["PreToolUse"][0]["hooks"][0]["once"] is True
    assert (fm.license, fm.compatibility, fm.metadata) == ("MIT", "any", {"a": "1"})


def test_skill_frontmatter_camel_case_aliases():
    fm = parse_skill_frontmatter({
        "argumentHint": "[file]", "allowedTools": "Read, Grep", "when-to-use": "Use this.",
    })
    assert (fm.argument_hint, fm.allowed_tools, fm.when_to_use) == (
        "[file]", ("Read", "Grep"), "Use this.")


def test_unknown_keys_ignored_and_both_tool_forms():
    assert parse_skill_frontmatter({"name": "x", "bogus": [1], "x-y": {"z": 1}}).name == "x"
    assert parse_skill_frontmatter({"allowed-tools": ["Read", "Grep"]}).allowed_tools == ("Read", "Grep")
    assert parse_skill_frontmatter({"allowed-tools": "Read, Grep"}).allowed_tools == ("Read", "Grep")
    assert parse_skill_frontmatter({"allowed-tools": "Read Grep"}).allowed_tools == ("Read", "Grep")


def test_section14_name_is_a_reexport():
    import ziro.plugins.frontmatter as pf
    import ziro.skills.frontmatter as sf

    for name in ("SkillFrontmatter", "AgentFrontmatter", "parse_skill_frontmatter", "parse_agent_frontmatter",
                 "substitute_arguments", "validate_open_standard", "tool_list", "split_frontmatter"):
        assert getattr(pf, name) is getattr(sf, name)


def test_skill_frontmatter_lenient_defaults():
    fm = parse_skill_frontmatter({"context": "weird", "shell": "zsh", "arguments": 5,
                                  "hooks": "nope", "user-invocable": "FALSE", "background": "x"})
    assert (fm.context, fm.shell, fm.arguments, fm.hooks, fm.user_invocable, fm.background) == (
        "inline", "bash", (), {}, False, True)


def test_catalog_description_appends_when_to_use_capped():
    assert parse_skill_frontmatter({"description": "Does A.", "when_to_use": "Use for B."}).catalog_description() == "Does A. Use for B."
    long = parse_skill_frontmatter({"description": "a" * 1000, "when_to_use": "b" * 1000})
    assert len(long.catalog_description()) == 1536


def test_tool_list_shapes():
    assert tool_list("Glob, Grep, LS") == ("Glob", "Grep", "LS")
    assert tool_list("Read Write Bash(git add:*, git status)") == ("Read", "Write", "Bash(git add:*, git status)")
    assert tool_list(["Read", "Grep"]) == ("Read", "Grep")
    assert tool_list("") == () and tool_list([]) == () and tool_list(None) is None


def test_agent_frontmatter():
    fm = parse_agent_frontmatter({
        "name": "code-reviewer", "tools": "Read, Glob, Grep, Bash", "disallowedTools": "Bash",
        "model": "sonnet", "effort": "xhigh", "maxTurns": "12", "skills": [f"s{i}" for i in range(40)],
        "background": True, "color": "orange", "omitClaudeMd": True,
        "permissionMode": "bypassPermissions", "isolation": "worktree", "memory": "project",
        "autoCompactWindow": "80000", "experimental": {"x": 1},
    })
    assert fm.tools == ("Read", "Glob", "Grep", "Bash") and fm.disallowed_tools == ("Bash",)
    assert (fm.model, fm.effort, fm.max_turns, len(fm.skills)) == ("sonnet", "xhigh", 12, 32)
    assert (fm.background, fm.color, fm.omit_claude_md) == (True, "orange", True)
    assert (fm.memory, fm.auto_compact_window) == ("project", 80000)
    assert fm.unsupported == ("isolation", "experimental")
    assert parse_agent_frontmatter({}).tools is None
    assert parse_agent_frontmatter({"tools": ""}).tools == ()
    assert parse_agent_frontmatter({"color": "magenta", "maxTurns": -3}).color is None


def test_agent_memory_and_window_are_lenient():
    assert parse_agent_frontmatter({"memory": " Local "}).memory == "local"
    bad = parse_agent_frontmatter({"memory": "team", "autoCompactWindow": -5})
    assert (bad.memory, bad.auto_compact_window, bad.unsupported) == (None, None, ())
    assert parse_agent_frontmatter({"memory": ["user"], "autoCompactWindow": "big"}).memory is None


def test_agent_numeric_frontmatter_rejects_non_ascii_and_overlong_digits():
    assert parse_agent_frontmatter({"maxTurns": "²"}).max_turns is None
    assert parse_agent_frontmatter({"autoCompactWindow": "9" * 5000}).auto_compact_window is None


def test_arguments_and_zero_based_indexes():
    assert substitute_arguments("all=$ARGUMENTS first=$ARGUMENTS[0] second=$1", 'a "b c"', names=()) == (
        'all=a "b c" first=a second=b c')


def test_named_arguments():
    assert substitute_arguments("from $src to $dst ($other)", "x y", names=("src", "dst")) == "from x to y ($other)"


def test_unconsumed_arguments_are_appended():
    assert substitute_arguments("Do it.", "now please", names=()) == "Do it.\n\nARGUMENTS: now please"
    assert substitute_arguments("Do it.", "", names=()) == "Do it."


def test_backslash_escapes_dollar():
    assert substitute_arguments(r"cost \$ARGUMENTS and $ARGUMENTS", "5", names=()) == "cost $ARGUMENTS and 5"


def test_bad_quoting_is_one_argument():
    assert substitute_arguments("[$0]", 'unterminated "quote', names=()) == '[unterminated "quote]'


def test_plugin_vars_and_env_left_alone():
    assert substitute_arguments("${CLAUDE_PLUGIN_ROOT}/x $HOME", "", names=()) == "${CLAUDE_PLUGIN_ROOT}/x $HOME"


def test_substitute_quotes_each_substituted_value():
    result, consumed = _substitute(
        "$ARGUMENTS $0 $name", "all args", ["first"], names=("name",),
        quote=lambda value: f"<{value}>",
    )
    assert result == "<all args> <first> <first>"
    assert consumed is True


def test_argument_shell_marker_stays_plain_text_for_shell_detector():
    from ziro.plugins.discovery import _strip_shell_blocks

    result, _ = _substitute(
        "echo $ARGUMENTS", "!`rm -rf /`", ["!`rm", "-rf", "/`"], names=(),
        quote=lambda value: value.replace("!`", "!\\`").replace("`", "\\`"),
    )
    assert "!`" not in result
    assert _strip_shell_blocks(result) == result


def test_open_standard_allows_absent_license():
    from ziro.plugins.frontmatter import validate_open_standard

    assert validate_open_standard({"name": "good", "description": "fine", "license": None}) == []
