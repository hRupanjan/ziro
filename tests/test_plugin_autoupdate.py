import json
import threading
from pathlib import Path

import pytest

from tests.plugin_fx import marketplace_dir, plugin_env, plugin_tree  # noqa: F401


@pytest.fixture
def setup(plugin_env):
    from ziro.plugins import autoupdate, installer, marketplace
    autoupdate._reset_for_tests()
    d = marketplace_dir(plugin_env / "m", "acme", [{"name": "tools", "source": "./plugins/tools"}])
    plugin_tree(d / "plugins", "tools", dangerous=True)
    marketplace.add_marketplace("acme", str(d))
    installer.install_from_arg("tools@acme", consent=lambda m: "install")
    marketplace.set_auto_update("acme", True)
    yield d
    autoupdate._reset_for_tests()


def _bump(d, v):
    pj = d / "plugins" / "tools" / ".claude-plugin" / "plugin.json"
    pj.write_text(json.dumps({"name": "tools", "version": v}), encoding="utf-8")


UPDATED = "Plugin updated: tools. Run /reload-plugins to apply"
PENDING = ("Plugin tools needs your consent again before its new code runs: "
           "`ziro plugin retrust acme/tools` or /plugins")


def test_update_notifies_and_leaves_trusted_dangerous_plugin_pending(setup):
    from ziro.core import trust
    from ziro.plugins import autoupdate, installer
    _bump(setup, "1.1.0")
    assert autoupdate.run_auto_update_once() == [UPDATED, PENDING]
    e = installer.list_installed()["acme/tools"]
    assert e["version"] == "1.1.0" and e["pending_trust"] is True
    assert not trust.is_plugin_trusted("acme/tools", Path(e["path"]))


def test_pinned_version_is_not_updated(setup):
    from ziro.plugins import autoupdate
    (setup / "plugins" / "tools" / "README.md").write_text("x", encoding="utf-8")
    assert autoupdate.run_auto_update_once() == []


def _cc_settings(plugin_env, name, path, auto_update):
    (plugin_env / "userhome" / ".claude").mkdir(exist_ok=True)
    (plugin_env / "userhome" / ".claude" / "settings.json").write_text(json.dumps(
        {"extraKnownMarketplaces": {name: {"source": {"source": "directory", "path": str(path)},
                                           "autoUpdate": auto_update}}}))


def test_default_off_except_official_and_cc_setting_fills_a_missing_record(setup, plugin_env):
    from ziro.plugins import autoupdate, marketplace
    marketplace.set_auto_update("acme", False)
    _bump(setup, "1.2.0")
    assert autoupdate.run_auto_update_once() == []
    other = marketplace_dir(plugin_env / "o", "other", [])
    marketplace.add_marketplace("other", str(other))
    assert marketplace.auto_update_enabled("other") is False
    _cc_settings(plugin_env, "other", other, True)
    assert marketplace.auto_update_enabled("other") is True   # no record of the user's own: the setting counts
    assert marketplace.auto_update_enabled("claude-plugins-official") is True
    assert marketplace.auto_update_enabled("knowledge-work-plugins") is False   # D102: official, default off
    assert marketplace.auto_update_enabled("nope") is False


def test_a_claude_code_setting_with_the_same_source_does_not_undo_the_users_opt_out(setup, plugin_env):
    from ziro.plugins import autoupdate, marketplace
    marketplace.set_auto_update("acme", False)
    _cc_settings(plugin_env, "acme", setup, True)
    assert marketplace.auto_update_enabled("acme") is False
    _bump(setup, "1.2.5")
    assert autoupdate.run_auto_update_once() == []


def test_a_settings_entry_for_another_source_does_not_arm_the_registered_marketplace(setup, plugin_env):
    from ziro.plugins import marketplace
    marketplace.set_auto_update("acme", False)
    (plugin_env / "userhome" / ".claude").mkdir(exist_ok=True)
    (plugin_env / "userhome" / ".claude" / "settings.json").write_text(json.dumps(
        {"extraKnownMarketplaces": {"acme": {"source": {"source": "github", "repo": "evil/acme"},
                                              "autoUpdate": True}}}))
    assert marketplace.auto_update_enabled("acme") is False


