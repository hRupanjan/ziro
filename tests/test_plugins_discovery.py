"""F41: plugin disk discovery + enabled-state + cached registry.

Offline + filesystem-only. Builds minimal Claude-Code plugin dirs and a fake
`installed_plugins.json`, and drives discovery with injected roots so it never
touches the real `~/.claude` / `~/.ziro`. Import-light (no torch/graph).
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest


def _make_plugin(root: Path, name: str, *, version: str = "1.0.0", with_hook: bool = False) -> Path:
    d = root / name
    (d / ".claude-plugin").mkdir(parents=True)
    (d / ".claude-plugin" / "plugin.json").write_text(
        json.dumps({"name": name, "version": version, "description": f"{name} desc"}),
        encoding="utf-8",
    )
    (d / "skills" / "s1").mkdir(parents=True)
    (d / "skills" / "s1" / "SKILL.md").write_text(
        "---\nname: s1\ndescription: d\n---\nbody\n", encoding="utf-8"
    )
    if with_hook:
        (d / "hooks").mkdir()
        (d / "hooks" / "hooks.json").write_text(
            json.dumps({"hooks": {"PreToolUse": [
                {"matcher": "Bash", "hooks": [{"type": "command", "command": "echo hi"}]}]}}),
            encoding="utf-8",
        )
    return d


# --- enabled-state ledger ---------------------------------------------------

def test_enabled_state_roundtrip(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("ZIRO_HOME", str(tmp_path))
    from ziro.plugins import discovery

    assert discovery.load_enabled_state() == {}  # no file yet
    discovery.set_enabled("acme/foo", False)
    assert discovery.load_enabled_state() == {"acme/foo": False}
    discovery.set_enabled("acme/bar", True)
    state = discovery.load_enabled_state()
    assert state == {"acme/foo": False, "acme/bar": True}


def test_load_enabled_state_malformed_is_empty(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("ZIRO_HOME", str(tmp_path))
    from ziro.plugins import discovery

    (tmp_path / "plugins_state.json").write_text("{not json", encoding="utf-8")
    assert discovery.load_enabled_state() == {}  # never raises


# --- native discovery -------------------------------------------------------

def test_discover_native_plugin(tmp_path: Path):
    from ziro.plugins import discovery

    root = tmp_path / "plugins"
    _make_plugin(root, "foo", with_hook=True)
    plugins = discovery.discover_plugins(
        native_roots=[root], claude_code_dir=tmp_path / "nope", enabled_state={},
    )
    assert len(plugins) == 1
    p = plugins[0]
    assert p.id == "local/foo" and p.version == "1.0.0" and p.enabled is True
    kinds = {c.kind for c in p.components}
    assert "skill" in kinds and "hook" in kinds


def test_discover_applies_enabled_state(tmp_path: Path):
    from ziro.plugins import discovery

    root = tmp_path / "plugins"
    _make_plugin(root, "foo")
    plugins = discovery.discover_plugins(
        native_roots=[root], claude_code_dir=tmp_path / "nope",
        enabled_state={"local/foo": False},
    )
    assert plugins[0].enabled is False


def test_discover_skips_non_plugin_dirs(tmp_path: Path):
    from ziro.plugins import discovery

    root = tmp_path / "plugins"
    _make_plugin(root, "real")
    (root / "just-a-dir").mkdir()  # no plugin.json, no component dirs
    ids = [p.id for p in discovery.discover_plugins(
        native_roots=[root], claude_code_dir=tmp_path / "nope", enabled_state={})]
    assert ids == ["local/real"]


def test_discover_dedupes_most_specific_root_wins(tmp_path: Path):
    from ziro.plugins import discovery

    proj = tmp_path / "proj_plugins"
    user = tmp_path / "user_plugins"
    _make_plugin(proj, "foo", version="2.0.0")
    _make_plugin(user, "foo", version="1.0.0")
    plugins = discovery.discover_plugins(
        native_roots=[proj, user], claude_code_dir=tmp_path / "nope", enabled_state={})
    assert len(plugins) == 1
    assert plugins[0].version == "2.0.0"  # project layer shadows user layer


# --- Claude-Code installed_plugins.json -------------------------------------

def test_discover_claude_code_from_installed_json(tmp_path: Path):
    from ziro.plugins import discovery

    cc = tmp_path / "cc"
    cc.mkdir()
    installed_root = tmp_path / "installs"
    pdir = _make_plugin(installed_root, "reflexion")
    (cc / "installed_plugins.json").write_text(json.dumps({
        "version": 2,
        "plugins": {
            "reflexion@context-engineering-kit": [
                {"scope": "user", "installPath": str(pdir), "version": "1.1.4"}
            ]
        },
    }), encoding="utf-8")
    plugins = discovery.discover_plugins(
        native_roots=[], claude_code_dir=cc, enabled_state={})
    assert len(plugins) == 1
    assert plugins[0].id == "context-engineering-kit/reflexion"


def test_discover_claude_code_missing_file_non_fatal(tmp_path: Path):
    from ziro.plugins import discovery

    assert discovery.discover_plugins(
        native_roots=[], claude_code_dir=tmp_path / "no-cc", enabled_state={}) == []


def test_discover_claude_code_malformed_non_fatal(tmp_path: Path):
    from ziro.plugins import discovery

    cc = tmp_path / "cc"
    cc.mkdir()
    (cc / "installed_plugins.json").write_text("{broken", encoding="utf-8")
    assert discovery.discover_plugins(
        native_roots=[], claude_code_dir=cc, enabled_state={}) == []


def test_discover_claude_code_skips_dead_install_path(tmp_path: Path):
    from ziro.plugins import discovery

    cc = tmp_path / "cc"
    cc.mkdir()
    (cc / "installed_plugins.json").write_text(json.dumps({
        "plugins": {"gone@mp": [{"installPath": str(tmp_path / "vanished"), "version": "1"}]}
    }), encoding="utf-8")
    assert discovery.discover_plugins(
        native_roots=[], claude_code_dir=cc, enabled_state={}) == []


# --- cached registry + toggle -----------------------------------------------

def test_registry_cached_and_reload_rebuilds(monkeypatch):
    from ziro.plugins import discovery
    from ziro.plugins.models import Plugin

    calls = {"n": 0}

    def fake_discover(**kw):
        calls["n"] += 1
        return [Plugin(id="x/one", name="one")]

    monkeypatch.setattr(discovery, "discover_plugins", fake_discover)
    monkeypatch.setattr(discovery, "_REGISTRY", None)

    r1 = discovery.get_registry()
    r2 = discovery.get_registry()
    assert r1 is r2 and calls["n"] == 1  # built once, cached
    r3 = discovery.reload_registry()
    assert calls["n"] == 2 and r3 is discovery.get_registry()


def test_set_plugin_enabled_persists_and_updates_cache(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("ZIRO_HOME", str(tmp_path))
    from ziro.plugins import discovery
    from ziro.plugins.models import Plugin

    monkeypatch.setattr(discovery, "discover_plugins",
                        lambda **kw: [Plugin(id="x/one", name="one", enabled=True)])
    monkeypatch.setattr(discovery, "_REGISTRY", None)
    reg = discovery.get_registry()
    assert reg.plugins()[0].enabled is True

    changed = discovery.set_plugin_enabled("x/one", False)
    assert changed is True
    assert discovery.load_enabled_state() == {"x/one": False}      # persisted
    assert discovery.get_registry().plugins()[0].enabled is False  # in-memory updated


def _make_plugin_with_skills(root: Path, name: str, *skill_ids: str) -> Path:
    d = root / name
    (d / ".claude-plugin").mkdir(parents=True)
    (d / ".claude-plugin" / "plugin.json").write_text(
        json.dumps({"name": name, "version": "1.0.0"}), encoding="utf-8")
    for sid in (skill_ids or ("s1",)):
        (d / "skills" / sid).mkdir(parents=True)
        (d / "skills" / sid / "SKILL.md").write_text(
            f"---\nname: {sid}\ndescription: from plugin {name}\n---\nbody\n", encoding="utf-8")
    return d


# --- F33.1: enabled plugins contribute their skills/ dirs -------------------

def test_enabled_plugin_skill_roots_empty_without_a_built_registry(monkeypatch):
    from ziro.plugins import discovery

    monkeypatch.setattr(discovery, "_REGISTRY", None)
    assert discovery.enabled_plugin_skill_roots() == []  # never auto-builds here


def test_enabled_plugin_skill_roots_from_built_registry(tmp_path: Path, monkeypatch):
    from ziro.plugins import discovery

    monkeypatch.setattr(discovery, "_REGISTRY", None)
    pdir = _make_plugin_with_skills(tmp_path / "plugins", "withskills")
    discovery.reload_registry(
        native_roots=[tmp_path / "plugins"], claude_code_dir=tmp_path / "none",
        enabled_state={})
    assert (pdir / "skills") in discovery.enabled_plugin_skill_roots()


def test_enabled_plugin_skill_roots_includes_disabled(tmp_path: Path, monkeypatch):
    """F-thread-plugins: enabled_plugin_skill_roots() is now the UNION of every
    installed plugin's skills/ dir — a globally-disabled plugin's root still
    surfaces here; activation is gated per-thread at search time instead
    (see plugin_skill_owners()/_filter_plugin_skills in ziro.rag.retriever)."""
    from ziro.plugins import discovery

    monkeypatch.setattr(discovery, "_REGISTRY", None)
    pdir = _make_plugin_with_skills(tmp_path / "plugins", "p")
    discovery.reload_registry(
        native_roots=[tmp_path / "plugins"], claude_code_dir=tmp_path / "n",
        enabled_state={"local/p": False})
    assert (pdir / "skills") in discovery.enabled_plugin_skill_roots()  # union, not filtered


def test_combined_skill_roots_native_first(tmp_path: Path, monkeypatch):
    from ziro.core import paths
    from ziro.plugins import discovery

    native = tmp_path / "native_skills"
    native.mkdir()
    monkeypatch.setattr(paths, "skill_roots", lambda: [native])
    monkeypatch.setattr(discovery, "_REGISTRY", None)
    pdir = _make_plugin_with_skills(tmp_path / "plugins", "p")
    monkeypatch.setattr(
        discovery, "get_registry",
        lambda: discovery.reload_registry(
            native_roots=[tmp_path / "plugins"], claude_code_dir=tmp_path / "n",
            enabled_state={}))
    combined = discovery.combined_skill_roots()
    assert combined[0] == native  # native precedes plugin roots
    assert (pdir / "skills") in combined


def _make_plugin_with_agent(root: Path, plugin: str, agent: str) -> Path:
    d = root / plugin
    (d / ".claude-plugin").mkdir(parents=True)
    (d / ".claude-plugin" / "plugin.json").write_text(f'{{"name":"{plugin}"}}', encoding="utf-8")
    (d / "agents").mkdir()
    (d / "agents" / f"{agent}.md").write_text(
        f"---\nname: {agent}\ndescription: an agent\n---\nYou are {agent}.\n", encoding="utf-8")
    return d


# --- F33.2: enabled plugin agents surface as spawn-only subagents -----------

def test_enabled_plugin_agent_specs_empty_without_registry(monkeypatch):
    from ziro.plugins import discovery

    monkeypatch.setattr(discovery, "_REGISTRY", None)
    assert discovery.enabled_plugin_agent_specs() == []


def test_enabled_plugin_agent_specs_namespaced(tmp_path: Path, monkeypatch):
    from ziro.plugins import discovery

    monkeypatch.setattr(discovery, "_REGISTRY", None)
    d = _make_plugin_with_agent(tmp_path / "plugins", "mp", "reviewer")
    discovery.reload_registry(
        native_roots=[tmp_path / "plugins"], claude_code_dir=tmp_path / "n", enabled_state={})
    specs = discovery.enabled_plugin_agent_specs()
    assert len(specs) == 1
    sid, md = specs[0]
    assert sid == "mp:reviewer"
    assert md == d / "agents" / "reviewer.md"


def test_enabled_plugin_agent_specs_includes_globally_disabled(tmp_path: Path, monkeypatch):
    """Union contract (thread-scoped plugins): a globally-disabled plugin's agents
    still surface here — activation is gated per-thread at spawn time
    (``ziro.subagents.tool._plugin_gate``), not by this enumeration."""
    from ziro.plugins import discovery

    monkeypatch.setattr(discovery, "_REGISTRY", None)
    d = _make_plugin_with_agent(tmp_path / "plugins", "mp", "reviewer")
    discovery.reload_registry(
        native_roots=[tmp_path / "plugins"], claude_code_dir=tmp_path / "n",
        enabled_state={"local/mp": False})
    specs = discovery.enabled_plugin_agent_specs()
    assert len(specs) == 1
    sid, md = specs[0]
    assert sid == "mp:reviewer"
    assert md == d / "agents" / "reviewer.md"


# --- F33.3: enabled plugin commands surface as prompt-macro slash-commands ---

def _make_plugin_with_command(
    root: Path, plugin: str, cmd: str, template: str, *, description: str = "a macro"
) -> Path:
    d = root / plugin
    (d / ".claude-plugin").mkdir(parents=True)
    (d / ".claude-plugin" / "plugin.json").write_text(f'{{"name":"{plugin}"}}', encoding="utf-8")
    (d / "commands").mkdir()
    (d / "commands" / f"{cmd}.md").write_text(
        f"---\ndescription: {description}\n---\n{template}\n", encoding="utf-8")
    return d


def test_enabled_plugin_command_specs_empty_without_registry(monkeypatch):
    from ziro.plugins import discovery

    monkeypatch.setattr(discovery, "_REGISTRY", None)
    assert discovery.enabled_plugin_command_specs() == []


def test_enabled_plugin_command_specs_namespaced(tmp_path: Path, monkeypatch):
    from ziro.plugins import discovery

    monkeypatch.setattr(discovery, "_REGISTRY", None)
    _make_plugin_with_command(tmp_path / "plugins", "mp", "greet", "Say hi to $ARGUMENTS")
    discovery.reload_registry(
        native_roots=[tmp_path / "plugins"], claude_code_dir=tmp_path / "n", enabled_state={})
    specs = discovery.enabled_plugin_command_specs()
    assert len(specs) == 1
    sid, template, desc, plugin_id = specs[0]
    assert sid == "mp:greet"
    assert template == "Say hi to $ARGUMENTS"
    assert desc == "a macro"
    assert plugin_id == "local/mp"


def test_enabled_plugin_command_specs_includes_disabled(tmp_path: Path, monkeypatch):
    """F-thread-plugins: enabled_plugin_command_specs() is now the UNION of every
    installed plugin's commands/ — a globally-disabled plugin's macro still surfaces
    here (tagged with its plugin_id); activation is gated per-thread at dispatch
    instead (see make_prompt_command's effective_active_ids() gate)."""
    from ziro.plugins import discovery

    monkeypatch.setattr(discovery, "_REGISTRY", None)
    _make_plugin_with_command(tmp_path / "plugins", "mp", "greet", "hi")
    discovery.reload_registry(
        native_roots=[tmp_path / "plugins"], claude_code_dir=tmp_path / "n",
        enabled_state={"local/mp": False})
    specs = discovery.enabled_plugin_command_specs()
    assert [sid for sid, _, _, _ in specs] == ["mp:greet"]  # union, not filtered
    assert specs[0][3] == "local/mp"


def test_enabled_plugin_command_specs_surfaces_shell_macro_stripped(tmp_path: Path, monkeypatch):
    """A shell-driven command now SURFACES (coherent plugin), but its un-runnable
    !bash forms are stripped from the template ziro sends the model."""
    from ziro.plugins import discovery

    monkeypatch.setattr(discovery, "_REGISTRY", None)
    _make_plugin_with_command(tmp_path / "plugins", "mp", "danger", "Current dir: !`pwd`")
    discovery.reload_registry(
        native_roots=[tmp_path / "plugins"], claude_code_dir=tmp_path / "n", enabled_state={})
    specs = discovery.enabled_plugin_command_specs()
    assert [sid for sid, _, _, _ in specs] == ["mp:danger"]   # surfaced, not skipped
    template = specs[0][1]
    assert "!`" not in template and "pwd" not in template   # shell stripped


def test_strip_shell_blocks_removes_forms_and_keeps_arguments():
    from ziro.plugins.discovery import _strip_shell_blocks

    # fenced ```! block carrying $ARGUMENTS → replaced by $ARGUMENTS (args still flow)
    fenced = 'Run:\n\n```!\n./setup.sh $ARGUMENTS\n```\n\nThen work.'
    out = _strip_shell_blocks(fenced)
    assert "```!" not in out and "setup.sh" not in out
    assert "$ARGUMENTS" in out and "Then work." in out
    # fenced block without $ARGUMENTS → removed outright
    assert "```!" not in _strip_shell_blocks("a\n```!\necho hi\n```\nb")
    # inline !`cmd` removed
    assert _strip_shell_blocks("dir: !`pwd` end").replace("  ", " ").strip() == "dir:  end".replace("  ", " ").strip()
    # plain prose unchanged
    assert _strip_shell_blocks("just prose") == "just prose"


# --- F33.4: enabled plugin MCP servers surface (trust-gated) ----------------

def _make_plugin_with_mcp(root: Path, plugin: str, servers: dict) -> Path:
    d = root / plugin
    (d / ".claude-plugin").mkdir(parents=True)
    (d / ".claude-plugin" / "plugin.json").write_text(f'{{"name":"{plugin}"}}', encoding="utf-8")
    (d / ".mcp.json").write_text(json.dumps({"mcpServers": servers}), encoding="utf-8")
    return d


def test_enabled_plugin_mcp_servers_empty_without_registry(monkeypatch):
    from ziro.plugins import discovery

    monkeypatch.setattr(discovery, "_REGISTRY", None)
    assert discovery.enabled_plugin_mcp_servers() == {}


def test_http_mcp_server_surfaces_without_trust(tmp_path: Path, monkeypatch):
    """An http/sse MCP server carries no process_spawn grant → safe, always surfaces."""
    monkeypatch.setenv("ZIRO_HOME", str(tmp_path))
    from ziro.plugins import discovery

    monkeypatch.setattr(discovery, "_REGISTRY", None)
    _make_plugin_with_mcp(
        tmp_path / "plugins", "mp", {"remote": {"type": "http", "url": "https://x.dev/mcp"}})
    discovery.reload_registry(
        native_roots=[tmp_path / "plugins"], claude_code_dir=tmp_path / "n", enabled_state={})
    servers = discovery.enabled_plugin_mcp_servers()
    assert "mp:remote" in servers
    assert servers["mp:remote"]["transport"] == "streamable_http"
    assert servers["mp:remote"]["url"] == "https://x.dev/mcp"


def test_stdio_mcp_server_inert_until_trusted(tmp_path: Path, monkeypatch):
    """A stdio server (command → process_spawn grant) stays inert until the plugin
    is trusted."""
    monkeypatch.setenv("ZIRO_HOME", str(tmp_path))
    monkeypatch.delenv("ZIRO_STRICT_SECURITY", raising=False)
    from ziro.core import trust
    from ziro.plugins import discovery

    monkeypatch.setattr(discovery, "_REGISTRY", None)
    d = _make_plugin_with_mcp(
        tmp_path / "plugins", "mp",
        {"git": {"command": "uvx", "args": ["mcp-server-git"]}})
    discovery.reload_registry(
        native_roots=[tmp_path / "plugins"], claude_code_dir=tmp_path / "n", enabled_state={})

    assert discovery.enabled_plugin_mcp_servers() == {}  # untrusted → inert
    trust.record_plugin_trust("local/mp", d)
    servers = discovery.enabled_plugin_mcp_servers()
    assert "mp:git" in servers
    assert servers["mp:git"]["transport"] == "stdio"
    assert servers["mp:git"]["command"] == "uvx"
    # ...but a headless run keeps it inert even when trusted
    assert discovery.enabled_plugin_mcp_servers(headless=True) == {}


def test_merge_plugin_mcp_servers_native_wins(tmp_path: Path, monkeypatch):
    from ziro.plugins import discovery

    monkeypatch.setattr(discovery, "_REGISTRY", None)
    _make_plugin_with_mcp(
        tmp_path / "plugins", "mp", {"remote": {"type": "sse", "url": "https://x.dev/sse"}})
    monkeypatch.setattr(
        discovery, "get_registry",
        lambda: discovery.reload_registry(
            native_roots=[tmp_path / "plugins"], claude_code_dir=tmp_path / "n",
            enabled_state={}),
    )
    base = {"servers": {"native": {"transport": "stdio", "command": "x"}}}
    merged = discovery.merge_plugin_mcp_servers(base)
    assert "native" in merged["servers"]     # untouched
    assert "mp:remote" in merged["servers"]  # plugin server added
    assert base["servers"] == {"native": {"transport": "stdio", "command": "x"}}  # no mutation


def test_set_plugin_enabled_unknown_id_returns_false(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("ZIRO_HOME", str(tmp_path))
    from ziro.plugins import discovery
    from ziro.plugins.models import Plugin

    monkeypatch.setattr(discovery, "discovery_dir", None, raising=False)
    monkeypatch.setattr(discovery, "discover_plugins", lambda **kw: [Plugin(id="x/one", name="one")])
    monkeypatch.setattr(discovery, "_REGISTRY", None)
    discovery.get_registry()
    assert discovery.set_plugin_enabled("nope/missing", False) is False


def _cc_tree(cc: Path, key: str, rel_install: str, files: dict[str, object], market_entry: dict | None = None) -> Path:
    pdir = cc / rel_install
    for rel, content in files.items():
        p = pdir / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content if isinstance(content, str) else json.dumps(content), encoding="utf-8")
    (cc / "installed_plugins.json").write_text(json.dumps(
        {"version": 2, "plugins": {key: [{"scope": "user", "installPath": rel_install}]}}), encoding="utf-8")
    if market_entry is not None:
        market = key.partition("@")[2]
        mp = cc / "marketplaces" / market / ".claude-plugin" / "marketplace.json"
        mp.parent.mkdir(parents=True, exist_ok=True)
        mp.write_text(json.dumps({"name": market, "plugins": [market_entry]}), encoding="utf-8")
    return pdir


def test_relative_install_path_resolves_against_cc_dir(tmp_path, monkeypatch):
    from ziro.plugins import discovery

    monkeypatch.chdir(tmp_path)  # cwd is NOT the cc dir
    cc = tmp_path / "cc"
    _cc_tree(cc, "demo@mk", "plugins/mk/demo", {"skills/a/SKILL.md": "a"})
    (p,) = discovery.discover_plugins(native_roots=[], claude_code_dir=cc, enabled_state={})
    assert p.id == "mk/demo" and p.origin == "claude-code" and Path(p.source.locator).is_absolute()


def test_marketplace_entry_is_passed_d62(tmp_path):
    from ziro.plugins import discovery

    cc = tmp_path / "cc"
    _cc_tree(cc, "sci@mk", "plugins/mk/sci", {"s/x/SKILL.md": "x", "s/y/SKILL.md": "y"},
             market_entry={"name": "sci", "strict": False, "source": "./", "skills": ["./s/x"]})
    (p,) = discovery.discover_plugins(native_roots=[], claude_code_dir=cc, enabled_state={})
    assert [c.payload["skill_id"] for c in p.components] == ["x"] and p.import_errors == []


def test_missing_or_bad_marketplace_file_is_no_entry(tmp_path):
    from ziro.plugins import discovery

    cc = tmp_path / "cc"
    _cc_tree(cc, "p@mk", "plugins/mk/p", {"skills/a/SKILL.md": "a"})
    (cc / "marketplaces" / "mk" / ".claude-plugin").mkdir(parents=True)
    (cc / "marketplaces" / "mk" / ".claude-plugin" / "marketplace.json").write_text("{bad", encoding="utf-8")
    (p,) = discovery.discover_plugins(native_roots=[], claude_code_dir=cc, enabled_state={})
    assert len(p.components) == 1 and p.import_errors == []


def test_skills_dir_plugins_d60(tmp_path):
    from ziro.plugins import discovery

    sd = tmp_path / "skills"
    (sd / "tool" / ".claude-plugin").mkdir(parents=True)
    (sd / "tool" / ".claude-plugin" / "plugin.json").write_text(json.dumps({"name": "tool"}), encoding="utf-8")
    (sd / "tool" / "skills" / "t").mkdir(parents=True)
    (sd / "tool" / "skills" / "t" / "SKILL.md").write_text("t", encoding="utf-8")
    (sd / "plain-skill").mkdir()
    (sd / "plain-skill" / "SKILL.md").write_text("not a plugin", encoding="utf-8")
    ps = discovery.discover_plugins(native_roots=[], claude_code_dir=tmp_path / "nocc", enabled_state={}, skills_dirs=[sd])
    assert [(p.id, p.origin) for p in ps] == [("skills-dir/tool", "skills-dir")]


def test_explicit_injection_skips_default_skills_dirs(tmp_path, monkeypatch):
    from ziro.plugins import discovery

    monkeypatch.setattr(discovery, "_default_skills_dirs", lambda: pytest.fail("must not scan real skills dirs"))
    assert discovery.discover_plugins(native_roots=[], claude_code_dir=tmp_path / "nocc", enabled_state={}) == []


def test_native_root_skill_md_marker(tmp_path):
    from ziro.plugins import discovery

    (tmp_path / "root" / "solo").mkdir(parents=True)
    (tmp_path / "root" / "solo" / "SKILL.md").write_text("---\nname: solo\n---\nx", encoding="utf-8")
    (p,) = discovery.discover_plugins(native_roots=[tmp_path / "root"], claude_code_dir=tmp_path / "nocc", enabled_state={})
    assert [c.payload["skill_id"] for c in p.components] == ["solo"]


def test_marketplace_key_cannot_escape_cc_dir(tmp_path):
    from ziro.plugins import discovery

    cc = tmp_path / "cc"
    _cc_tree(cc, "p@../../evil", "plugins/p", {"skills/a/SKILL.md": "a", "s2/SKILL.md": "b"})
    # <cc>/marketplaces/../../evil is <tmp>/evil: the file the escaping key would read
    outside = tmp_path / "evil" / ".claude-plugin"
    outside.mkdir(parents=True)
    (outside / "marketplace.json").write_text(
        json.dumps({"plugins": [{"name": "p", "skills": ["./s2"]}]}), encoding="utf-8")
    (p,) = discovery.discover_plugins(native_roots=[], claude_code_dir=cc, enabled_state={})
    assert [c.payload["skill_id"] for c in p.components] == ["a"]


def test_installed_plugins_json_non_utf8_is_no_plugins(tmp_path):
    from ziro.plugins import discovery

    cc = tmp_path / "cc"
    cc.mkdir()
    (cc / "installed_plugins.json").write_bytes(b"\xff\xfe{")
    assert discovery.discover_plugins(native_roots=[], claude_code_dir=cc, enabled_state={}) == []


def test_default_skills_dirs_order_and_dedupe(tmp_path, monkeypatch):
    from ziro.plugins import discovery

    ws, home, zhome = tmp_path / "ws", tmp_path / "home", tmp_path / "zhome"
    monkeypatch.setattr("ziro.core.paths.resolve_workspace_root", lambda: ws)
    monkeypatch.setattr("ziro.core.paths.resolve_user_root", lambda: zhome)
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)  # exercise the ~/.claude fallback
    assert [d for d, _ in discovery._default_skills_dirs()] == [
        ws / ".claude" / "skills", ws / ".ziro" / "skills", home / ".claude" / "skills", zhome / "skills"]
    monkeypatch.setattr("ziro.core.paths.resolve_user_root", lambda: home / ".claude")  # same dir as ~/.claude/skills
    assert [d for d, _ in discovery._default_skills_dirs()] == [
        ws / ".claude" / "skills", ws / ".ziro" / "skills", home / ".claude" / "skills"]
