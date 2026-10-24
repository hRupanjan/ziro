"""PR 5 Task 6: marketplace entries resolve every CC source kind.

K1 (every source kind), K4 (the marketplace metadata), D59 (the safe refresh) and
D60 (the renames, the url marketplace).

Offline: no network. A marketplace is a local dir; the ``url`` marketplace's
download is stubbed.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from tests.plugin_fx import marketplace_dir, plugin_env, plugin_tree  # noqa: F401


@pytest.fixture
def market(plugin_env):
    from ziro.plugins import marketplace
    d = marketplace_dir(plugin_env / "m", "acme", [
        {"name": "rel", "source": "./plugins/rel"},
        {"name": "esc", "source": "../outside"},
        {"name": "gh", "source": {"source": "github", "repo": "o/r", "ref": "v1", "sha": "a" * 40}},
        {"name": "url", "source": {"source": "url", "url": "https://git.example/x.git"}},
        {"name": "sub", "source": {"source": "git-subdir", "url": "https://git.example/mono.git", "path": "plugins/s"}},
        {"name": "npm", "source": {"source": "npm", "package": "@a/p", "version": "^1"}},
        {"name": "zip", "source": {"source": "archive", "url": "https://dl.example/p.zip", "sha256": "f" * 64},
         "headers": {"X-T": "1"}, "headersHelper": "get-token"},
        {"name": "cmd", "source": {"source": "command", "command": ["make", "plugin"]}},
        {"name": "weird", "source": {"source": "svn", "url": "x"}},
        {"name": "new", "source": "./plugins/rel"},
    ], renames={"old": "mid", "mid": "new", "gone": None})
    plugin_tree(d / "plugins", "rel")
    marketplace.add_marketplace("acme", str(d))
    return d


def test_entry_specs(market):
    from ziro.plugins import marketplace
    by = {l.name: l for l in marketplace.list_plugins("acme")}
    assert set(by) == {"rel", "gh", "url", "sub", "npm", "zip", "cmd", "new"}
    assert by["rel"].spec.kind == "local" and by["rel"].spec.path.endswith("rel")
    gh = by["gh"].spec
    assert (gh.kind, gh.url, gh.ref, gh.sha) == ("git", "https://github.com/o/r.git", "v1", "a" * 40)
    assert by["url"].spec.url == "https://git.example/x.git"
    assert (by["sub"].spec.kind, by["sub"].spec.path) == ("git-subdir", "plugins/s")
    assert (by["npm"].spec.package, by["npm"].spec.version) == ("@a/p", "^1")
    z = by["zip"].spec
    assert (z.sha256, z.headers, z.headers_helper) == ("f" * 64, (("X-T", "1"),), "get-token")
    assert by["cmd"].spec.command == ("make", "plugin")
    assert by["gh"].entry["name"] == "gh"


def test_escaping_relative_source_is_skipped(market):
    from ziro.plugins import marketplace
    spec, notes = marketplace._entry_spec({"name": "esc", "source": "../outside"}, market, None)
    assert spec is None and notes == ['plugin "esc" source escapes the marketplace directory']


def test_renames_chain_and_removal(market):
    from ziro.plugins import marketplace
    listing, notes = marketplace.find_listing("acme", "old")
    assert listing is not None and listing.name == "new"
    assert notes == ['Plugin "old" was renamed to "new" in marketplace "acme"']
    listing, notes = marketplace.find_listing("acme", "gone")
    assert listing is None and notes == ['Plugin "gone" was removed from marketplace "acme"']
    assert marketplace.resolve_listing("old@acme").name == "new"


def test_source_dict_for(plugin_env):
    from ziro.plugins.marketplace import source_dict_for
    assert source_dict_for("anthropics/claude-plugins-official", None) == {"source": "github", "repo": "anthropics/claude-plugins-official"}
    assert source_dict_for("https://x.example/m/marketplace.json", None) == {"source": "url", "url": "https://x.example/m/marketplace.json"}
    assert source_dict_for("https://git.example/m.git", "main") == {"source": "git", "url": "https://git.example/m.git", "ref": "main"}
    d = plugin_env / "dir"; d.mkdir()
    assert source_dict_for(str(d), None) == {"source": "directory", "path": d.resolve().as_posix()}


def test_url_marketplace_skips_relative_sources(plugin_env, monkeypatch):
    from ziro.plugins import fetchers, marketplace
    body = json.dumps({"name": "u", "plugins": [{"name": "a", "source": "./a"},
                                                 {"name": "b", "source": {"source": "url", "url": "https://git.example/b.git"}}]})
    monkeypatch.setattr(fetchers, "download", lambda url, **kw: body.encode())
    marketplace.add_marketplace("u", "https://cdn.example/marketplace.json")
    assert [l.name for l in marketplace.list_plugins("u")] == ["b"]


def test_failed_refresh_keeps_checkout(market, plugin_env):
    from ziro.plugins import marketplace
    assert marketplace.list_plugins("acme")
    shutil.rmtree(market)                       # origin gone: the refetch fails
    assert marketplace.refresh("acme") is None
    assert {l.name for l in marketplace.list_plugins("acme")} >= {"gh", "npm"}


# --- the containment of a local source ---------------------------------------

def test_an_absolute_source_is_skipped(market):
    """An absolute path leaves the marketplace dir: it is refused, not followed."""
    from ziro.plugins import marketplace
    spec, notes = marketplace._entry_spec({"name": "abs", "source": "/etc"}, market, None)
    assert spec is None
    assert notes == ['plugin "abs" source escapes the marketplace directory']


def test_a_symlinked_source_that_leaves_the_marketplace_is_skipped(market, plugin_env):
    """A symlink inside the marketplace that points out of it is refused."""
    from ziro.plugins import marketplace
    outside = plugin_env / "outside"
    outside.mkdir()
    try:
        (market / "plugins" / "link").symlink_to(outside, target_is_directory=True)
    except OSError:
        return  # no symlink support on this platform
    spec, notes = marketplace._entry_spec({"name": "link", "source": "./plugins/link"}, market, None)
    assert spec is None
    assert notes == ['plugin "link" source escapes the marketplace directory']


def test_a_local_source_without_a_marketplace_dir_is_skipped(plugin_env):
    """A url marketplace has no dir: a local source cannot be resolved."""
    from ziro.plugins import marketplace
    spec, notes = marketplace._entry_spec(
        {"name": "a", "source": {"source": "local", "path": "./a"}}, None, None)
    assert spec is None
    assert notes == ["relative plugin sources need a git or local marketplace"]


def test_an_absolute_local_source_is_contained_in_the_marketplace(market):
    """An absolute local path is only allowed when it stays inside the dir."""
    from ziro.plugins import marketplace
    inside = (market / "plugins" / "rel").resolve()
    spec, notes = marketplace._entry_spec(
        {"name": "rel", "source": {"source": "local", "path": str(inside)}}, market, None)
    assert spec is not None and notes == []
    assert spec.kind == "local" and spec.path == str(inside)


# --- the entry kinds ---------------------------------------------------------

def test_an_unknown_source_kind_is_skipped(market):
    from ziro.plugins import marketplace
    spec, notes = marketplace._entry_spec({"name": "weird", "source": {"source": "svn", "url": "x"}}, market, None)
    assert spec is None
    assert notes == ['plugin "weird" has an unsupported source']


def test_the_entry_headers_are_merged_with_the_source_headers(market):
    """Decision 14: the source's own header wins, the entry's fills the gaps."""
    from ziro.plugins import marketplace
    entry = {"name": "z", "source": {"source": "archive", "url": "https://d.example/p.zip",
                                     "headers": {"X-A": "1", "X-B": "2"}},
             "headers": {"X-B": "3", "X-C": "4"}}
    spec, notes = marketplace._entry_spec(entry, market, None)
    assert spec is not None and notes == []
    assert dict(spec.headers) == {"X-C": "4", "X-A": "1", "X-B": "2"}


def test_the_headers_helper_comes_from_the_source_when_it_has_one(market):
    """Decision 14: the source's own helper wins, the entry's is the fallback."""
    from ziro.plugins import marketplace
    entry = {"name": "z", "source": {"source": "archive", "url": "https://d.example/p.zip",
                                     "headersHelper": "from-source"},
             "headersHelper": "from-entry"}
    spec, _notes = marketplace._entry_spec(entry, market, None)
    assert spec is not None and spec.headers_helper == "from-source"


def test_the_headers_helper_falls_back_to_the_entry(market):
    from ziro.plugins import marketplace
    entry = {"name": "z", "source": {"source": "archive", "url": "https://d.example/p.zip"},
             "headersHelper": "from-entry"}
    spec, _notes = marketplace._entry_spec(entry, market, None)
    assert spec is not None and spec.headers_helper == "from-entry"


def test_a_header_value_never_carries_a_control_character(market):
    """A CRLF in a header value would inject a header: it is dropped."""
    from ziro.plugins import marketplace
    entry = {"name": "z", "source": {"source": "archive", "url": "https://d.example/p.zip",
                                     "headers": {"X-A": "a\r\nX-Injected: 1"}}}
    spec, _notes = marketplace._entry_spec(entry, market, None)
    assert spec is not None
    assert dict(spec.headers)["X-A"] == "aX-Injected: 1"


def test_a_command_source_keeps_its_string_and_its_argv(market):
    from ziro.plugins import marketplace
    spec, _notes = marketplace._entry_spec(
        {"name": "c", "source": {"source": "command", "command": "make plugin"}}, market, None)
    assert spec is not None and spec.command == "make plugin"
    spec, _notes = marketplace._entry_spec(
        {"name": "c", "source": {"source": "command", "command": ["make", "plugin"]}}, market, None)
    assert spec is not None and spec.command == ("make", "plugin")


def test_a_git_source_keeps_its_ref_and_sha(market):
    from ziro.plugins import marketplace
    spec, _notes = marketplace._entry_spec(
        {"name": "g", "source": {"source": "git", "url": "https://git.example/x.git",
                                 "ref": "v2", "sha": "b" * 40}}, market, None)
    assert spec is not None
    assert (spec.kind, spec.url, spec.ref, spec.sha) == ("git", "https://git.example/x.git", "v2", "b" * 40)


def test_an_entry_spec_never_raises(market):
    """A hostile entry is a note, never an exception."""
    from ziro.plugins import marketplace
    for entry in ({"name": "x"}, {"name": "x", "source": None}, {"name": "x", "source": 42},
                  {"name": "x", "source": []}, {"name": "x", "source": {}},
                  {"name": "x", "source": {"source": "github"}},
                  {"name": "x", "source": {"source": "github", "repo": "not a repo"}},
                  {"name": "x", "source": {"source": "url"}},
                  {"name": "x", "source": {"source": "npm"}},
                  {"name": "x", "source": {"source": "command"}},
                  {"name": "x", "source": {"source": "git-subdir", "url": "https://g.example/x.git"}},
                  {"name": "x", "source": {"source": "local", "path": 7}},
                  {"name": "x", "source": {"source": "archive", "url": "https://d.example/p.zip",
                                           "headers": "not a map"}}):
        spec, notes = marketplace._entry_spec(entry, market, None)
        assert spec is None or isinstance(spec.headers, tuple)
        assert isinstance(notes, list)


# --- the renames -------------------------------------------------------------

def test_a_rename_cycle_is_bounded(market, plugin_env):
    """A cycle in ``renames`` never loops forever."""
    from ziro.plugins import marketplace
    d = marketplace_dir(plugin_env / "m", "cyc", [{"name": "a", "source": "./plugins/rel"},
                                                  {"name": "b", "source": "./plugins/rel"}],
                        renames={"a": "b", "b": "a"})
    marketplace.add_marketplace("cyc", str(d))
    listing, notes = marketplace.find_listing("cyc", "a")
    assert listing is not None and listing.name in ("a", "b")
    assert isinstance(notes, list)


def test_a_long_rename_chain_is_bounded(plugin_env):
    """The chain is followed at most ten hops."""
    from ziro.plugins import marketplace
    names = [f"p{i}" for i in range(13)]
    renames = {names[i]: names[i + 1] for i in range(12)}
    d = marketplace_dir(plugin_env / "m", "chain",
                        [{"name": n, "source": "./x"} for n in names], renames=renames)
    marketplace.add_marketplace("chain", str(d))
    listing, notes = marketplace.find_listing("chain", "p0")
    assert listing is not None and listing.name == "p10"   # ten hops, then it stops
    assert notes == ['Plugin "p0" was renamed to "p10" in marketplace "chain"']


def test_a_removed_plugin_resolves_to_nothing(market):
    from ziro.plugins import marketplace
    assert marketplace.resolve_listing("gone@acme") is None
    assert marketplace.resolve("gone@acme") is None


# --- the registry and the fetch ----------------------------------------------

def test_add_marketplace_stores_the_source_spec(plugin_env):
    from ziro.plugins import marketplace
    d = marketplace_dir(plugin_env / "m", "acme", [])
    marketplace.add_marketplace("acme", str(d))
    record = marketplace.list_marketplaces()["acme"]
    assert record["source"] == str(d)
    assert record["spec"]["source"] == "directory"


def test_a_url_marketplace_is_fetched_through_the_guarded_downloader(plugin_env, monkeypatch):
    """The url marketplace's json goes through the downloader (D60: 5 MiB, 10 s)."""
    from ziro.plugins import fetchers, marketplace
    seen: dict[str, object] = {}

    def fake_download(url, **kw):
        seen.update(kw)
        seen["url"] = url
        return json.dumps({"name": "u", "plugins": []}).encode()

    monkeypatch.setattr(fetchers, "download", fake_download)
    marketplace.add_marketplace("u", "https://cdn.example/marketplace.json")
    assert marketplace.list_plugins("u") == []
    assert seen["url"] == "https://cdn.example/marketplace.json"
    assert seen["max_bytes"] == fetchers.MARKET_JSON_MAX_BYTES
    assert seen["timeout"] == fetchers.MARKET_JSON_TIMEOUT_S


