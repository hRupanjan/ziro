"""The e2e harness launches this checkout's ziro unless told to test the installed one."""
import shutil

import pytest

from tests.e2e.harness import _REPO, ziro_cmd


def test_default_is_this_checkout(monkeypatch):
    monkeypatch.delenv("ZIRO_E2E_BIN", raising=False)
    assert ziro_cmd() == ["uv", "run", "--project", str(_REPO), "ziro"]
    assert (_REPO / "pyproject.toml").is_file()


def test_installed_resolves_on_path(monkeypatch):
    monkeypatch.setenv("ZIRO_E2E_BIN", "installed")
    monkeypatch.setattr(shutil, "which", lambda name: "/opt/bin/ziro" if name == "ziro" else None)
    assert ziro_cmd() == ["/opt/bin/ziro"]
    monkeypatch.setattr(shutil, "which", lambda name: None)
    with pytest.raises(AssertionError, match="no `ziro` on PATH"):
        ziro_cmd()


def test_explicit_executable(monkeypatch):
    monkeypatch.setenv("ZIRO_E2E_BIN", r"C:\tools\ziro.exe")
    assert ziro_cmd() == [r"C:\tools\ziro.exe"]
