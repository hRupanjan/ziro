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


def _parse(text: str, max_refs: int = 20, outside_media: bool = False):
    return references.parse_refs(text, max_refs, FsConfig(), outside_media=outside_media)


def _parse_out(text: str):
    """As a front end that lets the local user reference outside media."""
    return _parse(text, outside_media=True)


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


import os


def test_outside_media_absolute_is_attached(ws, tmp_path):
    img = tmp_path / "desk.png"
    img.write_bytes(_PNG)
    refs, notes = _parse_out(f"what is in @{img}")
    assert [(r.rel, r.kind, r.path) for r in refs] == [(str(img), "image", img.resolve())]
    assert notes == []


def test_outside_media_with_trailing_comma(ws, tmp_path):
    img = tmp_path / "desk.png"
    img.write_bytes(_PNG)
    refs, _ = _parse_out(f"see @{img}, please")
    assert [r.kind for r in refs] == ["image"]


def test_outside_media_quoted_with_space(ws, tmp_path):
    (tmp_path / "My Pics").mkdir()
    img = tmp_path / "My Pics" / "a.png"
    img.write_bytes(_PNG)
    refs, notes = _parse_out(f'see @"{img}"')
    assert [r.kind for r in refs] == ["image"] and notes == []


def test_outside_media_via_home(ws, tmp_path, monkeypatch):
    home = tmp_path / "home"
    (home / "Pictures").mkdir(parents=True)
    (home / "Pictures" / "shot.png").write_bytes(_PNG)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    refs, notes = _parse_out("look @~/Pictures/shot.png")
    assert [(r.rel, r.kind) for r in refs] == [("~/Pictures/shot.png", "image")]
    assert notes == []


def test_outside_media_via_dotdot(ws, tmp_path):
    (tmp_path / "desk.png").write_bytes(_PNG)
    refs, _ = _parse_out("look @../desk.png")
    assert [(r.rel, r.kind) for r in refs] == [("../desk.png", "image")]


def test_outside_text_refused_with_notice(ws, tmp_path):
    (tmp_path / "outside.txt").write_text("no")
    refs, notes = _parse_out("@../outside.txt")
    assert refs == []
    assert notes == ["@../outside.txt: outside the project, only media files "
                     "(image, audio, video, PDF) can be referenced from there"]


def test_outside_folder_refused_with_notice(ws, tmp_path):
    (tmp_path / "pics").mkdir()
    refs, notes = _parse_out(f"@{tmp_path / 'pics'}")
    assert refs == [] and "outside the project" in notes[0]


def test_outside_home_text_gets_notice_not_silence(ws, tmp_path, monkeypatch):
    # Before this change @~/... was always left as prose with no notice.
    home = tmp_path / "home"
    home.mkdir()
    (home / "notes.md").write_text("x")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    refs, notes = _parse_out("@~/notes.md")
    assert refs == [] and "outside the project" in notes[0]


def test_outside_deny_listed_refused(ws, tmp_path):
    # Deny floor (SENSITIVE_DENY_DEFAULTS): ".git" component, ".env" name.
    (tmp_path / ".git").mkdir()
    key = tmp_path / ".git" / "id.png"
    key.write_bytes(_PNG)
    secret = tmp_path / ".env"
    secret.write_text("x")
    refs, notes = _parse_out(f"@{key} @{secret}")
    assert refs == []
    assert notes == [f"[refused: sensitive path: {key}]", f"[refused: sensitive path: {secret}]"]


def test_outside_missing_stays_literal(ws, tmp_path):
    assert _parse_out(f"@{tmp_path / 'nope.png'} and @/team") == ([], [])


def _symlink_or_skip(link: Path, target: Path) -> None:
    try:
        link.symlink_to(target)
    except (OSError, NotImplementedError):
        pytest.skip("symlinks unavailable on this host")


def test_project_symlink_to_outside_media_still_refused(ws, tmp_path):
    secret = tmp_path / "passport.jpg"
    secret.write_bytes(_PNG)
    _symlink_or_skip(ws / "logo.jpg", secret)
    refs, notes = _parse_out("@logo.jpg")
    assert refs == [] and "escapes project root" in notes[0]


def test_path_through_symlinked_root_counts_as_inside(ws, tmp_path):
    # macOS: /tmp/proj is /private/tmp/proj. A path typed through the alias
    # must be treated as a project path (text allowed), not an outside one.
    alias = tmp_path / "alias"
    _symlink_or_skip(alias, ws)
    refs, notes = _parse_out(f"@{alias / 'src' / 'a.py'}")
    assert [(r.rel, r.kind) for r in refs] == [("src/a.py", "text")] and notes == []


def test_outside_media_build_turn_respects_disabled(ws, tmp_path):
    from ziro.io.attachments import AttachmentConfig, build_turn
    img = tmp_path / "desk.png"
    img.write_bytes(_PNG)
    human, _ = build_turn(f"@{img}", None, AttachmentConfig(enabled=False), FsConfig(), "t",
                          outside_media=True)
    assert "attachments are disabled" in human.additional_kwargs["ziro_notices"][0]


def test_outside_media_refused_unless_front_end_allows(ws, tmp_path):
    # SDK callers and queue jobs may pass text the local user did not type:
    # an @ path there must not reach a host file outside the project.
    img = tmp_path / "desk.png"
    img.write_bytes(_PNG)
    refs, notes = _parse(f"@{img}")
    assert refs == [] and "escapes project root" in notes[0]


def test_build_turn_defaults_to_project_only(ws, tmp_path):
    from ziro.io.attachments import AttachmentConfig, build_turn
    img = tmp_path / "desk.png"
    img.write_bytes(_PNG)
    human, rels = build_turn(f"@{img}", None, AttachmentConfig(), FsConfig(), "t")
    assert rels == [] and "escapes project root" in human.additional_kwargs["ziro_notices"][0]


def test_network_ref_refused_without_probing(ws, no_unc_probe):
    refs, notes = _parse_out(r"see @\\evil.example\share\shot.png and @//evil.example/s/x.png")
    assert refs == []
    assert notes == [r"[refused: network path: \\evil.example\share\shot.png]",
                     "[refused: network path: //evil.example/s/x.png]"]


def test_outside_link_to_network_refused_without_probing(ws, tmp_path, no_unc_probe, fake_links):
    fake_links({tmp_path / "shot.png": r"\\evil.example\share\x.png"})
    refs, notes = _parse_out(f"@{tmp_path / 'shot.png'}")
    assert refs == [] and "network path" in notes[0]


def test_attach_link_to_network_refused_without_probing(ws, tmp_path, no_unc_probe, fake_links):
    fake_links({tmp_path / "shot.png": r"\\evil.example\share\x.png"})
    refs, notes = references.resolve_attach([str(tmp_path / "shot.png")], FsConfig())
    assert refs == [] and "network path" in notes[0]


def test_network_attach_refused_without_probing(ws, no_unc_probe):
    refs, notes = references.resolve_attach([r"\\evil.example\share\shot.png"], FsConfig())
    assert refs == [] and notes == [r"[refused: network path: \\evil.example\share\shot.png]"]