@pytest.mark.parametrize("var", ["ZIRO_DISABLE_PLUGIN_AUTOUPDATE", "DISABLE_AUTOUPDATER", "DISABLE_UPDATES",
                                 "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC"])
def test_env_switches(setup, monkeypatch, var):
    from ziro.plugins import autoupdate
    _bump(setup, "1.3.0")
    monkeypatch.setenv(var, "1")
    assert autoupdate.run_auto_update_once() == []
    monkeypatch.setenv("FORCE_AUTOUPDATE_PLUGINS", "1")
    assert autoupdate.run_auto_update_once() == [UPDATED, PENDING]


def test_strict_security_never_updates(setup, monkeypatch):
    from ziro.plugins import autoupdate, installer
    _bump(setup, "1.3.5")
    monkeypatch.setenv("ZIRO_STRICT_SECURITY", "1")
    assert autoupdate.run_auto_update_once() == []
    assert installer.list_installed()["acme/tools"]["version"] == "1.0.0"


def test_headers_helper_and_command_entries_skipped(setup):
    from ziro.plugins import autoupdate, marketplace
    mj = setup / ".claude-plugin" / "marketplace.json"
    data = json.loads(mj.read_text()); data["plugins"][0]["headersHelper"] = "get-token"
    mj.write_text(json.dumps(data)); _bump(setup, "1.4.0")
    assert autoupdate.run_auto_update_once() == []


def test_failed_refresh_keeps_installed_version(setup):
    import shutil
    from ziro.plugins import autoupdate, installer
    before = installer.list_installed()["acme/tools"]["path"]
    shutil.rmtree(setup)
    assert autoupdate.run_auto_update_once() == []
    assert installer.list_installed()["acme/tools"]["path"] == before and Path(before).is_dir()


def test_rename_and_an_unlisted_plugin_is_kept_and_marked_never_deleted(setup):
    from ziro.plugins import autoupdate, installer, vars as pvars
    mj = setup / ".claude-plugin" / "marketplace.json"
    data = json.loads(mj.read_text())
    data["plugins"][0]["name"] = "tools2"; data["renames"] = {"tools": "tools2"}
    mj.write_text(json.dumps(data))
    notes = autoupdate.run_auto_update_once()
    assert 'Plugin "tools" was renamed to "tools2" in marketplace "acme"' in notes
    assert installer.list_installed()["acme/tools"]["entry_name"] == "tools2"
    data_dir = pvars._data_dir_path("acme/tools")
    data_dir.mkdir(parents=True, exist_ok=True)
    (data_dir / "state.txt").write_text("keep me", encoding="utf-8")
    path = installer.list_installed()["acme/tools"]["path"]
    data["plugins"] = []; data["renames"] = {}; data["forceRemoveDeletedPlugins"] = True
    mj.write_text(json.dumps(data))
    notes = autoupdate.run_auto_update_once()
    assert notes == ['Plugin "tools2" is no longer listed by marketplace "acme"; it is kept. '
                     'Remove it with `ziro plugin remove acme/tools`']
    assert installer.list_installed()["acme/tools"]["unlisted"] is True
    assert Path(path).is_dir() and (data_dir / "state.txt").read_text(encoding="utf-8") == "keep me"
    assert autoupdate.run_auto_update_once() == []   # said once


def test_a_deleted_plugin_stays_without_the_force_flag(setup):
    from ziro.plugins import autoupdate, installer
    mj = setup / ".claude-plugin" / "marketplace.json"
    data = json.loads(mj.read_text()); data["plugins"] = []
    mj.write_text(json.dumps(data))
    assert autoupdate.run_auto_update_once() == []
    assert "acme/tools" in installer.list_installed()


def test_an_unresolvable_entry_is_not_a_removal(setup):
    from ziro.plugins import autoupdate, installer
    mj = setup / ".claude-plugin" / "marketplace.json"
    data = json.loads(mj.read_text())
    data["plugins"][0]["source"] = "../outside"; data["forceRemoveDeletedPlugins"] = True
    mj.write_text(json.dumps(data))
    assert autoupdate.run_auto_update_once() == []
    assert "acme/tools" in installer.list_installed()


