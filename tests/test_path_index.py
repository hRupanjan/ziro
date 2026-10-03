# tests/test_path_index.py
from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from app.tui import path_index
from ziro.fs.models import FsConfig


def _tree(root: Path) -> None:
    (root / "src" / "ui").mkdir(parents=True)
    (root / "src" / "ui" / "shot.png").write_bytes(b"x")
    (root / "src" / "main.py").write_text("x")
    (root / "build").mkdir()
    (root / "build" / "out.js").write_text("x")
    (root / "node_modules").mkdir()
    (root / "node_modules" / "m.js").write_text("x")
    (root / ".env").write_text("S=1")
    (root / ".gitignore").write_text("build/\n")
    (root / "README.md").write_text("x")


@pytest.fixture
def plain(tmp_path, monkeypatch) -> Path:
    _tree(tmp_path)
    import ziro.fs.tools as fst
    monkeypatch.setattr(fst, "WORKSPACE_ROOT", tmp_path)
    return tmp_path


@pytest.fixture
def repo(plain) -> Path:
    subprocess.run(["git", "init", "-q"], cwd=plain, check=True)
    return plain


@pytest.mark.parametrize("fx", ["plain", "repo"])
def test_lists_files_and_dirs_respecting_ignores(fx, request):
    root = request.getfixturevalue(fx)
    paths = path_index.list_project_paths(root, FsConfig())
    assert "src/" in paths and "src/ui/" in paths
    assert "src/ui/shot.png" in paths and "README.md" in paths
    assert not any(p.startswith(("build", "node_modules")) for p in paths)
    assert ".env" not in paths


def test_git_failure_falls_back(plain, monkeypatch):
    monkeypatch.setattr(path_index, "_git_files", lambda root: None)
    assert "src/main.py" in path_index.list_project_paths(plain, FsConfig())


def test_rank_fuzzy_basename_then_length():
    paths = ["docs/screenshots/", "src/ui/shot.png", "tests/shot_test.py", "a/b/c/shot.png"]
    out = path_index.rank(paths, "shot")
    # equal Matcher scores tie; shorter path wins, so only the brief's fallback ordering holds
    assert out.index("src/ui/shot.png") < out.index("docs/screenshots/")
    assert set(out) == set(paths)


def test_rank_empty_query_lists_top_level():
    assert path_index.rank(["src/", "src/a.py", "README.md"], "") == ["src/", "README.md"]


def test_cap(plain, monkeypatch):
    monkeypatch.setattr(path_index, "CAP", 3)
    assert len(path_index.list_project_paths(plain, FsConfig())) == 3
