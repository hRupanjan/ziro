"""load_modes_config reports a bad modes section on ziro.config, never stderr."""
from __future__ import annotations

import logging
from pathlib import Path

import pytest

from ziro.core.config import load_modes_config


def test_invalid_data_logs_not_prints(capsys: pytest.CaptureFixture[str], caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.WARNING, logger="ziro.config"):
        cfg = load_modes_config(data={"enabled": [1]})
    assert cfg.enabled is False
    assert capsys.readouterr().err == ""
    assert any("modes" in r.getMessage() for r in caplog.records if r.name == "ziro.config")


def test_malformed_file_logs_not_prints(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    p = tmp_path / "modes_policy.yaml"
    p.write_text("modes: [unclosed\n", encoding="utf-8")
    assert load_modes_config(p).enabled is False
    assert capsys.readouterr().err == ""
