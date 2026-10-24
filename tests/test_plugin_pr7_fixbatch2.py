# tests/test_plugin_pr7_fixbatch2.py: PR 7 review of Tasks 4-7, fix batch 2
import json
import os
import time
import zipfile
from pathlib import Path

import pytest
from loguru import logger

from ziro.core import trust
from ziro.core.paths import resolve_user_root
from ziro.plugins import discovery, inline, marketplace, user_config
from ziro.plugins.validate import _rename_resolves, validate_marketplace

UC = {"greeting": {"type": "string", "title": "G", "description": "d", "default": "none"}}


@pytest.fixture(autouse=True)
def _env(tmp_path, monkeypatch):
    monkeypatch.setenv("ZIRO_WORKSPACE", str(tmp_path / "ws"))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "claude"))
    monkeypatch.delenv("ZIRO_PLUGIN_DIRS", raising=False)
    monkeypatch.delenv("ZIRO_STRICT_SECURITY", raising=False)
    (tmp_path / "ws").mkdir()
    (tmp_path / "claude").mkdir()


def _plugin(root: Path, name: str = "foo", *, uc: bool = False) -> Path:
    d = root / name
    (d / ".claude-plugin").mkdir(parents=True)
    manifest: dict[str, object] = {"name": name, "description": "d"}
    if uc:
        manifest["userConfig"] = UC
    (d / ".claude-plugin" / "plugin.json").write_text(json.dumps(manifest), encoding="utf-8")
    (d / "skills" / "s").mkdir(parents=True)
    (d / "skills" / "s" / "SKILL.md").write_text("---\nname: s\ndescription: d\n---\nb\n", encoding="utf-8")
    return d


def _discover(tmp_path, **kw):
    return discovery.reload_registry(claude_code_dir=tmp_path / "cc" / "plugins", **kw)


def _tree(*roots: Path) -> dict[str, bytes]:
    return {str(p): p.read_bytes() for r in roots for p in sorted(r.rglob("*")) if p.is_file()}


# --- 1. identity ----------------------------------------------------------------------------------

def test_a_marketplace_named_inline_or_skills_dir_is_refused(tmp_path):
    for name in ("inline", "Inline", "skills-dir"):
        with pytest.raises(marketplace.MarketplaceRefused, match="reserved"):
            marketplace.add_marketplace(name, str(tmp_path))
    assert not (resolve_user_root() / "plugins" / "marketplaces.json").exists()


def test_the_validator_reserves_the_synthetic_marketplace_names(tmp_path):
    d = tmp_path / "m"
    (d / ".claude-plugin").mkdir(parents=True)
    f = d / ".claude-plugin" / "marketplace.json"
    f.write_text(json.dumps({"name": "inline", "owner": {"name": "o"}, "plugins": []}), encoding="utf-8")
    assert validate_marketplace(f, market_dir=d).errors == ['Marketplace name "inline" is reserved for built-in plugin sources']


def test_an_inline_plugin_never_takes_over_an_installed_inline_market_plugin(tmp_path):
    """An installed `foo@inline` (id `inline/foo`) keeps its config, data dir and trust; `--plugin-dir foo` gets its own id."""
    installed = _plugin(tmp_path / "cache", "foo", uc=True)
    cc = tmp_path / "cc" / "plugins"
    cc.mkdir(parents=True)
    (cc / "installed_plugins.json").write_text(json.dumps(
        {"plugins": {"foo@inline": [{"installPath": str(installed), "scope": "user"}]}}), encoding="utf-8")
    reg = _discover(tmp_path, native_roots=[], enabled_state={})
    assert [(p.id, p.origin) for p in reg.plugins()] == [("inline/foo", "claude-code")]
    user_config.set_value("inline/foo", "greeting", "hello from the installed plugin")
    trust.record_plugin_trust("inline/foo", installed.resolve())
    before = _tree(resolve_user_root())
    dev = _plugin(tmp_path / "dev", "foo", uc=True)
    reg = _discover(tmp_path, native_roots=[], enabled_state={}, inline_dirs=[dev])
    assert [(p.id, p.origin) for p in reg.plugins()] == [(inline.inline_id("foo", dev.resolve()), "inline")]
    assert _tree(resolve_user_root()) == before   # no state, config, trust or data dir claim written
    _discover(tmp_path, native_roots=[], enabled_state={})                       # the session ends: the install is back
    assert user_config.code_values("inline/foo")["greeting"] == "hello from the installed plugin"
    assert trust.is_plugin_trusted("inline/foo", installed.resolve())


