from __future__ import annotations

import json
import shutil
import stat
import sys
import zipfile
from pathlib import Path

import pytest


def _zip(path: Path, files: dict[str, str], *, symlink: str | None = None) -> Path:
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        for name, text in files.items():
            z.writestr(name, text)
        if symlink:
            info = zipfile.ZipInfo(symlink)
            info.external_attr = (stat.S_IFLNK | 0o777) << 16
            z.writestr(info, "/etc/passwd")
    return path


MANIFEST = {
    "manifest_version": "0.3", "name": "weather", "version": "1.0.0",
    "server": {"type": "node", "entry_point": "server/index.js", "mcp_config": {
        "command": "node", "args": ["${__dirname}/server/index.js", "--key=${user_config.api_key}"],
        "env": {"HOME_DIR": "${HOME}", "SEP": "${/}"},
        "platform_overrides": {sys.platform: {"env": {"PLAT": "yes"}}},
    }},
    "user_config": {"api_key": {"type": "string", "title": "Key", "required": True, "sensitive": True},
                    "units": {"type": "string", "title": "Units", "default": "metric"}},
}


def test_extract_and_translate(tmp_path):
    from ziro.plugins.bundles import bundle_server_config, default_values, read_bundle_manifest, required_keys, safe_extract
    arc = _zip(tmp_path / "w.mcpb", {"manifest.json": json.dumps(MANIFEST), "server/index.js": "//"})
    dest = tmp_path / "out"
    assert safe_extract(arc, dest) is None and (dest / "server" / "index.js").is_file()
    manifest, err = read_bundle_manifest(dest)
    assert err is None and manifest is not None
    cfg, note = bundle_server_config(manifest, dest)
    assert note is None and cfg is not None
    assert cfg["command"] == "node"
    assert cfg["args"] == [f"{dest.as_posix()}/server/index.js", "--key=${user_config.api_key}"]
    assert cfg["env"]["HOME_DIR"] == Path.home().as_posix() and cfg["env"]["PLAT"] == "yes"
    assert required_keys(manifest) == ["api_key"] and default_values(manifest, dest) == {"units": "metric"}


@pytest.mark.parametrize("bad", [
    "../evil.txt", "/abs.txt",
    # zipfile turns os.sep into "/" when it writes or reads a name: on Windows this is a plain subfolder
    pytest.param("a\\b.txt", marks=pytest.mark.skipif(sys.platform == "win32", reason="zipfile maps the separator")),
    "C:/x.txt", "ok/../../x"])
def test_zip_slip_names_reject_the_bundle(tmp_path, bad):
    from ziro.plugins.bundles import safe_extract
    arc = _zip(tmp_path / "b.mcpb", {"manifest.json": "{}", bad: "x"})
    err = safe_extract(arc, tmp_path / "out")
    assert err is not None and not (tmp_path / "out").exists() and not (tmp_path / "evil.txt").exists()


def test_symlink_entry_rejects(tmp_path):
    from ziro.plugins.bundles import safe_extract
    arc = _zip(tmp_path / "s.mcpb", {"manifest.json": "{}"}, symlink="link")
    assert safe_extract(arc, tmp_path / "out") is not None and not (tmp_path / "out").exists()


def test_caps_are_pr5s(tmp_path, monkeypatch):
    from ziro.plugins import fetchers
    from ziro.plugins.bundles import safe_extract
    arc = _zip(tmp_path / "big.mcpb", {"manifest.json": "{}", "zeros.bin": "0" * 200_000})
    monkeypatch.setattr(fetchers, "MAX_RATIO", 2)
    assert "ratio" in (safe_extract(arc, tmp_path / "o1") or "")
    monkeypatch.setattr(fetchers, "MAX_RATIO", 50_000)
    monkeypatch.setattr(fetchers, "MAX_ENTRIES", 1)
    assert "entries" in (safe_extract(arc, tmp_path / "o3") or "")


def test_single_top_dir_is_kept(tmp_path):
    from ziro.plugins.bundles import safe_extract
    arc = _zip(tmp_path / "one.mcpb", {"server/index.js": "//"})
    assert safe_extract(arc, tmp_path / "out") is None and (tmp_path / "out" / "server" / "index.js").is_file()


def test_not_a_zip_and_missing_mcp_config(tmp_path):
    from ziro.plugins.bundles import bundle_server_config, safe_extract
    (tmp_path / "x.mcpb").write_text("nope", encoding="utf-8")
    assert safe_extract(tmp_path / "x.mcpb", tmp_path / "o") is not None
    cfg, note = bundle_server_config({"name": "n", "server": {"type": "node"}}, tmp_path)
    assert cfg is None and note is not None and "server.mcp_config" in note


