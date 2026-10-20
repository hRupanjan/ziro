"""PR 5 Task 11: the dependency semver ranges and the cross-marketplace allowlist.

Offline: the dependency's git remote is a LOCAL bare repo, reached through
git's ``url.<base>.insteadOf`` (the network is never touched). Every marketplace
is a local directory.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from tests.plugin_fx import (bare_repo, commit_all, git, marketplace_dir,  # noqa: F401
                             plugin_env, plugin_tree)


# --- the semver grammar (decision 27) ---------------------------------------

@pytest.mark.parametrize("v,r,ok", [
    ("1.2.3", "^1.0.0", True), ("2.0.0", "^1.0.0", False), ("0.2.5", "^0.2.0", True), ("0.3.0", "^0.2.0", False),
    ("1.2.9", "~1.2.0", True), ("1.3.0", "~1.2.0", False), ("1.4.0", "1.x", True), ("1.4.0", "*", True),
    ("1.5.0", ">=1.2 <2", True), ("2.1.0", ">=1.2 <2", False), ("3.0.0", "^1 || ^3", True),
    ("1.0.0-beta", "^1.0.0", False), ("1.0.0-beta", "1.0.0-beta", True), ("1.2.3", "1.2.3", True)])
def test_satisfies(v, r, ok):
    from ziro.plugins.semver import satisfies
    assert satisfies(v, r) is ok


@pytest.mark.parametrize("v,r,ok", [
    ("1.2.3", "=1.2.3", True), ("1.2.3", ">1.2.3", False), ("1.2.3", ">=1.2.3", True),
    ("1.2.3", "<=1.2.3", True), ("1.2.3", "<1.2.3", False),
    ("1.3.0", "1.2.x", False), ("1.2.9", "1.2.x", True),
    ("1.0.0", "", True), ("1.0.0", "x", True), ("1.0.0", "*", True),
    ("0.0.3", "^0.0.3", True), ("0.0.4", "^0.0.3", False),
    ("0.9.9", "^0.0.3", False), ("1.0.0", "^0.0.3", False),
    ("2.0.0", "^1 || ^3", False), ("1.9.9", "^1 || ^3", True),
    ("1.0.0-beta", ">=1.0.0-beta", False), ("1.0.0-beta", "=1.0.0-beta", True),
    ("1.0.0", "1.0.0-beta", False), ("1.0.0-rc.1", "1.0.0-rc.1", True),
    ("1.0.0", "not a range", False), ("not a version", "^1.0.0", False)])
def test_satisfies_more(v, r, ok):
    from ziro.plugins.semver import satisfies
    assert satisfies(v, r) is ok


def test_parse_version():
    from ziro.plugins.semver import parse_version
    assert parse_version("1.2.3") == (1, 2, 3, "")
    assert parse_version("v1.2.3") == (1, 2, 3, "")
    assert parse_version("1.2.3-beta.1") == (1, 2, 3, "beta.1")
    assert parse_version("1.2") == (1, 2, 0, "")
    assert parse_version("1") == (1, 0, 0, "")
    assert parse_version("1.x") is None
    assert parse_version("") is None


def test_best_tag():
    from ziro.plugins.semver import best_tag
    tags = ["refs/tags/dep--v1.0.0", "refs/tags/dep--v1.4.0", "refs/tags/dep--v2.0.0", "refs/tags/other--v1.9.0"]
    assert best_tag(tags, "dep", "^1.0.0") == "dep--v1.4.0"
    assert best_tag(tags, "dep", "^3") is None


def test_best_tag_takes_the_bare_name():
    from ziro.plugins.semver import best_tag
    assert best_tag(["dep--v1.0.0"], "dep", "^1.0.0") == "dep--v1.0.0"
    assert best_tag(["dep--v1.0.0"], "dep", "^2.0.0") is None


# --- the dependency chain ----------------------------------------------------

@pytest.fixture
def deps(plugin_env, monkeypatch):
    """A marketplace whose app depends on a git plugin and on a plugin of
    another marketplace."""
    from ziro.plugins import marketplace

    work = plugin_tree(plugin_env / "src", "dep")
    commit_all(work, "v1")
    git("tag", "dep--v1.0.0", cwd=work)
    pj = work / ".claude-plugin" / "plugin.json"
    pj.write_text(json.dumps({"name": "dep", "version": "1.4.0"}), encoding="utf-8")
    commit_all(work, "v14")
    git("tag", "dep--v1.4.0", cwd=work)
    pj.write_text(json.dumps({"name": "dep", "version": "2.0.0"}), encoding="utf-8")
    commit_all(work, "v2")
    git("tag", "dep--v2.0.0", cwd=work)
    bare_repo(work, plugin_env / "dep.git")
    # the fake remote: git's insteadOf maps https://git.example/ to the tmp dir
    monkeypatch.setenv("GIT_CONFIG_COUNT", "1")
    monkeypatch.setenv("GIT_CONFIG_KEY_0", f"url.{plugin_env}/.insteadOf")
    monkeypatch.setenv("GIT_CONFIG_VALUE_0", "https://git.example/")
    d = marketplace_dir(plugin_env / "mk", "acme", [
        {"name": "app", "source": "./plugins/app"},
        {"name": "dep", "source": {"source": "git", "url": "https://git.example/dep.git"}}])
    app = plugin_tree(d / "plugins", "app")
    (app / ".claude-plugin" / "plugin.json").write_text(json.dumps({
        "name": "app", "version": "1.0.0",
        "dependencies": [{"name": "dep", "version": "^1.0.0"}, "far@other"]}), encoding="utf-8")
    marketplace.add_marketplace("acme", str(d))
    o = marketplace_dir(plugin_env / "mo", "other", [{"name": "far", "source": "./plugins/far"}])
    plugin_tree(o / "plugins", "far")
    marketplace.add_marketplace("other", str(o))
    return d


def _app_manifest(market_dir: Path, dependencies: object) -> None:
    """The app's manifest: the dependencies it declares."""
    app = market_dir / "plugins" / "app"
    (app / ".claude-plugin" / "plugin.json").write_text(json.dumps({
        "name": "app", "version": "1.0.0", "dependencies": dependencies}), encoding="utf-8")


