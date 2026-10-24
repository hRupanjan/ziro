import json
import sys
from pathlib import Path

import pytest

from ziro.plugins import discovery
from ziro.plugins.registry import PluginRegistry
from ziro.plugins.user_config import set_value

UC = {"TOKEN": {"type": "string", "title": "t", "description": "d", "sensitive": True, "required": True},
      "URL": {"type": "string", "title": "u", "description": "d", "default": "https://a.example"},
      "NAME": {"type": "string", "title": "n", "description": "d", "required": True}}


def _setup(tmp_path: Path, files: dict):
    from ziro.plugins.adapters.import_claude_code import import_claude_code
    from ziro.plugins.models import PluginSource

    d = tmp_path / "p"
    (d / ".claude-plugin").mkdir(parents=True)
    (d / ".claude-plugin" / "plugin.json").write_text(json.dumps({"name": "p", "userConfig": UC}), encoding="utf-8")
    for rel, text in files.items():
        f = d / rel
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(text if isinstance(text, str) else json.dumps(text), encoding="utf-8")
    p = import_claude_code(d, source=PluginSource(kind="local", locator=str(d)), scope="user")
    reg = PluginRegistry()
    reg.add(p)
    discovery._REGISTRY = reg
    return p


HTTP = {".mcp.json": {"mcpServers": {"api": {"type": "http", "url": "https://x.example/mcp",
                                             "headers": {"Authorization": "Bearer ${user_config.TOKEN}"}}}}}


def test_mcp_off_until_required_value_then_gets_secret(tmp_path):
    p = _setup(tmp_path, HTTP)
    assert discovery.enabled_plugin_mcp_servers(active_ids={p.id}) == {}
    set_value(p.id, "TOKEN", "sk-1")
    servers = discovery.enabled_plugin_mcp_servers(active_ids={p.id})
    assert list(servers.values())[0]["headers"]["Authorization"] == "Bearer sk-1"


def test_mcp_stdio_secret_only_in_env_never_in_argv(tmp_path):
    files = {".mcp.json": {"mcpServers": {
        "env": {"command": "node", "args": ["srv.js"], "env": {"T": "${user_config.TOKEN}"}},
        "argv": {"command": "node", "args": ["--token", "${user_config.TOKEN}"]},
        "name": {"command": "node", "args": ["--n", "${user_config.NAME}"]}}}}
    p = _setup(tmp_path, files)
    set_value(p.id, "TOKEN", "sk-1")
    set_value(p.id, "NAME", "n1")
    from ziro.core import trust

    orig = trust.plugin_dangerous_allowed
    trust.plugin_dangerous_allowed = lambda *a, **k: True  # type: ignore[assignment]
    try:
        servers = discovery.enabled_plugin_mcp_servers(active_ids={p.id})
    finally:
        trust.plugin_dangerous_allowed = orig  # type: ignore[assignment]
    by = {k.split(":", 1)[1]: v for k, v in servers.items()}
    assert by["env"]["env"]["T"] == "sk-1"
    assert "argv" not in by  # a secret on a command line is refused, not leaked
    assert by["name"]["args"] == ["--n", "n1"]
    assert "sk-1" not in json.dumps(by["name"]) and "sk-1" not in json.dumps(by["env"]["args"])


def test_headers_helper_never_gets_user_config(tmp_path):
    p = _setup(tmp_path, {".mcp.json": {"mcpServers": {"api": {
        "type": "http", "url": "https://x.example", "headersHelper": "echo ${user_config.NAME}"}}}})
    assert not [c for c in p.components if c.kind == "mcp_server"]  # refused at import
    cfg = {"type": "http", "url": "https://x.example", "headersHelper": "echo ${user_config.NAME}"}
    server = discovery._cc_mcp_to_server(cfg, name="api", plugin_root=tmp_path, plugin_id=p.id, allow_helper=True,
                                         user_config={"NAME": "evil; rm -rf /"})
    assert server is not None and server["headers_helper"] == "echo ${user_config.NAME}"


def test_markdown_gets_placeholder_for_sensitive(tmp_path):
    p = _setup(tmp_path, {"commands/go.md": "---\ndescription: d\n---\nUse ${user_config.TOKEN} at ${user_config.URL}\n"})
    set_value(p.id, "TOKEN", "sk-1")
    set_value(p.id, "NAME", "n")
    specs = discovery.enabled_plugin_command_specs()
    template = next(s[1] for s in specs if s[3] == p.id)
    assert "Use <sensitive:TOKEN> at https://a.example" in template and "sk-1" not in template