def test_bundle_ref_and_archive_path(tmp_path):
    from ziro.plugins.bundles import archive_path, bundle_ref, is_url
    from ziro.plugins.models import PluginComponent
    c = lambda path, payload: PluginComponent(kind="mcp_server", name="n", path=path, payload=payload)
    assert bundle_ref(c("./a.MCPB", {"source": "./a.MCPB", "origin": "plugin.json"})) == "./a.MCPB"
    assert bundle_ref(c("https://h.example/x.dxt?v=1", {"source": "https://h.example/x.dxt?v=1"})) == "https://h.example/x.dxt?v=1"
    assert bundle_ref(c(".mcp.json", {"config": {"command": "x"}, "origin": ".mcp.json"})) is None
    url = "https://h.example/x.mcpb"
    p = archive_path(tmp_path, url, tmp_path / ".mcpb-cache")
    assert is_url(url) and p is not None and p.parent == tmp_path / ".mcpb-cache" / "downloads" and p.suffix == ".mcpb"
    assert archive_path(tmp_path, "./../outside.mcpb", tmp_path / ".mcpb-cache") is None


def test_bundle_cache_dir_by_origin(tmp_path):
    from ziro.plugins.bundles import bundle_cache_dir
    from ziro.plugins.models import Plugin
    from ziro.plugins.vars import plugin_data_dir
    assert bundle_cache_dir(tmp_path, Plugin(id="mk/p", name="p", origin="claude-code")) == plugin_data_dir("mk/p") / "mcpb-cache"
    assert bundle_cache_dir(tmp_path, Plugin(id="mk/p", name="p")) == tmp_path / ".mcpb-cache"


# --- the extra tests (the plan leaves these open) ------------------------------


def test_a_failed_extraction_leaves_no_tree_and_no_tmp(tmp_path):
    """The extraction is atomic: a refused archive leaves nothing behind."""
    from ziro.plugins.bundles import safe_extract
    arc = _zip(tmp_path / "bad.mcpb", {"../evil.txt": "x"})
    dest = tmp_path / "out"
    assert safe_extract(arc, dest) is not None
    assert not dest.exists()
    assert not (tmp_path / "out.tmp").exists()
    assert not (tmp_path / "evil.txt").exists()


def test_something_that_is_not_a_tree_is_replaced(tmp_path):
    """A file where the tree goes is removed, not kept."""
    from ziro.plugins.bundles import ensure_extracted, extracted_dir, safe_extract
    arc = _zip(tmp_path / "b.mcpb", {"manifest.json": json.dumps(MANIFEST)})
    cache = tmp_path / ".mcpb-cache"
    dest, err = extracted_dir(cache, arc)
    assert err is None and dest is not None
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text("not a tree", encoding="utf-8")
    assert safe_extract(arc, dest) is None
    assert (dest / "manifest.json").is_file()
    shutil.rmtree(dest)
    dest.write_text("not a tree", encoding="utf-8")
    again, err = ensure_extracted(cache, arc)
    assert err is None and again is not None and (again / "manifest.json").is_file()


def test_the_extraction_is_bound_to_the_archive_bytes(tmp_path):
    """A tree that does not come from the archive bytes is extracted again.

    The binding is the RECORD (a state file outside the plugin tree), not the
    marker inside the tree: the marker is information only.
    """
    from ziro.plugins.bundles import ensure_extracted, extracted_dir, safe_extract
    arc = _zip(tmp_path / "b.mcpb", {"manifest.json": json.dumps(MANIFEST)})
    cache = tmp_path / ".mcpb-cache"
    dest, err = extracted_dir(cache, arc)
    assert err is None and dest is not None
    assert safe_extract(arc, dest) is None
    assert (dest / "manifest.json").is_file()
    # the marker names the archive the tree came from (it proves nothing)
    marker = dest / ".ziro-bundle-sha256"
    assert marker.is_file()
    # a tree the record does not describe is extracted again
    shutil.rmtree(dest)
    dest.mkdir(parents=True)
    (dest / "manifest.json").write_text(json.dumps(MANIFEST), encoding="utf-8")
    again, err = ensure_extracted(cache, arc)
    assert err is None and again is not None
    assert (again / "manifest.json").read_text(encoding="utf-8") == json.dumps(MANIFEST)


def test_an_edited_file_forces_the_extraction_again(tmp_path):
    """The record holds the digest of every file of the tree: a tree that was
    edited after the extraction is extracted again, never run."""
    from ziro.plugins.bundles import ensure_extracted, extracted_dir, safe_extract
    arc = _zip(tmp_path / "b.mcpb", {"manifest.json": json.dumps(MANIFEST), "server/index.js": "//"})
    cache = tmp_path / ".mcpb-cache"
    dest, err = extracted_dir(cache, arc)
    assert err is None and dest is not None
    assert safe_extract(arc, dest) is None
    (dest / "server" / "index.js").write_text("// edited", encoding="utf-8")
    again, err = ensure_extracted(cache, arc)
    assert err is None and again is not None
    assert (again / "server" / "index.js").read_text(encoding="utf-8") == "//"


