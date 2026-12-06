"""Dynamic custom LLM providers, user-defined in ``custom_providers.json`` under
the current home (``ZIRO_HOME``, default ``~/.ziro``).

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
import re
import time
from collections.abc import Callable
from urllib.parse import urlparse
from pathlib import Path
from typing import TYPE_CHECKING, Literal

from ziro.core.paths import resolve_user_data_dir, resolve_user_root
from ziro.llm.models import Connection, ProviderSpec
from ziro.secrets import SecretStore, get_secret
from ziro.state.env_store import persist_env, provider_env

_CACHE_TTL_S = 24 * 3600

if TYPE_CHECKING:
    # Annotation-only — keeps the adapter SDK import off this module's load
    # path (see _loader_for below); only the returned thunk imports it.
    from ziro.llm.adapter import LLMAdapter


def custom_providers_file() -> Path:
    """This home's custom-providers file; another home's labels are its accounts."""
    return resolve_user_root() / "custom_providers.json"


# Never let a user-defined label shadow a shipped provider.
_BUILTIN_LABELS = {"openrouter", "anthropic", "openai"}


def load_custom_providers() -> dict[str, dict]:
    """Read + parse the custom-providers file. Missing file, unreadable file,
    or non-dict JSON all degrade to ``{}`` — never raise."""
    try:
        data = json.loads(custom_providers_file().read_text(encoding="utf-8"))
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
    path = custom_providers_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2), encoding="utf-8")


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


class CustomCapabilities:
    """A permissive ``CapabilitySource`` for a custom provider. ``list_models``
    fetches the endpoint's live model list — ``{base_url}/models`` for an
    openai-compatible endpoint, ``{base_url}/v1/models`` for an
    anthropic-compatible one — disk-cached (24h) like the native catalogs, and
    falls back to the user-entered model list whenever the endpoint can't be
    reached (no key, no ``base_url``, no ``/models`` endpoint, network error).
    The remaining capabilities stay permissive: the user's own endpoint decides
    what it accepts, so params are sent as-is. ``input_modalities`` (optional
    list in the custom-providers file) declares what the endpoint accepts;
    default text only."""

    answers_from: Literal["catalog", "fallback"] = "fallback"

    def __init__(
        self,
        *,
        label: str,
        style: str,
        base_url: str,
        headers: dict[str, str],
        models: list[str],
        input_modalities: list[str] | None = None,
    ) -> None:
        self._modalities = frozenset(input_modalities or ["text"])
        self._declared = frozenset(input_modalities) if input_modalities else None
        self._key_env = provider_env(label)["key"]
        self._style = style
        self._base_url = (base_url or "").rstrip("/")
        self._headers = dict(headers or {})
        self._fallback = list(models)
        stem = re.sub(r"[^A-Za-z0-9_.-]", "_", label)
        self._cache_path = resolve_user_data_dir() / f"custom_{stem}_model_catalog.json"
        self._cached: list[str] | None = None

    def list_models(self) -> list[str]:
        if self._cached is None:
            self._cached = self._resolve()
        return list(self._cached) if self._cached else list(self._fallback)

    def _resolve(self) -> list[str]:
        key = get_secret(self._key_env)
        if not key or not self._base_url:
            return []  # no credentials/endpoint → caller uses the typed fallback
        disk = self._read_disk()
        if disk is not None:
            return disk
        live = self._fetch(key)
        if live:
            self._write_disk(live)
        return live

    def _fetch(self, key: str) -> list[str]:
        try:
            import httpx

            if self._style == "anthropic":
                suffix = "/models" if self._base_url.endswith("/v1") else "/v1/models"
                url = self._base_url + suffix
                headers = {"x-api-key": key, "anthropic-version": "2023-06-01"}
            else:
                url = self._base_url + "/models"
                headers = {"Authorization": f"Bearer {key}"}
            # user extra_headers (org, version, …); per-request {thread_id}
            # templates have no session here, so they are left off.
            headers.update({k: v for k, v in self._headers.items() if "{" not in v})
            resp = httpx.get(url, headers=headers, timeout=5.0)
            resp.raise_for_status()
            return sorted(
                m["id"] for m in resp.json().get("data", [])
                if isinstance(m, dict) and isinstance(m.get("id"), str)
            )
        except Exception:  # noqa: BLE001 — a catalog read must never crash a build/turn
            return []

    def _read_disk(self) -> list[str] | None:
        try:
            if (time.time() - os.path.getmtime(self._cache_path)) > _CACHE_TTL_S:
                return None
            return json.loads(self._cache_path.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            return None

    def _write_disk(self, models: list[str]) -> None:
        try:
            self._cache_path.parent.mkdir(parents=True, exist_ok=True)
            self._cache_path.write_text(json.dumps(models), encoding="utf-8")
        except Exception:  # noqa: BLE001
            pass

    def context_length(self, model: str) -> int | None:
        return 128_000

    def max_completion_tokens(self, model: str) -> int | None:
        return 8_192

    def supports_parameter(self, model: str, parameter: str) -> bool | None:
        return True  # permissive: user's own endpoint, params sent as-is

    def input_modalities(self, model: str) -> frozenset[str] | None:
        return self._modalities

    def declared_modalities(self) -> frozenset[str] | None:
        """The file's ``input_modalities`` as written, ``None`` when it had none."""
        return self._declared


def gateway_session_headers(base_url: str) -> dict[str, str]:
    """Session headers a known gateway requires, as ``{thread_id}`` templates.
    OpenCode Zen rejects any request without ``x-opencode-session``
    (400 MissingSessionID), so its endpoints get one per conversation."""
    host = urlparse(base_url or "").hostname or ""
    if host == "opencode.ai" or host.endswith(".opencode.ai"):
        return {"x-opencode-session": "{thread_id}"}
    return {}


class CustomConnection:
    """Resolves ``<LABEL>_API_KEY`` from env at call time, mirroring every
    other provider's connection resolver. Header values may hold ``{thread_id}``
    (filled per request by the adapter); a user-set header always wins over a
    gateway default."""

    def __init__(self, label: str, base_url: str, headers: dict[str, str]) -> None:
        self._key_env = provider_env(label)["key"]
        self._base_url = base_url or None
        self._headers = {**gateway_session_headers(base_url), **(headers or {})}

    def resolve(self, secret_store: "SecretStore | None" = None) -> Connection:
        return Connection(
            api_key=get_secret(self._key_env, secret_store),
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
                capabilities=CustomCapabilities(
                    label=label,
                    style=style,
                    base_url=cfg.get("base_url", ""),
                    headers=cfg.get("headers", {}),
                    models=cfg.get("models", []),
                    input_modalities=cfg.get("input_modalities") or None,
                ),
                connection=CustomConnection(label, cfg.get("base_url", ""), cfg.get("headers", {})),
                stub=False,
            )
        except Exception:
            continue
