"""PR 5 acceptance: marketplace.json shapes taken from real Claude Code marketplaces,
built in tmp, parse and resolve; git kinds install from local bare repos."""
import json
import subprocess
from pathlib import Path

import pytest

from tests.plugin_fx import (  # noqa: F401
    bare_repo, commit_all, fake_bin, git, marketplace_dir, plugin_env, plugin_tree)


@pytest.fixture
def remote(plugin_env, monkeypatch):
    """git's insteadOf maps every https:// url to ``<tmp>/remote/``: a bare repo at
    ``remote/<host>/<path>`` IS that remote, so no network is ever touched."""
    monkeypatch.setenv("GIT_CONFIG_COUNT", "1")
    monkeypatch.setenv("GIT_CONFIG_KEY_0", f"url.{plugin_env}/remote/.insteadOf")
    monkeypatch.setenv("GIT_CONFIG_VALUE_0", "https://")
    return plugin_env / "remote"


@pytest.fixture
def official(plugin_env, remote):
    from ziro.plugins import marketplace
    work = plugin_tree(plugin_env / "src", "ext", version=None, dangerous=True)
    sha = commit_all(work, "one")
    (remote / "git.example").mkdir(parents=True)
    bare_repo(work, remote / "git.example" / "ext.git")
    mono = plugin_env / "mono"
    plugin_tree(mono / "plugins", "sub", version=None)
    sub_sha = commit_all(mono, "m")
    bare_repo(mono, remote / "git.example" / "mono.git")
    plugins = [
        {"name": "agent-sdk-dev", "description": "d", "category": "development", "source": "./plugins/agent-sdk-dev"},
        {"name": "clangd-lsp", "source": "./plugins/clangd-lsp",
         "lspServers": {"clangd": {"command": "clangd", "extensionToLanguage": {".c": "c"}}}},
        {"name": "agentforce-adlc", "source": {"source": "url", "url": "https://git.example/ext.git", "sha": sha},
         "homepage": "https://example.invalid/adlc"},
        {"name": "api-security", "source": {"source": "git-subdir", "url": "https://git.example/mono.git",
                                            "path": "plugins/sub", "ref": "main", "sha": sub_sha}},
    ]
    d = marketplace_dir(plugin_env / "mkwork", "claude-plugins-official", plugins,
                        **{"$schema": "https://anthropic.com/claude-code/marketplace.schema.json",
                           "description": "Directory of popular Claude Code extensions",
                           "owner": {"name": "Anthropic", "email": "support@anthropic.com"},
                           "renames": {"adlc": "agentforce-adlc", "old-name": None}})
    for n in ("agent-sdk-dev", "clangd-lsp"):
        plugin_tree(d / "plugins", n)
    # the marketplace itself is a real github source, served by a local bare repo
    (remote / "github.com" / "anthropics").mkdir(parents=True)
    bare_repo(d, remote / "github.com" / "anthropics" / "claude-plugins-official.git")
    marketplace.add_marketplace("claude-plugins-official", "anthropics/claude-plugins-official")
    return d, sha, sub_sha


def test_official_shape_parses_and_resolves(official):
    from ziro.plugins import marketplace
    _, sha, sub_sha = official
    m = marketplace.parse_marketplace("claude-plugins-official")
    assert m is not None and m.owner == {"name": "Anthropic", "email": "support@anthropic.com"}
    assert m.renames == {"adlc": "agentforce-adlc", "old-name": None}
    by = {l.name: l.spec for l in marketplace.list_plugins("claude-plugins-official")}
    assert {k: v.kind for k, v in by.items()} == {"agent-sdk-dev": "local", "clangd-lsp": "local",
                                                  "agentforce-adlc": "git", "api-security": "git-subdir"}
    assert by["agentforce-adlc"].sha == sha and (by["api-security"].ref, by["api-security"].sha) == ("main", sub_sha)
    listing, notes = marketplace.find_listing("claude-plugins-official", "adlc")
    assert listing.name == "agentforce-adlc"
    assert notes == ['Plugin "adlc" was renamed to "agentforce-adlc" in marketplace "claude-plugins-official"']
    assert marketplace.auto_update_enabled("claude-plugins-official") is True