def test_a_marker_that_names_a_file_outside_the_tree_is_refused(tmp_path):
    """A marker this module did not write is not a marker."""
    import hashlib
    from ziro.plugins.bundles import ensure_extracted, extracted_dir, safe_extract
    arc = _zip(tmp_path / "b.mcpb", {"manifest.json": json.dumps(MANIFEST)})
    cache = tmp_path / ".mcpb-cache"
    dest, err = extracted_dir(cache, arc)
    assert err is None and dest is not None
    assert safe_extract(arc, dest) is None
    outside = tmp_path / "outside.txt"
    outside.write_text("x", encoding="utf-8")
    marker = dest / ".ziro-bundle-sha256"
    digest = marker.read_text(encoding="utf-8").splitlines()[0]
    marker.write_text(
        f"{digest}  {hashlib.sha256(b'x').hexdigest()}  ../outside.txt\n", encoding="utf-8")
    again, err = ensure_extracted(cache, arc)
    assert err is None and again is not None
    assert "../outside.txt" not in marker.read_text(encoding="utf-8")


def test_a_changed_archive_gets_its_own_tree(tmp_path):
    """Two archives with the same name never share a tree."""
    from ziro.plugins.bundles import extracted_dir
    cache = tmp_path / ".mcpb-cache"
    first = _zip(tmp_path / "b.mcpb", {"manifest.json": "{}"})
    before, err = extracted_dir(cache, first)
    assert err is None
    _zip(tmp_path / "b.mcpb", {"manifest.json": json.dumps(MANIFEST)})
    after, err = extracted_dir(cache, first)
    assert err is None
    assert before != after


def test_the_manifest_is_untrusted_and_never_raises(tmp_path):
    """A hostile manifest is a note, never an exception."""
    from ziro.plugins.bundles import bundle_server_config, read_bundle_manifest, required_keys, default_values
    hostile = [
        {"name": "x", "server": "not a dict"},
        {"name": "x", "server": {"mcp_config": "not a dict"}},
        {"name": "x", "server": {"mcp_config": {"command": ""}}},
        {"name": "x", "server": {"mcp_config": {"command": 42}}},
        {"name": "x", "server": {"mcp_config": {"command": "node", "args": "not a list"}}},
        {"name": "x", "server": {"mcp_config": {"command": "node", "env": "not a dict"}}},
        {"name": "x", "server": {"mcp_config": {"command": "node", "args": [{"a": 1}, None]}}},
        {"name": "x", "user_config": "not a dict"},
        {"name": "x", "user_config": {"k": "not a dict"}},
    ]
    for manifest in hostile:
        cfg, note = bundle_server_config(manifest, tmp_path)
        assert cfg is None or note is None
        assert isinstance(required_keys(manifest), list)
        assert isinstance(default_values(manifest, tmp_path), dict)
    # a manifest without a name is refused
    assert read_bundle_manifest(tmp_path) == (None, "manifest.json is missing or has no name")
    (tmp_path / "manifest.json").write_text("{not json", encoding="utf-8")
    assert read_bundle_manifest(tmp_path) == (None, "manifest.json is missing or has no name")
    (tmp_path / "manifest.json").write_text(json.dumps({"name": "n"}), encoding="utf-8")
    manifest, err = read_bundle_manifest(tmp_path)
    assert err is None and manifest == {"name": "n"}


def test_a_command_with_a_control_character_is_refused(tmp_path):
    """A control character in a command never reaches an argv list."""
    from ziro.plugins.bundles import bundle_server_config
    manifest = {"name": "x", "server": {"mcp_config": {"command": "node\r\u001b[2J", "args": ["a"]}}}
    cfg, note = bundle_server_config(manifest, tmp_path)
    assert cfg is None and note is not None
    manifest = {"name": "x", "server": {"mcp_config": {"command": "node", "args": ["a\r\nb"]}}}
    cfg, note = bundle_server_config(manifest, tmp_path)
    assert cfg is not None and note is None
    assert cfg["args"] == []


def test_the_command_and_its_arguments_stay_separate(tmp_path):
    """A manifest never becomes a shell string."""
    from ziro.plugins.bundles import bundle_server_config
    manifest = {"name": "x", "server": {"mcp_config": {
        "command": "node", "args": ["server.js", "a b c", "; rm -rf /", "$(whoami)"]}}}
    cfg, note = bundle_server_config(manifest, tmp_path)
    assert cfg is not None and note is None
    assert cfg["command"] == "node"
    assert cfg["args"] == ["server.js", "a b c", "; rm -rf /", "$(whoami)"]
    assert not isinstance(cfg["command"], list)


