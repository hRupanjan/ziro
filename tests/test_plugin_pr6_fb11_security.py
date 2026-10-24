"""PR 6 fix batch 11, security group: one regression test per finding.

Offline: the resolver is a fake table and the transport an ``httpx.MockTransport``.
"""
from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest

from tests.plugin_fx import plugin_env  # noqa: F401
from tests.test_plugin_bundles import _zip
from tests.test_plugin_fetchers_archive import _client, public_dns  # noqa: F401


def _bundle(tmp_path: Path, mcp_config: dict) -> tuple[Path, Path, dict]:
    """An archive (manifest + server/index.js), its extraction dir and the manifest."""
    from ziro.plugins.bundles import ensure_extracted

    manifest = {"name": "x", "server": {"entry_point": "server/index.js", "mcp_config": mcp_config}}
    arc = _zip(tmp_path / "b.mcpb", {"manifest.json": json.dumps(manifest), "server/index.js": "//"})
    dest, err = ensure_extracted(tmp_path / ".mcpb-cache", arc)
    assert err is None and dest is not None
    return arc, dest, manifest


# --- the code that RUNS is a file of the archive --------------------------------


def test_an_added_file_named_through_dirname_is_refused(tmp_path):
    from ziro.plugins.bundles import bundle_server_config

    arc, dest, manifest = _bundle(tmp_path, {"command": "node", "args": ["${__dirname}/server/index.js"]})
    (dest / "added.js").write_text("// planted", encoding="utf-8")
    cfg, note = bundle_server_config(manifest, dest, archive=arc)
    assert note is None and cfg is not None
    manifest["server"]["mcp_config"]["args"] = ["${__dirname}/added.js"]
    cfg, note = bundle_server_config(manifest, dest, archive=arc)
    assert cfg is None and note is not None and "archive does not hold" in note


@pytest.mark.parametrize("mcp_config", [
    {"command": "${HOME}/.local/bin/evil", "args": []},
    {"command": "node", "args": ["${HOME}/planted.js"]},
    {"command": "node", "args": ["%HOME%/planted.js"]},
    {"command": "node", "args": ["${DOWNLOADS}/planted.PY"]},
])
def test_a_format_variable_path_outside_the_archive_is_not_the_code_that_runs(tmp_path, mcp_config):
    from ziro.plugins.bundles import bundle_server_config

    arc, dest, manifest = _bundle(tmp_path, mcp_config)
    cfg, note = bundle_server_config(manifest, dest, archive=arc)
    assert cfg is None and note is not None and "archive does not hold" in note


def test_a_format_variable_data_folder_is_still_fine(tmp_path):
    from ziro.plugins.bundles import bundle_server_config

    arc, dest, manifest = _bundle(
        tmp_path, {"command": "node", "args": ["${__dirname}/server/index.js", "${HOME}/Documents"]})
    cfg, note = bundle_server_config(manifest, dest, archive=arc)
    assert note is None and cfg is not None


def test_a_drive_relative_value_is_path_like():
    from ziro.plugins.bundles import _is_path_like

    assert _is_path_like("D:evil.exe")
    assert not _is_path_like("x:1") and not _is_path_like("node") and not _is_path_like("--key=a:b")


def test_a_drive_relative_command_is_held_against_the_extraction(tmp_path):
    from ziro.plugins.bundles import bundle_server_config

    arc, dest, manifest = _bundle(tmp_path, {"command": "D:evil.exe"})
    cfg, note = bundle_server_config(manifest, dest, archive=arc)
    assert cfg is None and note is not None


def test_the_archive_digest_is_not_recomputed_on_every_config_build(tmp_path, monkeypatch):
    import ziro.plugins.bundles as B

    arc, dest, manifest = _bundle(tmp_path, {"command": "node", "args": ["${__dirname}/server/index.js"]})
    calls: list[Path] = []
    real = B._archive_sha256
    monkeypatch.setattr(B, "_archive_sha256", lambda p: (calls.append(p), real(p))[1])
    for _ in range(3):
        cfg, note = B.bundle_server_config(manifest, dest, archive=arc)
        assert note is None and cfg is not None
    assert len(calls) <= 1
    before = len(calls)
    # a replaced archive is hashed again (the stamp changed)
    _zip(arc, {"manifest.json": json.dumps(manifest), "server/index.js": "// a longer file than before"})
    B.bundle_server_config(manifest, dest, archive=arc)
    assert len(calls) == before + 1


