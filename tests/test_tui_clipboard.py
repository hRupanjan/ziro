from __future__ import annotations

import os
import time

import pytest
from PIL import Image

from ziro_cli.tui import clipboard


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


def _symlink_or_skip(link, target):
    try:
        link.symlink_to(target, target_is_directory=target.is_dir())
    except (OSError, NotImplementedError):
        pytest.skip("symlinks unavailable on this host")


def test_posix_paste_dir_is_per_user_cache(monkeypatch, tmp_path):
    # Not the shared /tmp, where another local user could pre-create the folder.
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    assert clipboard.paste_dir(posix=True) == tmp_path / "cache" / "ziro-paste"


def test_symlinked_paste_dir_is_refused(monkeypatch, tmp_path):
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    d = tmp_path / "paste"
    _symlink_or_skip(d, elsewhere)
    monkeypatch.setattr(clipboard, "paste_dir", lambda: d)
    _grab(monkeypatch, Image.new("RGB", (1, 1)))
    paths, note = clipboard.clipboard_paths()
    assert paths == [] and note is not None
    assert list(elsewhere.iterdir()) == []


def test_planted_symlink_at_target_name_is_not_followed(monkeypatch, paste_dir, tmp_path):
    img = Image.new("RGB", (2, 1), (1, 2, 3))
    _grab(monkeypatch, img)
    first, _ = clipboard.clipboard_paths()  # learn the content-hashed name
    first[0].unlink()
    victim = tmp_path / "victim.txt"
    victim.write_text("keep me")
    _symlink_or_skip(first[0], victim)
    paths, _ = clipboard.clipboard_paths()
    assert victim.read_text() == "keep me"
    assert not paths[0].is_symlink() and paths[0].read_bytes()[:4] == b"\x89PNG"


@pytest.mark.skipif(os.name == "nt", reason="POSIX permission bits")
def test_posix_dir_and_files_are_owner_only(monkeypatch, paste_dir):
    _grab(monkeypatch, Image.new("RGB", (1, 1)))
    paths, _ = clipboard.clipboard_paths()
    assert paste_dir.stat().st_mode & 0o077 == 0
    assert paths[0].stat().st_mode & 0o077 == 0


@pytest.mark.skipif(os.name == "nt", reason="POSIX permission bits")
def test_posix_group_writable_dir_is_tightened(monkeypatch, paste_dir):
    paste_dir.mkdir(mode=0o777)
    os.chmod(paste_dir, 0o777)
    _grab(monkeypatch, Image.new("RGB", (1, 1)))
    paths, note = clipboard.clipboard_paths()
    assert note is None and paste_dir.stat().st_mode & 0o077 == 0


def test_copied_network_paths_are_dropped_without_probing(monkeypatch, paste_dir, tmp_path, no_unc_probe):
    # A clipboard file list (CF_HDROP) can carry any path, e.g. from a
    # clipboard-poisoning app; a stat of a share alone contacts the host.
    f = tmp_path / "ok.png"
    f.write_bytes(b"x")
    _grab(monkeypatch, [r"\\evil.example\share\pwn.png", "//evil.example/s/x.png", str(f)])
    paths, _ = clipboard.clipboard_paths()
    assert paths == [f]


def test_copied_link_to_a_share_is_dropped(monkeypatch, paste_dir, tmp_path, no_unc_probe, fake_links):
    f = tmp_path / "pic.png"
    f.write_bytes(b"x")  # exists locally; readlink says it is a link to a share
    fake_links({f: r"\\evil.example\share\pic.png"})
    _grab(monkeypatch, [str(f)])
    assert clipboard.clipboard_paths() == ([], None)


def test_prune_never_follows_a_planted_link(monkeypatch, paste_dir, no_unc_probe, fake_links):
    paste_dir.mkdir(parents=True)
    planted = paste_dir / "x.png"
    planted.write_bytes(b"x")
    fake_links({planted: r"\\evil.example\share\x"})
    real_stat = clipboard.Path.stat

    def stat(self, *, follow_symlinks=True):  # Path.lstat is stat(follow_symlinks=False)
        if self == planted and follow_symlinks:
            raise AssertionError(f"followed {self}")
        return real_stat(self, follow_symlinks=follow_symlinks)
    monkeypatch.setattr(clipboard.Path, "stat", stat)
    _grab(monkeypatch, Image.new("RGB", (1, 1)))
    paths, note = clipboard.clipboard_paths()
    assert note is None and len(paths) == 1