def test_command_off_until_required_value(tmp_path):
    p = _setup(tmp_path, {"commands/go.md": "---\ndescription: d\n---\nHi ${user_config.NAME}\n"})
    assert not [s for s in discovery.enabled_plugin_command_specs() if s[3] == p.id]
    set_value(p.id, "NAME", "n")
    assert [s for s in discovery.enabled_plugin_command_specs() if s[3] == p.id]


def test_skill_blocked_until_configured(tmp_path):
    from ziro.rag.retriever import _skill_plugin_blocked

    p = _setup(tmp_path, {"skills/s/SKILL.md": "---\nname: s\ndescription: d\n---\n${user_config.NAME}\n"})
    cfg = {"configurable": {"plugin_active_ids": [p.id]}}
    msg = _skill_plugin_blocked("s", cfg)
    assert msg is not None and "needs plugin option NAME" in msg
    set_value(p.id, "NAME", "n")
    assert _skill_plugin_blocked("s", cfg) is None


def test_agent_blocked_until_configured(tmp_path):
    p = _setup(tmp_path, {"agents/a.md": "---\nname: a\ndescription: d\n---\nYou are ${user_config.NAME}\n"})
    ids = lambda: [i for i, _ in discovery.enabled_plugin_agent_specs()]
    assert not [i for i in ids() if i.endswith(":a")]
    assert not [k for k in discovery.plugin_subagent_owners() if k.endswith(":a")]
    set_value(p.id, "NAME", "n")
    assert [i for i in ids() if i.endswith(":a")]


def test_component_blocked_note_and_listing(tmp_path):
    from ziro.plugins.user_config import blocked_components, component_blocked

    p = _setup(tmp_path, {"agents/a.md": "---\nname: a\ndescription: d\n---\n${user_config.NAME}\n",
                          "skills/s/SKILL.md": "---\nname: s\ndescription: d\n---\nplain\n"})
    notes = blocked_components(p)
    assert len(notes) == 1 and notes[0].startswith("agent a is off: it needs plugin option NAME (run /plugins config ")
    skill = next(c for c in p.components if c.kind == "skill")
    assert component_blocked(p, skill) is None  # references nothing required


def test_hook_env_exports_options_and_blocks_until_configured(tmp_path):
    from ziro.hooks.callables import build_callable
    from ziro.hooks.models import HookContext, HookEvent, HookSpec

    p = _setup(tmp_path, {})
    out = tmp_path / "out.txt"
    script = tmp_path / "s.py"
    script.write_text("import os, sys, pathlib\n"
                      "pathlib.Path(sys.argv[1]).write_text(os.environ.get('CLAUDE_PLUGIN_OPTION_NAME', '<none>'))\n",
                      encoding="utf-8")
    spec = HookSpec(name="h", event=HookEvent.post_turn, shell=f'"{sys.executable}" "{script}" "{out}"',
                    interpolate=False, plugin_id=p.id)
    ctx = HookContext(event=HookEvent.post_turn, state={}, config={"thread_id": "t"})
    assert build_callable(spec)(ctx).verb == "allow" and not out.exists()
    set_value(p.id, "TOKEN", "sk-1")
    set_value(p.id, "NAME", "n")
    build_callable(spec)(ctx)
    assert out.read_text(encoding="utf-8") == "n"


def test_plugin_option_env_includes_sensitive(tmp_path):
    from ziro.hooks.cc import plugin_option_env

    p = _setup(tmp_path, {})
    set_value(p.id, "TOKEN", "sk-1")
    env = plugin_option_env(p.id)
    assert env["CLAUDE_PLUGIN_OPTION_TOKEN"] == "sk-1" and env["CLAUDE_PLUGIN_OPTION_URL"] == "https://a.example"
    assert plugin_option_env("nope/none") == {}


