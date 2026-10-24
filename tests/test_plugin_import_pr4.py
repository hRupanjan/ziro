import json
from pathlib import Path


def _plugin_dir(tmp_path: Path, manifest: dict, files: dict | None = None) -> Path:
    d = tmp_path / manifest.get("name", "p")
    (d / ".claude-plugin").mkdir(parents=True)
    (d / ".claude-plugin" / "plugin.json").write_text(json.dumps(manifest), encoding="utf-8")
    for rel, text in (files or {}).items():
        f = d / rel
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(text if isinstance(text, str) else json.dumps(text), encoding="utf-8")
    return d


def _imp(d: Path):
    from ziro.plugins.adapters.import_claude_code import import_claude_code
    from ziro.plugins.models import PluginSource

    return import_claude_code(d, source=PluginSource(kind="local", locator=str(d)), scope="user")


SKILL = "---\nname: s\ndescription: d\n---\nUse ${user_config.URL}\n"
OPT = {"type": "string", "title": "t", "description": "d"}


def test_user_config_parsed_and_refs_annotated(tmp_path):
    p = _imp(_plugin_dir(tmp_path, {"name": "p", "userConfig": {"URL": OPT}},
                         {"skills/s/SKILL.md": SKILL,
                          ".mcp.json": {"mcpServers": {"api": {"command": "node", "env": {"T": "${user_config.TOKEN}"}}}}}))
    assert list(p.user_config_schema) == ["URL"]
    by_kind = {c.kind: c for c in p.components}
    assert by_kind["skill"].payload["user_config_refs"] == ["URL"]
    assert by_kind["mcp_server"].payload["user_config_refs"] == ["TOKEN"]


def test_invalid_user_config_loads_nothing(tmp_path):
    p = _imp(_plugin_dir(tmp_path, {"name": "p", "userConfig": {"K": {**OPT, "secret": 1}}},
                         {"skills/s/SKILL.md": SKILL}))
    assert p.components == []
    assert 'userConfig.K: unknown key "secret"' in p.import_errors


def test_default_enabled(tmp_path):
    assert _imp(_plugin_dir(tmp_path / "a", {"name": "a", "defaultEnabled": False})).default_enabled is False
    b = _imp(_plugin_dir(tmp_path / "b", {"name": "b", "defaultEnabled": "no"}))
    assert b.default_enabled is True and "defaultEnabled must be a boolean" in b.import_errors


def test_dependencies_shapes(tmp_path):
    p = _imp(_plugin_dir(tmp_path, {"name": "p", "dependencies": [
        "a", "b@m", {"name": "c", "marketplace": "n", "version": "^1"}, 3]}))
    assert [d.label() for d in p.dependencies] == ["a", "b@m", "c@n"]
    assert p.dependencies[2].version == "^1"
    assert "dependencies entry is invalid: 3" in p.import_errors


def test_settings_root_file_beats_manifest_and_status_line_noted(tmp_path):
    p = _imp(_plugin_dir(tmp_path, {"name": "p", "settings": {"agent": "m-agent"}}, {
        "agents/root-agent.md": "---\nname: root-agent\ndescription: d\n---\nbody\n",
        "settings.json": {"agent": "root-agent", "theme": "x",
                          "subagentStatusLine": {"type": "command", "command": "jq ."}}}))
    assert p.settings == {"agent": "root-agent", "subagentStatusLine": "jq ."}
    assert "settings.subagentStatusLine is not supported in Ziro" in p.import_errors


def test_settings_agent_must_name_own_agent(tmp_path):
    p = _imp(_plugin_dir(tmp_path, {"name": "p", "settings": {"agent": "ghost"}}))
    assert "agent" not in p.settings
    assert 'settings.agent "ghost" does not name an agent of this plugin' in p.import_errors