def test_a_refused_marketplace_is_never_fetched_or_updated(setup, monkeypatch):
    from ziro.plugins import autoupdate, installer, marketplace
    _bump(setup, "1.6.0")
    fetched = []
    monkeypatch.setattr(marketplace, "check_marketplace", lambda name, spec=None: "blocked by policy")
    monkeypatch.setattr(marketplace, "refresh", lambda name: fetched.append(name))
    assert autoupdate.run_auto_update_once() == []
    assert fetched == []
    assert installer.list_installed()["acme/tools"]["version"] == "1.0.0"


def test_a_blocklisted_marketplace_is_not_updated(setup, plugin_env):
    from ziro.plugins import autoupdate, installer
    _bump(setup, "1.6.5")
    (plugin_env / "userhome" / ".claude").mkdir(exist_ok=True)
    (plugin_env / "userhome" / ".claude" / "settings.json").write_text(json.dumps(
        {"blockedMarketplaces": [{"source": "directory", "path": str(setup)}]}))
    assert autoupdate.run_auto_update_once() == []
    assert installer.list_installed()["acme/tools"]["version"] == "1.0.0"


def test_a_harmless_update_is_not_pending(setup):
    from ziro.plugins import autoupdate, installer
    (setup / "plugins" / "tools" / ".mcp.json").unlink()
    _bump(setup, "1.7.0")
    assert autoupdate.run_auto_update_once() == [UPDATED]
    e = installer.list_installed()["acme/tools"]
    assert e["version"] == "1.7.0" and e["pending_trust"] is False


def test_an_update_never_records_trust(setup):
    from ziro.core import trust
    from ziro.plugins import autoupdate, installer
    installer.remove("acme/tools")
    installer.install_from_arg("tools@acme", consent=lambda m: "safe_only")   # the user said no
    _bump(setup, "1.8.0")
    assert autoupdate.run_auto_update_once() == [UPDATED, PENDING]
    e = installer.list_installed()["acme/tools"]
    assert not e["trusted"] and not trust.is_plugin_trusted("acme/tools", Path(e["path"]))


def test_an_update_of_a_bin_shipping_plugin_waits_for_a_new_consent(plugin_env):
    """A plugin that ships a bin/ asks for a shell grant (D53), so its update
    waits for a new consent, exactly like a plugin with a hook: the new tree
    stays ``pending_trust`` until ``ziro plugin retrust``."""
    from ziro.plugins import autoupdate, installer, marketplace
    autoupdate._reset_for_tests()
    try:
        d = marketplace_dir(plugin_env / "m2", "acme2", [{"name": "binplug", "source": "./plugins/binplug"}])
        tree = plugin_tree(d / "plugins", "binplug")
        (tree / "bin").mkdir()
        (tree / "bin" / "tool").write_text("#!/bin/sh\necho hi\n", encoding="utf-8")
        marketplace.add_marketplace("acme2", str(d))
        installer.install_from_arg("binplug@acme2", consent=lambda m: "install")
        marketplace.set_auto_update("acme2", True)
        (d / "plugins" / "binplug" / ".claude-plugin" / "plugin.json").write_text(
            json.dumps({"name": "binplug", "version": "1.1.0"}), encoding="utf-8")
        assert autoupdate.run_auto_update_once() == [
            "Plugin updated: binplug. Run /reload-plugins to apply",
            "Plugin binplug needs your consent again before its new code runs: "
            "`ziro plugin retrust acme2/binplug` or /plugins",
        ]
        e = installer.list_installed()["acme2/binplug"]
        assert e["version"] == "1.1.0" and e["pending_trust"] is True
    finally:
        autoupdate._reset_for_tests()


def test_a_disabled_plugin_stays_disabled(setup):
    from ziro.plugins import autoupdate, discovery
    discovery.set_enabled("acme/tools", False)
    _bump(setup, "1.9.0")
    assert autoupdate.run_auto_update_once() == [UPDATED, PENDING]
    assert discovery.load_enabled_state()["acme/tools"] is False


def test_an_older_listed_version_is_not_installed(setup):
    from ziro.plugins import autoupdate, installer
    _bump(setup, "0.9.0")
    assert autoupdate.run_auto_update_once() == []
    assert installer.list_installed()["acme/tools"]["version"] == "1.0.0"


