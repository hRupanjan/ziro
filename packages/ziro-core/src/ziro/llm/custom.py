"""Dynamic custom LLM providers, user-defined in ``~/.ziro/custom_providers.json``.

A custom provider reuses a native adapter (``style: "openai"`` or
``style: "anthropic"``) pointed at the user's own ``base_url``/``headers`` — an
OpenAI-compatible or Anthropic-compatible third-party endpoint. Each label
becomes one ``ProviderSpec``, registered into ``ziro.llm.registry._PROVIDERS``
at import time (see ``register_custom_providers`` call at the bottom of
``registry.py``) so it is visible through the same ``available_providers()`` /
``get_provider()`` surface as a built-in.

Tolerant by design: a missing/malformed file, or one bad label entry, never
raises — the rest of the app must keep working regardless of what a user
hand-edited into this file. A label colliding with a built-in name is skipped
(never shadow a built-in)."""

from __future__ import annotations

import json
import os
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING

from ziro.llm.models import Connection, ProviderSpec
from ziro.state.env_store import persist_env, provider_env

if TYPE_CHECKING:
    # Annotation-only — keeps the adapter SDK import off this module's load
    # path (see _loader_for below); only the returned thunk imports it.
    from ziro.llm.adapter import LLMAdapter

CUSTOM_PROVIDERS_FILE = Path.home() / ".ziro" / "custom_providers.json"

# Never let a user-defined label shadow a shipped provider.
_BUILTIN_LABELS = {"openrouter", "anthropic", "openai"}


def load_custom_providers() -> dict[str, dict]:
    """Read + parse the custom-providers file. Missing file, unreadable file,
    or non-dict JSON all degrade to ``{}`` — never raise."""
    try:
        data = json.loads(CUSTOM_PROVIDERS_FILE.read_text(encoding="utf-8"))
    except Exception:
        return {}
    return data if isinstance(data, dict) else {}


def save_custom_provider(
    label: str,
    *,
    style: str,
    base_url: str,
    headers: dict[str, str],
    models: list[str],
) -> None:
    """Write/merge one label's entry into the custom-providers file (used by
    the wizard, Task 5)."""
    data = load_custom_providers()
    data[label] = {"style": style, "base_url": base_url, "headers": headers, "models": models}
    CUSTOM_PROVIDERS_FILE.parent.mkdir(parents=True, exist_ok=True)
    CUSTOM_PROVIDERS_FILE.write_text(json.dumps(data, indent=2), encoding="utf-8")


def commit_custom_provider(
    *,
    label: str,
    style: str,
    base_url: str,
    api_key: str,
    extra_headers_json: str,
    models_csv: str,
) -> None:
    """Validate a user-filled "add custom provider" form, persist it, and
    register it live in this process. Raises ``ValueError`` (message meant
    for inline display) on any bad input — the caller (wizard screen /
    console prompt, Task 6) shows it and lets the user retry; nothing is
    written on a rejected form.

    Shared by both entry points so validation lives in exactly one place."""
    label = label.strip()
    if not label:
        raise ValueError("label required")
    if label in _BUILTIN_LABELS:
        raise ValueError(f"'{label}' is a built-in provider name")
    if style not in {"openai", "anthropic"}:
        raise ValueError("style must be openai or anthropic")
    if extra_headers_json.strip():
        try:
            headers = json.loads(extra_headers_json)
        except json.JSONDecodeError as exc:
            raise ValueError(f"extra headers: invalid JSON ({exc})") from exc
        if not isinstance(headers, dict):
            raise ValueError("extra headers must be a JSON object")
    else:
        headers = {}
    models = [m.strip() for m in models_csv.split(",") if m.strip()]
    if not models:
        raise ValueError("at least one model required")

    save_custom_provider(label, style=style, base_url=base_url.strip(),
                          headers=headers, models=models)
    env = provider_env(label)
    persist_env({env["key"]: api_key, env["model"]: models[0]})

    # Function-local: registry.py imports THIS module at module load time
    # (the register_custom_providers call at its bottom) — importing registry
    # back at module scope here would be a circular import.
    from ziro.llm.registry import _PROVIDERS

    register_custom_providers(_PROVIDERS)


class StaticCapabilities:
    """A permissive ``CapabilitySource`` over a user-supplied model list — there
    is no live catalog to query for an arbitrary third-party endpoint."""

    def __init__(self, models: list[str]) -> None:
        self._models = list(models)

    def list_models(self) -> list[str]:
        return list(self._models)

    def context_length(self, model: str) -> int | None:
        return 128_000

    def max_completion_tokens(self, model: str) -> int | None:
        return 8_192

    def supports_parameter(self, model: str, parameter: str) -> bool | None:
        return True  # permissive: user's own endpoint, params sent as-is

    def supports_multimodal(self, model: str) -> bool | None:
        return False


class CustomConnection:
    """Resolves ``<LABEL>_API_KEY`` from env at call time, mirroring every
    other provider's connection resolver."""

    def __init__(self, label: str, base_url: str, headers: dict[str, str]) -> None:
        self._key_env = provider_env(label)["key"]
        self._base_url = base_url or None
        self._headers = dict(headers or {})

    def resolve(self) -> Connection:
        return Connection(
            api_key=os.getenv(self._key_env, ""),
            base_url=self._base_url,
            headers=dict(self._headers),
        )


def _loader_for(style: str) -> Callable[[], "type[LLMAdapter]"]:
    """A thunk that imports and returns the native adapter class for ``style``
    on demand — keeps the adapter SDK import off the registry read path."""

    def _load() -> "type[LLMAdapter]":
        if style == "anthropic":
            from ziro.llm.providers.anthropic.adapter import AnthropicAdapter

            return AnthropicAdapter
        from ziro.llm.providers.openai.adapter import OpenAIAdapter

        return OpenAIAdapter

    return _load


def register_custom_providers(providers: dict[str, ProviderSpec]) -> None:
    """Mutate ``providers`` in place, adding one ``ProviderSpec`` per label
    loaded from the custom-providers file. A label already present (a
    built-in) is left untouched; a malformed entry is skipped, other labels
    still load."""
    for label, cfg in load_custom_providers().items():
        if label in providers:
            continue
        try:
            style = cfg.get("style", "openai")
            providers[label] = ProviderSpec(
                name=label,
                adapter_loader=_loader_for(style),
                capabilities=StaticCapabilities(cfg.get("models", [])),
                connection=CustomConnection(label, cfg.get("base_url", ""), cfg.get("headers", {})),
                stub=False,
            )
        except Exception:
            continue
