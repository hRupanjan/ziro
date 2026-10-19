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
