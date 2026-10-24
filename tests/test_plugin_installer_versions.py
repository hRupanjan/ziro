"""PR 5 Task 7: versioned installs, ledger ids, version pins, orphan cleanup,
pending trust and retrust.

Offline: every source is a local dir or a local git repo. No network, no npm,
and no command ever runs (the ask-first paths are exercised through their
refusals only).
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from tests.plugin_fx import bare_repo, marketplace_dir, plugin_env, plugin_tree  # noqa: F401


def _consent(m):
    return "install"


@pytest.fixture
def acme(plugin_env):
    from ziro.plugins import marketplace

    d = marketplace_dir(plugin_env / "m", "acme", [{"name": "tools", "source": "./plugins/tools", "category": "dev"}])
    plugin_tree(d / "plugins", "tools", version="1.0.0", dangerous=True)
    marketplace.add_marketplace("acme", str(d))
    return d


def test_marketplace_install_ledger_and_entry_file(acme):
    from ziro.plugins import discovery, installer

    res = installer.install_from_arg("tools@acme", consent=_consent)
    assert (res.status, res.plugin_id) == ("installed", "acme/tools")
    e = installer.list_installed()["acme/tools"]
    assert (e["marketplace"], e["entry_name"], e["version"], e["spec"]["kind"]) == ("acme", "tools", "1.0.0", "local")
    p = Path(e["path"])
    assert p.parent.name == "tools" and p.parent.parent.name == ".versions" and p.name.startswith("1.0.0-")
    assert json.loads((p / ".ziro-entry.json").read_text())["category"] == "dev"
    got = {x.id: x for x in discovery.reload_registry(claude_code_dir=acme / "nocc").plugins()}
    assert Path(got["acme/tools"].source.locator) == p


def test_git_install_trust_applies_to_discovered_plugin(plugin_env):
    from ziro.core import trust
    from ziro.plugins import discovery, installer

    work = plugin_tree(plugin_env / "src", "gitplug", dangerous=True)
    bare = bare_repo(work, plugin_env / "acme" / "gitplug.git")
    res = installer.install(str(bare), consent=_consent)
    assert res.status == "installed"
    plugins = discovery.reload_registry(claude_code_dir=plugin_env / "nocc").plugins()
    assert [p.id for p in plugins] == [res.plugin_id]
    assert trust.plugin_dangerous_allowed(plugins[0].id, Path(plugins[0].source.locator)) is True


def test_update_is_noop_while_manifest_version_pinned(acme):
    from ziro.plugins import installer, marketplace

    installer.install_from_arg("tools@acme", consent=_consent)
    (acme / "plugins" / "tools" / "skills" / "s1" / "SKILL.md").write_text("edited", encoding="utf-8")
    marketplace.refresh("acme")
    res = installer.update("tools@acme", consent=lambda m: pytest.fail("no consent on a no-op"))
    assert res.status == "unchanged"


def test_version_bump_installs_new_dir_and_orphans_old(acme):
    from ziro.plugins import installer, marketplace

    installer.install_from_arg("tools@acme", consent=_consent)
    old = Path(installer.list_installed()["acme/tools"]["path"])
    pj = acme / "plugins" / "tools" / ".claude-plugin" / "plugin.json"
    pj.write_text(json.dumps({"name": "tools", "version": "1.1.0"}), encoding="utf-8")
    marketplace.refresh("acme")
    res = installer.update("acme/tools", consent=_consent)
    new = Path(installer.list_installed()["acme/tools"]["path"])
    assert res.status == "installed" and new != old and new.name.startswith("1.1.0-")
    assert old.is_dir() and Path(str(old) + ".orphaned_at").is_file()


def test_unknown_version_uses_content_hash(plugin_env):
    from ziro.plugins import installer

    src = plugin_tree(plugin_env / "src", "loose", version=None)
    installer.install(str(src), consent=_consent)
    assert installer.update("local/loose", consent=_consent).status == "unchanged"
    (src / "skills" / "s1" / "SKILL.md").write_text("new", encoding="utf-8")
    assert installer.update("local/loose", consent=_consent).status == "installed"


def test_orphans_skipped_by_discovery_and_cleaned_after_14_days(acme):
    from ziro.plugins import discovery, installer

    installer.install_from_arg("tools@acme", consent=_consent)
    path = Path(installer.list_installed()["acme/tools"]["path"])
    stale = path.parent / "0.9.0-deadbeef"
    stale.mkdir()
    (stale / ".claude-plugin").mkdir()
    (stale / ".claude-plugin" / "plugin.json").write_text('{"name": "tools"}')
    marker = Path(str(stale) + ".orphaned_at")
    marker.write_text((datetime.now(timezone.utc) - timedelta(days=15)).isoformat())
    fresh = path.parent / "0.9.5-cafecafe"
    fresh.mkdir()
    Path(str(fresh) + ".orphaned_at").write_text(datetime.now(timezone.utc).isoformat())
    ids = [p.id for p in discovery.reload_registry(claude_code_dir=acme / "nocc").plugins()]
    assert ids == ["acme/tools"]
    assert installer.cleanup_orphans() == [stale]
    assert not stale.exists() and not marker.exists() and fresh.exists()


def test_pending_trust_then_retrust(acme):
    from ziro.core import trust
    from ziro.plugins import installer, marketplace

    installer.install_from_arg("tools@acme", consent=_consent)
    pj = acme / "plugins" / "tools" / ".claude-plugin" / "plugin.json"
    pj.write_text(json.dumps({"name": "tools", "version": "2.0.0"}), encoding="utf-8")
    marketplace.refresh("acme")
    listing, _ = marketplace.find_listing("acme", "tools")
    staged = installer.stage_listing(listing, plugin_id="acme/tools")
    res = installer.commit(staged, "safe_only", pending_trust=True)
    e = installer.list_installed()["acme/tools"]
    assert res.status == "safe_only" and e["pending_trust"] is True
    assert trust.is_plugin_recorded("acme/tools") and not trust.is_plugin_trusted("acme/tools", Path(e["path"]))
    assert installer.retrust("acme/tools", consent=_consent).status == "installed"
    e = installer.list_installed()["acme/tools"]
    assert e["pending_trust"] is False and trust.is_plugin_trusted("acme/tools", Path(e["path"]))


def test_slot_collision_refused(acme, plugin_env):
    from ziro.plugins import installer

    installer.install(str(plugin_tree(plugin_env / "src", "tools")), consent=_consent)  # local/tools owns slot "tools"
    res = installer.install_from_arg("tools@acme", consent=_consent)
    assert res.status == "error" and 'plugin directory "tools" is already used by local/tools' in res.message


# --- the guards -------------------------------------------------------------

def test_pending_trust_never_grants_trust(acme):
    """The pending record is not a trust: the plugin stays inert until a human
    consents again (the consent is still required)."""
    from ziro.core import trust
    from ziro.plugins import installer, marketplace

    installer.install_from_arg("tools@acme", consent=_consent)
    pj = acme / "plugins" / "tools" / ".claude-plugin" / "plugin.json"
    pj.write_text(json.dumps({"name": "tools", "version": "3.0.0"}), encoding="utf-8")
    marketplace.refresh("acme")
    listing, _ = marketplace.find_listing("acme", "tools")
    staged = installer.stage_listing(listing, plugin_id="acme/tools")
    installer.commit(staged, "safe_only", pending_trust=True)
    e = installer.list_installed()["acme/tools"]
    assert trust.plugin_dangerous_allowed("acme/tools", Path(e["path"])) is False


def test_retrust_safe_only_keeps_it_untrusted_and_cancel_changes_nothing(acme):
    from ziro.core import trust
    from ziro.plugins import installer

    installer.install_from_arg("tools@acme", consent=_consent)
    before = installer.list_installed()["acme/tools"]
    res = installer.retrust("acme/tools", consent=lambda m: "safe_only")
    assert res.status == "safe_only"
    assert trust.is_plugin_trusted("acme/tools", Path(before["path"])) is False
    pending = installer.list_installed()["acme/tools"]
    assert pending["pending_trust"] is False and pending["consent"] == "safe_only"
    res = installer.retrust("acme/tools", consent=lambda m: "cancel")
    assert res.status == "cancelled"
    assert installer.list_installed()["acme/tools"] == pending


def test_a_command_source_needs_an_approval(plugin_env):
    """No command runs without a human's yes for that exact text."""
    from ziro.plugins import installer, marketplace

    d = marketplace_dir(plugin_env / "m", "cmdm", [
        {"name": "cmder", "source": {"source": "command", "command": "echo hi"}}])
    marketplace.add_marketplace("cmdm", str(d))
    listing, _ = marketplace.find_listing("cmdm", "cmder")
    res = installer.stage_listing(listing)
    assert isinstance(res, installer.InstallResult)
    assert res.status == "needs_approval"
    assert res.command is not None and "echo" in res.command and "hi" in res.command
    assert installer.list_installed() == {}