def test_exec_form_hook_argv_substitutes_plain_values_but_refuses_secrets(tmp_path):
    from ziro.hooks.cc import _argv_names_secret, _command_argv, cc_handler
    from ziro.hooks.models import HookContext, HookEvent, HookSpec

    p = _setup(tmp_path, {})
    set_value(p.id, "TOKEN", "sk-1")
    set_value(p.id, "NAME", "n; touch pwned")
    ctx = HookContext(event=HookEvent.post_turn, state={}, config={"thread_id": "t"})

    def argv_for(args):
        h = cc_handler("PostToolUse", {"type": "command", "command": sys.executable, "args": args},
                       plugin_root=str(tmp_path))
        assert h is not None
        spec = HookSpec(name="h", event=HookEvent.post_turn, shell="x", interpolate=False, plugin_id=p.id, cc=h)
        return _command_argv(spec, ctx, h), _argv_names_secret(p.id, h)

    argv, secret = argv_for(["--n", "${user_config.NAME}"])
    assert argv is not None and argv[-2:] == ["--n", "n; touch pwned"] and not secret  # one argument, no shell
    argv, secret = argv_for(["--t", "${user_config.TOKEN}"])
    assert secret and "sk-1" not in " ".join(argv or [])


def test_native_hook_unaffected(tmp_path):
    from ziro.hooks.callables import build_callable
    from ziro.hooks.models import HookContext, HookEvent, HookSpec

    out = tmp_path / "n.txt"
    script = tmp_path / "s.py"
    script.write_text("import sys, pathlib\npathlib.Path(sys.argv[1]).write_text('ran')\n", encoding="utf-8")
    spec = HookSpec(name="n", event=HookEvent.post_turn, shell=f'"{sys.executable}" "{script}" "{out}"', interpolate=False)
    build_callable(spec)(HookContext(event=HookEvent.post_turn, state={}, config={}))
    assert out.read_text(encoding="utf-8") == "ran"


def test_invocable_body_gets_markdown_view_and_quotes_in_shell_blocks(tmp_path):
    from ziro.plugins.frontmatter import SkillFrontmatter
    from ziro.plugins.invocables import PluginInvocable, render_invocable

    p = _setup(tmp_path, {})
    set_value(p.id, "TOKEN", "sk-1")
    set_value(p.id, "NAME", "a b; rm -rf /")
    inv = PluginInvocable(
        name="p:x", kind="skill", plugin_id=p.id, plugin_root=tmp_path,
        body="t=${user_config.TOKEN} n=${user_config.NAME} u=${user_config.UNDECLARED}\n!`echo ${user_config.NAME}`",
        frontmatter=SkillFrontmatter(), description="", argument_hint="", skill_dir=tmp_path)
    r = render_invocable(inv, "", thread_id="t", effort="low", project_dir=None, trusted=True)
    assert "t=<sensitive:TOKEN> n=a b; rm -rf / u=${user_config.UNDECLARED}" in r.text and "sk-1" not in r.text
    assert r.commands == ("echo 'a b; rm -rf /'",)  # one quoted word inside the bash block


def _translate(p, cfg, **uc):
    return discovery._cc_mcp_to_server(cfg, name="api", plugin_root=Path("/r"), plugin_id=p.id, user_config=uc)


def test_url_values_are_encoded_per_component(tmp_path):
    p = _setup(tmp_path, HTTP)
    cfg = {"type": "http", "url": "https://h.example/${user_config.NAME}?k=${user_config.URL}#${user_config.NAME}"}
    out = _translate(p, cfg, NAME="a b/../?x=1#f", URL="x y&z=1#")
    assert out is not None
    assert out["url"] == "https://h.example/a%20b%2F..%2F%3Fx%3D1%23f?k=x+y%26z%3D1%23#a%20b%2F..%2F%3Fx%3D1%23f"


def test_url_authority_keeps_port_but_not_userinfo_or_path(tmp_path):
    p = _setup(tmp_path, HTTP)
    cfg = {"type": "http", "url": "https://${user_config.NAME}/mcp"}
    assert _translate(p, cfg, NAME="host.example:8080")["url"] == "https://host.example:8080/mcp"  # type: ignore[index]
    assert _translate(p, cfg, NAME="evil@h/x?y")["url"] == "https://evil%40h%2Fx%3Fy/mcp"  # type: ignore[index]


def test_whole_url_option_passes_when_valid_and_is_refused_otherwise(tmp_path):
    p = _setup(tmp_path, HTTP)
    cfg = {"type": "http", "url": "${user_config.URL}"}
    assert _translate(p, cfg, URL="https://a.example/mcp?q=1")["url"] == "https://a.example/mcp?q=1"  # type: ignore[index]
    for bad in ("javascript:alert(1)", "https://a.example/\r\nX: 1", "https://a.example/a b"):
        with pytest.raises(ValueError):
            _translate(p, cfg, URL=bad)


