"""PR 5 review gate, batch 11b: one regression test per fixed behaviour bug.

Fully offline: every marketplace is a local directory, nothing touches the network.
"""

from __future__ import annotations

import asyncio
import io
import json
import tarfile
import threading
import time
import types
import zipfile
from pathlib import Path

import pytest

from tests.plugin_fx import marketplace_dir, plugin_env, plugin_tree  # noqa: F401


def _consent(decision: str):
    return lambda manifest: decision


def _write_market(d: Path, plugins: list[dict], **top: object) -> None:
    (d / ".claude-plugin" / "marketplace.json").write_text(
        json.dumps({"name": d.name, "plugins": plugins, **top}), encoding="utf-8")


@pytest.fixture
def acme(plugin_env):
    from ziro.plugins import marketplace

    d = marketplace_dir(plugin_env / "m", "acme", [{"name": "tools", "source": "./plugins/tools"}])
    plugin_tree(d / "plugins", "tools")
    marketplace.add_marketplace("acme", str(d))
    return d


# --- a renamed plugin installed again keeps its ledger id ---------------------------------------


def test_a_renamed_plugin_installed_again_keeps_its_one_ledger_id(acme):
    from ziro.plugins import installer, marketplace

    assert installer.install_from_arg("acme:tools", consent=_consent("install")).status == "installed"
    plugin_tree(acme / "plugins", "tools2")
    _write_market(acme, [{"name": "tools2", "source": "./plugins/tools2"}], renames={"tools": "tools2"})
    assert marketplace.refresh("acme") is not None

    res = installer.install_from_arg("acme:tools", consent=_consent("install"))

    assert res.status == "installed" and res.plugin_id == "acme/tools"
    assert set(installer.list_installed()) == {"acme/tools"}


# --- a marketplace entry's dependencies are read ------------------------------------------------


def _market_with_app(plugin_env, entry_deps, manifest_deps):
    from ziro.plugins import marketplace

    d = marketplace_dir(plugin_env / "m", "acme", [
        {"name": "app", "source": "./plugins/app", **({"dependencies": entry_deps} if entry_deps else {})}])
    app = plugin_tree(d / "plugins", "app")
    if manifest_deps:
        (app / ".claude-plugin" / "plugin.json").write_text(
            json.dumps({"name": "app", "version": "1.0.0", "dependencies": manifest_deps}), encoding="utf-8")
    marketplace.add_marketplace("acme", str(d))


def test_the_dependencies_of_a_marketplace_entry_are_read(plugin_env):
    from ziro.plugins import installer

    _market_with_app(plugin_env, [{"name": "dep"}], None)
    assert installer.install_from_arg("acme:app", consent=_consent("install")).status == "installed"
    assert [d.name for d in installer._installed_dependencies("acme/app")] == ["dep"]


def test_a_manifest_that_declares_dependencies_wins_over_the_entry(plugin_env):
    from ziro.plugins import installer

    _market_with_app(plugin_env, [{"name": "from-entry"}], [{"name": "from-manifest"}])
    installer.install_from_arg("acme:app", consent=_consent("install"))
    assert [d.name for d in installer._installed_dependencies("acme/app")] == ["from-manifest"]


# --- remove / enable / disable normalize the id, also without the marketplace -------------------


def test_remove_enable_disable_take_both_id_forms_even_after_the_marketplace_is_gone(acme):
    from ziro.plugins import discovery, installer, marketplace

    installer.install_from_arg("acme:tools", consent=_consent("install"))
    assert installer.disable("tools@acme") is True            # registered marketplace: engine normalizes
    assert discovery.load_enabled_state()["acme/tools"] is False
    assert marketplace.remove_marketplace("acme") is True

    assert installer.normalize_plugin_id("acme:tools") == "acme/tools"
    assert installer.normalize_plugin_id("tools@acme") == "acme/tools"
    assert installer.normalize_plugin_id("tools@nope") == "tools@nope"
    assert installer.enable("acme:tools") is True
    assert installer.remove("tools@acme") is True
    assert installer.list_installed() == {}


# --- a corrupt archive only ever leaves as FetchError --------------------------------------------


def _zip_with_bad_deflate(path: Path) -> None:
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("top/a.txt", "hello world " * 400)
    raw = bytearray(path.read_bytes())
    start = 30 + len("top/a.txt")                              # first byte of the deflate stream
    raw[start] = 0xFF                                          # a block type zlib refuses
    path.write_bytes(bytes(raw))


def test_a_corrupt_zip_is_a_fetch_error(tmp_path):
    from ziro.plugins.fetchers import FetchError, safe_extract

    archive = tmp_path / "a.zip"
    _zip_with_bad_deflate(archive)
    with pytest.raises(FetchError):
        safe_extract(archive, tmp_path / "out")
    assert not (tmp_path / "out").exists()


