from pathlib import Path


async def test_plugin_skill_listed_under_hash_with_hint_and_gated(tmp_path: Path, monkeypatch):
    from ziro.plugins import discovery
    from ziro_cli.commands.prompt_macros import register_plugin_prompt_commands
    from ziro_cli.commands.registry import CommandRegistry
    from ziro_cli.tui.widgets import CommandSuggestions

    d = tmp_path / "plugins" / "mp"
    (d / ".claude-plugin").mkdir(parents=True)
    (d / ".claude-plugin" / "plugin.json").write_text('{"name": "mp"}', encoding="utf-8")
    (d / "skills" / "review").mkdir(parents=True)
    (d / "skills" / "review" / "SKILL.md").write_text(
        "---\nname: review\ndescription: Review code\nargument-hint: <path>\n---\nReview $ARGUMENTS\n", encoding="utf-8")
    monkeypatch.setattr(discovery, "_REGISTRY", None)
    monkeypatch.setattr(discovery, "get_registry", lambda: discovery.reload_registry(
        native_roots=[tmp_path / "plugins"], claude_code_dir=tmp_path / "no-cc", enabled_state={}))
    reg = CommandRegistry()
    assert register_plugin_prompt_commands(reg) == 1
    cmd = reg.get("mp:review")
    assert cmd is not None and cmd.source == "plugin" and cmd.argument_hint == "<path>"
    assert reg.core_commands() == [] or all(c.name != "mp:review" for c in reg.core_commands())
    sug = CommandSuggestions(reg.all())
    assert sug._compute("#mp")[0][0].startswith("review <path>")
    monkeypatch.setattr(discovery, "effective_active_ids", lambda tid, gate=None: set())
    from types import SimpleNamespace

    printed: list[str] = []
    s = SimpleNamespace(pending_human=None, pending_macro=None, thread_id="t1")
    cmd.handler(s, "x", SimpleNamespace(print=lambda *a, **k: printed.append(str(a[0]))))  # type: ignore[arg-type]
    assert s.pending_human is None and printed


def test_palette_row_escapes_plugin_controlled_text():
    from textual.content import Content
    from ziro_cli.commands.registry import Command
    from ziro_cli.tui.widgets import CommandSuggestions

    def _h(*_a):  # pragma: no cover - never invoked
        return None

    hostile = [
        Command(name="mp:review", help="Review [/dim] it", handler=_h, source="plugin",
                argument_hint="[issue-number] [bold]x[/dim]"),
        Command(name="a[/x]b:other", help="d", handler=_h, source="plugin", argument_hint="[/x]"),
    ]
    sug = CommandSuggestions(hostile)
    sug.update_for("#")
    text = sug.last_text
    plain = Content.from_markup(text).plain  # raises MarkupError when anything leaks
    assert "[issue-number] [bold]x[/dim]" in plain and "Review [/dim] it" in plain
    assert "a[/x]b" in plain