def test_header_value_with_control_characters_is_refused(tmp_path):
    p = _setup(tmp_path, HTTP)
    cfg = {"type": "http", "url": "https://x.example", "headers": {"Authorization": "Bearer ${user_config.TOKEN}"}}
    assert _translate(p, cfg, TOKEN="tok")["headers"] == {"Authorization": "Bearer tok"}  # type: ignore[index]
    for bad in ("tok\r\nX-Evil: 1", "tok\nx", "tok\x00", "tok\x7f"):
        with pytest.raises(ValueError, match="Authorization") as e:
            _translate(p, cfg, TOKEN=bad)
        assert "tok" not in str(e.value)


def test_env_value_with_nul_is_refused(tmp_path):
    p = _setup(tmp_path, {})
    cfg = {"command": "node", "env": {"T": "${user_config.TOKEN}"}}
    assert _translate(p, cfg, TOKEN="ok")["env"]["T"] == "ok"  # type: ignore[index]
    with pytest.raises(ValueError, match="env T"):
        _translate(p, cfg, TOKEN="a\x00b")


def test_sensitive_option_in_url_is_refused_and_noted(tmp_path):
    p = _setup(tmp_path, {".mcp.json": {"mcpServers": {"api": {
        "type": "http", "url": "https://x.example/${user_config.TOKEN}/mcp",
        "headers": {"Authorization": "Bearer ${user_config.TOKEN}"}}}}})
    with pytest.raises(ValueError, match="TOKEN") as e:
        _translate(p, {"type": "http", "url": "https://x.example/${user_config.TOKEN}"}, TOKEN="sk-secret")
    assert "sk-secret" not in str(e.value)
    set_value(p.id, "TOKEN", "sk-secret")
    assert discovery.enabled_plugin_mcp_servers(active_ids={p.id}) == {}
    notes = [n for n in p.import_errors if "TOKEN" in n]
    assert notes and "sk-secret" not in " ".join(p.import_errors)


def test_hooks_blocked_is_cached_briefly_and_follows_a_change(tmp_path, monkeypatch):
    from ziro.plugins import user_config

    p = _setup(tmp_path, {})
    user_config._hooks_blocked_cache.clear()
    calls = []
    real = user_config.missing_required
    monkeypatch.setattr(user_config, "missing_required", lambda pl: calls.append(1) or real(pl))
    assert user_config.hooks_blocked(p.id) and user_config.hooks_blocked(p.id)
    assert len(calls) == 1
    set_value(p.id, "TOKEN", "sk-1")
    set_value(p.id, "NAME", "n")
    assert not user_config.hooks_blocked(p.id)  # configuring takes effect at once, not after the TTL


def test_the_code_view_cannot_expand_without_allow_sensitive(tmp_path):
    """``allow_sensitive`` is the gate, not a comment: the code view (which holds the
    real secret) is refused unless the caller asks for it."""
    from ziro.plugins import user_config
    from ziro.plugins.vars import expand_plugin_vars

    p = _setup(tmp_path, {})
    set_value(p.id, "TOKEN", "sk-1")
    code = user_config.code_values(p.id)
    assert code["TOKEN"] == "sk-1"
    with pytest.raises(ValueError) as e:
        expand_plugin_vars("x ${user_config.TOKEN}", plugin_root=tmp_path, plugin_id=p.id,
                          project_dir=None, user_config=code, allow_sensitive=False)
    assert "sk-1" not in str(e.value)  # the message never carries a value
    assert expand_plugin_vars("x ${user_config.TOKEN}", plugin_root=tmp_path, plugin_id=p.id,
                              project_dir=None, user_config=code, allow_sensitive=True) == "x sk-1"


def test_the_masked_view_expands_without_allow_sensitive(tmp_path):
    from ziro.plugins import user_config
    from ziro.plugins.vars import expand_plugin_vars

    p = _setup(tmp_path, {})
    set_value(p.id, "TOKEN", "sk-1")
    masked = user_config.markdown_values(p.id)
    assert masked["TOKEN"] == "<sensitive:TOKEN>"
    assert expand_plugin_vars("x ${user_config.TOKEN}", plugin_root=tmp_path, plugin_id=p.id,
                              project_dir=None, user_config=masked, allow_sensitive=False) == "x <sensitive:TOKEN>"