def test_a_truncated_tarball_is_a_fetch_error(tmp_path):
    from ziro.plugins.fetchers import FetchError, safe_extract

    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as t:
        data = b"x" * 200_000
        info = tarfile.TarInfo("top/big.bin")
        info.size = len(data)
        t.addfile(info, io.BytesIO(data))
    archive = tmp_path / "a.tar.gz"
    archive.write_bytes(buf.getvalue()[: len(buf.getvalue()) // 2])
    with pytest.raises(FetchError):
        safe_extract(archive, tmp_path / "out")
    assert not (tmp_path / "out").exists()


# --- registry and consent records are read-modify-written inside the lock ------------------------


def _race(workers):
    threads = [threading.Thread(target=w, name=f"w{i}") for i, w in enumerate(workers)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=30)


def test_two_concurrent_adds_lose_no_marketplace(plugin_env, monkeypatch):
    from ziro.plugins import marketplace

    dirs = []
    for name in ("one", "two"):
        d = marketplace_dir(plugin_env / "m", name, [])
        dirs.append((name, str(d)))
    real = marketplace.load_marketplaces

    def slow_load():
        data = real()
        if threading.current_thread().name.startswith("w"):
            time.sleep(0.3)                                     # both threads hold a stale snapshot
        return data

    monkeypatch.setattr(marketplace, "load_marketplaces", slow_load)
    _race([lambda n=n, s=s: marketplace.add_marketplace(n, s) for n, s in dirs])
    monkeypatch.setattr(marketplace, "load_marketplaces", real)
    assert set(real()) == {"one", "two"}


def test_concurrent_consent_records_lose_none(plugin_env, monkeypatch):
    from ziro.plugins import marketplace

    real = marketplace._prompt_records

    def slow_records():
        data = real()
        if threading.current_thread().name.startswith("w"):
            time.sleep(0.3)
        return data

    monkeypatch.setattr(marketplace, "_prompt_records", slow_records)
    _race([lambda k=k: marketplace._update_prompt_records(
        lambda declined, refused: declined.__setitem__(k, "src")) for k in ("a", "b")])
    monkeypatch.setattr(marketplace, "_prompt_records", real)
    assert set(real()["declined"]) == {"a", "b"}


def test_set_auto_update_does_not_undo_a_concurrent_add(plugin_env, monkeypatch):
    from ziro.plugins import marketplace

    d1 = marketplace_dir(plugin_env / "m", "one", [])
    d2 = marketplace_dir(plugin_env / "m", "two", [])
    marketplace.add_marketplace("one", str(d1))
    real = marketplace.load_marketplaces

    def slow_load():
        data = real()
        if threading.current_thread().name.startswith("w"):
            time.sleep(0.3)
        return data

    monkeypatch.setattr(marketplace, "load_marketplaces", slow_load)
    _race([lambda: marketplace.set_auto_update("one", True), lambda: marketplace.add_marketplace("two", str(d2))])
    monkeypatch.setattr(marketplace, "load_marketplaces", real)
    got = real()
    assert set(got) == {"one", "two"} and got["one"].get("auto_update") is True


# --- /plugins install and confirm fetch off the UI thread ----------------------------------------


class _Console:
    def __init__(self):
        self.lines = []

    def print(self, *a, **k):
        self.lines.append(" ".join(str(x) for x in a))

    def text(self):
        return "\n".join(self.lines)


def _session(**kw):
    return types.SimpleNamespace(thread_id="t1", pending_coro=None, pending_plugin_install=None,
                                 pending_plugin_command=None, pending_plugin_retrust=None,
                                 interactive=True, plugin_gate=None, **kw)


def test_plugins_install_stages_in_a_worker_thread(plugin_env, monkeypatch):
    from ziro.plugins import installer
    from ziro_cli.commands import builtins as b

    seen: list[int] = []

    def fake_stage(arg, **kw):
        seen.append(threading.get_ident())
        return installer.InstallResult("error", "", None, "boom", None)

    monkeypatch.setattr(installer, "stage_from_arg", fake_stage)
    s, c = _session(), _Console()
    b._plugins(s, "install somewhere", c)
    assert seen == [] and s.pending_coro is not None          # nothing ran on the calling thread
    asyncio.run(s.pending_coro)
    assert seen and seen[0] != threading.get_ident()
    assert "install failed" in c.text()


def test_the_approved_command_stage_of_confirm_runs_in_a_worker_thread(plugin_env, monkeypatch):
    from ziro.plugins import installer
    from ziro_cli.commands import builtins as b

    seen: list[int] = []

    def fake_stage(arg, **kw):
        seen.append(threading.get_ident())
        return installer.InstallResult("error", "", None, "boom", None)

    monkeypatch.setattr(installer, "stage_from_arg", fake_stage)
    s, c = _session(), _Console()
    s.pending_plugin_command = ("somewhere", None, "run it")
    b._plugins(s, "confirm", c)
    assert seen == [] and s.pending_coro is not None
    asyncio.run(s.pending_coro)
    assert seen and seen[0] != threading.get_ident()


def test_a_staging_error_in_the_worker_is_a_message(plugin_env, monkeypatch):
    from ziro.plugins import installer
    from ziro_cli.commands import builtins as b

    def boom(arg, **kw):
        raise RuntimeError("network down")

    monkeypatch.setattr(installer, "stage_from_arg", boom)
    s, c = _session(), _Console()
    b._plugins(s, "install somewhere", c)
    asyncio.run(s.pending_coro)
    assert "network down" in c.text()


# --- the in-session accept names each marketplace and its source ---------------------------------


def _extra_settings(plugin_env):
    path = plugin_env / "userhome" / ".claude" / "settings.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"extraKnownMarketplaces": {
        "team": {"source": {"source": "github", "repo": "corp/team-plugins"}}}}), encoding="utf-8")