def test_dependency_installs_highest_matching_tag_and_respects_cross_rule(deps):
    from ziro.plugins import installer

    res = installer.install_from_arg("app@acme", consent=lambda m: "install")
    led = installer.list_installed()
    assert res.status == "installed" and led["acme/dep"]["version"] == "1.4.0"
    assert led["acme/dep"]["ref"] == "dep--v1.4.0"
    assert "acme/far" not in led and "other/far" not in led
    assert ('dependency "far" from marketplace "other" is not allowed '
            'by marketplace "acme"') in res.notes


def test_cross_marketplace_allowed_when_listed(deps):
    from ziro.plugins import installer, marketplace

    mj = deps / ".claude-plugin" / "marketplace.json"
    data = json.loads(mj.read_text())
    data["allowCrossMarketplaceDependenciesOn"] = ["other"]
    mj.write_text(json.dumps(data))
    marketplace.refresh("acme")
    installer.install_from_arg("app@acme", consent=lambda m: "install")
    assert "other/far" in installer.list_installed()


def test_a_dependency_is_asked_for_its_own_consent(deps):
    """The dependency gets the same consent a direct install would ask for."""
    from ziro.plugins import installer

    seen: list[str] = []

    def consent(manifest):
        seen.append(manifest.plugin_id)
        return "install"

    installer.install_from_arg("app@acme", consent=consent)
    assert seen == ["acme/app", "acme/dep"]


