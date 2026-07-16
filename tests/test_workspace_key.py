# tests/test_workspace_key.py
from pathlib import Path

import ziro.core.paths as paths


def test_key_is_basename_plus_8_hex(tmp_path: Path):
    d = tmp_path / "MyProj"
    d.mkdir()
    key = paths.workspace_key(d)
    base, _, h = key.rpartition("-")
    assert base == "MyProj"
    assert len(h) == 8 and all(c in "0123456789abcdef" for c in h)


def test_key_is_stable(tmp_path: Path):
    d = tmp_path / "p"
    d.mkdir()
    assert paths.workspace_key(d) == paths.workspace_key(d)


def test_distinct_paths_same_basename_do_not_collide(tmp_path: Path):
    a = tmp_path / "a" / "api"
    b = tmp_path / "b" / "api"
    a.mkdir(parents=True)
    b.mkdir(parents=True)
    assert paths.workspace_key(a) != paths.workspace_key(b)


def test_symlink_normalizes_to_real_path(tmp_path: Path):
    real = tmp_path / "real"
    real.mkdir()
    link = tmp_path / "link"
    try:
        link.symlink_to(real, target_is_directory=True)
    except (OSError, NotImplementedError):
        import pytest

        pytest.skip("symlinks unavailable on this host")
    assert paths.workspace_key(link) == paths.workspace_key(real)
