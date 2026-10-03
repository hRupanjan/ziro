"""Tests for multimodal input (F04).

All offline — no LLM call, no network. Covers:
- parse_attachments (inline /img directive extraction)
- to_image_block (read → cap → base64 data-uri; failure notices)
- input_modalities (capability gate, permissive on unknown)
- build_human_message (vision / text-only / all-fail / disabled / no-paths)
- extract_text compatibility with multimodal content
- config loaders (defaults + overrides + per-agent resolution)
"""

from __future__ import annotations

import base64
from pathlib import Path

import pytest
from langchain_core.messages import HumanMessage

from ziro.io.attachments import (
    AttachmentConfig,
    build_human_message,
    parse_attachments,
    to_image_block,
)
from ziro.graph.state import extract_text


# 1x1 transparent PNG.
_PNG_BYTES = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk"
    "+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg=="
)


@pytest.fixture
def png_file(tmp_path: Path) -> Path:
    p = tmp_path / "pic.png"
    p.write_bytes(_PNG_BYTES)
    return p


# ----------------------------------------------------------------------------
# parse_attachments
# ----------------------------------------------------------------------------

def test_parse_single_directive():
    clean, paths = parse_attachments("/img a.png describe this")
    assert paths == ["a.png"]
    assert clean == "describe this"


def test_parse_multiple_directives():
    clean, paths = parse_attachments("/img a.png /img b.jpg compare")
    assert paths == ["a.png", "b.jpg"]
    assert clean == "compare"


def test_parse_quoted_path_with_spaces():
    clean, paths = parse_attachments('/img "my photos/a b.png" look')
    assert paths == ["my photos/a b.png"]
    assert clean == "look"


def test_parse_directive_only_line():
    clean, paths = parse_attachments("/img a.png")
    assert paths == ["a.png"]
    assert clean == ""


def test_parse_no_directive():
    clean, paths = parse_attachments("just plain text")
    assert paths == []
    assert clean == "just plain text"


# ----------------------------------------------------------------------------
# to_image_block
# ----------------------------------------------------------------------------

def test_to_image_block_happy_path(png_file: Path):
    cfg = AttachmentConfig()
    block, note = to_image_block(str(png_file), cfg)
    assert note is None
    assert block is not None
    assert block["type"] == "image_url"
    url = block["image_url"]["url"]
    assert url.startswith("data:image/png;base64,")
    # decoded bytes round-trip to the original file
    b64 = url.split(",", 1)[1]
    assert base64.b64decode(b64) == _PNG_BYTES


def test_to_image_block_missing_file():
    cfg = AttachmentConfig()
    block, note = to_image_block("does_not_exist.png", cfg)
    assert block is None
    assert note is not None
    assert "file not found" in note


def test_to_image_block_wrong_type(tmp_path: Path):
    f = tmp_path / "doc.txt"
    f.write_text("hello")
    cfg = AttachmentConfig()
    block, note = to_image_block(str(f), cfg)
    assert block is None
    assert note is not None
    assert ".txt" in note


def test_to_image_block_oversize_rejected_on_raw_bytes(png_file: Path):
    # cap one byte below the file size → must reject, not truncate
    cfg = AttachmentConfig(max_image_bytes=len(_PNG_BYTES) - 1)
    block, note = to_image_block(str(png_file), cfg)
    assert block is None
    assert note is not None
    assert "exceeds cap" in note


def test_to_image_block_exactly_at_cap_ok(png_file: Path):
    cfg = AttachmentConfig(max_image_bytes=len(_PNG_BYTES))
    block, note = to_image_block(str(png_file), cfg)
    assert note is None
    assert block is not None


# ----------------------------------------------------------------------------
# input_modalities
# ----------------------------------------------------------------------------

def test_input_modalities_unknown_is_none(monkeypatch):
    from ziro.llm.providers.openrouter import catalog as model_specs

    monkeypatch.setattr(model_specs, "get_model_spec", lambda m: None)
    assert model_specs.input_modalities("whatever") is None


def test_input_modalities_true_via_param(monkeypatch):
    from ziro.llm.providers.openrouter import catalog as model_specs
    from ziro.llm.providers.openrouter.catalog import ModelSpec

    spec = ModelSpec(
        id="m",
        context_length=1000,
        max_completion_tokens=100,
        supported_parameters=frozenset({"image_url", "max_tokens"}),
        input_modalities=frozenset({"text"}),
    )
    monkeypatch.setattr(model_specs, "get_model_spec", lambda m: spec)
    assert "image" in model_specs.input_modalities("m")


def test_input_modalities_true_via_modality(monkeypatch):
    from ziro.llm.providers.openrouter import catalog as model_specs
    from ziro.llm.providers.openrouter.catalog import ModelSpec

    spec = ModelSpec(
        id="m",
        context_length=1000,
        max_completion_tokens=100,
        supported_parameters=frozenset({"max_tokens"}),
        input_modalities=frozenset({"text", "image"}),
    )
    monkeypatch.setattr(model_specs, "get_model_spec", lambda m: spec)
    assert "image" in model_specs.input_modalities("m")