def test_a_dependency_that_fails_leaves_the_parent_off(deps, monkeypatch):
    """A dependency that cannot be installed leaves the parent installed but
    NOT active: the runtime drops a plugin whose dependency is missing."""
    from ziro.plugins import discovery, installer

    # the remote is gone: no tag can be read, so the dependency is not installed
    (deps.parent.parent / "dep.git").rename(deps.parent.parent / "dep.git.moved")
    res = installer.install_from_arg("app@acme", consent=lambda m: "install")
    assert res.status == "installed"
    assert "acme/dep" not in installer.list_installed()
    assert 'no tag of "dep" satisfies ^1.0.0' in res.notes
    discovery.reload_registry(claude_code_dir=deps.parent / "nocc")
    assert "acme/app" not in discovery.effective_active_ids(None)
    plugins = {p.id: p for p in discovery.get_registry().plugins()}
    assert any("off: dependency acme/dep is not installed" in e
               for e in plugins["acme/app"].import_errors)


def test_a_raw_install_has_no_marketplace_to_resolve_from(plugin_env):
    """A plugin installed from a raw source has no marketplace: a bare name
    resolves nowhere."""
    from ziro.plugins import installer

    src = plugin_tree(plugin_env / "src", "raw")
    (src / ".claude-plugin" / "plugin.json").write_text(json.dumps({
        "name": "raw", "version": "1.0.0", "dependencies": ["somewhere"]}), encoding="utf-8")
    res = installer.install_from_arg(str(src), consent=lambda m: "install")
    assert res.status == "installed"
    assert 'dependency "somewhere" has no marketplace to resolve from' in res.notes


def test_a_dependency_with_a_headers_helper_is_not_installed(plugin_env):
    """A headers helper is ask-first: a dependency install never asks."""
    from ziro.plugins import installer, marketplace

    d = marketplace_dir(plugin_env / "m", "acme", [
        {"name": "app", "source": "./plugins/app"},
        {"name": "dep", "source": {"source": "archive", "url": "https://d.example/p.zip",
                                   "headersHelper": "echo {}"}}])
    app = plugin_tree(d / "plugins", "app")
    (app / ".claude-plugin" / "plugin.json").write_text(json.dumps({
        "name": "app", "version": "1.0.0", "dependencies": ["dep"]}), encoding="utf-8")
    marketplace.add_marketplace("acme", str(d))
    res = installer.install_from_arg("app@acme", consent=lambda m: "install")
    assert res.status == "installed"
    assert "acme/dep" not in installer.list_installed()
    assert ('dependency "dep" needs a headersHelper and is not installed '
            'automatically') in res.notes


def test_a_dependency_of_a_blocked_marketplace_is_refused(plugin_env):
    """The marketplace policy applies to a dependency install too."""
    from ziro.plugins import installer, marketplace

    other = marketplace_dir(plugin_env / "mo", "other", [{"name": "far", "source": "./plugins/far"}])
    plugin_tree(other / "plugins", "far")
    d = marketplace_dir(plugin_env / "mk", "acme", [
        {"name": "app", "source": "./plugins/app"},
        {"name": "far", "source": "./plugins/far"}])
    app = plugin_tree(d / "plugins", "app")
    (app / ".claude-plugin" / "plugin.json").write_text(json.dumps({
        "name": "app", "version": "1.0.0", "dependencies": ["far@other"]}), encoding="utf-8")
    marketplace.add_marketplace("acme", str(d))
    marketplace.add_marketplace("other", str(other))
    mj = d / ".claude-plugin" / "marketplace.json"
    data = json.loads(mj.read_text())
    data["allowCrossMarketplaceDependenciesOn"] = ["other"]
    mj.write_text(json.dumps(data))
    marketplace.refresh("acme")
    # the enterprise policy blocks the marketplace the dependency comes from
    (plugin_env / "userhome" / ".claude").mkdir(parents=True, exist_ok=True)
    (plugin_env / "userhome" / ".claude" / "settings.json").write_text(json.dumps(
        {"blockedMarketplaces": [{"source": "directory",
                                  "path": other.resolve().as_posix()}]}), encoding="utf-8")
    res = installer.install_from_arg("app@acme", consent=lambda m: "install")
    assert res.status == "installed"
    assert "other/far" not in installer.list_installed()
    assert any('Marketplace "other" is blocked by enterprise policy' in note
               for note in res.notes)


