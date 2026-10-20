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


# --- fix batch 9: hostile tags, the sha pin, one level, renames, notes --------

def test_a_hostile_version_never_raises():
    from ziro.plugins.semver import best_tag, parse_version, satisfies
    huge = "9" * 5000
    assert parse_version(f"1.{huge}") is None
    assert parse_version("1." + "2" * 70) is None
    assert satisfies(f"1.{huge}", "^1.0.0") is False
    assert satisfies("1.2.3", f"^1.{huge}") is False
    assert satisfies("1.2.3", "^" + "1" * 5000) is False
    tags = [f"refs/tags/dep--v{huge}", f"refs/tags/dep--v1.{huge}.0", "refs/tags/dep--v1.2.0"]
    assert best_tag(tags, "dep", "*") == "dep--v1.2.0"        # the hostile tags are skipped
    assert best_tag(tags[:2], "dep", "*") is None


@pytest.mark.parametrize("v,r,ok", [
    ("1.2.3", ">= 1.2.3", True), ("1.2.2", ">= 1.2.3", False), ("1.2.3", "v1.2.3", True),
    ("1.5.0", "^ 1.2.0", True), ("1.2.3", ">=1.0.0 < 2.0.0", True)])
def test_the_range_grammar_takes_a_spaced_operator_and_a_v_prefix(v, r, ok):
    from ziro.plugins.semver import satisfies
    assert satisfies(v, r) is ok


def test_a_hostile_tag_from_the_remote_is_a_note_not_a_crash(deps, monkeypatch):
    from ziro.plugins import installer

    huge = "9" * 5000
    monkeypatch.setattr(installer, "_git_tags", lambda url, pattern: [
        f"refs/tags/dep--v{huge}", "refs/tags/dep--v1.4.0", f"refs/tags/dep--v1.{huge}"])
    res = installer.install_from_arg("app@acme", consent=lambda m: "install")
    assert res.status == "installed"
    assert installer.list_installed()["acme/dep"]["ref"] == "dep--v1.4.0"
    monkeypatch.setattr(installer, "_git_tags", lambda url, pattern: [f"refs/tags/dep--v{huge}"])
    installer.remove("acme/dep")
    res = installer.install_from_arg("app@acme", consent=lambda m: "install")
    assert res.status == "installed" and 'no tag of "dep" satisfies ^1.0.0' in res.notes


def test_a_semver_error_inside_the_dependency_step_is_a_note(deps, monkeypatch):
    from ziro.plugins import installer, semver

    def boom(*a, **k):
        raise ValueError("Exceeds the limit (4300 digits)")

    monkeypatch.setattr(semver, "best_tag", boom)
    res = installer.install_from_arg("app@acme", consent=lambda m: "install")
    assert res.status == "installed" and 'no tag of "dep" satisfies ^1.0.0' in res.notes


def test_the_tag_list_read_from_a_remote_is_capped(monkeypatch):
    from types import SimpleNamespace

    from ziro.plugins import fetchers, installer

    out = "\n".join(f"{'a' * 40}\trefs/tags/dep--v1.0.{i}" for i in range(installer.MAX_REMOTE_TAGS * 3))
    out += "\n" + f"{'a' * 40}\trefs/tags/dep--v" + "9" * 5000
    monkeypatch.setattr(fetchers, "run_git", lambda *a, **k: SimpleNamespace(stdout=out))
    monkeypatch.setattr(fetchers, "validate_git_url", lambda url: url)
    assert len(installer._git_tags("https://git.example/dep.git", "refs/tags/dep--v*")) == installer.MAX_REMOTE_TAGS


def _pin_dep(deps, plugin_env, tag):
    sha = git("rev-parse", f"{tag}^{{commit}}", cwd=plugin_env / "dep.git")
    mj = deps / ".claude-plugin" / "marketplace.json"
    data = json.loads(mj.read_text())
    next(e for e in data["plugins"] if e["name"] == "dep")["source"]["sha"] = sha
    mj.write_text(json.dumps(data))
    from ziro.plugins import marketplace
    marketplace.refresh("acme")
    return sha


def test_a_range_dependency_keeps_the_entrys_sha_pin(deps, plugin_env):
    from ziro.plugins import installer

    sha = _pin_dep(deps, plugin_env, "dep--v1.0.0")
    res = installer.install_from_arg("app@acme", consent=lambda m: "install")
    assert res.status == "installed"
    dep = installer.list_installed()["acme/dep"]
    assert dep["spec"]["sha"] == sha and dep["version"] == "1.0.0"        # the pin, not the newest tag


def test_a_sha_pinned_dependency_outside_the_range_is_refused(deps, plugin_env):
    from ziro.plugins import installer

    _pin_dep(deps, plugin_env, "dep--v2.0.0")
    res = installer.install_from_arg("app@acme", consent=lambda m: "install")
    assert res.status == "installed" and "acme/dep" not in installer.list_installed()
    assert ('dependency "dep" is pinned to a commit at version 2.0.0, which does not satisfy ^1.0.0'
            in res.notes)
    assert not (Path(installer._plugins_dir("user")) / ".staging").exists()


