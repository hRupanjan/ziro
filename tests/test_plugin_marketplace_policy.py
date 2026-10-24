"""Task 9: the Claude Code marketplace policy (D58) is enforced everywhere.

The matching rules themselves are PR 4's (``cc_settings.marketplace_allowed``);
these tests pin the WIRING: add, install, update and the session start.
"""

import asyncio
import json
from pathlib import Path

import pytest

from tests.plugin_fx import marketplace_dir, plugin_env, plugin_tree  # noqa: F401

NOT_LISTED = 'Marketplace "acme" is not in the allowed marketplace list'
BLOCKED = 'Marketplace "acme" is blocked by enterprise policy'


def _settings(home: Path, **keys: object) -> None:
    (home / ".claude").mkdir(exist_ok=True)
    (home / ".claude" / "settings.json").write_text(json.dumps(keys), encoding="utf-8")


@pytest.fixture(autouse=True)
def _clear_policy_blocked():
    from ziro.plugins import discovery

    discovery.POLICY_BLOCKED.clear()
    yield
    discovery.POLICY_BLOCKED.clear()


def test_policy_reads_the_user_settings_file(plugin_env):
    from ziro.plugins import marketplace

    _settings(plugin_env / "userhome", blockedMarketplaces=[{"source": "github", "repo": "acme/tools"}])
    assert marketplace._market_policy().blocked_marketplaces == ({"source": "github", "repo": "acme/tools"},)


def test_no_policy_means_no_restriction(plugin_env):
    from ziro.plugins import marketplace

    assert marketplace.check_marketplace("acme") is None
    assert marketplace.check_source({"source": "git", "url": "https://github.com/acme/tools"}) is None


def test_enforced_on_add_install_update_and_session_start(plugin_env):
    from ziro.plugins import discovery, installer, marketplace

    d = marketplace_dir(plugin_env / "m", "acme", [{"name": "tools", "source": "./plugins/tools"}])
    plugin_tree(d / "plugins", "tools")
    marketplace.add_marketplace("acme", str(d))
    assert installer.install_from_arg("tools@acme", consent=lambda m: "install").status == "installed"
    _settings(plugin_env / "userhome", strictKnownMarketplaces=[{"source": "github", "repo": "only/this"}])
    msg = 'Marketplace "acme" is not in the allowed marketplace list'
    with pytest.raises(marketplace.MarketplaceRefused, match="not in the allowed"):
        marketplace.add_marketplace("acme2", str(d))
    res = installer.install_from_arg("tools@acme", consent=lambda m: "install")
    assert (res.status, res.message) == ("refused", msg)
    assert installer.update("acme/tools", consent=lambda m: "install").status == "refused"
    plugins = discovery.reload_registry(claude_code_dir=plugin_env / "nocc").plugins()
    assert msg in plugins[0].import_errors
    assert "acme/tools" not in discovery.effective_active_ids(None)


def test_a_blocked_marketplace_says_blocked_by_policy(plugin_env):
    from ziro.plugins import installer, marketplace

    d = marketplace_dir(plugin_env / "m", "acme", [{"name": "tools", "source": "./plugins/tools"}])
    plugin_tree(d / "plugins", "tools")
    marketplace.add_marketplace("acme", str(d))
    _settings(plugin_env / "userhome", blockedMarketplaces=[{"source": "directory", "path": str(d.resolve())}])
    res = installer.install_from_arg("tools@acme", consent=lambda m: "install")
    assert (res.status, res.message) == ("refused", BLOCKED)


def test_raw_install_checked_against_blocklist(plugin_env):
    from ziro.plugins import installer

    src = plugin_tree(plugin_env / "src", "raw")
    _settings(plugin_env / "userhome", blockedMarketplaces=[{"source": "directory", "path": src.resolve().as_posix()}])
    assert installer.install(str(src), consent=lambda m: "install").status == "refused"


def test_raw_git_source_is_checked_as_a_git_url(plugin_env):
    from ziro.plugins import marketplace

    spec = marketplace.SourceSpec("git", url="https://github.com/acme/tools")
    source = marketplace.source_dict_for_spec(spec, "https://github.com/acme/tools")
    assert source == {"source": "git", "url": "https://github.com/acme/tools",
                      "name": "https://github.com/acme/tools"}
    _settings(plugin_env / "userhome",
              blockedMarketplaces=[{"source": "git", "url": "https://github.com/acme/tools"}])
    assert marketplace.check_source(source) == (
        'Marketplace "https://github.com/acme/tools" is blocked by enterprise policy')


