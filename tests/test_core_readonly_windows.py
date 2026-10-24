"""read_capped must work where os has no O_NONBLOCK / O_CLOEXEC (Windows): plugin discovery
reads installed_plugins.json, settings.json and every plugin file through it."""

import os
from pathlib import Path

import pytest

from ziro.core.readonly import UnsafeFile, read_capped
from ziro.plugins.cc_settings import load_cc_settings


def _without_posix_flags(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("O_NONBLOCK", "O_CLOEXEC"):
        monkeypatch.delattr(os, name, raising=False)


def test_read_capped_without_posix_open_flags(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    f = tmp_path / "a.json"
    f.write_bytes(b'{"a": 1}')
    _without_posix_flags(monkeypatch)
    assert read_capped(f) == b'{"a": 1}'


def test_read_capped_still_refuses_big_and_non_regular_files(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    big = tmp_path / "big.json"
    big.write_bytes(b"x" * 100)
    _without_posix_flags(monkeypatch)
    with pytest.raises(UnsafeFile):
        read_capped(big, 10)
    with pytest.raises(OSError):
        read_capped(tmp_path)  # a directory: PermissionError on Windows, IsADirectoryError or UnsafeFile elsewhere


def test_cc_settings_load_without_posix_open_flags(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    home = tmp_path / ".claude"
    home.mkdir()
    (home / "settings.json").write_text('{"enabledPlugins": {"a@b": true}}', encoding="utf-8")
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(home))
    _without_posix_flags(monkeypatch)
    assert load_cc_settings(None, raise_unreadable=True).enabled_plugins == {"a@b": True}