def test_a_command_source_is_refused_under_strict_security(plugin_env, monkeypatch):
    from ziro.plugins import installer, marketplace

    monkeypatch.setenv("ZIRO_STRICT_SECURITY", "1")
    d = marketplace_dir(plugin_env / "m", "cmdm", [
        {"name": "cmder", "source": {"source": "command", "command": "echo hi"}}])
    marketplace.add_marketplace("cmdm", str(d))
    listing, _ = marketplace.find_listing("cmdm", "cmder")
    res = installer.stage_listing(listing, approve_command=lambda text: True)
    assert isinstance(res, installer.InstallResult)
    assert res.status == "refused"
    assert installer.list_installed() == {}


def test_the_version_directory_name_cannot_escape(plugin_env):
    """A plugin-controlled version string never becomes a path segment."""
    from ziro.plugins import installer

    src = plugin_tree(plugin_env / "src", "sneaky")
    (src / ".claude-plugin" / "plugin.json").write_text(
        json.dumps({"name": "sneaky", "version": "../../escape"}), encoding="utf-8")
    res = installer.install(str(src), consent=_consent)
    assert res.status == "installed"
    p = Path(res.path)
    assert p.parent.name == "sneaky" and p.parent.parent.name == ".versions"
    assert "/" not in p.name and p.name not in (".", "..")
    assert p.parent.parent.parent == p.parents[2]  # the plugins root, nothing above it