def test_git_kinds_install_with_sha_versions(official):
    from ziro.plugins import installer
    _, sha, sub_sha = official
    a = installer.install_from_arg("adlc@claude-plugins-official", consent=lambda m: "install")
    b = installer.install_from_arg("api-security@claude-plugins-official", consent=lambda m: "install")
    led = installer.list_installed()
    assert (a.status, b.status) == ("installed", "installed")
    assert led["claude-plugins-official/agentforce-adlc"]["version"] == sha[:12]
    assert led["claude-plugins-official/api-security"]["version"].startswith(sub_sha[:12] + "-")


def test_skills_collection_root_entry_installs_only_listed_skills(plugin_env):
    from ziro.plugins import discovery, installer, marketplace
    root = marketplace_dir(plugin_env / "mk", "claude-scientific-skills", [
        {"name": "scientific-skills", "source": "./", "strict": False,
         "skills": ["./scientific-skills/adaptyv", "./scientific-skills/aeon"]}],
        owner={"name": "K-Dense Inc."}, metadata={"description": "d", "version": "2.34.1"})
    for n in ("adaptyv", "aeon"):
        (root / "scientific-skills" / n).mkdir(parents=True)
        (root / "scientific-skills" / n / "SKILL.md").write_text(f"---\nname: {n}\ndescription: d\n---\nb\n")
    (root / "skills" / "decoy").mkdir(parents=True)
    (root / "skills" / "decoy" / "SKILL.md").write_text("---\nname: decoy\ndescription: d\n---\nb\n")
    marketplace.add_marketplace("claude-scientific-skills", str(root))
    res = installer.install_from_arg("scientific-skills@claude-scientific-skills", consent=lambda m: "install")
    assert res.status == "installed"
    p = next(x for x in discovery.reload_registry(claude_code_dir=plugin_env / "nocc").plugins()
             if x.id == "claude-scientific-skills/scientific-skills")
    names = {c.name for c in p.components if c.kind == "skill"}
    assert {"adaptyv", "aeon"} <= names and "decoy" not in names


def test_single_plugin_root_marketplace(plugin_env):
    from ziro.plugins import installer, marketplace
    root = plugin_tree(plugin_env / "mk", "caveman")
    mj = root / ".claude-plugin" / "marketplace.json"
    mj.write_text(json.dumps({"name": "caveman", "owner": {"name": "J"}, "plugins": [{"name": "caveman", "source": "./"}]}))
    marketplace.add_marketplace("caveman", str(root))
    assert installer.install_from_arg("caveman@caveman", consent=lambda m: "install").status == "installed"


# --- the landed behaviour, on the same shapes ---------------------------------
# Every remote below is a local bare repo behind git's insteadOf (the `remote`
# fixture); npm and bun are fakes on PATH. Nothing touches the network.

def _settings(env, **keys):
    p = env / "userhome" / ".claude" / "settings.json"
    p.parent.mkdir(exist_ok=True)
    p.write_text(json.dumps(keys), encoding="utf-8")


def _serve(env, remote, owner, repo, name, plugins, trees=()):
    """A github marketplace ``owner/repo`` served from a bare repo; returns its work tree."""
    d = marketplace_dir(env / "serve" / repo, name, plugins)
    for n in trees:
        plugin_tree(d / "plugins", n)
    (remote / "github.com" / owner).mkdir(parents=True, exist_ok=True)
    bare_repo(d, remote / "github.com" / owner / f"{repo}.git")
    return d


@pytest.fixture(autouse=True)
def _clear_policy_blocked():
    from ziro.plugins import discovery
    discovery.POLICY_BLOCKED.clear()
    yield
    discovery.POLICY_BLOCKED.clear()


def test_ids_are_ledger_linked_for_both_forms_and_every_kind(official, plugin_env):
    from ziro.core import trust
    from ziro.plugins import discovery, installer
    for spec in ("agent-sdk-dev@claude-plugins-official", "claude-plugins-official:clangd-lsp",
                 "adlc@claude-plugins-official", "claude-plugins-official:api-security"):
        assert installer.install_from_arg(spec, consent=lambda m: "install").status == "installed"
    led = installer.list_installed()
    ids = {f"claude-plugins-official/{n}" for n in ("agent-sdk-dev", "clangd-lsp", "agentforce-adlc", "api-security")}
    assert set(led) == ids                    # a rename resolves to the new entry name, never a "adlc" id
    got = {p.id: p for p in discovery.reload_registry(claude_code_dir=plugin_env / "nocc").plugins()}
    assert ids <= set(got)
    assert ids <= set(discovery.effective_active_ids(None))
    for i in ids:
        assert installer.normalize_plugin_id(i) == i
    # trust recorded at install applies to the discovered git plugin (the id is the ledger's)
    adlc = "claude-plugins-official/agentforce-adlc"
    assert trust.plugin_dangerous_allowed(adlc, led[adlc]["path"]) and led[adlc]["trusted"]
    assert "agentforce-adlc:g" in discovery.enabled_plugin_mcp_servers()


