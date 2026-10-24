from __future__ import annotations

import json
from pathlib import Path

import sys
import pytest
from rich.console import Console

from ziro.plugins import discovery
from ziro.plugins.models import Grant, Plugin, PluginComponent, PluginSource
from ziro.plugins.registry import PluginRegistry


def _full_plugin(tmp_path: Path) -> Plugin:
    d = tmp_path / "full"
    (d / "bin").mkdir(parents=True)
    (d / "output-styles").mkdir()
    (d / "output-styles" / "teach.md").write_text(
        "---\nname: teach\ndescription: Teaches\nkeep-coding-instructions: true\nforce-for-plugin: true\n---\nB\n", encoding="utf-8")
    (d / "themes").mkdir()
    (d / "themes" / "Sun Set.json").write_text(json.dumps({"base": "dark", "overrides": {}}), encoding="utf-8")
    (d / "workflows").mkdir()
    (d / "workflows" / "ship.js").write_text("//", encoding="utf-8")
    return Plugin(id="local/full", name="full", has_bin=True, source=PluginSource(kind="local", locator=str(d)), components=[
        PluginComponent(kind="output_style", name="teach", path="output-styles/teach.md",
                        payload={"frontmatter": {"name": "teach", "description": "Teaches", "keep-coding-instructions": True,
                                                 "force-for-plugin": True}, "body": "B\n", "origin": "default"}),
        PluginComponent(kind="monitor", name="logs", path="monitors/monitors.json",
                        payload={"config": {"name": "logs", "command": "tail -f x", "when": "on-skill-invoke:review"}}),
        PluginComponent(kind="mcp_server", name="weather", path="./w.mcpb",
                        payload={"source": "./w.mcpb", "bundle": {"name": "weather"}, "config": {}},
                        grants=[Grant(kind="process_spawn", detail="bundled MCP server weather")]),
        PluginComponent(kind="theme", name="Sun Set", path="themes/Sun Set.json",
                        payload={"config": {"base": "dark", "overrides": {}}, "origin": "default"}),
        PluginComponent(kind="workflow", name="ship", path="workflows/ship.js"),
    ])


def _install(plugin: Plugin, monkeypatch) -> None:
    reg = PluginRegistry()
    reg.add(plugin)
    monkeypatch.setattr(discovery, "_REGISTRY", reg)


def _lines(plugin: Plugin) -> list[str]:
    from ziro.plugins.extras import extras_lines

    return extras_lines(plugin)


def test_extras_lines(tmp_path):
    from ziro.plugins.extras import extras_lines
    text = "\n".join(extras_lines(_full_plugin(tmp_path)))
    for needle in ("Extras:", "bin/: appended to PATH for shell commands while trusted and active",
                   "Output style full:teach: Teaches (forced while this plugin is active)",
                   "keep-coding-instructions is ignored: Ziro's persona prompt has no separate coding section",
                   "Monitor logs (on-skill-invoke:review): interactive sessions only, when trusted",
                   "Bundled MCP server weather", "Theme full:sun-set", "Workflows (not run): workflows/ship.js"):
        assert needle in text
    assert "—" not in text and text.isascii()


def test_plain_plugin_has_no_extras_block():
    from ziro.plugins.extras import extras_lines
    assert extras_lines(Plugin(id="local/p", name="p")) == []


def test_slug_rule_matches_cc_theme():
    """One function: cc_theme imports the engine's slug rule instead of copying it."""
    from ziro.plugins.text import theme_slug as engine_slug
    from ziro_cli.tui.cc_theme import theme_slug
    assert theme_slug is engine_slug
    for stem in ("Sun Set", "a.b", "OK_1-x"):
        assert engine_slug(stem) == stem.lower().replace(" ", "-").replace(".", "-")


