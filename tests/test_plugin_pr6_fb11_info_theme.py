"""PR 6 fix batch 11, info and theme group: one regression test per finding."""
from __future__ import annotations

import json
import random
from pathlib import Path

import pytest

from tests.plugin_fx import consent_ledger, plugin_env  # noqa: F401
from tests.test_plugin_bundles import _zip
from ziro.core import trust
from ziro.plugins import discovery
from ziro.plugins.extras import extras_lines
from ziro.plugins.models import PluginSource
from ziro.plugins.registry import PluginRegistry

BUNDLE = {
    "manifest_version": "0.3", "name": "weather", "version": "1.0.0",
    "server": {"type": "node", "entry_point": "server/index.js", "mcp_config": {
        "command": "node", "args": ["${__dirname}/server/index.js"]}},
}


def _plugin(tmp_path: Path, monkeypatch, *, ref: str = "./w.mcpb", archive: bool = True,
            manifest: dict | None = None, trusted: bool = True):
    """A plugin that declares one bundle, registered (and trusted) like an install."""
    from ziro.plugins.adapters.import_claude_code import import_claude_code
    from ziro.plugins.bundles import CACHE_DIR, archive_path

    monkeypatch.delenv("ZIRO_STRICT_SECURITY", raising=False)
    d = tmp_path / "wb"
    (d / ".claude-plugin").mkdir(parents=True)
    (d / ".claude-plugin" / "plugin.json").write_text(
        json.dumps({"name": "wb", "version": "1.0.0", "mcpServers": ref}), encoding="utf-8")
    if archive:
        target = d / ref if not ref.startswith("https://") else archive_path(d, ref, d / CACHE_DIR)
        assert target is not None
        target.parent.mkdir(parents=True, exist_ok=True)
        _zip(target, {"manifest.json": json.dumps(manifest or BUNDLE), "server/index.js": "//"})
    plugin = import_claude_code(d, source=PluginSource(kind="local", locator=str(d)))
    reg = PluginRegistry()
    reg.add(plugin)
    monkeypatch.setattr(discovery, "_REGISTRY", reg)
    if trusted:
        consent_ledger(plugin.id, d)  # a staged install: its bundle extraction lives in the tree
        assert trust.record_plugin_trust(plugin.id, d)
    return plugin, d


def _bundle_line(plugin, **kw) -> str:
    [line] = [s.strip() for s in extras_lines(plugin, **kw) if "Bundled MCP server" in s]
    return line


def _runtime_launches(plugin, **kw) -> bool:
    active = discovery.effective_active_ids(kw.get("thread_id"))
    servers = discovery.enabled_plugin_mcp_servers(headless=kw.get("headless", False), active_ids=active)
    return any(k.startswith(plugin.id.rsplit("/", 1)[-1] + ":") for k in servers)


def test_a_verified_bundle_the_runtime_launches_is_active(tmp_path, monkeypatch, plugin_env):
    plugin, _ = _plugin(tmp_path, monkeypatch)
    assert _runtime_launches(plugin)
    assert _bundle_line(plugin).endswith("[active]")


def test_a_bundle_whose_archive_is_absent_is_not_active(tmp_path, monkeypatch, plugin_env):
    plugin, d = _plugin(tmp_path, monkeypatch)
    (d / "w.mcpb").unlink()  # downloaded or shipped, then gone: the runtime refuses it
    assert trust.record_plugin_trust(plugin.id, d)
    assert not _runtime_launches(plugin)
    line = _bundle_line(plugin)
    assert "[active]" not in line and "not found" in line


def test_a_bundle_from_a_host_the_policy_blocks_is_not_active(tmp_path, monkeypatch, plugin_env):
    url = "https://h.example/w.mcpb"
    plugin, _ = _plugin(tmp_path, monkeypatch, ref=url)
    assert _bundle_line(plugin).endswith("[active]")
    settings = plugin_env / "userhome" / ".claude" / "settings.json"
    settings.parent.mkdir(parents=True, exist_ok=True)
    settings.write_text(json.dumps({
        "blockedMarketplaces": [{"source": "hostPattern", "hostPattern": r"^h\.example$"}],
    }), encoding="utf-8")
    assert not _runtime_launches(plugin)
    line = _bundle_line(plugin)
    assert "[active]" not in line and "blocked" in line


def test_a_bundle_with_a_required_option_unset_is_not_active(tmp_path, monkeypatch, plugin_env):
    manifest = {**BUNDLE, "user_config": {"api_key": {"type": "string", "title": "Key", "required": True}}}
    plugin, _ = _plugin(tmp_path, monkeypatch, manifest=manifest)
    assert not _runtime_launches(plugin)
    line = _bundle_line(plugin)
    assert "[active]" not in line and "needs configuration" in line


def test_a_thread_override_turns_the_extras_off_for_that_thread(tmp_path, monkeypatch, plugin_env):
    plugin, _ = _plugin(tmp_path, monkeypatch)
    (_, d) = (plugin, Path(plugin.source.locator))  # type: ignore[union-attr]
    (d / "bin").mkdir()
    (d / "bin" / "tool").write_text("#!/bin/sh\n", encoding="utf-8")
    assert trust.record_plugin_trust(plugin.id, d)
    plugin.has_bin = True
    monkeypatch.setattr(
        discovery, "thread_plugin_overrides",
        lambda thread_id: {plugin.id: False} if thread_id == "t1" else {})
    assert _bundle_line(plugin, thread_id="t2").endswith("[active]")
    off = [s for s in extras_lines(plugin, thread_id="t1") if "bin/" in s or "Bundled" in s]
    assert len(off) == 2 and all("[off: plugin disabled]" in s for s in off), off
    # the policy gate (plugin-config) is applied too
    from ziro.spec import PluginConfig

    assert all("[off: plugin disabled]" in s
               for s in extras_lines(plugin, gate=PluginConfig(enabled=False)) if "bin/" in s)


