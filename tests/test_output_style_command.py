"""Task 5 — the ``/output-style`` command and ``-p --output-style`` (D54, X2).

Fully offline: no real LLM, graph, or network.

Covered:
- ``_build_parser`` (main.py): the ``--output-style`` flag.
- ``_output_style`` (ziro_cli/commands/builtins.py): the bare listing (default +
  the plugin styles of the thread's active plugins), a selection that persists per
  workspace, ``default`` clearing it, and an unknown name being refused.
- ``TurnRunner._build_config`` (ziro/runtime/runner.py): the run's explicit
  ``output_style`` reaching ``configurable``.
- ``_resolve_headless_output_style`` (ziro/runtime/runner.py): a known style id or
  ``default`` passes through, an unknown one warns on stderr and is dropped.
- the CLI: an unknown (or unconsented) ``-p --output-style`` FAILS with a non-zero
  exit instead of silently running without the style.
"""

from __future__ import annotations

import types

import pytest
from rich.console import Console

from ziro.core import trust, ui_prefs
from ziro.plugins import discovery
from ziro.plugins.models import Plugin, PluginComponent, PluginSource
from ziro.plugins.registry import PluginRegistry


def _plugin(d, *, plugin_id: str = "local/teach", name: str = "explain",
            description: str = "Explains choices") -> Plugin:
    return Plugin(
        id=plugin_id, name="teach", source=PluginSource(kind="local", locator=str(d)),
        components=[PluginComponent(kind="output_style", name=name,
                                    path=f"output-styles/{name}.md",
                                    payload={"frontmatter": {"name": name, "description": description},
                                             "body": "BODY\n", "origin": "default"})],
    )


@pytest.fixture
def styled(tmp_path, monkeypatch):
    monkeypatch.setattr(ui_prefs, "PREFS_PATH", tmp_path / "ui_prefs.json")
    monkeypatch.delenv("ZIRO_STRICT_SECURITY", raising=False)
    d = tmp_path / "teach"
    (d / "output-styles").mkdir(parents=True)
    (d / "output-styles" / "explain.md").write_text(
        "---\nname: explain\ndescription: Explains choices\n---\nBODY\n", encoding="utf-8")
    reg = PluginRegistry()
    reg.add(_plugin(d))
    monkeypatch.setattr(discovery, "_REGISTRY", reg)
    # A style is prompt text: the user's consent (the trust record) is what makes
    # it loadable at all.
    trust.record_plugin_trust("local/teach", d)
    ws = tmp_path / "ws"; ws.mkdir()
    return types.SimpleNamespace(thread_id="t", config={"configurable": {
        "thread_id": "t", "workspace": str(ws), "plugin_active_ids": ["local/teach"]}}), ws


def _run(session, arg: str) -> str:
    from ziro_cli.commands.builtins import register_builtins
    from ziro_cli.commands.registry import CommandRegistry
    r = CommandRegistry(); register_builtins(r)
    console = Console(record=True, width=120)
    cmd = r.get("output-style")
    assert cmd is not None
    cmd.handler(session, arg, console)
    return console.export_text()


def test_bare_lists_default_and_plugin_styles(styled):
    session, _ = styled
    out = _run(session, "")
    assert "* default" in out and "teach:explain" in out and "Explains choices" in out


def test_select_persists_and_default_clears(styled):
    session, ws = styled
    assert "teach:explain" in _run(session, "teach:explain")
    assert ui_prefs.get_output_style_pref(ws) == "teach:explain"
    _run(session, "default")
    assert ui_prefs.get_output_style_pref(ws) is None


def test_unknown_name_is_refused(styled):
    session, ws = styled
    assert "Unknown output style: nope" in _run(session, "nope")
    assert ui_prefs.get_output_style_pref(ws) is None


def test_parser_and_runner_config(monkeypatch):
    from ziro_cli.main import _build_parser
    import ziro.runtime.runner as R
    assert _build_parser().parse_args(["-p", "hi", "--output-style", "p:s"]).output_style == "p:s"
    monkeypatch.setattr(R, "get_langfuse_handler", lambda: None)
    r = object.__new__(R.TurnRunner)
    for k, v in dict(thread_id="t", user_id="u", flavour=None, active_provider="openrouter",
                     plugin_gate=None, _extra_callbacks=[], _mode_override=None, interactive=False,
                     tui_parity=True, output_style="p:s",
                     profile=types.SimpleNamespace(agent_id="coder")).items():
        setattr(r, k, v)
    assert r._build_config()["configurable"]["output_style"] == "p:s"
    r.output_style = None
    assert "output_style" not in r._build_config()["configurable"]


def test_headless_unknown_style_warns_and_drops(styled, capsys):
    from ziro.runtime.runner import _resolve_headless_output_style
    cfg = {"thread_id": "t", "plugins_headless": False, "plugin_active_ids": ["local/teach"],
           "output_style": "teach:explain"}
    assert _resolve_headless_output_style("teach:explain", cfg) == "teach:explain"
    assert _resolve_headless_output_style("default", cfg) == "default"
    assert _resolve_headless_output_style(None, cfg) is None
    assert _resolve_headless_output_style("nope", cfg) is None
    assert "output style 'nope' is not available; the run was not started." in capsys.readouterr().err


# --- beyond the plan: the CLI fails, the listing is escaped, the write is atomic --


