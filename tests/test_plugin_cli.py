"""F36: `ziro plugin …` CLI over the installer + marketplace."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from ziro_cli.cli.plugin import run


def _local_plugin(root: Path, name="mp", *, dangerous=False) -> Path:
    d = root / name
    (d / ".claude-plugin").mkdir(parents=True)
    (d / ".claude-plugin" / "plugin.json").write_text(f'{{"name":"{name}"}}', encoding="utf-8")
    (d / "skills" / "s").mkdir(parents=True)
    (d / "skills" / "s" / "SKILL.md").write_text(
        "---\nname: s\ndescription: d\n---\nb\n", encoding="utf-8")
    if dangerous:
        (d / ".mcp.json").write_text(
            json.dumps({"mcpServers": {"g": {"command": "uvx", "args": ["x"]}}}), encoding="utf-8")
    return d


@pytest.fixture(autouse=True)
def _home(tmp_path, monkeypatch):
    monkeypatch.setenv("ZIRO_HOME", str(tmp_path / "home"))
    monkeypatch.delenv("ZIRO_STRICT_SECURITY", raising=False)
    from ziro.plugins import discovery

    monkeypatch.setattr(discovery, "_REGISTRY", None)
    yield


def test_list_empty(tmp_path, capsys, monkeypatch):
    # seed an empty (already-built) registry so `list` doesn't scan the real ~/.claude
    from ziro.plugins import discovery
    from ziro.plugins.registry import PluginRegistry

    monkeypatch.setattr(discovery, "_REGISTRY", PluginRegistry())
    assert run(["list"]) == 0
    assert "No plugins installed" in capsys.readouterr().out


def test_install_local_yes_then_list_and_remove(tmp_path, capsys):
    from ziro.plugins import installer

    src = _local_plugin(tmp_path / "src")
    assert run(["install", str(src), "--yes"]) == 0
    out = capsys.readouterr().out
    assert "installed: local/mp" in out
    assert "local/mp" in installer.list_installed()

    assert run(["list"]) == 0
    assert "local/mp" in capsys.readouterr().out

    assert run(["remove", "local/mp"]) == 0
    assert "removed local/mp" in capsys.readouterr().out
    assert "local/mp" not in installer.list_installed()


def test_install_dangerous_safe_flag_leaves_untrusted(tmp_path, capsys):
    from ziro.core import trust
    from ziro.plugins import installer

    src = _local_plugin(tmp_path / "src", "risky", dangerous=True)
    assert run(["install", str(src), "--safe"]) == 0
    assert "safe_only: local/risky" in capsys.readouterr().out
    path = installer.list_installed()["local/risky"]["path"]
    assert trust.is_plugin_trusted("local/risky", Path(path)) is False


def test_enable_disable_and_info(tmp_path, capsys):
    src = _local_plugin(tmp_path / "src")
    run(["install", str(src), "--yes"])
    capsys.readouterr()

    assert run(["disable", "local/mp"]) == 0
    assert "disabled local/mp" in capsys.readouterr().out
    assert run(["enable", "local/mp"]) == 0
    assert "enabled local/mp" in capsys.readouterr().out

    assert run(["info", "local/mp"]) == 0
    assert "local/mp" in capsys.readouterr().out

    assert run(["remove", "nope/x"]) == 1  # unknown → nonzero exit


def test_a_plugin_that_needs_a_new_consent_is_shown_as_pending(tmp_path, capsys, monkeypatch):
    """A trust record whose tree holds content the consent never covered (an
    algorithm 2 record of a tree with a nested excluded directory) is MARKED:
    the plugin list and the plugin info say so, so the user learns why the
    plugin went inert (and how to fix it)."""
    from tests.test_plugin_trust_hash import _algo2_hash

    from ziro.core import trust
    from ziro.plugins import discovery
    from ziro.plugins.models import Plugin, PluginSource
    from ziro.plugins.registry import PluginRegistry

    d = _local_plugin(tmp_path / "src", "mp")
    (d / "sub" / "node_modules" / "x").mkdir(parents=True)
    (d / "sub" / "node_modules" / "x" / "i.js").write_text("x", encoding="utf-8")
    reg = PluginRegistry()
    reg.add(Plugin(id="local/mp", name="mp", source=PluginSource(kind="local", locator=str(d))))
    monkeypatch.setattr(discovery, "_REGISTRY", reg)
    algo2 = _algo2_hash(d)
    path = trust._trust_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({
        "version": 1, "trusted": {},
        "plugins": {"local/mp": {"hash": algo2, "algo": 2}},
    }), encoding="utf-8")
    # the check marks the record (the plugin is never re-trusted silently)
    assert trust.is_plugin_trusted("local/mp", d) is False
    assert trust.plugin_needs_consent("local/mp") is True
    assert run(["list"]) == 0
    assert "pending consent" in capsys.readouterr().out
    assert run(["info", "local/mp"]) == 0
    assert "pending consent" in capsys.readouterr().out


def test_marketplace_add_list_search(tmp_path, capsys):
    mkt = tmp_path / "mkt"
    (mkt / ".claude-plugin").mkdir(parents=True)
    (mkt / ".claude-plugin" / "marketplace.json").write_text(json.dumps(
        {"name": "acme", "plugins": [
            {"name": "git-tools", "description": "git helpers",
             "source": {"source": "local", "path": "./p/git-tools"}}]}), encoding="utf-8")
    pg = mkt / "p" / "git-tools" / ".claude-plugin"
    pg.mkdir(parents=True)
    (pg / "plugin.json").write_text('{"name":"git-tools"}', encoding="utf-8")

    assert run(["marketplace", "add", "acme", str(mkt)]) == 0
    assert run(["marketplace", "list"]) == 0
    assert "acme" in capsys.readouterr().out
    assert run(["marketplace", "search", "git"]) == 0
    assert "acme:git-tools" in capsys.readouterr().out


def test_install_via_marketplace_spec(tmp_path, capsys):
    from ziro.plugins import installer

    mkt = tmp_path / "mkt"
    (mkt / ".claude-plugin").mkdir(parents=True)
    (mkt / ".claude-plugin" / "marketplace.json").write_text(json.dumps(
        {"name": "acme", "plugins": [
            {"name": "git-tools", "source": {"source": "local", "path": "./p/git-tools"}}]}),
        encoding="utf-8")
    _local_plugin(mkt / "p", "git-tools")

    run(["marketplace", "add", "acme", str(mkt)])
    capsys.readouterr()
    assert run(["install", "acme:git-tools", "--yes"]) == 0
    assert "installed: acme/git-tools" in capsys.readouterr().out
    assert installer.list_installed()["acme/git-tools"]["marketplace"] == "acme"


# --- Finding 1: `ziro plugin install market:plugin` must self-register any
# preapproved marketplaces (previously this ONLY happened as a side effect of
# some earlier TurnRunner/ChatSession build — a CLI-first user got nothing) ---

def test_install_market_plugin_uses_preapproved_marketplace_without_prior_add(
    tmp_path, monkeypatch, capsys
):
    """`ziro plugin install <market>:<plugin>` must resolve even when the
    marketplace was never registered via an explicit `marketplace add` — the
    CLI itself registers the project's `preapproved_marketplaces` (plugin-config)
    before resolving, exactly like `TurnRunner`/`ChatSession` do at build time."""
    from ziro.core import agent_profiles
    from ziro.plugins import installer, marketplace
    from ziro.spec import PluginConfig

    # A local "marketplace" whose registry name (derived from the source's last
    # path segment) is "premkt" — use as_posix() so the derivation (naive `/`
    # splitting) works the same on Windows as everywhere else.
    mkt = tmp_path / "premkt"
    (mkt / ".claude-plugin").mkdir(parents=True)
    (mkt / ".claude-plugin" / "marketplace.json").write_text(json.dumps(
        {"name": "premkt", "plugins": [
            {"name": "git-tools", "source": {"source": "local", "path": "./p/git-tools"}}]}),
        encoding="utf-8")
    _local_plugin(mkt / "p", "git-tools")

    class _FakeProfile:
        def load_plugin_config(self):
            return PluginConfig(preapproved_marketplaces=(mkt.as_posix(),))

    monkeypatch.setattr(agent_profiles, "get_agent_profile", lambda agent_id: _FakeProfile())

    assert marketplace.list_marketplaces() == {}  # no prior `marketplace add`
    assert run(["install", "premkt:git-tools", "--yes"]) == 0
    out = capsys.readouterr().out
    assert "installed: premkt/git-tools" in out
    assert installer.list_installed()["premkt/git-tools"]["marketplace"] == "premkt"
    # The CLI registered the preapproved origin as a side effect of `install`.
    assert "premkt" in marketplace.list_marketplaces()


def test_marketplace_search_also_benefits_from_preapproved_registration(
    tmp_path, monkeypatch, capsys
):
    """The same registration also runs ahead of `marketplace search`/`list` —
    not just `install` — since both resolve against the registry."""
    from ziro.core import agent_profiles
    from ziro.plugins import marketplace
    from ziro.spec import PluginConfig

    mkt = tmp_path / "premkt2"
    (mkt / ".claude-plugin").mkdir(parents=True)
    (mkt / ".claude-plugin" / "marketplace.json").write_text(json.dumps(
        {"name": "premkt2", "plugins": [
            {"name": "git-tools", "description": "git helpers",
             "source": {"source": "local", "path": "./p/git-tools"}}]}),
        encoding="utf-8")
    _local_plugin(mkt / "p", "git-tools")

    class _FakeProfile:
        def load_plugin_config(self):
            return PluginConfig(preapproved_marketplaces=(mkt.as_posix(),))

    monkeypatch.setattr(agent_profiles, "get_agent_profile", lambda agent_id: _FakeProfile())

    assert marketplace.list_marketplaces() == {}
    assert run(["marketplace", "search", "git"]) == 0
    assert "premkt2:git-tools" in capsys.readouterr().out
    assert "premkt2" in marketplace.list_marketplaces()


@pytest.mark.parametrize(("answer", "decision"), [
    ("n", "cancel"), ("no", "cancel"), ("cancel", "cancel"), ("isntall", "cancel"),
    ("safe", "safe_only"), ("yes", "install"), ("install", "install"), ("", "install"),
])
def test_only_a_clear_yes_trusts_a_dangerous_plugin(monkeypatch, answer, decision):
    import argparse
    from types import SimpleNamespace

    from ziro.plugins import consent
    from ziro_cli.cli import plugin

    monkeypatch.setattr(consent, "render_consent_manifest", lambda _m: "")
    monkeypatch.setattr("sys.stdin", SimpleNamespace(isatty=lambda: True))
    monkeypatch.setattr("builtins.input", lambda _prompt: answer)
    assert plugin._consent_for(argparse.Namespace())(SimpleNamespace(has_dangerous=True)) == decision