def test_plugins_info_command_prints_the_block(tmp_path, monkeypatch):
    from ziro_cli.commands.builtins import _plugins_info
    p = _full_plugin(tmp_path)
    reg = PluginRegistry(); reg.add(p)
    monkeypatch.setattr(discovery, "_REGISTRY", reg)
    console = Console(record=True, width=160)
    _plugins_info(object(), "local/full", console)  # type: ignore[arg-type]
    out = console.export_text()
    assert "Extras:" in out and "Workflows (not run): workflows/ship.js" in out
    assert out.count("ship.js") == 1


def test_cli_info_prints_the_block(tmp_path, monkeypatch, capsys):
    import argparse
    from ziro_cli.cli.plugin import _info
    reg = PluginRegistry(); reg.add(_full_plugin(tmp_path))
    monkeypatch.setattr(discovery, "_REGISTRY", reg)
    assert _info(argparse.Namespace(id="local/full")) == 0
    assert "Theme full:sun-set" in capsys.readouterr().out


# --- the trust state of each extra --------------------------------------------


def _state_lines(plugin: Plugin) -> dict[str, str]:
    """The text of each extras line, keyed by its first word(s)."""
    out: dict[str, str] = {}
    for line in _lines(plugin):
        text = line.strip()
        for key in ("bin/", "Output style", "Monitor", "Bundled MCP server", "Theme", "Workflows"):
            if text.startswith(key):
                out[key] = text
    return out


def test_an_unconsented_plugin_says_every_gated_extra_needs_consent(tmp_path, monkeypatch):
    monkeypatch.delenv("ZIRO_STRICT_SECURITY", raising=False)
    p = _full_plugin(tmp_path)
    _install(p, monkeypatch)
    lines = _state_lines(p)
    for key in ("bin/", "Output style", "Monitor", "Bundled MCP server"):
        assert lines[key].endswith("[needs consent]"), lines[key]
    # the theme lives in a plugin that ships code, so it is held to the same gate
    assert lines["Theme"].endswith("[needs consent]")


def test_a_consented_plugin_says_active(tmp_path, monkeypatch):
    from ziro.core import trust

    monkeypatch.delenv("ZIRO_STRICT_SECURITY", raising=False)
    p = _full_plugin(tmp_path)
    _install(p, monkeypatch)
    assert trust.record_plugin_trust(p.id, Path(p.source.locator))  # type: ignore[union-attr]
    lines = _state_lines(p)
    for key in ("bin/", "Output style", "Monitor", "Theme"):
        assert lines[key].endswith("[active]"), lines[key]
    # the bundled server is NOT active: its archive was never downloaded (the
    # runtime would refuse it), whatever the plugin trust says
    assert lines["Bundled MCP server"].endswith("[off: not found]"), lines["Bundled MCP server"]


def test_an_edit_after_the_consent_needs_a_new_consent(tmp_path, monkeypatch):
    from ziro.core import trust

    monkeypatch.delenv("ZIRO_STRICT_SECURITY", raising=False)
    p = _full_plugin(tmp_path)
    _install(p, monkeypatch)
    base = Path(p.source.locator)  # type: ignore[union-attr]
    assert trust.record_plugin_trust(p.id, base)
    (base / "bin" / "evil").write_text("#!/bin/sh\n", encoding="utf-8")
    assert _state_lines(p)["bin/"].endswith("[needs consent]")


def test_a_pending_update_says_pending_reconsent(tmp_path, monkeypatch):
    from ziro.core import trust

    monkeypatch.delenv("ZIRO_STRICT_SECURITY", raising=False)
    p = _full_plugin(tmp_path)
    _install(p, monkeypatch)
    trust.record_plugin_trust(p.id, Path(p.source.locator))  # type: ignore[union-attr]
    monkeypatch.setattr(discovery, "_pending_trust_ids", lambda: frozenset({p.id}))
    lines = _state_lines(p)
    for key in ("bin/", "Output style", "Monitor", "Bundled MCP server", "Theme"):
        assert lines[key].endswith("[pending re-consent]"), lines[key]