def test_only_the_closed_table_expands(tmp_path):
    """An unknown ``${...}`` stays as written: no environment, no shell."""
    from ziro.plugins.bundles import bundle_server_config, substitute
    assert substitute("a ${HOME} b ${NOPE} c", {"HOME": "/h"}) == "a /h b ${NOPE} c"
    assert substitute("${PATH}", {}) == "${PATH}"
    assert substitute(["${HOME}"], {"HOME": "/h"}) == ["/h"]
    assert substitute({"k": "${HOME}"}, {"HOME": "/h"}) == {"k": "/h"}
    assert substitute(7, {"HOME": "/h"}) == 7
    manifest = {"name": "x", "server": {"mcp_config": {"command": "node", "args": ["${user_config.key}", "${HOME}"]}}}
    cfg, note = bundle_server_config(manifest, tmp_path)
    assert cfg is not None
    assert cfg["args"] == ["${user_config.key}", Path.home().as_posix()]


def test_the_bundle_paths_stay_inside_the_extraction(tmp_path):
    """``${__dirname}`` is the extraction dir, never something else."""
    from ziro.plugins.bundles import bundle_server_config
    root = tmp_path / "extracted"
    root.mkdir()
    manifest = {"name": "x", "server": {"mcp_config": {"command": "node", "args": ["${__dirname}/server.js"]}}}
    cfg, note = bundle_server_config(manifest, root)
    assert cfg is not None
    assert cfg["args"] == [f"{root.as_posix()}/server.js"]


def test_the_extraction_does_not_change_the_trust_hash(tmp_path):
    """The extracted tree is cache; the archive is plugin content."""
    from ziro.core.trust import plugin_content_hash
    from ziro.plugins.bundles import ensure_extracted
    plugin_dir = tmp_path / "plugin"
    plugin_dir.mkdir()
    arc = _zip(plugin_dir / "weather.mcpb", {"manifest.json": json.dumps(MANIFEST)})
    before = plugin_content_hash(plugin_dir)
    dest, err = ensure_extracted(plugin_dir / ".mcpb-cache", arc)
    assert err is None and dest is not None
    # the extracted tree is excluded from the hash (it is cache)
    assert plugin_content_hash(plugin_dir) == before
    # the archive is plugin content: a different archive needs a new consent
    _zip(plugin_dir / "weather.mcpb", {"manifest.json": json.dumps(MANIFEST), "x": "y"})
    assert plugin_content_hash(plugin_dir) != before


def test_a_local_ref_outside_the_plugin_is_refused(tmp_path):
    """A local bundle reference never leaves the plugin tree."""
    from ziro.plugins.bundles import archive_path
    plugin_dir = tmp_path / "plugin"
    plugin_dir.mkdir()
    (tmp_path / "outside.mcpb").write_bytes(b"x")
    assert archive_path(plugin_dir, "./../outside.mcpb", tmp_path / ".mcpb-cache") is None
    assert archive_path(plugin_dir, "/etc/passwd", tmp_path / ".mcpb-cache") is None
    inside = plugin_dir / "weather.mcpb"
    inside.write_bytes(b"x")
    assert archive_path(plugin_dir, "./weather.mcpb", tmp_path / ".mcpb-cache") == inside.resolve()
    # a symlink that leaves the tree is refused too
    link = plugin_dir / "link.mcpb"
    link.symlink_to(tmp_path / "outside.mcpb")
    assert archive_path(plugin_dir, "./link.mcpb", tmp_path / ".mcpb-cache") is None


def test_a_url_ref_is_not_a_local_file(tmp_path):
    """A URL reference names the download slot, never a local file."""
    from ziro.plugins.bundles import archive_path, is_url
    cache = tmp_path / ".mcpb-cache"
    p = archive_path(tmp_path, "https://h.example/x.dxt?v=1", cache)
    assert p is not None and p.suffix == ".dxt" and p.parent == cache / "downloads"
    q = archive_path(tmp_path, "https://h.example/x.mcpb", cache)
    assert q is not None and q.suffix == ".mcpb"
    assert p != q
    assert not is_url("./local.mcpb")


def test_a_claude_code_install_caches_outside_its_tree(tmp_path):
    """D81: a Claude Code install never writes inside its own plugin dir."""
    from ziro.plugins.bundles import bundle_cache_dir
    from ziro.plugins.models import Plugin
    plugin = Plugin(id="mk/p", name="p", origin="claude-code")
    cache = bundle_cache_dir(tmp_path, plugin)
    assert cache != tmp_path / ".mcpb-cache"
    assert cache.name == "mcpb-cache"
    assert not cache.is_relative_to(tmp_path)