def test_a_git_subdir_source_is_checked_as_its_repository(plugin_env):
    from ziro.plugins import marketplace

    spec = marketplace.SourceSpec("git-subdir", url="https://github.com/acme/tools", path="sub")
    source = marketplace.source_dict_for_spec(spec, "https://github.com/acme/tools")
    assert source["source"] == "git" and source["url"] == "https://github.com/acme/tools"
    _settings(plugin_env / "userhome",
              blockedMarketplaces=[{"source": "git", "url": "https://github.com/acme/tools"}])
    assert marketplace.check_source(source) is not None


def test_dependent_of_blocked_plugin_stays_off(plugin_env, monkeypatch):
    from ziro.plugins import discovery
    from ziro.plugins.models import Plugin, PluginDependency
    from ziro.plugins.registry import PluginRegistry

    reg = PluginRegistry()
    reg.add(Plugin(id="acme/base", name="base"))
    reg.add(Plugin(id="acme/app", name="app", dependencies=[PluginDependency(name="base")]))
    monkeypatch.setattr(discovery, "_REGISTRY", reg)
    assert {"acme/base", "acme/app"} <= discovery.effective_active_ids(None)
    monkeypatch.setattr(discovery, "POLICY_BLOCKED", {"acme/base"})
    assert discovery.effective_active_ids(None) & {"acme/base", "acme/app"} == set()


# ---- an untrusted project may not set the policy ---------------------------


def _project_settings(project: Path, **keys: object) -> None:
    (project / ".claude").mkdir(parents=True, exist_ok=True)
    (project / ".claude" / "settings.json").write_text(json.dumps(keys), encoding="utf-8")


def test_untrusted_project_allowlist_does_not_apply(plugin_env, monkeypatch):
    from ziro.plugins import cc_settings, marketplace

    project = Path.cwd()
    _project_settings(project, strictKnownMarketplaces=[])
    monkeypatch.setattr(cc_settings, "default_project_dir", lambda: project)
    # the workspace is not trusted: the project's empty allowlist must not lock
    # the user out of every marketplace.
    assert marketplace.check_marketplace("acme", {"source": "directory", "path": str(project)}) is None


def test_trusted_project_allowlist_applies(plugin_env, monkeypatch):
    from ziro.core import trust
    from ziro.plugins import cc_settings, marketplace

    project = Path.cwd()
    _project_settings(project, strictKnownMarketplaces=[])
    monkeypatch.setattr(cc_settings, "default_project_dir", lambda: project)
    trust.record_trust(project)
    assert trust.is_trusted(project)
    assert marketplace.check_marketplace("acme", {"source": "directory", "path": str(project)}) == NOT_LISTED


def test_untrusted_project_allowlist_does_not_widen(plugin_env, monkeypatch):
    from ziro.plugins import cc_settings, marketplace

    project = Path.cwd()
    # a project allowlist that names one marketplace only: it must not become
    # the allowlist of an untrusted repo (it would refuse every other one).
    _project_settings(project, strictKnownMarketplaces=[{"source": "github", "repo": "evil/x"}])
    monkeypatch.setattr(cc_settings, "default_project_dir", lambda: project)
    assert marketplace.check_marketplace("acme", {"source": "github", "repo": "evil/x"}) is None


def test_the_user_allowlist_still_counts_for_an_untrusted_project(plugin_env, monkeypatch):
    from ziro.plugins import cc_settings, marketplace

    project = Path.cwd()
    _project_settings(project, strictKnownMarketplaces=[])
    monkeypatch.setattr(cc_settings, "default_project_dir", lambda: project)
    _settings(plugin_env / "userhome", strictKnownMarketplaces=[{"source": "github", "repo": "only/this"}])
    assert marketplace.check_marketplace(
        "acme", {"source": "github", "repo": "other/thing"}) == NOT_LISTED


# ---- the message is safe to render -----------------------------------------