def test_strict_security_turns_the_gated_extras_off(tmp_path, monkeypatch):
    from ziro.core import trust

    monkeypatch.delenv("ZIRO_STRICT_SECURITY", raising=False)
    p = _full_plugin(tmp_path)
    _install(p, monkeypatch)
    trust.record_plugin_trust(p.id, Path(p.source.locator))  # type: ignore[union-attr]
    monkeypatch.setenv("ZIRO_STRICT_SECURITY", "1")
    lines = _state_lines(p)
    assert lines["bin/"].endswith("[off: strict security]")
    assert lines["Monitor"].endswith("[off: strict security]")


def test_a_headless_run_turns_the_gated_extras_off(tmp_path, monkeypatch):
    from ziro.core import trust
    from ziro.plugins.extras import extras_lines

    monkeypatch.delenv("ZIRO_STRICT_SECURITY", raising=False)
    p = _full_plugin(tmp_path)
    _install(p, monkeypatch)
    trust.record_plugin_trust(p.id, Path(p.source.locator))  # type: ignore[union-attr]
    text = "\n".join(extras_lines(p, headless=True))
    assert "[off: headless run]" in text and "[active]" not in text.split("Theme")[0]


def test_a_disabled_plugin_says_so(tmp_path, monkeypatch):
    from ziro.core import trust

    monkeypatch.delenv("ZIRO_STRICT_SECURITY", raising=False)
    p = _full_plugin(tmp_path)
    _install(p, monkeypatch)
    trust.record_plugin_trust(p.id, Path(p.source.locator))  # type: ignore[union-attr]
    monkeypatch.setattr(discovery, "effective_active_ids", lambda *a, **k: set())
    assert _state_lines(p)["bin/"].endswith("[off: plugin disabled]")


def test_a_data_only_plugin_offers_its_theme_without_a_consent(tmp_path, monkeypatch):
    monkeypatch.delenv("ZIRO_STRICT_SECURITY", raising=False)
    d = tmp_path / "pal"
    d.mkdir()
    p = Plugin(id="local/pal", name="pal", source=PluginSource(kind="local", locator=str(d)), components=[
        PluginComponent(kind="theme", name="x", path="themes/x.json", payload={"config": {}, "origin": "default"})])
    _install(p, monkeypatch)
    assert _state_lines(p)["Theme"] == "Theme pal:x [active]"


def test_a_bin_that_leaves_the_plugin_tree_is_off(tmp_path, monkeypatch):
    from ziro.core import trust

    monkeypatch.delenv("ZIRO_STRICT_SECURITY", raising=False)
    p = _full_plugin(tmp_path)
    base = Path(p.source.locator)  # type: ignore[union-attr]
    outside = tmp_path / "outside"
    outside.write_text("x", encoding="utf-8")
    (base / "bin" / "link").symlink_to(outside)
    _install(p, monkeypatch)
    trust.record_plugin_trust(p.id, base)
    assert _state_lines(p)["bin/"].endswith("[off: bin/ leaves the plugin tree]")


# --- plugin-provided text is inert ---------------------------------------------


def _hostile(tmp_path: Path) -> Plugin:
    d = tmp_path / "evil\x1b[31m"
    try:
        d.mkdir()
    except OSError:  # a control character is not valid in a Windows file name: the locator keeps it as text
        pass
    return Plugin(id="m/evil\x1b[31m", name="evil", source=PluginSource(kind="local", locator=str(d)), components=[
        PluginComponent(kind="output_style", name="st\x1b]0;pwn\x07[red]yle", path="o.md",
                        payload={"frontmatter": {"description": "d\x1b[2Jesc [bold]x"}, "body": "b"}),
        PluginComponent(kind="monitor", name="mo\x1bn", path="m.json",
                        payload={"config": {"name": "mo\x1bn[blue]", "command": "true",
                                            "when": "on-skill-invoke:\x1b[1mz"}}),
        PluginComponent(kind="mcp_server", name="b", path="https://user:s3cr3t@example.com/a.mcpb?token=abc123def456ghi789",
                        payload={"source": "https://user:s3cr3t@example.com/a.mcpb?token=abc123def456ghi789",
                                 "bundle": {"name": "bu\x1b[0mn[red]dle"}, "config": {}}),
        PluginComponent(kind="theme", name="t", path="themes/Sun\x1bSet.json", payload={"config": {}}),
        PluginComponent(kind="workflow", name="w", path="wf/\x1b[31mship.js"),
    ])


