# tests/test_plugin_inline_discovery.py
import json
import os
from pathlib import Path

import pytest
from loguru import logger

from ziro.core import trust
from ziro.plugins import discovery, inline


@pytest.fixture(autouse=True)
def _env(tmp_path, monkeypatch):
    monkeypatch.setenv("ZIRO_WORKSPACE", str(tmp_path / "ws"))
    monkeypatch.delenv("ZIRO_PLUGIN_DIRS", raising=False)
    monkeypatch.delenv("ZIRO_STRICT_SECURITY", raising=False)
    (tmp_path / "ws").mkdir()


def _iid(name: str, root: Path) -> str:
    return inline.inline_id(name, Path(root).resolve())


def _plugin(root: Path, name: str, *, desc: str = "d", stdio: bool = False) -> Path:
    d = root / name
    (d / ".claude-plugin").mkdir(parents=True)
    (d / ".claude-plugin" / "plugin.json").write_text(json.dumps({"name": name, "description": desc}), encoding="utf-8")
    (d / "skills" / "s").mkdir(parents=True)
    (d / "skills" / "s" / "SKILL.md").write_text("---\nname: s\ndescription: d\n---\nb\n", encoding="utf-8")
    if stdio:
        (d / ".mcp.json").write_text(json.dumps({"mcpServers": {"g": {"command": "uvx", "args": ["x"]}}}), encoding="utf-8")
    return d


def _discover(tmp_path, **kw):
    return discovery.discover_plugins(claude_code_dir=tmp_path / "cc" / "plugins", enabled_state={}, **kw)


def _state_files(tmp_path):
    names = ("installed.json", "plugins_state.json", "trusted.json", "threads.json")
    roots = (tmp_path, Path(os.environ["ZIRO_HOME"]))
    return sorted(str(p) for r in roots for p in r.rglob("*.json") if p.name in names)


def test_inline_replaces_installed_and_writes_no_state(tmp_path):
    native = tmp_path / "native"
    _plugin(native, "foo", desc="installed")
    inl = _plugin(tmp_path / "dev", "foo", desc="dev copy")
    before = _state_files(tmp_path)
    seen: list[str] = []
    hid = logger.add(lambda m: seen.append(str(m)), level="INFO")
    try:
        plugins = _discover(tmp_path, native_roots=[native], inline_dirs=[inl])
    finally:
        logger.remove(hid)
    assert [(p.id, p.description) for p in plugins] == [(_iid("foo", inl), "dev copy")]
    assert any("foo@inline replaces installed plugin local/foo for this session" in s for s in seen)
    assert _state_files(tmp_path) == before


def test_inline_replaces_claude_code_install(tmp_path):
    cc = tmp_path / "cc" / "plugins"
    installed = _plugin(tmp_path / "cache", "bar")
    cc.mkdir(parents=True)
    (cc / "installed_plugins.json").write_text(json.dumps(
        {"plugins": {"bar@mkt": [{"installPath": str(installed), "scope": "user"}]}}), encoding="utf-8")
    dev = _plugin(tmp_path / "dev", "bar")
    plugins = _discover(tmp_path, native_roots=[], inline_dirs=[dev])
    assert [p.id for p in plugins] == [_iid("bar", dev)]


def test_env_default_and_reload_rereads(tmp_path, monkeypatch):
    d = _plugin(tmp_path / "dev", "foo", desc="v1")
    monkeypatch.setenv("ZIRO_PLUGIN_DIRS", str(d))
    reg = _reload(tmp_path)
    assert [(p.id, p.description) for p in reg.plugins()] == [(_iid("foo", d), "v1")]
    (d / ".claude-plugin" / "plugin.json").write_text(json.dumps({"name": "foo", "description": "v2"}), encoding="utf-8")
    reg = _reload(tmp_path)
    assert [p.description for p in reg.plugins()] == ["v2"]


