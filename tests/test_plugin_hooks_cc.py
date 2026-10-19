import json
import sys
from pathlib import Path


def _plugin(root, name, hooks, manifest_hooks=None):
    d = root / name
    (d / ".claude-plugin").mkdir(parents=True)
    m = {"name": name, **({"hooks": manifest_hooks} if manifest_hooks else {})}
    (d / ".claude-plugin" / "plugin.json").write_text(json.dumps(m), encoding="utf-8")
    if hooks:
        (d / "hooks").mkdir()
        (d / "hooks" / "hooks.json").write_text(json.dumps({"hooks": hooks}), encoding="utf-8")
    return d


def _load(tmp_path, monkeypatch):
    from ziro.plugins import discovery
    monkeypatch.setattr(discovery, "_REGISTRY", None)
    discovery.reload_registry(native_roots=[tmp_path / "plugins"], claude_code_dir=tmp_path / "none",
                              enabled_state={})
    return discovery


def test_claude_mem_shape_maps_events_handlers_and_notes(tmp_path, monkeypatch):
    monkeypatch.setenv("ZIRO_HOME", str(tmp_path / "home"))
    monkeypatch.delenv("ZIRO_STRICT_SECURITY", raising=False)
    from ziro.core import trust
    hooks = {
        "TeammateIdle": [{"matcher": "*", "hooks": [{"type": "command", "command": "x"}]}],
        "SessionStart": [{"matcher": "startup|resume", "hooks": [
            {"type": "command", "command": "claude-mem", "args": ["start"], "timeout": 60, "async": True}]}],
        "PostToolUseFailure": [{"matcher": "*", "hooks": [{"type": "command", "command": "obs"}]}],
        "PostToolUse": [{"matcher": "Bash", "hooks": [
            {"type": "command", "command": "sg", "if": "Bash(git*commit*)", "asyncRewake": True}]}],
        "Stop": [{"hooks": [{"type": "agent", "prompt": "p"}, {"type": "http", "url": "https://h/x"}]}],
    }
    d = _plugin(tmp_path / "plugins", "mem", hooks)
    disc = _load(tmp_path, monkeypatch)
    plugin = next(p for p in disc.get_registry().plugins() if p.name == "mem")
    assert "hook event TeammateIdle is not supported in Ziro" in plugin.import_errors
    assert "agent hooks are not run in Ziro; use a prompt hook for a model decision" in plugin.import_errors
    assert "asyncRewake is not supported in Ziro; the hook runs as async" in plugin.import_errors
    http = next(c for c in plugin.components if c.kind == "hook" and c.payload["handler"].get("type") == "http")
    assert [g.kind for g in http.grants] == ["network"]
    trust.record_plugin_trust(plugin.id, d)
    specs = {s.name: s for s in disc.enabled_plugin_hook_specs()}
    events = sorted((s.cc.cc_event, s.event.value) for s in specs.values())
    assert ("PostToolUseFailure", "post_tool") in events and ("Stop", "post_turn") in events
    assert not any(e == "TeammateIdle" for e, _ in events) and len(specs) == 4  # agent handler skipped
    start = next(s for s in specs.values() if s.cc.cc_event == "SessionStart")
    assert start.cc.args == ["start"] and start.cc.run_async and start.timeout_s == 60
    assert start.matcher == "startup|resume" and start.env["CLAUDE_PLUGIN_ROOT"] == str(d)


def test_manifest_inline_hooks_surface(tmp_path, monkeypatch):
    monkeypatch.setenv("ZIRO_HOME", str(tmp_path / "home"))
    from ziro.core import trust
    d = _plugin(tmp_path / "plugins", "cave", None, manifest_hooks={"UserPromptSubmit": [{"hooks": [
        {"type": "command", "command": "node \"${CLAUDE_PLUGIN_ROOT}/t.js\"", "timeout": 5, "statusMessage": "Tracking"}]}]})
    disc = _load(tmp_path, monkeypatch)
    trust.record_plugin_trust(next(p.id for p in disc.get_registry().plugins() if p.name == "cave"), d)
    (spec,) = disc.enabled_plugin_hook_specs()
    assert spec.event.value == "pre_turn" and spec.cc.status_message == "Tracking" and spec.timeout_s == 5
    assert spec.name == "local~cave:UserPromptSubmit:0"


def test_untrusted_and_headless_hooks_stay_inert(tmp_path, monkeypatch):
    monkeypatch.setenv("ZIRO_HOME", str(tmp_path / "home"))
    from ziro.core import trust
    d = _plugin(tmp_path / "plugins", "mp", {"Stop": [{"hooks": [{"type": "command", "command": sys.executable}]}]})
    disc = _load(tmp_path, monkeypatch)
    assert disc.enabled_plugin_hook_specs() == []
    trust.record_plugin_trust(next(p.id for p in disc.get_registry().plugins()), d)
    assert disc.enabled_plugin_hook_specs(headless=True) == []
    monkeypatch.setenv("ZIRO_STRICT_SECURITY", "1")
    assert disc.enabled_plugin_hook_specs() == []


