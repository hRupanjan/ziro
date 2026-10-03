"""Right before an LLM call: hydrate media blocks the active model accepts and
replace the rest with text stubs. Works on a copy; state keeps the originals,
so switching models re-filters the whole history (a text-only model sees
stubs, a vision model sees the images again)."""

from __future__ import annotations

import base64

from langchain_core.messages import BaseMessage

from ziro.io import media_store
from ziro.io.media import describe, is_media_block, stub_text
from ziro.llm.capabilities import input_modalities


def _provider_name(provider: str | None) -> str:
    if provider:
        return provider
    from ziro.llm.registry import get_provider

    return get_provider(None).name


def _prepare(block: dict[str, object], mods: frozenset[str] | None, openrouter: bool,
             sent: set[str], force_stub: bool = False) -> dict[str, object]:
    kind = str(block["type"])
    if force_stub:
        return {"type": "text", "text": stub_text(block, "model rejected media")}
    if mods is not None and kind not in mods:
        return {"type": "text", "text": stub_text(block, f"model has no {kind} input")}
    if kind == "video" and not openrouter:
        return {"type": "text", "text": stub_text(block, "this provider has no video input")}
    data = media_store.get(str(block["ziro_media"]))
    if data is None:
        return {"type": "text", "text": f"[{describe(block)}, no longer available]"}
    b64 = base64.b64encode(data).decode("ascii")
    sent.add(kind)
    if kind == "video":  # OpenRouter's own block; ChatOpenAI passes unknown types through
        return {"type": "video_url", "video_url": {"url": f"data:{block['mime_type']};base64,{b64}"}}
    out = {k: v for k, v in block.items() if not k.startswith("ziro_")}
    out["base64"] = b64
    if kind == "file":  # else langchain warns and autogenerates a filename
        out["filename"] = str(block.get("ziro_name", "file")).replace("\\", "/").rsplit("/", 1)[-1]
    return out


def prepare_for_model(
    messages: list[BaseMessage], model: str | None, provider: str | None,
    force_stub: bool = False,
) -> tuple[list[BaseMessage], set[str]]:
    sent: set[str] = set()
    if not any(isinstance(m.content, list) and any(is_media_block(b) for b in m.content)
               for m in messages):
        return messages, sent
    mods = input_modalities(model, provider)
    openrouter = _provider_name(provider) == "openrouter"
    out: list[BaseMessage] = []
    for m in messages:
        if not (isinstance(m.content, list) and any(is_media_block(b) for b in m.content)):
            out.append(m)
            continue
        content = [_prepare(b, mods, openrouter, sent, force_stub) if isinstance(b, dict) and is_media_block(b) else b
                   for b in m.content if isinstance(b, (str, dict))]
        out.append(m.model_copy(update={"content": content}))
    return out, sent


def media_description(content: object) -> str:
    """One line per media block, for text-only renderings (summarizer, logs)."""
    if not isinstance(content, list):
        return ""
    return "\n".join(f"[{describe(b)}]" for b in content if is_media_block(b))