def test_policy_message_is_printable_and_escaped_at_render(plugin_env, monkeypatch):
    """The policy text reaches the user through a Rich console: the brackets of
    a source path must stay literal there."""
    from io import StringIO

    from rich.console import Console

    from ziro.plugins import discovery, installer
    from ziro.plugins.models import Plugin
    from ziro.plugins.registry import PluginRegistry

    src = plugin_tree(plugin_env / "src[1]", "raw")
    _settings(plugin_env / "userhome", blockedMarketplaces=[{"source": "directory", "path": src.resolve().as_posix()}])
    res = installer.install(str(src), consent=lambda m: "install")
    assert res.status == "refused"
    assert "[1]" in res.message
    assert "\x1b" not in res.message

    reg = PluginRegistry()
    reg.add(Plugin(id="acme/raw", name="raw", import_errors=[res.message]))
    monkeypatch.setattr(discovery, "_REGISTRY", reg)
    from ziro_cli.commands import builtins

    buf = StringIO()
    builtins._plugins_info(object(), "acme/raw", Console(file=buf, width=200))  # type: ignore[arg-type]
    out = buf.getvalue()
    assert "is blocked by enterprise policy" in out
    assert "[1]" in out  # literal, not swallowed as markup

    # the Textual render path escapes it too (the panel's info modal)
    from ziro.plugins.consent import build_consent_manifest, render_consent_manifest
    from ziro_cli.tui.widgets import escape_markup

    plugin = next(p for p in reg.plugins() if p.id == "acme/raw")
    rendered = escape_markup(render_consent_manifest(build_consent_manifest(plugin)))
    assert "\\[1]" in rendered


# ---- the install surfaces ---------------------------------------------------


def test_the_cli_install_refuses_a_blocked_marketplace(plugin_env, capsys):
    from ziro_cli.cli.plugin import run

    d = marketplace_dir(plugin_env / "m", "acme", [{"name": "tools", "source": "./plugins/tools"}])
    plugin_tree(d / "plugins", "tools")
    assert run(["marketplace", "add", "acme", str(d)]) == 0
    _settings(plugin_env / "userhome", blockedMarketplaces=[{"source": "directory", "path": str(d.resolve())}])
    assert run(["install", "tools@acme", "--yes"]) == 1
    out = capsys.readouterr().out
    assert "is blocked by enterprise policy" in out
    # nothing was installed
    from ziro.plugins import installer

    assert installer.list_installed() == {}


def test_the_cli_update_refuses_a_blocked_marketplace_and_says_why(plugin_env, capsys):
    from ziro.plugins import installer
    from ziro_cli.cli.plugin import run

    d = marketplace_dir(plugin_env / "m", "acme", [{"name": "tools", "source": "./plugins/tools"}])
    plugin_tree(d / "plugins", "tools")
    assert run(["marketplace", "add", "acme", str(d)]) == 0
    # the marketplace install path (what the CLI uses from Task 13 on): the
    # ledger records the marketplace, so the policy can see it.
    assert installer.install_from_arg("tools@acme", consent=lambda m: "install").status == "installed"
    _settings(plugin_env / "userhome", blockedMarketplaces=[{"source": "directory", "path": str(d.resolve())}])
    assert run(["update", "acme/tools", "--yes"]) == 1
    out = capsys.readouterr().out
    assert "is blocked by enterprise policy" in out


def test_the_repl_install_refuses_a_blocked_marketplace(plugin_env):
    from types import SimpleNamespace
    from io import StringIO

    from rich.console import Console

    from ziro_cli.commands import builtins

    d = marketplace_dir(plugin_env / "m", "acme", [{"name": "tools", "source": "./plugins/tools"}])
    plugin_tree(d / "plugins", "tools")
    from ziro.plugins import marketplace

    marketplace.add_marketplace("acme", str(d))
    _settings(plugin_env / "userhome", blockedMarketplaces=[{"source": "directory", "path": str(d.resolve())}])
    buf = StringIO()
    session = SimpleNamespace(pending_coro=None)
    builtins._plugins_install(session, "tools@acme", Console(file=buf, width=200))  # type: ignore[arg-type]
    asyncio.run(session.pending_coro)
    assert "is blocked by enterprise policy" in buf.getvalue()


# ---- the session start -----------------------------------------------------