def test_channels_parsed_and_noted(tmp_path):
    mcp = {".mcp.json": {"mcpServers": {"telegram": {"command": "node"}}}}
    ok = _imp(_plugin_dir(tmp_path / "ok", {"name": "ok", "channels": [
        {"server": "telegram", "displayName": "Telegram", "userConfig": {"bot": {**OPT, "sensitive": True}}}]}, mcp))
    assert "channels are not supported in Ziro" in ok.import_errors and ok.components
    assert "bot" not in ok.user_config_schema
    bad = _imp(_plugin_dir(tmp_path / "bad", {"name": "bad", "channels": [{"server": "nope"}]}, mcp))
    assert bad.components == []
    assert 'channels[0]: server "nope" is not an MCP server of this plugin' in bad.import_errors
    extra = _imp(_plugin_dir(tmp_path / "ex", {"name": "ex", "channels": [{"server": "telegram", "x": 1}]}, mcp))
    assert 'channels[0]: unknown key "x"' in extra.import_errors and extra.components == []


def test_shell_form_hook_with_user_config_refused(tmp_path):
    hooks = {"hooks": {"Stop": [{"hooks": [
        {"type": "command", "command": "echo ${user_config.TOKEN}"},
        {"type": "command", "command": "echo ok"}]}]}}
    p = _imp(_plugin_dir(tmp_path, {"name": "p"}, {"hooks/hooks.json": hooks}))
    assert [c.payload["command"] for c in p.components if c.kind == "hook"] == ["echo ok"]
    assert "${user_config.TOKEN} is not allowed in a shell-form hook command (Stop)" in p.import_errors


def test_exec_form_hook_args_allowed(tmp_path):
    hooks = {"hooks": {"Stop": [{"hooks": [
        {"type": "command", "command": "python", "args": ["x.py", "${user_config.TOKEN}"]}]}]}}
    p = _imp(_plugin_dir(tmp_path, {"name": "p"}, {"hooks/hooks.json": hooks}))
    hook = next(c for c in p.components if c.kind == "hook")
    assert hook.payload["user_config_refs"] == ["TOKEN"]


def test_monitor_command_refused(tmp_path):
    p = _imp(_plugin_dir(tmp_path, {"name": "p"}, {"monitors/monitors.json": [
        {"name": "m", "command": "tail ${user_config.LOG}", "description": "d"}]}))
    assert not [c for c in p.components if c.kind == "monitor"]
    assert "${user_config.LOG} is not allowed in a monitor command (m)" in p.import_errors


def test_headers_helper_refused(tmp_path):
    p = _imp(_plugin_dir(tmp_path, {"name": "p"}, {".mcp.json": {"mcpServers": {"api": {
        "type": "http", "url": "https://x.example/mcp", "headersHelper": "get-token ${user_config.T}"}}}}))
    assert not [c for c in p.components if c.kind == "mcp_server"]
    assert "${user_config.T} is not allowed in headersHelper (api)" in p.import_errors


def test_plugin_without_pr4_keys_is_unchanged(tmp_path):
    p = _imp(_plugin_dir(tmp_path, {"name": "p"}, {"skills/s/SKILL.md": SKILL}))
    assert (p.default_enabled, p.dependencies, p.user_config_schema, p.settings) == (True, [], {}, {})


def test_dependency_names_must_be_safe_ids(tmp_path):
    p = _imp(_plugin_dir(tmp_path, {"name": "p", "dependencies": [
        "../evil", "a/b", "ok@m", {"name": "x", "marketplace": "../m"}, "\x1b[31mred"]}))
    assert [d.label() for d in p.dependencies] == ["ok@m"]
    assert sum(e.startswith("dependencies entry is invalid") for e in p.import_errors) == 4
    assert not any("\x1b" in e for e in p.import_errors)


def test_invalid_channels_and_dependencies_do_not_raise_on_odd_types(tmp_path):
    p = _imp(_plugin_dir(tmp_path, {"name": "p", "dependencies": "x", "channels": "y", "userConfig": [1]}))
    assert "dependencies must be an array" in p.import_errors
    assert "channels must be an array" in p.import_errors
    assert p.components == []