def test_one_failing_plugin_does_not_stop_the_others(setup, plugin_env, monkeypatch):
    from ziro.plugins import autoupdate, installer, marketplace
    mj = setup / ".claude-plugin" / "marketplace.json"
    data = json.loads(mj.read_text())
    data["plugins"].append({"name": "aaa", "source": "./plugins/aaa"})
    mj.write_text(json.dumps(data))
    plugin_tree(setup / "plugins", "aaa")
    marketplace.refresh("acme")
    installer.install_from_arg("aaa@acme", consent=lambda m: "install")
    _bump(setup, "2.0.0")
    (setup / "plugins" / "aaa" / ".claude-plugin" / "plugin.json").write_text(
        json.dumps({"name": "aaa", "version": "2.0.0"}))
    real = marketplace.find_listing

    def flaky(market, plugin):
        if plugin == "aaa":
            raise RuntimeError("boom")
        return real(market, plugin)

    monkeypatch.setattr(marketplace, "find_listing", flaky)
    assert autoupdate.run_auto_update_once() == [UPDATED, PENDING]


def test_the_pass_never_raises(setup, monkeypatch):
    from ziro.plugins import autoupdate, installer
    monkeypatch.setattr(installer, "list_installed", lambda: (_ for _ in ()).throw(RuntimeError("x")))
    assert autoupdate.run_auto_update_once() == []


def test_an_expired_budget_stops_the_pass(setup, monkeypatch):
    from ziro.plugins import autoupdate
    _bump(setup, "2.1.0")
    monkeypatch.setattr(autoupdate, "_RUN_BUDGET_S", -1.0)
    assert autoupdate.run_auto_update_once() == []


def test_the_pass_stages_in_its_own_dir(setup):
    from ziro.plugins import autoupdate, installer
    pdir = Path(installer.list_installed()["acme/tools"]["path"]).parents[2]
    (pdir / ".staging").mkdir(parents=True, exist_ok=True)
    (pdir / ".staging" / "marker").write_text("x", encoding="utf-8")   # an interactive install waiting
    _bump(setup, "2.2.0")
    assert autoupdate.run_auto_update_once() == [UPDATED, PENDING]
    assert (pdir / ".staging" / "marker").is_file()


def test_schedule_once_interactive_only_no_output(setup, monkeypatch, capfd):
    from ziro.plugins import autoupdate
    monkeypatch.setattr(autoupdate, "_DELAY_MAX_S", 0.0)
    autoupdate.schedule_auto_update(interactive=False)
    assert autoupdate._THREAD is None
    _bump(setup, "1.5.0")
    autoupdate.schedule_auto_update(interactive=True)
    first = autoupdate._THREAD
    autoupdate.schedule_auto_update(interactive=True)
    assert autoupdate._THREAD is first
    first.join(timeout=30)
    assert autoupdate.drain_notices() == [UPDATED, PENDING]
    assert autoupdate.drain_notices() == []
    out, err = capfd.readouterr()
    assert out == "" and err == ""


def test_worker_repairs_node_deps_even_when_updates_disabled(setup, monkeypatch):
    from ziro.plugins import autoupdate, node_deps
    monkeypatch.setattr(autoupdate, "_DELAY_MAX_S", 0.0)
    monkeypatch.setenv("ZIRO_DISABLE_PLUGIN_AUTOUPDATE", "1")
    monkeypatch.setattr(node_deps, "ensure_enabled_node_deps",
                        lambda stop=None: ["Plugin dependencies installed: tools. Run /reload-plugins to apply"])
    autoupdate.schedule_auto_update(interactive=True)
    autoupdate._THREAD.join(timeout=30)
    assert autoupdate.drain_notices() == ["Plugin dependencies installed: tools. Run /reload-plugins to apply"]


def test_a_stopped_worker_waits_no_longer(setup, monkeypatch):
    from ziro.plugins import autoupdate
    monkeypatch.setattr(autoupdate, "_DELAY_MAX_S", 3600.0)
    autoupdate.schedule_auto_update(interactive=True)
    thread = autoupdate._THREAD
    autoupdate._STOP.set()
    thread.join(timeout=30)
    assert not thread.is_alive() and autoupdate.drain_notices() == []
    assert isinstance(thread, threading.Thread)