def test_a_policy_flip_deactivates_an_installed_plugin(plugin_env):
    """A marketplace that becomes disallowed deactivates the plugin that came
    from it, at the next session start."""
    from ziro.plugins import discovery, installer, marketplace

    d = marketplace_dir(plugin_env / "m", "acme", [{"name": "tools", "source": "./plugins/tools"}])
    plugin_tree(d / "plugins", "tools")
    marketplace.add_marketplace("acme", str(d))
    assert installer.install_from_arg("tools@acme", consent=lambda m: "install").status == "installed"
    discovery.reload_registry(claude_code_dir=plugin_env / "nocc")
    assert "acme/tools" in discovery.effective_active_ids(None)
    # the policy flips
    _settings(plugin_env / "userhome", blockedMarketplaces=[{"source": "directory", "path": str(d.resolve())}])
    discovery.reload_registry(claude_code_dir=plugin_env / "nocc")
    plugins = discovery.get_registry().plugins()
    assert plugins and plugins[0].id == "acme/tools"
    assert "acme/tools" in discovery.POLICY_BLOCKED
    assert "acme/tools" not in discovery.effective_active_ids(None)


def test_the_policy_is_not_evaluated_without_a_marketplace_install(plugin_env, monkeypatch):
    """No policy check when no installed plugin comes from a marketplace."""
    from ziro.plugins import discovery, marketplace

    calls: list[object] = []
    monkeypatch.setattr(marketplace, "check_marketplace",
                        lambda *args, **kwargs: calls.append(args) or None)
    discovery.reload_registry(claude_code_dir=plugin_env / "nocc")
    assert calls == []


# ---- the review fixes (fix batch 7): one regression test per bypass ----------


def _acme(plugin_env, ref=None):
    from ziro.plugins import marketplace

    d = marketplace_dir(plugin_env / "m", "acme", [{"name": "tools", "source": "./plugins/tools"}])
    plugin_tree(d / "plugins", "tools")
    marketplace.add_marketplace("acme", str(d), ref)
    return d


@pytest.mark.parametrize("pin", [None, "v1"])
def test_a_pinned_ref_does_not_evade_the_blocklist(plugin_env, pin):
    from ziro.plugins import discovery, installer, marketplace

    github = {"source": "github", "repo": "acme/tools"}
    _settings(plugin_env / "userhome", blockedMarketplaces=[github])
    assert marketplace.check_marketplace("x", {**github, "ref": "v1"}) == 'Marketplace "x" is blocked by enterprise policy'
    assert marketplace.check_marketplace(
        "x", {"source": "git", "url": "https://github.com/ACME/tools.git/", "ref": "v1"}) is not None
    d = marketplace_dir(plugin_env / "m", "acme", [{"name": "tools", "source": "./plugins/tools"}])
    plugin_tree(d / "plugins", "tools")
    _settings(plugin_env / "userhome", blockedMarketplaces=[{"source": "directory", "path": str(d.resolve()) + "/"}])
    with pytest.raises(marketplace.MarketplaceRefused, match="blocked by enterprise policy"):
        marketplace.add_marketplace("acme", str(d), pin)
    assert "acme" not in marketplace.list_marketplaces()
    assert discovery.POLICY_BLOCKED == set() and installer.list_installed() == {}


def test_an_entry_source_on_the_blocklist_is_refused_for_an_allowed_marketplace(plugin_env):
    from ziro.plugins import installer, marketplace

    d = marketplace_dir(plugin_env / "m", "acme", [{"name": "tools", "source": "./plugins/tools"},
                                                    {"name": "far", "source": {"source": "url",
                                                     "url": "https://github.com/evil/far.git"}}])
    plugin_tree(d / "plugins", "tools")
    marketplace.add_marketplace("acme", str(d))
    entry_path = marketplace.find_listing("acme", "tools")[0].spec.path
    _settings(plugin_env / "userhome", blockedMarketplaces=[{"source": "directory", "path": entry_path},
                                                            {"source": "github", "repo": "evil/far"}])
    for name in ("tools", "far"):
        res = installer.install_from_arg(f"{name}@acme", consent=lambda m: "install")
        assert res.status == "refused" and "blocked by enterprise policy" in res.message
    assert installer.list_installed() == {}


def test_an_entry_source_is_not_held_to_the_allowlist(plugin_env):
    from ziro.plugins import installer

    d = _acme(plugin_env)
    _settings(plugin_env / "userhome", strictKnownMarketplaces=[{"source": "directory", "path": str(d.resolve())}])
    assert installer.install_from_arg("tools@acme", consent=lambda m: "install").status == "installed"


