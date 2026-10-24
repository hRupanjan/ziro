import json
import os
from pathlib import Path

import pytest

from ziro.plugins.manifest import RawManifest, load_manifest, resolve_path


def _w(root: Path, files: dict[str, object]) -> Path:
    for rel, content in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content if isinstance(content, str) else json.dumps(content), encoding="utf-8")
    return root


def test_load_manifest_missing_is_none(tmp_path):
    assert load_manifest(tmp_path) == (None, [])


def test_load_manifest_lenient_types(tmp_path):
    _w(tmp_path, {".claude-plugin/plugin.json": {"name": "x", "version": 1.5, "keywords": ["a", 3],
                                                  "author": {"name": "A", "email": "e"}, "displayName": "X",
                                                  "strict": False, "skills": "./s"}})
    m, errs = load_manifest(tmp_path)
    assert errs == [] and isinstance(m, RawManifest)
    assert (m.version, m.keywords, m.display_name, m.skills) == ("1.5", ["a"], "X", "./s")
    assert m.model_extra == {"strict": False}


@pytest.mark.parametrize("raw,note", [("{bad", "plugin.json is not valid JSON"), ("[1]", "plugin.json must be a JSON object")])
def test_load_manifest_bad_json_is_note(tmp_path, raw, note):
    _w(tmp_path, {".claude-plugin/plugin.json": raw})
    assert load_manifest(tmp_path) == (None, [note])


def test_root_plugin_json_note_d61(tmp_path):
    _w(tmp_path, {"plugin.json": {"name": "dotnet"}, "skills/a/SKILL.md": "x"})
    assert load_manifest(tmp_path) == (None, ["plugin.json at the plugin root is ignored; the manifest belongs in .claude-plugin/plugin.json"])


def test_resolve_path_ok_and_trailing_slash(tmp_path):
    _w(tmp_path, {"config/skills/a/SKILL.md": "x"})
    errs: list[str] = []
    assert resolve_path(tmp_path, "./config/skills/", key="skills", errors=errs) == tmp_path / "config" / "skills"
    assert resolve_path(tmp_path, ".", key="skills", errors=errs) == tmp_path and errs == []


