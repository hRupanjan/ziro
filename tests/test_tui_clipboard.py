from __future__ import annotations

import os
import time

import pytest
from PIL import Image

from app.tui import clipboard


@pytest.fixture
def paste_dir(tmp_path, monkeypatch):
    d = tmp_path / "paste"
    monkeypatch.setattr(clipboard, "paste_dir", lambda: d)
    return d


def _grab(monkeypatch, value):
    def grab():
        if isinstance(value, Exception):
            raise value
        return value
    monkeypatch.setattr(clipboard, "_grab", grab)


def test_image_is_saved_as_png_and_returned(monkeypatch, paste_dir):
    _grab(monkeypatch, Image.new("RGB", (4, 3), (255, 0, 0)))
    paths, note = clipboard.clipboard_paths()
    assert note is None and len(paths) == 1
    assert paths[0].parent == paste_dir and paths[0].suffix == ".png"
    with Image.open(paths[0]) as im:
        assert im.size == (4, 3)


def test_same_image_twice_reuses_the_file(monkeypatch, paste_dir):
    _grab(monkeypatch, Image.new("RGB", (2, 2), (0, 0, 255)))
    a, _ = clipboard.clipboard_paths()
    b, _ = clipboard.clipboard_paths()
    assert a == b and len(list(paste_dir.iterdir())) == 1


def test_copied_files_are_returned_as_paths(monkeypatch, paste_dir, tmp_path):
    f = tmp_path / "doc.pdf"
    f.write_bytes(b"%PDF")
    _grab(monkeypatch, [str(f), str(tmp_path / "gone.png")])
    paths, note = clipboard.clipboard_paths()
    assert paths == [f] and note is None  # a vanished file is dropped


def test_no_image_is_empty_without_notice(monkeypatch, paste_dir):
    _grab(monkeypatch, None)
    assert clipboard.clipboard_paths() == ([], None)


def test_missing_linux_tool_gives_a_notice(monkeypatch, paste_dir):
    _grab(monkeypatch, NotImplementedError("wl-paste or xclip is required"))
    paths, note = clipboard.clipboard_paths()
    assert paths == [] and note is not None and "xclip" in note


def test_old_pastes_are_cleaned_up(monkeypatch, paste_dir):
    paste_dir.mkdir(parents=True)
    old = paste_dir / "old.png"
    old.write_bytes(b"x")
    stale = time.time() - 3 * 86400
    os.utime(old, (stale, stale))
    _grab(monkeypatch, Image.new("RGB", (1, 1)))
    clipboard.clipboard_paths()
    assert not old.exists()


def test_paste_dir_is_not_deny_listed():
    # Saved images must be attachable: no deny_paths component (.ziro is one).
    from ziro.fs.models import FsConfig
    from ziro.fs.tools import is_denied

    assert not is_denied(clipboard.paste_dir() / "a.png", FsConfig())