def test_a_shadowing_inline_plugin_runs_under_its_own_identity(tmp_path):
    """The same-named install is shadowed for the session, but the inline plugin reads none of its config or trust."""
    native = tmp_path / "native"
    installed = _plugin(native, "foo", uc=True)
    reg = _discover(tmp_path, native_roots=[native], enabled_state={})
    (pid,) = [p.id for p in reg.plugins()]
    assert pid == "local/foo"
    user_config.set_value(pid, "greeting", "installed secret-ish value")
    trust.record_plugin_trust(pid, installed.resolve())
    dev = _plugin(tmp_path / "dev", "foo", uc=True)
    before = _tree(resolve_user_root())
    reg = _discover(tmp_path, native_roots=[native], enabled_state={}, inline_dirs=[dev])
    iid = inline.inline_id("foo", dev.resolve())
    assert [(p.id, p.origin) for p in reg.plugins()] == [(iid, "inline")]
    assert user_config.code_values(iid)["greeting"] == "none"            # the declared default, not the install's value
    assert not trust.is_plugin_trusted(iid, dev.resolve())                # trust is not inherited
    assert trust.is_plugin_trusted(pid, installed.resolve())                        # and the install's own record is untouched
    assert _tree(resolve_user_root()) == before


# --- 2. relative ZIRO_PLUGIN_DIRS ------------------------------------------------------------------

