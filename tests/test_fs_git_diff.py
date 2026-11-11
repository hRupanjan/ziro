"""fs:git_diff: a read-only view of uncommitted changes, so a read-only child (the
reviewer) can review a diff without a shell. Sensitive paths stay hidden, and a repo's
own git config cannot run anything."""

import subprocess

import ziro.fs.tools as fs_tools
from ziro.fs.models import FsConfig


def _git(root, *args):
    subprocess.run(["git", *args], cwd=root, check=True, capture_output=True)


def _repo(tmp_path):
    _git(tmp_path, "init", "-q")
    _git(tmp_path, "config", "user.email", "t@t")
    _git(tmp_path, "config", "user.name", "t")
    (tmp_path / "app.py").write_text("x = 1\n")
    (tmp_path / ".env").write_text("KEY=old\n")
    _git(tmp_path, "add", "-A")
    _git(tmp_path, "commit", "-qm", "init")
    return tmp_path


def _tool(monkeypatch, root, **cfg):
    monkeypatch.setattr(fs_tools, "WORKSPACE_ROOT", root)
    return {t.name: t for t in fs_tools.make_fs_tools(FsConfig(**cfg))}["git_diff"]


def test_shows_status_and_diff_of_tracked_and_new_files(monkeypatch, tmp_path):
    root = _repo(tmp_path)
    (root / "app.py").write_text("x = 2\n")
    (root / "new.py").write_text("y = 1\n")
    out = _tool(monkeypatch, root).invoke({})
    assert " M app.py" in out and "?? new.py" in out
    assert "-x = 1\n+x = 2" in out


def test_a_sensitive_file_is_never_shown(monkeypatch, tmp_path):
    root = _repo(tmp_path)
    (root / ".env").write_text("KEY=secret\n")
    (root / "app.py").write_text("x = 2\n")
    out = _tool(monkeypatch, root).invoke({})
    assert "secret" not in out and ".env" not in out
    assert "+x = 2" in out
    assert _tool(monkeypatch, root).invoke({"path": ".env"}).startswith("[refused: sensitive path")


def test_repo_config_cannot_run_a_command(monkeypatch, tmp_path):
    root = _repo(tmp_path)
    marker = tmp_path / "ran"
    _git(root, "config", "core.fsmonitor", f"touch {marker}")
    _git(root, "config", "diff.external", f"touch {marker}")
    (root / "app.py").write_text("x = 2\n")
    assert "+x = 2" in _tool(monkeypatch, root).invoke({})
    assert not marker.exists()


def test_clean_tree_and_non_repo_are_reported(monkeypatch, tmp_path):
    root = tmp_path / "repo"
    root.mkdir()
    _repo(root)
    assert _tool(monkeypatch, root).invoke({}) == "[no uncommitted changes under .]"
    plain = tmp_path / "plain"  # beside the repo, not inside it
    plain.mkdir()
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path))  # never find a repo above tmp_path
    assert _tool(monkeypatch, plain).invoke({}).startswith("[error: git failed")


def test_output_is_capped(monkeypatch, tmp_path):
    root = _repo(tmp_path)
    (root / "app.py").write_text("".join(f"line {i}\n" for i in range(5000)))
    out = _tool(monkeypatch, root, max_read_bytes=2000).invoke({})
    assert len(out) < 2200 and "truncated at 2000 bytes" in out
