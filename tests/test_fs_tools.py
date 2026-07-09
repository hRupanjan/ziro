import ziro.fs.tools as fs_tools
from ziro.fs.models import FsConfig


def _tools(monkeypatch, tmp_path):
    """Build fs tools rooted at tmp_path (patch WORKSPACE_ROOT in the module)."""
    monkeypatch.setattr(fs_tools, "WORKSPACE_ROOT", tmp_path)
    return {t.name: t for t in fs_tools.make_fs_tools(FsConfig())}


# --- read_file ---


def test_read_file_basic(monkeypatch, tmp_path):
    (tmp_path / "a.txt").write_text("hello\nworld\n")
    read_file = _tools(monkeypatch, tmp_path)["read_file"]
    out = read_file.invoke({"path": "a.txt"})
    assert "1\thello" in out
    assert "2\tworld" in out


def test_read_file_offset_limit(monkeypatch, tmp_path):
    (tmp_path / "b.txt").write_text("l1\nl2\nl3\nl4\n")
    read_file = _tools(monkeypatch, tmp_path)["read_file"]
    out = read_file.invoke({"path": "b.txt", "offset": 2, "limit": 2})
    assert "2\tl2" in out and "3\tl3" in out
    assert "l1" not in out and "l4" not in out


def test_read_file_missing(monkeypatch, tmp_path):
    read_file = _tools(monkeypatch, tmp_path)["read_file"]
    out = read_file.invoke({"path": "nope.txt"})
    assert "error" in out.lower()


def test_read_file_confinement_escape(monkeypatch, tmp_path):
    read_file = _tools(monkeypatch, tmp_path)["read_file"]
    out = read_file.invoke({"path": "../secrets.txt"})
    assert "refused" in out.lower()


def test_read_file_binary(monkeypatch, tmp_path):
    (tmp_path / "bin").write_bytes(b"\x00\x01\x02ABC")
    read_file = _tools(monkeypatch, tmp_path)["read_file"]
    out = read_file.invoke({"path": "bin"})
    assert "binary" in out.lower()


# --- grep ---


def test_grep_content(monkeypatch, tmp_path):
    (tmp_path / "x.py").write_text("import os\nfoo = 1\nbar = 2\n")
    grep = _tools(monkeypatch, tmp_path)["grep"]
    out = grep.invoke({"pattern": "foo", "path": "."})
    assert "x.py" in out and "foo = 1" in out


def test_grep_files_mode(monkeypatch, tmp_path):
    (tmp_path / "a.py").write_text("match here\n")
    (tmp_path / "b.py").write_text("nothing\n")
    grep = _tools(monkeypatch, tmp_path)["grep"]
    out = grep.invoke({"pattern": "match", "path": ".", "output_mode": "files"})
    assert "a.py" in out and "b.py" not in out


def test_grep_count_mode(monkeypatch, tmp_path):
    (tmp_path / "c.py").write_text("x\nx\ny\n")
    grep = _tools(monkeypatch, tmp_path)["grep"]
    out = grep.invoke({"pattern": "x", "path": ".", "output_mode": "count"})
    assert "2" in out


def test_grep_case_insensitive(monkeypatch, tmp_path):
    (tmp_path / "d.py").write_text("Hello World\n")
    grep = _tools(monkeypatch, tmp_path)["grep"]
    out = grep.invoke({"pattern": "hello", "path": ".", "case_insensitive": True})
    assert "Hello World" in out


def test_grep_glob_filter(monkeypatch, tmp_path):
    (tmp_path / "keep.py").write_text("needle\n")
    (tmp_path / "skip.txt").write_text("needle\n")
    grep = _tools(monkeypatch, tmp_path)["grep"]
    out = grep.invoke({"pattern": "needle", "path": ".", "glob": "*.py"})
    assert "keep.py" in out and "skip.txt" not in out


def test_grep_ignores_dirs(monkeypatch, tmp_path):
    d = tmp_path / ".git"
    d.mkdir()
    (d / "config").write_text("secret\n")
    grep = _tools(monkeypatch, tmp_path)["grep"]
    out = grep.invoke({"pattern": "secret", "path": "."})
    # .git was pruned → the file is never opened, so no match line is produced.
    assert "config" not in out
    assert "no matches" in out.lower()


def test_grep_invalid_regex(monkeypatch, tmp_path):
    grep = _tools(monkeypatch, tmp_path)["grep"]
    out = grep.invoke({"pattern": "[", "path": "."})
    assert "invalid" in out.lower()


# --- glob_files ---


def test_glob_recursive(monkeypatch, tmp_path):
    (tmp_path / "pkg").mkdir()
    (tmp_path / "pkg" / "m.py").write_text("x\n")
    (tmp_path / "top.py").write_text("y\n")
    glob_files = _tools(monkeypatch, tmp_path)["glob_files"]
    out = glob_files.invoke({"pattern": "**/*.py"})
    assert "top.py" in out and "pkg/m.py" in out