def test_a_url_marketplace_whose_download_fails_is_skipped(plugin_env, monkeypatch):
    from ziro.plugins import fetchers, marketplace

    def boom(url, **kw):
        raise fetchers.FetchError("download failed")

    monkeypatch.setattr(fetchers, "download", boom)
    marketplace.add_marketplace("u", "https://cdn.example/marketplace.json")
    assert marketplace.list_plugins("u") == []
    assert marketplace.refresh("u") is None


def test_an_entry_whose_name_is_not_an_install_id_is_skipped(plugin_env):
    """The entry name becomes the install id part: it must be one safe segment."""
    from ziro.plugins import marketplace
    d = marketplace_dir(plugin_env / "m", "acme", [
        {"name": "../evil", "source": "./x"},
        {"name": "a/b", "source": "./x"},
        {"name": "..", "source": "./x"},
        {"name": "data", "source": "./x"},
        {"source": "./x"},
        {"name": "good", "source": "./x"},
    ])
    marketplace.add_marketplace("acme", str(d))
    assert {l.name for l in marketplace.list_plugins("acme")} == {"good"}


def test_a_broken_marketplace_never_raises(plugin_env):
    from ziro.plugins import marketplace
    d = plugin_env / "m" / "broken"
    (d / ".claude-plugin").mkdir(parents=True)
    (d / ".claude-plugin" / "marketplace.json").write_text("{not json", encoding="utf-8")
    marketplace.add_marketplace("broken", str(d))
    assert marketplace.list_plugins("broken") == []
    assert marketplace.resolve("broken:x") is None


