from __future__ import annotations

import pytest

from ziro.fs.models import FsConfig
from ziro.fs.tools import make_fs_tools


@pytest.fixture
def ws(tmp_path, monkeypatch):
    root = tmp_path / "proj"
    root.mkdir()
    (root / ".gitignore").write_text("private.txt\n")
    (root / ".env").write_text("SECRET=hunter2\n")
    (root / "private.txt").write_text("PRIVATE=xyz\n")
    (root / "ok.txt").write_text("SECRET visible\n")
    outside = tmp_path / "outside.txt"
    outside.write_text("SECRET outside\n")
    try:
        (root / "notes.txt").symlink_to(root / ".env")
        (root / "notes2.txt").symlink_to(root / "private.txt")
    except OSError:
        pytest.skip("symlinks unavailable (needs privilege on Windows)")
    # another test reloads ziro.fs.tools, so patch the module that owns make_fs_tools
    monkeypatch.setitem(make_fs_tools.__globals__, "WORKSPACE_ROOT", root)
    return {t.name: t for t in make_fs_tools(FsConfig())}


def _grep(tools, pattern="SECRET|PRIVATE"):
    return tools["grep"].invoke({"pattern": pattern})


def test_normal_grep_finds_match(ws):
    assert "ok.txt:1:SECRET visible" in _grep(ws)


def test_symlink_to_denied_file_not_read(ws):
    out = _grep(ws)
    assert "hunter2" not in out and "notes.txt" not in out


def test_symlink_to_gitignored_file_not_read(ws):
    out = _grep(ws)
    assert "xyz" not in out and "notes2.txt" not in out


def test_symlink_outside_root_skipped_without_crash(ws, tmp_path):
    outside = tmp_path / "outside.txt"
    outside.write_text("SECRET outside" + chr(10))
    (tmp_path / "proj" / "out.txt").symlink_to(outside)
    out = _grep(ws)
    assert "outside" not in out and "ok.txt" in out