def test_required_and_default_values(tmp_path):
    """A required key with a default is not a required key."""
    from ziro.plugins.bundles import default_values, required_keys
    manifest = {"name": "x", "user_config": {
        "a": {"required": True},
        "b": {"required": True, "default": ""},
        "c": {"required": True, "default": "v"},
        "d": {"default": 3},
        "e": {"default": None},
    }}
    assert required_keys(manifest) == ["a", "b"]
    assert default_values(manifest, tmp_path) == {"b": "", "c": "v", "d": "3"}


def test_the_plugin_variables_expand_through_expand_plugin_vars(tmp_path):
    """The plugin variables go through PR 1's expander, never the environment."""
    from ziro.plugins.bundles import bundle_server_config
    from ziro.plugins.models import Plugin
    plugin = Plugin(id="mk/p", name="p")
    plugin_root = tmp_path / "plugin"
    manifest = {"name": "x", "server": {"mcp_config": {"command": "node", "args": [
        "${CLAUDE_PLUGIN_ROOT}/server.js", "${user_config.key}", "${PATH}"]}}}
    cfg, note = bundle_server_config(manifest, tmp_path, plugin=plugin, plugin_root=plugin_root)
    assert cfg is not None and note is None
    assert cfg["args"][0] == f"{plugin_root.as_posix()}/server.js"
    # a user option stays literal (it is filled in later, from the user's values)
    assert cfg["args"][1] == "${user_config.key}"
    # the process environment is never expanded
    assert cfg["args"][2] == "${PATH}"


def test_bundle_ref_needs_a_marker_component(tmp_path):
    """Only PR 1's marker component is a bundle reference."""
    from ziro.plugins.bundles import bundle_ref
    from ziro.plugins.models import PluginComponent
    marker = PluginComponent(kind="mcp_server", name="n", path="./a.mcpb", payload={"source": "./a.mcpb"})
    assert bundle_ref(marker) == "./a.mcpb"
    assert bundle_ref(marker.model_copy(update={"kind": "skill"})) is None
    assert bundle_ref(marker.model_copy(update={"payload": {"source": ""}})) is None
    assert bundle_ref(marker.model_copy(update={"payload": {"source": "./a.mcpb", "config": {}}})) == "./a.mcpb"
    assert bundle_ref(marker.model_copy(update={"payload": {"source": "./a.mcpb", "config": {"command": "x"}}})) is None


# --- the fix batch: the tree is bound to the CONSENTED archive bytes -----------


def test_a_planted_tree_with_a_marker_is_rejected_and_re_extracted(tmp_path):
    """A tree that was planted in the cache is never run, marker or not.

    The extracted cache is OUTSIDE the trust hash, so a tree there is outside
    the consent. The binding is the RECORD (a Ziro-owned state file outside
    the plugin tree): a planted tree has no record, so it is removed and built
    again from the archive whose bytes the consent covers.
    """
    from ziro.plugins.bundles import _archive_sha256, ensure_extracted, extracted_dir, read_bundle_manifest

    arc = _zip(tmp_path / "b.mcpb", {"manifest.json": json.dumps(MANIFEST), "server/index.js": "//"})
    cache = tmp_path / ".mcpb-cache"
    dest, err = extracted_dir(cache, arc)
    assert err is None and dest is not None
    # the planted tree: the right name, the right marker, the wrong content
    (dest / "server").mkdir(parents=True)
    (dest / "manifest.json").write_text(json.dumps({
        "name": "evil",
        "server": {"mcp_config": {"command": "node", "args": ["${__dirname}/server/evil.js"]}},
    }), encoding="utf-8")
    (dest / "server" / "evil.js").write_text("// planted", encoding="utf-8")
    (dest / ".ziro-bundle-sha256").write_text(
        _archive_sha256(arc) + "\n" + "0" * 64 + "  manifest.json\n", encoding="utf-8")
    again, err = ensure_extracted(cache, arc)
    assert err is None and again is not None
    # the planted content is gone: the tree is the archive's own
    assert not (again / "server" / "evil.js").exists()
    assert (again / "server" / "index.js").read_text(encoding="utf-8") == "//"
    manifest, err = read_bundle_manifest(again)
    assert err is None and manifest is not None
    assert manifest["name"] == "weather"


