from pathlib import Path

import ziro.plugins.discovery as disc
from ziro.plugins.models import Plugin, PluginComponent, PluginSource
from ziro.plugins.registry import PluginRegistry


def _reg(monkeypatch, p: Plugin) -> None:
    reg = PluginRegistry(); reg.add(p)
    monkeypatch.setattr(disc, "_REGISTRY", reg)


def _plugin(tmp_path: Path, **kw) -> Plugin:
    root = tmp_path / "p"; root.mkdir(exist_ok=True)
    base = dict(
        id="mk/api", name="api", display_name="Api Tools", source=PluginSource(kind="local", locator=str(root)),
        import_errors=["agents path not found: ./a.md"],
        components=[PluginComponent(kind="mcp_server", name="s", path=".mcp.json",
                                    payload={"config": {"type": "http", "url": "https://h", "headersHelper": "x"}})])
    base.update(kw)
    return Plugin(**base)  # type: ignore[arg-type]


def test_cli_info_prints_import_and_runtime_notes(tmp_path, monkeypatch, capsys):
    from ziro_cli.cli.plugin import run

    _reg(monkeypatch, _plugin(tmp_path))
    assert run(["info", "mk/api"]) == 0
    out = capsys.readouterr().out
    assert "- agents path not found: ./a.md" in out and "- headersHelper not run (plugin not trusted)" in out


def test_cli_list_shows_display_name(tmp_path, monkeypatch, capsys):
    from ziro_cli.cli.plugin import run

    _reg(monkeypatch, _plugin(tmp_path))
    run(["list"])
    assert "mk/api (Api Tools)" in capsys.readouterr().out


def test_cli_list_omits_display_name_equal_to_name(tmp_path, monkeypatch, capsys):
    from ziro_cli.cli.plugin import run

    _reg(monkeypatch, _plugin(tmp_path, display_name="api"))
    run(["list"])
    assert "(api)" not in capsys.readouterr().out


def test_slash_info_prints_notes(tmp_path, monkeypatch):
    from io import StringIO

    from rich.console import Console

    from ziro_cli.commands import builtins

    _reg(monkeypatch, _plugin(tmp_path))
    buf = StringIO()
    builtins._plugins_info(object(), "mk/api", Console(file=buf, width=200))  # type: ignore[arg-type]
    assert "agents path not found: ./a.md" in buf.getvalue()


def test_slash_info_keeps_brackets_literal(tmp_path, monkeypatch):
    from io import StringIO

    from rich.console import Console

    from ziro_cli.commands import builtins

    _reg(monkeypatch, _plugin(tmp_path, import_errors=["bad [bold]key[/bold] in x"]))
    buf = StringIO()
    builtins._plugins_info(object(), "mk/api", Console(file=buf, width=200))  # type: ignore[arg-type]
    assert "bad [bold]key[/bold] in x" in buf.getvalue()


EVIL = "boom\x1b[2J\rfake\nPlugin: x‮\x9b"


def test_cli_surfaces_cannot_spoof_lines(tmp_path, monkeypatch, capsys):
    from ziro_cli.cli.plugin import run

    _reg(monkeypatch, _plugin(tmp_path, import_errors=[EVIL], display_name=EVIL))
    run(["info", "mk/api"]); run(["list"])
    out = capsys.readouterr().out
    assert not any(c in out for c in "\x1b\r\x9b‮")
    assert "\nPlugin: x" not in out
    assert "\\u202e" in out


def test_panel_row_label_and_abbreviations(tmp_path, monkeypatch):
    from ziro_cli.tui.plugin_panel import PluginPanel

    comps = [PluginComponent(kind=k, name="n", path="p") for k in ("lsp_server", "output_style", "monitor", "theme", "workflow")]
    p = _plugin(tmp_path, components=comps, display_name="Api [b]Tools\x1b")
    cells = PluginPanel(apply=None, submit=None)._row_cells(p)  # type: ignore[arg-type]
    assert cells[0] == "mk/api (Api \\[b]Tools)"
    assert cells[2] == "lsp1 mon1 sty1 thm1 wf1"