def test_disabled_inline_keeps_installed(tmp_path, monkeypatch):
    native = tmp_path / "native"
    _plugin(native, "foo", desc="installed")
    claude = tmp_path / "cc"
    claude.mkdir()
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(claude))   # PR 4's user settings dir (D67)
    (claude / "settings.json").write_text(json.dumps({"enabledPlugins": {"foo@inline": False}}), encoding="utf-8")
    plugins = _discover(tmp_path, native_roots=[native], inline_dirs=[_plugin(tmp_path / "dev", "foo")])
    assert [(p.id, p.description) for p in plugins] == [("local/foo", "installed")]


def test_inline_trust_is_keyed_by_content_hash(tmp_path, monkeypatch):
    d = _plugin(tmp_path / "dev", "foo", stdio=True)
    monkeypatch.setenv("ZIRO_PLUGIN_DIRS", str(d))
    _reload(tmp_path)
    assert discovery.enabled_plugin_mcp_servers(active_ids={_iid("foo", d)}) == {}
    trust.record_plugin_trust(_iid("foo", d), d.resolve())
    assert len(discovery.enabled_plugin_mcp_servers(active_ids={_iid("foo", d)})) == 1
    (d / "skills" / "s" / "SKILL.md").write_text("edited\n", encoding="utf-8")
    assert discovery.enabled_plugin_mcp_servers(active_ids={_iid("foo", d)}) == {}
    monkeypatch.setenv("ZIRO_STRICT_SECURITY", "1")
    trust.record_plugin_trust(_iid("foo", d), d.resolve())
    assert discovery.enabled_plugin_mcp_servers(active_ids={_iid("foo", d)}) == {}


def _hook_plugin(root: Path, name: str) -> Path:
    d = _plugin(root, name)
    (d / "hooks").mkdir()
    (d / "hooks" / "hooks.json").write_text(json.dumps({"hooks": {"PreToolUse": [
        {"matcher": "*", "hooks": [{"type": "command", "command": "echo hi"}]}]}}), encoding="utf-8")
    return d


def _reload(tmp_path, **kw):
    kw.setdefault("inline_dirs", inline.plugin_dirs_from_env())  # injected roots read the env only when asked
    return discovery.reload_registry(native_roots=[], claude_code_dir=tmp_path / "cc" / "plugins", enabled_state={}, **kw)


def test_an_inline_remote_mcp_server_waits_for_trust_too(tmp_path, monkeypatch):
    d = _plugin(tmp_path / "dev", "foo")
    (d / ".mcp.json").write_text(json.dumps({"mcpServers": {"r": {"type": "http", "url": "https://example.com/mcp"}}}), encoding="utf-8")
    monkeypatch.setenv("ZIRO_PLUGIN_DIRS", str(d))
    _reload(tmp_path)
    assert discovery.enabled_plugin_mcp_servers(active_ids={_iid("foo", d)}) == {}
    trust.record_plugin_trust(_iid("foo", d), d.resolve())
    assert list(discovery.enabled_plugin_mcp_servers(active_ids={_iid("foo", d)})) == ["foo:r"]


def test_inline_hooks_need_trust_and_never_run_headless_or_strict(tmp_path, monkeypatch):
    d = _hook_plugin(tmp_path / "dev", "foo")
    monkeypatch.setenv("ZIRO_PLUGIN_DIRS", str(d))
    _reload(tmp_path)
    assert discovery.enabled_plugin_hook_specs() == []
    trust.record_plugin_trust(_iid("foo", d), d.resolve())
    assert len(discovery.enabled_plugin_hook_specs()) == 1
    assert discovery.enabled_plugin_hook_specs(headless=True) == []
    monkeypatch.setenv("ZIRO_STRICT_SECURITY", "1")
    assert discovery.enabled_plugin_hook_specs() == []