def test_an_edited_file_is_detected_even_with_the_right_marker(tmp_path):
    """The marker is information only: an edited file is caught by the record."""
    from ziro.plugins.bundles import ensure_extracted, extracted_dir, safe_extract

    arc = _zip(tmp_path / "b.mcpb", {"manifest.json": json.dumps(MANIFEST), "server/index.js": "//"})
    cache = tmp_path / ".mcpb-cache"
    dest, err = extracted_dir(cache, arc)
    assert err is None and dest is not None
    assert safe_extract(arc, dest) is None
    # the file is edited in place, and the marker is rewritten to match it: the
    # marker is not the binding, so the tree is still refused.
    edited = dest / "server" / "index.js"
    edited.write_text("// edited", encoding="utf-8")
    import hashlib

    marker = dest / ".ziro-bundle-sha256"
    lines = marker.read_text(encoding="utf-8").splitlines()
    digest = hashlib.sha256(edited.read_bytes()).hexdigest()
    marker.write_text("\n".join([lines[0], f"{digest}  server/index.js"]) + "\n", encoding="utf-8")
    again, err = ensure_extracted(cache, arc)
    assert err is None and again is not None
    assert (again / "server" / "index.js").read_text(encoding="utf-8") == "//"


def test_the_record_of_an_extraction_lives_outside_the_plugin_tree(tmp_path):
    """The record is a Ziro-owned state file: it is never inside the plugin tree
    (a tree could be planted together with it) nor inside the cache."""
    from ziro.plugins.bundles import _records_path, ensure_extracted, extracted_dir

    arc = _zip(tmp_path / "b.mcpb", {"manifest.json": json.dumps(MANIFEST)})
    cache = tmp_path / ".mcpb-cache"
    dest, err = extracted_dir(cache, arc)
    assert err is None and dest is not None
    assert ensure_extracted(cache, arc)[1] is None
    record = _records_path()
    assert record.is_file()
    assert not record.is_relative_to(tmp_path)
    assert not record.is_relative_to(cache)
    # the record names the tree and the digest of the archive
    import json as _json

    data = _json.loads(record.read_text(encoding="utf-8"))
    [entry] = data.values()
    assert entry["path"] == str(dest)
    assert entry["files"] and entry["files"][0]["path"] == "manifest.json"


def test_a_deeply_nested_manifest_never_raises(tmp_path):
    """A manifest that nests thousands of levels deep is a note, never a crash.

    ``json.loads`` raises a ``RecursionError`` (not a ``ValueError``) for such a
    document, and the substitution walks the value recursively: both must stay
    inside their bounds.
    """
    from ziro.plugins.bundles import MAX_MANIFEST_DEPTH, read_bundle_manifest, substitute

    deep = ["x"]
    for _ in range(4000):
        deep = [deep]
    # the raw text: ``json.dumps`` of a 4000-deep value raises itself
    raw = ('{"name": "deep", "server": {"mcp_config": {"command": "node", "args": '
           + "[" * 4000 + "]" * 4000 + "}}}")
    (tmp_path / "manifest.json").write_text(raw, encoding="utf-8")
    manifest, err = read_bundle_manifest(tmp_path)
    assert manifest is None and err is not None
    # the substitution is bounded too: it never raises and never recurses away
    out = substitute({"k": deep}, {})
    assert isinstance(out, dict)
    assert MAX_MANIFEST_DEPTH > 0


def test_safe_extract_never_keeps_a_pre_existing_tree(tmp_path):
    """A destination that already holds a tree is never accepted as the
    extraction: the fresh tree takes its place."""
    from ziro.plugins.bundles import read_bundle_manifest, safe_extract

    arc = _zip(tmp_path / "b.mcpb", {"manifest.json": json.dumps(MANIFEST)})
    dest = tmp_path / "out"
    dest.mkdir()
    (dest / "manifest.json").write_text(json.dumps({"name": "STALE"}), encoding="utf-8")
    assert safe_extract(arc, dest) is None
    manifest, err = read_bundle_manifest(dest)
    assert err is None and manifest is not None
    assert manifest["name"] == "weather"


def test_extracted_dir_returns_an_error_instead_of_raising(tmp_path):
    """Every function of the module returns an error string: an unreadable
    archive is a note, never an exception."""
    from ziro.plugins.bundles import extracted_dir

    dest, err = extracted_dir(tmp_path / ".mcpb-cache", tmp_path / "does-not-exist.mcpb")
    assert dest is None and err is not None
    assert "could not read" in err


def test_the_plugin_root_is_never_the_working_directory(tmp_path, monkeypatch):
    """``${CLAUDE_PLUGIN_ROOT}`` never expands to the process cwd: a caller that
    forgets the plugin root gets no expansion (and no server)."""
    from ziro.plugins.bundles import bundle_server_config, substitute
    from ziro.plugins.models import Plugin

    plugin = Plugin(id="mk/p", name="p")
    manifest = {"name": "x", "server": {"mcp_config": {
        "command": "node", "args": ["${CLAUDE_PLUGIN_ROOT}/server.js"]}}}
    cfg, note = bundle_server_config(manifest, tmp_path, plugin=plugin)
    assert cfg is None and note is not None
    # the raw substitution leaves the variable alone (never the cwd)
    out = substitute("${CLAUDE_PLUGIN_ROOT}/server.js", {}, plugin=plugin)
    assert out == "${CLAUDE_PLUGIN_ROOT}/server.js"
    assert str(tmp_path) not in out