def test_headless_fold_yields_no_cc_spec(tmp_path, monkeypatch):
    monkeypatch.setenv("ZIRO_HOME", str(tmp_path / "home"))
    monkeypatch.delenv("ZIRO_STRICT_SECURITY", raising=False)
    from ziro.core import trust
    from ziro.graph.graph import _fold_plugin_hooks
    from ziro.hooks.models import HooksConfig
    d = _plugin(tmp_path / "plugins", "mp", {"Stop": [{"hooks": [{"type": "command", "command": "x"}]}]})
    disc = _load(tmp_path, monkeypatch)
    trust.record_plugin_trust(next(p.id for p in disc.get_registry().plugins()), d)
    live = _fold_plugin_hooks(HooksConfig(hooks=[]), None, headless=False)
    assert [h.cc.cc_event for h in live.hooks] == ["Stop"]
    assert _fold_plugin_hooks(HooksConfig(hooks=[]), None, headless=True).hooks == []


def test_trust_is_entry_aware_for_claude_code_plugins(tmp_path, monkeypatch):
    monkeypatch.setenv("ZIRO_HOME", str(tmp_path / "home"))
    monkeypatch.delenv("ZIRO_STRICT_SECURITY", raising=False)
    from ziro.core import trust
    from ziro.plugins import discovery
    cc = tmp_path / "cc"
    pdir = cc / "cache" / "mk" / "tool" / "1.0"
    (pdir / ".claude-plugin").mkdir(parents=True)
    (pdir / ".claude-plugin" / "plugin.json").write_text('{"name": "tool"}', encoding="utf-8")
    cc.joinpath("installed_plugins.json").write_text(json.dumps({"plugins": {"tool@mk": [
        {"installPath": str(pdir), "scope": "user"}]}}), encoding="utf-8")
    mk = cc / "marketplaces" / "mk" / ".claude-plugin"
    mk.mkdir(parents=True)
    entry = {"name": "tool", "strict": False, "hooks": {"Stop": [{"hooks": [{"type": "command", "command": "echo"}]}]}}
    mk.joinpath("marketplace.json").write_text(json.dumps({"plugins": [entry]}), encoding="utf-8")
    monkeypatch.setattr(discovery, "_REGISTRY", None)
    discovery.reload_registry(native_roots=[], claude_code_dir=cc, enabled_state={}, skills_dirs=[])
    plugin = next(p for p in discovery.get_registry().plugins() if p.id == "mk/tool")
    assert plugin.trust_entry
    trust.record_plugin_trust(plugin.id, pdir)  # hash without the entry: not the consent the user gave
    assert discovery.enabled_plugin_hook_specs() == []
    trust.record_plugin_trust(plugin.id, pdir, plugin.trust_entry)
    (spec,) = discovery.enabled_plugin_hook_specs()
    assert spec.cc.cc_event == "Stop" and spec.name == "mk~tool:Stop:0"


def test_unusable_matcher_and_duplicate_notes_surface_once(tmp_path, monkeypatch):
    h = {"type": "command", "command": "x"}
    _plugin(tmp_path / "plugins", "mp", {
        "PreToolUse": [{"matcher": "(", "hooks": [h]}, {"matcher": "*", "hooks": [h]}],
        "TeammateIdle": [{"hooks": [h]}, {"hooks": [h]}],
        "SessionStart": [{"hooks": [{"type": "command", "command": "y", "timeout": "soon"}]}],
    })
    disc = _load(tmp_path, monkeypatch)
    errors = disc.get_registry().plugins()[0].import_errors
    assert errors.count("hook event TeammateIdle is not supported in Ziro") == 1
    assert [e for e in errors if e.startswith("hook matcher")] == [
        "hook matcher ( is not usable in Ziro; the hook never matches"]
    assert "hook timeout is not valid in Ziro; the default applies" in errors


def test_plugin_hook_names_are_unique_and_skipped_handlers_keep_their_slot(tmp_path, monkeypatch):
    monkeypatch.setenv("ZIRO_HOME", str(tmp_path / "home"))
    from ziro.core import trust
    d = _plugin(tmp_path / "plugins", "mp", {"Stop": [{"hooks": [
        {"type": "agent", "prompt": "p"}, {"type": "command", "command": "a"}, {"type": "command", "command": "b"}]}]})
    disc = _load(tmp_path, monkeypatch)
    trust.record_plugin_trust(next(p.id for p in disc.get_registry().plugins()), d)
    assert [s.name for s in disc.enabled_plugin_hook_specs()] == ["local~mp:Stop:1", "local~mp:Stop:2"]
    assert all(Path(s.cc.plugin_root) == d for s in disc.enabled_plugin_hook_specs())


def test_hook_spec_names_use_the_full_plugin_id():
    from ziro.plugins.discovery import _cc_hook_spec
    from ziro.plugins.models import Plugin
    a = _cc_hook_spec(Plugin(id="mk1/tool", name="tool"), Path("/p"), "Stop", "*", {"command": "x"}, 0)
    b = _cc_hook_spec(Plugin(id="mk2/tool", name="tool"), Path("/p"), "Stop", "*", {"command": "x"}, 0)
    assert a is not None and b is not None and a.name != b.name and "/" not in a.name
