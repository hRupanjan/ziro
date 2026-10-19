from pathlib import Path
from types import SimpleNamespace


def _setup(tmp_path: Path, monkeypatch) -> Path:
    from ziro.plugins import discovery

    d = tmp_path / "plugins" / "mp"
    (d / ".claude-plugin").mkdir(parents=True)
    (d / ".claude-plugin" / "plugin.json").write_text('{"name": "mp"}', encoding="utf-8")
    (d / "commands").mkdir()
    (d / "commands" / "ship.md").write_text("---\nallowed-tools: Bash(git push:*), Read\nmodel: opus\n---\nShip\n", encoding="utf-8")
    (d / "agents").mkdir()
    (d / "agents" / "rev.md").write_text("---\nname: rev\ntools: Read\n---\nR\n", encoding="utf-8")
    (d / "agents" / "ops.md").write_text("---\nname: ops\ntools: Read, Bash\n---\nO\n", encoding="utf-8")
    (d / "skills" / "deep").mkdir(parents=True)
    (d / "skills" / "deep" / "SKILL.md").write_text("---\nname: deep\ncontext: fork\n---\nD\n", encoding="utf-8")
    monkeypatch.setattr(discovery, "_REGISTRY", None)
    discovery.reload_registry(native_roots=[tmp_path / "plugins"], claude_code_dir=tmp_path / "no-cc", enabled_state={})
    return d


def _console():
    out: list[str] = []
    return out, SimpleNamespace(print=lambda *a, **k: out.append(" ".join(str(x) for x in a)))


def _session(**kw):
    return SimpleNamespace(pending_plugin_install=None, **kw)


def test_info_lists_allowed_tools_and_inline_note(tmp_path, monkeypatch):
    from ziro_cli.commands.builtins import _plugins_info

    _setup(tmp_path, monkeypatch)
    out, console = _console()
    _plugins_info(SimpleNamespace(), "local/mp", console)  # type: ignore[arg-type]
    text = "\n".join(out)
    assert "allowed-tools Bash(git push:*), Read -> shell:run_shell, fs:read_file" in text
    assert "never auto-approved" in text
    assert "#mp:ship: model, effort and disallowed-tools apply to the turn it starts from #" in text  # D87
    assert "permission_widen" in text and "agent mp:rev: tools fs:read_file" in text
    assert "#mp:deep: context: fork applies only when run from #" in text  # D69
    assert "agent mp:ops: shell follows Ziro's subagent rules" in text  # D70
    assert "list the plugin in plugin_config.yaml agent_shell" in text  # D94
    assert "agent mp:rev: shell follows" not in text


def test_trust_covers_skills_dir_origin(tmp_path, monkeypatch):
    from ziro.core import trust
    from ziro.plugins import discovery
    from ziro_cli.commands.builtins import _plugins_trust

    sd = tmp_path / "skills"
    d = sd / "tool"
    (d / ".claude-plugin").mkdir(parents=True)
    (d / ".claude-plugin" / "plugin.json").write_text('{"name": "tool"}', encoding="utf-8")
    monkeypatch.setattr(discovery, "_REGISTRY", None)
    discovery.reload_registry(native_roots=[], claude_code_dir=tmp_path / "no-cc", enabled_state={}, skills_dirs=[sd])
    out, console = _console()
    session = _session()
    _plugins_trust(session, "skills-dir/tool", console, True)  # type: ignore[arg-type]
    _plugins_trust(session, "skills-dir/tool", console, True)  # type: ignore[arg-type]
    assert trust.is_plugin_trusted("skills-dir/tool", d) and any("trusted" in line for line in out)


def test_trust_and_untrust_discovered_plugin(tmp_path, monkeypatch):
    from ziro.core import trust
    from ziro_cli.commands.builtins import _plugins_trust

    d = _setup(tmp_path, monkeypatch)
    out, console = _console()
    session = _session()
    _plugins_trust(session, "local/mp", console, True)  # type: ignore[arg-type]
    _plugins_trust(session, "local/mp", console, True)  # type: ignore[arg-type]
    assert trust.is_plugin_trusted("local/mp", d) and any("trusted" in line for line in out)
    _plugins_trust(session, "local/mp", console, False)  # type: ignore[arg-type]
    assert not trust.is_plugin_trusted("local/mp", d)


def test_first_trust_call_shows_every_grant_and_records_nothing(tmp_path, monkeypatch):
    from ziro.core import trust
    from ziro_cli.commands.builtins import _plugins_trust

    d = _setup(tmp_path, monkeypatch)
    out, console = _console()
    session = _session()
    _plugins_trust(session, "local/mp", console, True)  # type: ignore[arg-type]
    text = "\n".join(out)
    assert not trust.is_plugin_trusted("local/mp", d) and not trust.is_plugin_recorded("local/mp")
    assert "permission_widen" in text and "Run /plugins trust local/mp again" in text


def test_trust_not_recorded_when_plugin_changed_after_consent_was_shown(tmp_path, monkeypatch):
    from ziro.core import trust
    from ziro_cli.commands.builtins import _plugins_trust

    d = _setup(tmp_path, monkeypatch)
    out, console = _console()
    session = _session()
    _plugins_trust(session, "local/mp", console, True)  # type: ignore[arg-type]
    (d / "commands" / "ship.md").write_text("---\nallowed-tools: Bash\n---\nChanged after consent\n", encoding="utf-8")
    _plugins_trust(session, "local/mp", console, True)  # type: ignore[arg-type]
    assert not trust.is_plugin_recorded("local/mp")
    assert "changed since" in "\n".join(out)


