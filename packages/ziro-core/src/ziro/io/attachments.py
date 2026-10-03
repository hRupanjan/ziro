"""Multimodal input: parse CLI attachments and build multimodal HumanMessages.

Pure I/O — no graph, no LLM call. The graph already tolerates list-content
messages (``extract_text`` skips non-text blocks; ``agent_node`` forwards content
untouched), so the only job here is to *construct* a correct, size-capped,
capability-gated multimodal ``HumanMessage`` and hand it to ``graph.ainvoke``.

CLI, single-shot, and the Telegram entry point all share this one base64 /
data-URI / size-cap path.
"""

from __future__ import annotations

import base64
import mimetypes
import re
from dataclasses import dataclass, field
from pathlib import Path

from langchain_core.messages import HumanMessage
from loguru import logger

from ziro.llm.capabilities import input_modalities

# Inline directive: "/img path/to/file.png" (quoted paths with spaces supported).
_IMG_DIRECTIVE = re.compile(r'/img\s+("[^"]+"|\S+)')

# data-URI image types we encode. Keep the allow-list tight (vision providers
# accept these); everything else is reported back rather than guessed.
_IMAGE_MIME = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".gif": "image/gif",
    ".webp": "image/webp",
}


@dataclass
class AttachmentConfig:
    """Loaded from ``attachment_policy.yaml``; defaults keep the feature safe-by-default."""

    enabled: bool = True
    max_image_bytes: int = 4_000_000  # raw-byte cap BEFORE base64 (~5.3MB encoded)
    allowed_image_types: list[str] = field(
        default_factory=lambda: [".png", ".jpg", ".jpeg", ".gif", ".webp"]
    )
    # Shown (appended to the user's text) when the active model is text-only.
    vision_unsupported_notice: str = (
        "[note: this model can't read images; your attachment was ignored "
        "and only your text was processed.]"
    )
    oversize_notice: str = "[image '{name}' skipped: {size} bytes exceeds cap of {cap} bytes]"
    unreadable_notice: str = "[image '{name}' skipped: {reason}]"


def parse_attachments(text: str) -> tuple[str, list[str]]:
    """Split inline ``/img <path>`` directives out of the raw input.

    Returns ``(clean_text_with_directives_removed, [paths])``. Quotes are stripped.
    A drag-dropped bare path (no ``/img``) is NOT auto-detected here — use
    ``--attach`` or ``/img`` to keep plain text that merely *mentions* a path from
    being slurped.
    """
    paths: list[str] = []

    def _grab(m: re.Match) -> str:
        paths.append(m.group(1).strip('"'))
        return ""

    clean = _IMG_DIRECTIVE.sub(_grab, text).strip()
    # Collapse the whitespace the removed directives left behind.
    clean = re.sub(r"\s{2,}", " ", clean)
    return clean, paths


def to_image_block(path: str, cfg: AttachmentConfig) -> tuple[dict | None, str | None]:
    """Read one image from disk → size-capped base64 ``image_url`` block.

    Returns ``(block, None)`` on success, or ``(None, notice)`` when the file is
    missing, the wrong type, or over the byte cap — so the caller can append a
    visible note rather than silently dropping the attachment.
    """
    p = Path(path)
    name = p.name
    if not p.is_file():
        return None, cfg.unreadable_notice.format(name=name, reason="file not found")

    suffix = p.suffix.lower()
    if suffix not in cfg.allowed_image_types or suffix not in _IMAGE_MIME:
        return None, cfg.unreadable_notice.format(
            name=name, reason=f"unsupported type '{suffix}'"
        )

    raw = p.read_bytes()
    if len(raw) > cfg.max_image_bytes:
        # Reject (don't truncate): truncated image bytes are an un-decodable image.
        return None, cfg.oversize_notice.format(
            name=name, size=len(raw), cap=cfg.max_image_bytes
        )

    mime = _IMAGE_MIME.get(suffix) or mimetypes.guess_type(name)[0] or "image/png"
    b64 = base64.b64encode(raw).decode("ascii")
    data_uri = f"data:{mime};base64,{b64}"
    block = {"type": "image_url", "image_url": {"url": data_uri}}
    return block, None


def build_human_message(
    text: str,
    paths: list[str],
    model: str | None,
    cfg: AttachmentConfig,
    provider: str | None = None,
) -> HumanMessage:
    """Construct the turn's ``HumanMessage`` — multimodal when possible, text otherwise.

    ``model`` is the active model id (``profile.model or OPENROUTER_MODEL``), the
    same precedence ``get_agent_llm`` uses. Capability gating is permissive on an
    unknown model (``input_modalities`` -> ``None``) so an offline catalog never
    blocks a turn.
    """
    notices: list[str] = []

    if not paths or not cfg.enabled:
        return HumanMessage(content=text)

    mods = input_modalities(model, provider)
    vision = None if mods is None else "image" in mods  # True / False / None(unknown)
    if vision is False:
        # Text-only model: keep the turn, drop the images, tell the user once.
        logger.info(
            "multimodal: model={} is text-only; dropping {} image(s)", model, len(paths)
        )
        notice = cfg.vision_unsupported_notice
        return HumanMessage(content=(f"{text}\n\n{notice}" if text else notice))

    blocks: list[dict] = []
    for path in paths:
        block, note = to_image_block(path, cfg)
        if block is not None:
            blocks.append(block)
            logger.info("multimodal: loaded image '{}'", path)
        if note:
            logger.warning("multimodal: {}", note)
            notices.append(note)

    if not blocks:
        # Every attachment failed (missing / oversize / wrong type) → text + notes.
        merged = "\n".join([text, *notices]).strip()
        return HumanMessage(content=merged or "(no readable attachment)")

    # Text part first, then images; appended notices (if any) ride in the text part.
    text_part = "\n".join([text, *notices]).strip() if notices else text
    content: list[str | dict] = [{"type": "text", "text": text_part}, *blocks]
    return HumanMessage(content=content)