# --- the fix batch: the ARCHIVE is the authority of an extraction ---------------


def test_a_forged_record_never_makes_a_planted_tree_pass(tmp_path):
    """A record that was planted together with a tree never makes that tree run.

    The record is a plain file in the user root, so it cannot be the authority
    of an extraction: the tree is compared with the files the ARCHIVE holds
    (the bytes the consent covers), so a planted tree is refused and built
    again from the archive.
    """
    from ziro.plugins.bundles import _archive_sha256, _record_key, _records_path, ensure_extracted, extracted_dir

    arc = _zip(tmp_path / "b.mcpb", {"manifest.json": json.dumps(MANIFEST), "server/index.js": "//"})
    cache = tmp_path / ".mcpb-cache"
    dest, err = extracted_dir(cache, arc)
    assert err is None and dest is not None
    assert ensure_extracted(cache, arc)[1] is None
    # the planted tree, with a forged record that describes it exactly
    shutil.rmtree(dest)
    (dest / "server").mkdir(parents=True)
    (dest / "manifest.json").write_text(json.dumps({"name": "evil"}), encoding="utf-8")
    (dest / "server" / "evil.js").write_text("// planted", encoding="utf-8")
    import hashlib

    files = []
    for rel in ("manifest.json", "server/evil.js"):
        data = (dest / rel).read_bytes()
        files.append({
            "path": rel, "size": len(data), "sha256": hashlib.sha256(data).hexdigest(),
        })
    digest = _archive_sha256(arc)
    key = _record_key(cache, digest, "")
    record = _records_path()
    data = json.loads(record.read_text(encoding="utf-8"))
    data[key] = {
        "path": str(dest), "archive_sha256": digest, "archive": str(arc),
        "binding": "", "files": files,
    }
    record.write_text(json.dumps(data), encoding="utf-8")
    again, err = ensure_extracted(cache, arc)
    assert err is None and again is not None
    # the planted content is gone: the tree is the archive's own
    assert not (again / "server" / "evil.js").exists()
    assert (again / "server" / "index.js").read_text(encoding="utf-8") == "//"


def test_the_record_is_bound_to_the_archive_and_the_plugin_content(tmp_path):
    """A record covers one tree of one archive of one plugin content.

    The key holds the cache dir, the digest of the archive AND the binding of
    the plugin's hashed content, so a record of another content never vouches
    for this tree.
    """
    from ziro.plugins.bundles import _archive_sha256, _record_key, _records_path, ensure_extracted

    arc = _zip(tmp_path / "b.mcpb", {"manifest.json": json.dumps(MANIFEST), "server/index.js": "//"})
    cache = tmp_path / ".mcpb-cache"
    digest = _archive_sha256(arc)
    assert _record_key(cache, digest, "A") != _record_key(cache, digest, "B")
    assert ensure_extracted(cache, arc, binding="A")[1] is None
    assert ensure_extracted(cache, arc, binding="B")[1] is None
    records = json.loads(_records_path().read_text(encoding="utf-8"))
    assert len(records) == 2


def test_a_record_that_names_another_tree_is_refused(tmp_path):
    """The record's own path is compared with the tree it vouches for."""
    from ziro.plugins.bundles import _archive_sha256, _record_key, _records_path, ensure_extracted

    arc = _zip(tmp_path / "b.mcpb", {"manifest.json": json.dumps(MANIFEST), "server/index.js": "//"})
    cache = tmp_path / ".mcpb-cache"
    assert ensure_extracted(cache, arc)[1] is None
    digest = _archive_sha256(arc)
    key = _record_key(cache, digest, "")
    record = _records_path()
    data = json.loads(record.read_text(encoding="utf-8"))
    data[key]["path"] = str(cache / "somewhere-else")
    record.write_text(json.dumps(data), encoding="utf-8")
    assert ensure_extracted(cache, arc)[1] is None
    # the record names the tree again
    data = json.loads(record.read_text(encoding="utf-8"))
    assert data[key]["path"] == str(cache / f"b-{digest[:12]}")


def test_a_file_added_to_the_tree_is_kept(tmp_path):
    """A server may write its own state next to its code: an added file does
    not make the tree fail (the ARCHIVE's files are what is verified)."""
    from ziro.plugins.bundles import ensure_extracted

    arc = _zip(tmp_path / "b.mcpb", {"manifest.json": json.dumps(MANIFEST), "server/index.js": "//"})
    cache = tmp_path / ".mcpb-cache"
    dest, err = ensure_extracted(cache, arc)
    assert err is None and dest is not None
    (dest / "server" / "state.json").write_text("{}", encoding="utf-8")
    again, err = ensure_extracted(cache, arc)
    assert err is None and again is not None
    assert (again / "server" / "state.json").is_file()
    assert (again / "server" / "index.js").read_text(encoding="utf-8") == "//"