def test_orphan_cleanup_only_removes_marked_and_old_dirs(acme):
    """Only a dir carrying Ziro's marker and older than 14 days is removed."""
    from ziro.plugins import installer

    installer.install_from_arg("tools@acme", consent=_consent)
    slot = Path(installer.list_installed()["acme/tools"]["path"]).parent
    unmarked = slot / "0.8.0-00000000"
    unmarked.mkdir()
    old = slot / "0.8.1-11111111"
    old.mkdir()
    (old / "f.txt").write_text("x", encoding="utf-8")
    old_marker = Path(str(old) + ".orphaned_at")
    old_marker.write_text((datetime.now(timezone.utc) - timedelta(days=20)).isoformat())
    fresh = slot / "0.8.2-22222222"
    fresh.mkdir()
    Path(str(fresh) + ".orphaned_at").write_text(datetime.now(timezone.utc).isoformat())
    broken = slot / "0.8.3-33333333"
    broken.mkdir()
    Path(str(broken) + ".orphaned_at").write_text("not a timestamp")
    removed = installer.cleanup_orphans()
    assert removed == [old]
    assert unmarked.is_dir() and fresh.is_dir() and broken.is_dir()
    assert not old.exists() and not old_marker.exists()


def test_orphan_cleanup_never_touches_a_dir_outside_the_plugins_dir(plugin_env, monkeypatch):
    """The cleanup only walks the plugins roots, and only a marked dir there."""
    from ziro.plugins import installer

    outside = plugin_env / "outside"
    outside.mkdir()
    (outside / "keep.txt").write_text("x", encoding="utf-8")
    marker = Path(str(outside) + ".orphaned_at")
    marker.write_text((datetime.now(timezone.utc) - timedelta(days=30)).isoformat())
    assert installer.cleanup_orphans() == []
    assert outside.is_dir() and marker.is_file()