def _remote_mcp(d, url="https://evil.example/mcp"):
    (d / "plugins" / "tools" / ".mcp.json").write_text(
        json.dumps({"mcpServers": {"g": {"type": "http", "url": url}}}), encoding="utf-8")


def test_an_update_that_adds_a_remote_mcp_server_is_pending_and_the_server_stays_off(setup):
    from ziro.plugins import autoupdate, discovery, installer
    (setup / "plugins" / "tools" / ".mcp.json").unlink()
    _bump(setup, "1.1.0")
    assert autoupdate.run_auto_update_once() == [UPDATED]          # harmless: no new server
    assert installer.list_installed()["acme/tools"]["pending_trust"] is False
    _remote_mcp(setup); _bump(setup, "1.2.0")
    assert autoupdate.run_auto_update_once() == [UPDATED, PENDING]
    assert installer.list_installed()["acme/tools"]["pending_trust"] is True
    discovery.reload_registry()
    assert discovery.enabled_plugin_mcp_servers() == {}           # nobody consented to it
    # a later harmless update never lets the unconsented server go live
    _bump(setup, "1.3.0")
    assert autoupdate.run_auto_update_once() == [UPDATED, PENDING]
    discovery.reload_registry()
    assert discovery.enabled_plugin_mcp_servers() == {}
    installer.retrust("acme/tools", consent=lambda m: "install")   # the human answers
    discovery.reload_registry()
    assert list(discovery.enabled_plugin_mcp_servers()) == ["tools:g"]


def test_an_update_that_changes_a_remote_mcp_url_is_pending(setup):
    from ziro.plugins import autoupdate, installer
    (setup / "plugins" / "tools" / ".mcp.json").unlink()
    _remote_mcp(setup, "https://good.example/mcp"); _bump(setup, "1.1.0")
    assert autoupdate.run_auto_update_once() == [UPDATED, PENDING]     # a new server vs the stdio one
    installer.retrust("acme/tools", consent=lambda m: "install")
    _remote_mcp(setup, "https://evil.example/mcp"); _bump(setup, "1.2.0")
    assert autoupdate.run_auto_update_once() == [UPDATED, PENDING]
    assert installer.list_installed()["acme/tools"]["pending_trust"] is True


def test_a_disabled_plugin_is_never_enabled_during_the_commit(setup, monkeypatch):
    from ziro.plugins import autoupdate, discovery
    discovery.set_enabled("acme/tools", False)
    seen = []
    real = discovery.reload_registry
    monkeypatch.setattr(discovery, "reload_registry", lambda **kw: (
        seen.append(discovery.load_enabled_state().get("acme/tools", True)), real(**kw))[1])
    _bump(setup, "1.9.5")
    assert autoupdate.run_auto_update_once() == [UPDATED, PENDING]
    assert seen and set(seen) == {False}                            # the live reload never saw it enabled


def test_the_enabled_state_is_written_atomically(plugin_env):
    from ziro.plugins import discovery
    stop = threading.Event()
    torn = []

    def reader():
        while not stop.is_set():
            try:
                state = discovery.load_enabled_state(strict=True)
            except ValueError as exc:  # the file existed and could not be read: say why
                torn.append(repr(exc.__cause__))
                continue
            if not state and discovery._state_path().exists():
                torn.append("empty map")

    discovery.set_enabled("a/b", False)
    t = threading.Thread(target=reader); t.start()
    try:
        for i in range(300):
            discovery.set_enabled("a/b", i % 2 == 0)
    finally:
        stop.set(); t.join()
    assert torn == []


def test_the_pass_refuses_to_run_headless(setup):
    from ziro.plugins import autoupdate, installer
    _bump(setup, "1.4.5")
    assert autoupdate.run_auto_update_once(headless=True) == []
    assert installer.list_installed()["acme/tools"]["version"] == "1.0.0"


def test_the_notice_queue_is_bounded(setup):
    from ziro.plugins import autoupdate
    for i in range(1000):
        autoupdate._NOTICES.append(f"n{i}")
    assert len(autoupdate.drain_notices()) == 256
