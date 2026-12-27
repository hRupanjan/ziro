"""Media kind table + per-thread content-addressed store (offline)."""
from __future__ import annotations

import base64
from pathlib import Path

import pytest

from ziro.io import media_store
from ziro.io.media import classify, describe, is_media_block, mime_of, stub_text

_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk"
    "+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg=="
)


@pytest.fixture(autouse=True)
def _store(tmp_path, monkeypatch):
    monkeypatch.setattr(media_store, "media_root", lambda: tmp_path / "data" / "media")


def test_classify_by_extension_and_content(tmp_path: Path):
    (tmp_path / "a.PNG").write_bytes(_PNG)
    (tmp_path / "b.pdf").write_bytes(b"%PDF-1.4")
    (tmp_path / "c.mov").write_bytes(b"x")
    (tmp_path / "d.py").write_text("print(1)")
    (tmp_path / "e.docx").write_bytes(b"PK\x03\x04\x00\x00")
    (tmp_path / "sub").mkdir()
    assert classify(tmp_path / "a.PNG") == "image"
    assert classify(tmp_path / "b.pdf") == "file"
    assert classify(tmp_path / "c.mov") == "video"
    assert classify(tmp_path / "d.py") == "text"
    assert classify(tmp_path / "e.docx") == "binary"
    assert classify(tmp_path / "sub") == "dir"
    assert mime_of(tmp_path / "a.PNG") == "image/png"


def test_put_is_content_addressed_and_per_thread():
    k1 = media_store.put(_PNG, ".png", "t1")
    k2 = media_store.put(_PNG, ".PNG", "t1")
    k3 = media_store.put(_PNG, ".png", "t2")
    assert k1 == k2 and k1.startswith("t1-") and k1.endswith(".png")
    assert k3.startswith("t2-") and k3.split("/")[0] != k1.split("/")[0]
    assert media_store.get(k1) == _PNG


def test_thread_ids_with_colons_are_sanitized():
    key = media_store.put(b"x", ".wav", "job::alice::ab12")
    assert key.split("/")[0].startswith("job__alice__ab12-")


def test_long_thread_ids_get_short_distinct_dirs():
    a, b = "u_a_12345678" + "::sub::researcher::1" * 20, "u_a_12345678" + "::sub::researcher::1" * 21
    assert len(media_store.thread_dir(a)) <= 65 and media_store.thread_dir(a) != media_store.thread_dir(b)
    assert media_store.get(media_store.put(b"x", ".png", a)) == b"x"


def test_get_rejects_traversal_and_missing():
    assert media_store.get("../../etc/passwd") is None
    assert media_store.get("t1/" + "0" * 64 + ".png") is None
    assert media_store.get("../" + "0" * 64 + ".png") is None


def test_clear_thread_removes_only_that_thread():
    k1 = media_store.put(b"a", ".png", "t1")
    k2 = media_store.put(b"b", ".png", "t2")
    media_store.clear_thread("t1")
    assert media_store.get(k1) is None
    assert media_store.get(k2) == b"b"


def test_clear_thread_keeps_a_legacy_dir_windows_names_alike():
    """Windows drops a trailing dot, so the pre-#219 dirs of "a." and "a" are one dir: clearing
    "a." deleted the media of "a" although "a" was among the live ids."""
    sha = "0" * 64
    legacy = media_store.media_root() / "a"
    legacy.mkdir(parents=True)
    (legacy / f"{sha}.png").write_bytes(b"kept")
    media_store.clear_thread("a.", others=["a"])
    assert media_store.get(f"a/{sha}.png") == b"kept"


def test_describe_and_stub_text():
    block = {"type": "image", "ziro_media": "t/x.png", "ziro_name": "src/a.png",
             "ziro_bytes": 86_000, "ziro_dims": [1280, 720]}
    assert is_media_block(block)
    assert describe(block) == "image src/a.png: png 1280x720, 83 KB"
    assert stub_text(block, "model has no image input") == (
        "[image src/a.png: png 1280x720, 83 KB, not sent: model has no image input.]"
    )
    pdf = {"type": "file", "ziro_media": "t/y.pdf", "ziro_name": "r.pdf", "ziro_bytes": 10}
    assert stub_text(pdf, "model has no file input").endswith("Use the pdf skill to read it.]")
    assert "—" not in stub_text(pdf, "x")


def test_clear_thread_rejects_dot_only_segments():
    k2 = media_store.put(b"b", ".png", "t2")
    media_store.clear_thread("..")
    assert media_store.get(k2) == b"b"
    media_store.clear_thread(".")
    assert media_store.get(k2) == b"b"
    assert media_store.media_root().parent.exists()


async def test_delete_thread_removes_media(monkeypatch):
    from ziro.memory import checkpointer
    from ziro.llm import capabilities as caps
    key = media_store.put(b"x", ".png", "gone")
    caps.mark_rejected("m", "anthropic", {"image"}, "gone")
    monkeypatch.setattr("ziro.state.threads_index.delete_entry", lambda tid: True)

    class _Saver:
        async def adelete_thread(self, tid): return None

    assert await checkpointer.delete_thread("gone", checkpointer=_Saver()) is True
    assert media_store.get(key) is None
    assert not any(r[0] == "gone" for r in caps._REJECTED)  # its rejections go too


@pytest.mark.parametrize("thread", [".x", "-y", "..", "ok"])
def test_round_trip_for_odd_thread_ids(thread):
    key = media_store.put(b"abc", ".png", thread)
    assert media_store.get(key) == b"abc"


def test_put_tolerates_lost_replace_race(monkeypatch):
    real = Path.replace

    def racing(self, target):
        Path(target).write_bytes(b"abc")  # the other writer finished first
        raise PermissionError("target busy")

    monkeypatch.setattr(Path, "replace", racing)
    key = media_store.put(b"abc", ".png", "t")
    monkeypatch.setattr(Path, "replace", real)
    assert media_store.get(key) == b"abc"
    assert not list((media_store.media_root() / media_store.thread_dir("t")).glob("*.tmp"))


def test_clear_thread_keeps_a_subagents_legacy_dir_another_id_claims(monkeypatch):
    """Only an old-style child name ("<parent>__sub__<agent>__<n>") nobody else maps to goes;
    the claim folds case (and, on Windows, trailing dots) like the parent's own dir."""
    sha = "0" * 64
    for name in ("p__sub__a__1", "p__sub__a__1__sub__b__2", "p__sub__a-0123456789abcdef"):
        (media_store.media_root() / name).mkdir(parents=True)
        (media_store.media_root() / name / f"{sha}.png").write_bytes(b"x")
    media_store.clear_thread("p", others=["P__sub__a__1"])  # indexed, folds onto the child and its children
    assert media_store.get(f"p__sub__a__1/{sha}.png") == b"x"
    assert media_store.get(f"p__sub__a__1__sub__b__2/{sha}.png") == b"x"
    media_store.clear_thread("p", others=["P"])  # a parent that folds alike claims every child
    assert media_store.get(f"p__sub__a__1/{sha}.png") == b"x"
    media_store.clear_thread("p")
    assert media_store.get(f"p__sub__a__1/{sha}.png") is None
    assert media_store.get(f"p__sub__a__1__sub__b__2/{sha}.png") is None
    # not an old-style child name (new-style dirs end in the id hash): unknown owner, kept
    assert (media_store.media_root() / "p__sub__a-0123456789abcdef").is_dir()