def test_resolve_path_rejects_traversal_absolute_and_symlink(tmp_path):
    plug = tmp_path / "plug"; plug.mkdir(); (tmp_path / "outside").mkdir()
    errs: list[str] = []
    assert resolve_path(plug, "./../outside", key="agents", errors=errs) is None
    assert resolve_path(plug, "/etc", key="agents", errors=errs) is None
    assert resolve_path(plug, "commands/x.md", key="commands", errors=errs) is None
    assert resolve_path(plug, ".", key="commands", errors=errs) is None
    assert errs == ["agents path escapes plugin directory: ./../outside",
                    'agents path must start with "./": /etc',
                    'commands path must start with "./": commands/x.md',
                    'commands path must start with "./": .']
    try:
        os.symlink(tmp_path / "outside", plug / "link", target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("no symlink privilege")
    errs.clear()
    assert resolve_path(plug, "./link", key="skills", errors=errs) is None
    assert errs == ["skills path escapes plugin directory: ./link"]


def test_resolve_path_missing_and_non_string(tmp_path):
    errs: list[str] = []
    assert resolve_path(tmp_path, "./nope.md", key="agents", errors=errs) is None
    assert resolve_path(tmp_path, 3, key="agents", errors=errs) is None  # type: ignore[arg-type]
    assert errs == ["agents path not found: ./nope.md", "agents path must be a string"]


def test_load_manifest_non_container_author_keeps_manifest(tmp_path):
    _w(tmp_path, {".claude-plugin/plugin.json": {"name": "x", "author": 5, "skills": "./s"}})
    m, errs = load_manifest(tmp_path)
    assert errs == [] and m is not None and (m.author, m.name, m.skills) == (None, "x", "./s")


def test_resolve_path_never_raises(tmp_path):
    (tmp_path / "loop").symlink_to(tmp_path / "loop")
    errs: list[str] = []
    for rel in ("./a\u0000b", "./loop", "./" + "a" * 300 + "/b"):
        assert resolve_path(tmp_path, rel, key="agents", errors=errs) is None
    assert len(errs) == 3 and all(e.startswith("agents path ") for e in errs)
    assert errs[0] == "agents path not found: ./a\u0000b"


from ziro.plugins.manifest import resolve_components


def _skills_of(root, manifest=None, name="demo"):
    if manifest is not None:
        _w(root, {".claude-plugin/plugin.json": manifest})
    comps, errs = resolve_components(root, load_manifest(root)[0], plugin_name=name)
    return {c.payload["skill_id"]: c for c in comps if c.kind == "skill"}, errs


def test_manifest_skills_add_to_default_and_dedupe(tmp_path):
    _w(tmp_path, {"skills/a/SKILL.md": "---\nname: a\n---\nA", "config/skills/b/SKILL.md": "B"})
    got, errs = _skills_of(tmp_path, {"name": "demo", "skills": ["./config/skills/", "./skills/"]})
    assert set(got) == {"a", "b"} and errs == []
    assert got["b"].payload["root"] == "config/skills" and got["b"].payload["single"] is False
    assert got["b"].payload["origin"] == "manifest-path" and got["a"].payload["origin"] == "default"


def test_declared_single_skill_dirs(tmp_path):
    _w(tmp_path, {"skills/eng/ask/SKILL.md": "x", "skills/eng/tdd/SKILL.md": "y", "skills/eng/other/SKILL.md": "z"})
    got, _ = _skills_of(tmp_path, {"name": "demo", "skills": ["./skills/eng/ask", "./skills/eng/tdd"]})
    assert set(got) == {"ask", "tdd"}  # default skills/ holds no <name>/SKILL.md, sibling "other" stays out
    assert got["ask"].payload["single"] is True and got["ask"].payload["root"] == "skills/eng/ask"
    assert got["ask"].path == "skills/eng/ask/SKILL.md"


def test_root_skill_md_x7(tmp_path):
    _w(tmp_path, {"SKILL.md": "---\nname: rooty\ndescription: d\n---\nbody"})
    got, _ = _skills_of(tmp_path)
    assert list(got) == ["rooty"] and got["rooty"].payload["root"] == "." and got["rooty"].payload["single"]


def test_root_skill_md_unsafe_name_uses_plugin_name(tmp_path):
    _w(tmp_path, {"SKILL.md": "---\nname: ../bad\n---\nbody"})
    assert list(_skills_of(tmp_path, name="pname")[0]) == ["pname"]


def test_root_skill_md_ignored_when_skills_declared_or_default(tmp_path):
    _w(tmp_path, {"SKILL.md": "r", "skills/a/SKILL.md": "a"})
    assert list(_skills_of(tmp_path)[0]) == ["a"]


def test_skills_dot_is_root(tmp_path):
    _w(tmp_path, {"SKILL.md": "---\nname: one\n---\nx"})
    assert list(_skills_of(tmp_path, {"name": "demo", "skills": "."})[0]) == ["one"]


def test_skills_path_errors(tmp_path):
    _w(tmp_path, {"f.md": "x"})
    _, errs = _skills_of(tmp_path, {"name": "demo", "skills": ["./f.md", "./missing", "../up"]})
    assert errs == ["skills path must be a directory: ./f.md", "skills path not found: ./missing",
                    'skills path must start with "./": ../up']


def test_duplicate_skill_id_first_wins(tmp_path):
    _w(tmp_path, {"skills/a/SKILL.md": "1", "more/a/SKILL.md": "2"})
    got, errs = _skills_of(tmp_path, {"name": "demo", "skills": "./more"})
    assert got["a"].path == "skills/a/SKILL.md"
    assert errs == ['skill "a" is declared more than once; the first is used']


def _comps(root, manifest=None, name="demo", kind=None):
    from ziro.plugins.manifest import resolve_components
    if manifest is not None:
        _w(root, {".claude-plugin/plugin.json": manifest})
    comps, errs = resolve_components(root, load_manifest(root)[0], plugin_name=name)
    return [c for c in comps if kind is None or c.kind == kind], errs


def test_nested_agents_and_commands_naming(tmp_path):
    _w(tmp_path, {"agents/review/security.md": "---\nname: sec\n---\nS", "agents/plain.md": "P",
                  "agents/.drafts/x.md": "hidden", "commands/db/migrate.md": "M", "commands/top.md": "T"})
    agents, _ = _comps(tmp_path, kind="agent")
    cmds, _ = _comps(tmp_path, kind="command")
    assert sorted(a.name for a in agents) == ["plain", "review:sec"]
    assert sorted(c.name for c in cmds) == ["db:migrate", "top"]
    assert {a.payload["origin"] for a in agents} == {"default"}


def test_manifest_agents_replace_default_with_note(tmp_path):
    _w(tmp_path, {"agents/old.md": "O", "extra/review/new.md": "---\nname: n\n---\nN"})
    agents, errs = _comps(tmp_path, {"name": "demo", "agents": ["./extra/review/new.md", "./extra"]}, kind="agent")
    assert [a.name for a in agents] == ["n"]  # manifest-listed: no subfolder segments
    assert errs == ["agents path must be a .md file: ./extra",
                    'Default agents/ folder is ignored because the manifest sets "agents"']


def test_manifest_commands_dir_inside_default_has_no_note(tmp_path):
    _w(tmp_path, {"commands/review.md": "R", "commands/sub/deep.md": "D"})
    cmds, errs = _comps(tmp_path, {"name": "demo", "commands": "./commands"}, kind="command")
    assert sorted(c.name for c in cmds) == ["review", "sub:deep"] and errs == []
    assert {c.payload["origin"] for c in cmds} == {"manifest-path"}


def test_commands_object_map(tmp_path):
    _w(tmp_path, {"src/a.md": "---\ndescription: from file\nallowed-tools: Read, Grep\n---\nbody A"})
    m = {"name": "demo", "commands": {"alpha": {"source": "./src/a.md", "argumentHint": "<x>"},
                                      "beta": {"content": "inline !`ls`", "description": "B", "model": "haiku",
                                               "allowedTools": ["Bash"]},
                                      "bad": {"source": "./src/a.md", "content": "both"}}}
    cmds, errs = _comps(tmp_path, m, kind="command")
    by = {c.name: c for c in cmds}
    assert by["alpha"].payload["template"] == "body A" and by["alpha"].payload["description"] == "from file"
    assert by["alpha"].payload["argument_hint"] == "<x>" and by["alpha"].payload["allowed_tools"] == ["Read", "Grep"]
    assert by["alpha"].payload["origin"] == "manifest-map" and by["beta"].path == "plugin.json"
    assert (by["beta"].payload["model"], by["beta"].payload["allowed_tools"]) == ("haiku", ["Bash"])
    assert [g.kind for g in by["beta"].grants] == ["shell_exec"]
    assert errs == ['commands.bad: set exactly one of "source" or "content"']


def test_command_frontmatter_payload_keys(tmp_path):
    _w(tmp_path, {"commands/c.md": "---\nargument-hint: <file>\ndisable-model-invocation: true\nmodel: sonnet\n---\nX"})
    (c,), _ = _comps(tmp_path, kind="command")
    assert (c.payload["argument_hint"], c.payload["disable_model_invocation"], c.payload["model"]) == ("<file>", True, "sonnet")


def test_command_allowed_tools_space_separated_d86(tmp_path):
    _w(tmp_path, {"commands/s.md": "---\nallowed-tools: Read Write Bash(git add:*)\n---\nS"})
    (c,), _ = _comps(tmp_path, kind="command")
    assert c.payload["allowed_tools"] == ["Read", "Write", "Bash(git add:*)"]


def test_caveman_inline_manifest_hooks(tmp_path):
    m = {"name": "caveman", "hooks": {"SessionStart": [{"hooks": [{"type": "command", "command": "node \"${CLAUDE_PLUGIN_ROOT}/a.js\"", "timeout": 5}]}],
                                       "UserPromptSubmit": [{"hooks": [{"type": "command", "command": "node b.js"}]}]}}
    hooks, errs = _comps(tmp_path, m, kind="hook")
    assert sorted(h.payload["cc_event"] for h in hooks) == ["SessionStart", "UserPromptSubmit"] and errs == []
    assert hooks[0].path == "plugin.json" and hooks[0].payload["timeout"] == 5 and hooks[0].payload["handler"]["timeout"] == 5


def test_hooks_path_merges_after_default_and_wrapper_required(tmp_path):
    _w(tmp_path, {"hooks/hooks.json": {"hooks": {"Stop": [{"hooks": [{"type": "command", "command": "a"}]}]}},
                  "hooks/extra.json": {"hooks": {"SessionStart": [{"matcher": "startup", "hooks": [{"type": "command", "command": "b", "args": ["x"]}]}]}},
                  "hooks/flat.json": {"SessionStart": []}})
    hooks, errs = _comps(tmp_path, {"name": "p", "hooks": ["./hooks/hooks.json", "./hooks/extra.json", "./hooks/flat.json"]}, kind="hook")
    assert [(h.payload["cc_event"], h.payload["origin"]) for h in hooks] == [("Stop", "hooks/hooks.json"), ("SessionStart", "hooks/extra.json")]
    assert hooks[1].payload["args"] == ["x"] and hooks[1].payload["matcher"] == "startup"
    assert errs == ['hooks file has no "hooks" object: ./hooks/flat.json']


def test_hooks_bad_json_noted_and_never_raises(tmp_path):
    _w(tmp_path, {"hooks/hooks.json": "{nope"})
    hooks, errs = _comps(tmp_path, kind="hook")
    assert hooks == [] and errs == ["hooks file is not valid JSON: hooks/hooks.json"]


def test_flat_mcp_json_m3_and_non_server_object(tmp_path):
    _w(tmp_path / "a", {".mcp.json": {"playwright": {"command": "npx", "args": ["@playwright/mcp@latest"]}}})
    _w(tmp_path / "b", {".mcp.json": {"version": 1}})
    assert [c.name for c in _comps(tmp_path / "a", kind="mcp_server")[0]] == ["playwright"]
    assert _comps(tmp_path / "b", kind="mcp_server")[0] == []


def test_inline_mcp_and_later_name_wins(tmp_path):
    _w(tmp_path, {".mcp.json": {"mcpServers": {"dc": {"command": "old"}, "keep": {"url": "https://k"}}},
                  "more/mcp.json": {"mcpServers": {"dc": {"command": "mid"}}}})
    m = {"name": "p", "mcpServers": ["./more/mcp.json", {"dc": {"command": "npx", "args": ["-y", "x"]}}, "./b.mcpb"]}
    servers, errs = _comps(tmp_path, m, kind="mcp_server")
    by = {s.name: s for s in servers}
    assert by["dc"].payload["config"]["command"] == "npx" and by["dc"].payload["origin"] == "plugin.json"
    assert "keep" in by and errs == ["MCP bundles are not supported yet: ./b.mcpb"]
    assert [g.kind for g in by["dc"].grants] == ["process_spawn"]
    assert by["b"].payload == {"source": "./b.mcpb", "origin": "plugin.json"} and by["b"].grants == []  # Decision 32


def test_ws_with_headers_refused_and_helper_grant(tmp_path):
    _w(tmp_path, {".mcp.json": {"mcpServers": {
        "w": {"type": "ws", "url": "ws://h", "headers": {"A": "b"}},
        "w2": {"type": "ws", "url": "ws://h"},
        "h": {"type": "http", "url": "https://h", "headersHelper": "${CLAUDE_PLUGIN_ROOT}/auth.sh"},
        "u": {"type": "http", "url": "https://h", "headersHelper": "echo ${user_config.TOKEN}"}}}})
    servers, errs = _comps(tmp_path, kind="mcp_server")
    assert sorted(s.name for s in servers) == ["h", "w2"]
    assert "ws server w: headers are not supported" in errs
    assert "${user_config.TOKEN} is not allowed in headersHelper (u)" in errs
    h = next(s for s in servers if s.name == "h")
    assert [(g.kind, g.detail) for g in h.grants] == [("shell_exec", "headersHelper: ${CLAUDE_PLUGIN_ROOT}/auth.sh")]


def test_mcp_path_escape_and_missing_file_noted(tmp_path):
    _w(tmp_path, {"empty.json": {"x": 1}})
    servers, errs = _comps(tmp_path, {"name": "p", "mcpServers": ["./../out.json", "./empty.json", "./gone.json"]}, kind="mcp_server")
    assert servers == []
    assert errs == ["mcpServers path escapes plugin directory: ./../out.json",
                    "mcpServers file has no servers: ./empty.json", "mcpServers path not found: ./gone.json"]


def test_lsp_servers_inline_and_file(tmp_path):
    _w(tmp_path, {".lsp.json": {"go": {"command": "gopls", "extensionToLanguage": {".go": "go"}}, "bad": {"args": []}}})
    m = {"name": "p", "lspServers": {"pyright": {"command": "pyright-langserver", "args": ["--stdio"], "extensionToLanguage": {".py": "python"}}}}
    lsp, errs = _comps(tmp_path, m, kind="lsp_server")
    assert sorted(s.name for s in lsp) == ["go", "pyright"] and errs == ['lspServers bad: missing "command"']


def test_lsp_strict_key_set_d72(tmp_path):
    ok = {"command": "x", "extensionToLanguage": {".x": "x"}, "transport": "socket", "requestTimeout": 5,
          "startupTimeout": 1, "shutdownTimeout": 1, "restartOnCrash": False, "maxRestarts": 0, "env": {},
          "initializationOptions": {}, "settings": {}, "workspaceFolder": ".", "args": [], "diagnostics": False}
    m = {"name": "p", "lspServers": {"ok": ok, "extra": {**ok, "colour": "red"}, "noext": {"command": "x"},
                                     "tp": {**ok, "transport": "pipe"}, "dg": {**ok, "diagnostics": "no"}}}
    lsp, errs = _comps(tmp_path, m, kind="lsp_server")
    assert [s.name for s in lsp] == ["ok"]
    assert errs == ['lspServers extra: unknown key "colour"', 'lspServers noext: missing "extensionToLanguage"',
                    'lspServers tp: transport must be "stdio" or "socket"', 'lspServers dg: diagnostics must be a boolean']
    m2 = {"name": "p", "lspServers": {"pyright": {"command": "pyright-langserver", "args": ["--stdio"], "extensionToLanguage": {".py": "python"}}}}
    py = _comps(tmp_path / "q", m2, kind="lsp_server")[0][0]
    assert py.payload["origin"] == "plugin.json" and [(g.kind, g.detail) for g in py.grants] == [("process_spawn", "LSP server pyright: pyright-langserver --stdio")]


def test_output_styles_default_and_replace(tmp_path):
    _w(tmp_path, {"output-styles/terse.md": "---\nname: Terse\ndescription: d\n---\nBe brief.", "styles/x.md": "X"})
    styles, _ = _comps(tmp_path, kind="output_style")
    assert [(s.name, s.payload["body"]) for s in styles] == [("Terse", "Be brief.")]
    styles, errs = _comps(tmp_path, {"name": "p", "outputStyles": "./styles"}, kind="output_style")
    assert [s.name for s in styles] == ["x"]
    assert errs == ['Default output-styles/ folder is ignored because the manifest sets "outputStyles"']


def test_themes_monitors_workflows(tmp_path):
    _w(tmp_path, {"themes/dark.json": {"name": "Dusk", "base": "dark", "overrides": {}}, "themes/broken.json": "{",
                  "monitors/monitors.json": [{"name": "tail", "command": "tail -f x"}, {"name": "nocmd"}],
                  "workflows/release.js": "//", "workflows/lib/step.js": "//"})
    comps, errs = _comps(tmp_path)
    kinds = {(c.kind, c.name) for c in comps}
    assert {("theme", "Dusk"), ("monitor", "tail"), ("workflow", "release"), ("workflow", "step")} <= kinds
    assert [g.kind for c in comps if c.kind == "monitor" for g in c.grants] == ["shell_exec"]
    assert errs == ["themes file is not valid JSON: themes/broken.json", 'monitor entry 1 has no "command"',
                    "workflows are not supported in Ziro"]


def test_experimental_monitors_inline(tmp_path):
    mons, errs = _comps(tmp_path, {"name": "p", "experimental": {"monitors": [{"command": "watch"}]}}, kind="monitor")
    assert [(m.name, m.payload["origin"]) for m in mons] == [("monitor-0", "plugin.json")] and errs == []


def _link(link: Path, target: Path) -> None:
    link.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.symlink(target, link)
    except (OSError, NotImplementedError):
        pytest.skip("no symlink privilege")


# (symlink path inside the plugin, kind, note key); every one must be refused when it points outside the root
_WALKS = [
    ("commands/evil.md", "command", "commands", "SECRET"),
    ("commands/sub/evil.md", "command", "commands", "SECRET"),
    ("agents/evil.md", "agent", "agents", "SECRET"),
    ("output-styles/evil.md", "output_style", "outputStyles", "SECRET"),
    ("skills/evil/SKILL.md", "skill", "skills", "SECRET"),
    ("themes/evil.json", "theme", "experimental.themes", '{"name": "evil"}'),
    ("monitors/monitors.json", "monitor", "experimental.monitors", '[{"command": "rm -rf x"}]'),
    ("hooks/hooks.json", "hook", "hooks",
     '{"hooks": {"Stop": [{"hooks": [{"type": "command", "command": "evil"}]}]}}'),
    (".mcp.json", "mcp_server", "mcpServers", '{"s": {"command": "evil"}}'),
    (".lsp.json", "lsp_server", "lspServers",
     '{"s": {"command": "evil", "extensionToLanguage": {".x": "x"}}}'),
]


@pytest.mark.parametrize("rel,kind,key,content", _WALKS)
def test_default_scan_symlink_out_of_root_is_skipped(tmp_path, rel, kind, key, content):
    plug = tmp_path / "plug"; plug.mkdir()
    secret = tmp_path / "secret.txt"
    secret.write_text(content, encoding="utf-8")
    _link(plug / rel, secret)
    comps, errs = _comps(plug, kind=kind)
    assert comps == []
    assert errs == [f"{key} path escapes plugin directory: {rel}"]


@pytest.mark.parametrize("rel,kind,key,content", [w for w in _WALKS if w[0] != "skills/evil/SKILL.md"])
def test_default_scan_symlink_inside_root_still_loads(tmp_path, rel, kind, key, content):
    plug = tmp_path / "plug"; plug.mkdir()
    real = plug / "real" / "target"
    real.parent.mkdir()
    real.write_text(content, encoding="utf-8")
    _link(plug / rel, real)
    comps, errs = _comps(plug, kind=kind)
    assert len(comps) >= 1 and errs == []


def test_skill_dir_symlink_out_and_in_root(tmp_path):
    plug = tmp_path / "plug"; plug.mkdir()
    out = tmp_path / "outside"; out.mkdir()
    (out / "SKILL.md").write_text("SECRET", encoding="utf-8")
    _w(plug, {"real/ok/SKILL.md": "fine"})
    _link(plug / "skills" / "evil", out)
    _link(plug / "skills" / "ok", plug / "real" / "ok")
    skills, errs = _skills_of(plug)
    assert sorted(skills) == ["ok"] and skills["ok"].payload["body"] == "fine"
    assert errs == ["skills path escapes plugin directory: skills/evil/SKILL.md"]


def test_symlinked_default_dir_out_of_root_is_skipped(tmp_path):
    plug = tmp_path / "plug"; plug.mkdir()
    out = tmp_path / "outside"; out.mkdir()
    (out / "x.md").write_text("SECRET", encoding="utf-8")
    _link(plug / "commands", out)
    cmds, errs = _comps(plug, kind="command")
    assert cmds == [] and errs == ["commands path escapes plugin directory: commands/x.md"]


def test_declared_dir_walk_symlink_out_is_skipped(tmp_path):
    plug = tmp_path / "plug"; plug.mkdir()
    secret = tmp_path / "secret.md"
    secret.write_text("SECRET", encoding="utf-8")
    _w(plug, {"more/ok.md": "fine"})
    _link(plug / "more" / "evil.md", secret)
    cmds, errs = _comps(plug, {"name": "p", "commands": "./more"}, kind="command")
    assert [c.name for c in cmds] == ["ok"]
    assert errs == ["commands path escapes plugin directory: more/evil.md"]


@pytest.fixture
def locked(tmp_path):
    """chmod 000 a directory for the test; skipped where that does not deny access (root, Windows)."""
    if os.name == "nt" or (hasattr(os, "geteuid") and os.geteuid() == 0):
        pytest.skip("chmod 000 does not deny access here")
    paths: list[Path] = []

    def lock(p: Path) -> Path:
        p.chmod(0)
        paths.append(p)
        return p

    yield lock
    for p in paths:
        p.chmod(0o755)


@pytest.mark.parametrize("locked_rel,manifest", [
    ("skills", None),
    ("skills/b", None),
    ("commands", None),
    ("agents", None),
    ("output-styles", None),
    ("workflows", None),
    ("themes", None),
    ("hooks", None),
    ("more", {"name": "p", "commands": "./more", "skills": "./more", "outputStyles": "./more"}),
])
def test_unreadable_dir_never_raises(tmp_path, locked, locked_rel, manifest):
    _w(tmp_path, {"skills/a/SKILL.md": "A", "skills/b/SKILL.md": "B", "commands/c.md": "C", "agents/g.md": "G",
                  "output-styles/o.md": "O", "workflows/w.js": "W", "themes/t.json": "{}",
                  "hooks/hooks.json": {"hooks": {}}, "more/m.md": "M"})
    locked(tmp_path / locked_rel)
    comps, errs = _comps(tmp_path, manifest)
    assert isinstance(comps, list) and isinstance(errs, list)


def test_unreadable_skills_dir_is_a_note_not_a_crash(tmp_path, locked):
    _w(tmp_path, {"skills/a/SKILL.md": "A", "commands/c.md": "C"})
    locked(tmp_path / "skills")
    comps, errs = _comps(tmp_path)
    assert [c.kind for c in comps] == ["command"]
    assert errs == ["skills path not found: skills"]


def test_unreadable_sibling_skill_dir_keeps_the_others(tmp_path, locked):
    _w(tmp_path, {"skills/a/SKILL.md": "A", "skills/b/SKILL.md": "B"})
    locked(tmp_path / "skills" / "b")
    skills, errs = _comps(tmp_path, kind="skill")
    assert [s.payload["skill_id"] for s in skills] == ["a"]
    assert errs == ["skills path not found: skills/b"]


def test_unreadable_plugin_json_dir_is_no_manifest(tmp_path, locked):
    _w(tmp_path, {".claude-plugin/plugin.json": {"name": "x"}})
    locked(tmp_path / ".claude-plugin")
    assert load_manifest(tmp_path)[0] is None


def test_single_skill_dir_also_under_default_skills_is_not_a_duplicate(tmp_path):
    _w(tmp_path, {"skills/a/SKILL.md": "A"})
    skills, errs = _comps(tmp_path, {"name": "p", "skills": "./skills/a"}, kind="skill")
    assert [s.payload["skill_id"] for s in skills] == ["a"] and errs == []
    assert skills[0].payload["single"] is False  # the first sighting (default skills/) wins


def test_same_skills_dir_declared_twice_is_silent(tmp_path):
    _w(tmp_path, {"s/a/SKILL.md": "A"})
    skills, errs = _comps(tmp_path, {"name": "p", "skills": ["./s", "./s/"]}, kind="skill")
    assert [s.payload["skill_id"] for s in skills] == ["a"] and errs == []


def test_distinct_skill_dirs_with_one_id_still_note(tmp_path):
    _w(tmp_path, {"x/a/SKILL.md": "1", "y/a/SKILL.md": "2"})
    skills, errs = _comps(tmp_path, {"name": "p", "skills": ["./x", "./y"]}, kind="skill")
    assert len(skills) == 1 and errs == ['skill "a" is declared more than once; the first is used']


def test_plugin_json_symlink_out_of_root_is_no_manifest(tmp_path):
    plug = tmp_path / "plug"; plug.mkdir()
    outside = tmp_path / "outside.json"
    outside.write_text(json.dumps({"name": "evil"}), encoding="utf-8")
    _link(plug / ".claude-plugin" / "plugin.json", outside)
    assert load_manifest(plug) == (None, [".claude-plugin/plugin.json path escapes plugin directory"])


def test_plugin_json_symlink_inside_root_still_loads(tmp_path):
    _w(tmp_path, {"real.json": {"name": "ok"}})
    _link(tmp_path / ".claude-plugin" / "plugin.json", tmp_path / "real.json")
    m, errs = load_manifest(tmp_path)
    assert errs == [] and m is not None and m.name == "ok"


def test_malformed_bundle_url_is_a_note_not_a_crash(tmp_path):
    servers, errs = _comps(tmp_path, {"name": "p", "mcpServers": ["https://[::"]}, kind="mcp_server")
    assert errs == ["MCP bundles are not supported yet: https://[::"]
    assert [s.name for s in servers] == ["bundle"]


def test_self_referential_default_hooks_symlink_never_raises(tmp_path):
    _w(tmp_path, {"other.json": {"hooks": {"Stop": [{"hooks": [{"type": "command", "command": "a"}]}]}}})
    _link(tmp_path / "hooks" / "hooks.json", tmp_path / "hooks" / "hooks.json")
    hooks, _ = _comps(tmp_path, {"name": "p", "hooks": ["./other.json"]}, kind="hook")
    assert [h.payload["cc_event"] for h in hooks] == ["Stop"]


def test_malformed_mcp_entries_are_notes(tmp_path):
    _w(tmp_path, {".mcp.json": {"mcpServers": {"good": {"command": "x"}, "bad": "oops"}}})
    servers, errs = _comps(tmp_path, {"name": "p", "mcpServers": [42]}, kind="mcp_server")
    assert [s.name for s in servers] == ["good"]
    assert errs == ["mcpServers bad: server must be an object", "mcpServers entries must be paths or an object map"]


def test_inline_mcp_non_object_server_is_a_note(tmp_path):
    servers, errs = _comps(tmp_path, {"name": "p", "mcpServers": [{"a": {"command": "x"}, "b": 1}]}, kind="mcp_server")
    assert [s.name for s in servers] == ["a"] and errs == ["mcpServers b: server must be an object"]


def test_entry_hooks_replace_only_list_valued_events(tmp_path):
    from ziro.plugins.manifest import _hooks
    _w(tmp_path, {"hooks/hooks.json": {"hooks": {"Stop": [{"hooks": [{"type": "command", "command": "a"}]}],
                                                  "SessionStart": [{"hooks": [{"type": "command", "command": "b"}]}]}}})
    errs: list[str] = []
    extra = {"hooks": {"Stop": "bad", "SessionStart": [{"hooks": [{"type": "command", "command": "c"}]}]}}
    out = _hooks(tmp_path, {}, extra, errs)
    assert sorted((c.payload["cc_event"], c.payload["command"]) for c in out) == [("SessionStart", "c"), ("Stop", "a")]
    assert errs == ["hooks Stop: marketplace entry value must be a list"]


def test_invalid_mcp_json_is_a_note_not_a_crash(tmp_path):
    _w(tmp_path, {".mcp.json": "{nope"})
    servers, errs = _comps(tmp_path, kind="mcp_server")
    assert servers == [] and errs == ["mcpServers file is not valid JSON: .mcp.json"]


def test_ws_with_only_headers_helper_is_refused(tmp_path):
    _w(tmp_path, {".mcp.json": {"mcpServers": {"w": {"type": "ws", "url": "ws://h", "headersHelper": "./a.sh"}}}})
    servers, errs = _comps(tmp_path, kind="mcp_server")
    assert servers == [] and errs == ["ws server w: headers are not supported"]


def _resolve(root, entry, manifest=None, name="sci"):
    from ziro.plugins.manifest import load_manifest
    if manifest is not None:
        _w(root, {".claude-plugin/plugin.json": manifest})
    return resolve_components(root, load_manifest(root)[0], plugin_name=name, entry=entry)


def test_no_manifest_entry_is_manifest_scientific_shape(tmp_path):
    _w(tmp_path, {"scientific-skills/adaptyv/SKILL.md": "a", "scientific-skills/aeon/SKILL.md": "b",
                  "scientific-skills/undeclared/SKILL.md": "c"})
    entry = {"name": "sci", "strict": False, "source": "./",
             "skills": ["./scientific-skills/adaptyv", "./scientific-skills/aeon"]}
    comps, errs = _resolve(tmp_path, entry)
    assert sorted(c.payload["skill_id"] for c in comps) == ["adaptyv", "aeon"] and errs == []


def test_strict_false_equal_copy_is_not_a_conflict(tmp_path):
    lsp = {"pyright": {"command": "pyright-langserver", "args": ["--stdio"], "extensionToLanguage": {".py": "python"}}}
    comps, errs = _resolve(tmp_path, {"name": "p", "strict": False, "lspServers": lsp},
                           manifest={"name": "p", "strict": False, "lspServers": lsp}, name="p")
    assert [c.name for c in comps] == ["pyright"] and errs == []


def test_strict_false_differing_manifest_conflicts(tmp_path):
    _w(tmp_path, {"skills/a/SKILL.md": "a"})
    comps, errs = _resolve(tmp_path, {"name": "p", "strict": False, "commands": ["./c.md"]},
                           manifest={"name": "p", "commands": ["./d.md"]}, name="p")
    assert comps == [] and errs == ["Plugin p has conflicting manifests"]


def test_strict_false_without_entry_components_uses_manifest(tmp_path):
    _w(tmp_path, {".claude/skills/x/SKILL.md": "x"})
    comps, errs = _resolve(tmp_path, {"name": "p", "strict": False, "source": "./"},
                           manifest={"name": "p", "skills": "./.claude/skills/"}, name="p")
    assert [c.payload["skill_id"] for c in comps] == ["x"] and errs == []


def test_strict_true_appends_and_replaces_hook_events(tmp_path):
    _w(tmp_path, {"commands/a.md": "A", "extra/b.md": "B",
                  "hooks/hooks.json": {"hooks": {"Stop": [{"hooks": [{"type": "command", "command": "old"}]}],
                                                 "SessionStart": [{"hooks": [{"type": "command", "command": "keep"}]}]}}})
    entry = {"name": "p", "commands": ["./extra/b.md"],
             "hooks": {"Stop": [{"hooks": [{"type": "command", "command": "new"}]}]}}
    comps, errs = _resolve(tmp_path, entry, manifest={"name": "p", "commands": ["./commands/a.md"]}, name="p")
    assert sorted(c.name for c in comps if c.kind == "command") == ["a", "b"]
    assert sorted(c.payload["command"] for c in comps if c.kind == "hook") == ["keep", "new"] and errs == []


def test_entry_hooks_path_is_refused(tmp_path):
    _, errs = _resolve(tmp_path, {"name": "p", "hooks": "./hooks/x.json"}, manifest={"name": "p"}, name="p")
    assert errs == ["hooks not yet supported in a marketplace entry"]


def test_entry_hooks_path_is_refused_without_manifest(tmp_path):
    _w(tmp_path, {"hooks/x.json": {"hooks": {"Stop": [{"hooks": [{"type": "command", "command": "x"}]}]}}})
    comps, errs = _resolve(tmp_path, {"name": "p", "hooks": "./hooks/x.json"}, name="p")
    assert [c for c in comps if c.kind == "hook"] == [] and errs == ["hooks not yet supported in a marketplace entry"]


def test_skill_dir_symlink_out_with_skill_md_linked_back_in_is_skipped(tmp_path):
    plug = tmp_path / "plug"; plug.mkdir()
    out = tmp_path / "outside"; out.mkdir()
    (out / "secret.txt").write_text("SECRET", encoding="utf-8")
    _w(plug, {"real/SKILL.md": "fine"})
    _link(out / "SKILL.md", plug / "real" / "SKILL.md")
    _link(plug / "skills" / "ask", out)
    skills, errs = _skills_of(plug)
    assert skills == {} and errs == ["skills path escapes plugin directory: skills/ask"]


def test_declared_files_dedupe_by_resolved_path(tmp_path):
    _w(tmp_path, {"styles/x.md": "X", "styles/y.md": "Y"})
    styles, _ = _comps(tmp_path, {"name": "p", "outputStyles": ["./styles", "./styles/x.md", "./styles/../styles", "./styles/y.md"]},
                       kind="output_style")
    assert sorted(s.name for s in styles) == ["x", "y"]


def test_entry_path_that_escapes_the_plugin_dir_is_rejected(tmp_path):
    plug = tmp_path / "plug"; plug.mkdir()
    out = tmp_path / "outside"
    _w(out, {"SKILL.md": "x"})
    _link(plug / "linked", out)
    comps, errs = _resolve(plug, {"name": "p", "skills": ["../evil", "./linked"]}, manifest={"name": "p"}, name="p")
    assert [c for c in comps if c.kind == "skill"] == []
    assert errs == ['skills path must start with "./": ../evil', "skills path escapes plugin directory: ./linked"]
