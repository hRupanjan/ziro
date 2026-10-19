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