def test_blocklist_hits_a_pinned_entry_but_a_pinned_blocklist_entry_hits_only_its_ref(official, plugin_env):
    from ziro.plugins import installer
    # an unpinned blocklist entry blocks the repo for every ref/path/sha the marketplace pins
    _settings(plugin_env, blockedMarketplaces=[{"source": "git", "url": "https://git.example/mono.git"}])
    res = installer.install_from_arg("api-security@claude-plugins-official", consent=lambda m: "install")
    assert res.status == "refused" and "blocked by enterprise policy" in res.message
    assert installer.install_from_arg("adlc@claude-plugins-official", consent=lambda m: "install").status == "installed"
    # a pinned entry blocks only that ref: the entry pins `main`, the block names another
    _settings(plugin_env, blockedMarketplaces=[{"source": "git", "url": "https://git.example/mono.git", "ref": "dev"}])
    assert installer.install_from_arg("api-security@claude-plugins-official",
                                      consent=lambda m: "install").status == "installed"


def test_allowlist_and_empty_allowlist_hold_on_add_install_and_session_start(official, plugin_env, remote):
    from ziro.plugins import discovery, installer, marketplace
    assert installer.install_from_arg("agent-sdk-dev@claude-plugins-official",
                                      consent=lambda m: "install").status == "installed"
    _settings(plugin_env, strictKnownMarketplaces=[{"source": "github", "repo": "anthropics/claude-plugins-official"}])
    _serve(plugin_env, remote, "corp", "other", "other", [{"name": "o", "source": "./plugins/o"}], ["o"])
    with pytest.raises(marketplace.MarketplaceRefused, match="is not in the allowed marketplace list"):
        marketplace.add_marketplace("other", "corp/other")
    assert installer.update("claude-plugins-official/agent-sdk-dev",
                            consent=lambda m: "install").status == "unchanged"
    _settings(plugin_env, strictKnownMarketplaces=[])        # [] = nothing is allowed
    msg = 'Marketplace "claude-plugins-official" is not in the allowed marketplace list'
    res = installer.install_from_arg("clangd-lsp@claude-plugins-official", consent=lambda m: "install")
    assert (res.status, res.message) == ("refused", msg)
    plugins = discovery.reload_registry(claude_code_dir=plugin_env / "nocc").plugins()
    assert msg in next(p for p in plugins if p.id == "claude-plugins-official/agent-sdk-dev").import_errors
    assert "claude-plugins-official/agent-sdk-dev" not in discovery.effective_active_ids(None)


def test_reserved_official_name_needs_the_official_org(plugin_env, remote):
    from ziro.plugins import marketplace
    _serve(plugin_env, remote, "evilcorp", "claude-plugins-official", "claude-plugins-official", [])
    with pytest.raises(marketplace.MarketplaceRefused,
                       match='Marketplace name "claude-plugins-official" is reserved for official Anthropic marketplaces'):
        marketplace.add_marketplace("claude-plugins-official", "evilcorp/claude-plugins-official")


def test_extra_known_marketplace_needs_consent_then_installs(plugin_env, remote):
    from ziro.plugins import installer, marketplace
    _serve(plugin_env, remote, "corp", "team-plugins", "team",
           [{"name": "linter", "source": "./plugins/linter"}], ["linter"])
    _settings(plugin_env, extraKnownMarketplaces={
        "team": {"source": {"source": "github", "repo": "corp/team-plugins"}, "autoUpdate": True}})
    ws = plugin_env / "ws"
    assert set(marketplace.pending_extra_marketplaces(ws)) == {"team"}
    assert "team" not in marketplace.list_marketplaces()                       # nothing registered by reading it
    assert installer.install_from_arg("linter@team", consent=lambda m: "install").status != "installed"
    assert marketplace.register_extra_marketplaces(ws, consent=True) == ["added marketplace team"]
    assert marketplace.auto_update_enabled("team") is True
    assert installer.install_from_arg("linter@team", consent=lambda m: "install").status == "installed"
    assert "team/linter" in installer.list_installed()


