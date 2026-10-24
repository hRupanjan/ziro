"""Group 1: installing and consenting. CLI (`--yes` / `--safe`, `trust` / `untrust`) and the TUI `/plugins` flow."""
from __future__ import annotations

import pytest

from tests.e2e.hermetic.harness import _SPINNER, Sandbox, poll, requires_tui_test, requires_ziro_bin
from tests.e2e.hermetic.helpers import assert_plain, install, plugin, staging_leftovers, trusted_ids
from tests.e2e.hermetic.plugin_fixtures import commands_agents_plugin, skills_plugin, slow_package_managers
from tests.e2e.hermetic.scripted_model import Match, say

pytestmark = requires_ziro_bin

ID = "local/cmd-agent"
GRANTS = ("shell_exec", "command uses !bash", "permission_widen", "agent helper uses tools: fs:read_file, shell:run_shell")


def test_cli_install_yes_shows_the_grants_trusts_and_lists(sandbox: Sandbox):
    src = commands_agents_plugin(sandbox.root / "src")
    r = install(sandbox, src, "--yes")
    for grant in GRANTS:
        assert grant in r.stdout, f"the consent text lacks {grant!r}:\n{r.stdout}"
    assert f"installed: {ID}" in r.stdout
    assert trusted_ids(sandbox) == [ID]
    listed = plugin(sandbox, "list").stdout
    assert ID in listed and "agent:1" in listed and "command:2" in listed
    assert_plain(listed, "plugin list")
    assert_plain(plugin(sandbox, "info", ID).stdout, "plugin info")


def test_cli_install_safe_keeps_dangerous_parts_inert_until_trusted_and_untrust_revokes(sandbox: Sandbox):
    src = commands_agents_plugin(sandbox.root / "src")
    r = install(sandbox, src, "--safe")
    assert f"safe_only: {ID}" in r.stdout
    assert trusted_ids(sandbox) == []
    assert f"trusted {ID}" in plugin(sandbox, "trust", ID, "--yes").stdout
    assert trusted_ids(sandbox) == [ID]
    plugin(sandbox, "untrust", ID)
    assert trusted_ids(sandbox) == []
    assert ID in plugin(sandbox, "list").stdout, "untrust must not uninstall"


def test_cli_install_without_a_flag_off_a_tty_is_safe_only(sandbox: Sandbox):
    r = install(sandbox, commands_agents_plugin(sandbox.root / "src"))
    assert trusted_ids(sandbox) == [], "no consent flag and no human: nothing may be trusted"
    assert ID in plugin(sandbox, "list").stdout, r.stdout


def test_cli_install_of_a_missing_source_fails_and_leaves_nothing(sandbox: Sandbox):
    r = plugin(sandbox, "install", str(sandbox.root / "nope"), "--yes", ok=False)
    assert r.returncode != 0
    assert "No plugins installed" in plugin(sandbox, "list").stdout
    assert staging_leftovers(sandbox) == []


@requires_tui_test
def test_tui_install_consent_shows_the_exact_grants_and_cancel_installs_nothing(sandbox: Sandbox):
    src = commands_agents_plugin(sandbox.root / "src")
    tui = sandbox.tui()
    tui.submit(f"/plugins install {src}")
    tui.wait_text("/plugins cancel")
    screen = tui.screen()
    for grant in GRANTS:
        assert grant in screen, f"the consent screen lacks {grant!r}:\n{screen}"
    assert "installed" not in screen.replace("not installed", "")
    tui.submit("/plugins cancel")
    tui.wait_text("install cancelled.")
    assert tui.quit() == 0
    assert ID not in plugin(sandbox, "list").stdout
    assert trusted_ids(sandbox) == []
    assert not any(sandbox.ziro_home.glob("plugins/.versions/cmd-agent/*")), "a cancelled install left a tree"
    assert staging_leftovers(sandbox) == []


@requires_tui_test
def test_tui_install_confirm_safe_installs_with_dangerous_parts_inert_then_a_command_runs_without_its_shell_step(
        sandbox: Sandbox):
    src = commands_agents_plugin(sandbox.root / "src")
    sandbox.model.add(say("plain-done", when=Match(last_user="COMMAND-PLAIN zed")),
                      say("shout-done", when=Match(last_user="COMMAND-SHOUT hi")))
    tui = sandbox.tui()
    tui.submit(f"/plugins install {src}")
    tui.wait_text("/plugins cancel")
    tui.submit("/plugins confirm safe")
    tui.wait_text("dangerous parts inert)")
    poll(lambda: ID in plugin(sandbox, "list").stdout, "the ledger to list the plugin")
    assert trusted_ids(sandbox) == []
    tui.settle()
    tui.type("#cmd-agent:pla")
    tui.wait_text("A command without a shell block.")   # the palette lists it
    tui.submit("in zed")
    tui.wait_text("plain-done")
    tui.wait_text(tui.BUSY, gone=True)
    tui.submit("#cmd-agent:shout hi")
    tui.wait_text("shout-done")
    assert tui.quit() == 0
    plain, shout = sandbox.model.chat_requests
    assert "COMMAND-PLAIN zed" in plain.last_user_text
    assert "COMMAND-SHOUT hi" in shout.last_user_text
    assert "SHELL-BLOCK-RAN" not in shout.all_text, "an untrusted plugin's shell step must not run"
    sandbox.model.assert_consumed()


@requires_tui_test
def test_tui_install_confirm_trusts_and_hot_loads(sandbox: Sandbox):
    src = skills_plugin(sandbox.root / "src", node=False)
    tui = sandbox.tui()
    tui.submit(f"/plugins install {src}")
    tui.wait_text("/plugins confirm to install")
    tui.submit("/plugins confirm")
    tui.wait_text("installed local/skills-node")
    assert tui.quit() == 0
    assert "local/skills-node" in plugin(sandbox, "list").stdout


@requires_tui_test
def test_tui_install_confirm_lists_the_new_commands_without_a_reload(sandbox: Sandbox):
    src = commands_agents_plugin(sandbox.root / "src")
    tui = sandbox.tui()
    tui.submit(f"/plugins install {src}")
    tui.wait_text("/plugins cancel")
    tui.submit("/plugins confirm safe")
    tui.wait_text("dangerous parts inert)")
    tui.settle()                                         # the commit is done: the palette now has the commands
    tui.type("#cmd-agent:pla")
    tui.wait_text("A command without a shell block.", 6)


@requires_tui_test
def test_tui_command_typed_during_the_plugin_commit_runs_when_it_ends(sandbox: Sandbox):
    slow_package_managers(sandbox, delay_s=6.0)          # the commit (the Node install) stays busy long enough to type into
    src = skills_plugin(sandbox.root / "src")
    tui = sandbox.tui()
    tui.submit(f"/plugins install {src}")
    tui.wait_text("/plugins confirm to install")
    tui.submit("/plugins confirm")
    poll(lambda: _SPINNER.search(tui.screen()) is not None, "the commit to be running")
    tui.submit("/plugins reload")                         # queued behind the commit, then run when it ends
    tui.wait_text("queued (after current turn)")
    tui.wait_text("OK - 1 plugins", 60)