def test_dependency_version_charset_cap_and_dedupe(tmp_path):
    deps = [{"name": "a", "version": "\x1b[31m^1"}, {"name": "b", "version": "^1.2 || ~2"}, "b", "b",
            *({"name": f"d{i}"} for i in range(80))]
    p = _imp(_plugin_dir(tmp_path, {"name": "p", "dependencies": deps}))
    names = [d.name for d in p.dependencies]
    assert "a" not in names and names.count("b") == 1 and len(names) == 61
    assert p.dependencies[0].version == "^1.2 || ~2"
    assert any(e.startswith("dependencies entry is invalid") for e in p.import_errors)
    assert "dependencies has more than 64 entries; the rest are ignored" in p.import_errors


def test_long_names_and_many_channels_keep_notes_small(tmp_path):
    big = "x" * 5000
    p = _imp(_plugin_dir(tmp_path, {"name": "p", "settings": {"agent": big},
                                    "channels": [{"server": big[:1000]}] * 500},
                         {".mcp.json": {"mcpServers": {"api": {"command": "node"}}}}))
    assert len(p.import_errors) <= 25 and max(len(e) for e in p.import_errors) < 300
    assert "channels has more than 20 entries" in p.import_errors


def test_dropped_components_clear_agent_and_dependencies(tmp_path):
    p = _imp(_plugin_dir(tmp_path, {"name": "p", "userConfig": {"K": {**OPT, "secret": 1}},
                                    "dependencies": ["dep"], "settings": {"agent": "a"}},
                         {"agents/a.md": "---\nname: a\ndescription: d\n---\nhi\n"}))
    assert p.components == [] and p.dependencies == [] and "agent" not in p.settings


def test_too_many_options_note_is_not_strict(tmp_path):
    uc = {f"K{i}": OPT for i in range(80)}
    p = _imp(_plugin_dir(tmp_path, {"name": "p", "userConfig": uc}, {"skills/s/SKILL.md": SKILL}))
    assert any("more than" in e for e in p.import_errors) and p.components


def test_headers_helper_note_sanitizes_server_name(tmp_path):
    srv = {"a\x1b[31mb": {"type": "http", "url": "https://x.example", "headersHelper": "${user_config.K}"}}
    p = _imp(_plugin_dir(tmp_path, {"name": "p", "userConfig": {"K": OPT}}, {".mcp.json": {"mcpServers": srv}}))
    note = next(e for e in p.import_errors if "headersHelper" in e)
    assert "\x1b" not in note


def test_option_overflow_note_is_benign_but_a_bad_option_still_drops_components(tmp_path):
    many = {f"K{i}": OPT for i in range(70)}
    p = _imp(_plugin_dir(tmp_path, {"name": "p", "userConfig": many}, {"skills/s/SKILL.md": SKILL}))
    assert any(c.kind == "skill" for c in p.components) and any("the rest are ignored" in e for e in p.import_errors)
    bad = {"A": {"type": "nope"}, **many}
    q = _imp(_plugin_dir(tmp_path / "q", {"name": "q", "userConfig": bad}, {"skills/s/SKILL.md": SKILL}))
    assert not q.components


def test_invalid_dependency_note_is_truncated_before_it_is_built():
    from ziro.plugins.models import parse_dependencies

    huge = {"name": "x" * 5000, "version": ["y"] * 5000}
    _, errors = parse_dependencies([huge, "z" * 5000])
    assert errors and all(len(e) < 140 for e in errors)


def test_import_notes_are_capped_with_a_closing_line():
    from ziro.plugins.models import MAX_NOTES, Plugin, add_note, cap_notes

    notes = cap_notes([f"n{i}" for i in range(MAX_NOTES + 50)])
    assert len(notes) == MAX_NOTES and notes[-1] == "51 more notes not shown" and notes[0] == "n0"
    p = Plugin(id="m/p", name="p", import_errors=notes)
    add_note(p, "late")
    assert len(p.import_errors) == MAX_NOTES and "late" not in p.import_errors
