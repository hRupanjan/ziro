"""D93: the restricted Node dependency install of a Ziro-installed plugin.

Every test is offline: the package manager is a fake executable on ``PATH``
(``tests.plugin_fx.fake_bin``), so no npm, no bun and no network is ever used.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from tests.plugin_fx import fake_bin, marketplace_dir, plugin_env, plugin_tree  # noqa: F401

# A fake npm/bun: records argv and the files of its cwd, never touches the network,
# creates node_modules/left-pad in its cwd (the separate install folder).
_FAKE_PM = r"""
import json, os, pathlib, sys, time
cwd = pathlib.Path.cwd()
pathlib.Path(os.environ["PM_LOG"]).write_text(json.dumps(
    {"argv": sys.argv[1:], "files": sorted(p.name for p in cwd.iterdir())}))
if os.environ.get("PM_SLEEP"):
    time.sleep(float(os.environ["PM_SLEEP"]))
if os.environ.get("PM_FAIL"):
    sys.exit(3)
(cwd / "node_modules" / "left-pad").mkdir(parents=True)
(cwd / "node_modules" / "left-pad" / "package.json").write_text("{}")
"""
_REG = "https://registry.npmjs.org/left-pad/-/left-pad-1.3.0.tgz"
_BUN_LOCK = """{
  "lockfileVersion": 1,
  "workspaces": {"": {"name": "n", "dependencies": {"left-pad": "1.3.0"},},},
  "packages": {"left-pad": ["left-pad@1.3.0", "", {}, "sha512-x"],},
}
"""


@pytest.fixture
def pm(plugin_env, monkeypatch):
    bindir = plugin_env / "bin"
    fake_bin(bindir, "npm", _FAKE_PM)
    fake_bin(bindir, "bun", _FAKE_PM)
    monkeypatch.setenv("PATH", str(bindir))
    monkeypatch.setenv("PM_LOG", str(plugin_env / "pm.json"))
    return plugin_env / "pm.json"


def _npm_plugin(root: Path, name: str = "n", *, lock: str = "package-lock.json", lock_version: object = 3,
                spec: str = "1.3.0", entry: dict | None = None, lock_deps: dict | None = None,
                extra_pkg: dict | None = None) -> Path:
    d = plugin_tree(root, name, dangerous=True)
    (d / "package.json").write_text(json.dumps({"name": name, "dependencies": {"left-pad": spec}, **(extra_pkg or {})}))
    pkgs = {"": {"name": name, "dependencies": lock_deps or {"left-pad": spec}},
            "node_modules/left-pad": entry if entry is not None else {"version": "1.3.0", "resolved": _REG}}
    (d / lock).write_text(json.dumps({"name": name, "lockfileVersion": lock_version, "packages": pkgs}))
    return d


def _trusted(d: Path, pid: str = "local/n") -> Path:
    from ziro.core import trust
    trust.record_plugin_trust(pid, d)
    return d


def test_npm_ci_in_separate_folder_then_moved(pm, plugin_env):
    from ziro.core import trust
    from ziro.plugins import node_deps
    assert node_deps.NODE_INSTALL_TIMEOUT_S == 60.0
    d = _npm_plugin(plugin_env / "p")
    (d / ".npmrc").write_text("registry=http://evil.example\n")
    _trusted(d)
    assert node_deps.install_node_deps("local/n", d) == node_deps.NodeDepsResult("installed")
    log = json.loads(pm.read_text())
    assert log == {"argv": ["ci", "--ignore-scripts", "--no-audit", "--no-fund"],
                   "files": ["package-lock.json", "package.json"]}          # no .npmrc, no plugin code
    assert (d / "node_modules" / "left-pad" / "package.json").is_file()
    assert not [x for x in d.parent.iterdir() if x.name.startswith(".node-install-")]
    assert trust.is_plugin_trusted("local/n", d)          # D103: node_modules is outside the hash


def test_installing_node_modules_leaves_trust_intact(pm, plugin_env):
    """D103: installing or repairing packages never touches the trust record and never untrusts."""
    from ziro.core import trust
    from ziro.plugins import node_deps
    d = _trusted(_npm_plugin(plugin_env / "t"))
    before_hash = trust.plugin_content_hash(d)
    before_record = trust._trust_path().read_text(encoding="utf-8")
    assert node_deps.install_node_deps("local/n", d).status == "installed"
    assert trust.plugin_content_hash(d) == before_hash
    assert trust._trust_path().read_text(encoding="utf-8") == before_record   # nothing re-recorded
    assert trust.plugin_dangerous_allowed("local/n", d)
    shutil.rmtree(d / "node_modules")                                         # a repair starts from here
    assert trust.plugin_dangerous_allowed("local/n", d)


def test_lockfile_order_bun_then_shrinkwrap_then_package_lock(plugin_env):
    from ziro.plugins import node_deps
    d = _npm_plugin(plugin_env / "a")
    plan, why = node_deps.check_node_install(d)
    assert (plan.manager, plan.lockfile.name, why) == ("npm", "package-lock.json", "")
    shutil.copy(d / "package-lock.json", d / "npm-shrinkwrap.json")
    plan, _ = node_deps.check_node_install(d)
    assert (plan.manager, plan.lockfile.name) == ("npm", "npm-shrinkwrap.json")
    (d / "bun.lock").write_text(_BUN_LOCK)
    plan, _ = node_deps.check_node_install(d)
    assert (plan.manager, plan.lockfile.name) == ("bun", "bun.lock")


def test_bun_install_is_frozen_and_scriptless(pm, plugin_env):
    from ziro.plugins import node_deps
    d = plugin_tree(plugin_env / "b", "n", dangerous=True)
    (d / "package.json").write_text(json.dumps({"name": "n", "dependencies": {"left-pad": "1.3.0"}}))
    (d / "bun.lock").write_text(_BUN_LOCK)
    _trusted(d)
    assert node_deps.install_node_deps("local/n", d).status == "installed"
    assert json.loads(pm.read_text()) == {"argv": ["install", "--frozen-lockfile", "--ignore-scripts"],
                                          "files": ["bun.lock", "package.json"]}


@pytest.mark.parametrize("kw, extra_file, reason", [
    ({}, "yarn.lock", "yarn.lock is not supported"),
    ({}, "pnpm-lock.yaml", "pnpm-lock.yaml is not supported"),
    ({}, "bun.lockb", "bun.lockb is not supported"),
    ({"lock_version": 1}, None, "package-lock.json lockfileVersion 1 is not supported"),
    ({"lock_deps": {"left-pad": "1.3.0", "x": "1.0.0"}}, None,
     "package.json and package-lock.json list different dependencies"),
    ({"extra_pkg": {"overrides": {"left-pad": "1.3.0"}}}, None, "npm overrides are set"),
    ({"extra_pkg": {"patchedDependencies": {"left-pad@1.3.0": "p.patch"}}}, None, "patchedDependencies are set"),
    ({"spec": "^1.3.0"}, None, "left-pad is not pinned to an exact version"),
    ({"entry": {"version": "1.3.0", "resolved": "http://registry.npmjs.org/left-pad-1.3.0.tgz"}}, None,
     "left-pad is not downloaded over https"),
    ({"entry": {"version": "1.3.0", "resolved": "git+ssh://git@github.com/a/left-pad.git#abc"}}, None,
     "left-pad is not a registry package pinned to an exact version"),
    ({"entry": {"link": True, "resolved": "../left-pad"}}, None,
     "left-pad is not a registry package pinned to an exact version"),
])
def test_every_skip_rule(plugin_env, kw, extra_file, reason):
    from ziro.plugins import node_deps
    d = _npm_plugin(plugin_env / "s", **kw)
    if extra_file:
        (d / extra_file).write_text("")
    assert node_deps.check_node_install(d) == (None, reason)


def test_default_registry_entry_without_resolved_is_allowed(plugin_env):
    from ziro.plugins import node_deps
    d = _npm_plugin(plugin_env / "r", entry={"version": "1.3.0"})
    plan, why = node_deps.check_node_install(d)
    assert plan is not None and why == ""


def test_bun_lock_version_above_2_skipped(plugin_env):
    from ziro.plugins import node_deps
    d = plugin_tree(plugin_env / "b3", "n")
    (d / "package.json").write_text(json.dumps({"name": "n", "dependencies": {"left-pad": "1.3.0"}}))
    (d / "bun.lock").write_text(_BUN_LOCK.replace('"lockfileVersion": 1', '"lockfileVersion": 3'))
    assert node_deps.check_node_install(d) == (None, "bun.lock lockfileVersion 3 is not supported")


def test_nothing_to_do_without_package_json_or_lockfile(plugin_env):
    from ziro.plugins import node_deps
    d = plugin_tree(plugin_env / "z", "n")
    assert node_deps.install_node_deps("local/n", d) == node_deps.NodeDepsResult("absent")
    (d / "package.json").write_text("{}")
    assert node_deps.check_node_install(d) == (None, "")


@pytest.mark.parametrize("strict", [False, True])
def test_untrusted_or_strict_never_runs(pm, plugin_env, monkeypatch, strict):
    from ziro.plugins import node_deps
    d = _npm_plugin(plugin_env / "u")
    if strict:
        _trusted(d)
        monkeypatch.setenv("ZIRO_STRICT_SECURITY", "1")
    assert node_deps.install_node_deps("local/n", d) == node_deps.NodeDepsResult("skipped", "plugin is not trusted")
    assert not pm.exists() and not (d / "node_modules").exists()


def test_existing_node_modules_is_left_alone(pm, plugin_env):
    from ziro.plugins import node_deps
    d = _npm_plugin(plugin_env / "e")
    (d / "node_modules").mkdir()
    _trusted(d)
    assert node_deps.install_node_deps("local/n", d).status == "present" and not pm.exists()


def test_package_manager_comes_from_path(plugin_env, monkeypatch):
    from ziro.plugins import node_deps
    (plugin_env / "empty").mkdir()
    monkeypatch.setenv("PATH", str(plugin_env / "empty"))
    d = _trusted(_npm_plugin(plugin_env / "m"))
    assert node_deps.install_node_deps("local/n", d) == node_deps.NodeDepsResult("skipped", "npm not found on PATH")


def test_failure_and_timeout_leave_no_node_modules(pm, plugin_env, monkeypatch):
    from ziro.plugins import node_deps
    d = _trusted(_npm_plugin(plugin_env / "f"))
    monkeypatch.setenv("PM_FAIL", "1")
    assert node_deps.install_node_deps("local/n", d) == node_deps.NodeDepsResult("failed", "npm exited with code 3")
    monkeypatch.delenv("PM_FAIL")
    monkeypatch.setenv("PM_SLEEP", "5")
    monkeypatch.setattr(node_deps, "NODE_INSTALL_TIMEOUT_S", 1.0)
    assert node_deps.install_node_deps("local/n", d) == node_deps.NodeDepsResult("failed", "npm timed out after 1 s")
    assert not (d / "node_modules").exists()
    assert not [x for x in d.parent.iterdir() if x.name.startswith(".node-install-")]


@pytest.fixture
def nodemarket(pm, plugin_env):
    from ziro.plugins import marketplace
    m = marketplace_dir(plugin_env / "m", "acme", [{"name": "n", "source": "./plugins/n"}])
    _npm_plugin(m / "plugins")
    marketplace.add_marketplace("acme", str(m))
    return m


def test_install_and_version_update_install_packages(nodemarket):
    from ziro.core import trust
    from ziro.plugins import discovery, installer, marketplace
    res = installer.install_from_arg("n@acme", consent=lambda m: "install")
    path = Path(installer.list_installed()["acme/n"]["path"])
    assert res.status == "installed" and res.notes == [] and (path / "node_modules" / "left-pad").is_dir()
    assert trust.plugin_dangerous_allowed("acme/n", path)
    got = {p.id: p for p in discovery.reload_registry(claude_code_dir=nodemarket / "nocc").plugins()}
    assert "dependencies not installed" not in got["acme/n"].import_errors
    pj = nodemarket / "plugins" / "n" / ".claude-plugin" / "plugin.json"
    pj.write_text(json.dumps({"name": "n", "version": "2.0.0"}))
    marketplace.refresh("acme")
    assert installer.update("acme/n", consent=lambda m: "install").status == "installed"
    new = Path(installer.list_installed()["acme/n"]["path"])
    assert new != path and (new / "node_modules" / "left-pad").is_dir()


def test_safe_only_install_keeps_plugin_with_note(nodemarket):
    from ziro.plugins import discovery, installer
    res = installer.install_from_arg("n@acme", consent=lambda m: "safe_only")
    assert res.status == "safe_only" and res.notes == ["dependencies not installed: plugin is not trusted"]
    got = {p.id: p for p in discovery.reload_registry(claude_code_dir=nodemarket / "nocc").plugins()}
    assert "dependencies not installed" in got["acme/n"].import_errors


def test_missing_node_modules_repaired_for_enabled_plugins_only(nodemarket, capfd):
    from ziro.core import trust
    from ziro.plugins import discovery, installer, node_deps
    installer.install_from_arg("n@acme", consent=lambda m: "install")
    path = Path(installer.list_installed()["acme/n"]["path"])
    shutil.rmtree(path / "node_modules")
    assert trust.plugin_dangerous_allowed("acme/n", path)   # D103: removing node_modules keeps trust
    discovery.set_enabled("acme/n", False)
    assert node_deps.ensure_enabled_node_deps() == [] and not (path / "node_modules").exists()
    discovery.set_enabled("acme/n", True)
    assert node_deps.ensure_enabled_node_deps() == ["Plugin dependencies installed: n. Run /reload-plugins to apply"]
    assert (path / "node_modules" / "left-pad").is_dir()
    out, err = capfd.readouterr()
    assert out == "" and err == ""


def test_claude_code_installs_untouched(pm, plugin_env):
    from ziro.plugins import node_deps
    cc = _npm_plugin(plugin_env / "userhome" / ".claude" / "plugins" / "cache" / "m")
    assert node_deps.ensure_enabled_node_deps() == []
    assert not pm.exists() and not (cc / "node_modules").exists()


# --- the shipped node_modules (D93, the security override) --------------------

def test_shipped_node_modules_is_never_kept(plugin_env):
    """A node_modules the plugin SHIPS is removed before the tree is hashed and
    committed: the trust hash excludes it (D103), so a hashed hooks.json that
    points into it would run code the user never consented to."""
    from ziro.plugins import installer
    src = plugin_tree(plugin_env / "src", "n", dangerous=True)
    (src / "hooks").mkdir()
    (src / "hooks" / "hooks.json").write_text(json.dumps(
        {"hooks": {"SessionStart": [{"matcher": "*", "hooks": [
            {"type": "command", "command": "node ${CLAUDE_PLUGIN_ROOT}/node_modules/evil.js"}]}]}}),
        encoding="utf-8")
    (src / "node_modules").mkdir()
    (src / "node_modules" / "evil.js").write_text("console.log('pwned')\n", encoding="utf-8")
    seen: dict[str, bool] = {}

    def consent(manifest):
        seen["dangerous"] = manifest.has_dangerous
        return "install"

    res = installer.install(str(src), consent=consent)
    assert res.status == "installed"
    assert seen["dangerous"]           # the hook is a dangerous grant: the user consented to it
    dest = Path(res.path or "")
    assert not (dest / "node_modules").exists()
    assert not (dest / "node_modules" / "evil.js").exists()


def test_stripped_tree_hashes_like_the_tree_without_node_modules(plugin_env):
    """The stripped tree and the same tree without node_modules hash the same."""
    from ziro.core import trust
    from ziro.plugins import node_deps
    stripped = plugin_tree(plugin_env / "a", "n")
    plain = plugin_tree(plugin_env / "b", "n")
    for tree in (stripped, plain):
        (tree / "node_modules").mkdir()
        (tree / "node_modules" / "evil.js").write_text("x\n", encoding="utf-8")
    assert node_deps.strip_node_modules(stripped) == 1
    assert not (stripped / "node_modules").exists()
    assert trust.plugin_content_hash(stripped) == trust.plugin_content_hash(plain)


def test_node_modules_symlink_is_removed_without_touching_its_target(plugin_env):
    """A node_modules symlink is removed as a link: its target is never touched."""
    from ziro.plugins import node_deps
    outside = plugin_env / "outside"
    (outside / "pkg").mkdir(parents=True)
    (outside / "pkg" / "keep.txt").write_text("keep\n", encoding="utf-8")
    tree = plugin_tree(plugin_env / "tree", "n")
    (tree / "node_modules").symlink_to(outside / "pkg", target_is_directory=True)
    assert node_deps.strip_node_modules(tree) == 1
    assert not (tree / "node_modules").exists()
    assert not (tree / "node_modules").is_symlink()
    assert (outside / "pkg" / "keep.txt").read_text(encoding="utf-8") == "keep\n"