def test_input_modalities_false_for_text_only(monkeypatch):
    from ziro.llm.providers.openrouter import catalog as model_specs
    from ziro.llm.providers.openrouter.catalog import ModelSpec

    spec = ModelSpec(
        id="m",
        context_length=1000,
        max_completion_tokens=100,
        supported_parameters=frozenset({"max_tokens"}),
        input_modalities=frozenset({"text"}),
    )
    monkeypatch.setattr(model_specs, "get_model_spec", lambda m: spec)
    assert "image" not in model_specs.input_modalities("m")


def test_input_modalities_unknown_when_no_signal(monkeypatch):
    from ziro.llm.providers.openrouter import catalog as model_specs
    from ziro.llm.providers.openrouter.catalog import ModelSpec

    spec = ModelSpec(
        id="m",
        context_length=1000,
        max_completion_tokens=100,
        supported_parameters=frozenset(),
        input_modalities=frozenset(),
    )
    monkeypatch.setattr(model_specs, "get_model_spec", lambda m: spec)
    assert model_specs.input_modalities("m") is None


# ----------------------------------------------------------------------------
# build_human_message
# ----------------------------------------------------------------------------

def test_build_vision_model_list_content(monkeypatch, png_file: Path):
    monkeypatch.setattr("ziro.io.attachments.input_modalities", lambda m, provider=None: frozenset({"text", "image"}))
    cfg = AttachmentConfig()
    hm = build_human_message("describe", [str(png_file)], "vision-model", cfg)
    assert isinstance(hm, HumanMessage)
    assert isinstance(hm.content, list)
    first = hm.content[0]
    assert isinstance(first, dict)
    assert first["type"] == "text"
    assert first["text"] == "describe"
    second = hm.content[1]
    assert isinstance(second, dict)
    assert second["type"] == "image_url"


def test_build_text_only_model_drops_image(monkeypatch, png_file: Path):
    monkeypatch.setattr("ziro.io.attachments.input_modalities", lambda m, provider=None: frozenset({"text"}))
    cfg = AttachmentConfig()
    hm = build_human_message("describe", [str(png_file)], "text-model", cfg)
    assert isinstance(hm.content, str)
    assert "describe" in hm.content
    assert cfg.vision_unsupported_notice in hm.content


def test_build_all_attachments_fail_text_plus_notes(monkeypatch):
    monkeypatch.setattr("ziro.io.attachments.input_modalities", lambda m, provider=None: frozenset({"text", "image"}))
    cfg = AttachmentConfig()
    hm = build_human_message("describe", ["nope.png"], "vision-model", cfg)
    assert isinstance(hm.content, str)
    assert "describe" in hm.content
    assert "skipped" in hm.content


def test_build_no_paths_plain_string():
    cfg = AttachmentConfig()
    hm = build_human_message("hello", [], "any-model", cfg)
    assert hm.content == "hello"


def test_build_disabled_plain_string(monkeypatch, png_file: Path):
    # even with paths, disabled config short-circuits to plain text
    cfg = AttachmentConfig(enabled=False)
    hm = build_human_message("hello", [str(png_file)], "vision-model", cfg)
    assert hm.content == "hello"


def test_build_unknown_model_permissive(monkeypatch, png_file: Path):
    # None (unknown) → permissive: build the multimodal message
    monkeypatch.setattr("ziro.io.attachments.input_modalities", lambda m, provider=None: None)
    cfg = AttachmentConfig()
    hm = build_human_message("describe", [str(png_file)], "mystery", cfg)
    assert isinstance(hm.content, list)


# ----------------------------------------------------------------------------
# extract_text compatibility
# ----------------------------------------------------------------------------

def test_extract_text_skips_image_blocks(monkeypatch, png_file: Path):
    monkeypatch.setattr("ziro.io.attachments.input_modalities", lambda m, provider=None: frozenset({"text", "image"}))
    cfg = AttachmentConfig()
    hm = build_human_message("just the text", [str(png_file)], "vision-model", cfg)
    assert extract_text(hm.content) == "just the text"


# ----------------------------------------------------------------------------
# config loaders
# ----------------------------------------------------------------------------

def test_load_attachment_config_missing_file_defaults(tmp_path: Path):
    from ziro.core.config import load_attachment_config

    cfg = load_attachment_config(tmp_path / "nope.yaml")
    assert isinstance(cfg, AttachmentConfig)
    assert cfg.enabled is True
    assert cfg.max_image_bytes == 4_000_000


def test_load_attachment_config_overrides(tmp_path: Path):
    from ziro.core.config import load_attachment_config

    p = tmp_path / "attachment_policy.yaml"
    p.write_text("enabled: false\nmax_image_bytes: 123\n")
    cfg = load_attachment_config(p)
    assert cfg.enabled is False
    assert cfg.max_image_bytes == 123


def test_profile_load_attachment_config():
    from ziro.core.agent_profiles import get_agent_profile

    profile = get_agent_profile("researcher")
    cfg = profile.load_attachment_config()
    assert isinstance(cfg, AttachmentConfig)