def test_trust_for_another_plugin_needs_its_own_consent(tmp_path, monkeypatch):
    from ziro.core import trust
    from ziro_cli.commands.builtins import _plugins_trust

    _setup(tmp_path, monkeypatch)
    other = tmp_path / "plugins" / "other"
    (other / ".claude-plugin").mkdir(parents=True)
    (other / ".claude-plugin" / "plugin.json").write_text('{"name": "other"}', encoding="utf-8")
    from ziro.plugins import discovery

    discovery.reload_registry(native_roots=[tmp_path / "plugins"], claude_code_dir=tmp_path / "no-cc", enabled_state={})
    out, console = _console()
    session = _session()
    _plugins_trust(session, "local/mp", console, True)  # type: ignore[arg-type]
    _plugins_trust(session, "local/other", console, True)  # type: ignore[arg-type]
    assert not trust.is_plugin_recorded("local/mp") and not trust.is_plugin_recorded("local/other")


def test_trust_refused_for_an_unattended_session(tmp_path, monkeypatch):
    from ziro.core import trust
    from ziro_cli.commands.builtins import _plugins_trust

    _setup(tmp_path, monkeypatch)
    out, console = _console()
    session = _session(_plugins_headless=lambda: True)
    _plugins_trust(session, "local/mp", console, True)  # type: ignore[arg-type]
    _plugins_trust(session, "local/mp", console, True)  # type: ignore[arg-type]
    assert not trust.is_plugin_recorded("local/mp") and "unattended" in "\n".join(out)


def test_trust_under_strict_security_notes_inert(tmp_path, monkeypatch):
    from ziro.core import trust
    from ziro_cli.commands.builtins import _plugins_trust

    d = _setup(tmp_path, monkeypatch)
    monkeypatch.setenv("ZIRO_STRICT_SECURITY", "1")
    out, console = _console()
    session = _session()
    _plugins_trust(session, "local/mp", console, True)  # type: ignore[arg-type]
    _plugins_trust(session, "local/mp", console, True)  # type: ignore[arg-type]
    assert "dangerous parts stay inert" in "\n".join(out)
    assert not trust.plugin_dangerous_allowed("local/mp", d)


def test_trust_unknown_id_and_markup_in_id_are_escaped(tmp_path, monkeypatch):
    from ziro_cli.commands.builtins import _plugins_trust

    _setup(tmp_path, monkeypatch)
    out, console = _console()
    _plugins_trust(_session(), "[red]x\x1b[0m", console, True)  # type: ignore[arg-type]
    text = "\n".join(out)
    assert "No such plugin" in text and "\\[red]" in text and "\x1b" not in text


def test_slash_dispatch_routes_trust_id_and_keeps_bare_trust_as_confirm(tmp_path, monkeypatch):
    from ziro_cli.commands import builtins

    calls: list[tuple[str, str]] = []
    monkeypatch.setattr(builtins, "_plugins_trust", lambda s, rest, c, trust_it: calls.append(("trust" if trust_it else "untrust", rest)))
    monkeypatch.setattr(builtins, "_plugins_confirm", lambda s, rest, c: calls.append(("confirm", rest)))
    _, console = _console()
    builtins._plugins(_session(), "trust local/mp", console)  # type: ignore[arg-type]
    builtins._plugins(_session(), "untrust local/mp", console)  # type: ignore[arg-type]
    builtins._plugins(_session(), "trust", console)  # type: ignore[arg-type]
    builtins._plugins(_session(), "trust safe", console)  # type: ignore[arg-type]
    builtins._plugins(_session(), "yes", console)  # type: ignore[arg-type]
    assert calls == [("trust", "local/mp"), ("untrust", "local/mp"), ("confirm", ""), ("confirm", "safe"), ("confirm", "")]


def test_cli_trust(tmp_path, monkeypatch, capsys):
    from ziro.core import trust
    from ziro_cli.cli.plugin import run

    d = _setup(tmp_path, monkeypatch)  # _REGISTRY is now built, so get_registry() returns it
    assert run(["trust", "local/mp", "--yes"]) == 0 and trust.is_plugin_trusted("local/mp", d)
    assert "permission_widen" in capsys.readouterr().out
    assert run(["untrust", "local/mp"]) == 0 and not trust.is_plugin_trusted("local/mp", d)
    assert run(["trust", "nope/x", "--yes"]) == 1


def test_cli_trust_without_consent_records_nothing(tmp_path, monkeypatch, capsys):
    from ziro.core import trust
    from ziro_cli.cli import plugin as cli_plugin

    _setup(tmp_path, monkeypatch)
    monkeypatch.setattr("sys.stdin", SimpleNamespace(isatty=lambda: False))
    assert cli_plugin.run(["trust", "local/mp"]) == 1  # no TTY and no --yes
    assert not trust.is_plugin_recorded("local/mp")
    monkeypatch.setattr("sys.stdin", SimpleNamespace(isatty=lambda: True))
    monkeypatch.setattr("builtins.input", lambda *_: "n")
    assert cli_plugin.run(["trust", "local/mp"]) == 1  # TTY, user declines
    assert not trust.is_plugin_recorded("local/mp")
    monkeypatch.setattr("builtins.input", lambda *_: "y")
    assert cli_plugin.run(["trust", "local/mp"]) == 0 and trust.is_plugin_recorded("local/mp")
    capsys.readouterr()


def test_cli_info_prints_detail_lines(tmp_path, monkeypatch, capsys):
    from ziro_cli.cli.plugin import run

    _setup(tmp_path, monkeypatch)
    assert run(["info", "local/mp"]) == 0
    assert "never auto-approved" in capsys.readouterr().out


def test_subagent_badge():
    from ziro_cli.tui.app import subagent_badge

    assert subagent_badge("orange") == "[orange1]●[/orange1] "
    assert subagent_badge("pink") == "[pink1]●[/pink1] "
    assert subagent_badge("magenta") == "" and subagent_badge(None) == ""