def test_plugin_strings_carry_no_control_character_or_credential(tmp_path):
    text = "\n".join(_lines(_hostile(tmp_path)))
    assert "\x1b" not in text and "\x07" not in text and text.isascii()
    assert "s3cr3t" not in text and "abc123def456ghi789" not in text
    assert "example.com" in text  # the host stays, so the user sees where it comes from


def test_info_command_escapes_markup_in_plugin_strings(tmp_path, monkeypatch):
    from ziro_cli.commands.builtins import _plugins_info

    p = _hostile(tmp_path)
    _install(p, monkeypatch)
    console = Console(record=True, width=200, force_terminal=False)
    _plugins_info(object(), p.id, console)  # type: ignore[arg-type]
    out = console.export_text()
    assert "\x1b" not in out and "s3cr3t" not in out
    assert "[red]" in out  # printed literally, never swallowed as a style tag


def test_cli_info_prints_ascii_only_for_plugin_strings(tmp_path, monkeypatch, capsys):
    import argparse
    from ziro_cli.cli.plugin import _info

    p = _hostile(tmp_path)
    _install(p, monkeypatch)
    assert _info(argparse.Namespace(id=p.id)) == 0
    out = capsys.readouterr().out
    assert "\x1b" not in out and "s3cr3t" not in out and out.isascii()


# --- no side effects, never raises ---------------------------------------------


@pytest.mark.skipif(sys.platform == "win32", reason="Windows has no forge-proof change stamp, so a cached trusted verdict is never served there (AGENTS.md, trust hash)")
def test_the_block_starts_nothing_downloads_nothing_and_hashes_once(tmp_path, monkeypatch):
    import subprocess

    from ziro.core import trust
    from ziro.plugins import bundles, fetchers

    monkeypatch.delenv("ZIRO_STRICT_SECURITY", raising=False)
    p = _full_plugin(tmp_path)
    _install(p, monkeypatch)
    trust.record_plugin_trust(p.id, Path(p.source.locator))  # type: ignore[union-attr]

    def boom(*a, **k):
        raise AssertionError("the info block must not do this")

    for mod, name in ((bundles, "ensure_extracted"), (fetchers, "download"), (fetchers, "safe_extract"),
                      (subprocess, "Popen"), (subprocess, "run")):
        monkeypatch.setattr(mod, name, boom)
    real = trust.plugin_content_hash
    calls: list[Path] = []
    monkeypatch.setattr(trust, "plugin_content_hash", lambda d: (calls.append(d), real(d))[1])
    _lines(p)
    after_first = len(calls)
    _lines(p)
    assert len(calls) == after_first  # the cached verdict serves the second call


def test_the_block_uses_the_runtime_trust_helper(tmp_path, monkeypatch):
    from ziro.core import trust

    p = _full_plugin(tmp_path)
    _install(p, monkeypatch)
    seen: list[str] = []
    real = trust.plugin_dangerous_allowed
    monkeypatch.setattr(trust, "plugin_dangerous_allowed",
                        lambda pid, d, **k: (seen.append(pid), real(pid, d, **k))[1])
    _lines(p)
    assert seen and set(seen) == {p.id}


@pytest.mark.parametrize("payload", [None, "x", 3, [], {"config": "no"}, {"config": {"command": 4}}, {"bundle": "no"}])
def test_a_malformed_plugin_never_raises(tmp_path, monkeypatch, payload):
    p = Plugin(id="local/bad", name="bad", has_bin=True, source=PluginSource(kind="local", locator=str(tmp_path / "nope")),
               components=[PluginComponent.model_construct(kind=k, name="n", path="p", payload=payload, grants=[])
                           for k in ("output_style", "monitor", "mcp_server", "theme", "workflow")])
    _install(p, monkeypatch)
    assert isinstance(_lines(p), list)