def test_markdown_sinks_never_expand_a_secret(tmp_path):
    """Every Markdown sink gets the MASKED view: a secret never reaches the model."""
    p = _setup(tmp_path, {
        "skills/s/SKILL.md": "---\nname: s\ndescription: d\n---\n${user_config.TOKEN}\n",
        "commands/go.md": "---\ndescription: d\n---\n${user_config.TOKEN}\n",
    })
    set_value(p.id, "TOKEN", "sk-1")
    set_value(p.id, "NAME", "n")
    skill = discovery.expand_for_plugin("${user_config.TOKEN}", p.id)
    assert "<sensitive:TOKEN>" in skill and "sk-1" not in skill
    specs = discovery.enabled_plugin_command_specs()
    template = next(s[1] for s in specs if s[3] == p.id)
    assert "<sensitive:TOKEN>" in template and "sk-1" not in template


def test_hooks_blocked_fails_closed_on_an_unreadable_store(tmp_path):
    """An unreadable config store must leave a hook that needs an option OFF: the
    fail-open direction of a configuration gate is the dangerous one."""
    from ziro.core.paths import resolve_user_root
    from ziro.plugins import user_config

    p = _setup(tmp_path, {})
    cfg = resolve_user_root() / "plugins" / "config.json"
    cfg.parent.mkdir(parents=True, exist_ok=True)
    if cfg.exists():
        cfg.unlink()
    cfg.mkdir()  # a directory: every read raises OSError (EISDIR)
    user_config._hooks_blocked_cache.clear()
    assert user_config.hooks_blocked(p.id) is True
    assert user_config.option_env(p.id) == {}  # the hook env stays empty


def test_a_plugin_without_a_required_option_is_not_blocked_by_an_unreadable_store(tmp_path):
    """The gate is about a MISSING value: a plugin that needs no option is not
    blocked by a store it never reads."""
    from ziro.core.paths import resolve_user_root
    from ziro.plugins import user_config
    from ziro.plugins.registry import PluginRegistry

    p = _setup(tmp_path, {})
    p.user_config_schema = {}  # the plugin needs no option
    reg = PluginRegistry()
    reg.add(p)
    discovery._REGISTRY = reg
    cfg = resolve_user_root() / "plugins" / "config.json"
    cfg.parent.mkdir(parents=True, exist_ok=True)
    if cfg.exists():
        cfg.unlink()
    cfg.mkdir()
    user_config._hooks_blocked_cache.clear()
    assert user_config.hooks_blocked(p.id) is False


def test_component_blocked_fails_closed_on_an_unreadable_store(tmp_path):
    """The same for a component that needs an option: it stays off (and says so)."""
    from ziro.core.paths import resolve_user_root
    from ziro.plugins import user_config

    p = _setup(tmp_path, {"commands/go.md": "---\ndescription: d\n---\nuse ${user_config.NAME}\n"})
    cfg = resolve_user_root() / "plugins" / "config.json"
    cfg.parent.mkdir(parents=True, exist_ok=True)
    if cfg.exists():
        cfg.unlink()
    cfg.mkdir()
    comp = next(c for c in p.components if c.kind == "command")
    note = user_config.component_blocked(p, comp)
    assert note is not None and "could not be read" in note


def test_hooks_blocked_follows_the_cc_settings_file(tmp_path, monkeypatch):
    """A required option satisfied only by a CC value stops satisfying it when the
    CC file changes - the cached verdict must not outlive the file (the TTL)."""
    import os

    from ziro.plugins import cc_settings, user_config

    p = _setup(tmp_path, {})
    set_value(p.id, "TOKEN", "sk-1")  # the sensitive option is held (the keyring)
    cc_dir = Path(os.environ["CLAUDE_CONFIG_DIR"])
    settings = cc_dir / "settings.json"
    settings.parent.mkdir(parents=True, exist_ok=True)
    settings.write_text(json.dumps(
        {"pluginConfigs": {cc_settings.cc_key(p.id): {"options": {"NAME": "cc-n"}}}}),
        encoding="utf-8")
    user_config._hooks_blocked_cache.clear()
    assert not user_config.hooks_blocked(p.id)  # the CC value satisfies the required option

    settings.write_text(json.dumps({"pluginConfigs": {}}), encoding="utf-8")
    assert user_config.hooks_blocked(p.id)  # at once, not after the TTL
