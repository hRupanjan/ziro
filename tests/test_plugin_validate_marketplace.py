import json
from pathlib import Path

import pytest

from ziro.plugins.validate import validate_marketplace

OWNER = {"name": "o"}


def _market(tmp_path: Path, data: dict | str, plugins: dict[str, dict] | None = None) -> tuple[Path, Path]:
    d = tmp_path / "m"
    (d / ".claude-plugin").mkdir(parents=True)
    f = d / ".claude-plugin" / "marketplace.json"
    f.write_text(data if isinstance(data, str) else json.dumps(data), encoding="utf-8")
    for rel, manifest in (plugins or {}).items():
        (d / rel / ".claude-plugin").mkdir(parents=True, exist_ok=True)
        (d / rel / ".claude-plugin" / "plugin.json").write_text(json.dumps(manifest), encoding="utf-8")
    return f, d


def _v(tmp_path, data, plugins=None):
    f, d = _market(tmp_path, data, plugins)
    return validate_marketplace(f, market_dir=d)


def test_clean_marketplace_passes(tmp_path):
    r = _v(tmp_path, {"name": "m", "owner": OWNER, "plugins": [{"name": "a", "source": "./plugins/a"}]},
           {"plugins/a": {"name": "a", "version": "1.0.0"}})
    assert (r.kind, r.name, r.errors, r.warnings) == ("marketplace", "m", [], [])


def test_bad_json(tmp_path):
    r = _v(tmp_path, "{oops")
    assert r.result() == "failed" and r.errors[0].startswith("marketplace.json is not valid JSON: ")
    assert " at line 1 column " in r.errors[0]


def test_required_fields(tmp_path):
    r = _v(tmp_path, {"owner": "me", "plugins": {}})
    assert r.errors == ['marketplace.json: missing required field "name"',
                        'marketplace.json: "owner" must be an object with a "name"',
                        'marketplace.json: "plugins" must be a list']


def test_entry_rules(tmp_path):
    r = _v(tmp_path, {"name": "m", "owner": OWNER, "id": "x", "plugins": [
        {"source": "./a"},
        {"name": "b"},
        {"name": "c", "source": "../evil"},
        {"name": "d", "source": {"source": "git-subdir", "url": "https://x/y.git", "path": "a/../../b"}},
        {"name": "e", "source": {"source": "ftp", "url": "ftp://x"}},
        {"name": "claude-x", "source": {"source": "github", "repo": "o/r"}},
        {"name": "f", "source": "https://github.com/o/f.git"},
        {"name": "f", "source": "https://github.com/o/f2.git"},
    ]})
    assert r.errors == [
        'plugins[0]: missing required field "name"',
        'plugins[1]: missing required field "source"',
        'plugins[2] "c": source must not contain ".."',
        'plugins[3] "d": source must not contain ".."',
        'plugins[4] "e": unknown source type "ftp"',
        'Plugin name "claude-x" is reserved: it passes as one of Anthropic\'s own',
        'Duplicate plugin name "f" in marketplace.json',
    ]
    assert r.warnings == ['Unknown top-level field "id" in marketplace.json']


def test_missing_local_source_is_warning(tmp_path):
    r = _v(tmp_path, {"name": "m", "owner": OWNER, "plugins": [{"name": "a", "source": "./plugins/a"}]})
    assert r.errors == [] and any("path not found" in w for w in r.warnings)


def test_version_mismatch_exact_string(tmp_path):
    r = _v(tmp_path, {"name": "m", "owner": OWNER,
                      "plugins": [{"name": "a", "source": "./plugins/a", "version": "1.0.0"}]},
           {"plugins/a": {"name": "a", "version": "1.1.0"}})
    assert r.warnings == ['Entry declares version "1.0.0" but plugins/a/.claude-plugin/plugin.json says "1.1.0"']


def test_root_source_version_mismatch(tmp_path):
    r = _v(tmp_path, {"name": "m", "owner": OWNER, "plugins": [{"name": "a", "source": "./", "version": "2"}]},
           {".": {"name": "a", "version": "3"}})
    assert r.warnings == ['Entry declares version "2" but .claude-plugin/plugin.json says "3"']


def test_renames_chain(tmp_path):
    r = _v(tmp_path, {"name": "m", "owner": OWNER,
                      "plugins": [{"name": "a", "source": "https://x/a.git"}],
                      "renames": {"old": "mid", "mid": "a", "gone": None,
                                  "loop1": "loop2", "loop2": "loop1", "dangling": "nope", "bad": 3}})
    assert sorted(r.errors) == sorted([
        "renames.loop1: chain does not resolve", "renames.loop2: chain does not resolve",
        "renames.dangling: chain does not resolve", "renames.bad: chain does not resolve"])
    assert _v(tmp_path / "x", {"name": "m", "owner": OWNER, "plugins": [], "renames": []}).errors == [
        "renames must be an object"]


def test_official_marketplace_name_is_not_reserved(tmp_path):
    r = _v(tmp_path, {"name": "claude-plugins-official", "owner": OWNER, "plugins": []})
    assert r.result() == "passed"


# --- hostile input: reported errors, never a crash, nothing outside the tree is read -------------

def test_escaping_source_is_an_error(tmp_path):
    r = _v(tmp_path, {"name": "m", "owner": OWNER, "plugins": [{"name": "a", "source": "./../x"}]})
    assert r.errors == ['plugins[0] "a": source must not contain ".."']


