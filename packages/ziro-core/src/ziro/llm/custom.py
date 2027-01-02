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

import contextlib
import json
import os
import re
import time
from collections.abc import Callable
from urllib.parse import urlparse
from pathlib import Path
from typing import TYPE_CHECKING, Literal, TypedDict

from ziro.core.paths import resolve_user_data_dir, resolve_user_root
from ziro.core.version import ziro_version
from ziro.llm.catalog import CATALOG, CatalogEntry, catalog_entry
from ziro.llm.catalog_models import CatalogCapabilities, catalog_cache_path
from ziro.llm.models import Connection, ProviderSpec
from ziro.secrets import SecretStore, get_secret
from ziro.state.env_store import persist_env, provider_env
from ziro.state.fileio import atomic_write_text, file_lock, load_json, read_text_retry

_CACHE_TTL_S = 24 * 3600
# Sent for a keyless provider: the OpenAI client refuses an empty key.
NO_KEY = "no-key"
# The headers that carry a login, as the client libraries spell them: they compare the exact case.
_LOGIN_HEADERS = {"authorization": "Authorization", "x-api-key": "X-Api-Key"}

if TYPE_CHECKING:
    # Annotation-only — keeps the adapter SDK import off this module's load
    # path (see _loader_for below); only the returned thunk imports it.
    from ziro.llm.adapter import LLMAdapter


def custom_providers_file() -> Path:
    """This home's custom-providers file; another home's labels are its accounts."""
    return resolve_user_root() / "custom_providers.json"


# Never let a user-defined label shadow a shipped provider.
_BUILTIN_LABELS = {"openrouter", "anthropic", "openai"}


class ProvidersFileError(ValueError):
    """The providers file exists but cannot be read as entries, so nothing was written."""


def load_custom_providers() -> dict[str, dict]:
    """Read + parse the custom-providers file. Missing file, unreadable file,
    or non-dict JSON all degrade to ``{}``, and an entry that is not an object is
    dropped — never raise."""
    return {label: cfg for label, cfg in load_json(custom_providers_file()).items() if isinstance(cfg, dict)}


def update_custom_providers(change: Callable[[dict[str, dict]], None]) -> None:
    """Read, ``change`` and write the file under its lock. Raises ``ProvidersFileError``
    and leaves the file alone when it is not a JSON object: writing over it would
    lose every entry in it."""
    path = custom_providers_file()
    with file_lock(path):
        try:
            data = json.loads(read_text_retry(path))
        except FileNotFoundError:
            data = {}
        except (OSError, ValueError) as exc:
            raise ProvidersFileError(f"{path} cannot be read as JSON. Fix or move the file, then try again.") from exc
        if not isinstance(data, dict):
            raise ProvidersFileError(f"{path} does not hold a JSON object. Fix or move the file, then try again.")
        before = json.dumps(data)
        change(data)
        if json.dumps(data) != before:
            atomic_write_text(path, json.dumps(data, indent=2), secret=True)  # extra headers can hold a credential


def save_custom_provider(
    label: str,
    *,
    style: str,
    base_url: str,
    headers: dict[str, str],
    models: list[str],
    catalog: str = "",
    context_length: int | None = None,
) -> None:
    """Write one label's whole entry into the custom-providers file. ``catalog``
    links it to its catalog row (see ``linked_entry``)."""
    entry: dict[str, object] = {"catalog": catalog} if catalog else {}
    entry |= {"style": style, "base_url": base_url, "headers": headers, "models": models}
    if context_length is not None:
        entry["context_length"] = context_length
    update_custom_providers(lambda data: data.update({label: entry}))


def remove_custom_provider(label: str) -> bool:
    """Drop one label's entry. True when there was one."""
    removed: list[dict] = []

    def change(data: dict[str, dict]) -> None:
        if label in data:
            removed.append(data.pop(label))

    update_custom_providers(change)
    return bool(removed)


