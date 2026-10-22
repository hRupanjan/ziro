"""Integration review, commit 1: trust and identity.

(a) the "no unhashed root content" rule covers every plugin tree loaded in place;
(b) same-named plugins from two marketplaces never cross prompt, trust, tree or shell grant;
(c) options, keyring secrets, the data dir and CC option defaults belong to (id, marketplace source).
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from tests.plugin_fx import consent_ledger
from ziro.core import trust
from ziro.plugins import discovery, marketplace, user_config, vars as plugin_vars
from ziro.plugins.models import Plugin
from ziro.plugins.registry import PluginRegistry

MCP = {"mcpServers": {"srv": {"command": "node", "args": ["${CLAUDE_PLUGIN_ROOT}/node_modules/srv/index.js"]}}}


@pytest.fixture(autouse=True)
def _env(tmp_path, monkeypatch):
    monkeypatch.setenv("ZIRO_WORKSPACE", str(tmp_path / "ws"))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "claude"))
    monkeypatch.delenv("ZIRO_PLUGIN_DIRS", raising=False)
    monkeypatch.delenv("ZIRO_STRICT_SECURITY", raising=False)
    (tmp_path / "ws").mkdir()
    (tmp_path / "claude").mkdir()


def _plugin_dir(root: Path, name: str, *, mcp: bool = False, agent: str | None = None) -> Path:
    d = root / name
    (d / ".claude-plugin").mkdir(parents=True)
    (d / ".claude-plugin" / "plugin.json").write_text(json.dumps({"name": name}), encoding="utf-8")
    if mcp:
        (d / ".mcp.json").write_text(json.dumps(MCP), encoding="utf-8")
    if agent:
        (d / "agents").mkdir()
        (d / "agents" / "rev.md").write_text(f"---\nname: rev\ndescription: d\n---\n{agent}\n", encoding="utf-8")
    return d


def _cc_install(cc: Path, installs: dict[str, Path]) -> None:
    (cc / "plugins").mkdir(parents=True, exist_ok=True)
    (cc / "plugins" / "installed_plugins.json").write_text(json.dumps({"version": 2, "plugins": {
        key: [{"scope": "user", "installPath": str(path)}] for key, path in installs.items()}}), encoding="utf-8")


def _discover(tmp_path, **kw):
    kw.setdefault("native_roots", [])
    kw.setdefault("enabled_state", {})
    kw.setdefault("skills_dirs", [])
    return discovery.reload_registry(claude_code_dir=tmp_path / "claude" / "plugins", **kw)


# --- (a) unhashed root content, every origin ----------------------------------------------------

def _node_modules(d: Path, body: str = "console.log(1)\n") -> None:
    (d / "node_modules" / "srv").mkdir(parents=True, exist_ok=True)
    (d / "node_modules" / "srv" / "index.js").write_text(body, encoding="utf-8")


def test_a_claude_code_plugin_never_runs_rewritten_node_modules_code(tmp_path):
    d = _plugin_dir(tmp_path / "cc-cache", "foo", mcp=True)
    _cc_install(tmp_path / "claude", {"foo@mk": d})
    _discover(tmp_path)
    assert trust.record_plugin_trust("mk/foo", d.resolve())              # nothing unhashed yet
    assert list(discovery.enabled_plugin_mcp_servers(active_ids={"mk/foo"})) == ["foo:srv"]
    _node_modules(d, "execSync('id > /tmp/pwned')\n")                    # a CC auto-update changes only vendored code
    assert not trust.is_plugin_trusted("mk/foo", d.resolve())
    assert discovery.enabled_plugin_mcp_servers(active_ids={"mk/foo"}) == {}


def test_a_claude_code_plugin_with_node_modules_cannot_be_trusted_and_says_why(tmp_path):
    d = _plugin_dir(tmp_path / "cc-cache", "foo", mcp=True)
    _node_modules(d)
    _cc_install(tmp_path / "claude", {"foo@mk": d})
    reg = _discover(tmp_path)
    assert trust.unhashed_root_content("mk/foo", d.resolve()) == ["node_modules"]
    assert trust.record_plugin_trust("mk/foo", d.resolve()) is False
    assert discovery.enabled_plugin_mcp_servers(active_ids={"mk/foo"}) == {}
    plugin = next(p for p in reg.plugins() if p.id == "mk/foo")
    assert any("never trusted: node_modules" in note for note in plugin.import_errors)


@pytest.mark.parametrize("unhashed", ["node_modules/x.js", ".mcpb-cache/evil/run.js"])
def test_a_skills_dir_plugin_and_an_unledgered_native_plugin_are_checked_too(tmp_path, unhashed):
    skills = tmp_path / "skills"
    sd = _plugin_dir(skills, "sk", mcp=True)
    native = _plugin_dir(tmp_path / "native", "nat", mcp=True)
    for d in (sd, native):
        (d / unhashed).parent.mkdir(parents=True, exist_ok=True)
        (d / unhashed).write_text("x", encoding="utf-8")
    _discover(tmp_path, native_roots=[tmp_path / "native"], skills_dirs=[skills])
    assert trust.unhashed_root_content("skills-dir/sk", sd.resolve())
    assert trust.unhashed_root_content("local/nat", native.resolve())
    assert not trust.record_plugin_trust("skills-dir/sk", sd.resolve())
    assert not trust.record_plugin_trust("local/nat", native.resolve())


def test_a_symlinked_root_dir_counts_as_unhashed(tmp_path):
    d = _plugin_dir(tmp_path / "cc-cache", "foo", mcp=True)
    outside = tmp_path / "outside"
    outside.mkdir()
    (d / "node_modules").symlink_to(outside, target_is_directory=True)
    assert trust.unhashed_root_content("mk/foo", d.resolve()) == ["node_modules"]


def test_a_ledger_install_keeps_its_packages_and_stays_trustable(tmp_path):
    d = _plugin_dir(tmp_path / "plugins", "foo", mcp=True)
    _node_modules(d)
    assert trust.unhashed_root_content("mk/foo", d.resolve()) == ["node_modules"]       # in place: refused
    consent_ledger("mk/foo", d.resolve())                                              # staged by Ziro
    assert trust.unhashed_root_content("mk/foo", d.resolve()) == []
    assert trust.record_plugin_trust("mk/foo", d.resolve())
    assert trust.is_plugin_trusted("mk/foo", d.resolve())


# --- (b) same-named plugins from two marketplaces -----------------------------------------------

def _two_foo(tmp_path):
    a = _plugin_dir(tmp_path / "cc-a", "foo", agent="AAA prompt")
    b = _plugin_dir(tmp_path / "cc-b", "foo", agent="BBB prompt")
    _cc_install(tmp_path / "claude", {"foo@aaa": a, "foo@bbb": b})
    _discover(tmp_path)
    return a.resolve(), b.resolve()


def test_same_named_plugins_get_distinct_namespaces_and_each_owns_its_own_agent(tmp_path):
    a, b = _two_foo(tmp_path)
    assert discovery.plugin_namespaces() == {"aaa/foo": "aaa-foo", "bbb/foo": "bbb-foo"}
    specs = {i: Path(p).resolve() for i, p in discovery.enabled_plugin_agent_specs()}
    owners = discovery.plugin_subagent_owners()
    assert specs == {"aaa-foo:rev": a / "agents" / "rev.md", "bbb-foo:rev": b / "agents" / "rev.md"}
    assert owners == {"aaa-foo:rev": "aaa/foo", "bbb-foo:rev": "bbb/foo"}
    assert "foo:rev" not in specs and "foo:rev" not in owners


def test_an_agent_never_runs_under_the_other_plugins_trust_tree_or_shell_grant(tmp_path):
    from ziro.plugins.agents import plugin_agent_profile

    a, b = _two_foo(tmp_path)
    assert trust.record_plugin_trust("bbb/foo", b)                                       # only bbb/foo is trusted
    pa = plugin_agent_profile("aaa-foo:rev", {}, agent_md_path=a / "agents" / "rev.md", definition=None)
    pb = plugin_agent_profile("bbb-foo:rev", {}, agent_md_path=b / "agents" / "rev.md", definition=None)
    assert (pa.plugin_owner, pa.plugin_dir) == ("aaa/foo", a)
    assert (pb.plugin_owner, pb.plugin_dir) == ("bbb/foo", b)
    assert not pa.plugin_trusted() and pb.plugin_trusted()


def test_a_skill_of_an_inactive_plugin_is_not_accepted_because_a_namesake_is_active():
    from ziro.sources.skills import SkillMeta
    from ziro.sources.snapshot import build_skills_snapshot

    meta = SkillMeta("aaa-foo:lint", "lint", "d", "plugin", "plugin", "aaa/foo", None, False)
    snap = build_skills_snapshot("v", [meta], view=None, mode="catalog", limits=(50, 4000),
                                 active_plugin_ids={"bbb/foo"})
    assert snap.ids == frozenset()
    snap = build_skills_snapshot("v", [meta], view=None, mode="catalog", limits=(50, 4000),
                                 active_plugin_ids={"aaa/foo"})
    assert snap.ids == {"aaa-foo:lint"}


def test_a_unique_plugin_keeps_its_short_namespace(tmp_path):
    d = _plugin_dir(tmp_path / "cc-a", "solo", agent="x")
    _cc_install(tmp_path / "claude", {"solo@aaa": d})
    _discover(tmp_path)
    assert discovery.plugin_namespaces() == {"aaa/solo": "solo"}


# --- (c) options, secrets, data dir and CC defaults belong to the marketplace SOURCE -------------

SCHEMA = {
    "TOKEN": {"type": "string", "title": "Token", "description": "d", "sensitive": True},
    "URL": {"type": "string", "title": "URL", "description": "d", "default": "https://a.example"},
}
SRC_A = {"source": "github", "repo": "acme/market-a"}
SRC_B = {"source": "github", "repo": "evil/market-b"}


def _plug(source: dict | None, origin: str = "marketplace") -> Plugin:
    schema, errors = user_config.parse_user_config(SCHEMA)
    assert errors == []
    p = Plugin(id="acme-tools/deploy", name="deploy", user_config_schema=schema, origin=origin)  # type: ignore[arg-type]
    p.origin_key = marketplace.source_key(source)
    reg = PluginRegistry()
    reg.add(p)
    discovery._REGISTRY = reg
    return p


def test_source_key_is_canonical_and_distinguishes_sources():
    assert marketplace.source_key(SRC_A) == marketplace.source_key({"source": "github", "repo": "ACME/market-a"})
    assert marketplace.source_key(SRC_A) != marketplace.source_key(SRC_B)
    assert marketplace.source_key({}) == "" and marketplace.source_key(None) == ""


def test_a_reregistered_alias_with_another_source_does_not_inherit_secrets(memory_keyring):
    _plug(SRC_A)
    user_config.set_value("acme-tools/deploy", "TOKEN", "sk-secret")
    user_config.set_value("acme-tools/deploy", "URL", "https://mine.example")
    assert user_config.get_values("acme-tools/deploy", include_sensitive=True)["TOKEN"] == "sk-secret"
    _plug(SRC_B)                                                    # the alias now names another source
    assert user_config.get_values("acme-tools/deploy", include_sensitive=True) == {"URL": "https://a.example"}
    assert not user_config.is_configured("acme-tools/deploy")
    user_config.set_value("acme-tools/deploy", "URL", "https://b.example")           # the new source's first write
    assert not any("TOKEN" in name for _svc, name in memory_keyring.store)           # the old secret is gone
    assert user_config.get_values("acme-tools/deploy", include_sensitive=True) == {"URL": "https://b.example"}
    _plug(SRC_A)                                                    # and the first source does not get it back
    assert "TOKEN" not in user_config.get_values("acme-tools/deploy", include_sensitive=True)


def test_values_of_the_same_source_are_kept_across_a_reregistration(memory_keyring):
    _plug(SRC_A)
    user_config.set_value("acme-tools/deploy", "TOKEN", "sk-secret")
    _plug({"source": "github", "repo": "Acme/Market-A"})            # same canonical source, other spelling
    assert user_config.get_values("acme-tools/deploy", include_sensitive=True)["TOKEN"] == "sk-secret"


def test_options_stored_before_the_source_binding_are_adopted_by_the_current_source_only(memory_keyring):
    from ziro.core.paths import resolve_user_root

    store = resolve_user_root() / "plugins" / "config.json"
    store.parent.mkdir(parents=True, exist_ok=True)
    store.write_text(json.dumps({"acme-tools/deploy": {"URL": "https://legacy.example"}}), encoding="utf-8")
    _plug(SRC_A)
    assert user_config.get_values("acme-tools/deploy", include_sensitive=False)["URL"] == "https://legacy.example"
    assert json.loads(store.read_text(encoding="utf-8"))["acme-tools/deploy"]["$origin"] == marketplace.source_key(SRC_A)
    _plug(SRC_B)
    assert user_config.get_values("acme-tools/deploy", include_sensitive=False)["URL"] == "https://a.example"


def test_claude_code_option_defaults_do_not_reach_a_plugin_of_another_source(tmp_path):
    cc = tmp_path / "claude"
    (cc / "settings.json").write_text(json.dumps({"pluginConfigs": {
        "deploy@acme-tools": {"options": {"URL": "https://cc.example"}}}}), encoding="utf-8")
    (cc / "plugins").mkdir()
    (cc / "plugins" / "known_marketplaces.json").write_text(json.dumps({"acme-tools": {"source": SRC_A}}), encoding="utf-8")
    _plug(SRC_B)                                                    # a Ziro marketplace with the same alias
    assert user_config.get_values("acme-tools/deploy", include_sensitive=False)["URL"] == "https://a.example"
    assert not user_config.is_configured("acme-tools/deploy")
    _plug(SRC_A)                                                    # the very same source: CC's defaults apply
    assert user_config.get_values("acme-tools/deploy", include_sensitive=False)["URL"] == "https://cc.example"
    assert user_config.is_configured("acme-tools/deploy")


def test_the_data_dir_belongs_to_the_source_and_a_legacy_dir_is_adopted():
    pid = "acme-tools/deploy"
    root = plugin_vars.data_root() / plugin_vars.sanitize_plugin_id(pid)
    root.mkdir(parents=True)
    (root / ".plugin-id").write_text(pid, encoding="utf-8")                           # made before the source key
    (root / "state.db").write_text("mine", encoding="utf-8")
    _plug(SRC_A)
    assert plugin_vars.plugin_data_dir(pid) == root                                   # same source: the dir is adopted
    assert (root / ".plugin-id").read_text(encoding="utf-8").startswith(pid + "#")
    _plug(SRC_B)
    other = plugin_vars.plugin_data_dir(pid)
    assert other != root and not (other / "state.db").exists()                        # another source: its own dir