def test_symlinked_source_out_of_tree_is_reported_not_followed(tmp_path):
    outside = tmp_path / "outside"
    (outside / ".claude-plugin").mkdir(parents=True)
    (outside / ".claude-plugin" / "plugin.json").write_text(json.dumps({"name": "a", "version": "9"}), encoding="utf-8")
    f, d = _market(tmp_path, {"name": "m", "owner": OWNER,
                              "plugins": [{"name": "a", "source": "./link", "version": "1"}]})
    (d / "link").symlink_to(outside, target_is_directory=True)
    r = validate_marketplace(f, market_dir=d)
    assert any("escapes" in e for e in r.errors)
    assert not any("Entry declares version" in w for w in r.warnings)  # the outside manifest was never read


def test_deeply_nested_json_is_an_error_not_a_crash(tmp_path):
    r = _v(tmp_path, "[" * 100000 + "]" * 100000)
    assert r.result() == "failed" and len(r.errors) == 1


def test_huge_file_is_refused(tmp_path):
    f, d = _market(tmp_path, {"name": "m", "owner": OWNER, "plugins": []})
    from ziro.plugins.marketplace import MAX_MARKETPLACE_JSON_BYTES  # the runtime reader's cap

    f.write_text('{"name": "' + "a" * MAX_MARKETPLACE_JSON_BYTES + '"}', encoding="utf-8")
    r = validate_marketplace(f, market_dir=d)
    assert r.result() == "failed" and "larger than" in r.errors[0]


def test_non_utf8_is_an_error(tmp_path):
    f, d = _market(tmp_path, {"name": "m"})
    f.write_bytes(b'{"name": "\xff\xfe"}')
    r = validate_marketplace(f, market_dir=d)
    assert r.result() == "failed" and len(r.errors) == 1


def test_duplicate_json_keys_do_not_crash(tmp_path):
    r = _v(tmp_path, '{"name": "m", "name": "n", "owner": {"name": "o"}, "plugins": []}')
    assert r.errors == [] and r.name == "n"


def test_huge_plugins_array_and_long_strings_are_bounded(tmp_path):
    entries = [{"name": f"p{i}", "source": "https://x/a.git"} for i in range(20000)]
    entries.append({"name": "z" * 100000, "source": "q" * 100000})
    r = _v(tmp_path, {"name": "m", "owner": OWNER, "plugins": entries})
    assert r.result() in ("passed_with_warnings", "failed")
    assert all(len(f.message) < 1000 for f in r.findings)  # plugin-provided strings are clipped in messages


def test_non_string_fields_do_not_crash(tmp_path):
    r = _v(tmp_path, {"name": 5, "owner": {"name": 3}, "plugins": [
        {"name": 1, "source": 2}, {"name": "a", "source": {"source": 7, "path": 3}},
        {"name": "b", "source": ["x"]}, "str", None, {"name": "c", "source": "./a", "version": 1}]})
    assert r.result() == "failed"


def test_source_is_never_fetched(tmp_path, monkeypatch):
    import socket

    def boom(*a, **k):
        raise AssertionError("network")
    monkeypatch.setattr(socket, "socket", boom)
    monkeypatch.setattr(socket, "getaddrinfo", boom)
    r = _v(tmp_path, {"name": "m", "owner": OWNER, "plugins": [
        {"name": "a", "source": "https://example.com/a.git"},
        {"name": "b", "source": {"source": "github", "repo": "o/r"}}]})
    assert r.errors == []


def _codex_market(tmp_path: Path, data: dict) -> tuple[Path, Path]:
    d = tmp_path / "codex"
    (d / ".agents" / "plugins").mkdir(parents=True)
    f = d / ".agents" / "plugins" / "marketplace.json"
    f.write_text(json.dumps(data), encoding="utf-8")
    return f, d


def test_a_codex_marketplace_without_an_owner_is_a_warning_not_an_error(tmp_path):
    """Acceptance (real plugins): `.agents/plugins/marketplace.json` is the Codex format, which has no
    `owner`; Claude Code never reads it and Ziro's own loader accepts it, so it must not fail a plugin."""
    f, d = _codex_market(tmp_path, {"name": "dev", "plugins": [{"name": "p", "source": {"source": "local", "path": "./"}}]})
    r = validate_marketplace(f, market_dir=d)
    assert r.errors == []
    assert 'marketplace.json: "owner" should be an object with a "name" (this .agents/plugins file is not read by Claude Code)' in r.warnings


def test_a_claude_marketplace_without_an_owner_is_still_an_error(tmp_path):
    r = _v(tmp_path, {"name": "m", "plugins": []})
    assert 'marketplace.json: "owner" must be an object with a "name"' in r.errors


@pytest.mark.parametrize("path", ["./", ".", ""])
def test_a_local_object_source_at_the_marketplace_root_is_not_a_warning(tmp_path, path):
    """Acceptance (real plugins): `{"source": "local", "path": "./"}` is the marketplace dir itself, as the
    string form `"./"` already was."""
    r = _v(tmp_path, {"name": "m", "owner": OWNER, "plugins": [
        {"name": "p", "source": {"source": "local", "path": path}}]})
    assert r.errors == [] and r.warnings == []
