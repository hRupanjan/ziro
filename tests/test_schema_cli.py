"""`ziro schema --write / --check / --out`."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

from ziro_cli.cli import schema as schema_cli


def test_rendered_includes_theme_and_core() -> None:
    files = schema_cli.rendered()
    assert "v1/agent-settings.schema.json" in files
    assert "v1/theme.schema.json" in files
    assert "v1/sections/shell.schema.json" in files
    assert all(text.endswith("\n") and "\r" not in text for text in files.values())


def test_out_writes_tree(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert schema_cli.main(["--out", str(tmp_path)]) == 0
    assert (tmp_path / "v1" / "agent-settings.schema.json").is_file()
    assert (tmp_path / "v1" / "sections" / "shell.schema.json").is_file()
    assert "wrote" in capsys.readouterr().out


def test_check_clean_after_write(tmp_path: Path) -> None:
    schema_cli.write(tmp_path)
    assert schema_cli.check(tmp_path) == []


def test_check_reports_missing_changed_and_unexpected(tmp_path: Path) -> None:
    schema_cli.write(tmp_path)
    (tmp_path / "v1" / "registry.schema.json").unlink()
    (tmp_path / "v1" / "flavour.schema.json").write_text("{}\n", encoding="utf-8")
    (tmp_path / "v1" / "old.schema.json").write_text("{}\n", encoding="utf-8")
    problems = schema_cli.check(tmp_path)
    assert any("missing" in p and "registry" in p for p in problems)
    assert any("out of date" in p and "flavour" in p for p in problems)
    assert any("not generated" in p and "old" in p for p in problems)


def test_check_ignores_crlf(tmp_path: Path) -> None:
    schema_cli.write(tmp_path)
    p = tmp_path / "v1" / "registry.schema.json"
    p.write_bytes(p.read_bytes().replace(b"\n", b"\r\n"))
    assert schema_cli.check(tmp_path) == []


def test_check_exit_codes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(schema_cli, "REPO_SCHEMA_DIR", tmp_path / "public" / "schemas")
    (tmp_path / "public").mkdir()
    assert schema_cli.main(["--write"]) == 0
    assert schema_cli.main(["--check"]) == 0
    (tmp_path / "public" / "schemas" / "v1" / "registry.schema.json").write_text("{}\n", encoding="utf-8")
    assert schema_cli.main(["--check"]) == 1


def test_write_outside_checkout_fails_cleanly(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(schema_cli, "REPO_SCHEMA_DIR", tmp_path / "nope" / "schemas")
    assert schema_cli.main(["--write"]) == 2
    assert "--out" in capsys.readouterr().err
    assert not (tmp_path / "nope").exists()


def test_no_flag_prints_usage(capsys: pytest.CaptureFixture[str]) -> None:
    assert schema_cli.main([]) == 2
    assert "usage: ziro schema" in capsys.readouterr().out


def test_main_routes_subcommand(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from ziro_cli import main as app_main

    monkeypatch.setattr(sys, "argv", ["ziro", "schema", "--out", str(tmp_path)])
    with pytest.raises(SystemExit) as exc:
        app_main.main()
    assert exc.value.code == 0
    assert (tmp_path / "v1" / "theme.schema.json").is_file()
