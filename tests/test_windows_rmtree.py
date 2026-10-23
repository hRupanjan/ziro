"""``shutil.rmtree(ignore_errors=True)`` leaves a tree behind when a file or its folder is read-only.

On Windows that is every git clone (read-only pack files), so a staged plugin kept its ``.git`` and the
install failed with "could not remove". Read-only folders reproduce the same refusal on POSIX."""

from __future__ import annotations

import os
import stat
from pathlib import Path

import pytest

from ziro.core.rmtree import rmtree
from ziro.plugins import fetchers, node_deps


def _git_like(root: Path) -> Path:
    """A tree shaped like a clone: read-only files inside a read-only folder."""
    pack = root / ".git" / "objects" / "pack"
    pack.mkdir(parents=True)
    for name in ("a.pack", "a.idx"):
        (pack / name).write_bytes(b"x")
        os.chmod(pack / name, stat.S_IREAD)  # the read-only attribute on Windows
    (root / ".git" / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")
    os.chmod(pack, stat.S_IREAD | stat.S_IEXEC)  # POSIX refuses to unlink inside it
    return root / ".git"


@pytest.fixture(autouse=True)
def _unlock_for_cleanup(tmp_path):
    yield
    for p in sorted(tmp_path.rglob("*"), reverse=True):
        try:
            os.chmod(p, stat.S_IWRITE | stat.S_IREAD | stat.S_IEXEC)
        except OSError:
            pass


def test_rmtree_removes_read_only_files_and_folders(tmp_path):
    git = _git_like(tmp_path)
    rmtree(git)
    assert not git.exists()


def test_rmtree_with_ignore_errors_still_removes_them(tmp_path):
    git = _git_like(tmp_path)
    rmtree(git, ignore_errors=True)
    assert not git.exists()


def test_rmtree_of_a_missing_path_is_quiet_with_ignore_errors(tmp_path):
    rmtree(tmp_path / "nope", ignore_errors=True)


def test_the_fetchers_rmtree_removes_a_git_clone(tmp_path):
    git = _git_like(tmp_path)
    fetchers.rmtree(git)
    assert not git.exists()


def test_stripping_a_shipped_dot_git_from_a_staged_clone_succeeds(tmp_path):
    """The install failure: "could not remove" a staged ``.git``."""
    git = _git_like(tmp_path)
    removed = node_deps.strip_node_modules(tmp_path, frozenset({".git"}))
    assert removed == 1 and not git.exists()


def test_unlock_never_touches_the_folder_above_the_tree(tmp_path):
    above = tmp_path / "above"
    tree = above / "tree"
    tree.mkdir(parents=True)
    (tree / "f").write_text("x", encoding="utf-8")
    os.chmod(tree / "f", stat.S_IREAD)
    os.chmod(above, stat.S_IREAD | stat.S_IEXEC)
    before = stat.S_IMODE(os.lstat(above).st_mode)
    try:
        rmtree(tree, ignore_errors=True)
        assert stat.S_IMODE(os.lstat(above).st_mode) == before
    finally:
        os.chmod(above, stat.S_IWRITE | stat.S_IREAD | stat.S_IEXEC)


def test_unlock_does_not_follow_a_link_out_of_the_tree(tmp_path):
    outside = tmp_path / "outside.txt"
    outside.write_text("keep", encoding="utf-8")
    os.chmod(outside, stat.S_IREAD)
    tree = tmp_path / "tree"
    tree.mkdir()
    try:
        (tree / "link").symlink_to(outside)
    except OSError:
        pytest.skip("no symlink privilege")
    from ziro.core import rmtree as module

    module._unlock(str(tree / "link"), str(tree))
    assert not os.stat(outside).st_mode & stat.S_IWRITE  # the target keeps its read-only bit
    os.chmod(outside, stat.S_IWRITE | stat.S_IREAD)


def test_remove_file_waits_for_a_killed_process_to_let_go(tmp_path, monkeypatch):
    """taskkill returns before the handles close: the first unlinks raise PermissionError (WinError 32)."""
    from ziro.core.rmtree import remove_file

    f = tmp_path / "mon_1.out"
    f.write_text("x", encoding="utf-8")
    real = Path.unlink
    calls = []

    def flaky(self, missing_ok=False):
        calls.append(1)
        if len(calls) < 3:
            raise PermissionError(13, "in use")
        return real(self, missing_ok=missing_ok)

    monkeypatch.setattr(Path, "unlink", flaky)
    remove_file(f, delay=0.01)
    assert not f.exists() and len(calls) == 3


def test_remove_file_gives_up_with_the_error(tmp_path, monkeypatch):
    from ziro.core.rmtree import remove_file

    def never(self, missing_ok=False):
        raise PermissionError(13, "in use")

    monkeypatch.setattr(Path, "unlink", never)
    with pytest.raises(PermissionError):
        remove_file(tmp_path / "x", tries=2, delay=0.01)


def test_remove_file_of_a_missing_file_is_quiet(tmp_path):
    from ziro.core.rmtree import remove_file

    remove_file(tmp_path / "nope")