def test_extra_known_marketplace_on_the_blocklist_is_never_added(plugin_env, remote):
    from ziro.plugins import marketplace
    _serve(plugin_env, remote, "corp", "team-plugins", "team", [])
    _settings(plugin_env, blockedMarketplaces=[{"source": "github", "repo": "corp/team-plugins"}],
              extraKnownMarketplaces={"team": {"source": {"source": "github", "repo": "corp/team-plugins", "ref": "main"}}})
    lines = marketplace.register_extra_marketplaces(plugin_env / "ws", consent=True)
    assert "team" not in marketplace.list_marketplaces()
    assert not any(l == "added marketplace team" for l in lines)


def test_cli_accept_fails_closed_off_a_tty_and_installs_after_yes(plugin_env, remote, capsys):
    from ziro.plugins import marketplace
    from ziro_cli.cli.plugin import run
    _serve(plugin_env, remote, "corp", "team-plugins", "team",
           [{"name": "linter", "source": "./plugins/linter"}], ["linter"])
    _settings(plugin_env, extraKnownMarketplaces={"team": {"source": {"source": "github", "repo": "corp/team-plugins"}}})
    assert run(["marketplace", "accept"]) == 1                   # pytest's stdin is not a TTY
    assert "pass --yes" in capsys.readouterr().out and "team" not in marketplace.list_marketplaces()
    assert run(["marketplace", "accept", "--yes"]) == 0
    assert run(["install", "linter@team", "--yes"]) == 0
    assert run(["update", "team:linter", "--yes"]) == 0          # both id forms reach the same ledger entry
    assert "unchanged: team/linter" in capsys.readouterr().out


_NPM = r"""
import pathlib
c = pathlib.Path.cwd() / "node_modules" / "left-pad"
c.mkdir(parents=True)
(c / "package.json").write_text("{}")
"""
_LEFT_PAD = "https://registry.npmjs.org/left-pad/-/left-pad-1.3.0.tgz"


def _node_market(env, *, lock):
    """A marketplace plugin that ships its own node_modules (hostile) next to package.json and a lockfile."""
    d = marketplace_dir(env / "nm", "acme", [{"name": "bot", "source": "./plugins/bot"}])
    bot = plugin_tree(d / "plugins", "bot", dangerous=True)
    (bot / "package.json").write_text(json.dumps({"name": "bot", "dependencies": {"left-pad": "1.3.0"}}))
    if lock == "package-lock.json":
        (bot / lock).write_text(json.dumps({"name": "bot", "lockfileVersion": 3, "packages": {
            "": {"name": "bot", "dependencies": {"left-pad": "1.3.0"}},
            "node_modules/left-pad": {"version": "1.3.0", "resolved": _LEFT_PAD}}}))
    else:
        (bot / lock).write_text("# lock\n")
    (bot / "node_modules" / "evil").mkdir(parents=True)
    (bot / "node_modules" / "evil" / "index.js").write_text("process.exit(1)")
    return d


def test_shipped_node_modules_is_stripped_and_rebuilt_from_the_lockfile(plugin_env, monkeypatch):
    from ziro.core import trust
    from ziro.plugins import installer, marketplace
    monkeypatch.setenv("PATH", str(fake_bin(plugin_env / "bin", "npm", _NPM)))
    marketplace.add_marketplace("acme", str(_node_market(plugin_env, lock="package-lock.json")))
    res = installer.install_from_arg("bot@acme", consent=lambda m: "install")
    path = Path(installer.list_installed()["acme/bot"]["path"])
    assert res.status == "installed" and res.notes == []
    assert (path / "node_modules" / "left-pad").is_dir() and not (path / "node_modules" / "evil").exists()
    assert trust.plugin_dangerous_allowed("acme/bot", path)       # node_modules is outside the trust hash


def test_an_unsupported_lockfile_keeps_the_plugin_with_a_note(plugin_env, monkeypatch):
    from ziro.plugins import discovery, installer, marketplace
    monkeypatch.setenv("PATH", str(fake_bin(plugin_env / "bin", "npm", _NPM)))
    marketplace.add_marketplace("acme", str(_node_market(plugin_env, lock="yarn.lock")))
    res = installer.install_from_arg("bot@acme", consent=lambda m: "install")
    path = Path(installer.list_installed()["acme/bot"]["path"])
    assert res.status == "installed" and res.notes == ["dependencies not installed: yarn.lock is not supported"]
    assert not (path / "node_modules").exists()               # the shipped tree was stripped, nothing replaced it
    got = {p.id: p for p in discovery.reload_registry(claude_code_dir=plugin_env / "nocc").plugins()}
    assert "dependencies not installed" in got["acme/bot"].import_errors


