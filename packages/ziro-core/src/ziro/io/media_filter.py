"""Right before an LLM call: hydrate media blocks the active model accepts and
replace the rest with text stubs. Works on a copy; state keeps the originals,
so switching models re-filters the whole history (a text-only model sees
stubs, a vision model sees the images again)."""

from __future__ import annotations

import base64

from langchain_core.messages import BaseMessage, HumanMessage

from ziro.io import media_store
from ziro.io.media import describe, is_media_block, stub_text
from ziro.llm.capabilities import input_modalities, provider_name


def merge_context_messages(messages: list[BaseMessage]) -> list[BaseMessage]:
    """Fold tagged context into the preceding human message for one model request."""
    from ziro.graph.state import CONTEXT_TAG

    result: list[BaseMessage] = []
    for message in messages:
        if (isinstance(message, HumanMessage)
                and (message.additional_kwargs or {}).get(CONTEXT_TAG)
                and result and isinstance(result[-1], HumanMessage)):
            previous = result[-1]
            content = previous.content
            if isinstance(content, str):
                content = content + "\n\n" + str(message.content)
            elif isinstance(content, list):
                content = [*content, {"type": "text", "text": str(message.content)}]
            else:
                result.append(message)
                continue
            result[-1] = previous.model_copy(update={"content": content})
        else:
            result.append(message)
    return result


def _legacy_image(b: object) -> bool:
    """Pre-@refs ``/img`` blocks: inline base64 ``image_url`` with no ``ziro_media``."""
    if not (isinstance(b, dict) and b.get("type") == "image_url"):
        return False
    url = b.get("image_url")
    return isinstance(url, dict) and str(url.get("url", "")).startswith("data:image/")


def _is_media(b: object) -> bool:
    return is_media_block(b) or _legacy_image(b)


def _prepare(block: dict[str, object], mods: frozenset[str] | None, openrouter: bool,
             sent: set[str], force_stub: bool = False) -> tuple[dict[str, object], str | None]:
    """Returns (block, notice). The notice is set only when the model's own
    capabilities forced a stub (not for force_stub or a missing blob)."""
    legacy = _legacy_image(block)
    kind = "image" if legacy else str(block["type"])
    name = "image" if legacy else str(block.get("ziro_name", kind))
    stub = (lambda r: f"[image (earlier attachment) not sent: {r}.]") if legacy else (
        lambda r: stub_text(block, r))
    if force_stub:
        return {"type": "text", "text": stub("model rejected media")}, None
    if mods is not None and kind not in mods:
        reason = f"model has no {kind} input"
        return {"type": "text", "text": stub(reason)}, f"{name} not sent: {reason}"
    if kind == "video" and not openrouter:
        reason = "this provider has no video input"
        return {"type": "text", "text": stub(reason)}, f"{name} not sent: {reason}"
    if legacy:
        sent.add("image")
        return block, None
    data = media_store.get(str(block["ziro_media"]))
    if data is None:
        return {"type": "text", "text": f"[{describe(block)}, no longer available]"}, None
    b64 = base64.b64encode(data).decode("ascii")
    sent.add(kind)
    if kind == "video":  # OpenRouter's own block; ChatOpenAI passes unknown types through
        return {"type": "video_url", "video_url": {"url": f"data:{block['mime_type']};base64,{b64}"}}, None
    out = {k: v for k, v in block.items() if not k.startswith("ziro_")}
    out["base64"] = b64
    if kind == "file":  # else langchain warns and autogenerates a filename
        out["filename"] = str(block.get("ziro_name", "file")).replace("\\", "/").rsplit("/", 1)[-1]
    return out, None


def prepare_for_model(
    messages: list[BaseMessage], model: str | None, provider: str | None,
    force_stub: bool = False, thread: str | None = None,
) -> tuple[list[BaseMessage], set[str], list[tuple[int, str]]]:
    """Returns (messages, sent kinds, stub notices as (message index, text))."""
    sent: set[str] = set()
    notices: list[tuple[int, str]] = []
    if not any(isinstance(m.content, list) and any(_is_media(b) for b in m.content)
               for m in messages):
        return messages, sent, notices
    mods = input_modalities(model, provider, thread)
    openrouter = provider_name(provider) == "openrouter"
    out: list[BaseMessage] = []
    for i, m in enumerate(messages):
        if not (isinstance(m.content, list) and any(_is_media(b) for b in m.content)):
            out.append(m)
            continue
        content: list[str | dict[str, object]] = []
        for b in m.content:
            if isinstance(b, dict) and _is_media(b):
                nb, note = _prepare(b, mods, openrouter, sent, force_stub)
                content.append(nb)
                if note:
                    notices.append((i, note))
            elif isinstance(b, (str, dict)):
                content.append(b)
        out.append(m.model_copy(update={"content": content}))
    return out, sent, notices


def media_description(content: object) -> str:
    """One line per media block, for text-only renderings (summarizer, logs)."""
    if not isinstance(content, list):
        return ""
    return "\n".join(f"[{describe(b)}]" for b in content if is_media_block(b))