def linked_entry(label: str) -> CatalogEntry | None:
    """The catalog row ``label``'s entry in this home's file is linked to. None for
    the user's own entry: no ``catalog`` field, or one that is not the label itself."""
    row = catalog_entry(label)
    if row is None or row.builtin:
        return None
    return row if load_custom_providers().get(label, {}).get("catalog") == label else None


def _holds_login(headers: object) -> bool:
    return isinstance(headers, dict) and any(
        str(name).lower() in _LOGIN_HEADERS and isinstance(value, str) and value.strip()
        for name, value in headers.items())


def has_header_login(label: str) -> bool:
    """Whether ``label`` is the user's own entry and a header they wrote is its login, so it needs no key."""
    return (label not in _BUILTIN_LABELS and linked_entry(label) is None
            and _holds_login(load_custom_providers().get(label, {}).get("headers")))


def provider_ready(label: str, store: SecretStore | None = None) -> bool:
    """Whether ``label`` can be used now: a native provider with a key, or an entry in this home's
    file with the key it needs or its own login header. A key alone never connects a provider."""
    if label not in _BUILTIN_LABELS and label not in load_custom_providers():
        return False
    row = linked_entry(label)
    return ((row is not None and row.sign_in == "none") or has_header_login(label)
            or bool(get_secret(provider_env(label)["key"], store)))


def entry_model(label: str) -> str:
    """The model ``label``'s entry runs by default: its ``<STEM>_MODEL``, else the first
    of its ``models``. Empty when none is known."""
    if model := os.environ.get(provider_env(label)["model"]):
        return model
    models = load_custom_providers().get(label, {}).get("models")
    return next((m for m in models if isinstance(m, str) and m), "") if isinstance(models, list) else ""


def shown_name(label: str) -> str:
    row = catalog_entry(label)
    own = label in load_custom_providers() and label not in _BUILTIN_LABELS and linked_entry(label) is None
    return row.name if row and not own else label


def not_connected_text(label: str) -> str:
    return (f"This chat uses {shown_name(label)}, which is not connected. Run `/login {label}`, "
            "or pick another model with `/model`.")


def no_model_text(label: str) -> str:
    return f"Pick a model for {shown_name(label)} with `/model`."


def connection_problem(provider: str, model: str | None, store: SecretStore | None = None) -> str | None:
    """Why a chat on this pair cannot send now, as a text for the user. None when it can. Reads the
    saved login as it is now, so a sign-out in another ziro process counts too."""
    if not provider_ready(provider, store):
        return not_connected_text(provider)
    return None if model else no_model_text(provider)


def _host(base_url: object) -> str:
    try:
        return urlparse(str(base_url or "")).hostname or ""
    except ValueError:
        return ""


def key_name_conflict(label: str, key_env: str, base_url: str) -> str | None:
    """Another provider that reads ``key_env`` on a different host, where ``label``
    would then send that provider's key. The native three count too."""
    if not key_env:
        return None
    others = {row.id: (row.key_env, row.base_url) for row in CATALOG if row.builtin}
    for other, cfg in load_custom_providers().items():
        others.setdefault(other, (provider_env(other)["key"], cfg.get("base_url", "")))
    host = _host(base_url)
    return next((other for other, (name, url) in others.items()
                 if other != label and name == key_env and (not host or _host(url) != host)), None)


class CustomProviderForm(TypedDict):
    label: str
    style: str
    base_url: str
    headers: dict[str, str]
    models: list[str]