def _cli(monkeypatch, capsys, name: str, thread: str | None = None) -> int:
    """Run the CLI's ``-p`` branch with ``--output-style <name>``; return the exit code."""
    import sys

    import ziro.state.users as users
    monkeypatch.setattr(users, "last_user", lambda: "u")
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-test")
    argv = ["ziro", "-p", "hi", "--output-style", name]
    if thread:
        argv += ["--thread", thread]
    monkeypatch.setattr(sys, "argv", argv)
    from ziro_cli.main import main
    with pytest.raises(SystemExit) as exc:
        main()
    return int(exc.value.code or 0)


def test_the_cli_fails_on_an_unknown_style(styled, monkeypatch, capsys):
    assert _cli(monkeypatch, capsys, "nope") != 0
    assert "output style 'nope' is not available; the run was not started." in capsys.readouterr().err


def test_the_cli_fails_on_an_unconsented_style(styled, monkeypatch, capsys):
    """A style whose plugin waits for a consent is not available: the run must
    fail, not silently continue without the style."""
    trust.revoke_plugin_trust("local/teach")
    assert _cli(monkeypatch, capsys, "teach:explain") != 0
    assert "output style 'teach:explain' is not available; the run was not started." in capsys.readouterr().err


def test_the_cli_refuses_a_style_the_run_would_not_apply(styled, monkeypatch, capsys):
    """An INSTALLED and CONSENTED style whose plugin is not active for the run
    is not available either: the CLI answer and the runtime answer are the same.

    The plugin is switched off for the thread, so the run's active set does not
    hold it. The CLI must fail (a run must not silently continue without the
    style the caller asked for) and the runtime must apply no style."""
    from ziro.plugins.output_styles import resolve_output_style
    from ziro.state.threads_index import set_thread_plugin

    set_thread_plugin("t-off", "local/teach", False)
    cfg = {"thread_id": "t-off", "plugins_headless": False, "output_style": "teach:explain"}
    # the runtime answer: no style applies to this run
    assert resolve_output_style(cfg) is None
    # the CLI answer: the same one (it refuses, so the run never starts)
    assert _cli(monkeypatch, capsys, "teach:explain", thread="t-off") != 0
    assert "output style 'teach:explain' is not available; the run was not started." in capsys.readouterr().err


def test_an_empty_output_style_means_no_style(styled, monkeypatch, capsys):
    """``--output-style ""`` is an explicit "no style", not a "no request": it
    never silently falls back to the workspace selection, and it is not an
    error either."""
    from ziro.plugins.output_styles import resolve_output_style
    from ziro.runtime.runner import _requested_output_style

    assert _requested_output_style("") == "default"
    assert _requested_output_style(None) is None
    assert _requested_output_style("teach:explain") == "teach:explain"

    ui_prefs.set_output_style_pref(styled[1], "teach:explain")
    # the explicit "no style" wins over the workspace selection
    cfg = {"thread_id": "t", "plugins_headless": False,
           "output_style": _requested_output_style("")}
    assert resolve_output_style(cfg) is None
    # without it the workspace selection would apply
    assert resolve_output_style({"thread_id": "t", "plugins_headless": False,
                                 "workspace": str(styled[1])}) is not None


def test_the_listing_escapes_plugin_markup(tmp_path, monkeypatch):
    """A plugin-provided name/description must never become Rich markup."""
    from ziro_cli.commands.builtins import register_builtins
    from ziro_cli.commands.registry import CommandRegistry

    monkeypatch.setattr(ui_prefs, "PREFS_PATH", tmp_path / "ui_prefs.json")
    monkeypatch.delenv("ZIRO_STRICT_SECURITY", raising=False)
    d = tmp_path / "teach"
    (d / "output-styles").mkdir(parents=True)
    (d / "output-styles" / "ev[red]il.md").write_text(
        "---\ndescription: a [bold]b[/bold] c\n---\nBODY\n", encoding="utf-8")
    reg = PluginRegistry()
    reg.add(_plugin(d, name="ev[red]il", description="a [bold]b[/bold] c"))
    monkeypatch.setattr(discovery, "_REGISTRY", reg)
    trust.record_plugin_trust("local/teach", d)
    ws = tmp_path / "ws"; ws.mkdir()
    session = types.SimpleNamespace(thread_id="t", config={"configurable": {
        "thread_id": "t", "workspace": str(ws), "plugin_active_ids": ["local/teach"]}})
    r = CommandRegistry(); register_builtins(r)
    # highlight=False: the repr highlighter would style the brackets itself
    # (cosmetic), which would hide what this test is about — markup interpretation.
    console = Console(record=True, width=120, highlight=False)
    r.get("output-style").handler(session, "", console)
    out = console.export_text(styles=True)
    # The plugin's brackets are TEXT: no markup was interpreted (no ANSI codes),
    # and the text is shown exactly as the plugin wrote it.
    assert "\x1b[" not in out
    assert "teach:ev[red]il" in out
    assert "a [bold]b[/bold] c" in out


def test_the_selection_is_written_through_the_locked_path(styled, tmp_path):
    """The prefs write is atomic and locked (the one write discipline)."""
    session, _ = styled
    _run(session, "teach:explain")
    assert (tmp_path / "ui_prefs.json.lock").exists()
    assert (tmp_path / "ui_prefs.json").exists()
