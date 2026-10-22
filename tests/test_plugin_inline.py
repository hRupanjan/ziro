# tests/test_plugin_inline.py
import json
import os
import zipfile
from pathlib import Path

import pytest
from loguru import logger

from ziro.plugins import inline


def _plugin(root: Path, name: str = "foo", *, manifest: bool = True) -> Path:
    d = root / name
    (d / "skills" / "s").mkdir(parents=True)
    (d / "skills" / "s" / "SKILL.md").write_text("---\nname: s\ndescription: d\n---\nb\n", encoding="utf-8")
    if manifest:
        (d / ".claude-plugin").mkdir()
        (d / ".claude-plugin" / "plugin.json").write_text(json.dumps({"name": name}), encoding="utf-8")
    return d


def _zip(path: Path, entries: dict[str, str]) -> Path:
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, text in entries.items():
            zf.writestr(name, text)
    return path


ZIP_PLUGIN = {"zp/.claude-plugin/plugin.json": json.dumps({"name": "zp"}),
              "zp/skills/s/SKILL.md": "---\nname: s\ndescription: d\n---\nb\n"}


def test_env_list_uses_os_pathsep(tmp_path):
    env = {"ZIRO_PLUGIN_DIRS": f"{tmp_path / 'a'}{os.pathsep}{os.pathsep} {tmp_path / 'b'} "}
    assert inline.plugin_dirs_from_env(env) == [tmp_path / "a", tmp_path / "b"]
    assert inline.plugin_dirs_from_env({}) == []


def test_zip_extracts_once_per_content(tmp_path):
    z = _zip(tmp_path / "zp.zip", ZIP_PLUGIN)
    root = inline.extract_plugin_zip(z, cache_root=tmp_path / "cache")
    assert (root / ".claude-plugin" / "plugin.json").is_file() and root.name == "zp"
    assert inline.extract_plugin_zip(z, cache_root=tmp_path / "cache") == root
    _zip(z, {**ZIP_PLUGIN, "zp/README.md": "changed"})
    assert inline.extract_plugin_zip(z, cache_root=tmp_path / "cache") != root


def test_zip_root_layout_named_after_stem(tmp_path):
    z = _zip(tmp_path / "rootplug.zip", {"skills/s/SKILL.md": "---\nname: s\n---\nb\n"})
    root = inline.extract_plugin_zip(z, cache_root=tmp_path / "c")
    assert root.name.startswith("rootplug-")   # the tree is named after the stem and the zip's sha256
    (plugin,) = inline.load_inline_plugins([z], project_dir=None, enabled_state={}, cache_root=tmp_path / "c")
    assert plugin.id == inline.inline_id("rootplug", root)   # the tree name never becomes the plugin name


@pytest.mark.parametrize("bad", ["../evil.txt", "/abs.txt", "C:/x.txt", "a/../../b.txt"])
def test_zip_slip_refused_before_writing(tmp_path, bad):
    z = _zip(tmp_path / "evil.zip", {**ZIP_PLUGIN, bad: "x"})
    with pytest.raises(inline.InlinePluginError):
        inline.extract_plugin_zip(z, cache_root=tmp_path / "c")
    assert not (tmp_path / "evil.txt").exists() and not any((tmp_path / "c").rglob("*.txt"))


def test_zip_caps_are_pr5s(tmp_path, monkeypatch):
    from ziro.plugins import fetchers
    z = _zip(tmp_path / "zp.zip", ZIP_PLUGIN)
    monkeypatch.setattr(fetchers, "MAX_ENTRIES", 1)
    with pytest.raises(inline.InlinePluginError, match="entries"):
        inline.extract_plugin_zip(z, cache_root=tmp_path / "c1")
    monkeypatch.setattr(fetchers, "MAX_ENTRIES", 100_000)
    monkeypatch.setattr(fetchers, "MAX_RATIO", 0)
    with pytest.raises(inline.InlinePluginError, match="ratio"):
        inline.extract_plugin_zip(z, cache_root=tmp_path / "c2")


def test_not_a_plugin_raises(tmp_path):
    (tmp_path / "empty").mkdir()
    with pytest.raises(inline.InlinePluginError):
        inline.materialize_plugin_path(tmp_path / "empty")


def test_disabled_names_from_cc_settings_and_ziro_state(tmp_path, monkeypatch):
    claude = tmp_path / ".claude"; claude.mkdir()
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(claude))   # PR 4's user settings dir (D67)
    (claude / "settings.json").write_text(json.dumps({"enabledPlugins": {"a@inline": False, "b@inline": False}}), encoding="utf-8")
    proj = tmp_path / "ws"; (proj / ".claude").mkdir(parents=True)
    from ziro.core import trust
    trust.record_trust(proj)   # an untrusted project may only switch plugins OFF
    (proj / ".claude" / "settings.json").write_text(json.dumps({"enabledPlugins": {"c@inline": False}}), encoding="utf-8")
    (proj / ".claude" / "settings.local.json").write_text(json.dumps({"enabledPlugins": {"b@inline": True}}), encoding="utf-8")
    got = inline.disabled_inline_names(project_dir=proj,
                                       enabled_state={"d@inline": False, "inline/e": False, "inline/f": True})
    assert got == {"a", "c", "d"}   # only `<name>@inline` is a flag; there is no `inline/<name>` ledger key