def test_an_installed_dependency_at_the_wrong_version_gets_a_note(deps):
    from ziro.plugins import installer

    installer.install_from_arg("dep@acme", consent=lambda m: "install")   # the entry's HEAD: 2.0.0
    assert installer.list_installed()["acme/dep"]["version"] == "2.0.0"
    res = installer.install_from_arg("app@acme", consent=lambda m: "install")
    assert 'dependency "dep" is installed at 2.0.0, which does not satisfy ^1.0.0' in res.notes
    assert installer.list_installed()["acme/dep"]["version"] == "2.0.0"   # left alone


def test_only_the_named_plugins_dependencies_are_installed(plugin_env):
    from ziro.plugins import installer, marketplace

    d = marketplace_dir(plugin_env / "m", "acme", [
        {"name": n, "source": f"./plugins/{n}"} for n in ("app", "l1", "l2")])
    for n in ("app", "l1", "l2"):
        plugin_tree(d / "plugins", n)
    for n, dep in (("app", "l1"), ("l1", "l2")):
        (d / "plugins" / n / ".claude-plugin" / "plugin.json").write_text(
            json.dumps({"name": n, "version": "1.0.0", "dependencies": [dep]}), encoding="utf-8")
    marketplace.add_marketplace("acme", str(d))
    res = installer.install_from_arg("app@acme", consent=lambda m: "install")
    assert set(installer.list_installed()) == {"acme/app", "acme/l1"}
    assert '"acme/l1" has dependencies of its own: they are not installed automatically' in res.notes


def _renamed(plugin_env):
    from ziro.plugins import marketplace

    d = marketplace_dir(plugin_env / "m", "acme", [
        {"name": "app", "source": "./plugins/app"}, {"name": "newdep", "source": "./plugins/newdep"}])
    plugin_tree(d / "plugins", "app")
    plugin_tree(d / "plugins", "newdep")
    (d / "plugins" / "app" / ".claude-plugin" / "plugin.json").write_text(
        json.dumps({"name": "app", "version": "1.0.0", "dependencies": ["dep"]}), encoding="utf-8")
    mj = d / ".claude-plugin" / "marketplace.json"
    data = json.loads(mj.read_text()); data["renames"] = {"dep": "newdep"}
    mj.write_text(json.dumps(data))
    marketplace.add_marketplace("acme", str(d))


def test_a_dependency_through_a_rename_is_one_ledger_id(plugin_env):
    from ziro.plugins import installer

    _renamed(plugin_env)
    installer.install_from_arg("app@acme", consent=lambda m: "install")
    assert set(installer.list_installed()) == {"acme/app", "acme/dep"}
    assert installer.list_installed()["acme/dep"]["entry_name"] == "newdep"
    installer.install_from_arg("newdep@acme", consent=lambda m: "install")      # the same plugin, by its new name
    assert set(installer.list_installed()) == {"acme/app", "acme/dep"}


def test_a_renamed_dependency_that_is_installed_under_its_new_name_is_not_installed_twice(plugin_env):
    from ziro.plugins import installer

    _renamed(plugin_env)
    installer.install_from_arg("newdep@acme", consent=lambda m: "install")
    res = installer.install_from_arg("app@acme", consent=lambda m: "install")
    assert set(installer.list_installed()) == {"acme/app", "acme/newdep"}
    assert 'dependency "dep" is already installed as "acme/newdep"' in res.notes


def test_a_refused_dependency_note_is_reported_once(plugin_env):
    from ziro.plugins import installer, marketplace

    d = marketplace_dir(plugin_env / "m", "acme", [
        {"name": "app", "source": "./plugins/app"}, {"name": "ok", "source": "./plugins/ok"},
        {"name": "ok2", "source": "./plugins/ok2"}])
    for n in ("app", "ok", "ok2"):
        plugin_tree(d / "plugins", n)
    (d / "plugins" / "app" / ".claude-plugin" / "plugin.json").write_text(json.dumps({
        "name": "app", "version": "1.0.0", "dependencies": ["ghost1", "ghost2", "ok", "ok2"]}), encoding="utf-8")
    marketplace.add_marketplace("acme", str(d))
    res = installer.install_from_arg("app@acme", consent=lambda m: "install")
    assert len(res.notes) == len(set(res.notes))
    assert 'plugin "ghost1" is not offered by marketplace "acme"' in res.notes
    assert {"acme/ok", "acme/ok2"} <= set(installer.list_installed())


def test_a_staging_failure_of_a_dependency_is_a_note_not_a_crash(deps, monkeypatch):
    from ziro.plugins import installer

    installer.install_from_arg("app@acme", consent=lambda m: "install")
    installer.remove("acme/dep")

    def boom(*a, **k):
        raise RuntimeError("no project (.ziro) layer for a project-scope install")

    monkeypatch.setattr(installer, "stage_listing", boom)
    staged, notes = installer.next_dependency_stage("acme/app")
    assert staged is None and notes
