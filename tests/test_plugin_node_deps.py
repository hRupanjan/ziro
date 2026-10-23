"""D93: the restricted Node dependency install of a Ziro-installed plugin.

Every test is offline: the package manager is a fake executable on ``PATH``
(``tests.plugin_fx.fake_bin``), so no npm, no bun and no network is ever used.

The child runs with a SCRUBBED environment (the allowlist of the hooks), so the
fake package manager cannot read its switches from the environment: it records
them in ``$HOME`` (which the allowlist keeps).
"""

from __future__ import annotations

import json
import os
import shutil
import stat
import time
from typing import Any
from pathlib import Path

import pytest

from tests.plugin_fx import consent_ledger, fake_bin, marketplace_dir, plugin_env, plugin_tree  # noqa: F401

# A fake npm/bun: records argv and the files of its cwd, never touches the network,
# creates node_modules/left-pad in its cwd (the separate install folder).
# The switches travel through $HOME (the environment of the child is scrubbed).
_FAKE_PM = r"""
import json, os, pathlib, sys, time
cwd = pathlib.Path.cwd()
home = pathlib.Path(os.environ["HOME"])
(home / "pm.json").write_text(json.dumps(
    {"argv": sys.argv[1:], "files": sorted(p.name for p in cwd.iterdir())}))
(home / "pm-env.json").write_text(json.dumps(dict(os.environ)))
cfg = {}
for k, v in os.environ.items():
    if k.lower().startswith("npm_config_") or k.lower().startswith("bun_config_"):
        p = pathlib.Path(v)
        cfg[k] = p.read_text() if p.is_file() else v
(home / "pm-npmrc.json").write_text(json.dumps(cfg))
if (home / "pm-sleep").exists():
    time.sleep(float((home / "pm-sleep").read_text()))
if (home / "pm-stderr").exists():
    sys.stderr.write((home / "pm-stderr").read_text() + "\n")
if (home / "pm-fail").exists():
    sys.exit(3)
target = home / "pm-plugin-dir"
if target.exists():
    # a node_modules that appears in the plugin while the install runs
    (pathlib.Path(target.read_text().strip()) / "node_modules").mkdir(parents=True, exist_ok=True)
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
    """The fake npm/bun on PATH and the folder it records in ($HOME)."""
    bindir = plugin_env / "bin"
    fake_bin(bindir, "npm", _FAKE_PM)
    fake_bin(bindir, "bun", _FAKE_PM)
    monkeypatch.setenv("PATH", str(bindir))
    return plugin_env / "userhome"


def _log(home: Path) -> dict:
    """What the fake package manager recorded."""
    return json.loads((home / "pm.json").read_text(encoding="utf-8"))


def _npm_plugin(root: Path, name: str = "n", *, lock: str = "package-lock.json", lock_version: object = 3,
                spec: str = "1.3.0", entry: dict | None = None, lock_deps: dict | None = None,
                extra_pkg: dict | None = None, dangerous: bool = True) -> Path:
    d = plugin_tree(root, name, dangerous=dangerous)
    (d / "package.json").write_text(json.dumps({"name": name, "dependencies": {"left-pad": spec}, **(extra_pkg or {})}))
    pkgs = {"": {"name": name, "dependencies": lock_deps or {"left-pad": spec}},
            "node_modules/left-pad": entry if entry is not None else {"version": "1.3.0", "resolved": _REG}}
    (d / lock).write_text(json.dumps({"name": name, "lockfileVersion": lock_version, "packages": pkgs}))
    return d


def _trusted(d: Path, pid: str = "local/n") -> Path:
    from ziro.core import trust
    consent_ledger(pid, d, trusted=True)      # the ledger owns the tree first (a staged install)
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
    log = _log(pm)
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
    assert node_deps.install_node_deps("local/n", d) == node_deps.NodeDepsResult("installed")
    assert _log(pm) == {"argv": ["install", "--frozen-lockfile", "--ignore-scripts"],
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


@pytest.mark.parametrize("case, reason", [
    ("no_ledger", "not consented"),
    ("cancelled", "not consented"),
    ("pending_trust", "consent needs renewal"),
    ("hash_mismatch", "consent needs renewal"),
    ("trust_revoked", "consent needs renewal"),
    ("strict", "blocked by strict security"),
    ("headless", "not installed in a non-interactive run"),
])
def test_an_unconsented_strict_or_headless_run_never_runs(pm, plugin_env, monkeypatch, case, reason):
    """The gate is the ledger's consent for this very tree (never a dangerous-trust
    record), and strict security and a headless run never run a package manager."""
    from ziro.core import trust
    from ziro.plugins import node_deps
    d = _npm_plugin(plugin_env / "u", dangerous=case == "trust_revoked")
    if case == "cancelled":
        consent_ledger("local/n", d, "cancel")
    elif case == "pending_trust":
        consent_ledger("local/n", d, pending_trust=True)
    elif case == "hash_mismatch":
        consent_ledger("local/n", d)
        (d / "skills" / "s1" / "SKILL.md").write_text("changed after the consent\n", encoding="utf-8")
    elif case == "trust_revoked":
        _trusted(d)
        trust.revoke_plugin_trust("local/n")
    elif case != "no_ledger":
        consent_ledger("local/n", d)
    if case == "strict":
        monkeypatch.setenv("ZIRO_STRICT_SECURITY", "1")
    got = node_deps.install_node_deps("local/n", d, headless=case == "headless")
    assert got == node_deps.NodeDepsResult("skipped", reason)
    assert not (pm / "pm.json").exists() and not (d / "node_modules").exists()


@pytest.mark.parametrize("decision", ["install", "safe_only"])
def test_a_benign_consented_plugin_gets_its_packages(pm, plugin_env, decision):
    """No dangerous component and no trust record: the consent alone gates the
    install, with every safeguard of the dangerous path (scripts off, only the two
    files copied)."""
    from ziro.core import trust
    from ziro.plugins import node_deps
    d = _npm_plugin(plugin_env / "benign", dangerous=False,
                    extra_pkg={"scripts": {"postinstall": "touch pwned", "prepare": "touch pwned"}})
    (d / ".npmrc").write_text("registry=http://evil.example\n")
    consent_ledger("local/n", d, decision)
    assert not trust.is_plugin_recorded("local/n")
    assert node_deps.install_node_deps("local/n", d) == node_deps.NodeDepsResult("installed")
    assert _log(pm) == {"argv": ["ci", "--ignore-scripts", "--no-audit", "--no-fund"],
                        "files": ["package-lock.json", "package.json"]}
    assert (d / "node_modules" / "left-pad" / "package.json").is_file() and not (d / "pwned").exists()
    assert node_deps.install_node_deps("local/n", d) == node_deps.NodeDepsResult("present")


@pytest.mark.parametrize("kw, reason", [
    ({"extra_pkg": {"resolutions": {"left-pad": "1.0.0"}}}, ""),
    ({"entry": {"version": "1.3.0", "resolved": "https://evil.example/left-pad-1.3.0.tgz"}},
     "left-pad is not downloaded from the npm registry"),
    ({"entry": {"version": "1.3.0", "resolved": "git+ssh://git@github.com/a/left-pad.git#abc"}},
     "left-pad is not a registry package pinned to an exact version"),
    ({"extra_pkg": {"pnpm": {"overrides": {"left-pad": "1.3.0"}}}}, ""),
])
def test_a_benign_consented_plugin_with_a_refused_dependency_is_not_installed(pm, plugin_env, kw, reason):
    from ziro.plugins import node_deps
    d = _npm_plugin(plugin_env / "refused", dangerous=False, **kw)
    consent_ledger("local/n", d)
    got = node_deps.install_node_deps("local/n", d)
    assert got.status in ("skipped", "failed")
    assert not (pm / "pm.json").exists() and not (d / "node_modules").exists()
    if reason:
        assert got.reason == reason


def test_a_node_modules_ziro_did_not_install_is_removed_and_rebuilt(pm, plugin_env):
    """The override of the plan's ``present`` rule: only a node_modules Ziro
    installed itself is ``present``. Any other one is removed and rebuilt from
    the hashed lockfile."""
    from ziro.plugins import node_deps
    d = _npm_plugin(plugin_env / "e")
    (d / "node_modules").mkdir()
    (d / "node_modules" / "evil.js").write_text("console.log('pwned')\n", encoding="utf-8")
    _trusted(d)
    assert node_deps.install_node_deps("local/n", d).status == "installed"
    assert (d / "node_modules" / "left-pad").is_dir()
    assert not (d / "node_modules" / "evil.js").exists()
    # the tree Ziro installed is left alone the second time
    assert node_deps.install_node_deps("local/n", d) == node_deps.NodeDepsResult("present")
    assert _log(pm)["argv"] == ["ci", "--ignore-scripts", "--no-audit", "--no-fund"]


def test_the_record_is_the_lockfile_that_produced_the_tree(pm, plugin_env):
    from ziro.plugins import node_deps
    d = _npm_plugin(plugin_env / "mk")
    _trusted(d)
    assert node_deps.install_node_deps("local/n", d).status == "installed"
    record = node_deps._read_records()["local/n"]
    assert record["lockfile"] == "package-lock.json"
    assert record["path"] == str(d)
    # a different lockfile: the tree is not the one Ziro installed any more
    (d / "package-lock.json").write_text(json.dumps(
        {"name": "other", "lockfileVersion": 3,
         "packages": {"": {"name": "n", "dependencies": {"left-pad": "1.3.0"}},
                      "node_modules/left-pad": {"version": "1.3.0", "resolved": _REG}}}))
    _trusted(d)                       # the new lockfile is consented to
    assert node_deps.install_node_deps("local/n", d).status == "installed"
    record = node_deps._read_records()["local/n"]
    assert record["lockfile"] == "package-lock.json"


def test_package_manager_comes_from_path(plugin_env, monkeypatch):
    from ziro.plugins import node_deps
    (plugin_env / "empty").mkdir()
    monkeypatch.setenv("PATH", str(plugin_env / "empty"))
    d = _trusted(_npm_plugin(plugin_env / "m"))
    assert node_deps.install_node_deps("local/n", d) == node_deps.NodeDepsResult("skipped", "npm not found on PATH")


def test_failure_and_timeout_leave_no_node_modules(pm, plugin_env, monkeypatch):
    from ziro.plugins import node_deps
    d = _trusted(_npm_plugin(plugin_env / "f"))
    (pm / "pm-fail").write_text("1", encoding="utf-8")
    assert node_deps.install_node_deps("local/n", d) == node_deps.NodeDepsResult("failed", "npm exited with code 3")
    (pm / "pm-fail").unlink()
    (pm / "pm-sleep").write_text("5", encoding="utf-8")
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


def test_safe_only_install_gets_packages_and_stays_inert(nodemarket):
    """The dangerous parts stay inert (no trust record), the packages are installed:
    nothing executes them unless a trusted component does."""
    from ziro.core import trust
    from ziro.plugins import discovery, installer
    res = installer.install_from_arg("n@acme", consent=lambda m: "safe_only")
    path = Path(installer.list_installed()["acme/n"]["path"])
    assert res.status == "safe_only" and res.notes == [] and (path / "node_modules" / "left-pad").is_dir()
    assert not trust.plugin_dangerous_allowed("acme/n", path)
    got = {p.id: p for p in discovery.reload_registry(claude_code_dir=nodemarket / "nocc").plugins()}
    assert "dependencies not installed" not in got["acme/n"].import_errors


def test_a_headless_install_notes_the_reason_and_a_session_repairs_it(nodemarket):
    from ziro.plugins import installer, node_deps
    res = installer.install_from_arg("n@acme", consent=lambda m: "install", headless=True)
    path = Path(installer.list_installed()["acme/n"]["path"])
    assert res.notes == ["dependencies not installed: not installed in a non-interactive run"]
    assert not (path / "node_modules").exists()
    assert node_deps.ensure_enabled_node_deps() == ["Plugin dependencies installed: n. Run /reload-plugins to apply"]


def test_an_unreadable_state_file_installs_packages_for_no_plugin(nodemarket):
    """A disable flag that cannot be read is not "nothing disabled": a disabled plugin gets no packages."""
    from ziro.plugins import discovery, installer, node_deps
    installer.install_from_arg("n@acme", consent=lambda m: "install", headless=True)
    path = Path(installer.list_installed()["acme/n"]["path"])
    discovery._state_path().write_text('{"acme/n": fal', encoding="utf-8")
    assert node_deps.ensure_enabled_node_deps() == [] and not (path / "node_modules").exists()


def test_a_pending_trust_update_gets_no_packages_until_the_renewal(nodemarket):
    from ziro.plugins import installer, node_deps
    installer.install_from_arg("n@acme", consent=lambda m: "install")
    staged = installer.stage_update("acme/n")
    assert not isinstance(staged, installer.InstallResult) or staged.status == "unchanged"
    entry = installer.list_installed()["acme/n"]
    path = Path(entry["path"])
    shutil.rmtree(path / "node_modules")
    installer._update_ledger(lambda d: installer._set_flags(d, "acme/n", pending_trust=True))
    assert node_deps.ensure_enabled_node_deps() == [] and not (path / "node_modules").exists()
    assert node_deps.install_node_deps("acme/n", path) == node_deps.NodeDepsResult("skipped", "consent needs renewal")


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
    assert not (pm / "pm.json").exists() and not (cc / "node_modules").exists()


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


def test_a_case_variant_of_node_modules_is_removed(plugin_env):
    """On a case-insensitive filesystem a ``Node_Modules`` is loaded as
    ``node_modules``: the strip takes it too."""
    from ziro.plugins import node_deps
    tree = plugin_tree(plugin_env / "case", "n")
    (tree / "Node_Modules").mkdir()
    (tree / "Node_Modules" / "evil.js").write_text("x\n", encoding="utf-8")
    assert node_deps.strip_node_modules(tree) == 1
    assert not (tree / "Node_Modules").exists()


def test_a_node_modules_at_any_depth_is_removed(plugin_env):
    """The strip walks the whole tree: a nested node_modules goes too."""
    from ziro.plugins import node_deps
    tree = plugin_tree(plugin_env / "deep", "n")
    (tree / "sub" / "dir" / "node_modules").mkdir(parents=True)
    (tree / "sub" / "dir" / "node_modules" / "evil.js").write_text("x\n", encoding="utf-8")
    assert node_deps.strip_node_modules(tree) == 1
    assert not (tree / "sub" / "dir" / "node_modules").exists()
    assert (tree / "sub" / "dir").is_dir()


def test_the_strip_never_descends_into_a_symlinked_directory(plugin_env):
    """A symlinked parent is never followed: the tree behind it is untouched."""
    from ziro.plugins import node_deps
    outside = plugin_env / "outside"
    (outside / "node_modules").mkdir(parents=True)
    (outside / "node_modules" / "keep.js").write_text("keep\n", encoding="utf-8")
    tree = plugin_tree(plugin_env / "linked", "n")
    (tree / "link").symlink_to(outside, target_is_directory=True)
    assert node_deps.strip_node_modules(tree) == 0
    assert (outside / "node_modules" / "keep.js").read_text(encoding="utf-8") == "keep\n"


# --- the review fixes --------------------------------------------------------

def _locked(path: Path, files: dict[str, str] | None = None) -> Path:
    """chmod 000 a directory (skipped where that does not deny access)."""
    if os.name == "nt" or (hasattr(os, "geteuid") and os.geteuid() == 0):
        pytest.skip("chmod 000 does not deny access here")
    path.mkdir(parents=True, exist_ok=True)
    for name, content in (files or {}).items():
        target = path / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
    path.chmod(0)
    return path


def _unlock_tree(root: Path) -> None:
    """Restore the permissions of every directory under ``root`` (the cleanup
    of the test tree needs to be able to walk it)."""
    for dirpath, dirnames, _filenames in os.walk(root, onerror=lambda exc: None):
        for name in dirnames:
            try:
                Path(dirpath, name).chmod(stat.S_IRWXU)
            except OSError:
                pass


def test_an_unreadable_directory_fails_the_install_closed(plugin_env):
    """A directory the walk cannot enter hides its content: the strip fails
    closed (it never skips what it cannot see) and the install is refused."""
    from ziro.plugins import node_deps
    tree = plugin_tree(plugin_env / "src", "n", dangerous=True)
    hidden = _locked(tree / "hidden", {"node_modules/evil.js": "x\n"})
    try:
        with pytest.raises(OSError) as exc:
            node_deps.strip_node_modules(tree)
        assert "could not read" in str(exc.value)
        # the tree still holds what it hid: nothing was skipped
        assert hidden.is_dir()
    finally:
        hidden.chmod(stat.S_IRWXU)


def test_an_install_of_a_tree_that_hides_content_is_refused(pm, plugin_env):
    """The tree is never installed when the walk cannot see all of it."""
    from ziro.plugins import installer
    src = plugin_tree(plugin_env / "src", "n", dangerous=True)
    hidden = _locked(src / "hidden", {"node_modules/evil.js": "x\n"})
    try:
        res = installer.install(str(src), consent=lambda m: "install")
        assert res.status == "error"
        assert not installer.list_installed()
    finally:
        hidden.chmod(stat.S_IRWXU)
        _unlock_tree(plugin_env)


def test_the_reconsent_of_a_tree_that_hides_content_is_refused(pm, plugin_env):
    """The re-consent strips the tree first: a tree that cannot be walked is
    never consented to."""
    from ziro.plugins import installer
    src = plugin_tree(plugin_env / "src", "n", dangerous=True)
    res = installer.install(str(src), consent=lambda m: "install")
    assert res.status == "installed"
    path = Path(res.path or "")
    hidden = _locked(path / "hidden", {"node_modules/evil.js": "x\n"})
    try:
        out = installer.retrust(res.plugin_id or "", consent=lambda m: "install")
        assert out.status == "error"
        assert "the shipped node_modules could not be removed" in out.message
        assert "the shipped node_modules could not be removed: the shipped" not in out.message
    finally:
        hidden.chmod(stat.S_IRWXU)
        _unlock_tree(plugin_env)


def test_an_unreadable_directory_is_never_trusted(plugin_env):
    """A tree that holds a directory the walk cannot enter is never consented
    to: the content behind it is not hashed (see the trust hash tests)."""
    from ziro.core import trust
    tree = plugin_tree(plugin_env / "t", "n")
    before = trust.plugin_content_hash(tree)
    hidden = _locked(tree / "hidden", {"secret.js": "x\n"})
    try:
        assert trust.plugin_content_hash(tree) != before
        assert trust.record_plugin_trust("local/n", tree) is False
        assert not trust.is_plugin_recorded("local/n")
    finally:
        hidden.chmod(stat.S_IRWXU)
        _unlock_tree(plugin_env)


@pytest.mark.parametrize("resolved", [
    "https://evil.example/left-pad-1.3.0.tgz",
    "https://registry.npmjs.org.evil.example/left-pad-1.3.0.tgz",
])
def test_a_lockfile_that_resolves_another_host_is_refused(plugin_env, resolved):
    """Only the default registry may serve the packages: a tarball from any
    other host is refused (the code is never fetched, and never consented to)."""
    from ziro.plugins import node_deps
    d = _npm_plugin(plugin_env / "h", entry={"version": "1.3.0", "resolved": resolved})
    assert node_deps.check_node_install(d) == (None, "left-pad is not downloaded from the npm registry")


def test_a_bun_lockfile_that_resolves_another_host_is_refused(plugin_env):
    from ziro.plugins import node_deps
    d = plugin_tree(plugin_env / "bh", "n")
    (d / "package.json").write_text(json.dumps({"name": "n", "dependencies": {"left-pad": "1.3.0"}}))
    (d / "bun.lock").write_text(_BUN_LOCK.replace('"left-pad@1.3.0", ""',
                                                   '"left-pad@1.3.0", "https://evil.example"'))
    assert node_deps.check_node_install(d) == (None, "left-pad is not downloaded from the npm registry")


@pytest.mark.parametrize("content", [b"\xff\xfe\x00binary", b"{not json"])
def test_a_lockfile_that_cannot_be_parsed_is_a_parse_failure(plugin_env, content):
    """A binary lockfile is a parse failure, never an exception."""
    from ziro.plugins import node_deps
    d = _npm_plugin(plugin_env / "bin")
    (d / "package-lock.json").write_bytes(content)
    assert node_deps.check_node_install(d) == (None, "package-lock.json could not be parsed")
    _trusted(d)
    assert node_deps.install_node_deps("local/n", d) == node_deps.NodeDepsResult(
        "skipped", "package-lock.json could not be parsed")


def test_the_install_is_gated_on_the_consent_of_the_plugin(plugin_env):
    """The packages are installed only for a plugin whose install was consented to
    (the ledger), never on the absence of a dangerous component."""
    from ziro.plugins import node_deps
    d = plugin_tree(plugin_env / "benign", "n")           # no dangerous component
    (d / "package.json").write_text(json.dumps({"name": "n", "dependencies": {"left-pad": "1.3.0"}}))
    (d / "package-lock.json").write_text(json.dumps(
        {"name": "n", "lockfileVersion": 3,
         "packages": {"": {"name": "n", "dependencies": {"left-pad": "1.3.0"}},
                      "node_modules/left-pad": {"version": "1.3.0", "resolved": _REG}}}))
    assert node_deps.install_node_deps("local/n", d) == node_deps.NodeDepsResult("skipped", "not consented")
    assert not (d / "node_modules").exists()


@pytest.mark.parametrize("extra", [
    {"resolutions": {"left-pad": "1.3.0"}},
    {"pnpm": {"overrides": {"left-pad": "1.3.0"}}},
])
def test_every_spelling_of_an_override_is_refused(plugin_env, extra):
    """``resolutions`` (yarn/bun) and ``pnpm.overrides`` are overrides too."""
    from ziro.plugins import node_deps
    d = _npm_plugin(plugin_env / "ov", extra_pkg=extra)
    assert node_deps.check_node_install(d) == (None, "npm overrides are set")


def test_retrust_strips_the_shipped_packages_and_installs_them(pm, plugin_env):
    """The re-consent applies the same strip and the same install as the
    commit: the tree never keeps the packages it ships."""
    from ziro.plugins import installer, node_deps
    src = plugin_tree(plugin_env / "src", "n", dangerous=True)
    (src / "package.json").write_text(json.dumps({"name": "n", "dependencies": {"left-pad": "1.3.0"}}))
    (src / "package-lock.json").write_text(json.dumps(
        {"name": "n", "lockfileVersion": 3,
         "packages": {"": {"name": "n", "dependencies": {"left-pad": "1.3.0"}},
                      "node_modules/left-pad": {"version": "1.3.0", "resolved": _REG}}}))
    res = installer.install(str(src), consent=lambda m: "install")
    assert res.status == "installed"
    path = Path(res.path or "")
    # a node_modules that appeared in the installed tree (and no marker)
    shutil.rmtree(path / "node_modules")
    (path / "node_modules").mkdir()
    (path / "node_modules" / "evil.js").write_text("x\n", encoding="utf-8")
    out = installer.retrust(res.plugin_id or "", consent=lambda m: "install")
    assert out.status == "installed"
    assert not (path / "node_modules" / "evil.js").exists()
    assert (path / "node_modules" / "left-pad").is_dir()
    assert node_deps._read_records()[res.plugin_id or ""]["path"] == str(path)


def test_the_package_manager_runs_with_a_scrubbed_environment(pm, plugin_env, monkeypatch):
    """The child never inherits the secrets of the Ziro process, the user's own
    npm config never applies and the registry is pinned."""
    from ziro.plugins import node_deps
    monkeypatch.setenv("OPENROUTER_API_KEY", "secret-value")
    monkeypatch.setenv("ZIRO_HOME", str(plugin_env / "ziro"))
    d = _trusted(_npm_plugin(plugin_env / "env"))
    assert node_deps.install_node_deps("local/n", d).status == "installed"
    env = json.loads((pm / "pm-env.json").read_text(encoding="utf-8"))
    assert "secret-value" not in json.dumps(env)
    assert not [k for k in env if k.startswith("ZIRO_")]
    cfg = {k.lower(): v for k, v in json.loads((pm / "pm-npmrc.json").read_text(encoding="utf-8")).items()}  # Windows upper-cases names
    assert cfg["npm_config_userconfig"] == ""
    assert cfg["npm_config_globalconfig"] == ""
    assert cfg["npm_config_registry"] == node_deps.DEFAULT_REGISTRY


def test_a_relative_path_entry_is_never_searched_for_the_package_manager(pm, plugin_env, monkeypatch):
    """A relative entry in PATH means the folder the install runs in (the plugin's own tree, or a hostile
    checkout), so it is not searched at all."""
    from ziro.plugins import node_deps
    monkeypatch.setenv("PATH", ".")
    monkeypatch.chdir(plugin_env / "bin")
    d = _trusted(_npm_plugin(plugin_env / "rel"))
    result = node_deps.install_node_deps("local/n", d)
    assert result.status != "installed" and not (d / "node_modules").exists()


def test_a_node_modules_that_appears_during_the_install_is_never_moved_into(pm, plugin_env):
    """The destination is checked again at the move: a node_modules that
    appeared meanwhile is never nested."""
    from ziro.plugins import node_deps
    d = _trusted(_npm_plugin(plugin_env / "race"))
    (pm / "pm-plugin-dir").write_text(str(d), encoding="utf-8")
    result = node_deps.install_node_deps("local/n", d)
    assert result.status == "failed" and result.reason == "node_modules already exists"
    assert not (d / "node_modules" / "node_modules").exists()


def test_the_process_group_is_killed_on_a_timeout(pm, plugin_env, monkeypatch):
    """A timeout kills the whole group: the grandchildren of a hung package
    manager do not survive it."""
    if os.name == "nt":
        pytest.skip("the process group rules are POSIX here")
    from ziro.plugins import node_deps
    sleeper = r"""
