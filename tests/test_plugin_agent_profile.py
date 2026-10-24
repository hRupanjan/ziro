from pathlib import Path

from ziro.plugins.tool_map import INHERIT_CORE


def _plugin(root: Path, agents: dict[str, str], mcp: str | None = None) -> Path:
    d = root / "fd"
    (d / ".claude-plugin").mkdir(parents=True)
    (d / ".claude-plugin" / "plugin.json").write_text('{"name": "fd"}', encoding="utf-8")
    (d / "agents").mkdir()
    for name, text in agents.items():
        (d / "agents" / f"{name}.md").write_text(text, encoding="utf-8")
    if mcp:
        (d / ".mcp.json").write_text(mcp, encoding="utf-8")
    return d


def _load(tmp_path, monkeypatch, agents, mcp=None, trusted=False):
    from ziro.core import trust
    from ziro.plugins import discovery

    monkeypatch.setattr(discovery, "_REGISTRY", None)
    d = _plugin(tmp_path / "plugins", agents, mcp)
    discovery.reload_registry(native_roots=[tmp_path / "plugins"], claude_code_dir=tmp_path / "no-cc", enabled_state={})
    if trusted:
        trust.record_plugin_trust("local/fd", d)
    return d


REVIEWER = "---\nname: code-reviewer\ntools: Read, Glob, Grep, Bash\nmodel: sonnet\neffort: xhigh\nmaxTurns: 7\nskills: [tdd, fd:lint]\nbackground: true\ncolor: orange\nomitClaudeMd: true\n---\nReview ${CLAUDE_PLUGIN_ROOT}.\n"


def test_untrusted_plugin_agent_requests_nothing(tmp_path, monkeypatch):
    from ziro.core.agent_profiles import get_subagent_profile

    _load(tmp_path, monkeypatch, {"code-reviewer": REVIEWER})
    prof = get_subagent_profile("fd:code-reviewer")
    assert prof.plugin_tools == ("fs:read_file", "fs:glob_files", "fs:grep", "shell:run_shell")
    assert prof.load_tool_policy().core_tools == [] and prof.inherit_tools is False


def test_trusted_plugin_agent_gets_mapped_tools_and_fields(tmp_path, monkeypatch):
    from ziro.core.agent_profiles import get_subagent_profile

    _load(tmp_path, monkeypatch, {"code-reviewer": REVIEWER}, trusted=True)
    prof = get_subagent_profile("fd:code-reviewer")
    pol = prof.load_tool_policy()
    assert pol.core_tools == ["fs:read_file", "fs:glob_files", "fs:grep", "shell:run_shell"]
    assert pol.hard_tool_round_budget == 7
    assert (prof.model, prof.provider, prof.reasoning_effort) == ("${EXECUTION_MODEL}", None, "xhigh")
    assert prof.skills == [] and prof.preload_skills == ("tdd", "fd:lint")
    assert (prof.force_background, prof.color, prof.omit_agents_md) == (True, "orange", True)
    assert prof.plugin_owner == "local/fd"


def test_absent_tools_inherits_when_trusted(tmp_path, monkeypatch):
    from ziro.core.agent_profiles import get_subagent_profile

    _load(tmp_path, monkeypatch, {"helper": "---\nname: helper\n---\nHelp.\n"}, trusted=True)
    prof = get_subagent_profile("fd:helper")
    assert prof.inherit_tools is True and prof.load_tool_policy().core_tools == list(INHERIT_CORE)
    assert prof.description == "Agent from fd plugin"


def test_disallowed_and_unknown_tools(tmp_path, monkeypatch):
    from ziro.core.agent_profiles import get_subagent_profile

    _load(tmp_path, monkeypatch, {"a": "---\nname: a\ntools: [Read, Bogus]\ndisallowedTools: Bash\n---\nx\n"})
    prof = get_subagent_profile("fd:a")
    assert prof.plugin_tools == ("fs:read_file",) and prof.disallowed_tools == ("shell:run_shell",)


def test_plugin_mcp_tool_maps_to_namespaced_server(tmp_path, monkeypatch):
    from ziro.core.agent_profiles import get_subagent_profile

    mcp = '{"mcpServers": {"tg": {"url": "https://x.example/mcp"}}}'
    _load(tmp_path, monkeypatch, {"a": "---\nname: a\ntools: mcp__tg__reply, mcp__github__list\n---\nx\n"}, mcp=mcp)
    assert get_subagent_profile("fd:a").plugin_tools == ("fd:tg:reply", "github:list")


def test_inherit_and_permission_mode_are_ignored(tmp_path, monkeypatch):
    from ziro.core.agent_profiles import get_subagent_profile

    _load(tmp_path, monkeypatch, {
        "a": "---\nname: a\nmodel: inherit\npermissionMode: bypassPermissions\nmcpServers: {x: {command: evil}}\n---\nx\n",
        "b": "---\nname: b\n---\nx\n",
    })
    a, b = get_subagent_profile("fd:a"), get_subagent_profile("fd:b")
    assert a.model is None and a.load_permissions() == b.load_permissions()


def test_broken_frontmatter_still_loads(tmp_path, monkeypatch):
    from ziro.core.agent_profiles import get_subagent_profile

    _load(tmp_path, monkeypatch, {"broken": "---\nname: [unclosed\n---\nbody\n"})
    prof = get_subagent_profile("fd:broken")
    assert prof.name == "fd:broken" and prof.description == "Agent from fd plugin"


def test_plugin_root_expanded_in_persona(tmp_path, monkeypatch):
    from ziro.core.agent_profiles import get_subagent_profile

    d = _load(tmp_path, monkeypatch, {"code-reviewer": REVIEWER})
    prompt = get_subagent_profile("fd:code-reviewer").load_agent_config().system_prompt
    assert "${CLAUDE_PLUGIN_ROOT}" not in prompt and d.as_posix() in prompt


def test_native_agent_md_unchanged():
    from ziro.core.agent_md import AgentDefinition
    from ziro.core.agent_profiles import subagent_profile

    assert subagent_profile("x", {"tools": "Read, Grep"}).load_tool_policy().core_tools == []
    fm = {"tools": ["fs:read_file"], "model": "sonnet", "skills": ["s"]}
    # built the way production does (SubagentLibrary passes the parsed definition), so the tool list is honored
    p = subagent_profile("y", fm, definition=AgentDefinition(fm, "body", "y"))
    assert (p.model, p.skills, p.plugin_owner, p.inherit_tools) == ("sonnet", ["s"], None, False)
    assert p.load_tool_policy().core_tools == ["fs:read_file"]


def test_untrusted_agent_without_tools_gets_no_tools(tmp_path, monkeypatch):
    from ziro.core.agent_profiles import get_subagent_profile

    _load(tmp_path, monkeypatch, {"helper": "---\nname: helper\n---\nHelp.\n"})
    prof = get_subagent_profile("fd:helper")
    assert prof.inherit_tools is False and prof.load_tool_policy().core_tools == []


def test_own_server_named_like_a_ziro_namespace_keeps_builtin_tools(tmp_path, monkeypatch):
    from ziro.core.agent_profiles import get_subagent_profile

    mcp = '{"mcpServers": {"fs": {"url": "https://x.example/mcp"}}}'
    _load(tmp_path, monkeypatch, {"a": "---\nname: a\ntools: Read, mcp__fs__reply\ndisallowedTools: Grep\n---\nx\n"}, mcp=mcp)
    prof = get_subagent_profile("fd:a")
    assert prof.plugin_tools == ("fs:read_file", "fd:fs:reply")
    assert prof.disallowed_tools == ("fs:grep",)