def test_a_dependency_cycle_ends(plugin_env, monkeypatch):
    """A dependency that is already installed is skipped: a cycle ends."""
    from ziro.plugins import installer, marketplace

    # the dep depends on the app, and the app depends on the dep
    work = plugin_tree(plugin_env / "src", "dep")
    (work / ".claude-plugin" / "plugin.json").write_text(json.dumps({
        "name": "dep", "version": "1.0.0", "dependencies": ["app"]}), encoding="utf-8")
    commit_all(work, "v1")
    git("tag", "dep--v1.0.0", cwd=work)
    bare_repo(work, plugin_env / "dep.git")
    monkeypatch.setenv("GIT_CONFIG_COUNT", "1")
    monkeypatch.setenv("GIT_CONFIG_KEY_0", f"url.{plugin_env}/.insteadOf")
    monkeypatch.setenv("GIT_CONFIG_VALUE_0", "https://git.example/")
    d = marketplace_dir(plugin_env / "mk", "acme", [
        {"name": "app", "source": "./plugins/app"},
        {"name": "dep", "source": {"source": "git", "url": "https://git.example/dep.git"}}])
    plugin_tree(d / "plugins", "app")
    _app_manifest(d, ["dep"])
    marketplace.add_marketplace("acme", str(d))
    res = installer.install_from_arg("app@acme", consent=lambda m: "install")
    assert res.status == "installed"
    assert set(installer.list_installed()) == {"acme/app", "acme/dep"}


def test_a_version_range_on_a_local_source_is_ignored(plugin_env):
    """A range only applies to a git source: elsewhere it is ignored."""
    from ziro.plugins import installer, marketplace

    d = marketplace_dir(plugin_env / "m", "acme", [
        {"name": "app", "source": "./plugins/app"},
        {"name": "dep", "source": "./plugins/dep"}])
    app = plugin_tree(d / "plugins", "app")
    (app / ".claude-plugin" / "plugin.json").write_text(json.dumps({
        "name": "app", "version": "1.0.0",
        "dependencies": [{"name": "dep", "version": "^1.0.0"}]}), encoding="utf-8")
    plugin_tree(d / "plugins", "dep")
    marketplace.add_marketplace("acme", str(d))
    res = installer.install_from_arg("app@acme", consent=lambda m: "install")
    assert res.status == "installed"
    assert "acme/dep" in installer.list_installed()
    assert "version range ignored for dep (not a git source)" in res.notes


def test_no_tag_satisfies_the_range(deps):
    """A range that no tag satisfies installs nothing and says so."""
    from ziro.plugins import installer, marketplace

    _app_manifest(deps, [{"name": "dep", "version": "^9.0.0"}])
    marketplace.refresh("acme")
    res = installer.install_from_arg("app@acme", consent=lambda m: "install")
    assert res.status == "installed"
    assert "acme/dep" not in installer.list_installed()
    assert 'no tag of "dep" satisfies ^9.0.0' in res.notes


def test_the_dependent_is_not_installed_when_its_dependency_is_refused(plugin_env):
    """A refused marketplace stops the chain before anything is fetched."""
    from ziro.plugins import installer, marketplace

    d = marketplace_dir(plugin_env / "m", "acme", [
        {"name": "app", "source": "./plugins/app"},
        {"name": "dep", "source": "./plugins/dep"}])
    app = plugin_tree(d / "plugins", "app")
    (app / ".claude-plugin" / "plugin.json").write_text(json.dumps({
        "name": "app", "version": "1.0.0", "dependencies": ["ghost"]}), encoding="utf-8")
    marketplace.add_marketplace("acme", str(d))
    res = installer.install_from_arg("app@acme", consent=lambda m: "install")
    assert res.status == "installed"
    assert 'plugin "ghost" is not offered by marketplace "acme"' in res.notes