def test_a_headless_session_does_not_call_a_bundle_active(tmp_path, monkeypatch, plugin_env):
    plugin, _ = _plugin(tmp_path, monkeypatch)
    assert "[active]" not in _bundle_line(plugin, headless=True)


def test_plugins_info_passes_the_session_thread_and_headless(tmp_path, monkeypatch, plugin_env):
    from rich.console import Console

    from ziro_cli.commands.builtins import _plugins_info

    plugin, _ = _plugin(tmp_path, monkeypatch)
    monkeypatch.setattr(
        discovery, "thread_plugin_overrides",
        lambda thread_id: {plugin.id: False} if thread_id == "t1" else {})

    class Session:
        thread_id = "t1"
        interactive = True

    console = Console(record=True, width=200)
    _plugins_info(Session(), plugin.id, console)  # type: ignore[arg-type]
    text = console.export_text()
    assert "Bundled MCP server" in text and "[off: plugin disabled]" in text


def test_a_bin_dir_that_was_deleted_says_missing(tmp_path, monkeypatch, plugin_env):
    plugin, d = _plugin(tmp_path, monkeypatch)
    plugin.has_bin = True
    line = next(s for s in extras_lines(plugin) if "bin/" in s)
    assert "[off: bin/ missing]" in line


def test_the_env_scan_helper_has_no_dead_url_policy_function():
    import ziro.plugins.extras as E

    assert not hasattr(E, "_url_policy_refusal")


# --- the theme guard judges the FINAL palette --------------------------------------


def test_a_repaired_light_palette_meets_its_own_check():
    from ziro_cli.tui.cc_theme import LIGHT_BASE, contrast_failures, translate_cc_theme

    for background in ("#ffff00", "#f5f5dc", "#ffeb3b"):
        pal, _ = translate_cc_theme(
            {"base": "light", "overrides": {"background": background}},
            theme_id="p:x", slug="x", label="x")
        assert pal is not None
        assert contrast_failures(pal, LIGHT_BASE) == [], background


def test_random_hex_themes_never_fail_their_own_check():
    from ziro_cli.tui.cc_theme import BUILTIN_ZIRO, CC_KEY_TO_SLOT, LIGHT_BASE, contrast_failures, translate_cc_theme

    rng = random.Random(1)
    for base, used in (("dark", BUILTIN_ZIRO), ("light", LIGHT_BASE), (None, BUILTIN_ZIRO)):
        for _ in range(600):
            overrides = {k: "#%06x" % rng.randrange(1 << 24) for k in CC_KEY_TO_SLOT if rng.random() < 0.5}
            data: dict = {"overrides": overrides}
            if base:
                data["base"] = base
            pal, _ = translate_cc_theme(data, theme_id="p:x", slug="x", label="x")
            assert pal is not None
            assert contrast_failures(pal, used) == [], (base, overrides)


def test_a_colour_name_is_refused_because_its_contrast_cannot_be_measured():
    from ziro_cli.tui.cc_theme import BUILTIN_ZIRO, translate_cc_theme

    pal, notes = translate_cc_theme({"overrides": {"claude": "red"}}, theme_id="p:x", slug="x", label="x")
    assert pal is not None and pal.primary == BUILTIN_ZIRO.primary
    assert any("colour name" in n and "hex" in n for n in notes)


# --- the REPL re-applies the theme after /plugins and /plugin -------------------------


def test_the_repl_reapplies_the_theme_after_a_plugin_command(monkeypatch):
    from rich.console import Console

    from ziro_cli.commands import builtins as B
    from ziro_cli.commands.registry import CommandResult

    calls: list[str] = []
    monkeypatch.setattr(B, "_plugins_run", lambda session, arg, console: (calls.append("run"), CommandResult())[1])
    monkeypatch.setattr(B, "_reapply_active_theme", lambda console: calls.append("theme"))
    result = B._plugins(object(), "update local/x", Console())  # type: ignore[arg-type]
    assert isinstance(result, CommandResult)
    assert calls == ["run", "theme"]
    # a failing repaint never fails the command (the repaint itself never raises)
    from ziro_cli.tui import theme

    monkeypatch.undo()
    monkeypatch.setattr(B, "_plugins_run", lambda session, arg, console: CommandResult())
    monkeypatch.setattr(theme, "refresh_active", lambda: 1 / 0)
    assert isinstance(B._plugins(object(), "list", Console()), CommandResult)  # type: ignore[arg-type]


@pytest.mark.parametrize("name", ["plugins", "plugin"])
def test_both_plugin_command_names_go_through_the_wrapper(name):
    from ziro_cli.commands import builtins as B
    from ziro_cli.commands.registry import CommandRegistry

    reg = CommandRegistry()
    B.register_builtins(reg)
    assert reg.get(name).handler is B._plugins  # type: ignore[union-attr]