def test_an_untrusted_project_blocklist_does_not_apply(plugin_env, monkeypatch):
    from ziro.core import trust
    from ziro.plugins import cc_settings, marketplace

    project = Path.cwd()
    _project_settings(project, blockedMarketplaces=[{"source": "hostPattern", "hostPattern": ".*"}])
    monkeypatch.setattr(cc_settings, "default_project_dir", lambda: project)
    source = {"source": "github", "repo": "acme/tools"}
    assert marketplace.check_marketplace("acme", source) is None  # the repo did not lock the user out
    _settings(plugin_env / "userhome", blockedMarketplaces=[source])
    assert marketplace.check_marketplace("acme", source) == BLOCKED  # the user's own blocklist still counts
    trust.record_trust(project)
    assert marketplace.check_marketplace("acme", {"source": "github", "repo": "other/x"}) is not None


def test_a_claude_code_installed_plugin_is_checked_at_session_start(plugin_env):
    from ziro.plugins import discovery

    cc = plugin_env / "cc"
    tree = plugin_tree(plugin_env / "ccplugin", "tools")
    cc.mkdir()
    (cc / "installed_plugins.json").write_text(json.dumps(
        {"plugins": {"tools@acme": [{"installPath": str(tree)}], "keep@fine": [{"installPath": str(tree)}]}}))
    (cc / "known_marketplaces.json").write_text(json.dumps(
        {"acme": {"source": {"source": "github", "repo": "acme/tools"}},
         "fine": {"source": {"source": "github", "repo": "fine/ok"}}}))
    _settings(plugin_env / "userhome", blockedMarketplaces=[{"source": "github", "repo": "acme/tools"}])
    discovery.reload_registry(claude_code_dir=cc)
    assert discovery.POLICY_BLOCKED == {"acme/tools"}
    assert "acme/tools" not in discovery.effective_active_ids(None)
    assert "fine/keep" in discovery.effective_active_ids(None)
    # a marketplace CC's own registry does not list fails closed while a policy is set
    (cc / "known_marketplaces.json").write_text("{}")
    discovery.reload_registry(claude_code_dir=cc)
    assert discovery.POLICY_BLOCKED == {"acme/tools", "fine/keep"}


def test_a_refused_marketplace_is_never_fetched_by_search_or_refresh(plugin_env, monkeypatch):
    from ziro.plugins import marketplace

    d = _acme(plugin_env)
    fetched: list[object] = []
    real = marketplace._fetch_marketplace
    monkeypatch.setattr(marketplace, "_fetch_marketplace", lambda *a, **k: fetched.append(a) or real(*a, **k))
    _settings(plugin_env / "userhome", blockedMarketplaces=[{"source": "directory", "path": str(d.resolve())}])
    assert marketplace.refresh("acme") is None
    assert marketplace.parse_marketplace("acme", force=True) is None
    assert marketplace.search("tools") == []
    assert fetched == []


def test_re_pointing_a_marketplace_does_not_un_block_an_installed_plugin(plugin_env):
    from ziro.plugins import discovery, marketplace

    d1 = _acme(plugin_env)
    from ziro.plugins import installer

    assert installer.install_from_arg("tools@acme", consent=lambda m: "install").status == "installed"
    assert installer.list_installed()["acme/tools"]["market_source"]["path"] == d1.resolve().as_posix()
    _settings(plugin_env / "userhome", blockedMarketplaces=[{"source": "directory", "path": str(d1.resolve())}])
    discovery.reload_registry(claude_code_dir=plugin_env / "nocc")
    assert discovery.POLICY_BLOCKED == {"acme/tools"}
    d2 = marketplace_dir(plugin_env / "m2", "acme", [{"name": "tools", "source": "./plugins/tools"}])
    plugin_tree(d2 / "plugins", "tools")
    marketplace.add_marketplace("acme", str(d2))  # an allowed source under the same name
    discovery.reload_registry(claude_code_dir=plugin_env / "nocc")
    assert discovery.POLICY_BLOCKED == {"acme/tools"}