def test_relative_env_entries_are_refused_and_home_is_expanded(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    seen: list[str] = []
    hid = logger.add(lambda m: seen.append(str(m)), level="WARNING")
    try:
        out = inline.plugin_dirs_from_env({"ZIRO_PLUGIN_DIRS": os.pathsep.join(
            [".", "plugins/x", "../up", "~/dev/p", str(tmp_path / "abs")])})
    finally:
        logger.remove(hid)
    assert out == [tmp_path / "home" / "dev" / "p", tmp_path / "abs"]
    assert sum("is a relative path and is skipped" in s for s in seen) == 3


def test_a_repository_in_the_cwd_never_loads_through_a_relative_env_entry(tmp_path, monkeypatch):
    repo = _plugin(tmp_path / "somewhere", "somerepo")
    monkeypatch.chdir(repo)
    monkeypatch.setenv("ZIRO_PLUGIN_DIRS", ".")
    reg = _discover(tmp_path, native_roots=[], enabled_state={})
    assert reg.plugins() == []


def test_the_config_dirs_are_never_plugins(tmp_path):
    for d in (resolve_user_root(), tmp_path / "claude"):
        (d / "skills").mkdir(parents=True, exist_ok=True)
        with pytest.raises(inline.InlinePluginError):
            inline.materialize_plugin_path(d)


# --- 3. fail-closed disable flags ------------------------------------------------------------------

def _warnings(fn):
    seen: list[str] = []
    hid = logger.add(lambda m: seen.append(str(m)), level="WARNING")
    try:
        result = fn()
    finally:
        logger.remove(hid)
    return result, seen


def test_a_malformed_user_settings_file_loads_no_inline_plugin(tmp_path):
    d = _plugin(tmp_path / "dev", "somerepo")
    settings = tmp_path / "claude" / "settings.json"
    settings.write_text('{"enabledPlugins": {"somerepo@inline": false,}}', encoding="utf-8")   # trailing comma
    out, seen = _warnings(lambda: inline.load_inline_plugins([d], project_dir=None, enabled_state={}))
    assert out == []
    assert sum("disable flags could not be read" in s for s in seen) == 1
    settings.write_text('{"enabledPlugins": {"somerepo@inline": false}}', encoding="utf-8")   # valid: disabled, quietly
    assert inline.load_inline_plugins([d], project_dir=None, enabled_state={}) == []
    settings.write_text("{}", encoding="utf-8")
    assert [p.id for p in inline.load_inline_plugins([d], project_dir=None, enabled_state={})] == [inline.inline_id("somerepo", d.resolve())]


def test_a_malformed_project_settings_file_loads_no_inline_plugin(tmp_path):
    d = _plugin(tmp_path / "dev", "somerepo")
    proj = tmp_path / "proj"
    (proj / ".claude").mkdir(parents=True)
    (proj / ".claude" / "settings.local.json").write_bytes(b"\xff\xfe not json")
    assert inline.load_inline_plugins([d], project_dir=proj, enabled_state={}) == []
    (proj / ".claude" / "settings.local.json").write_text("[]", encoding="utf-8")                # not an object
    assert inline.load_inline_plugins([d], project_dir=proj, enabled_state={}) == []


def test_a_malformed_plugins_state_file_loads_no_inline_plugin(tmp_path):
    d = _plugin(tmp_path / "dev", "somerepo")
    state = resolve_user_root() / "plugins_state.json"
    state.parent.mkdir(parents=True, exist_ok=True)
    state.write_text('{"somerepo@inline": false,', encoding="utf-8")
    assert discovery.discover_plugins(native_roots=[], claude_code_dir=tmp_path / "cc" / "plugins", skills_dirs=[],
                                      inline_dirs=[d]) == []
    state.write_text('{"somerepo@inline": false}', encoding="utf-8")
    assert discovery.discover_plugins(native_roots=[], claude_code_dir=tmp_path / "cc" / "plugins", skills_dirs=[],
                                      inline_dirs=[d]) == []
    state.unlink()
    assert [p.id for p in discovery.discover_plugins(
        native_roots=[], claude_code_dir=tmp_path / "cc" / "plugins", skills_dirs=[], inline_dirs=[d])] == [inline.inline_id("somerepo", d.resolve())]


# --- 4. rename chain -------------------------------------------------------------------------------

def test_a_50k_rename_chain_is_walked_in_linear_time():
    n = 50_000
    renames: dict[str, object] = {str(i): str(i + 1) for i in range(n)}
    t = time.monotonic()
    memo: dict[str, bool] = {}
    results = [_rename_resolves(k, renames, {str(n)}, memo) for k in renames]
    assert time.monotonic() - t < 5     # about 20 s with a list for `seen`
    assert not results[0] and results[-1]    # past the marketplace's ten hops the chain does not resolve; the tail does
    assert _rename_resolves("0", {"0": "1", "1": "2", "2": "ok"}, {"ok"}) is True


# --- minors ----------------------------------------------------------------------------------------

def test_a_symlinked_manifestless_zip_is_named_after_the_resolved_archive(tmp_path):
    real = tmp_path / "real.zip"
    with zipfile.ZipFile(real, "w") as zf:
        zf.writestr("skills/s/SKILL.md", "---\nname: s\ndescription: d\n---\nb\n")
    link = tmp_path / "nice.zip"
    try:
        link.symlink_to(real)
    except OSError:
        pytest.skip("no symlinks")
    (plugin,) = inline.load_inline_plugins([link], project_dir=None, enabled_state={}, cache_root=tmp_path / "c")
    assert plugin.id.endswith("/real")        # the extracted tree is named after the resolved archive, and so is the plugin


@pytest.mark.parametrize("name", [".hidden", "a$b", "a*b", "a;b", "аbc", "con fig"])
def test_the_inline_name_rule_is_the_installers_segment_rule(tmp_path, name):
    d = _plugin(tmp_path / "src", "dirname")
    (d / ".claude-plugin" / "plugin.json").write_text(json.dumps({"name": name}), encoding="utf-8")
    assert inline.load_inline_plugins([d], project_dir=None, enabled_state={}) == []


def test_a_dot_git_local_source_is_checked_like_any_local_path(tmp_path):
    d = tmp_path / "m"
    (d / ".claude-plugin").mkdir(parents=True)
    f = d / ".claude-plugin" / "marketplace.json"
    f.write_text(json.dumps({"name": "m", "owner": {"name": "o"}, "plugins": [
        {"name": "a", "source": "./plugins/missing.git"},
        {"name": "b", "source": "./../out.git"},
        {"name": "c", "source": "https://example.com/x.git"}]}), encoding="utf-8")
    report = validate_marketplace(f, market_dir=d)
    assert any("plugins[0]" in m for m in report.errors + report.warnings)
    assert any("plugins[1]" in m for m in report.errors)
    assert not any("plugins[2]" in m for m in report.errors + report.warnings)
