"""F33.3: prompt-macro slash-commands from plugin ``commands/*.md``."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

from ziro_cli.commands.prompt_macros import (
    expand_template,
    make_prompt_command,
    register_plugin_prompt_commands,
)
from ziro_cli.commands.registry import Command, CommandRegistry, CommandResult


# --- interpolation ----------------------------------------------------------

def test_expand_arguments():
    assert expand_template("Hello $ARGUMENTS!", "world") == "Hello world!"


def test_expand_positional():
    assert expand_template("$1 loves $2", "alice bob") == "alice loves bob"


def test_expand_missing_positional_is_empty():
    assert expand_template("[$1][$2]", "solo") == "[solo][]"


def test_expand_quoted_positional():
    assert expand_template("$1 / $2", '"two words" tail') == "two words / tail"


def test_expand_at_file_inlines(tmp_path: Path, monkeypatch):
    from ziro.core import paths

    monkeypatch.setattr(paths, "PROJECT_ROOT", tmp_path)
    (tmp_path / "note.txt").write_text("FILE-BODY", encoding="utf-8")
    assert expand_template("see @note.txt end", "") == "see FILE-BODY end"


def test_expand_at_file_missing_kept_literal(tmp_path: Path, monkeypatch):
    from ziro.core import paths

    monkeypatch.setattr(paths, "PROJECT_ROOT", tmp_path)
    assert expand_template("x @nope.txt y", "") == "x @nope.txt y"


def test_expand_at_file_traversal_rejected(tmp_path: Path, monkeypatch):
    from ziro.core import paths

    monkeypatch.setattr(paths, "PROJECT_ROOT", tmp_path / "root")
    (tmp_path / "root").mkdir()
    (tmp_path / "secret.txt").write_text("SECRET", encoding="utf-8")
    # ../secret.txt escapes the project root → token left verbatim, no read.
    out = expand_template("leak @../secret.txt", "")
    assert "SECRET" not in out
    assert "@../secret.txt" in out


# --- command builder --------------------------------------------------------

def test_make_prompt_command_sets_pending_human(monkeypatch):
    from ziro.plugins import discovery

    monkeypatch.setattr(discovery, "effective_active_ids", lambda tid, gate=None: {"mp/mp"})
    cmd = make_prompt_command("mp:greet", "Hi $ARGUMENTS", "greeter", "mp/mp")
    session = SimpleNamespace(pending_human=None, thread_id="t1")
    res = cmd.handler(session, "there", console=None)  # type: ignore[arg-type]
    assert isinstance(res, CommandResult)
    assert res.handled is True and res.quit is False
    assert session.pending_human is not None
    # content is exactly the expanded template — NO injected environment note (removed;
    # it made the model write long meta essays). The tag drives the compact chip.
    assert session.pending_human.content == "Hi there"
    assert session.pending_human.additional_kwargs == {
        "ziro_plugin_command": "mp:greet", "ziro_plugin_args": "there",
    }


def test_make_prompt_command_declines_when_plugin_inactive(monkeypatch):
    """Thread-scoped plugins: the macro is DECLINED (no turn queued) when its owning
    plugin is inactive for the session's current thread — see test_plugin_macro_gate.py
    for the full RED/GREEN pair; this one confirms the console notice too."""
    from ziro.plugins import discovery

    monkeypatch.setattr(discovery, "effective_active_ids", lambda tid, gate=None: set())
    cmd = make_prompt_command("mp:greet", "Hi $ARGUMENTS", "greeter", "mp/mp")
    session = SimpleNamespace(pending_human=None, thread_id="t1")
    printed = []
    console = SimpleNamespace(print=lambda *a, **k: printed.append(" ".join(str(x) for x in a)))
    res = cmd.handler(session, "there", console)  # type: ignore[arg-type]
    assert isinstance(res, CommandResult)
    assert session.pending_human is None
    assert printed and "mp/mp" in printed[0]


def test_plugin_command_label():
    from ziro_cli.commands.prompt_macros import plugin_command_label

    assert plugin_command_label("caveman:cs-caveman", "hi") == "▶ plugin · caveman:cs-caveman: hi"
    assert plugin_command_label("mp:x", "") == "▶ plugin · mp:x"
    assert plugin_command_label("mp:x") == "▶ plugin · mp:x"


def test_make_prompt_command_metadata():
    cmd = make_prompt_command("mp:greet", "t", "one line\nsecond", "mp/mp")
    assert cmd.name == "mp:greet"
    assert cmd.category == "tools"
    assert cmd.help == "one line"  # first line only


def test_make_prompt_command_tagged_as_plugin_source():
    cmd = make_prompt_command("mp:greet", "t", "d", "mp/mp")
    assert cmd.source == "plugin"


# --- registry wiring --------------------------------------------------------

def _make_plugin_with_command(root: Path, plugin: str, cmd: str, template: str) -> Path:
    d = root / plugin
    (d / ".claude-plugin").mkdir(parents=True)
    (d / ".claude-plugin" / "plugin.json").write_text(f'{{"name":"{plugin}"}}', encoding="utf-8")
    (d / "commands").mkdir()
    (d / "commands" / f"{cmd}.md").write_text(
        f"---\ndescription: macro\n---\n{template}\n", encoding="utf-8")
    return d


def test_register_surfaces_enabled_plugin_command(tmp_path: Path, monkeypatch):
    from ziro.plugins import discovery

    monkeypatch.setattr(discovery, "_REGISTRY", None)
    _make_plugin_with_command(tmp_path / "plugins", "mp", "greet", "Hi $ARGUMENTS")
    monkeypatch.setattr(
        discovery, "get_registry",
        lambda: discovery.reload_registry(
            native_roots=[tmp_path / "plugins"], claude_code_dir=tmp_path / "n",
            enabled_state={}),
    )

    reg = CommandRegistry()
    added = register_plugin_prompt_commands(reg)
    assert added == 1
    assert reg.get("mp:greet") is not None


def test_register_control_wins_name_clash(tmp_path: Path, monkeypatch):
    from ziro.plugins import discovery

    monkeypatch.setattr(discovery, "_REGISTRY", None)
    _make_plugin_with_command(tmp_path / "plugins", "mp", "greet", "PLUGIN")
    monkeypatch.setattr(
        discovery, "get_registry",
        lambda: discovery.reload_registry(
            native_roots=[tmp_path / "plugins"], claude_code_dir=tmp_path / "n",
            enabled_state={}),
    )

    reg = CommandRegistry()
    sentinel = Command(name="mp:greet", help="native", handler=lambda s, a, c: CommandResult())
    reg.register(sentinel)
    added = register_plugin_prompt_commands(reg)
    assert added == 0
    assert reg.get("mp:greet") is sentinel  # native untouched


def test_register_empty_without_registry(monkeypatch):
    from ziro.plugins import discovery

    monkeypatch.setattr(discovery, "get_registry", lambda: None)
    monkeypatch.setattr(discovery, "enabled_plugin_command_specs", lambda: [])
    reg = CommandRegistry()
    assert register_plugin_prompt_commands(reg) == 0