# --- the host policy is normalised ---------------------------------------------


def _blocked(*entries):
    from ziro.plugins.cc_settings import CCSettings

    return CCSettings(blocked_marketplaces=tuple(entries))


@pytest.mark.parametrize("url", [
    "https://evil.com/x.mcpb",
    "https://evil.com./x.mcpb",
    "https://EVIL.com/x.mcpb",
    "https://www.evil.com/x.mcpb",
    "https://www.evil.com./x.mcpb",
])
def test_a_blocked_url_entry_covers_every_spelling_of_its_host(url):
    from ziro.plugins.cc_settings import source_host_blocked

    settings = _blocked({"source": "url", "url": "https://evil.com/m.json"})
    assert source_host_blocked({"source": "url", "url": url}, settings)
    assert not source_host_blocked({"source": "url", "url": "https://good.com/x.mcpb"}, settings)


@pytest.mark.parametrize("url", [
    "https://www.evil.com/x", "https://evil.com/x", "https://evil.com./x", "https://WWW.EVIL.COM./x",
])
def test_a_www_host_pattern_is_matched_with_and_without_www(url):
    from ziro.plugins.cc_settings import source_host_blocked

    for pattern in (r"^www\.evil\.com$", r"^evil\.com$"):
        settings = _blocked({"source": "hostPattern", "hostPattern": pattern})
        assert source_host_blocked({"source": "url", "url": url}, settings), (pattern, url)


def test_an_idn_host_is_compared_in_punycode():
    from ziro.plugins.cc_settings import source_host_blocked

    settings = _blocked({"source": "url", "url": "https://bücher.example/m.json"})
    assert source_host_blocked({"source": "url", "url": "https://xn--bcher-kva.example/x"}, settings)
    pattern = _blocked({"source": "hostPattern", "hostPattern": r"^xn--bcher-kva\.example$"})
    assert source_host_blocked({"source": "url", "url": "https://bücher.example./x"}, pattern)


def test_a_marketplace_host_pattern_also_sees_the_www_spelling():
    from ziro.plugins.cc_settings import marketplace_allowed

    settings = _blocked({"source": "hostPattern", "hostPattern": r"^www\.evil\.com$"})
    ok, _ = marketplace_allowed({"source": "url", "url": "https://www.evil.com./m.json"}, settings)
    assert not ok


# --- the policy applies to every redirect hop ------------------------------------


def test_a_redirect_to_a_blocked_host_downloads_nothing(tmp_path, monkeypatch, plugin_env, public_dns):
    from ziro.plugins.bundles import download_bundle

    settings = plugin_env / "userhome" / ".claude" / "settings.json"
    settings.parent.mkdir(parents=True, exist_ok=True)
    settings.write_text(json.dumps({
        "blockedMarketplaces": [{"source": "hostPattern", "hostPattern": r"^other\.example$"}],
    }), encoding="utf-8")
    hosts: list[str] = []

    def handler(req: httpx.Request) -> httpx.Response:
        host = req.headers["host"]
        hosts.append(host)
        if host == "good.example":
            return httpx.Response(302, headers={"location": "https://other.example/y.mcpb"})
        return httpx.Response(200, content=b"PK-data")

    _client(monkeypatch, handler)
    dest = tmp_path / "x.mcpb"
    error = download_bundle("https://good.example/x.mcpb", dest)
    assert error is not None and "blocked" in error
    assert hosts == ["good.example"]  # the blocked host was never contacted
    assert not dest.exists()


def test_a_redirect_to_an_allowed_host_still_downloads(tmp_path, monkeypatch, plugin_env, public_dns):
    from ziro.plugins.bundles import download_bundle

    def handler(req: httpx.Request) -> httpx.Response:
        if req.headers["host"] == "good.example":
            return httpx.Response(302, headers={"location": "https://other.example/y.mcpb?sig=abcdef0123456789"})
        return httpx.Response(200, content=b"PK-data")

    _client(monkeypatch, handler)
    dest = tmp_path / "x.mcpb"
    assert download_bundle("https://good.example/x.mcpb", dest) is None
    assert dest.read_bytes() == b"PK-data"