def validate_custom_provider(
    *, label: str, style: str, base_url: str, extra_headers_json: str, models_csv: str,
) -> CustomProviderForm:
    """The entry a user-filled "add custom provider" form describes, as ``save_custom_provider``
    takes it. Raises ``ValueError`` (message meant for inline display) on any bad input."""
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

    base_url = base_url.strip()
    existing = load_custom_providers().get(label)
    if catalog_entry(label) is not None and (existing is None or linked_entry(label)):
        raise ValueError(f"'{label}' is in the provider list. Pick it there, or use another name.")
    if existing is None or _host(existing.get("base_url")) != _host(base_url):
        key_env = provider_env(label)["key"]
        if other := key_name_conflict(label, key_env, base_url):
            raise ValueError(f"'{other}' already uses {key_env} on another address. Use another name.")
    return {"label": label, "style": style, "base_url": base_url, "headers": headers, "models": models}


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
    register it live in this process. Raises ``ValueError`` on any bad input
    (see ``validate_custom_provider``); nothing is written on a rejected form."""
    form = validate_custom_provider(label=label, style=style, base_url=base_url,
                                    extra_headers_json=extra_headers_json, models_csv=models_csv)
    save_custom_provider(**form)
    env = provider_env(form["label"])
    persist_env({env["key"]: api_key, env["model"]: form["models"][0]})

    sync_custom_provider(form["label"])


def _model_cache_path(label: str) -> Path:
    stem = re.sub(r"[^A-Za-z0-9_.-]", "_", label)
    return resolve_user_data_dir() / f"custom_{stem}_model_catalog.json"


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
        self._cache_path = _model_cache_path(label)
        self._cached: list[str] | None = None

    def list_models(self) -> list[str]:
        if self._cached is None:
            self._cached = self._resolve()
        return list(self._cached) if self._cached else list(self._fallback)

    def _resolve(self) -> list[str]:
        key = get_secret(self._key_env) if self._key_env else NO_KEY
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
    """Headers a known gateway asks for. OpenCode rejects a request without
    ``x-opencode-session`` (400 MissingSessionID), so its endpoints get one per
    conversation: a hash, because a thread id can carry the user's name. It also
    asks a client to name itself."""
    host = urlparse(base_url or "").hostname or ""
    if host == "opencode.ai" or host.endswith(".opencode.ai"):
        return {"x-opencode-session": "{session_hash}", "User-Agent": f"ziro/{ziro_version()}"}
    return {}


class CustomConnection:
    """Resolves ``<LABEL>_API_KEY`` from env at call time, mirroring every
    other provider's connection resolver. Header values may hold ``{thread_id}``
    (filled per request by the adapter); a user-set header always wins over a
    gateway default. A provider with no key name gets ``NO_KEY``; no store is asked.
    ``header_login``: the user's own entry whose headers hold its login, so it works without a key."""

    def __init__(self, label: str, base_url: str, headers: dict[str, str], style: str = "openai") -> None:
        self._key_env = provider_env(label)["key"]
        self._style = style
        self.header_login = linked_entry(label) is None and _holds_login(headers)
        headers = {_LOGIN_HEADERS.get(name.lower(), name): value for name, value in (headers or {}).items()}
        self._base_url = base_url or None
        written = {name.lower() for name in headers}
        defaults = {k: v for k, v in gateway_session_headers(base_url).items() if k.lower() not in written}
        self._headers = {**defaults, **headers}
        self._row = None if "authorization" in written else linked_entry(label)

    def resolve(self, secret_store: "SecretStore | None" = None) -> Connection:
        key = get_secret(self._key_env, secret_store) if self._key_env else NO_KEY
        headers = dict(self._headers)
        row = self._row
        # The Anthropic client adds an exported ANTHROPIC_AUTH_TOKEN to every request, whatever
        # the host. This provider's own key in its place keeps that token from leaving.
        if row and (row.bearer or (row.style == "anthropic" and os.environ.get("ANTHROPIC_AUTH_TOKEN"))):
            headers["Authorization"] = f"Bearer {key or NO_KEY}"
        elif self.header_login:
            own = key or headers.get("X-Api-Key") or NO_KEY
            if self._style != "anthropic":
                key = own
            elif os.environ.get("ANTHROPIC_AUTH_TOKEN"):
                headers.setdefault("Authorization", f"Bearer {own}")
        return Connection(api_key=key, base_url=self._base_url, headers=headers)