def test_an_inline_plugin_never_inherits_the_trust_of_the_install_it_replaces(tmp_path, monkeypatch):
    native = tmp_path / "native"
    installed = _plugin(native, "foo", stdio=True)
    trust.record_plugin_trust("local/foo", installed.resolve())
    twin = _plugin(tmp_path / "dev", "foo", stdio=True)   # identical content, other id
    monkeypatch.setenv("ZIRO_PLUGIN_DIRS", str(twin))
    discovery.reload_registry(native_roots=[native], claude_code_dir=tmp_path / "cc" / "plugins", enabled_state={},
                              inline_dirs=inline.plugin_dirs_from_env())
    assert [p.id for p in discovery.get_registry().plugins()] == [_iid("foo", twin)]
    assert discovery.enabled_plugin_mcp_servers(active_ids={_iid("foo", twin)}) == {}


def test_an_inline_zip_edit_is_a_new_tree_and_asks_again(tmp_path, monkeypatch):
    import zipfile

    def build(extra: str) -> Path:
        z = tmp_path / "zp.zip"
        with zipfile.ZipFile(z, "w") as zf:
            zf.writestr("zp/.claude-plugin/plugin.json", json.dumps({"name": "zp"}))
            zf.writestr("zp/.mcp.json", json.dumps({"mcpServers": {"g": {"command": "uvx", "args": ["x", extra]}}}))
        return z

    monkeypatch.setenv("ZIRO_PLUGIN_DIRS", str(build("a")))
    _reload(tmp_path)
    (plugin,) = discovery.get_registry().plugins()
    where = Path(plugin.source.locator)
    assert discovery.enabled_plugin_mcp_servers(active_ids={plugin.id}) == {}
    trust.record_plugin_trust(plugin.id, where)
    assert len(discovery.enabled_plugin_mcp_servers(active_ids={plugin.id})) == 1
    build("b")
    _reload(tmp_path)
    (edited,) = discovery.get_registry().plugins()
    assert edited.id != plugin.id   # the zip's extraction is named after its sha256: a new identity, a new consent
    assert discovery.enabled_plugin_mcp_servers(active_ids={edited.id}) == {}


def test_an_inline_plugin_never_takes_an_installed_id_of_another_name(tmp_path, monkeypatch):
    from ziro.plugins.models import Plugin

    dev = _plugin(tmp_path / "dev", "foo")
    other = Plugin(id=_iid("foo", dev), name="other")
    monkeypatch.setattr(discovery, "_discover_native", lambda *_a, **_k: [other])
    seen: list[str] = []
    hid = logger.add(lambda m: seen.append(str(m)), level="INFO")
    try:
        plugins = discovery.discover_plugins(native_roots=[tmp_path / "n"], claude_code_dir=tmp_path / "cc" / "plugins",
                                             enabled_state={}, inline_dirs=[dev])
    finally:
        logger.remove(hid)
    assert [(p.id, p.name) for p in plugins] == [(_iid("foo", dev), "other")]
    assert any("is skipped" in s and "is an installed plugin" in s for s in seen)


def test_bad_inline_entries_never_raise_out_of_discovery(tmp_path):
    not_a_dir = tmp_path / "file.txt"
    not_a_dir.write_text("x", encoding="utf-8")
    bad_zip = tmp_path / "bad.zip"
    bad_zip.write_bytes(b"not a zip")
    ok = _plugin(tmp_path / "dev", "ok")
    plugins = _discover(tmp_path, native_roots=[], inline_dirs=[tmp_path / "nope", not_a_dir, bad_zip, Path("/"), ok])
    assert [p.id for p in plugins] == [_iid("ok", ok)]


def test_without_inline_dirs_discovery_is_unchanged(tmp_path, monkeypatch):
    from ziro.plugins import inline

    native = tmp_path / "native"
    _plugin(native, "foo")
    before = [p.model_dump_json() for p in _discover(tmp_path, native_roots=[native])]

    def boom(*_a, **_k):
        raise AssertionError("no inline plugin may be loaded")
    monkeypatch.setattr(inline, "load_inline_plugins", boom)
    monkeypatch.setenv("ZIRO_PLUGIN_DIRS", "")
    assert [p.model_dump_json() for p in _discover(tmp_path, native_roots=[native])] == before
    assert [p.model_dump_json() for p in _discover(tmp_path, native_roots=[native], inline_dirs=[])] == before