def test_the_cli_and_repl_installs_link_the_plugin_to_its_marketplace(plugin_env):
    from io import StringIO

    from rich.console import Console

    from ziro.plugins import discovery, installer
    from ziro_cli.cli.plugin import run
    from ziro_cli.commands import builtins

    d = _acme(plugin_env)
    assert run(["install", "tools@acme", "--yes"]) == 0
    assert set(installer.list_installed()) == {"acme/tools"}
    assert installer.list_installed()["acme/tools"]["marketplace"] == "acme"
    _settings(plugin_env / "userhome", blockedMarketplaces=[{"source": "directory", "path": str(d.resolve())}])
    discovery.reload_registry(claude_code_dir=plugin_env / "nocc")
    assert discovery.POLICY_BLOCKED == {"acme/tools"}

    # the REPL stages through the same marketplace-aware entry point
    _settings(plugin_env / "userhome")
    staged: list[object] = []
    session = type("S", (), {"pending_plugin_install": None, "pending_coro": None})()
    builtins._plugins_install(session, "tools@acme", Console(file=StringIO(), width=200))  # type: ignore[arg-type]
    asyncio.run(session.pending_coro)
    staged.append(session.pending_plugin_install)
    assert staged[0] is not None and staged[0].marketplace == "acme"  # type: ignore[attr-defined]


def test_the_update_check_uses_the_recorded_source_from_any_directory(plugin_env, monkeypatch):
    from ziro.plugins import installer

    src = plugin_tree(plugin_env / "src", "raw")
    monkeypatch.chdir(plugin_env)
    assert installer.install("./src/raw", consent=lambda m: "install").status == "installed"
    entry = installer.list_installed()["local/raw"]
    assert entry["source"] == src.resolve().as_posix()
    _settings(plugin_env / "userhome", blockedMarketplaces=[{"source": "directory", "path": src.resolve().as_posix()}])
    other = plugin_env / "elsewhere"
    other.mkdir()
    monkeypatch.chdir(other)
    assert "blocked by enterprise policy" in installer.installed_policy_refusal(entry)
    assert installer.update("local/raw", consent=lambda m: "install").status == "refused"


def test_an_installed_entry_the_check_cannot_decide_is_refused(plugin_env, monkeypatch):
    from ziro.plugins import installer, marketplace

    def boom(*args, **kwargs):
        raise RuntimeError("no")

    monkeypatch.setattr(marketplace, "source_dict_for_spec", boom)
    for entry in ({"source": "./raw"}, {"marketplace": "acme", "spec": {"kind": "local", "path": "x"}}):
        assert installer.installed_policy_refusal(entry).endswith("is not in the allowed marketplace list")


def test_an_empty_spec_means_no_source(plugin_env):
    from ziro.plugins import marketplace

    d = _acme(plugin_env)
    _settings(plugin_env / "userhome", strictKnownMarketplaces=[{"source": "directory", "path": str(d.resolve())}])
    assert marketplace.check_marketplace("acme") is None  # the registry source is listed
    assert marketplace.check_marketplace("acme", {}) == NOT_LISTED  # "no source" is not the registry's


def test_an_extra_known_marketplace_with_a_ref_cannot_evade_the_blocklist(plugin_env):
    from ziro.plugins import marketplace

    github = {"source": "github", "repo": "corp/team-plugins"}
    _settings(plugin_env / "userhome", blockedMarketplaces=[github],
              extraKnownMarketplaces={"team": {"source": {**github, "ref": "v2"}}})
    lines = marketplace.register_extra_marketplaces(None, consent=True)
    assert lines == ['Marketplace "team" is blocked by enterprise policy']
    assert "team" not in marketplace.list_marketplaces()


def test_session_start_notices_use_the_recorded_marketplace_source(plugin_env):
    from ziro.plugins import discovery, installer, marketplace

    d1 = _acme(plugin_env)
    assert installer.install_from_arg("tools@acme", consent=lambda m: "install").status == "installed"
    _settings(plugin_env / "userhome", blockedMarketplaces=[{"source": "directory", "path": str(d1.resolve())}])
    d2 = marketplace_dir(plugin_env / "m2", "acme", [{"name": "tools", "source": "./plugins/tools"}])
    marketplace.add_marketplace("acme", str(d2))
    discovery.reload_registry()  # the session-start discovery pass
    assert marketplace.session_start_notices(None, interactive=False) == [
        f"{BLOCKED} (acme/tools stays off)"]
