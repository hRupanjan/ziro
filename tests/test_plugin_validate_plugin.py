import json
from pathlib import Path

from ziro.plugins.user_config import parse_user_config
from ziro.plugins.validate import (CLAUDE_MD_AT_ROOT, NO_MANIFEST, PLUGIN_JSON_AT_ROOT,
                                   classify_import_note, validate_plugin_dir)

GOOD = {"name": "good-plugin", "version": "1.0.0", "description": "d", "author": {"name": "a"}}


def _plugin(tmp_path: Path, manifest: dict | str | None, files: dict[str, str] | None = None) -> Path:
    d = tmp_path / "good-plugin"
    (d / "skills" / "s").mkdir(parents=True)
    (d / "skills" / "s" / "SKILL.md").write_text("---\nname: s\ndescription: d\n---\nbody\n", encoding="utf-8")
    if manifest is not None:
        (d / ".claude-plugin").mkdir()
        text = manifest if isinstance(manifest, str) else json.dumps(manifest)
        (d / ".claude-plugin" / "plugin.json").write_text(text, encoding="utf-8")
    for rel, text in (files or {}).items():
        f = d / rel
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(text, encoding="utf-8")
    return d


def test_clean_plugin_passes(tmp_path):
    r = validate_plugin_dir(_plugin(tmp_path, GOOD))
    assert (r.kind, r.name, r.errors, r.warnings, r.result()) == ("plugin", "good-plugin", [], [], "passed")


def test_unknown_top_level_field_warns(tmp_path):
    r = validate_plugin_dir(_plugin(tmp_path, {**GOOD, "strict": True, "category": "x"}))
    assert r.warnings == ['Unknown top-level field "category" in plugin.json',
                          'Unknown top-level field "strict" in plugin.json']


def test_missing_version_description_author_warn(tmp_path):
    r = validate_plugin_dir(_plugin(tmp_path, {"name": "good-plugin"}))
    assert r.warnings == ['plugin.json has no "version"', 'plugin.json has no "description"',
                          'plugin.json has no "author"']
    assert r.result() == "passed_with_warnings"


def test_missing_name_is_error(tmp_path):
    r = validate_plugin_dir(_plugin(tmp_path, {"version": "1.0.0", "description": "d", "author": "a"}))
    assert 'plugin.json: missing required field "name"' in r.errors


def test_no_manifest_is_a_note_and_named_after_dir(tmp_path):
    r = validate_plugin_dir(_plugin(tmp_path, None))
    assert (r.notes[:1], r.name, r.result()) == ([NO_MANIFEST], "good-plugin", "passed")


def test_root_plugin_json_is_d61_warning(tmp_path):
    r = validate_plugin_dir(_plugin(tmp_path, None, {"plugin.json": json.dumps(GOOD)}))
    assert r.warnings.count(PLUGIN_JSON_AT_ROOT) == 1   # importer and validator dedupe


def test_root_claude_md_warns(tmp_path):
    r = validate_plugin_dir(_plugin(tmp_path, GOOD, {"CLAUDE.md": "# ctx\n"}))
    assert r.warnings == [CLAUDE_MD_AT_ROOT]


def test_declared_path_not_found_is_error(tmp_path):
    r = validate_plugin_dir(_plugin(tmp_path, {**GOOD, "commands": "./missing"}))
    assert "commands path not found: ./missing" in r.errors and r.result() == "failed"


def test_escaping_path_is_error(tmp_path):
    r = validate_plugin_dir(_plugin(tmp_path, {**GOOD, "agents": ["./../x.md"]}))
    assert any("path escapes plugin directory" in e for e in r.errors)


def test_path_without_dot_slash_is_error(tmp_path):
    # PR 1 drops a manifest path that does not start with "./", so the validator reports an error
    r = validate_plugin_dir(_plugin(tmp_path, {**GOOD, "agents": ["../x.md"]}))
    assert 'agents path must start with "./": ../x.md' in r.errors


def test_reserved_manifest_name_fails(tmp_path):
    r = validate_plugin_dir(_plugin(tmp_path, {**GOOD, "name": "claude-mem"}))
    assert 'Plugin name "claude-mem" is reserved: it passes as one of Anthropic\'s own' in r.errors


