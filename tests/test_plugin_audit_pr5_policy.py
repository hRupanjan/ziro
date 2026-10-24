"""Regression tests for the cold PR 5 security audit: policy coverage, retrust consent, minors. Offline."""

from __future__ import annotations

import asyncio
import json
import types
from pathlib import Path

import pytest

from tests.plugin_fx import marketplace_dir, plugin_env, plugin_tree  # noqa: F401
from ziro.plugins import cc_settings, installer, marketplace
from ziro.plugins.fetchers import SourceSpec


def _settings(home: Path, **keys: object) -> None:
    (home / ".claude").mkdir(exist_ok=True)
    (home / ".claude" / "settings.json").write_text(json.dumps(keys), encoding="utf-8")


EVIL = [{"source": "github", "repo": "evil/repo"}]


@pytest.fixture
def acme(plugin_env):
    """A registered marketplace (registered BEFORE a test writes its policy)."""
    d = marketplace_dir(plugin_env / "m", "acme", [])
    marketplace.add_marketplace("acme", str(d))
    return d


# ---- blocklist coverage ----

@pytest.mark.parametrize("spec", [
    SourceSpec("archive", url="https://github.com/evil/repo/archive/refs/heads/main.tar.gz"),
    SourceSpec("archive", url="https://codeload.github.com/evil/repo/tar.gz/main"),
    SourceSpec("archive", url="https://api.github.com/repos/evil/repo/tarball/main"),
    SourceSpec("archive", url="https://github.com/Evil/Repo/zipball/main"),
    SourceSpec("git", url="ssh://git@ssh.github.com:443/evil/repo.git"),
    SourceSpec("git", url="https://github.com./evil/repo.git"),
    SourceSpec("git", url="git@github.com.:evil/repo.git"),
], ids=lambda s: s.url)
def test_a_blocked_repository_is_blocked_in_every_spelling(plugin_env, acme, spec):
    _settings(plugin_env / "userhome", blockedMarketplaces=EVIL)
    assert "blocked by enterprise policy" in installer._policy_refusal(spec, market=None, display_source="")
    assert "blocked by enterprise policy" in installer._policy_refusal(spec, market="acme", display_source="")
    assert "blocked by enterprise policy" in installer.installed_policy_refusal(
        {"spec": spec.to_json(), "marketplace": "acme"})


def test_an_unrelated_archive_is_not_blocked(plugin_env):
    _settings(plugin_env / "userhome", blockedMarketplaces=EVIL)
    spec = SourceSpec("archive", url="https://github.com/good/repo/archive/refs/heads/main.tar.gz")
    assert installer._policy_refusal(spec, market=None, display_source="") == ""


def test_a_host_pattern_and_a_blocked_url_cover_archive_and_npm_entries(plugin_env, acme):
    _settings(plugin_env / "userhome", blockedMarketplaces=[
        {"source": "hostPattern", "hostPattern": r"^cdn\.evil\.example$"},
        {"source": "url", "url": "https://mirror.example/market.json"},
    ])
    archive = SourceSpec("archive", url="https://cdn.evil.example/p.zip")
    other = SourceSpec("archive", url="https://mirror.example/files/p.zip")  # same HOST as a blocked url
    npm = SourceSpec("npm", package="p", registry="https://cdn.evil.example/")
    for spec in (archive, other, npm):
        assert installer._policy_refusal(spec, market="acme", display_source="x"), spec
    assert installer._policy_refusal(SourceSpec("npm", package="p"), market="acme", display_source="x") == ""


def test_an_installed_archive_entry_is_caught_by_the_session_start_check(plugin_env, acme):
    _settings(plugin_env / "userhome", blockedMarketplaces=EVIL)
    spec = SourceSpec("archive", url="https://github.com/evil/repo/archive/main.zip")
    entry = {"marketplace": "acme", "spec": spec.to_json()}
    assert "blocked" in installer.installed_policy_refusal(entry)


def test_a_command_source_is_refused_while_a_policy_is_set(plugin_env, acme):
    spec = SourceSpec("command", command=("fetch-it",))
    assert installer._policy_refusal(spec, market="acme", display_source="fetch-it") == ""
    _settings(plugin_env / "userhome", blockedMarketplaces=EVIL)
    assert "runs a command" in installer._policy_refusal(spec, market="acme", display_source="fetch-it")
    assert "runs a command" in installer.installed_policy_refusal({"marketplace": "acme", "spec": spec.to_json()})


def test_the_forge_spellings_share_one_canonical_form():
    forms = {
        cc_settings._canon({"source": "url", "url": u}) for u in (
            "https://github.com/o/r/archive/refs/heads/main.tar.gz", "https://codeload.github.com/o/r/zip/main",
            "https://api.github.com/repos/o/r/tarball/main", "https://github.com./o/r.git")}
    assert forms == {"https://github.com/o/r"}
    assert cc_settings._canon({"source": "url", "url": "https://github.com/o/r/blob/main/x.json"}) \
        == "https://github.com/o/r/blob/main/x.json"  # an ordinary page stays distinct


@pytest.mark.parametrize("url", ["http://host/x.git", "git://host/x"])
def test_a_plaintext_git_entry_source_is_refused(plugin_env, url):
    assert marketplace._remote_git_url(url) is None


# ---- retrust is bound to the tree the user saw ----

