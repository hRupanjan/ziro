"""`ziro config doctor` command."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from ziro_cli.cli import config as cli
from ziro.config_doctor import effects as E


@pytest.fixture(autouse=True)
def _restore_env(monkeypatch: pytest.MonkeyPatch) -> None:
    # main(--project) sets these in os.environ. setenv first so monkeypatch
    # records the original state and undoes main's write after each test.
    for var in ("ZIRO_PROJECT", "ZIRO_WORKSPACE"):
        monkeypatch.setenv(var, "")
        monkeypatch.delenv(var)


def _project(tmp_path: Path, files: dict[str, str]) -> Path:
    root = tmp_path / "proj"
    (root / ".ziro").mkdir(parents=True)
    for rel, body in files.items():
        p = root / ".ziro" / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(body, encoding="utf-8")
    return root


def test_usage(capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main([]) == 2


def test_clean_project_exits_0(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    root = _project(tmp_path, {})
    assert cli.main(["doctor", "--project", str(root)]) == 0
    assert "no problems found" in capsys.readouterr().out


def test_errors_exit_1_and_render(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    root = _project(tmp_path, {"agents/a/settings.yaml": "shell:\n  enabeld: true\n"})
    assert cli.main(["doctor", "--project", str(root)]) == 1
    out = capsys.readouterr().out
    assert "settings.yaml  (project)" in out
    assert "error   line 2  shell.enabeld: unknown key. Ignored." in out
    assert "1 error" in out


def test_warnings_only_exit_0(tmp_path: Path) -> None:
    root = _project(tmp_path, {"agents/registry.yaml": "default: ghost\n"})
    assert cli.main(["doctor", "--project", str(root)]) == 0


def test_json(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    root = _project(tmp_path, {"agents/a/settings.yaml": "shell:\n  enabeld: true\n"})
    cli.main(["doctor", "--json", "--project", str(root)])
    j = json.loads(capsys.readouterr().out)
    assert j["errors"] == 1 and j["issues"][0]["path"] == "shell.enabeld"
    assert set(j["issues"][0]) == {"file", "line", "layer", "severity", "path", "message", "effect"}


def test_relative_project_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _project(tmp_path, {})
    monkeypatch.chdir(tmp_path)
    assert cli.main(["doctor", "--project", "proj"]) == 0


def test_project_without_ziro_dir(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["doctor", "--project", str(tmp_path)]) == 2
    assert ".ziro" in capsys.readouterr().err


def test_outside_a_project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("ZIRO_PROJECT", raising=False)
    monkeypatch.delenv("ZIRO_WORKSPACE", raising=False)
    assert cli.main(["doctor"]) == 0


SLOTS = "".join(f"{s}: '#000000'\n" for s in ("background", "surface", "panel", "foreground",
                                               "primary", "secondary", "muted", "error"))


def test_themes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import ziro_cli.tui.theme as T

    home = tmp_path / "themes"
    home.mkdir()
    (home / "ok.yaml").write_text(SLOTS, encoding="utf-8")
    (home / "colour.yaml").write_text(SLOTS.replace("primary: '#000000'", "primary: nope"), encoding="utf-8")
    (home / "missing.yaml").write_text("name: m\n", encoding="utf-8")
    (home / "typo.yaml").write_text(SLOTS + "primry: '#fff'\n", encoding="utf-8")
    monkeypatch.setenv("ZIRO_HOME", str(tmp_path))
    count, issues = cli.check_themes()
    mine = {(Path(i.file).name, i.path, i.effect) for i in issues if Path(i.file).parent == home}
    assert ("colour.yaml", "primary", E.THEME_COLOUR) in mine
    assert ("missing.yaml", "background", E.THEME_SKIPPED) in mine
    assert ("typo.yaml", "primry", E.IGNORED) in mine
    assert not any(n == "ok.yaml" for n, _, _ in mine)
    assert count >= 4


def test_bundled_themes_clean() -> None:
    _, issues = cli.check_themes()
    import ziro_cli.tui.theme as T

    assert [i for i in issues if Path(i.file).parent == T.BUNDLED_THEMES] == []


def test_main_dispatch(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    import ziro_cli.main as m

    root = _project(tmp_path, {})
    monkeypatch.setattr("sys.argv", ["ziro", "config", "doctor", "--project", str(root)])
    with pytest.raises(SystemExit) as exc:
        m.main()
    assert exc.value.code == 0
