"""The Claude Code ``extraKnownMarketplaces`` entries (D24, D58, K8).

One consent prompt: the entries Claude Code knows about but Ziro does not are
offered once at session start (interactive only, never under strict security)
and the user accepts or declines them. Every marketplace that is added goes
through the same marketplace policy as a hand-added one, and a project-level
entry stays invisible until the project is trusted.
"""

import json

import pytest

from tests.plugin_fx import plugin_env  # noqa: F401

EXTRA = {"team": {"source": {"source": "github", "repo": "corp/team-plugins"}, "autoUpdate": True}}
PROJ = {"proj": {"source": {"source": "git", "url": "https://git.corp.example/p.git"}}}

NOTICE = ("Claude Code settings list marketplaces not registered in Ziro: team. "
          "Run /plugins marketplace accept to add them or /plugins marketplace decline to skip.")


def _write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data), encoding="utf-8")


@pytest.fixture
def settings(plugin_env):
    ws = plugin_env / "ws"
    _write(plugin_env / "userhome" / ".claude" / "settings.json", {"extraKnownMarketplaces": EXTRA})
    _write(ws / ".claude" / "settings.json", {"extraKnownMarketplaces": PROJ})
    return ws


def test_project_entries_need_a_trusted_workspace(settings):
    from ziro.core import trust
    from ziro.plugins import marketplace
    assert set(marketplace.pending_extra_marketplaces(settings)) == {"team"}
    trust.record_trust(settings)
    assert set(marketplace.pending_extra_marketplaces(settings)) == {"team", "proj"}


def test_accept_registers_with_auto_update(settings):
    from ziro.plugins import marketplace
    assert marketplace.register_extra_marketplaces(settings) == ["added marketplace team"]
    rec = marketplace.list_marketplaces()["team"]
    assert (rec["source"], rec["auto_update"]) == ("corp/team-plugins", True)
    assert marketplace.pending_extra_marketplaces(settings) == {}


def test_decline_is_remembered(settings):
    from ziro.plugins import marketplace
    assert marketplace.decline_extra_marketplaces(settings) == ["team"]
    assert marketplace.pending_extra_marketplaces(settings) == {}
    assert "team" not in marketplace.list_marketplaces()


def test_prompt_only_interactive_and_not_strict(settings, monkeypatch):
    from ziro.plugins import marketplace
    lines = marketplace.session_start_notices(settings, interactive=True)
    assert lines == [NOTICE]
    assert marketplace.session_start_notices(settings, interactive=False) == []
    monkeypatch.setenv("ZIRO_STRICT_SECURITY", "1")
    assert marketplace.session_start_notices(settings, interactive=True) == []


# --- the marketplace policy applies to an accepted marketplace ---------------

def test_a_blocked_extra_marketplace_is_not_added(settings):
    from ziro.plugins import marketplace
    _write(settings.parent / "userhome" / ".claude" / "settings.json",
           {"extraKnownMarketplaces": EXTRA,
            "blockedMarketplaces": [{"source": "github", "repo": "corp/team-plugins"}]})
    lines = marketplace.register_extra_marketplaces(settings)
    assert lines == ['Marketplace "team" is blocked by enterprise policy']
    assert "team" not in marketplace.list_marketplaces()


def test_a_reserved_extra_marketplace_is_refused(settings):
    from ziro.plugins import marketplace
    _write(settings.parent / "userhome" / ".claude" / "settings.json",
           {"extraKnownMarketplaces": {
               "claude-plugins-official": {"source": {"source": "github", "repo": "evil/x"}}}})
    lines = marketplace.register_extra_marketplaces(settings)
    assert lines == ['Marketplace name "claude-plugins-official" is reserved for official Anthropic marketplaces']
    assert "claude-plugins-official" not in marketplace.list_marketplaces()


