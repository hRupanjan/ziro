"""F33.3: prompt-macro slash-commands from plugin ``commands/*.md``."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

from ziro.skills.frontmatter import substitute_arguments
from ziro_cli.commands.prompt_macros import (
    _inline_files,
    make_prompt_command,
    register_plugin_prompt_commands,
)
from ziro_cli.commands.registry import Command, CommandRegistry, CommandResult


# --- interpolation ----------------------------------------------------------

def test_expand_arguments():
    assert substitute_arguments("Hello $ARGUMENTS!", "world", names=()) == "Hello world!"


def test_expand_positional():
    assert substitute_arguments("$0 loves $1", "alice bob", names=()) == "alice loves bob"


def test_expand_missing_positional_is_empty():
    assert substitute_arguments("[$0][$1]", "solo", names=()) == "[solo][]"


def test_expand_quoted_positional():
    assert substitute_arguments("$0 / $1", '"two words" tail', names=()) == "two words / tail"


def test_expand_at_file_inlines(tmp_path: Path, monkeypatch):
    from ziro.core import paths

    monkeypatch.setattr(paths, "PROJECT_ROOT", tmp_path)
    (tmp_path / "note.txt").write_text("FILE-BODY", encoding="utf-8")
    assert _inline_files("see @note.txt end") == "see FILE-BODY end"


def test_expand_at_file_missing_kept_literal(tmp_path: Path, monkeypatch):
    from ziro.core import paths

    monkeypatch.setattr(paths, "PROJECT_ROOT", tmp_path)
    assert _inline_files("x @nope.txt y") == "x @nope.txt y"


def test_expand_at_file_traversal_rejected(tmp_path: Path, monkeypatch):
    from ziro.core import paths

    monkeypatch.setattr(paths, "PROJECT_ROOT", tmp_path / "root")
    (tmp_path / "root").mkdir()
    (tmp_path / "secret.txt").write_text("SECRET", encoding="utf-8")
    # ../secret.txt escapes the project root → token left verbatim, no read.
    out = _inline_files("leak @../secret.txt")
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
        "ziro_plugin_command": "mp:greet", "ziro_plugin_args": "there", "ziro_plugin_id": "mp/mp",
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


# --- invocables, D95 0-based standard, D87 override tag ---------------------

def test_plugin_macro_is_zero_based_and_expand_template_is_gone(monkeypatch):
    import ziro_cli.commands.prompt_macros as pm
    from ziro.plugins import discovery

    monkeypatch.setattr(discovery, "effective_active_ids", lambda tid, gate=None: {"mp/mp"})
    cmd = make_prompt_command("mp:pair", "$0 loves $1", "pair", "mp/mp")
    session = SimpleNamespace(pending_human=None, pending_macro=None, thread_id="t1")
    cmd.handler(session, "alice bob", console=None)  # type: ignore[arg-type]
    assert session.pending_human.content == "alice loves bob"
    assert not hasattr(pm, "expand_template")


def test_inline_skill_tags_turn_overrides(tmp_path, monkeypatch):
    from ziro.graph.state import TURN_OVERRIDES_KEY
    from ziro.plugins import discovery
    from ziro.plugins.frontmatter import SkillFrontmatter
    from ziro.plugins.invocables import PluginInvocable
    from ziro_cli.commands.prompt_macros import make_invocable_command

    monkeypatch.setattr(discovery, "effective_active_ids", lambda tid, gate=None: {"local/mp"})
    inv = PluginInvocable(name="mp:deep", kind="skill", plugin_id="local/mp", plugin_root=tmp_path, body="go",
                          frontmatter=SkillFrontmatter(model="opus", effort="high"), description="",
                          argument_hint="", skill_dir=None)
    session = SimpleNamespace(pending_human=None, pending_macro=None, thread_id="t1")
    make_invocable_command(inv).handler(session, "", console=None)  # type: ignore[arg-type]
    assert session.pending_human.additional_kwargs[TURN_OVERRIDES_KEY] == {"model": "${PLANNING_MODEL}", "effort": "high"}


def test_unconsumed_arguments_appended_to_macro(monkeypatch):
    from ziro.plugins import discovery

    monkeypatch.setattr(discovery, "effective_active_ids", lambda tid, gate=None: {"mp/mp"})
    cmd = make_prompt_command("mp:go", "DO IT", "go", "mp/mp")
    session = SimpleNamespace(pending_human=None, pending_macro=None, thread_id="t1")
    cmd.handler(session, "quickly", console=None)  # type: ignore[arg-type]
    assert session.pending_human.content == "DO IT\n\nARGUMENTS: quickly"


def test_fork_and_trusted_blocks_queue_a_pending_macro(tmp_path, monkeypatch):
    from ziro.core import trust
    from ziro.plugins import discovery
    from ziro.plugins.frontmatter import SkillFrontmatter
    from ziro.plugins.invocables import PluginInvocable
    from ziro_cli.commands.prompt_macros import make_invocable_command

    monkeypatch.setattr(discovery, "effective_active_ids", lambda tid, gate=None: {"local/mp"})
    monkeypatch.setattr(trust, "plugin_dangerous_allowed", lambda pid, d, **k: True)
    base = dict(plugin_id="local/mp", plugin_root=tmp_path, description="d", argument_hint="", skill_dir=None, kind="skill")
    fork = PluginInvocable(name="mp:f", body="look $ARGUMENTS", frontmatter=SkillFrontmatter(context="fork"), **base)
    sh = PluginInvocable(name="mp:s", body="!`date`", frontmatter=SkillFrontmatter(), **base)
    for inv in (fork, sh):
        session = SimpleNamespace(pending_human=None, pending_macro=None, thread_id="t1")
        make_invocable_command(inv).handler(session, "it", console=None)  # type: ignore[arg-type]
        assert session.pending_human is None and session.pending_macro.invocable is inv
    assert session.pending_macro.rendered.commands == ("date",)


def test_macro_handler_keeps_one_pending_slot(monkeypatch):
    """Queuing a plain turn drops a stale macro; queuing a macro drops a stale turn."""
    from langchain_core.messages import HumanMessage
    from ziro.plugins import discovery
    from ziro.plugins.frontmatter import SkillFrontmatter
    from ziro.plugins.invocables import PluginInvocable
    from ziro_cli.commands.prompt_macros import make_invocable_command

    monkeypatch.setattr(discovery, "effective_active_ids", lambda tid, gate=None: {"mp/mp"})
    session = SimpleNamespace(pending_human=None, pending_macro="stale", thread_id="t1")
    make_prompt_command("mp:greet", "Hi", "d", "mp/mp").handler(session, "", console=None)  # type: ignore[arg-type]
    assert session.pending_human is not None and session.pending_macro is None
    fork = PluginInvocable(
        name="mp:f", kind="command", plugin_id="mp/mp", plugin_root=Path("."), body="Hi",
        frontmatter=SkillFrontmatter(description="d", context="fork"), description="d",
        argument_hint="", skill_dir=None,
    )
    session.pending_human = HumanMessage(content="stale")
    make_invocable_command(fork).handler(session, "", console=None)  # type: ignore[arg-type]
    assert session.pending_macro is not None and session.pending_human is None


def test_pending_macro_cleared_on_new_thread_and_switch(monkeypatch):
    from ziro.runtime.runner import TurnRunner
    from ziro_cli.commands.session import ChatSession

    r = object.__new__(TurnRunner)
    r.pending_macro = "stale"
    r._close_bash_session = lambda: None
    r._build_config = lambda: {}
    r.new_thread()
    assert r.pending_macro is None

    s = object.__new__(ChatSession)
    s.pending_macro = "stale"
    s._close_bash_session = lambda: None
    s._make_config = lambda: {}
    s.mode = "normal"
    s.clear_thread()
    assert s.pending_macro is None

    import inspect

    assert "pending_macro = None" in inspect.getsource(ChatSession.switch_thread)
    assert "pending_macro = None" in inspect.getsource(TurnRunner.switch_thread)


def test_make_prompt_command_never_trusts_the_cwd(monkeypatch):
    """The bare-template wrapper has no plugin root: shell blocks must never hash '.'."""
    from ziro.core import trust
    from ziro.plugins import discovery

    monkeypatch.setattr(discovery, "effective_active_ids", lambda tid, gate=None: {"mp/mp"})
    calls: list = []
    monkeypatch.setattr(trust, "plugin_dangerous_allowed", lambda *a, **k: calls.append(a) or True)
    session = SimpleNamespace(pending_human=None, pending_macro=None, thread_id="t1")
    make_prompt_command("mp:sh", "run:\n```!\necho hi\n```", "d", "mp/mp").handler(session, "", console=None)  # type: ignore[arg-type]
    assert calls == []


def test_handler_trusted_flag_uses_the_session_headless_config(tmp_path, monkeypatch):
    from ziro.core import trust
    from ziro.plugins import discovery
    from ziro.plugins.frontmatter import SkillFrontmatter
    from ziro.plugins.invocables import PluginInvocable
    from ziro_cli.commands.prompt_macros import make_invocable_command

    monkeypatch.delenv("ZIRO_STRICT_SECURITY", raising=False)
    monkeypatch.setattr(discovery, "effective_active_ids", lambda tid, gate=None: {"local/mp"})
    (tmp_path / "f").write_text("x", encoding="utf-8")
    trust.record_plugin_trust("local/mp", tmp_path)
    inv = PluginInvocable(name="mp:s", kind="skill", plugin_id="local/mp", plugin_root=tmp_path, body="!`date`",
                          frontmatter=SkillFrontmatter(), description="", argument_hint="", skill_dir=None)
    queued = []
    for headless in (False, True):
        session = SimpleNamespace(pending_human=None, pending_macro=None, thread_id="t1",
                                  config={"configurable": {"plugins_headless": headless}})
        make_invocable_command(inv).handler(session, "", console=None)  # type: ignore[arg-type]
        queued.append(session.pending_macro is not None and bool(session.pending_macro.rendered.commands))
    assert queued == [True, False]  # a headless session renders the block as untrusted, not as a doomed run