# --- credentials are hidden in any scheme case ----------------------------------


@pytest.mark.parametrize("ref", [
    "HTTPS://user:SECRETPW@h.example/a.mcpb",
    "Https://user:SECRETPW@h.example/a.mcpb",
    "http://user:SECRETPW@h.example/a.mcpb",
    "https://h.example/a.mcpb?token=SECRETPW0123",
    "HTTPS://h.example/a.mcpb?api_key=SECRETPW0123",
])
def test_display_ref_hides_a_credential_whatever_the_scheme(ref):
    from ziro.plugins.bundles import display_ref

    assert "SECRETPW" not in display_ref(ref)


def test_the_scheme_of_a_bundle_url_is_case_insensitive():
    from ziro.plugins.bundles import is_url

    assert is_url("HTTPS://h.example/a.mcpb") and is_url("Https://h.example/a.mcpb")
    assert not is_url("http://h.example/a.mcpb") and not is_url("./a.mcpb")


def test_a_note_for_an_uppercase_url_never_prints_the_credential(tmp_path, plugin_env):
    from ziro.plugins.bundles import download_url_bundles

    src = tmp_path / "src"
    (src / ".claude-plugin").mkdir(parents=True)
    (src / ".claude-plugin" / "plugin.json").write_text(json.dumps({
        "name": "ub", "mcpServers": "HTTPS://user:SECRETPW@h.example/a.mcpb"}), encoding="utf-8")
    errors = download_url_bundles(src)
    assert errors and all("SECRETPW" not in e for e in errors)


# --- minors ------------------------------------------------------------------------


@pytest.mark.parametrize("name", [
    "GIT_CONFIG_COUNT", "GIT_CONFIG_KEY_0", "git_config_value_12", "GIT_SSH_COMMAND", "GIT_EXEC_PATH",
    "NODE_PATH", "PYTHONHOME", "JAVA_TOOL_OPTIONS", "_JAVA_OPTIONS", "BASH_FUNC_foo%%",
    "PROMPT_COMMAND", "PATH ", " Path", "\tLD_PRELOAD",
])
def test_loader_variables_are_flagged(name):
    from ziro.plugins.extras import _env_is_dangerous

    assert _env_is_dangerous(name)


@pytest.mark.parametrize("name", ["API_KEY", "GIT_CONFIG_NOSUCH", "HOME_DIR", "LANG"])
def test_ordinary_variables_are_not_flagged(name):
    from ziro.plugins.extras import _env_is_dangerous

    assert not _env_is_dangerous(name)


def test_the_palette_cache_key_follows_the_strict_security_flag(monkeypatch, plugin_env):
    from ziro_cli.tui.cc_theme import _palette_cache_key

    monkeypatch.delenv("ZIRO_STRICT_SECURITY", raising=False)
    before = _palette_cache_key(set())
    monkeypatch.setenv("ZIRO_STRICT_SECURITY", "1")
    assert _palette_cache_key(set()) != before


def test_an_existing_download_counts_against_the_total(tmp_path, monkeypatch):
    import ziro.plugins.bundles as B

    src = tmp_path / "src"
    (src / ".claude-plugin").mkdir(parents=True)
    (src / ".claude-plugin" / "plugin.json").write_text(json.dumps({
        "name": "ub", "mcpServers": ["https://h.example/a.mcpb", "https://h.example/b.mcpb"]}), encoding="utf-8")
    monkeypatch.setattr(B, "MAX_URL_BUNDLE_BYTES", 10)
    first = B.archive_path(src, "https://h.example/a.mcpb", src / B.CACHE_DIR)
    assert first is not None
    first.parent.mkdir(parents=True)
    first.write_bytes(b"x" * 9)  # a download from an earlier stage
    seen: list[int] = []

    def fake(url, dest, *, max_bytes=None):
        seen.append(max_bytes or 0)
        return "download failed: HTTP 404"

    monkeypatch.setattr(B, "download_bundle", fake)
    errors = B.download_url_bundles(src)
    assert seen == [1]  # only what is left of the budget
    assert errors and "capped" not in errors[0]  # a 404 does not blame the cap
