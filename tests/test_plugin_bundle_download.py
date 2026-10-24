"""PR 6 Task 11: the URL bundles are downloaded at stage time, and the trust
hash covers the download.

Fully offline: the downloader is either replaced by a stub or served over the
``httpx.MockTransport`` PR 5's own tests use, with a fake resolver table. No
socket is opened, no name is resolved and no request leaves the process.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import httpx
import pytest

from tests.plugin_fx import plugin_env  # noqa: F401
from tests.test_plugin_bundles import MANIFEST, _zip
from tests.test_plugin_fetchers_archive import public_dns  # noqa: F401


def _bundle_bytes(tmp_path: Path, manifest: dict | None = None) -> bytes:
    """The bytes of a bundle archive (a zip with a manifest and a server)."""
    payload = {**MANIFEST, "user_config": {}} if manifest is None else manifest
    return _zip(
        tmp_path / "w.mcpb",
        {"manifest.json": json.dumps(payload), "server/index.js": "//"},
    ).read_bytes()


def _url_plugin(tmp_path: Path, url: str = "https://h.example/w.mcpb") -> Path:
    """A plugin tree that declares a url bundle."""
    src = tmp_path / "src"
    (src / ".claude-plugin").mkdir(parents=True)
    (src / ".claude-plugin" / "plugin.json").write_text(
        json.dumps({"name": "ub", "mcpServers": url}), encoding="utf-8")
    return src


def _stub_download(monkeypatch, payload: bytes) -> list[str]:
    """Replace the guarded downloader with a stub; the urls it saw are returned."""
    seen: list[str] = []

    def fake(url, **kw):
        seen.append(url)
        return payload

    from ziro.plugins import fetchers

    monkeypatch.setattr(fetchers, "download", fake)
    return seen


# --- the plan's tests ---------------------------------------------------------


def test_download_uses_pr5_downloader_with_archive_caps(tmp_path, monkeypatch):
    from ziro.plugins import fetchers
    from ziro.plugins.bundles import download_bundle
    seen: dict[str, object] = {}
    monkeypatch.setattr(fetchers, "download", lambda url, **kw: (seen.update(url=url, **kw), b"PK-data")[1])
    assert download_bundle("https://a.example/x.mcpb", tmp_path / "d" / "x.mcpb") is None
    assert (tmp_path / "d" / "x.mcpb").read_bytes() == b"PK-data"
    assert (seen["url"], seen["max_bytes"], seen["timeout"]) == (
        "https://a.example/x.mcpb", fetchers.ARCHIVE_MAX_BYTES, fetchers.ARCHIVE_TIMEOUT_S)


def test_download_error_leaves_no_file(tmp_path, monkeypatch):
    from ziro.plugins import fetchers
    from ziro.plugins.bundles import download_bundle

    def refuse(url, **kw):
        raise fetchers.FetchError("only https downloads are allowed")

    monkeypatch.setattr(fetchers, "download", refuse)
    assert download_bundle("https://a.example/x.mcpb", tmp_path / "x.mcpb") == "only https downloads are allowed"
    assert not (tmp_path / "x.mcpb").exists() and not (tmp_path / "x.mcpb.part").exists()


def test_stage_downloads_before_import_and_consent_shows_it(tmp_path, monkeypatch):
    import ziro.plugins.bundles as B
    from ziro.plugins import installer
    src = _url_plugin(tmp_path)
    payload = _bundle_bytes(tmp_path)
    monkeypatch.setattr(B, "download_bundle", lambda url, dest, **kw: (dest.parent.mkdir(parents=True, exist_ok=True), dest.write_bytes(payload), None)[2])
    staged = installer.stage(str(src), plugins_dir=tmp_path / "plugins")
    assert not isinstance(staged, installer.InstallResult)
    assert any(g.kind == "process_spawn" for g in staged.manifest.dangerous_grants)
    assert list((Path(staged.staging) / ".mcpb-cache" / "downloads").glob("*.mcpb"))


def test_trust_hash_covers_downloads_not_extraction(tmp_path):
    from ziro.core.trust import plugin_content_hash
    d = tmp_path / "p"
    (d / ".mcpb-cache" / "downloads").mkdir(parents=True)
    (d / ".mcpb-cache" / "w-abc").mkdir()
    (d / ".mcpb-cache" / "downloads" / "k.mcpb").write_bytes(b"one")
    (d / ".mcpb-cache" / "w-abc" / "server.js").write_text("a", encoding="utf-8")
    h1 = plugin_content_hash(d)
    (d / ".mcpb-cache" / "w-abc" / "server.js").write_text("b", encoding="utf-8")
    assert plugin_content_hash(d) == h1
    (d / ".mcpb-cache" / "downloads" / "k.mcpb").write_bytes(b"two")
    assert plugin_content_hash(d) != h1


# --- the guarded download -----------------------------------------------------


def test_the_download_goes_through_the_guarded_downloader(tmp_path, monkeypatch, public_dns):
    """The SSRF guard of PR 5 applies: a host that resolves to a private address
    is refused, and nothing is written."""
    from ziro.plugins import fetchers
    from ziro.plugins.bundles import download_bundle

    monkeypatch.setattr(fetchers, "_HTTP_TRANSPORT", httpx.MockTransport(
        lambda req: httpx.Response(200, content=b"PK-data")))
    dest = tmp_path / "x.mcpb"
    error = download_bundle("https://loop.example/x.mcpb", dest)
    assert error is not None and "address" in error
    assert not dest.exists() and not dest.with_name(dest.name + ".part").exists()


def test_a_https_only_url_is_needed(tmp_path, monkeypatch):
    from ziro.plugins import fetchers
    from ziro.plugins.bundles import download_bundle

    seen = _stub_download(monkeypatch, b"PK")
    error = download_bundle("http://a.example/x.mcpb", tmp_path / "x.mcpb")
    assert error is not None and "https" in error
    assert seen == []
    assert not (tmp_path / "x.mcpb").exists()


def test_a_url_with_a_credential_is_refused_and_never_printed(tmp_path, monkeypatch):
    """A credential in the url is refused before anything is fetched, and the
    url is redacted wherever it is shown."""
    from ziro.plugins import fetchers
    from ziro.plugins.bundles import display_ref, download_bundle

    seen = _stub_download(monkeypatch, b"PK")
    error = download_bundle("https://user:secret@a.example/x.mcpb", tmp_path / "x.mcpb")
    assert error is not None and "credential" in error
    assert seen == []
    assert not (tmp_path / "x.mcpb").exists()
    shown = display_ref("https://user:secret@a.example/x.mcpb")
    assert "secret" not in shown and "user" not in shown


def test_a_blocked_host_is_refused(tmp_path, monkeypatch, plugin_env):
    """The marketplace policy (the blocklist) applies to the host of the url."""
    from ziro.plugins import fetchers
    from ziro.plugins.bundles import download_bundle

    settings = plugin_env / "userhome" / ".claude" / "settings.json"
    settings.parent.mkdir(parents=True, exist_ok=True)
    settings.write_text(json.dumps({
        "blockedMarketplaces": [{"source": "hostPattern", "hostPattern": "blocked\\.example"}],
    }), encoding="utf-8")
    seen = _stub_download(monkeypatch, b"PK")
    dest = tmp_path / "x.mcpb"
    error = download_bundle("https://blocked.example/x.mcpb", dest)
    assert error is not None and "blocked" in error
    assert seen == []
    assert not dest.exists()


def test_a_partial_download_leaves_nothing_behind(tmp_path, monkeypatch):
    """The bytes are written to a temporary file that is renamed into place: a
    download that cannot land leaves no half archive behind."""
    from ziro.plugins import fetchers
    from ziro.plugins.bundles import download_bundle

    _stub_download(monkeypatch, b"PK-data")
    dest = tmp_path / "x.mcpb"
    dest.mkdir()  # the rename cannot land on a directory
    error = download_bundle("https://a.example/x.mcpb", dest)
    assert error is not None
    assert not (tmp_path / "x.mcpb.part").exists()


# --- the refs of a tree --------------------------------------------------------


def test_url_bundle_refs_only_keeps_the_bundle_urls(tmp_path):
    from ziro.plugins.bundles import url_bundle_refs

    src = tmp_path / "src"
    (src / ".claude-plugin").mkdir(parents=True)
    (src / ".claude-plugin" / "plugin.json").write_text(json.dumps({
        "name": "ub",
        "mcpServers": [
            "https://h.example/a.mcpb",
            "https://h.example/b.dxt",
            "https://h.example/c.zip",  # not a bundle
            "http://h.example/d.mcpb",  # not https
            "./local.mcpb",  # a local archive
            42,
        ],
    }), encoding="utf-8")
    assert url_bundle_refs(src) == ["https://h.example/a.mcpb", "https://h.example/b.dxt"]


def test_url_bundle_refs_of_a_broken_manifest_is_empty(tmp_path):
    from ziro.plugins.bundles import url_bundle_refs

    assert url_bundle_refs(tmp_path / "nothing") == []
    src = tmp_path / "src"
    (src / ".claude-plugin").mkdir(parents=True)
    (src / ".claude-plugin" / "plugin.json").write_text("{not json", encoding="utf-8")
    assert url_bundle_refs(src) == []


def test_url_bundle_refs_reads_the_marketplace_entry_too(tmp_path):
    """Either file can declare the servers of a plugin: the marketplace entry
    the installer wrote into the tree counts as well."""
    from ziro.plugins.bundles import url_bundle_refs

    src = tmp_path / "src"
    (src / ".claude-plugin").mkdir(parents=True)
    (src / ".claude-plugin" / "plugin.json").write_text(
        json.dumps({"name": "ub"}), encoding="utf-8")
    (src / ".ziro-entry.json").write_text(
        json.dumps({"name": "ub", "mcpServers": "https://h.example/e.mcpb"}), encoding="utf-8")
    assert url_bundle_refs(src) == ["https://h.example/e.mcpb"]


def test_an_existing_download_is_never_refetched(tmp_path, monkeypatch):
    import ziro.plugins.bundles as B
    from ziro.plugins.bundles import download_url_bundles, url_bundle_refs

    src = _url_plugin(tmp_path)
    dest = B.archive_path(src, url_bundle_refs(src)[0], src / B.CACHE_DIR)
    assert dest is not None
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(b"already there")

    def refuse(url, dest, **kw):  # pragma: no cover - the download must not happen
        raise AssertionError("the archive must not be downloaded again")

    monkeypatch.setattr(B, "download_bundle", refuse)
    assert download_url_bundles(src) == []
    assert dest.read_bytes() == b"already there"


def test_a_failed_download_is_reported_and_leaves_nothing(tmp_path, monkeypatch):
    import ziro.plugins.bundles as B
    from ziro.plugins.bundles import download_url_bundles

    src = _url_plugin(tmp_path, "https://h.example/w.mcpb")

    def fail(url, dest, **kw):
        return "the host could not be reached"

    monkeypatch.setattr(B, "download_bundle", fail)
    errors = download_url_bundles(src)
    assert errors and "the host could not be reached" in errors[0]
    assert not (src / B.CACHE_DIR / "downloads").exists()


def test_the_number_of_downloads_is_bounded(tmp_path, monkeypatch):
    """The downloads happen before the user consents, so a plugin cannot name
    an unbounded number of urls."""
    import ziro.plugins.bundles as B
    from ziro.plugins.bundles import download_url_bundles

    src = tmp_path / "src"
    (src / ".claude-plugin").mkdir(parents=True)
    (src / ".claude-plugin" / "plugin.json").write_text(json.dumps({
        "name": "ub",
        "mcpServers": [f"https://h.example/{i}.mcpb" for i in range(B.MAX_URL_BUNDLES + 3)],
    }), encoding="utf-8")
    seen: list[str] = []

    def fake(url, dest, **kw):
        seen.append(url)
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(b"PK")
        return None

    monkeypatch.setattr(B, "download_bundle", fake)
    errors = download_url_bundles(src)
    assert len(seen) == B.MAX_URL_BUNDLES
    assert errors and "only the first" in errors[0]


# --- the stage path -----------------------------------------------------------


def test_the_download_lands_in_the_hashed_cache_of_the_tree(tmp_path, monkeypatch):
    """The archive lands under the download folder of the bundle cache, which
    the trust hash covers."""
    import ziro.plugins.bundles as B
    from ziro.core.trust import plugin_content_hash
    from ziro.plugins import installer

    src = _url_plugin(tmp_path)
    payload = _bundle_bytes(tmp_path)
    seen = _stub_download(monkeypatch, payload)
    staged = installer.stage(str(src), plugins_dir=tmp_path / "plugins")
    assert not isinstance(staged, installer.InstallResult)
    assert seen == ["https://h.example/w.mcpb"]
    downloads = list((Path(staged.staging) / B.CACHE_DIR / "downloads").glob("*.mcpb"))
    assert len(downloads) == 1
    assert downloads[0].read_bytes() == payload
    # the archive is plugin content: the content hash covers it
    assert plugin_content_hash(Path(staged.staging)) == staged.content_hash
    other = Path(staged.staging) / B.CACHE_DIR / "downloads" / downloads[0].name
    other.write_bytes(payload + b"!")
    assert plugin_content_hash(Path(staged.staging)) != staged.content_hash


def test_the_consent_shows_the_digest_of_the_archive(tmp_path, monkeypatch):
    """The consent is built from the bytes that are on disk: the digest of the
    archive is shown, so the user sees WHICH archive the server runs from."""
    from ziro.plugins import installer

    src = _url_plugin(tmp_path)
    payload = _bundle_bytes(tmp_path)
    _stub_download(monkeypatch, payload)
    staged = installer.stage(str(src), plugins_dir=tmp_path / "plugins")
    assert not isinstance(staged, installer.InstallResult)
    grants = [g for g in staged.manifest.dangerous_grants if g.kind == "process_spawn"]
    assert grants
    detail = grants[0].details[0]
    assert hashlib.sha256(payload).hexdigest() in detail
    assert "bundled MCP server" in detail


def test_the_installed_tree_still_serves_the_bundle(tmp_path, monkeypatch):
    """The staging tree moves when the install is committed, so the cache of a
    bundle is stored relative to the tree: the runtime finds the archive."""
    from ziro.plugins import installer
    from ziro.plugins.adapters.import_claude_code import import_claude_code
    from ziro.plugins.extras import bundle_runtime_config
    from ziro.plugins.models import PluginSource

    src = _url_plugin(tmp_path)
    payload = _bundle_bytes(tmp_path)
    _stub_download(monkeypatch, payload)
    staged = installer.stage(str(src), plugins_dir=tmp_path / "plugins")
    assert not isinstance(staged, installer.InstallResult)
    res = installer.commit(staged, "install")
    assert res.status == "installed"
    dest = Path(res.path)
    assert (dest / ".mcpb-cache" / "downloads").is_dir()
    plugin = import_claude_code(dest, source=PluginSource(kind="marketplace", locator=str(dest)))
    [comp] = [c for c in plugin.components if c.kind == "mcp_server"]
    cfg, note = bundle_runtime_config(plugin, comp)
    assert note is None and cfg["command"] == "node"


def test_a_changed_archive_needs_a_new_consent(tmp_path, monkeypatch):
    """An update that fetches other bytes changes the content hash, so the old
    consent does not cover the new archive: the plugin waits for a consent."""
    from ziro.core import trust
    from ziro.plugins import installer

    src = _url_plugin(tmp_path)
    payload = _bundle_bytes(tmp_path)
    _stub_download(monkeypatch, payload)
    staged = installer.stage(str(src), plugins_dir=tmp_path / "plugins")
    assert not isinstance(staged, installer.InstallResult)
    first = staged.content_hash
    assert staged.manifest.has_dangerous  # the bundle spawns a process
    # the same tree with other bytes is a different plugin content
    download = next((Path(staged.staging) / ".mcpb-cache" / "downloads").glob("*.mcpb"))
    download.write_bytes(payload + b"changed")
    assert trust.plugin_content_hash(Path(staged.staging)) != first


def test_a_reconsent_keeps_the_downloaded_archive(tmp_path, monkeypatch):
    """The re-consent strips the cache of the tree (D93), but the download is
    plugin CONTENT: the archive the consent covers must survive it."""
    from ziro.plugins import installer

    src = _url_plugin(tmp_path)
    payload = _bundle_bytes(tmp_path)
    _stub_download(monkeypatch, payload)
    staged = installer.stage(str(src), plugins_dir=tmp_path / "plugins")
    assert not isinstance(staged, installer.InstallResult)
    res = installer.commit(staged, "install")
    assert res.status == "installed"
    dest = Path(res.path)
    assert list((dest / ".mcpb-cache" / "downloads").glob("*.mcpb"))

    # the update waits for a new consent, the user consents again
    installer._update_ledger(
        lambda data: installer._set_flag(data, staged.plugin_id, "pending_trust", True))
    out = installer.retrust(staged.plugin_id, consent=lambda manifest: "install")
    assert out.status == "installed"
    downloads = list((dest / ".mcpb-cache" / "downloads").glob("*.mcpb"))
    assert len(downloads) == 1
    assert downloads[0].read_bytes() == payload
    # the extracted tree is cache: it is removed and built again on demand
    assert not [p for p in (dest / ".mcpb-cache").iterdir() if p.is_dir() and p.name != "downloads"]


# --- fix batch 9: the review of PR 6 Task 11 and fix batch 8 -----------------


def test_a_blocked_url_covers_the_host_of_the_bundle(tmp_path, monkeypatch, plugin_env):
    """The blocklist covers the HOST of a bundle url.

    A blocked url entry names ONE url, but the assets of a plugin are served
    from the same host by other paths, so the block covers the host too.
    """
    from ziro.plugins import fetchers
    from ziro.plugins.bundles import download_bundle

    settings = plugin_env / "userhome" / ".claude" / "settings.json"
    settings.parent.mkdir(parents=True, exist_ok=True)
    settings.write_text(json.dumps({
        "blockedMarketplaces": [{"source": "url", "url": "https://exact.example/marketplace"}],
    }), encoding="utf-8")
    seen = _stub_download(monkeypatch, b"PK")
    dest = tmp_path / "x.mcpb"
    error = download_bundle("https://exact.example/other.mcpb", dest)
    assert error is not None and "blocked" in error
    assert seen == []
    assert not dest.exists()
    # another host is not blocked
    other = tmp_path / "y.mcpb"
    assert download_bundle("https://other.example/y.mcpb", other) is None
    assert seen == ["https://other.example/y.mcpb"]


def test_an_installed_bundle_of_a_blocked_host_is_not_served(tmp_path, monkeypatch, plugin_env):
    """A host the policy blocks stops an INSTALLED bundle too.

    The policy can change after the install, so the runtime re-checks it: a
    bundle that was downloaded from a host the policy now blocks is not
    served any more.
    """
    from ziro.plugins import installer
    from ziro.plugins.adapters.import_claude_code import import_claude_code
    from ziro.plugins.extras import bundle_runtime_config
    from ziro.plugins.models import PluginSource

    src = _url_plugin(tmp_path)
    payload = _bundle_bytes(tmp_path)
    _stub_download(monkeypatch, payload)
    staged = installer.stage(str(src), plugins_dir=tmp_path / "plugins")
    assert not isinstance(staged, installer.InstallResult)
    res = installer.commit(staged, "install")
    assert res.status == "installed"
    dest = Path(res.path)
    plugin = import_claude_code(dest, source=PluginSource(kind="marketplace", locator=str(dest)))
    [comp] = [c for c in plugin.components if c.kind == "mcp_server"]
    cfg, note = bundle_runtime_config(plugin, comp)
    assert note is None and cfg["command"] == "node"

    # the policy now blocks the host of the bundle
    settings = plugin_env / "userhome" / ".claude" / "settings.json"
    settings.parent.mkdir(parents=True, exist_ok=True)
    settings.write_text(json.dumps({
        "blockedMarketplaces": [{"source": "url", "url": "https://h.example/marketplace"}],
    }), encoding="utf-8")
    cfg, note = bundle_runtime_config(plugin, comp)
    assert cfg == {} and note is not None and "blocked" in note


def test_the_total_download_volume_is_capped(tmp_path, monkeypatch):
    """The downloads happen before the user consents, so the TOTAL volume is
    bounded: a plugin cannot move gigabytes before anybody is asked."""
    import ziro.plugins.bundles as B
    from ziro.plugins.bundles import download_url_bundles

    src = tmp_path / "src"
    (src / ".claude-plugin").mkdir(parents=True)
    (src / ".claude-plugin" / "plugin.json").write_text(json.dumps({
        "name": "ub",
        "mcpServers": ["https://h.example/a.mcpb", "https://h.example/b.mcpb"],
    }), encoding="utf-8")
    monkeypatch.setattr(B, "MAX_URL_BUNDLE_BYTES", 10)
    seen: list[str] = []

    def fake(url, dest, **kw):
        seen.append(url)
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(b"x" * 8)
        return None

    monkeypatch.setattr(B, "download_bundle", fake)
    errors = download_url_bundles(src)
    # the second download is bounded by what is left of the budget
    assert seen == ["https://h.example/a.mcpb", "https://h.example/b.mcpb"]
    assert errors and "capped" in errors[0]
    # the bundle that did not fit is not left behind
    assert not list((src / B.CACHE_DIR / "downloads").glob("b.mcpb"))


def test_a_swapped_archive_after_the_stage_is_refused(tmp_path, monkeypatch):
    """The stage/commit window holds for a url bundle.

    The download is part of the content hash, so an archive that is swapped
    after the stage makes the commit refuse the tree: nothing is installed.
    """
    from ziro.plugins import installer

    src = _url_plugin(tmp_path)
    payload = _bundle_bytes(tmp_path)
    _stub_download(monkeypatch, payload)
    staged = installer.stage(str(src), plugins_dir=tmp_path / "plugins")
    assert not isinstance(staged, installer.InstallResult)
    download = next((Path(staged.staging) / ".mcpb-cache" / "downloads").glob("*.mcpb"))
    download.write_bytes(payload + b"swapped")
    res = installer.commit(staged, "install")
    assert res.status == "error"
    assert "does not match the staged one" in res.message
    assert not Path(staged.dest).exists()
