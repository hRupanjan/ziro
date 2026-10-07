# tests/test_references.py
from __future__ import annotations

import base64
from pathlib import Path

import pytest

from ziro.fs.models import FsConfig
from ziro.io import references

_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk"
    "+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg=="
)


@pytest.fixture
def ws(tmp_path, monkeypatch) -> Path:
    root = tmp_path / "proj"
    (root / "src").mkdir(parents=True)
    (root / "src" / "a.py").write_text("x = 1\n")
    (root / "my dir").mkdir()
    (root / "my dir" / "b.md").write_text("# b\n")
    (root / "shot.png").write_bytes(_PNG)
    (root / "build").mkdir()
    (root / "build" / "out.png").write_bytes(_PNG)
    (root / ".gitignore").write_text("build/\n")
    (root / ".env").write_text("SECRET=1\n")
    import ziro.fs.tools as fst
    monkeypatch.setattr(fst, "WORKSPACE_ROOT", root)
    monkeypatch.setattr(references, "WORKSPACE_ROOT", root)
    return root


def _parse(text: str, max_refs: int = 20):
    return references.parse_refs(text, max_refs, FsConfig())


def test_basic_and_quoted(ws):
    refs, notes = _parse('see @src/a.py and @"my dir/b.md" plus @shot.png')
    assert [(r.rel, r.kind) for r in refs] == [
        ("src/a.py", "text"), ("my dir/b.md", "text"), ("shot.png", "image")]
    assert notes == []


def test_directory_ref(ws):
    refs, _ = _parse("list @src")
    assert refs[0].kind == "dir" and refs[0].rel == "src"


def test_non_path_at_tokens_stay_literal(ws):
    refs, notes = _parse("email me@x.com, @team please look at @nothing/here")
    assert refs == [] and notes == []


def test_trailing_punctuation_stripped(ws):
    refs, _ = _parse("check @src/a.py, then @shot.png.")
    assert [r.rel for r in refs] == ["src/a.py", "shot.png"]


def test_dedup(ws):
    refs, _ = _parse("@src/a.py and again @./src/a.py")
    assert len(refs) == 1


def test_cap_leaves_extra_as_text_with_notice(ws):
    refs, notes = _parse("@src/a.py @shot.png @src", max_refs=2)
    assert len(refs) == 2
    assert notes == ["1 reference(s) over the limit of 2 left as text"]


def test_escape_refused_with_notice(ws, tmp_path):
    (tmp_path / "outside.txt").write_text("no")
    refs, notes = _parse("@../outside.txt")
    assert refs == [] and "escapes project root" in notes[0]


def test_deny_path_refused(ws):
    refs, notes = _parse("@.env")
    assert refs == [] and "sensitive path" in notes[0]


def test_gitignored_media_refused(ws):
    refs, notes = _parse("@build/out.png and @build")
    assert refs == []
    assert all("gitignored" in n for n in notes) and len(notes) == 2


def test_tmp_uri_not_a_ref(ws):
    refs, notes = _parse("@tmp://x.txt")
    assert refs == [] and notes == []


def test_attach_outside_root_media_ok_text_refused(ws, tmp_path):
    img = tmp_path / "desk.png"
    img.write_bytes(_PNG)
    txt = tmp_path / "notes.txt"
    txt.write_text("hi")
    refs, notes = references.resolve_attach([str(img), str(txt)], FsConfig())
    assert [r.kind for r in refs] == ["image"]
    assert refs[0].rel == str(img)
    assert "media files only" in notes[0]


def test_attach_respects_deny(ws, tmp_path):
    secret = tmp_path / ".env"
    secret.write_text("x")
    refs, notes = references.resolve_attach([str(secret)], FsConfig())
    assert refs == [] and "sensitive path" in notes[0]


def test_attach_refuses_gitignored_inside_project(ws):
    refs, notes = references.resolve_attach([str(ws / "build" / "out.png")], FsConfig())
    assert refs == [] and "gitignored" in notes[0]


def test_attach_missing(ws):
    refs, notes = references.resolve_attach(["nope.png"], FsConfig())
    assert refs == [] and notes == ["--attach nope.png: file not found"]


def test_confine_off_absolute_outside_root_does_not_raise(ws, tmp_path):
    out = tmp_path / "outside.txt"
    out.write_text("x")
    refs, _ = references.parse_refs(f"look at @{out.as_posix()}", 20, FsConfig(confine=False))
    assert [r.rel for r in refs] == [out.resolve().as_posix()]


def test_nul_byte_token_returns_nothing(ws):
    assert _parse("@a\x00b") == ([], [])


def test_nonexistent_escape_tokens_stay_literal(ws):
    assert _parse("ping @/team and @../nope") == ([], [])


def test_unclosed_quote_left_as_text_with_notice(ws):
    # What the picker leaves behind for a folder with a space, if submitted as is.
    refs, notes = _parse('look at @"my dir/')
    assert refs == [] and notes == ['@"my dir/: no closing quote, left as text']
