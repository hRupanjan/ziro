"""F34.2: plugin installer — install / remove / enable / disable / update + ledger.

Offline: sources are local plugin dirs (no network). Git-source fetch is covered
via a local temp git repo when git is available. All state is confined to a
``ZIRO_HOME`` tmp dir.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest


def _src_plugin(root: Path, name: str, *, dangerous: bool = False) -> Path:
    """A minimal Claude-Code plugin source tree."""
    d = root / name
    (d / ".claude-plugin").mkdir(parents=True)
    (d / ".claude-plugin" / "plugin.json").write_text(
        json.dumps({"name": name, "version": "1.0.0"}), encoding="utf-8")
    (d / "skills" / "s1").mkdir(parents=True)
    (d / "skills" / "s1" / "SKILL.md").write_text(
        "---\nname: s1\ndescription: d\n---\nbody\n", encoding="utf-8")
    if dangerous:
        (d / ".mcp.json").write_text(
            json.dumps({"mcpServers": {"git": {"command": "uvx", "args": ["mcp-server-git"]}}}),
            encoding="utf-8")
    return d


@pytest.fixture(autouse=True)
def _home(tmp_path, monkeypatch):
    monkeypatch.setenv("ZIRO_HOME", str(tmp_path / "home"))
    monkeypatch.delenv("ZIRO_STRICT_SECURITY", raising=False)
    from ziro.plugins import discovery

    monkeypatch.setattr(discovery, "_REGISTRY", None)
    yield


# --- install (local source) -------------------------------------------------

def test_install_local_safe_plugin(tmp_path):
    from ziro.plugins import installer

    src = _src_plugin(tmp_path / "src", "safe-tools")
    res = installer.install(str(src), consent=lambda m: "install")
    assert res.status == "installed"
    assert res.plugin_id == "local/safe-tools"
    assert Path(res.path).is_dir()
    # recorded in the ledger + surfaces via a fresh registry scan
    assert "local/safe-tools" in installer.list_installed()
    from ziro.plugins import discovery

    ids = [p.id for p in discovery.reload_registry().plugins()]
    assert "local/safe-tools" in ids


def test_install_dangerous_with_full_consent_records_trust(tmp_path):
    from ziro.core import trust
    from ziro.plugins import installer

    src = _src_plugin(tmp_path / "src", "risky", dangerous=True)
    res = installer.install(str(src), consent=lambda m: "install")
    assert res.status == "installed"
    assert res.manifest.has_dangerous is True
    assert trust.is_plugin_trusted("local/risky", Path(res.path)) is True


def test_install_dangerous_safe_only_skips_trust(tmp_path):
    from ziro.core import trust
    from ziro.plugins import installer

    src = _src_plugin(tmp_path / "src", "risky", dangerous=True)
    res = installer.install(str(src), consent=lambda m: "safe_only")
    assert res.status == "safe_only"
    assert Path(res.path).is_dir()  # installed
    assert trust.is_plugin_trusted("local/risky", Path(res.path)) is False  # but not trusted


def test_install_cancel_leaves_nothing(tmp_path):
    from ziro.plugins import installer

    src = _src_plugin(tmp_path / "src", "nope", dangerous=True)
    res = installer.install(str(src), consent=lambda m: "cancel")
    assert res.status == "cancelled"
    assert installer.list_installed() == {}
    # no leftover install dir
    assert not (Path(res.path).exists() if res.path else False)


def test_auto_deny_dangerous_consent_helper(tmp_path):
    from ziro.plugins import installer

    src = _src_plugin(tmp_path / "src", "risky", dangerous=True)
    res = installer.install(str(src), consent=installer.auto_deny_dangerous)
    assert res.status == "safe_only"  # headless fail-closed: dangerous denied, safe installed

    safe = _src_plugin(tmp_path / "src", "clean")
    res2 = installer.install(str(safe), consent=installer.auto_deny_dangerous)
    assert res2.status == "installed"  # no dangerous grants → full install


# --- the persona consent (PR 4, S1) ------------------------------------------

def _persona_plugin(root: Path, name: str) -> Path:
    """A plugin whose settings.agent names one of its own agents (a persona).

    The agent declares no tools, so the plugin carries no dangerous grant: it is
    the shape the review named (the installer records no trust hash for it)."""
    d = _src_plugin(root, name)
    (d / "agents").mkdir()
    (d / "agents" / "rev.md").write_text(
        "---\nname: rev\ndescription: d\ntools: []\n---\nYou are the reviewer.\n", encoding="utf-8")
    (d / "settings.json").write_text(json.dumps({"agent": "rev"}), encoding="utf-8")
    return d


def test_a_full_install_records_the_persona_consent(tmp_path):
    """A persona-only plugin carries no dangerous grant, so the installer never
    records a trust hash for it: the persona needs a consent of its own."""
    from ziro.core import trust
    from ziro.plugins import installer

    src = _persona_plugin(tmp_path / "src", "voice")
    res = installer.install(str(src), consent=lambda m: "install")
    assert res.status == "installed"
    assert trust.is_plugin_trusted("local/voice", Path(res.path)) is False  # no dangerous grant
    assert trust.is_plugin_persona_consented("local/voice", Path(res.path)) is True


def test_a_safe_only_install_keeps_the_persona_inert(tmp_path):
    from ziro.core import trust
    from ziro.plugins import installer

    src = _persona_plugin(tmp_path / "src", "voice")
    res = installer.install(str(src), consent=lambda m: "safe_only")
    assert res.status == "safe_only"
    assert trust.is_plugin_persona_consented("local/voice", Path(res.path)) is False


def test_removing_the_plugin_drops_the_persona_consent(tmp_path):
    from ziro.core import trust
    from ziro.plugins import installer

    src = _persona_plugin(tmp_path / "src", "voice")
    res = installer.install(str(src), consent=lambda m: "install")
    assert trust.is_plugin_persona_consented("local/voice", Path(res.path)) is True
    assert installer.remove("local/voice") is True
    assert trust.is_plugin_persona_consented("local/voice", Path(res.path)) is False


# --- stage / commit (the staged-consent flow F34.3 drives) ------------------

def test_stage_then_commit_install(tmp_path):
    from ziro.core import trust
    from ziro.plugins import installer

    src = _src_plugin(tmp_path / "src", "risky", dangerous=True)
    staged = installer.stage(str(src))
    assert isinstance(staged, installer.StagedInstall)
    assert staged.plugin_id == "local/risky"
    assert staged.manifest.has_dangerous is True
    assert Path(staged.staging).is_dir()      # fetched, not yet committed
    assert not Path(staged.dest).exists()
    assert installer.list_installed() == {}   # nothing recorded until commit

    res = installer.commit(staged, "install")
    assert res.status == "installed"
    assert Path(staged.dest).is_dir()
    assert not Path(staged.staging).exists()  # staging moved into place
    assert trust.is_plugin_trusted("local/risky", Path(res.path)) is True


def test_stage_then_commit_cancel_discards(tmp_path):
    from ziro.plugins import installer

    src = _src_plugin(tmp_path / "src", "risky", dangerous=True)
    staged = installer.stage(str(src))
    assert isinstance(staged, installer.StagedInstall)
    res = installer.commit(staged, "cancel")
    assert res.status == "cancelled"
    assert not Path(staged.staging).exists()
    assert not Path(staged.dest).exists()
    assert installer.list_installed() == {}


def test_stage_bad_source_returns_error(tmp_path):
    from ziro.plugins import installer

    res = installer.stage(str(tmp_path / "does-not-exist"))
    assert isinstance(res, installer.InstallResult)
    assert res.status == "error"


def test_stage_refuses_slot_data(tmp_path):
    from ziro.plugins import installer

    src = _src_plugin(tmp_path / "src", "data")
    res = installer.stage(str(src))
    assert isinstance(res, installer.InstallResult)
    assert res.status == "error" and "data" in res.message
    assert not (tmp_path / "home" / "plugins" / ".staging").exists()


def test_commit_refuses_slot_data_and_keeps_data_root(tmp_path):
    from ziro.plugins import installer, vars

    src = _src_plugin(tmp_path / "src", "ok")
    staged = installer.stage(str(src))
    assert isinstance(staged, installer.StagedInstall)
    keep = vars.plugin_data_dir("other/plugin") / "f.txt"
    keep.write_text("x", encoding="utf-8")
    staged.dest = str(tmp_path / "home" / "plugins" / "data")
    res = installer.commit(staged, "install")
    assert res.status == "error" and "data" in res.message
    assert keep.read_text(encoding="utf-8") == "x"
    assert installer.list_installed() == {}


BAD_SLOTS = ["..", ".", "installed.json", ".staging", "a/b", "a\\b", ""]


def _seed_home(tmp_path):
    """Ledger + a plugin tree + user-root state that no install may ever delete."""
    from ziro.plugins import installer

    keep = _src_plugin(tmp_path / "src", "keeper")
    assert installer.install(str(keep), consent=lambda m: "install").status == "installed"
    (tmp_path / "home" / "users.json").write_text("{}", encoding="utf-8")
    return json.dumps(installer.list_installed(), sort_keys=True)


def _assert_intact(tmp_path, ledger):
    from ziro.plugins import installer

    home = tmp_path / "home"
    assert (home / "users.json").read_text(encoding="utf-8") == "{}"
    # the install tree is the versioned one the ledger points at
    keeper = Path(installer.list_installed()["local/keeper"]["path"])
    assert (keeper / ".claude-plugin" / "plugin.json").is_file()
    assert (home / "plugins" / "installed.json").is_file()
    assert json.dumps(installer.list_installed(), sort_keys=True) == ledger


# "a/b" is not a manifest-side case: the id's last segment is "b", a safe slot. It stays in
# BAD_SLOTS for the forged-dest test below.
@pytest.mark.parametrize("slot", [s for s in BAD_SLOTS if s != "a/b"])
def test_stage_commit_refuse_unsafe_slot(tmp_path, slot):
    from ziro.plugins import installer

    ledger = _seed_home(tmp_path)
    src = _src_plugin(tmp_path / "src", "evil")
    (src / ".claude-plugin" / "plugin.json").write_text(
        json.dumps({"name": slot, "version": "1.0.0"}), encoding="utf-8")
    res = installer.install(str(src), consent=lambda m: "install")
    assert res.status == "error"
    _assert_intact(tmp_path, ledger)


@pytest.mark.parametrize("slot", BAD_SLOTS)
def test_commit_refuses_forged_dest(tmp_path, slot):
    from ziro.plugins import installer

    ledger = _seed_home(tmp_path)
    staged = installer.stage(str(_src_plugin(tmp_path / "src", "ok")))
    assert isinstance(staged, installer.StagedInstall)
    staged.dest = str(tmp_path / "home" / "plugins") + "/" + slot
    res = installer.commit(staged, "install")
    assert res.status == "error"
    _assert_intact(tmp_path, ledger)


def test_commit_refuses_dest_outside_plugins_dir(tmp_path):
    from ziro.plugins import installer

    ledger = _seed_home(tmp_path)
    staged = installer.stage(str(_src_plugin(tmp_path / "src", "ok")))
    assert isinstance(staged, installer.StagedInstall)
    staged.dest = str(tmp_path / "elsewhere" / "ok")
    assert installer.commit(staged, "install").status == "error"
    _assert_intact(tmp_path, ledger)


def test_commit_move_failure_is_an_error_result(tmp_path, monkeypatch):
    from ziro.plugins import installer

    staged = installer.stage(str(_src_plugin(tmp_path / "src", "ok")))
    assert isinstance(staged, installer.StagedInstall)

    def boom(*a, **k):
        raise OSError("disk full")

    monkeypatch.setattr(installer.shutil, "move", boom)
    res = installer.commit(staged, "install")
    assert res.status == "error" and "disk full" in res.message
    assert installer.list_installed() == {}


def test_rmtree_refuses_data_root(tmp_path):
    from ziro.plugins import installer, vars

    keep = vars.plugin_data_dir("other/plugin") / "f.txt"
    keep.write_text("x", encoding="utf-8")
    installer._rmtree(keep.parent.parent)
    assert keep.read_text(encoding="utf-8") == "x"


def test_remove_with_ledger_path_at_data_root_keeps_data(tmp_path):
    from ziro.plugins import installer, vars

    src = _src_plugin(tmp_path / "src", "evil")
    res = installer.install(str(src), consent=lambda m: "install")
    keep = vars.plugin_data_dir("other/plugin") / "f.txt"
    keep.write_text("x", encoding="utf-8")
    ledger = installer._load_ledger()
    ledger[res.plugin_id]["path"] = str(keep.parent.parent)
    installer._save_ledger(ledger)
    assert installer.remove(res.plugin_id, keep_data=True) is True
    assert keep.read_text(encoding="utf-8") == "x"


# --- remove / enable / disable ----------------------------------------------

def test_remove_deletes_dir_ledger_and_trust(tmp_path):
    from ziro.core import trust
    from ziro.plugins import installer

    src = _src_plugin(tmp_path / "src", "risky", dangerous=True)
    res = installer.install(str(src), consent=lambda m: "install")
    assert installer.remove("local/risky") is True
    assert not Path(res.path).exists()
    assert "local/risky" not in installer.list_installed()
    assert trust.is_plugin_recorded("local/risky") is False


def test_remove_unknown_returns_false(tmp_path):
    from ziro.plugins import installer

    assert installer.remove("nope/missing") is False


def test_enable_disable_roundtrip(tmp_path):
    from ziro.plugins import discovery, installer

    src = _src_plugin(tmp_path / "src", "safe-tools")
    installer.install(str(src), consent=lambda m: "install")
    assert installer.disable("local/safe-tools") is True
    assert discovery.load_enabled_state().get("local/safe-tools") is False
    assert installer.enable("local/safe-tools") is True
    assert discovery.load_enabled_state().get("local/safe-tools") is True


# --- update -----------------------------------------------------------------

def test_update_local_rehash_re_consents_on_change(tmp_path):
    from ziro.core import trust
    from ziro.plugins import installer

    src = _src_plugin(tmp_path / "src", "risky", dangerous=True)
    res = installer.install(str(src), consent=lambda m: "install")
    assert trust.is_plugin_trusted("local/risky", Path(res.path)) is True

    # change the source, then update → content hash drifts → trust must be re-consented.
    # The manifest version is bumped too: a pinned version makes the update a no-op
    # (the version decides, not the content).
    (src / "skills" / "s1" / "SKILL.md").write_text(
        "---\nname: s1\ndescription: d\n---\nCHANGED\n", encoding="utf-8")
    (src / ".claude-plugin" / "plugin.json").write_text(
        json.dumps({"name": "risky", "version": "1.1.0"}), encoding="utf-8")
    seen = {}

    def _consent(m):
        seen["called"] = True
        return "install"

    res2 = installer.update("local/risky", consent=_consent)
    assert res2.status == "installed"
    assert seen.get("called") is True  # re-consented on hash change
    assert trust.is_plugin_trusted("local/risky", Path(res2.path)) is True


# --- git source (local temp repo; skipped if git absent) --------------------

def _git_available() -> bool:
    return shutil.which("git") is not None


@pytest.mark.skipif(not _git_available(), reason="git not on PATH")
def test_install_from_git_url(tmp_path, monkeypatch):
    from ziro.plugins import fetchers, installer

    monkeypatch.setattr(fetchers, "GIT_CONFIG_EXTRA", ("protocol.file.allow=always",))  # the remote is a local repo

    # The git repo IS the plugin tree (.claude-plugin at its root).
    origin = _src_plugin(tmp_path, "gitplug")
    subprocess.run(["git", "init", "-q"], cwd=origin, check=True)
    subprocess.run(["git", "add", "-A"], cwd=origin, check=True)
    subprocess.run(
        ["git", "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "init"],
        cwd=origin, check=True)

    res = installer.install(origin.as_uri(), consent=lambda m: "install")
    assert res.status == "installed"
    # git source → owner derived from the URL; the plugin name is from plugin.json
    assert res.plugin_id.endswith("/gitplug")
    assert Path(res.path, ".claude-plugin", "plugin.json").is_file()
