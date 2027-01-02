"""OpenRouter cost metadata and Claude cache markers.

``ChatOpenAI`` strips ``cache_control`` from tool messages, and in an agent loop the last stable message is
nearly always one, so the marker cannot ride on the LangChain message."""

from __future__ import annotations

from typing import Any

from langchain_core.language_models import LanguageModelInput
from langchain_core.outputs import ChatGenerationChunk
from langchain_openai.chat_models import ChatOpenAI

from ziro.llm.cache import breakpoints, mark_content


class OpenRouterChatOpenAI(ChatOpenAI):
    """Preserve the cost that LangChain drops when normalizing streamed token usage."""

    def _convert_chunk_to_generation_chunk(
        self, chunk: dict, default_chunk_class: type, base_generation_info: dict | None
    ) -> ChatGenerationChunk | None:
        generation = super()._convert_chunk_to_generation_chunk(chunk, default_chunk_class, base_generation_info)
        usage = chunk.get("usage")
        if generation is not None and isinstance(usage, dict) and usage.get("cost") is not None:
            # LangChain concatenates lists on merge, but two different floats raise TypeError.
            generation.message.response_metadata["ziro_cost"] = [usage["cost"]]
        return generation


class CachingChatOpenAI(OpenRouterChatOpenAI):
    """Marks a call made with the ``ziro_cache_ttl`` argument; no ``ziro_*`` argument is ever sent."""

    def _get_request_payload(
        self, input_: LanguageModelInput, *, stop: list[str] | None = None, **kwargs: Any
    ) -> dict:
        ttl = kwargs.pop("ziro_cache_ttl", None)
        system_only = kwargs.pop("ziro_cache_system_only", False)
        payload = super()._get_request_payload(input_, stop=stop, **kwargs)
        if ttl is None:
            return payload
        messages = self._convert_input(input_).to_messages()
        sent = payload.get("messages") or []
        if len(sent) == len(messages):  # else the indexes do not line up
            for i in breakpoints(messages, system_only):
                marked = mark_content(sent[i].get("content"), ttl)
                if marked is not None:
                    sent[i]["content"] = marked
        return payload
