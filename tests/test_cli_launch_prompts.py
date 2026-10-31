"""Launch-time CLI text: the first-run trust prompt names what the folder ships (and never fires for a
folder with nothing to trust), and `ziro setup --help` describes setup."""
from __future__ import annotations

import io

import pytest


@pytest.fixture()
def tty(monkeypatch, tmp_path):
    import sys

    monkeypatch.setenv("ZIRO_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("ZIRO_WORKSPACE", str(tmp_path / "ws"))
    monkeypatch.delenv("ZIRO_TRUST_ALL", raising=False)
    (tmp_path / "ws").mkdir()
    class _Tty(io.StringIO):
        def isatty(self) -> bool:
            return True

    monkeypatch.setattr(sys, "stdin", _Tty())
    asked: list[str] = []
    monkeypatch.setattr("builtins.input", lambda prompt="": asked.append(prompt) or "n")

    def prompt() -> None:  # capture swaps sys.stdout per test phase, so mark it a TTY here
        from ziro_cli.main import _maybe_prompt_trust

        monkeypatch.setattr(sys.stdout, "isatty", lambda: True)
        _maybe_prompt_trust()

    return tmp_path / "ws", asked, prompt


def test_an_empty_workspace_is_not_offered_for_trust(tty, capsys):
    _, asked, prompt = tty
    prompt()
    assert asked == [] and capsys.readouterr().out == ""


def test_the_prompt_names_what_the_folder_ships(tty, capsys):
    ws, asked, prompt = tty
    (ws / ".env").write_text("X=1\n", encoding="utf-8")
    prompt()
    out = capsys.readouterr().out
    assert len(asked) == 1 and "(.env)" in out and ".ziro/" not in out


def test_setup_help_describes_setup(monkeypatch, capsys):
    import sys

    from ziro_cli.main import main

    monkeypatch.setattr(sys, "argv", ["ziro", "setup", "--help"])
    with pytest.raises(SystemExit):
        main()
    out = capsys.readouterr().out
    assert out.startswith("usage: ziro setup") and "setup wizard" in out