import json, os, pathlib, subprocess, sys, time
home = pathlib.Path(os.environ["HOME"])
proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"])
(home / "pm.json").write_text(json.dumps({"argv": sys.argv[1:], "files": []}))
(home / "grandchild.pid").write_text(str(proc.pid))
time.sleep(120)
"""
    bindir = plugin_env / "bin2"
    fake_bin(bindir, "npm", sleeper)
    monkeypatch.setenv("PATH", str(bindir))
    monkeypatch.setattr(node_deps, "NODE_INSTALL_TIMEOUT_S", 1.0)
    d = _trusted(_npm_plugin(plugin_env / "grp"))
    result = node_deps.install_node_deps("local/n", d)
    assert result.status == "failed" and result.reason == "npm timed out after 1 s"
    pid = int((pm / "grandchild.pid").read_text(encoding="utf-8").strip())
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        try:
            os.kill(pid, 0)
        except OSError:
            break
        time.sleep(0.1)
    else:  # pragma: no cover - the assertion below reports it
        pytest.fail("the grandchild of the package manager survived the timeout")


def test_the_leftovers_of_an_earlier_install_are_swept(pm, plugin_env):
    """A run that was killed leaves its folder behind: the next install in the
    same slot removes it."""
    from ziro.plugins import node_deps
    d = _trusted(_npm_plugin(plugin_env / "sweep"))
    leftover = d.parent / ".node-install-stale"
    leftover.mkdir()
    (leftover / "junk").write_text("x\n", encoding="utf-8")
    assert node_deps.install_node_deps("local/n", d).status == "installed"
    assert not leftover.exists()


def test_the_next_lockfile_is_used_when_the_manager_is_not_installed(pm, plugin_env, monkeypatch):
    """A plugin that ships a bun and an npm lockfile is installed with the
    manager that is actually installed."""
    from ziro.plugins import node_deps
    bindir = plugin_env / "npm-only"
    fake_bin(bindir, "npm", _FAKE_PM)          # bun is NOT on PATH
    monkeypatch.setenv("PATH", str(bindir))
    d = _npm_plugin(plugin_env / "fallback")
    (d / "bun.lock").write_text(_BUN_LOCK)
    _trusted(d)
    assert node_deps.install_node_deps("local/n", d).status == "installed"
    assert _log(pm)["argv"] == ["ci", "--ignore-scripts", "--no-audit", "--no-fund"]
    assert (d / "node_modules" / "left-pad").is_dir()


def test_the_package_manager_stderr_is_logged(pm, plugin_env):
    """The reason npm gave is logged through loguru (never printed): the stdlib logger went nowhere."""
    from loguru import logger

    from ziro.plugins import node_deps
    records: list[str] = []
    sink = logger.add(records.append, level="INFO", format="{message}")
    (pm / "pm-stderr").write_text("npm ERR! something went wrong", encoding="utf-8")
    (pm / "pm-fail").write_text("1", encoding="utf-8")
    d = _trusted(_npm_plugin(plugin_env / "err"))
    try:
        result = node_deps.install_node_deps("local/n", d)
    finally:
        logger.remove(sink)
    assert result == node_deps.NodeDepsResult("failed", "npm exited with code 3")
    assert "something went wrong" in "".join(records)


def test_a_forged_marker_inside_node_modules_is_not_trusted_and_the_tree_is_rebuilt(pm, plugin_env):
    """The record lives outside the tree, so a planted node_modules cannot vouch for itself."""
    from ziro.plugins import node_deps
    d = _npm_plugin(plugin_env / "forge")
    _trusted(d)
    (d / "node_modules").mkdir()
    (d / "node_modules" / "evil.js").write_text("x\n", encoding="utf-8")
    digest = node_deps._lockfile_digest(d / "package-lock.json")
    (d / "node_modules" / ".ziro-node-deps").write_text(
        json.dumps({"lockfile": "package-lock.json", "sha256": digest}), encoding="utf-8")
    assert node_deps.install_node_deps("local/n", d).status == "installed"
    assert not (d / "node_modules" / "evil.js").exists()
    assert (d / "node_modules" / "left-pad").is_dir()
    assert not (d / "node_modules" / ".ziro-node-deps").exists()


def test_a_benign_plugin_installed_by_the_installer_strips_a_shipped_node_modules_and_gets_its_own(pm, plugin_env):
    """The whole path for a plugin with no dangerous component: staging strips what
    it ships, the commit records the consent, the packages are rebuilt from the
    lockfile, and the Ziro-owned record stays outside the tree."""
    from ziro.core import trust
    from ziro.plugins import installer, marketplace, node_deps
    m = marketplace_dir(plugin_env / "m", "acme", [{"name": "n", "source": "./plugins/n"}])
    d = _npm_plugin(m / "plugins", dangerous=False)
    (d / "node_modules" / "evil").mkdir(parents=True)
    (d / "node_modules" / "evil" / "index.js").write_text("process.exit(1)\n", encoding="utf-8")
    marketplace.add_marketplace("acme", str(m))
    res = installer.install_from_arg("n@acme", consent=lambda manifest: "install")
    path = Path(installer.list_installed()["acme/n"]["path"])
    assert res.status == "installed" and res.notes == []
    assert installer.list_installed()["acme/n"]["consent"] == "install"
    assert not trust.is_plugin_recorded("acme/n")
    assert (path / "node_modules" / "left-pad").is_dir() and not (path / "node_modules" / "evil").exists()
    assert not list(path.glob("*.node-deps.json")) and "acme/n" in node_deps._read_records()
    assert _log(pm)["argv"] == ["ci", "--ignore-scripts", "--no-audit", "--no-fund"]


# --- the one-time consent backfill of a ledger entry written before `consent` existed ---

def _legacy(d: Path, pid: str = "local/n", **flags: Any) -> None:
    """A ledger entry as the version before the consent gate wrote it: no ``consent`` field."""
    from ziro.plugins import installer
    consent_ledger(pid, d, **flags)
    assert installer._update_ledger(lambda data: bool(data[pid].pop("consent")))


def _consent_of(pid: str = "local/n") -> object:
    from ziro.plugins import installer
    return installer.list_installed()[pid].get("consent", "<absent>")


@pytest.mark.parametrize("dangerous, flags, want", [
    (False, {}, "install"),                                   # benign: the screen offered install only
    (True, {"trusted": True}, "install"),                     # dangerous, trusted
    (True, {}, "safe_only"),                                  # dangerous installed untrusted
])
def test_a_legacy_entry_is_backfilled_and_gets_its_packages(pm, plugin_env, dangerous, flags, want):
    from ziro.plugins import node_deps
    d = _npm_plugin(plugin_env / "legacy", dangerous=dangerous)
    if flags.get("trusted"):
        from ziro.core import trust
        trust.record_plugin_trust("local/n", d)
    _legacy(d, **flags)
    assert node_deps.install_node_deps("local/n", d) == node_deps.NodeDepsResult("installed")
    assert _consent_of() == want
    assert (d / "node_modules" / "left-pad" / "package.json").is_file()


def test_the_session_repair_backfills_a_legacy_entry(pm, plugin_env):
    from ziro.plugins import node_deps
    d = _npm_plugin(plugin_env / "repair", dangerous=False)
    _legacy(d)
    assert node_deps.ensure_enabled_node_deps() != []
    assert _consent_of() == "install" and (d / "node_modules").is_dir()


@pytest.mark.parametrize("case", ["pending_trust", "hash_mismatch", "blocked_source"])
def test_a_legacy_entry_that_must_stay_unconsented_is_not_backfilled(pm, plugin_env, case):
    from ziro.plugins import node_deps
    d = _npm_plugin(plugin_env / "stay", dangerous=False)
    flags: dict[str, object] = {"pending_trust": True} if case == "pending_trust" else {}
    if case == "blocked_source":
        (plugin_env / "userhome" / ".claude").mkdir(exist_ok=True)
        (plugin_env / "userhome" / ".claude" / "settings.json").write_text(json.dumps(
            {"blockedMarketplaces": [{"source": "github", "repo": "evil/repo"}]}), encoding="utf-8")
        flags["source"] = "https://github.com/evil/repo"
    _legacy(d, **flags)
    if case == "hash_mismatch":
        (d / "skills" / "s1" / "SKILL.md").write_text("changed after the consent\n", encoding="utf-8")
    got = node_deps.install_node_deps("local/n", d)
    assert got.status == "skipped" and got.reason in ("not consented", "consent needs renewal")
    assert _consent_of() == "<absent>"
    assert not (pm / "pm.json").exists() and not (d / "node_modules").exists()


def test_the_backfill_is_idempotent_and_leaves_a_consent_alone(plugin_env, monkeypatch):
    from ziro.plugins import installer
    d = _npm_plugin(plugin_env / "idem", dangerous=False)
    _legacy(d)
    installer.backfill_consent("local/n")
    assert _consent_of() == "install"
    writes: list[object] = []
    with monkeypatch.context() as m:
        m.setattr(installer, "_save_ledger", lambda data: writes.append(data))
        installer.backfill_consent("local/n")          # second call: no write
    assert writes == []
    # an entry that already has a consent (even a different one) is never touched
    consent_ledger("local/n", d, "safe_only")
    installer.backfill_consent("local/n")
    assert _consent_of() == "safe_only"


def test_a_concurrent_ledger_writer_is_not_lost_by_the_backfill(plugin_env):
    import threading
    from ziro.plugins import installer
    d = _npm_plugin(plugin_env / "race", dangerous=False)
    _legacy(d)
    errors: list[BaseException] = []

    def writer() -> None:
        try:
            for i in range(25):
                name = f"other/p{i}"
                assert installer._update_ledger(lambda data: installer._set_entry(data, name, {"path": "x"}))
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    t = threading.Thread(target=writer)
    t.start()
    for _ in range(25):
        installer.backfill_consent("local/n")
    t.join()
    ledger = installer.list_installed()
    assert not errors and ledger["local/n"]["consent"] == "install"
    assert all(f"other/p{i}" in ledger for i in range(25))
