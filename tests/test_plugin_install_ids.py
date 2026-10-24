"""PR 5 Task 2: install id forms, reserved marketplace names, marketplace metadata.

D14 (both install id forms: ``plugin@market`` and ``market:plugin``), K4 (the
marketplace metadata) and D102 (the reserved names live in the bundled vendor
policy, never in the plugin modules).

Offline: no network. A marketplace is a local dir; the state lives under ZIRO_HOME.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from tests.plugin_fx import marketplace_dir, plugin_env  # noqa: F401


@pytest.fixture
def acme(plugin_env):
    from ziro.plugins import marketplace

    d = marketplace_dir(plugin_env / "m", "acme", [], description="Acme tools",
                        owner={"name": "Acme", "email": "a@x"}, metadata={"version": "2"},
                        renames={"old": "new", "gone": None}, forceRemoveDeletedPlugins=True,
                        allowCrossMarketplaceDependenciesOn=["other"])
    marketplace.add_marketplace("acme", str(d))
    return d


# --- install id forms (D14) -------------------------------------------------

@pytest.mark.parametrize("spec,expected", [
    ("tools@acme", ("acme", "tools")), ("acme:tools", ("acme", "tools")),
    ("git@github.com:o/r.git", None), ("https://x.example/y.git", None),
    ("C:\\p\\x", None), ("tools@nope", None), ("nope:tools", None), ("tools", None)])
def test_parse_install_spec(acme, spec, expected):
    from ziro.plugins.marketplace import parse_install_spec

    assert parse_install_spec(spec) == expected


def test_normalize_plugin_id(acme):
    from ziro.plugins.installer import normalize_plugin_id

    assert normalize_plugin_id("tools@acme") == "acme/tools"
    assert normalize_plugin_id("acme:tools") == "acme/tools"
    assert normalize_plugin_id("local/x") == "local/x"


def test_normalize_plugin_id_keeps_anything_else(acme):
    from ziro.plugins.installer import normalize_plugin_id

    assert normalize_plugin_id("tools@nope") == "tools@nope"   # unknown marketplace
    assert normalize_plugin_id("data@acme") == "data@acme"     # not a safe install id
    assert normalize_plugin_id("") == ""


@pytest.mark.parametrize("spec", [
    "data@acme", "installed.json@acme", ".staging@acme",   # the reserved install names
    "../evil@acme", "a/b@acme", "..@acme", "acme/../x@acme",  # separators and traversal
    "claude@acme", "claude-code@acme", "anthropic-tools@acme",  # the vendor's reserved names
    "a" * 300 + "@acme",                                      # too long for one segment
])
def test_install_id_parts_must_be_one_safe_segment(acme, spec):
    """Each part is one install segment: the PR 1 slot rules plus the vendor policy."""
    from ziro.plugins.marketplace import parse_install_spec

    assert parse_install_spec(spec) is None


def test_install_spec_error_is_a_clear_message(acme):
    from ziro.plugins.marketplace import install_spec_error

    assert install_spec_error("data@acme") == (
        'invalid install id "data@acme": "data" is a reserved install name')
    assert install_spec_error("a/b@acme") == (
        'invalid install id "a/b@acme": "a/b" is not a safe install name')
    assert install_spec_error("claude@acme") == (
        'invalid install id "claude@acme": "claude" is a reserved plugin name')
    assert install_spec_error("tools@nope") == (
        'invalid install id "tools@nope": marketplace "nope" is not registered')
    # a raw source is not an install id: no error
    assert install_spec_error("https://x.example/y.git") == ""
    assert install_spec_error("/some/local/path") == ""
    assert install_spec_error("tools@acme") == ""


def test_parse_install_spec_never_raises(acme):
    from ziro.plugins.marketplace import parse_install_spec

    for spec in ("", "   ", "\x00", "a" * 5000 + "@acme", "acme:" + "b" * 5000, "::", "@@",
                 "\x1b[31m@acme", "acme:\x00", "a@", "@acme", "acme:"):
        assert parse_install_spec(spec) is None


def test_installer_reports_a_malformed_install_id(acme):
    from ziro.plugins import installer

    res = installer.stage("data@acme")
    assert isinstance(res, installer.InstallResult)
    assert res.status == "error"
    assert "data" in res.message


def test_resolve_accepts_both_install_id_forms(plugin_env):
    from ziro.plugins import marketplace

    mkt = marketplace_dir(plugin_env / "m", "acme", [
        {"name": "git-tools", "description": "g",
         "source": {"source": "local", "path": "./plugins/git-tools"}},
    ])
    tree = mkt / "plugins" / "git-tools" / ".claude-plugin"
    tree.mkdir(parents=True)
    (tree / "plugin.json").write_text('{"name": "git-tools"}', encoding="utf-8")
    marketplace.add_marketplace("acme", str(mkt))

    assert marketplace.resolve("acme:git-tools") is not None
    assert marketplace.resolve("git-tools@acme") is not None
    assert marketplace.resolve("git-tools@nope") is None


# --- reserved marketplace names (D102) ---------------------------------------

@pytest.mark.parametrize("name", ["claude-plugins-official", "anthropic-plugins", "official-claude-tools", "Anthropic-Official"])
def test_reserved_names_refused_for_foreign_sources(plugin_env, name):
    from ziro.plugins import marketplace

    with pytest.raises(marketplace.MarketplaceRefused, match="is reserved for official Anthropic marketplaces"):
        marketplace.add_marketplace(name, "https://github.com/evil/x.git")
    assert name not in marketplace.list_marketplaces()


def test_reserved_name_allowed_from_anthropics(plugin_env):
    from ziro.plugins import marketplace

    marketplace.add_marketplace("claude-plugins-official", "anthropics/claude-plugins-official")
    marketplace.add_marketplace("agent-skills", "https://github.com/anthropics/skills.git")
    assert {"claude-plugins-official", "agent-skills"} <= set(marketplace.list_marketplaces())


def test_an_ordinary_name_is_never_reserved(plugin_env):
    from ziro.plugins import marketplace

    marketplace.add_marketplace("acme", "https://github.com/evil/x.git")
    assert "acme" in marketplace.list_marketplaces()


@pytest.mark.parametrize("name", ["../evil", "a/b", ".", "..", "data", ".staging", "installed.json"])
def test_add_marketplace_refuses_an_unsafe_name(plugin_env, name):
    """The marketplace name is a directory name: one safe install segment."""
    from ziro.plugins import marketplace

    with pytest.raises(marketplace.MarketplaceRefused):
        marketplace.add_marketplace(name, "https://github.com/acme/x.git")
    assert name not in marketplace.list_marketplaces()


def test_a_registered_marketplace_with_an_unsafe_name_is_never_fetched(plugin_env):
    """A hand-edited registry cannot make Ziro fetch outside the marketplace cache."""
    from ziro.plugins import marketplace

    path = marketplace._markets_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"../evil": {"source": str(plugin_env), "ref": None}}),
                    encoding="utf-8")
    assert marketplace.list_plugins() == []


# --- marketplace metadata (K4) ----------------------------------------------

def test_metadata_parsed(acme):
    from ziro.plugins import marketplace

    m = marketplace.parse_marketplace("acme")
    assert m is not None
    assert (m.description, m.owner, m.metadata) == (
        "Acme tools", {"name": "Acme", "email": "a@x"}, {"version": "2"})
    assert m.renames == {"old": "new", "gone": None}
    assert m.force_remove_deleted_plugins is True
    assert m.allow_cross_marketplace_dependencies_on == ["other"]


def test_metadata_defaults_when_absent(plugin_env):
    from ziro.plugins import marketplace

    d = marketplace_dir(plugin_env / "m", "plain", [])
    marketplace.add_marketplace("plain", str(d))
    m = marketplace.parse_marketplace("plain")
    assert m is not None
    assert m.description == "" and m.owner == {} and m.metadata == {}
    assert m.renames == {} and m.force_remove_deleted_plugins is False
    assert m.allow_cross_marketplace_dependencies_on == []


def test_metadata_ignores_wrong_shapes(plugin_env):
    from ziro.plugins import marketplace

    d = marketplace_dir(plugin_env / "m", "odd", [], description=42, owner="nope",
                        metadata=["not", "a", "dict"], renames="nope",
                        forceRemoveDeletedPlugins="yes",
                        allowCrossMarketplaceDependenciesOn="nope")
    marketplace.add_marketplace("odd", str(d))
    m = marketplace.parse_marketplace("odd")
    assert m is not None
    assert m.description == "" and m.owner == {} and m.metadata == {} and m.renames == {}
    assert m.force_remove_deleted_plugins is False
    assert m.allow_cross_marketplace_dependencies_on == []


def test_metadata_is_bounded_and_sanitized(plugin_env):
    from ziro.plugins import marketplace

    d = marketplace_dir(plugin_env / "m", "big", [],
                        description="x" * 5000 + "\x1b[31m",
                        owner={"name": "A" * 500, "email": 7},
                        metadata={f"k{i}": "v" * 5000 for i in range(200)},
                        renames={f"old{i}": "new" for i in range(1000)},
                        allowCrossMarketplaceDependenciesOn=["a", 7, "b"])
    marketplace.add_marketplace("big", str(d))
    m = marketplace.parse_marketplace("big")
    assert m is not None
    assert len(m.description) <= 1000 and "\x1b" not in m.description
    assert all(len(k) <= 64 and len(v) <= 256 for k, v in m.owner.items())
    assert m.owner["email"] == "7"          # the owner values are coerced to str
    assert len(m.metadata) <= 64
    assert len(m.renames) <= 256
    assert m.allow_cross_marketplace_dependencies_on == ["a", "b"]


def test_marketplace_json_that_is_not_utf8_is_skipped(plugin_env):
    from ziro.plugins import marketplace

    d = plugin_env / "m" / "bad"
    (d / ".claude-plugin").mkdir(parents=True)
    (d / ".claude-plugin" / "marketplace.json").write_bytes(b'{"name": "bad", "plugins": []}\xff')
    marketplace.add_marketplace("bad", str(d))
    assert marketplace.parse_marketplace("bad") is None


def test_oversized_marketplace_json_is_skipped(plugin_env):
    from ziro.plugins import marketplace

    d = plugin_env / "m" / "huge"
    (d / ".claude-plugin").mkdir(parents=True)
    (d / ".claude-plugin" / "marketplace.json").write_text(
        json.dumps({"name": "huge", "plugins": [], "description": "x" * 6_000_000}),
        encoding="utf-8")
    marketplace.add_marketplace("huge", str(d))
    assert marketplace.parse_marketplace("huge") is None


# --- the CLI refuses a reserved name without a traceback ---------------------

def test_cli_marketplace_add_refuses_a_reserved_name(plugin_env, capsys):
    from ziro_cli.cli.plugin import run

    assert run(["marketplace", "add", "claude-plugins-official",
                "https://github.com/evil/x.git"]) == 1
    out = capsys.readouterr().out
    assert "is reserved for official Anthropic marketplaces" in out
