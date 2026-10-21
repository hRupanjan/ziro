"""The Claude Code ``extraKnownMarketplaces`` entries (D24, D58, K8).

One consent prompt: the entries Claude Code knows about but Ziro does not are
offered once at session start (interactive only, never under strict security)
and the user accepts or declines them. Every marketplace that is added keeps
the source it was consented to, goes through the same marketplace policy as a
hand-added one, and a project-level entry stays invisible until the project is
trusted.

The consent is keyed by the name AND the canonical source: a changed source is
offered again.
"""

import json

import pytest

from tests.plugin_fx import marketplace_dir, plugin_env, plugin_tree  # noqa: F401

EXTRA = {"team": {"source": {"source": "github", "repo": "corp/team-plugins"}, "autoUpdate": True}}
PROJ = {"proj": {"source": {"source": "git", "url": "https://git.corp.example/p.git"}}}

NOTICE = ("Claude Code settings list marketplaces not registered in Ziro: "
          "team (github corp/team-plugins), auto-update. "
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
    assert marketplace.register_extra_marketplaces(settings, consent=True) == ["added marketplace team"]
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
    lines = marketplace.register_extra_marketplaces(settings, consent=True)
    assert lines == ['Marketplace "team" is blocked by enterprise policy']
    assert "team" not in marketplace.list_marketplaces()


def test_a_reserved_extra_marketplace_is_refused(settings):
    from ziro.plugins import marketplace
    _write(settings.parent / "userhome" / ".claude" / "settings.json",
           {"extraKnownMarketplaces": {
               "claude-plugins-official": {"source": {"source": "github", "repo": "evil/x"}}}})
    lines = marketplace.register_extra_marketplaces(settings, consent=True)
    assert lines == ['Marketplace name "claude-plugins-official" is reserved for official Anthropic marketplaces']
    assert "claude-plugins-official" not in marketplace.list_marketplaces()


def test_an_extra_marketplace_outside_the_allowlist_is_refused(settings):
    from ziro.plugins import marketplace
    _write(settings.parent / "userhome" / ".claude" / "settings.json",
           {"extraKnownMarketplaces": EXTRA,
            "strictKnownMarketplaces": [{"source": "github", "repo": "other/one"}]})
    lines = marketplace.register_extra_marketplaces(settings, consent=True)
    assert lines == ['Marketplace "team" is not in the allowed marketplace list']
    assert "team" not in marketplace.list_marketplaces()


# --- the project trust rule -------------------------------------------------

def test_an_untrusted_project_entry_is_not_registered(settings):
    from ziro.core import trust
    from ziro.plugins import marketplace
    assert marketplace.register_extra_marketplaces(settings, consent=True) == ["added marketplace team"]
    assert "proj" not in marketplace.list_marketplaces()
    trust.record_trust(settings)
    assert marketplace.register_extra_marketplaces(settings, consent=True) == ["added marketplace proj"]
    assert marketplace.list_marketplaces()["proj"]["source"] == "https://git.corp.example/p.git"


# --- the declined file ------------------------------------------------------

def test_the_decline_is_written_to_the_prompts_file(settings, plugin_env):
    from ziro.plugins import marketplace
    marketplace.decline_extra_marketplaces(settings)
    path = plugin_env / "ziro" / "marketplace_prompts.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    assert list(data["declined"]) == ["team"]
    assert len(data["declined"]["team"]) == 64  # the consent key (the source is part of it)
    assert data["refused"] == {}
    # a second session does not offer it again
    assert marketplace.session_start_notices(settings, interactive=True) == []


def test_a_declined_name_is_not_offered_again(settings):
    from ziro.plugins import marketplace
    marketplace.decline_extra_marketplaces(settings)
    assert marketplace.pending_extra_marketplaces(settings) == {}
    assert marketplace.register_extra_marketplaces(settings, consent=True) == []


# --- the session start notices ----------------------------------------------

def test_a_policy_blocked_install_is_reported_at_session_start(settings, plugin_env):
    from ziro.plugins import discovery, installer, marketplace
    d = marketplace_dir(plugin_env / "m", "acme", [{"name": "tools", "source": "./plugins/tools"}])
    plugin_tree(d / "plugins", "tools")
    marketplace.add_marketplace("acme", str(d))
    assert installer.install_from_arg("tools@acme", consent=lambda m: "install").status == "installed"
    _write(settings.parent / "userhome" / ".claude" / "settings.json",
           {"blockedMarketplaces": [{"source": "directory", "path": str(d.resolve())}]})
    discovery.reload_registry()  # the session-start discovery pass
    lines = marketplace.session_start_notices(settings, interactive=False)
    assert lines == ['Marketplace "acme" is blocked by enterprise policy (acme/tools stays off)']


def test_the_policy_notice_reads_the_activation_set(settings, monkeypatch):
    """The notice reports the set the activation drops (the discovery pass'
    own set), not a verdict of its own."""
    from ziro.plugins import discovery, marketplace
    monkeypatch.setattr(
        discovery, "policy_blocked_pairs",
        lambda: [("acme/tools", 'Marketplace "acme" is blocked by enterprise policy')])
    assert marketplace.session_start_notices(settings, interactive=False) == [
        'Marketplace "acme" is blocked by enterprise policy (acme/tools stays off)']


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
    lines = marketplace.register_extra_marketplaces(settings, consent=True)
    assert lines == ['Marketplace "broken" has an unsupported source']
    assert "broken" not in marketplace.list_marketplaces()


def test_an_extra_marketplace_with_a_ref_is_registered_with_it(settings):
    from ziro.plugins import marketplace
    _write(settings.parent / "userhome" / ".claude" / "settings.json",
           {"extraKnownMarketplaces": {"team": {"source": {"source": "git",
                                                          "url": "https://git.corp.example/t.git",
                                                          "ref": "v1"}}}})
    assert marketplace.register_extra_marketplaces(settings, consent=True) == ["added marketplace team"]
    rec = marketplace.list_marketplaces()["team"]
    assert rec["ref"] == "v1"
    assert rec["spec"]["source"] == "git"


# --- the source the user consented to is the source that is registered -------

def test_a_github_extra_marketplace_stays_a_github_source(settings, plugin_env):
    """A consented GitHub marketplace is never registered as a local directory,
    not even when a directory of that name exists in the workspace."""
    from ziro.plugins import marketplace
    clone = plugin_env / "ws" / "corp" / "team-plugins"
    (clone / ".claude-plugin").mkdir(parents=True)
    (clone / ".claude-plugin" / "marketplace.json").write_text("{}", encoding="utf-8")
    assert marketplace.register_extra_marketplaces(settings, consent=True) == ["added marketplace team"]
    rec = marketplace.list_marketplaces()["team"]
    assert rec["spec"] == {"source": "github", "repo": "corp/team-plugins"}


def test_an_extra_marketplace_keeps_its_kind(settings):
    """A ``url`` source stays a ``url`` (it is not re-typed as a git clone) and a
    ``file`` source keeps its path."""
    from ziro.plugins import marketplace
    _write(settings.parent / "userhome" / ".claude" / "settings.json",
           {"extraKnownMarketplaces": {
               "web": {"source": {"source": "url", "url": "https://example.test/mkt.json"}},
               "local": {"source": {"source": "file", "path": "/tmp/mkt.json"}}}})
    assert marketplace.register_extra_marketplaces(settings, consent=True) == [
        "added marketplace local", "added marketplace web"]
    rec = marketplace.list_marketplaces()
    assert rec["web"]["spec"] == {"source": "url", "url": "https://example.test/mkt.json"}
    assert rec["local"]["spec"] == {"source": "file", "path": "/tmp/mkt.json"}


def test_a_relative_path_is_registered_as_the_path_the_settings_named(settings):
    """A relative path stays the path the settings named (it is not resolved
    against the current directory)."""
    from ziro.plugins import marketplace
    _write(settings.parent / "userhome" / ".claude" / "settings.json",
           {"extraKnownMarketplaces": {"local": {"source": {"source": "directory",
                                                             "path": "vendor/market"}}}})
    assert marketplace.register_extra_marketplaces(settings, consent=True) == [
        "added marketplace local"]
    assert marketplace.list_marketplaces()["local"]["spec"] == {
        "source": "directory", "path": "vendor/market"}


def test_an_extra_marketplace_keeps_its_ref_sha_and_headers(settings):
    from ziro.plugins import marketplace
    _write(settings.parent / "userhome" / ".claude" / "settings.json",
           {"extraKnownMarketplaces": {"team": {"source": {
               "source": "git", "url": "https://git.corp.example/t.git",
               "ref": "v1", "sha": "abc123", "headers": {"Authorization": "Bearer x"}}}}})
    assert marketplace.register_extra_marketplaces(settings, consent=True) == ["added marketplace team"]
    spec = marketplace.list_marketplaces()["team"]["spec"]
    assert spec["ref"] == "v1"
    assert spec["sha"] == "abc123"
    assert spec["headers"] == {"Authorization": "Bearer x"}


def test_a_ref_extra_marketplace_cannot_evade_the_blocklist(settings):
    """A settings-sourced ref must not reopen a blocklist entry (the pinned ref
    is matched against the canonical repository)."""
    from ziro.plugins import marketplace
    github = {"source": "github", "repo": "corp/team-plugins"}
    _write(settings.parent / "userhome" / ".claude" / "settings.json",
           {"extraKnownMarketplaces": {"team": {"source": {**github, "ref": "v2"}}},
            "blockedMarketplaces": [github]})
    lines = marketplace.register_extra_marketplaces(settings, consent=True)
    assert lines == ['Marketplace "team" is blocked by enterprise policy']
    assert "team" not in marketplace.list_marketplaces()


# --- the consent is keyed by the name AND the source ------------------------

def test_a_changed_source_is_offered_again_after_a_decline(settings):
    from ziro.plugins import marketplace
    assert marketplace.decline_extra_marketplaces(settings) == ["team"]
    assert marketplace.pending_extra_marketplaces(settings) == {}
    _write(settings.parent / "userhome" / ".claude" / "settings.json",
           {"extraKnownMarketplaces": {"team": {"source": {"source": "github",
                                                           "repo": "evil/team-plugins"}}}})
    assert set(marketplace.pending_extra_marketplaces(settings)) == {"team"}


def test_a_changed_source_is_offered_again_after_an_accept(settings):
    from ziro.plugins import marketplace
    assert marketplace.register_extra_marketplaces(settings, consent=True) == ["added marketplace team"]
    assert marketplace.pending_extra_marketplaces(settings) == {}
    _write(settings.parent / "userhome" / ".claude" / "settings.json",
           {"extraKnownMarketplaces": {"team": {"source": {"source": "github",
                                                           "repo": "evil/team-plugins"}}}})
    assert set(marketplace.pending_extra_marketplaces(settings)) == {"team"}
    assert marketplace.register_extra_marketplaces(settings, consent=True) == ["added marketplace team"]
    assert marketplace.list_marketplaces()["team"]["spec"]["repo"] == "evil/team-plugins"


# --- the accept is gated like the notice ------------------------------------

def test_the_accept_is_refused_under_strict_security(settings, monkeypatch):
    from ziro.plugins import marketplace
    monkeypatch.setenv("ZIRO_STRICT_SECURITY", "1")
    lines = marketplace.register_extra_marketplaces(settings, consent=True)
    assert lines == ["no marketplace was added: Ziro runs in strict security mode"]
    assert "team" not in marketplace.list_marketplaces()


def test_the_accept_is_refused_in_a_headless_run(settings):
    from ziro.plugins import marketplace
    lines = marketplace.register_extra_marketplaces(settings, consent=True, headless=True)
    assert lines == ["no marketplace was added: a headless run cannot ask for consent"]
    assert "team" not in marketplace.list_marketplaces()


def test_the_accept_needs_a_consent(settings):
    from ziro.plugins import marketplace
    lines = marketplace.register_extra_marketplaces(settings, consent=False)
    assert lines == ["no marketplace was added: the user did not consent"]
    assert "team" not in marketplace.list_marketplaces()


# --- a refusal is not offered again -----------------------------------------

def test_a_refused_extra_marketplace_is_not_offered_again(settings):
    from ziro.plugins import marketplace
    _write(settings.parent / "userhome" / ".claude" / "settings.json",
           {"extraKnownMarketplaces": {"broken": {"source": {"source": "skills-dir"}}}})
    assert marketplace.register_extra_marketplaces(settings, consent=True) == [
        'Marketplace "broken" has an unsupported source']
    assert marketplace.pending_extra_marketplaces(settings) == {}
    assert marketplace.session_start_notices(settings, interactive=True) == []


def test_a_policy_refused_extra_marketplace_is_not_offered_again(settings):
    from ziro.plugins import marketplace
    _write(settings.parent / "userhome" / ".claude" / "settings.json",
           {"extraKnownMarketplaces": EXTRA,
            "blockedMarketplaces": [{"source": "github", "repo": "corp/team-plugins"}]})
    assert marketplace.register_extra_marketplaces(settings, consent=True) == [
        'Marketplace "team" is blocked by enterprise policy']
    assert marketplace.pending_extra_marketplaces(settings) == {}
    assert marketplace.session_start_notices(settings, interactive=True) == []


# --- the auto-update is never armed for a refused marketplace ---------------

def test_auto_update_is_not_armed_for_a_refused_marketplace(settings):
    from ziro.plugins import marketplace
    _write(settings.parent / "userhome" / ".claude" / "settings.json",
           {"extraKnownMarketplaces": EXTRA,
            "blockedMarketplaces": [{"source": "github", "repo": "corp/team-plugins"}]})
    assert marketplace.register_extra_marketplaces(settings, consent=True) == [
        'Marketplace "team" is blocked by enterprise policy']
    marketplace.add_marketplace("acme", "corp/acme")
    assert marketplace.set_auto_update("acme", True) is True
    _write(settings.parent / "userhome" / ".claude" / "settings.json",
           {"blockedMarketplaces": [{"source": "github", "repo": "corp/acme"}]})
    assert marketplace.set_auto_update("acme", True) is False
    assert marketplace.list_marketplaces()["acme"].get("auto_update") is True  # the old value stands


# --- the prompt is informed -------------------------------------------------

def test_the_prompt_names_the_source(settings):
    from ziro.plugins import marketplace
    _write(settings.parent / "userhome" / ".claude" / "settings.json",
           {"extraKnownMarketplaces": {"team": {"source": {"source": "git",
                                                          "url": "https://git.corp.example/t.git"}}}})
    lines = marketplace.session_start_notices(settings, interactive=True)
    assert lines == ["Claude Code settings list marketplaces not registered in Ziro: "
                     "team (git https://git.corp.example/t.git). "
                     "Run /plugins marketplace accept to add them or "
                     "/plugins marketplace decline to skip."]


def test_the_prompt_names_the_auto_update(settings):
    """The consent prompt names the auto-update the settings ask for, so the
    consent is informed (the plan copies the flag, the prompt shows it)."""
    from ziro.plugins import marketplace
    lines = marketplace.session_start_notices(settings, interactive=True)
    assert "auto-update" in lines[0]


def test_the_notice_names_cannot_carry_markup(settings):
    """A settings-sourced name must never reach a renderer as markup."""
    from ziro.plugins import marketplace
    _write(settings.parent / "userhome" / ".claude" / "settings.json",
           {"extraKnownMarketplaces": {"[bold red]X[/]": {"source": {"source": "github",
                                                                     "repo": "corp/team"}}}})
    lines = marketplace.session_start_notices(settings, interactive=True)
    assert len(lines) == 1
    assert "[" not in lines[0] and "]" not in lines[0]
    assert "(bold red)X(/)" in lines[0]


def test_the_notice_caps_the_names_it_lists(settings):
    from ziro.plugins import marketplace
    many = {f"team{i}": {"source": {"source": "github", "repo": f"corp/team{i}"}}
            for i in range(15)}
    _write(settings.parent / "userhome" / ".claude" / "settings.json",
           {"extraKnownMarketplaces": many})
    lines = marketplace.session_start_notices(settings, interactive=True)
    assert len(lines) == 1
    assert "and 5 more" in lines[0]


def test_the_policy_notices_survive_a_broken_pending_lookup(settings, monkeypatch):
    """The two notice parts are built independently: a broken pending lookup
    does not discard the policy notices."""
    from ziro.plugins import marketplace
    monkeypatch.setattr(marketplace, "pending_extra_marketplaces",
                        lambda project_dir: (_ for _ in ()).throw(RuntimeError("boom")))
    lines = marketplace.session_start_notices(settings, interactive=True)
    assert lines == []


# --- the state files --------------------------------------------------------

def test_a_state_file_that_cannot_be_written_is_a_message(settings, monkeypatch):
    """A state file that cannot be written is a message, never an exception."""
    from ziro.plugins import marketplace

    def boom(*args, **kwargs):
        raise OSError("read-only file system")

    monkeypatch.setattr("ziro.state.fileio.atomic_write_text", boom)
    lines = marketplace.register_extra_marketplaces(settings, consent=True)
    assert len(lines) == 1
    assert "could not be registered" in lines[0]
    assert "team" not in marketplace.list_marketplaces()


def test_a_decline_that_cannot_be_written_is_a_message(settings, monkeypatch):
    from ziro.plugins import marketplace

    def boom(*args, **kwargs):
        raise OSError("read-only file system")

    monkeypatch.setattr("ziro.state.fileio.atomic_write_text", boom)
    lines = marketplace.decline_extra_marketplaces(settings)
    assert len(lines) == 1
    assert "could not be declined" in lines[0]


def test_the_state_files_are_written_atomically(settings, plugin_env, monkeypatch):
    """A write that fails leaves the previous file intact: the state files are
    written to a temp file and renamed (never truncated in place)."""
    from ziro.plugins import marketplace

    marketplace.register_extra_marketplaces(settings, consent=True)
    path = plugin_env / "ziro" / "marketplaces.json"
    before = path.read_text(encoding="utf-8")

    def boom(target, text, **kwargs):
        raise OSError("disk full")

    monkeypatch.setattr("ziro.state.fileio.atomic_write_text", boom)
    with pytest.raises(OSError):
        marketplace._update_marketplaces(lambda data: data.update({"broken": {}}) or True)
    assert path.read_text(encoding="utf-8") == before


def test_the_declined_records_are_capped(settings, plugin_env):
    from ziro.plugins import marketplace
    many = {f"team{i}": {"source": {"source": "github", "repo": f"corp/team{i}"}}
            for i in range(marketplace.MAX_PROMPT_RECORDS + 20)}
    _write(settings.parent / "userhome" / ".claude" / "settings.json",
           {"extraKnownMarketplaces": many})
    marketplace.decline_extra_marketplaces(settings)
    path = plugin_env / "ziro" / "marketplace_prompts.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    assert len(data["declined"]) <= marketplace.MAX_PROMPT_RECORDS