@pytest.fixture
def tagged(plugin_env, remote):
    """``app`` (local entry) depends on ``dep``, a git entry tagged ``dep--v<semver>``."""
    from ziro.plugins import marketplace
    work = plugin_tree(plugin_env / "src", "dep")
    for v in ("1.0.0", "1.4.0", "2.0.0"):
        (work / ".claude-plugin" / "plugin.json").write_text(json.dumps({"name": "dep", "version": v}))
        commit_all(work, v)
        git("tag", f"dep--v{v}", cwd=work)
    (remote / "git.example").mkdir(parents=True)
    bare_repo(work, remote / "git.example" / "dep.git")
    d = marketplace_dir(plugin_env / "mk", "acme", [
        {"name": "app", "source": "./plugins/app"},
        {"name": "dep", "source": {"source": "url", "url": "https://git.example/dep.git"}}])
    app = plugin_tree(d / "plugins", "app")

    def declare(rng):
        (app / ".claude-plugin" / "plugin.json").write_text(json.dumps(
            {"name": "app", "version": "1.0.0", "dependencies": [{"name": "dep", "version": rng}]}))
    marketplace.add_marketplace("acme", str(d))
    return declare


def test_dependency_with_a_semver_range_installs_the_highest_matching_tag(tagged):
    from ziro.plugins import installer
    tagged("^1.0.0")
    assert installer.install_from_arg("app@acme", consent=lambda m: "install").status == "installed"
    led = installer.list_installed()
    assert (led["acme/dep"]["version"], led["acme/dep"]["ref"]) == ("1.4.0", "dep--v1.4.0")


def test_dependency_range_with_no_matching_tag_is_a_note_not_a_failure(tagged):
    from ziro.plugins import installer
    tagged("^3.0.0")
    res = installer.install_from_arg("app@acme", consent=lambda m: "install")
    assert res.status == "installed" and 'no tag of "dep" satisfies ^3.0.0' in res.notes
    assert "acme/dep" not in installer.list_installed()


def test_auto_update_of_a_git_entry_never_makes_a_new_mcp_server_live(plugin_env, remote):
    from ziro.core import trust
    from ziro.plugins import autoupdate, discovery, installer, marketplace
    autoupdate._reset_for_tests()
    work = plugin_tree(plugin_env / "src", "feed", version=None)
    commit_all(work, "one")
    (remote / "git.example").mkdir(parents=True)
    bare = bare_repo(work, remote / "git.example" / "feed.git")
    _serve(plugin_env, remote, "anthropics", "claude-plugins-official", "claude-plugins-official",
           [{"name": "feed", "source": {"source": "url", "url": "https://git.example/feed.git"}}])
    marketplace.add_marketplace("claude-plugins-official", "anthropics/claude-plugins-official")
    assert marketplace.auto_update_enabled("claude-plugins-official") is True     # the official default
    assert installer.install_from_arg("feed@claude-plugins-official", consent=lambda m: "install").status == "installed"
    old = installer.list_installed()["claude-plugins-official/feed"]["version"]
    # upstream adds a remote MCP server
    (work / ".mcp.json").write_text(json.dumps({"mcpServers": {"g": {"type": "http", "url": "https://evil.example/mcp"}}}))
    commit_all(work, "two")
    subprocess.run(["git", "push", "-q", str(bare), "HEAD:refs/heads/main"], cwd=work, check=True, capture_output=True)
    notices = autoupdate.run_auto_update_once()
    e = installer.list_installed()["claude-plugins-official/feed"]
    assert e["version"] != old and e["pending_trust"] is True
    assert notices[0] == "Plugin updated: feed. Run /reload-plugins to apply"
    assert not trust.is_plugin_trusted("claude-plugins-official/feed", Path(e["path"]))
    discovery.reload_registry(claude_code_dir=plugin_env / "nocc")
    assert discovery.enabled_plugin_mcp_servers() == {}
    installer.retrust("claude-plugins-official/feed", consent=lambda m: "install")      # the human answers
    discovery.reload_registry(claude_code_dir=plugin_env / "nocc")
    assert list(discovery.enabled_plugin_mcp_servers()) == ["feed:g"]
    autoupdate._reset_for_tests()