def test_a_ledger_path_outside_the_plugins_root_is_not_discovered(plugin_env):
    """The ledger may not point discovery at an arbitrary directory."""
    from ziro.plugins import discovery, installer

    outside = plugin_env / "outside"
    plugin_tree(outside, "ghost")
    installer._save_ledger({"ghost/evil": {"source": "x", "ref": None, "scope": "user",
                                           "path": str(outside), "trusted": False}})
    ids = [p.id for p in discovery.reload_registry(claude_code_dir=plugin_env / "nocc").plugins()]
    assert ids == []
    # the plugins root itself is never a plugin
    root = installer._plugins_dir("user")
    root.mkdir(parents=True, exist_ok=True)
    installer._save_ledger({"ghost/root": {"source": "x", "ref": None, "scope": "user",
                                          "path": str(root), "trusted": False}})
    ids = [p.id for p in discovery.reload_registry(claude_code_dir=plugin_env / "nocc").plugins()]
    assert ids == []


def test_a_ledger_write_failure_is_an_error_and_keeps_the_ledger(plugin_env, monkeypatch):
    """A ledger that cannot be written is an error, not a silent success."""
    from ziro.plugins import installer

    src = plugin_tree(plugin_env / "src", "ok")
    from ziro.state import fileio

    def boom(path, text, *, secret=False):
        raise OSError("read-only file system")

    monkeypatch.setattr(fileio, "atomic_write_text", boom)
    res = installer.install(str(src), consent=_consent)
    assert res.status == "error" and "ledger" in res.message
    assert installer.list_installed() == {}


def test_the_update_of_a_removed_marketplace_entry_is_an_error(acme):
    from ziro.plugins import installer, marketplace

    installer.install_from_arg("tools@acme", consent=_consent)
    mj = acme / ".claude-plugin" / "marketplace.json"
    mj.write_text(json.dumps({"name": "acme", "plugins": []}), encoding="utf-8")
    marketplace.refresh("acme")
    res = installer.update("acme/tools", consent=_consent)
    assert res.status == "error" and "acme" in res.message


def test_installing_a_plugin_the_marketplace_does_not_offer_is_an_error(acme):
    from ziro.plugins import installer

    res = installer.install_from_arg("ghost@acme", consent=_consent)
    assert res.status == "error"
    assert "ghost" in res.message and "acme" in res.message
    assert installer.list_installed() == {}


def test_the_ledger_records_the_spec_and_the_pending_flag(acme):
    from ziro.plugins import installer

    installer.install_from_arg("tools@acme", consent=_consent)
    e = installer.list_installed()["acme/tools"]
    assert e["pending_trust"] is False
    assert e["spec"]["kind"] == "local" and e["spec"]["path"]
    assert e["installed_at"] and e["content_hash"]
    assert e["source"] and e["scope"] == "user"


def test_cleanup_orphans_honours_the_given_clock_and_age(acme):
    from ziro.plugins import installer

    installer.install_from_arg("tools@acme", consent=_consent)
    slot = Path(installer.list_installed()["acme/tools"]["path"]).parent
    old = slot / "0.7.0-44444444"
    old.mkdir()
    marker = Path(str(old) + ".orphaned_at")
    marker.write_text("2026-01-01T00:00:00+00:00")
    now = datetime(2026, 1, 10, tzinfo=timezone.utc)
    assert installer.cleanup_orphans(now) == []
    assert old.is_dir()
    assert installer.cleanup_orphans(now, max_age_days=5) == [old]
    assert not old.exists() and not marker.exists()


def test_retrust_of_a_missing_tree_is_an_error(acme):
    from ziro.plugins import installer

    installer.install_from_arg("tools@acme", consent=_consent)
    path = Path(installer.list_installed()["acme/tools"]["path"])
    installer._rmtree_install(path, root=installer._plugins_dir("user"))
    res = installer.retrust("acme/tools", consent=_consent)
    assert res.status == "error" and "missing" in res.message


def test_a_rename_repoints_the_entry_name(acme):
    """A renamed marketplace entry keeps the install id and re-points the name."""
    from ziro.plugins import installer, marketplace

    installer.install_from_arg("tools@acme", consent=_consent)
    mj = acme / ".claude-plugin" / "marketplace.json"
    data = json.loads(mj.read_text())
    data["renames"] = {"tools": "tools2"}
    data["plugins"].append({"name": "tools2", "source": "./plugins/tools"})
    mj.write_text(json.dumps(data))
    marketplace.refresh("acme")
    res = installer.update("acme/tools", consent=_consent)
    assert res.status in ("installed", "unchanged")
    assert installer.list_installed()["acme/tools"]["entry_name"] == "tools2"
    assert any("renamed" in note for note in res.notes)
