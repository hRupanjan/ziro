import os

import pytest

from ziro.sources import DirectorySource, MappingSource, UnsafePathError, check_rel_path, next_token, safe_id


@pytest.mark.parametrize("bad", ["", "/abs/x", "../x", "a/../b", "a\\b", "C:/x", "a//b", "a/"])
def test_check_rel_path_rejects_unsafe(bad):
    with pytest.raises(UnsafePathError):
        check_rel_path(bad)


def test_helpers():
    assert check_rel_path("skills/pdf/SKILL.md") == "skills/pdf/SKILL.md"
    assert safe_id("pdf-report") and not any(map(safe_id, ["..", ".git", "__pycache__", "a/b"]))
    a, b = next_token(), next_token()
    assert b > a


def test_mapping_source():
    src = {"skills/a/SKILL.md": "A", "agents/h.agent.md": "H"}
    m = MappingSource(src)
    src["skills/b/SKILL.md"] = "B"
    assert m.files("skills/") == ["skills/a/SKILL.md"] and m.read("agents/h.agent.md") == "H"
    assert m.version() == MappingSource({"agents/h.agent.md": "H", "skills/a/SKILL.md": "A"}).version()
    assert m.version() != MappingSource({"skills/a/SKILL.md": "A2"}).version()
    with pytest.raises(FileNotFoundError):
        m.read("skills/zzz/SKILL.md")
    with pytest.raises(UnsafePathError):
        MappingSource({"../x": ""})


def _w(path, text="x"):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def test_directory_layouts_and_skips(tmp_path):
    _w(tmp_path / "s/pdf/SKILL.md"); _w(tmp_path / "s/pdf/.git/x.md"); _w(tmp_path / "s/pdf/__pycache__/c.py")
    _w(tmp_path / "a/h.agent.md"); _w(tmp_path / "b/skills/pdf/SKILL.md"); _w(tmp_path / "b/agents/h.agent.md")
    assert DirectorySource(tmp_path / "s", layout="skills").files("") == ["skills/pdf/SKILL.md"]
    assert DirectorySource(tmp_path / "a", layout="agents").files("agents/") == ["agents/h.agent.md"]
    assert DirectorySource(tmp_path / "b").files("") == ["agents/h.agent.md", "skills/pdf/SKILL.md"]
    missing = DirectorySource(tmp_path / "nope")
    assert missing.files("") == [] and missing.local_path("skills/x/SKILL.md") is None


def test_directory_version_tracks_skill_md_only(tmp_path):
    md = _w(tmp_path / "pdf/SKILL.md")
    ref = _w(tmp_path / "pdf/ref.md", "r")
    src = DirectorySource(tmp_path, layout="skills")
    v1 = src.version()
    ref.write_text("a longer reference body", encoding="utf-8")
    assert src.version() == v1
    md.write_text("changed body", encoding="utf-8")
    os.utime(md, ns=(md.stat().st_atime_ns, md.stat().st_mtime_ns + 10**9))
    assert src.version() != v1


def test_directory_rejects_symlink_escape(tmp_path):
    _w(tmp_path / "s/pdf/SKILL.md"); _w(tmp_path / "outside.md", "secret")
    try:
        os.symlink(tmp_path / "outside.md", tmp_path / "s/pdf/link.md")
    except OSError:
        pytest.skip("symlinks unavailable")
    with pytest.raises(UnsafePathError):
        DirectorySource(tmp_path / "s", layout="skills").read("skills/pdf/link.md")


def test_directory_files_rejects_unsafe_prefix(tmp_path):
    with pytest.raises(UnsafePathError):
        DirectorySource(tmp_path).files("skills/../")