class _Unknown:
    """The capabilities of a provider that is not connected: nothing is known and nothing is asked."""

    def list_models(self) -> list[str]:
        return []

    def context_length(self, model: str) -> int | None:
        return None

    def max_completion_tokens(self, model: str) -> int | None:
        return None

    def supports_parameter(self, model: str, parameter: str) -> bool | None:
        return None

    def input_modalities(self, model: str) -> frozenset[str] | None:
        return None


class _NoLogin:
    def resolve(self, secret_store: "SecretStore | None" = None) -> Connection:
        return Connection(api_key="")


def _no_adapter() -> "type[LLMAdapter]":
    from ziro.llm.not_connected import NotConnectedAdapter

    return NotConnectedAdapter


def not_connected_spec(label: str) -> ProviderSpec:
    return ProviderSpec(name=label, adapter_loader=_no_adapter, capabilities=_Unknown(), connection=_NoLogin(),
                        stub=True)


def needs_login(spec: ProviderSpec) -> bool:
    """Whether ``spec`` cannot work without a key. A host's own provider may: its resolver decides."""
    if spec.name == "anthropic":  # its client also takes this one from the environment
        return not os.environ.get("ANTHROPIC_AUTH_TOKEN")
    if isinstance(spec.connection, CustomConnection):
        return not spec.connection.header_login
    return spec.name in _BUILTIN_LABELS or isinstance(spec.connection, _NoLogin)


def _connection_for(label: str, cfg: dict) -> CustomConnection:
    return CustomConnection(label, cfg.get("base_url", ""), cfg.get("headers", {}), cfg.get("style", "openai"))


def current_connection(label: str, store: SecretStore | None = None) -> Connection | None:
    """The login ``label`` has now, from the file and the store, not from the live registry."""
    from ziro.llm.registry import _PROVIDERS

    if label not in _BUILTIN_LABELS:
        cfg = load_custom_providers().get(label)
        if not isinstance(cfg, dict):
            return None
        return _connection_for(label, cfg).resolve(store)
    return _PROVIDERS[label].connection.resolve(store)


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


def _spec_for(label: str, cfg: dict) -> ProviderSpec:
    style = cfg.get("style", "openai")
    if row := linked_entry(label):
        source = CatalogCapabilities(
            row,
            base_url=cfg.get("base_url", ""),
            key_env=row.key_env,
            models=cfg.get("models", []),
            context_length=cfg.get("context_length"),
        )
        return ProviderSpec(
            name=label,
            adapter_loader=_loader_for(style),
            capabilities=source,
            connection=_connection_for(label, cfg),
            gate=source,
        )
    return ProviderSpec(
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
        connection=_connection_for(label, cfg),
        stub=False,
    )


def register_custom_providers(providers: dict[str, ProviderSpec]) -> None:
    """Mutate ``providers`` in place, adding one ``ProviderSpec`` per label
    loaded from the custom-providers file. A label already present (a
    built-in) is left untouched; a malformed entry is skipped, other labels
    still load."""
    for label, cfg in load_custom_providers().items():
        if label in providers:
            continue
        try:
            providers[label] = _spec_for(label, cfg)
        except Exception:
            continue


def sync_custom_provider(label: str) -> None:
    """Bring this process in line with a change to ``label``'s entry or key: the live
    entry is replaced, or removed when the file has none, its cached model list is
    dropped, and compiled subagents are built again. A native provider only has the
    last one."""
    # Function-local: registry.py imports THIS module at module load time
    # (the register_custom_providers call at its bottom) — importing registry
    # back at module scope here would be a circular import.
    from ziro.llm.registry import _PROVIDERS, note_credentials_changed

    if label not in _BUILTIN_LABELS:
        caches = [_model_cache_path(label)] + ([catalog_cache_path(label)] if catalog_entry(label) else [])
        for cache in caches:
            with contextlib.suppress(OSError):  # Windows refuses while a reader has it open
                cache.unlink()
        try:
            _PROVIDERS[label] = _spec_for(label, load_custom_providers()[label])
        except Exception:  # noqa: BLE001 - no entry, or a malformed one, which startup skips too
            _PROVIDERS.pop(label, None)
    note_credentials_changed()
