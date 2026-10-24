"""F35: marketplace client — registry, parse CC marketplace.json, search, resolve.

Offline: marketplaces are local dirs (no network). State confined to ZIRO_HOME.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest


def _make_marketplace(root: Path, name: str, plugins: list[dict]) -> Path:
    """A CC marketplace dir with .claude-plugin/marketplace.json + local plugin trees."""
    d = root / name
    (d / ".claude-plugin").mkdir(parents=True)
    (d / ".claude-plugin" / "marketplace.json").write_text(
        json.dumps({"name": name, "plugins": plugins}), encoding="utf-8")
    return d


def _add_local_plugin(market_dir: Path, rel: str, name: str) -> None:
    p = market_dir / rel
    (p / ".claude-plugin").mkdir(parents=True)
    (p / ".claude-plugin" / "plugin.json").write_text(f'{{"name":"{name}"}}', encoding="utf-8")
    (p / "skills" / "s").mkdir(parents=True)
    (p / "skills" / "s" / "SKILL.md").write_text(
        "---\nname: s\ndescription: d\n---\nb\n", encoding="utf-8")


@pytest.fixture(autouse=True)
def _home(tmp_path, monkeypatch):
    monkeypatch.setenv("ZIRO_HOME", str(tmp_path / "home"))
    yield


# --- registry ---------------------------------------------------------------

def test_add_list_remove_marketplace(tmp_path):
    from ziro.plugins import marketplace

    assert marketplace.list_marketplaces() == {}
    marketplace.add_marketplace("acme", "/some/path")
    assert "acme" in marketplace.list_marketplaces()
    assert marketplace.list_marketplaces()["acme"]["source"] == "/some/path"
    assert marketplace.remove_marketplace("acme") is True
    assert marketplace.list_marketplaces() == {}
    assert marketplace.remove_marketplace("nope") is False


# --- parse + list + search --------------------------------------------------

def test_list_plugins_from_local_marketplace(tmp_path):
    from ziro.plugins import marketplace

    mkt = _make_marketplace(tmp_path / "mkts", "acme", [
        {"name": "git-tools", "description": "git helpers",
         "source": {"source": "local", "path": "./plugins/git-tools"}},
        {"name": "notes", "description": "note taking",
         "source": {"source": "local", "path": "./plugins/notes"}},
    ])
    _add_local_plugin(mkt, "plugins/git-tools", "git-tools")
    _add_local_plugin(mkt, "plugins/notes", "notes")

    marketplace.add_marketplace("acme", str(mkt))
    listings = marketplace.list_plugins("acme")
    names = {l.name for l in listings}
    assert names == {"git-tools", "notes"}
    gt = next(l for l in listings if l.name == "git-tools")
    assert gt.marketplace == "acme"
    assert Path(gt.source, ".claude-plugin", "plugin.json").is_file()  # resolved local path


def test_search_matches_name_and_description(tmp_path):
    from ziro.plugins import marketplace

    mkt = _make_marketplace(tmp_path / "mkts", "acme", [
        {"name": "git-tools", "description": "git helpers",
         "source": {"source": "local", "path": "./plugins/git-tools"}},
        {"name": "notes", "description": "markdown notes",
         "source": {"source": "local", "path": "./plugins/notes"}},
    ])
    _add_local_plugin(mkt, "plugins/git-tools", "git-tools")
    _add_local_plugin(mkt, "plugins/notes", "notes")
    marketplace.add_marketplace("acme", str(mkt))

    assert {l.name for l in marketplace.search("git")} == {"git-tools"}
    assert {l.name for l in marketplace.search("notes")} == {"notes"}      # by name
    assert {l.name for l in marketplace.search("markdown")} == {"notes"}   # by description


def test_github_source_resolves_to_git_url(tmp_path, monkeypatch):
    from ziro.plugins import fetchers, marketplace

    # hermetic: the probe really runs `ssh -T git@github.com`, which succeeds on a machine with a GitHub key
    monkeypatch.setattr(fetchers, "ssh_github_ok", lambda: False)

    mkt = _make_marketplace(tmp_path / "mkts", "acme", [
        {"name": "remote", "description": "r",
         "source": {"source": "github", "repo": "acme/remote"}},
    ])
    marketplace.add_marketplace("acme", str(mkt))
    listing = next(l for l in marketplace.list_plugins("acme") if l.name == "remote")
    assert listing.source == "https://github.com/acme/remote.git"


def test_bad_marketplace_non_fatal(tmp_path):
    from ziro.plugins import marketplace

    marketplace.add_marketplace("dead", str(tmp_path / "does-not-exist"))
    assert marketplace.list_plugins("dead") == []  # fetch fails → skipped, no raise


# --- resolve (installer entry point) ----------------------------------------

def test_resolve_marketplace_plugin_spec(tmp_path):
    from ziro.plugins import marketplace

    mkt = _make_marketplace(tmp_path / "mkts", "acme", [
        {"name": "git-tools", "description": "g",
         "source": {"source": "local", "path": "./plugins/git-tools"}},
    ])
    _add_local_plugin(mkt, "plugins/git-tools", "git-tools")
    marketplace.add_marketplace("acme", str(mkt))

    resolved = marketplace.resolve("acme:git-tools")
    assert resolved is not None
    source, ref = resolved
    assert Path(source, ".claude-plugin", "plugin.json").is_file()
    # unknown marketplace or plugin → None (installer then treats the arg as a raw source)
    assert marketplace.resolve("acme:missing") is None
    assert marketplace.resolve("unknown:x") is None
    assert marketplace.resolve("not-a-spec") is None


def test_resolved_marketplace_plugin_installs(tmp_path, monkeypatch):
    """End-to-end: resolve a marketplace listing, then install it via the installer."""
    from ziro.plugins import discovery, installer, marketplace

    monkeypatch.setattr(discovery, "_REGISTRY", None)
    mkt = _make_marketplace(tmp_path / "mkts", "acme", [
        {"name": "git-tools", "description": "g",
         "source": {"source": "local", "path": "./plugins/git-tools"}},
    ])
    _add_local_plugin(mkt, "plugins/git-tools", "git-tools")
    marketplace.add_marketplace("acme", str(mkt))

    resolved = marketplace.resolve("acme:git-tools")
    assert resolved is not None
    res = installer.install(resolved[0], ref=resolved[1], consent=lambda m: "install")
    assert res.status == "installed"
    assert res.plugin_id == "local/git-tools"
