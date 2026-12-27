from __future__ import annotations

import base64
from pathlib import Path

import pytest

from ziro.core.config import load_attachment_config
from ziro.fs.models import FsConfig
from ziro.io import attachments, media_store, references

_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk"
    "+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg=="
)


@pytest.fixture
def ws(tmp_path, monkeypatch) -> Path:
    root = tmp_path / "proj"
    (root / "src").mkdir(parents=True)
    (root / "src" / "a.py").write_text("x = 1\n")
    (root / "shot.png").write_bytes(_PNG)
    (root / "doc.pdf").write_bytes(b"%PDF-1.4 tiny")
    import ziro.fs.tools as fst
    monkeypatch.setattr(fst, "WORKSPACE_ROOT", root)
    monkeypatch.setattr(references, "WORKSPACE_ROOT", root)
    monkeypatch.setattr(media_store, "media_root", lambda: tmp_path / "data" / "media")
    return root


def _turn(text, attach=None, cfg=None):
    return attachments.build_turn(text, attach, cfg or attachments.AttachmentConfig(), FsConfig(), "t1")


def test_plain_text_is_plain_string(ws):
    human, rels = _turn("hello")
    assert human.content == "hello" and human.additional_kwargs == {} and rels == []


def test_media_becomes_block_text_ref_becomes_tag(ws):
    human, rels = _turn("look @shot.png and @src/a.py and @doc.pdf")
    assert rels == ["shot.png", "src/a.py", "doc.pdf"]
    text, img, pdf = human.content
    assert text == {"type": "text", "text": "look @shot.png and @src/a.py and @doc.pdf"}
    assert img["type"] == "image" and img["mime_type"] == "image/png"
    assert img["ziro_name"] == "shot.png" and img["ziro_dims"] == [1, 1]
    assert media_store.get(img["ziro_media"]) == _PNG
    assert "base64" not in img
    assert pdf["type"] == "file" and pdf["filename"] == "doc.pdf"
    assert human.additional_kwargs["ziro_refs"] == [{"rel": "src/a.py", "kind": "text"}]


def test_oversize_media_is_a_notice(ws):
    cfg = attachments.AttachmentConfig(max_bytes={"image": 10, "audio": 1, "video": 1, "file": 1})
    human, _ = _turn("@shot.png", cfg=cfg)
    assert human.content == "@shot.png"
    assert "exceeds the 10-byte cap" in human.additional_kwargs["ziro_notices"][0]


def test_disabled_skips_media_keeps_text_refs(ws):
    human, _ = _turn("@shot.png @src/a.py", cfg=attachments.AttachmentConfig(enabled=False))
    assert human.content == "@shot.png @src/a.py"
    assert human.additional_kwargs["ziro_refs"] == [{"rel": "src/a.py", "kind": "text"}]
    assert "attachments are disabled" in human.additional_kwargs["ziro_notices"][0]


def test_attach_merges_and_dedups(ws):
    human, rels = _turn("hi @shot.png", attach=[str(ws / "shot.png")])
    assert rels == ["shot.png"]


def test_legacy_config_keys_map(tmp_path):
    cfg = load_attachment_config(data={"max_image_bytes": 123, "allowed_image_types": [".png"],
                                       "vision_unsupported_notice": "x"})
    assert cfg.max_bytes["image"] == 123 and cfg.max_bytes["video"] == 20_000_000


def test_partial_max_bytes_keeps_other_defaults():
    cfg = load_attachment_config(data={"max_bytes": {"image": 123}})
    assert cfg.max_bytes["image"] == 123 and cfg.max_bytes["video"] == 20_000_000


def test_media_only_turn_has_no_empty_text_block(ws):
    human, _ = _turn("", attach=[str(ws / "shot.png")])
    assert [b["type"] for b in human.content] == ["image"]


def test_unknown_attachment_key_ignored_with_warning(caplog):
    with caplog.at_level("WARNING", logger="ziro.config"):
        cfg = load_attachment_config(data={"max_ref_per_turn": 3, "enabled": False})
    assert cfg.enabled is False and cfg.max_refs_per_turn == 20
    assert "attachments.max_ref_per_turn" in caplog.text


def test_media_cap_counts_bytes_actually_read(ws, monkeypatch):
    # A file that grows between the stat and the read is still capped.
    from pathlib import Path
    from ziro.io.attachments import AttachmentConfig, media_block
    real_stat = Path.stat
    monkeypatch.setattr(Path, "stat", lambda self, **kw: type("S", (), {"st_size": 1})()
                        if self.name == "shot.png" else real_stat(self, **kw))
    block, note = media_block(ws / "shot.png", "shot.png", "image", "t",
                              AttachmentConfig(max_bytes={"image": 4}))
    assert block is None and "exceeds the 4-byte cap" in (note or "")


def test_malformed_legacy_image_cap_ignored_with_warning(caplog):
    with caplog.at_level("WARNING", logger="ziro.config"):
        cfg = load_attachment_config(data={"max_image_bytes": "big"})
    assert cfg.max_bytes["image"] == 4_000_000
    assert "max_image_bytes" in caplog.text
