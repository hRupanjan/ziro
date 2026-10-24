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


@pytest.mark.skipif(os.name == "nt" or (hasattr(os, "geteuid") and os.geteuid() == 0), reason="needs a mode that is enforced")
@pytest.mark.parametrize("ignore_errors", [True, False])
def test_an_unreadable_folder_is_made_readable_and_removed_never_a_type_error(tmp_path, ignore_errors):
    """shutil reports a folder it cannot open with ``os.open``, which takes flags: calling it with the path
    alone raised TypeError, which escapes ``ignore_errors`` and every ``except OSError`` around it."""
    tree = tmp_path / "t"
    (tree / "a" / "locked").mkdir(parents=True)
    (tree / "a" / "locked" / "f.txt").write_text("x", encoding="utf-8")
    os.chmod(tree / "a" / "locked", 0)
    rmtree(tree, ignore_errors=ignore_errors)
    assert not tree.exists()


@pytest.mark.skipif(os.name == "nt" or (hasattr(os, "geteuid") and os.geteuid() == 0), reason="needs a mode that is enforced")
def test_a_folder_that_stays_unreadable_is_ignored_or_raised_as_an_oserror(tmp_path, monkeypatch):
    from ziro.core import rmtree as mod

    tree = tmp_path / "t"
    (tree / "locked").mkdir(parents=True)
    os.chmod(tree / "locked", 0)
    monkeypatch.setattr(mod, "_owner_can_write", lambda target: None)  # cannot chmod (not the owner)
    rmtree(tree, ignore_errors=True)
    assert (tree / "locked").exists()
    with pytest.raises(OSError):
        rmtree(tree)


@pytest.mark.skipif(os.name == "nt", reason="needs symlinks")
def test_a_folder_swapped_for_a_link_between_failure_and_retry_is_not_followed(tmp_path):
    from ziro.core import rmtree as mod

    outside = tmp_path / "outside"
    outside.mkdir()
    victim = outside / "keep.txt"
    victim.write_text("x", encoding="utf-8")
    victim.chmod(stat.S_IREAD)
    tree = tmp_path / "t"
    (tree / "swapped").mkdir(parents=True)
    swapped = str(tree / "swapped" / "keep.txt")
    (tree / "swapped").rmdir()
    os.symlink(outside, tree / "swapped")
    mod._retry(os.unlink, swapped, str(tree), True, set())
    assert victim.exists() and stat.S_IMODE(victim.stat().st_mode) == stat.S_IREAD
    with pytest.raises(PermissionError):
        mod._retry(os.unlink, swapped, str(tree), False, set())
