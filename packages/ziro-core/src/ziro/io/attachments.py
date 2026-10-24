"""Build a turn's ``HumanMessage`` from user text, ``@path`` references, and
``--attach`` paths. Shared by the TUI/``-p`` runner, the plain REPL, and the
queue worker.

Media refs become content blocks that point into ``media_store`` (bytes are
hydrated later by ``media_filter``, per model). Other refs are tagged on the
message and expanded into a ``read_file``/``glob_files`` pair by the
``expand_refs`` graph node. Capability gating does not happen here."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from langchain_core.messages import HumanMessage

from ziro.fs.models import FsConfig
from ziro.io import media_store, references
from ziro.io.media import MEDIA_KINDS, image_dims, mime_of
from ziro.io.references import Ref, resolve_attach


def _default_caps() -> dict[str, int]:
    return {"image": 4_000_000, "audio": 10_000_000, "video": 20_000_000, "file": 20_000_000}


@dataclass
class AttachmentConfig:
    """Loaded from ``attachment_policy.yaml``."""

    enabled: bool = True
    max_refs_per_turn: int = 20
    max_bytes: dict[str, int] = field(default_factory=_default_caps)  # raw bytes, before encoding


def media_block(
    path: Path, name: str, kind: str, thread_id: str, cfg: AttachmentConfig
) -> tuple[dict[str, object] | None, str | None]:
    """Store one media file and return its content block, or a notice."""
    cap = cfg.max_bytes.get(kind, _default_caps().get(kind, 0))
    try:
        size = path.stat().st_size
        if size <= cap:
            with path.open("rb") as f:
                data = f.read(cap + 1)  # the file may grow after the stat
            size = len(data)
        if size > cap:
            return None, f"{kind} {name} not attached: {size} bytes exceeds the {cap}-byte cap"
    except OSError as exc:
        return None, f"{name} not attached: {exc.strerror or exc}"
    block: dict[str, object] = {
        "type": kind,
        "mime_type": mime_of(path),
        "ziro_media": media_store.put(data, path.suffix, thread_id),
        "ziro_name": name,
        "ziro_bytes": size,
    }
    if kind == "file":
        block["filename"] = path.name  # OpenAI rejects file blocks without one
    if kind == "image" and (dims := image_dims(path)):
        block["ziro_dims"] = list(dims)
    return block, None


def build_human_message(
    text: str, refs: list[Ref], cfg: AttachmentConfig, thread_id: str, notices: list[str]
) -> HumanMessage:
    notes = list(notices)
    blocks: list[dict[str, object]] = []
    others: list[dict[str, str]] = []
    for ref in refs:
        if ref.kind not in MEDIA_KINDS:
            others.append({"rel": ref.rel, "kind": ref.kind})
            continue
        if not cfg.enabled:
            notes.append(f"{ref.rel} not attached: attachments are disabled for this agent")
            continue
        block, note = media_block(ref.path, ref.rel, ref.kind, thread_id, cfg)
        if block is not None:
            blocks.append(block)
        if note:
            notes.append(note)
    kwargs: dict[str, object] = {}
    if others:
        kwargs["ziro_refs"] = others
    if notes:
        kwargs["ziro_notices"] = notes
    if not blocks:
        return HumanMessage(content=text, additional_kwargs=kwargs)
    content: list[str | dict[str, object]] = [*blocks]
    if text.strip():  # native Anthropic rejects empty text blocks
        content.insert(0, {"type": "text", "text": text})
    return HumanMessage(content=content, additional_kwargs=kwargs)


def build_turn(
    text: str,
    attach: list[str] | None,
    cfg: AttachmentConfig,
    fs_cfg: FsConfig,
    thread_id: str,
    *,
    outside_media: bool = False,
    parse_refs: bool = True,
) -> tuple[HumanMessage, list[str]]:
    """The one entry point every front-end uses. Returns the message and the
    referenced paths (for display). ``outside_media``: the local user typed
    ``text``, so ``@`` may name media outside the project (see ``references``).
    ``parse_refs=False``: the text is NOT the user's (a plugin-controlled
    message, e.g. the monitor wake), so no ``@path`` is read out of it and it
    can never become a file attachment."""
    refs: list[Ref] = []
    notes: list[str] = []
    if parse_refs:
        refs, notes = references.parse_refs(text, cfg.max_refs_per_turn, fs_cfg, outside_media=outside_media)
    arefs, anotes = resolve_attach(attach or [], fs_cfg)
    seen = {r.path for r in refs}
    refs += [r for r in arefs if r.path not in seen]
    human = build_human_message(text, refs, cfg, thread_id, notes + anotes)
    return human, [r.rel for r in refs]