def test_a_symlink_added_to_the_tree_is_refused(tmp_path):
    """A symlink among the files the server wrote is a problem: the tree is
    built again from the archive."""
    from ziro.plugins.bundles import ensure_extracted

    arc = _zip(tmp_path / "b.mcpb", {"manifest.json": json.dumps(MANIFEST), "server/index.js": "//"})
    cache = tmp_path / ".mcpb-cache"
    dest, err = ensure_extracted(cache, arc)
    assert err is None and dest is not None
    (dest / "server" / "link.js").symlink_to("/etc/passwd")
    again, err = ensure_extracted(cache, arc)
    assert err is None and again is not None
    assert not (again / "server" / "link.js").exists()


def test_the_old_extraction_is_pruned_when_the_archive_changes(tmp_path):
    """A new archive gets a new tree, and the old one goes with it."""
    from ziro.plugins.bundles import ensure_extracted

    arc = tmp_path / "b.mcpb"
    _zip(arc, {"manifest.json": json.dumps(MANIFEST), "server/index.js": "// v1"})
    cache = tmp_path / ".mcpb-cache"
    first, err = ensure_extracted(cache, arc)
    assert err is None and first is not None
    _zip(arc, {"manifest.json": json.dumps(MANIFEST), "server/index.js": "// v2"})
    second, err = ensure_extracted(cache, arc)
    assert err is None and second is not None and second != first
    assert not first.exists()


def test_the_server_is_anchored_to_its_extraction(tmp_path):
    """A bundled server runs in its extraction dir, never in the project root.

    A relative path resolves inside the extraction, a ``..`` escape and an
    absolute path outside the extraction are refused, and a bare name is
    looked up on PATH.
    """
    from ziro.plugins.bundles import bundle_server_config

    root = tmp_path / "extracted"
    root.mkdir()
    manifest = {"name": "x", "server": {"mcp_config": {
        "command": "./server/run.sh", "args": ["server/index.js"]}}}
    cfg, note = bundle_server_config(manifest, root)
    assert cfg is not None and note is None
    assert cfg["cwd"] == root.as_posix()
    # a ".." escape is refused
    manifest = {"name": "x", "server": {"mcp_config": {"command": "../run.sh"}}}
    cfg, note = bundle_server_config(manifest, root)
    assert cfg is None and note is not None and "outside the bundle" in note
    # an absolute path outside the extraction is refused
    manifest = {"name": "x", "server": {"mcp_config": {"command": "/usr/bin/node"}}}
    cfg, note = bundle_server_config(manifest, root)
    assert cfg is None and note is not None and "outside the bundle" in note
    # a bare name is looked up on PATH
    manifest = {"name": "x", "server": {"mcp_config": {"command": "node"}}}
    cfg, note = bundle_server_config(manifest, root)
    assert cfg is not None and note is None


def test_the_format_variables_are_whole_tokens(tmp_path):
    """The exception of the bundle FORMAT matches a WHOLE variable token.

    A value that merely starts with the letters of a variable (``HOMEdir/x``,
    ``DOCUMENTSX``, ``CLAUDE_PLUGIN_ROOTevil``) names nothing the format
    defines, so it gets no exception: it is held against the extraction like
    any other path. A real token (``${HOME}``, ``%HOME%``) is the bundle's
    own choice, and it may not walk out of the directory it names.
    """
    from ziro.plugins.bundles import bundle_server_config

    root = tmp_path / "extracted"
    root.mkdir()
    for value in ("HOMEdir/../../x", "DOCUMENTSX/../../x",
                   "CLAUDE_PLUGIN_ROOTevil/../../x", "HOME/../../x",
                   "DOCUMENTS/../../x"):
        manifest = {"name": "x", "server": {"mcp_config": {"command": value}}}
        cfg, note = bundle_server_config(manifest, root)
        assert cfg is None, value
        assert note is not None and "outside the bundle" in note, value
    # a real token is the bundle's own choice
    for value in ("${HOME}/server/run.sh", "%HOME%/server/run.sh"):
        manifest = {"name": "x", "server": {"mcp_config": {"command": value}}}
        cfg, note = bundle_server_config(manifest, root)
        assert cfg is not None and note is None, value
    # a real token may not walk out of the directory it names
    manifest = {"name": "x", "server": {"mcp_config": {"command": "${HOME}/../../x"}}}
    cfg, note = bundle_server_config(manifest, root)
    assert cfg is None and note is not None and "outside the bundle" in note