def test_the_session_accept_shows_each_marketplace_and_source_before_it_records(plugin_env):
    from ziro.plugins import marketplace
    from ziro_cli.commands import builtins as b

    _extra_settings(plugin_env)
    c = _Console()
    b._plugins(_session(), "marketplace accept", c)
    lines = c.lines
    shown = next(i for i, line in enumerate(lines) if "team (github corp/team-plugins)" in line)
    added = next(i for i, line in enumerate(lines) if "added marketplace team" in line)
    assert shown < added
    assert "team" in marketplace.list_marketplaces()


def test_the_session_accept_stays_refused_when_unattended(plugin_env):
    from ziro.plugins import marketplace
    from ziro_cli.commands import builtins as b

    _extra_settings(plugin_env)
    c = _Console()
    session = types.SimpleNamespace(thread_id="t1", pending_coro=None, interactive=False)
    b._plugins(session, "marketplace accept", c)
    assert "unattended" in c.text() and "team (" not in c.text()
    assert marketplace.list_marketplaces() == {}


# --- the stop latch of the auto-update thread is cleared by the next session ---------------------


def test_a_session_after_a_stopped_one_auto_updates_again(plugin_env, monkeypatch):
    from ziro.plugins import autoupdate

    autoupdate._reset_for_tests()
    runs: list[int] = []
    monkeypatch.setattr(autoupdate, "_worker", lambda: runs.append(1))
    try:
        autoupdate.schedule_auto_update(interactive=True)
        autoupdate._THREAD.join(timeout=5)
        autoupdate.stop_auto_update()
        autoupdate.schedule_auto_update(interactive=True)
        autoupdate._THREAD.join(timeout=5)
        assert len(runs) == 2
        autoupdate.schedule_auto_update(interactive=True)          # the same session: still once
        assert len(runs) == 2
    finally:
        autoupdate._reset_for_tests()


# --- the trust API never raises on a corrupt store -----------------------------------------------


def test_a_corrupt_trust_section_never_raises(plugin_env):
    from ziro.core import trust

    store = plugin_env / "ziro" / "trusted.json"
    store.parent.mkdir(parents=True, exist_ok=True)
    store.write_text(json.dumps({"trusted": [], "plugins": [], "personas": "x"}), encoding="utf-8")
    d = plugin_tree(plugin_env / "src", "p")
    assert trust.is_plugin_trusted("a/p", d) is False
    assert trust.is_plugin_recorded("a/p") is False
    assert trust.is_plugin_persona_consented("a/p", d) is False
    trust.record_plugin_trust("a/p", d)                            # a writer repairs the section
    assert trust.is_plugin_trusted("a/p", d) is True


# --- retrust refreshes the ledger flag -----------------------------------------------------------


def test_retrust_updates_the_ledger_trusted_flag(plugin_env):
    from ziro.plugins import installer

    d = plugin_tree(plugin_env / "src", "risky", dangerous=True)
    assert installer.install(str(d), consent=_consent("safe_only")).status == "safe_only"
    assert installer.list_installed()["local/risky"]["trusted"] is False

    assert installer.retrust("local/risky", consent=_consent("install")).status == "installed"
    entry = installer.list_installed()["local/risky"]
    assert entry["trusted"] is True and entry["pending_trust"] is False

    assert installer.retrust("local/risky", consent=_consent("safe_only")).status == "safe_only"
    assert installer.list_installed()["local/risky"]["trusted"] is False


# --- remove keeps the ledger entry of a tree it could not delete ---------------------------------


def test_remove_keeps_the_entry_of_a_tree_that_survives(acme, monkeypatch):
    from ziro.plugins import installer

    installer.install_from_arg("acme:tools", consent=_consent("install"))
    path = Path(installer.list_installed()["acme/tools"]["path"])
    with monkeypatch.context() as m:
        m.setattr(installer, "_rmtree_install", lambda p, *, root: None)   # the delete fails
        assert installer.remove("acme/tools") is False
    assert path.is_dir() and "acme/tools" in installer.list_installed()

    assert installer.remove("acme/tools") is True
    assert not path.exists() and installer.list_installed() == {}


# --- a policy check that raises refuses the fetch ------------------------------------------------


def test_a_policy_check_that_raises_never_fetches(acme, monkeypatch):
    from ziro.plugins import marketplace

    def boom(name, spec=None):
        raise RuntimeError("settings reader broke")

    monkeypatch.setattr(marketplace, "check_marketplace", boom)
    marketplace._rmtree(marketplace._market_cache("acme"), root=marketplace._cache_root())
    assert marketplace._ensure_fetched_status("acme") == (None, False)
    assert not marketplace._market_cache("acme").exists()