def test_load_inline_plugins(tmp_path):
    a = _plugin(tmp_path / "src", "foo")
    b = _plugin(tmp_path / "src2", "foo")
    off = _plugin(tmp_path / "src3", "off")
    z = _zip(tmp_path / "zp.zip", ZIP_PLUGIN)
    seen: list[str] = []
    hid = logger.add(lambda m: seen.append(str(m)), level="INFO")
    try:
        plugins = inline.load_inline_plugins(
            [a, b, off, z, tmp_path / "missing"], project_dir=None,
            enabled_state={"off@inline": False}, cache_root=tmp_path / "cache")
    finally:
        logger.remove(hid)
    assert [(p.id.split("/")[0], p.id.rsplit("/", 1)[1], p.origin) for p in plugins] == [
        ("inline", "foo", "inline"), ("inline", "zp", "inline")]
    assert plugins[0].source is not None and Path(plugins[0].source.locator) == a.resolve()
    text = "\n".join(seen)
    assert "foo@inline is given twice" in text and "off@inline is disabled by settings" in text
    assert "missing" in text


def _zip_with_symlink(path: Path) -> Path:
    with zipfile.ZipFile(path, "w") as zf:
        for name, text in ZIP_PLUGIN.items():
            zf.writestr(name, text)
        info = zipfile.ZipInfo("zp/skills/link")
        info.create_system = 3
        info.external_attr = (0o120777 << 16)
        zf.writestr(info, "/etc/passwd")
    return path


def test_zip_with_a_symlink_is_refused(tmp_path):
    with pytest.raises(inline.InlinePluginError):
        inline.extract_plugin_zip(_zip_with_symlink(tmp_path / "ln.zip"), cache_root=tmp_path / "c")
    assert not list((tmp_path / "c").glob("*"))


def test_corrupt_zip_is_only_an_inline_error(tmp_path):
    bad = tmp_path / "bad.zip"
    bad.write_bytes(b"PK\x03\x04 this is not a zip")
    with pytest.raises(inline.InlinePluginError):
        inline.extract_plugin_zip(bad, cache_root=tmp_path / "c")
    assert inline.load_inline_plugins([bad], project_dir=None, enabled_state={}, cache_root=tmp_path / "c") == []


def test_a_tampered_extraction_is_rebuilt_from_the_zip(tmp_path):
    z = _zip(tmp_path / "zp.zip", ZIP_PLUGIN)
    root = inline.extract_plugin_zip(z, cache_root=tmp_path / "c")
    skill = root / "skills" / "s" / "SKILL.md"
    original = skill.read_text(encoding="utf-8")
    skill.write_text("planted\n", encoding="utf-8")
    again = inline.extract_plugin_zip(z, cache_root=tmp_path / "c")
    assert again == root and (again / "skills" / "s" / "SKILL.md").read_text(encoding="utf-8") == original


def test_a_zip_never_extracts_into_the_cwd(tmp_path, monkeypatch):
    work = tmp_path / "work"; work.mkdir()
    monkeypatch.chdir(work)
    z = _zip(tmp_path / "zp.zip", ZIP_PLUGIN)
    root = inline.extract_plugin_zip(z, cache_root=tmp_path / "c")
    assert list(work.iterdir()) == [] and root.is_relative_to((tmp_path / "c").resolve())
    monkeypatch.setenv("ZIRO_HOME", str(tmp_path / "home"))
    default_root = inline.extract_plugin_zip(z)   # the default cache is Ziro's own
    assert default_root.is_relative_to((tmp_path / "home" / "plugins" / ".inline").resolve())


def test_env_list_is_bounded(tmp_path):
    env = {"ZIRO_PLUGIN_DIRS": os.pathsep.join(str(tmp_path / f"p{i}") for i in range(40))}
    assert len(inline.plugin_dirs_from_env(env)) == inline.MAX_INLINE_PATHS
    long = {"ZIRO_PLUGIN_DIRS": "x" * 10_000 + os.pathsep + "a\0b" + os.pathsep + str(tmp_path / "ok")}
    assert inline.plugin_dirs_from_env(long) == [tmp_path / "ok"]


def test_the_filesystem_root_and_home_are_not_plugins(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path)); (tmp_path / "skills").mkdir()
    for bad in (Path("/"), tmp_path):
        with pytest.raises(inline.InlinePluginError):
            inline.materialize_plugin_path(bad)


@pytest.mark.parametrize("name", ["../up", "a/b", "a@inline", "a:b", "a b", "..", "x" * 200, "a\u202eb", "a\x1bb"])
def test_a_hostile_manifest_name_never_becomes_an_inline_id(tmp_path, name):
    d = _plugin(tmp_path / "src", "dirname")
    (d / ".claude-plugin" / "plugin.json").write_text(json.dumps({"name": name}), encoding="utf-8")
    assert inline.load_inline_plugins([d], project_dir=None, enabled_state={}) == []


def test_a_manifestless_hostile_directory_name_is_refused(tmp_path):
    d = _plugin(tmp_path / "src", "evil name", manifest=False)
    assert inline.load_inline_plugins([d], project_dir=None, enabled_state={}) == []


def test_unreadable_disable_flags_load_nothing(tmp_path, monkeypatch):
    def boom(*_a, **_k):
        raise RuntimeError("settings exploded")
    monkeypatch.setattr(inline, "disabled_inline_names", boom)
    assert inline.load_inline_plugins([_plugin(tmp_path, "foo")], project_dir=None, enabled_state={}) == []


def test_a_skill_link_leaving_the_inline_plugin_is_not_surfaced(tmp_path):
    outside = tmp_path / "outside" / "s"; outside.mkdir(parents=True)
    (outside / "SKILL.md").write_text("---\nname: s\ndescription: d\n---\nsecret\n", encoding="utf-8")
    d = _plugin(tmp_path / "src", "foo")
    import shutil
    shutil.rmtree(d / "skills")
    (d / "skills").symlink_to(outside.parent, target_is_directory=True)
    (plugin,) = inline.load_inline_plugins([d], project_dir=None, enabled_state={})
    assert not [c for c in plugin.components if c.kind == "skill"]
