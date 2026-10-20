"""PR 5 review fix batch 4: marketplace entry sources, re-adding a name with
another source, the safe cache swap, the registry name as identity and the
local copy's links.

Offline: every marketplace is a local dir; nothing is fetched from a network.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from tests.plugin_fx import marketplace_dir, plugin_env, plugin_tree  # noqa: F401


@pytest.fixture
def base(plugin_env) -> Path:
    return marketplace_dir(plugin_env / "m", "acme", [])


@pytest.mark.parametrize("source", [
    "../outside.git", "/etc/x.git", "/abs/path", "file:///etc", "file:/etc/x", "ext::sh -c id",
    "file:///tmp/x.git", "C:/x.git",
])
def test_a_string_source_that_is_not_a_remote_git_url_is_refused(base, source):
    from ziro.plugins import marketplace

    spec, notes = marketplace._entry_spec({"name": "p", "source": source}, base, None)
    assert spec is None and notes


@pytest.mark.parametrize("src", [
    {"source": "url", "url": "file:///etc"},
    {"source": "git", "url": "/etc/x.git"},
    {"source": "git", "url": "../x.git"},
    {"source": "git-subdir", "url": "file:///etc", "path": "a"},
    {"source": "git-subdir", "url": "../x.git", "path": "a"},
    {"source": "url", "url": "ext::sh -c id"},
])
def test_a_dict_git_source_must_be_a_remote_url(base, src):
    from ziro.plugins import marketplace

    spec, notes = marketplace._entry_spec({"name": "p", "source": src}, base, None)
    assert spec is None and notes


@pytest.mark.parametrize("url", [
    "https://git.example/x.git", "ssh://git@host/x.git", "git@github.com:o/r.git", "git://host/x",
])
def test_a_remote_git_url_stays_a_git_source(base, url):
    from ziro.plugins import marketplace

    spec, _ = marketplace._entry_spec({"name": "p", "source": url}, base, "main")
    assert spec is not None and (spec.kind, spec.url, spec.ref) == ("git", url, "main")
    spec, _ = marketplace._entry_spec({"name": "p", "source": {"source": "git", "url": url}}, base, None)
    assert spec is not None and spec.kind == "git"


def test_a_contained_path_ending_in_dot_git_is_a_local_source(base):
    from ziro.plugins import marketplace

    (base / "plugins" / "x.git").mkdir(parents=True)
    spec, notes = marketplace._entry_spec({"name": "p", "source": "./plugins/x.git"}, base, None)
    assert notes == [] and spec is not None and spec.kind == "local"
    assert Path(spec.path) == (base / "plugins" / "x.git").resolve()


def _two_markets(plugin_env):
    a = marketplace_dir(plugin_env / "m", "a", [{"name": "from-a", "source": "./plugins/p"}])
    plugin_tree(a / "plugins", "p")
    b = marketplace_dir(plugin_env / "m", "b", [{"name": "from-b", "source": "./plugins/p"}])
    plugin_tree(b / "plugins", "p")
    return a, b


def test_re_adding_a_name_with_another_source_serves_the_new_source(plugin_env):
    from ziro.plugins import marketplace

    a, b = _two_markets(plugin_env)
    marketplace.add_marketplace("acme", str(a))
    assert {l.name for l in marketplace.list_plugins("acme")} == {"from-a"}
    marketplace.add_marketplace("acme", str(b))
    assert {l.name for l in marketplace.list_plugins("acme")} == {"from-b"}
    assert {l.name for l in marketplace.list_plugins("acme")} == {"from-b"}


def test_re_adding_the_same_source_keeps_the_cache(plugin_env):
    from ziro.plugins import marketplace

    a, _ = _two_markets(plugin_env)
    marketplace.add_marketplace("acme", str(a))
    marketplace.list_plugins("acme")
    cache = marketplace._market_cache("acme")
    (cache / "marker").write_text("x")
    marketplace.add_marketplace("acme", str(a))
    assert (cache / "marker").is_file()


def test_a_failed_cache_swap_restores_the_old_checkout(plugin_env, monkeypatch):
    from ziro.plugins import marketplace

    a, _ = _two_markets(plugin_env)
    marketplace.add_marketplace("acme", str(a))
    marketplace.list_plugins("acme")
    cache = marketplace._market_cache("acme")
    (cache / "marker").write_text("old")
    staging = marketplace._market_staging("acme")
    real = Path.rename

    def rename(self, target):
        if self == staging:
            raise OSError("busy")
        return real(self, target)

    monkeypatch.setattr(Path, "rename", rename)
    assert marketplace.refresh("acme") is None
    assert (cache / "marker").read_text() == "old"
    assert not marketplace._market_staging("acme").exists()


def test_the_registry_name_is_the_marketplace_identity(plugin_env):
    from ziro.plugins import marketplace

    d = marketplace_dir(plugin_env / "m", "mine", [])
    (d / ".claude-plugin" / "marketplace.json").write_text(
        json.dumps({"name": "claude-plugins-official", "plugins": []}))
    marketplace.add_marketplace("mine", str(d))
    mkt = marketplace.parse_marketplace("mine")
    assert mkt is not None and mkt.name == "mine"


def test_a_directory_marketplace_with_a_link_out_is_refused(plugin_env):
    from ziro.plugins import fetchers, marketplace

    outside = plugin_env / "secret"
    outside.mkdir()
    (outside / "s.txt").write_text("secret")
    d = marketplace_dir(plugin_env / "m", "lnk", [{"name": "p", "source": "./plugins/p"}])
    plugin_tree(d / "plugins", "p")
    (d / "plugins" / "p" / "leak").symlink_to(outside, target_is_directory=True)
    dest = plugin_env / "copy"
    with pytest.raises(fetchers.FetchError):
        fetchers.fetch(fetchers.SourceSpec("local", path=str(d)), dest)
    assert not dest.exists()
    marketplace.add_marketplace("lnk", str(d))
    assert marketplace.list_plugins("lnk") == []


def test_a_local_copy_keeps_a_link_that_stays_inside(plugin_env):
    from ziro.plugins import fetchers

    d = plugin_tree(plugin_env / "src", "p")
    (d / "alias").symlink_to("skills", target_is_directory=True)  # relative: stays inside the copy
    dest = plugin_env / "copy"
    fetchers.fetch(fetchers.SourceSpec("local", path=str(d)), dest)
    assert (dest / "alias").is_symlink() and (dest / "alias" / "s1" / "SKILL.md").is_file()
