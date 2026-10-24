"""PR 5 review fix batch 4: the installer guards (stale orphan markers, pending
trust, the staged hash, remove under the ledger lock, consent decisions).

Offline: every source is a local dir. No network, no npm, no command.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from tests.plugin_fx import marketplace_dir, plugin_env, plugin_tree  # noqa: F401


def _consent(m):
    return "install"


def _set_version(acme: Path, version: str) -> None:
    from ziro.plugins import marketplace

    pj = acme / "plugins" / "tools" / ".claude-plugin" / "plugin.json"
    pj.write_text(json.dumps({"name": "tools", "version": version}), encoding="utf-8")
    marketplace.refresh("acme")


@pytest.fixture
def acme(plugin_env):
    from ziro.plugins import marketplace

    d = marketplace_dir(plugin_env / "m", "acme", [{"name": "tools", "source": "./plugins/tools"}])
    plugin_tree(d / "plugins", "tools", version="1.0.0", dangerous=True)
    marketplace.add_marketplace("acme", str(d))
    return d


def _later() -> datetime:
    return datetime.now(timezone.utc) + timedelta(days=15)


def test_rollback_to_an_orphaned_version_clears_its_marker(acme):
    from ziro.plugins import discovery, installer

    installer.install_from_arg("tools@acme", consent=_consent)
    first = Path(installer.list_installed()["acme/tools"]["path"])
    _set_version(acme, "2.0.0")
    installer.update("acme/tools", consent=_consent)
    assert Path(str(first) + ".orphaned_at").is_file()
    _set_version(acme, "1.0.0")
    installer.update("acme/tools", consent=_consent)
    assert Path(installer.list_installed()["acme/tools"]["path"]) == first
    assert not Path(str(first) + ".orphaned_at").exists()
    ids = [p.id for p in discovery.reload_registry(claude_code_dir=acme / "nocc").plugins()]
    assert ids == ["acme/tools"]
    installer.cleanup_orphans(_later())
    assert first.is_dir()


def test_cleanup_never_deletes_the_active_version(acme):
    from ziro.plugins import installer

    installer.install_from_arg("tools@acme", consent=_consent)
    active = Path(installer.list_installed()["acme/tools"]["path"])
    Path(str(active) + ".orphaned_at").write_text(
        (datetime.now(timezone.utc) - timedelta(days=30)).isoformat())
    assert installer.cleanup_orphans() == []
    assert active.is_dir()


def test_cleanup_never_deletes_a_reserved_dir(plugin_env):
    from ziro.plugins import installer

    root = plugin_env / "ziro" / "plugins"
    old = (datetime.now(timezone.utc) - timedelta(days=30)).isoformat()
    for name in (".versions", ".marketplaces", ".staging"):
        (root / name).mkdir(parents=True)
        (root / (name + ".orphaned_at")).write_text(old)
    assert installer.cleanup_orphans() == []
    assert all((root / n).is_dir() for n in (".versions", ".marketplaces", ".staging"))


def test_cleanup_does_not_follow_a_symlink(plugin_env):
    from ziro.plugins import installer

    root = plugin_env / "ziro" / "plugins"
    outside = plugin_env / "outside"
    outside.mkdir()
    (outside / "keep.txt").write_text("x")
    slot = root / ".versions" / "tools"
    slot.mkdir(parents=True)
    link = slot / "1.0.0-deadbeef"
    link.symlink_to(outside, target_is_directory=True)
    Path(str(link) + ".orphaned_at").write_text(
        (datetime.now(timezone.utc) - timedelta(days=30)).isoformat())
    installer.cleanup_orphans()
    assert (outside / "keep.txt").is_file()


def test_pending_trust_never_grants_trust_even_without_a_previous_trust(acme):
    from ziro.core import trust
    from ziro.plugins import installer

    installer.install_from_arg("tools@acme", consent=lambda m: "safe_only")
    assert installer.list_installed()["acme/tools"]["trusted"] is False
    _set_version(acme, "2.0.0")
    listing, _ = installer_listing("acme", "tools")
    staged = installer.stage_listing(listing, plugin_id="acme/tools")
    installer.commit(staged, "install", pending_trust=True)
    e = installer.list_installed()["acme/tools"]
    assert e["trusted"] is False and e["pending_trust"] is True
    assert not trust.is_plugin_trusted("acme/tools", Path(e["path"]))


def installer_listing(market: str, name: str):
    from ziro.plugins import marketplace

    return marketplace.find_listing(market, name)


def test_commit_refuses_a_tree_that_is_not_the_staged_one(acme):
    from ziro.core import trust
    from ziro.plugins import installer

    listing, _ = installer_listing("acme", "tools")
    staged = installer.stage_listing(listing)
    staged.content_hash = "0" * 64
    res = installer.commit(staged, "install")
    assert res.status == "error"
    assert "acme/tools" not in installer.list_installed()
    assert not trust.is_plugin_recorded("acme/tools")


def test_remove_goes_through_the_locked_ledger_update(acme, monkeypatch):
    from ziro.plugins import installer

    installer.install_from_arg("tools@acme", consent=_consent)
    path = Path(installer.list_installed()["acme/tools"]["path"])
    real = installer._rmtree_install

    def racing(p, *, root):
        # another process installs while this one deletes
        installer._update_ledger(lambda d: installer._set_entry(d, "other/x", {"path": "/nowhere"}))
        real(p, root=root)

    monkeypatch.setattr(installer, "_rmtree_install", racing)
    assert installer.remove("acme/tools") is True
    assert not path.exists()
    assert list(installer.list_installed()) == ["other/x"]


def test_remove_survives_an_unwritable_ledger_and_keeps_the_tree(acme, monkeypatch):
    from ziro.plugins import installer

    installer.install_from_arg("tools@acme", consent=_consent)
    path = Path(installer.list_installed()["acme/tools"]["path"])

    def boom(data):
        raise OSError("disk full")

    monkeypatch.setattr(installer, "_save_ledger", boom)
    assert installer.remove("acme/tools") is False
    assert path.is_dir()


def test_remove_ignores_a_non_dict_ledger_entry(plugin_env):
    from ziro.plugins import installer

    ledger = plugin_env / "ziro" / "plugins" / "installed.json"
    ledger.parent.mkdir(parents=True)
    ledger.write_text(json.dumps({"a/b": "x"}))
    assert installer.remove("a/b") is False


def test_unknown_decision_is_a_cancel(acme):
    from ziro.plugins import installer

    listing, _ = installer_listing("acme", "tools")
    staged = installer.stage_listing(listing)
    res = installer.commit(staged, "yes please")  # type: ignore[arg-type]
    assert res.status == "cancelled"
    assert installer.list_installed() == {}
    installer.install_from_arg("tools@acme", consent=_consent)
    before = installer.list_installed()["acme/tools"]
    assert installer.retrust("acme/tools", consent=lambda m: "maybe").status == "cancelled"  # type: ignore[arg-type,return-value]
    assert installer.list_installed()["acme/tools"] == before


def test_a_cancelled_update_keeps_the_existing_trust(acme):
    from ziro.core import trust
    from ziro.plugins import installer

    installer.install_from_arg("tools@acme", consent=_consent)
    path = Path(installer.list_installed()["acme/tools"]["path"])
    assert trust.is_plugin_trusted("acme/tools", path)
    _set_version(acme, "2.0.0")
    assert installer.update("acme/tools", consent=lambda m: "cancel").status == "cancelled"
    assert trust.is_plugin_trusted("acme/tools", path)


def test_downgrade_adds_a_note(acme):
    from ziro.plugins import installer

    _set_version(acme, "2.0.0")
    installer.install_from_arg("tools@acme", consent=_consent)
    _set_version(acme, "1.0.0")
    res = installer.update("acme/tools", consent=_consent)
    assert res.status == "installed"
    assert any("older" in n and "2.0.0" in n for n in res.notes)


def test_retrust_passes_the_trust_entry_to_the_persona_consent(acme, monkeypatch):
    from ziro.core import trust
    from ziro.plugins import installer

    d = plugin_tree(acme / "plugins", "persona")
    (d / "agents").mkdir()
    (d / "agents" / "p.md").write_text("---\nname: p\ndescription: d\n---\nbody\n")
    pj = d / ".claude-plugin" / "plugin.json"
    pj.write_text(json.dumps({"name": "persona", "version": "1.0.0", "settings": {"agent": "p"}}))
    mj = acme / ".claude-plugin" / "marketplace.json"
    data = json.loads(mj.read_text())
    data["plugins"].append({"name": "persona", "source": "./plugins/persona"})
    mj.write_text(json.dumps(data))
    from ziro.plugins import marketplace

    marketplace.refresh("acme")
    installer.install_from_arg("persona@acme", consent=_consent)
    seen: list[object] = []
    real = trust.record_plugin_persona_consent
    monkeypatch.setattr(trust, "record_plugin_persona_consent",
                        lambda *a, **k: (seen.append(a), real(*a, **k))[1])
    assert installer.retrust("acme/persona", consent=_consent).status == "installed"
    # (id, path, trust_entry): the entry is passed like ``commit`` does (None for a native tree)
    assert len(seen) == 1 and len(seen[0]) == 3