# --- where a listing points --------------------------------------------------

def test_a_local_entry_resolves_inside_the_cache_copy(market):
    """The installer fetches the cache copy, so the entry resolves inside it."""
    from ziro.plugins import marketplace
    listing = next(l for l in marketplace.list_plugins("acme") if l.name == "rel")
    cache = marketplace._market_cache("acme")
    assert listing.spec is not None
    assert listing.spec.path == str((cache / "plugins" / "rel").resolve())


def test_a_file_marketplace_resolves_its_entries_next_to_the_file(plugin_env):
    """A marketplace.json file: the entries resolve in the dir that holds it."""
    from ziro.plugins import marketplace
    root = plugin_env / "repo"
    (root / "plugins" / "rel").mkdir(parents=True)
    (root / ".claude-plugin").mkdir()
    (root / ".claude-plugin" / "marketplace.json").write_text(
        json.dumps({"name": "f", "plugins": [{"name": "rel", "source": "./plugins/rel"}]}),
        encoding="utf-8")
    marketplace.add_marketplace("f", str(root / ".claude-plugin" / "marketplace.json"))
    assert marketplace.list_marketplaces()["f"]["spec"]["source"] == "file"
    listings = marketplace.list_plugins("f")
    assert [l.name for l in listings] == ["rel"]
    assert listings[0].spec is not None
    assert listings[0].spec.path == str((root / "plugins" / "rel").resolve())