def test_glob_no_match(monkeypatch, tmp_path):
    glob_files = _tools(monkeypatch, tmp_path)["glob_files"]
    out = glob_files.invoke({"pattern": "*.nope"})
    assert "no" in out.lower()


def test_glob_confinement(monkeypatch, tmp_path):
    glob_files = _tools(monkeypatch, tmp_path)["glob_files"]
    out = glob_files.invoke({"pattern": "*.py", "path": ".."})
    assert "refused" in out.lower()


# --- write_file / edit_file (F27) ---


def _write_tools(monkeypatch, tmp_path, cfg=None):
    monkeypatch.setattr(fs_tools, "WORKSPACE_ROOT", tmp_path)
    return {t.name: t for t in fs_tools.make_fs_write_tools(cfg or FsConfig())}


def test_write_file_creates_nested_and_preserves_quotes(monkeypatch, tmp_path):
    """The test-92 reproduction: content with nested quotes/newlines is written
    byte-for-byte, no shell, no escaping."""
    write_file = _write_tools(monkeypatch, tmp_path)["write_file"]
    prog = "x = 'hello'\nprint(f\"{x} \\\"world\\\"\")\n"
    out = write_file.invoke({"path": "tmp/build_pdf.py", "content": prog})
    assert "wrote" in out.lower()
    assert (tmp_path / "tmp" / "build_pdf.py").read_text() == prog


def test_write_file_overwrite_false_refuses(monkeypatch, tmp_path):
    write_file = _write_tools(monkeypatch, tmp_path)["write_file"]
    write_file.invoke({"path": "a.txt", "content": "one"})
    out = write_file.invoke({"path": "a.txt", "content": "two", "overwrite": False})
    assert "refused" in out.lower()
    assert (tmp_path / "a.txt").read_text() == "one"


def test_write_file_confinement_escape(monkeypatch, tmp_path):
    write_file = _write_tools(monkeypatch, tmp_path)["write_file"]
    out = write_file.invoke({"path": "../evil.txt", "content": "x"})
    assert "refused" in out.lower()


def test_write_file_max_bytes(monkeypatch, tmp_path):
    write_file = _write_tools(monkeypatch, tmp_path, FsConfig(max_write_bytes=10))["write_file"]
    out = write_file.invoke({"path": "big.txt", "content": "A" * 11})
    assert "refused" in out.lower()
    assert not (tmp_path / "big.txt").exists()


def test_write_file_disabled(monkeypatch, tmp_path):
    write_file = _write_tools(monkeypatch, tmp_path, FsConfig(allow_write=False))["write_file"]
    out = write_file.invoke({"path": "x.txt", "content": "x"})
    assert "disabled" in out.lower()
    assert not (tmp_path / "x.txt").exists()


def test_write_file_no_tmp_left_behind(monkeypatch, tmp_path):
    write_file = _write_tools(monkeypatch, tmp_path)["write_file"]
    write_file.invoke({"path": "ok.txt", "content": "data"})
    assert list(tmp_path.glob("**/*.da-tmp")) == []


def test_edit_file_unique(monkeypatch, tmp_path):
    (tmp_path / "c.txt").write_text("alpha beta gamma")
    edit_file = _write_tools(monkeypatch, tmp_path)["edit_file"]
    out = edit_file.invoke({"path": "c.txt", "old": "beta", "new": "BETA"})
    assert "replaced 1" in out
    assert (tmp_path / "c.txt").read_text() == "alpha BETA gamma"


def test_edit_file_ambiguous_refused(monkeypatch, tmp_path):
    (tmp_path / "d.txt").write_text("a a a")
    edit_file = _write_tools(monkeypatch, tmp_path)["edit_file"]
    out = edit_file.invoke({"path": "d.txt", "old": "a", "new": "b"})
    assert "refused" in out.lower()
    assert (tmp_path / "d.txt").read_text() == "a a a"  # unchanged


def test_edit_file_all_occurrences(monkeypatch, tmp_path):
    (tmp_path / "e.txt").write_text("a a a")
    edit_file = _write_tools(monkeypatch, tmp_path)["edit_file"]
    out = edit_file.invoke({"path": "e.txt", "old": "a", "new": "b", "count": 0})
    assert "replaced 3" in out
    assert (tmp_path / "e.txt").read_text() == "b b b"


def test_edit_file_missing_old(monkeypatch, tmp_path):
    (tmp_path / "f.txt").write_text("hello")
    edit_file = _write_tools(monkeypatch, tmp_path)["edit_file"]
    out = edit_file.invoke({"path": "f.txt", "old": "zzz", "new": "q"})
    assert "not found" in out.lower()


def test_edit_file_missing_file(monkeypatch, tmp_path):
    edit_file = _write_tools(monkeypatch, tmp_path)["edit_file"]
    out = edit_file.invoke({"path": "nope.txt", "old": "a", "new": "b"})
    assert "no such file" in out.lower()