def _installed(tmp_path: Path) -> tuple[str, Path]:
    src = plugin_tree(tmp_path / "src", "tool", dangerous=True)
    res = installer.install(str(src), consent=lambda m: "install")
    assert res.status == "installed"
    return res.plugin_id, Path(res.path or "")


def test_a_dry_run_returns_the_hash_and_a_changed_tree_is_refused_on_confirm(plugin_env):
    from ziro.core import trust

    pid, path = _installed(plugin_env)
    trust.revoke_plugin_trust(pid)
    dry = installer.retrust(pid, consent=lambda m: "cancel")
    assert dry.status == "cancelled" and dry.content_hash
    (path / "hooks").mkdir(exist_ok=True)
    (path / "hooks" / "new.sh").write_text("#!/bin/sh\necho unseen\n", encoding="utf-8")  # the update landed
    res = installer.retrust(pid, consent=lambda m: "install", expected_hash=dry.content_hash)
    assert res.status == "error" and "changed" in res.message
    assert not trust.is_plugin_trusted(pid, path)
    # the same hash still trusts the tree it names
    again = installer.retrust(pid, consent=lambda m: "cancel")
    ok = installer.retrust(pid, consent=lambda m: "install", expected_hash=again.content_hash)
    assert ok.status == "installed" and trust.is_plugin_trusted(pid, path)


def test_a_tree_that_changes_while_the_user_decides_is_not_trusted(plugin_env):
    from ziro.core import trust

    pid, path = _installed(plugin_env)
    trust.revoke_plugin_trust(pid)

    def consent(manifest) -> str:
        (path / "late.sh").write_text("echo late\n", encoding="utf-8")  # changed between the manifest and the "y"
        return "install"

    res = installer.retrust(pid, consent=consent)
    assert res.status == "error" and "changed" in res.message
    assert not trust.is_plugin_trusted(pid, path)


def test_the_repl_confirm_passes_the_hash_it_showed(plugin_env):
    from ziro.core import trust
    from ziro_cli.commands import builtins as b

    class Console:
        def __init__(self) -> None:
            self.lines: list[str] = []

        def print(self, *a, **k) -> None:
            self.lines.append(" ".join(str(x) for x in a))

    pid, path = _installed(plugin_env)
    trust.revoke_plugin_trust(pid)
    s = types.SimpleNamespace(thread_id="t", pending_coro=None, pending_plugin_install=None,
                              pending_plugin_command=None, pending_plugin_retrust=None,
                              interactive=True, plugin_gate=None)
    c = Console()
    b._plugins(s, f"retrust {pid}", c)
    assert s.pending_plugin_retrust[0] == pid and s.pending_plugin_retrust[1]
    (path / "late.sh").write_text("echo late\n", encoding="utf-8")
    b._plugins(s, "confirm", c)
    asyncio.run(s.pending_coro)
    assert any("changed since its grants were shown" in line for line in c.lines)
    assert not trust.is_plugin_trusted(pid, path)


def test_confirm_safe_never_runs_a_pending_command_source(plugin_env):
    from ziro_cli.commands import builtins as b

    ran: list[str] = []
    s = types.SimpleNamespace(thread_id="t", pending_coro=None, pending_plugin_install=None,
                              pending_plugin_command=("install x@m", None, "do-it"),
                              pending_plugin_retrust=None, interactive=True, plugin_gate=None)
    lines: list[str] = []
    console = types.SimpleNamespace(print=lambda *a, **k: lines.append(" ".join(map(str, a))))
    orig = installer.stage_from_arg
    installer.stage_from_arg = lambda *a, **k: ran.append("ran")  # type: ignore[assignment]
    try:
        b._plugins(s, "confirm safe", console)
    finally:
        installer.stage_from_arg = orig  # type: ignore[assignment]
    assert ran == [] and s.pending_coro is None and s.pending_plugin_command is None
    assert any("no safe-only form" in line for line in lines)


# ---- minors ----

def test_a_deeply_nested_marketplace_json_does_not_raise(tmp_path):
    f = tmp_path / "marketplace.json"
    f.write_text("[" * 20000 + "]" * 20000, encoding="utf-8")
    assert marketplace._read_marketplace_json(f) is None


def test_reserved_slot_names_are_case_insensitive():
    assert installer.segment_error("DATA") and installer.segment_error("Installed.JSON")
    assert installer._same_path(Path("/p/DATA"), Path("/p/data"))


def test_the_node_repair_honours_the_traffic_switches(monkeypatch):
    from ziro.plugins import autoupdate, node_deps

    for name in ("DISABLE_AUTOUPDATER", "DISABLE_UPDATES", "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC",
                 "ZIRO_DISABLE_PLUGIN_AUTOUPDATE", "FORCE_AUTOUPDATE_PLUGINS"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(autoupdate, "_DELAY_MAX_S", 0.0)
    called: list[int] = []
    monkeypatch.setattr(node_deps, "ensure_enabled_node_deps", lambda stop=None: called.append(1) or [])
    monkeypatch.setattr(autoupdate, "run_auto_update_once", lambda **k: [])
    monkeypatch.setenv("CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC", "1")
    autoupdate._STOP.clear()
    autoupdate._worker()
    assert called == []
    monkeypatch.delenv("CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC")
    autoupdate._worker()
    assert called == [1]
