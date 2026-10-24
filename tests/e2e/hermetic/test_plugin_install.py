"""`ziro plugin install` of a Node plugin, end to end: consent, the package manager, its arguments."""
from __future__ import annotations

from pathlib import Path

from tests.e2e.hermetic.harness import Sandbox, requires_ziro_bin
from tests.e2e.hermetic.plugin_fixtures import fake_package_managers, pm_calls, skills_plugin

pytestmark = requires_ziro_bin


def _install(sandbox: Sandbox, *flags: str):
    fake_package_managers(sandbox)
    src = skills_plugin(sandbox.root / "src")
    r = sandbox.run("plugin", "install", str(src), *flags)
    assert r.returncode == 0, (r.stdout, r.stderr[-2000:])
    assert "installed: local/skills-node" in r.stdout, r.stdout
    return r


def test_install_without_a_consent_flag_off_a_tty_installs_but_runs_no_package_manager(sandbox: Sandbox):
    r = _install(sandbox)
    assert "not installed in a non-interactive run" in r.stdout
    assert pm_calls(sandbox) == []
    listed = sandbox.run("plugin", "list")
    assert listed.returncode == 0 and "skills-node" in listed.stdout


def test_install_with_yes_runs_npm_ci_with_ignore_scripts_on_package_json_and_lockfile_only(sandbox: Sandbox):
    r = _install(sandbox, "--yes")
    assert "not installed in a non-interactive run" not in r.stdout
    (call,) = pm_calls(sandbox)
    assert call["tool"] == "npm"
    assert call["argv"] == ["ci", "--ignore-scripts", "--no-audit", "--no-fund"]
    assert call["files"] == ["package-lock.json", "package.json"]     # no plugin code, no .npmrc
    installed = [p for p in Path(sandbox.ziro_home).rglob("node_modules") if (p / "left-pad").is_dir()]
    assert installed, "the packages the fake npm produced did not land in the installed plugin"
