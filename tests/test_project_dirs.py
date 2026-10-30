import tempfile
from pathlib import Path

import pytest

import ziro.core.paths as paths


@pytest.fixture(autouse=True)
def _home(monkeypatch, tmp_path: Path):
    monkeypatch.setenv("ZIRO_HOME", str(tmp_path / "home"))
    yield


def test_project_dir_under_user_root(tmp_path: Path):
    ws = tmp_path / "proj"
    ws.mkdir()
    pd = paths.resolve_project_dir(ws)
    assert pd == paths.resolve_user_root() / "projects" / paths.workspace_key(ws)


def test_scratch_dir_under_temp_and_thread_scoped(tmp_path: Path):
    ws = tmp_path / "proj"
    ws.mkdir()
    sd = paths.resolve_scratch_dir("thread-abc", ws)
    assert sd.parts[-1] == paths.thread_dirname("thread-abc")
    assert sd.parts[-1].startswith("thread-abc-")
    assert sd.parts[-2] == paths.workspace_key(ws)
    assert str(sd).startswith(str(Path(tempfile.gettempdir()) / "ziro"))


def test_scratch_sanitizes_subagent_thread(tmp_path: Path):
    ws = tmp_path / "proj"
    ws.mkdir()
    sd = paths.resolve_scratch_dir("t1::sub::scout::0", ws)
    assert ":" not in sd.parts[-1]
    assert sd.parts[-1].startswith("t1__sub__scout__0-")


def test_plain_dir_has_single_memory_layer(tmp_path: Path):
    ws = tmp_path / "proj"
    ws.mkdir()
    layers = paths.memory_layers(ws)
    assert layers == [paths.resolve_project_dir(ws) / "memory"]


def test_worktree_adds_parent_layer(tmp_path: Path):
    main = tmp_path / "repo"
    main.mkdir()
    (main / ".git").mkdir()  # a real repo: .git is a directory
    wt = tmp_path / "repo-feature"
    wt.mkdir()
    # a linked worktree's .git is a FILE pointing at the main repo's gitdir
    (wt / ".git").write_text(
        f"gitdir: {main / '.git' / 'worktrees' / 'feature'}\n", encoding="utf-8"
    )
    layers = paths.memory_layers(wt)
    assert layers == [
        paths.resolve_project_dir(wt) / "memory",
        paths.resolve_project_dir(main) / "memory",
    ]


def test_unparseable_git_file_single_layer(tmp_path: Path):
    ws = tmp_path / "proj"
    ws.mkdir()
    (ws / ".git").write_text("garbage\n", encoding="utf-8")
    assert paths.memory_layers(ws) == [paths.resolve_project_dir(ws) / "memory"]


def test_binary_garbage_git_file_does_not_raise(tmp_path: Path):
    ws = tmp_path / "proj"
    ws.mkdir()
    (ws / ".git").write_bytes(b"gitdir: \xff\xfe\x00garbage")
    # never raises; degrades to a single (own) layer
    assert paths._git_main_worktree(ws) is None
    assert paths.memory_layers(ws) == [paths.resolve_project_dir(ws) / "memory"]