def test_invalid_manifest_json_is_error_not_crash(tmp_path):
    r = validate_plugin_dir(_plugin(tmp_path, "{not json"))
    assert r.result() == "failed" and r.errors


def test_user_config_parse_errors_are_errors(tmp_path):
    uc = {"K": {"type": "string", "title": "t", "description": "d", "bogus": 1}}
    _, uerrs = parse_user_config(uc)
    assert uerrs  # PR 4 U1: an unknown option key is an import error
    r = validate_plugin_dir(_plugin(tmp_path, {**GOOD, "userConfig": uc}))
    assert set(uerrs) <= set(r.errors)


def test_cc_install_dir_is_imported_as_claude_code(tmp_path, monkeypatch):
    import ziro.plugins.validate as V
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "cc"))
    seen: dict[str, object] = {}
    real = V.import_claude_code
    monkeypatch.setattr(V, "import_claude_code", lambda d, **kw: (seen.update(kw), real(d, **kw))[1])
    validate_plugin_dir(_plugin(tmp_path / "cc" / "plugins" / "cache", GOOD))
    assert seen["origin"] == "claude-code"
    validate_plugin_dir(_plugin(tmp_path / "elsewhere", GOOD))
    assert seen["origin"] == "marketplace"


def test_missing_dir(tmp_path):
    r = validate_plugin_dir(tmp_path / "nope")
    assert r.errors == [f"{(tmp_path / 'nope').as_posix()} does not exist"]


def test_classification_table():
    assert classify_import_note("commands path not found: ./x", from_manifest=False) == "error"
    assert classify_import_note('agents path must start with "./": x', from_manifest=False) == "error"
    assert classify_import_note('Default commands/ folder is ignored because the manifest sets "commands"',
                                from_manifest=False) == "warning"
    assert classify_import_note(PLUGIN_JSON_AT_ROOT, from_manifest=True) == "warning"
    assert classify_import_note("hook event Setup is not supported in Ziro", from_manifest=False) == "note"
    assert classify_import_note("anything else", from_manifest=True) == "error"


# --- hostile input: the validator is a pure analysis and never raises ---------------------------------

def test_oversized_manifest_is_an_error_and_never_parsed(tmp_path):
    d = _plugin(tmp_path, None)
    (d / ".claude-plugin").mkdir()
    (d / ".claude-plugin" / "plugin.json").write_text('{"name": "' + "a" * (2 * 1024 * 1024) + '"}', encoding="utf-8")
    r = validate_plugin_dir(d)
    assert r.result() == "failed" and any("larger than" in e for e in r.errors)


def test_deeply_nested_manifest_is_an_error_not_a_crash(tmp_path):
    d = _plugin(tmp_path, '{"name": "good-plugin", "x": ' + "[" * 100_000 + "]" * 100_000 + "}")
    r = validate_plugin_dir(d)
    assert r.result() == "failed" and r.errors


def test_import_that_raises_becomes_a_reported_error(tmp_path, monkeypatch):
    import ziro.plugins.validate as V

    def boom(*a, **k):
        raise RecursionError("deep")

    monkeypatch.setattr(V, "import_claude_code", boom)
    r = validate_plugin_dir(_plugin(tmp_path, GOOD))
    assert r.errors == ["Import failed: RecursionError: deep"]


def test_manifest_symlink_out_of_the_tree_is_reported_not_read(tmp_path):
    secret = tmp_path / "outside.json"
    secret.write_text(json.dumps({**GOOD, "name": "from-outside"}), encoding="utf-8")
    d = _plugin(tmp_path, None)
    (d / ".claude-plugin").mkdir()
    (d / ".claude-plugin" / "plugin.json").symlink_to(secret)
    r = validate_plugin_dir(d)
    assert r.name == "good-plugin" and any("escapes plugin directory" in e for e in r.errors)


def test_a_file_is_not_a_plugin_dir(tmp_path):
    f = tmp_path / "f.txt"
    f.write_text("x", encoding="utf-8")
    assert validate_plugin_dir(f).errors == [f"{f.as_posix()} is not a plugin or marketplace directory"]