def test_a_registry_without_a_spec_still_resolves(plugin_env):
    """A hand-edited registry (no spec) falls back to the source string."""
    from ziro.plugins import marketplace
    d = marketplace_dir(plugin_env / "m", "acme", [{"name": "p", "source": "./x"}])
    path = marketplace._markets_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"acme": {"source": str(d), "ref": None}}), encoding="utf-8")
    assert {l.name for l in marketplace.list_plugins("acme")} == {"p"}


def test_a_marketplace_named_like_the_staging_dir_does_not_collide(plugin_env):
    """The staging dir of one marketplace is never the cache of another."""
    from ziro.plugins import marketplace
    d = marketplace_dir(plugin_env / "m", "acme.new", [{"name": "p", "source": "./x"}])
    marketplace.add_marketplace("acme.new", str(d))
    d2 = marketplace_dir(plugin_env / "m", "acme", [{"name": "q", "source": "./x"}])
    marketplace.add_marketplace("acme", str(d2))
    assert {l.name for l in marketplace.list_plugins("acme.new")} == {"p"}
    assert {l.name for l in marketplace.list_plugins("acme")} == {"q"}


def test_a_failed_fetch_keeps_the_old_checkout(plugin_env, monkeypatch):
    """D59: a failed refresh never drops the checkout that is already there."""
    from ziro.plugins import fetchers, marketplace
    d = marketplace_dir(plugin_env / "m", "acme", [{"name": "p", "source": "./x"}])
    marketplace.add_marketplace("acme", str(d))
    assert marketplace.list_plugins("acme")
    cache = marketplace._market_cache("acme")
    assert cache.is_dir()

    def boom(spec, dest, **kw):
        raise fetchers.FetchError("no network")

    monkeypatch.setattr(fetchers, "fetch", boom)
    assert marketplace.refresh("acme") is None
    assert cache.is_dir()
    assert {l.name for l in marketplace.list_plugins("acme")} == {"p"}