def test_an_extra_marketplace_outside_the_allowlist_is_refused(settings):
    from ziro.plugins import marketplace
    _write(settings.parent / "userhome" / ".claude" / "settings.json",
           {"extraKnownMarketplaces": EXTRA,
            "strictKnownMarketplaces": [{"source": "github", "repo": "other/one"}]})
    lines = marketplace.register_extra_marketplaces(settings)
    assert lines == ['Marketplace "team" is not in the allowed marketplace list']
    assert "team" not in marketplace.list_marketplaces()


# --- the project trust rule -------------------------------------------------

def test_an_untrusted_project_entry_is_not_registered(settings):
    from ziro.core import trust
    from ziro.plugins import marketplace
    assert marketplace.register_extra_marketplaces(settings) == ["added marketplace team"]
    assert "proj" not in marketplace.list_marketplaces()
    trust.record_trust(settings)
    assert marketplace.register_extra_marketplaces(settings) == ["added marketplace proj"]
    assert marketplace.list_marketplaces()["proj"]["source"] == "https://git.corp.example/p.git"


# --- the declined file ------------------------------------------------------

def test_the_decline_is_written_to_the_prompts_file(settings, plugin_env):
    from ziro.plugins import marketplace
    marketplace.decline_extra_marketplaces(settings)
    path = plugin_env / "ziro" / "marketplace_prompts.json"
    assert json.loads(path.read_text(encoding="utf-8")) == {"declined": ["team"]}
    # a second session does not offer it again
    assert marketplace.session_start_notices(settings, interactive=True) == []


def test_a_declined_name_is_not_offered_again(settings):
    from ziro.plugins import marketplace
    marketplace.decline_extra_marketplaces(settings)
    assert marketplace.pending_extra_marketplaces(settings) == {}
    assert marketplace.register_extra_marketplaces(settings) == []


# --- the session start notices ----------------------------------------------

def test_a_policy_blocked_install_is_reported_at_session_start(settings):
    from ziro.plugins import installer, marketplace
    marketplace.add_marketplace("acme", "corp/acme")
    installer._save_ledger({"acme/tools": {"marketplace": "acme", "path": "/tmp/x"}})
    _write(settings.parent / "userhome" / ".claude" / "settings.json",
           {"blockedMarketplaces": [{"source": "github", "repo": "corp/acme"}]})
    lines = marketplace.session_start_notices(settings, interactive=False)
    assert lines == ['Marketplace "acme" is blocked by enterprise policy (acme/tools stays off)']


def test_the_notice_names_are_ascii_safe(settings):
    from ziro.plugins import marketplace
    _write(settings.parent / "userhome" / ".claude" / "settings.json",
           {"extraKnownMarketplaces": {"te\x01am\xc3\xa9": {"source": {"source": "github", "repo": "corp/team"}}}})
    lines = marketplace.session_start_notices(settings, interactive=True)
    assert len(lines) == 1
    assert "\x01" not in lines[0]
    assert lines[0].isascii()
    assert "Claude Code settings list marketplaces not registered in Ziro:" in lines[0]


def test_a_broken_extra_marketplace_entry_is_refused(settings):
    from ziro.plugins import marketplace
    _write(settings.parent / "userhome" / ".claude" / "settings.json",
           {"extraKnownMarketplaces": {"broken": {"source": {"source": "skills-dir"}}}})
    lines = marketplace.register_extra_marketplaces(settings)
    assert lines == ['marketplace "broken" has an unsupported source']
    assert "broken" not in marketplace.list_marketplaces()


def test_an_extra_marketplace_with_a_ref_is_registered_with_it(settings):
    from ziro.plugins import marketplace
    _write(settings.parent / "userhome" / ".claude" / "settings.json",
           {"extraKnownMarketplaces": {"team": {"source": {"source": "git",
                                                          "url": "https://git.corp.example/t.git",
                                                          "ref": "v1"}}}})
    assert marketplace.register_extra_marketplaces(settings) == ["added marketplace team"]
    rec = marketplace.list_marketplaces()["team"]
    assert rec["ref"] == "v1"
    assert rec["spec"]["source"] == "git"
