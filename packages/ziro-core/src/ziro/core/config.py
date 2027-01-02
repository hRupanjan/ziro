import os
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

import yaml
from pydantic import SecretStr

if TYPE_CHECKING:
    from ziro.core.agent_models import PersonaConfig, ToolPolicy
    from ziro.sandbox.config import SandboxConfig
    from ziro.tools.mcp_models import McpSelector
    from ziro.core.retry import RetryConfig
    from ziro.spec import PluginConfig
    from ziro.secrets import SecretStore
    from ziro.usage import UsageListener


def _load_env() -> None:
    """Load env layers (F19b trust + F28 user layer): real env vars > trusted
    project ``.env`` > ``~/.ziro/.env``; dev checkout loads the repo ``.env``
    first, unchanged. Single source of truth: ziro.state.env_store."""
    from ziro.state.env_store import load_env_layers

    load_env_layers()


_load_env()

def get_api_key() -> str:
    """The CURRENT OpenRouter key from the process default secret store (F57), re-read
    on every call so an in-session key change (/settings, F28) takes effect on the next
    LLM (re)build."""
    from ziro.secrets import get_secret

    return get_secret("OPENROUTER_API_KEY")


OPENROUTER_MODEL = os.getenv("OPENROUTER_MODEL", "google/gemini-2.5-flash-lite")
ANTHROPIC_MODEL = os.getenv("ANTHROPIC_MODEL", "")
# Bootstrap fallbacks only — the live catalog is authoritative; the wizard writes
# the real <PROVIDER>_MODEL once the user picks.
PROVIDER_DEFAULT_MODEL: dict[str, str] = {
    "openrouter": "google/gemini-2.5-flash-lite",
    "anthropic": "claude-sonnet-5",
    "openai": "gpt-4o",
}
OPENROUTER_BASE_URL = "https://openrouter.ai/api/v1"
OPENROUTER_REASONING_EFFORT = os.getenv("OPENROUTER_REASONING_EFFORT", "")
# A small whitelist so a typo'd /think value can't reach the provider. Empty / "off"
# both mean "no reasoning"; the rest are OpenRouter's effort levels.
# D88: unsupported levels are lowered during adapter construction.
VALID_REASONING_EFFORTS = ("high", "medium", "low", "off", "xhigh", "max", "")
DATABASE_URL = os.getenv("DATABASE_URL", "")
USE_PRODUCTION = bool(DATABASE_URL)


def get_default_provider(secret_store: "SecretStore | None" = None) -> str:
    """The global default provider for agents that don't pin their own. ``secret_store`` is
    the agent's own store, when it has one: the provider follows the keys the agent can use."""
    from ziro.state.env_store import default_provider

    return default_provider(secret_store)


def provider_api_key(provider: str, secret_store: "SecretStore | None" = None) -> str:
    """The current API key for ``provider`` from ``secret_store`` (None: the process default).
    ``provider`` may be a built-in or a dynamic custom label (resolved via
    ``provider_env``)."""
    from ziro.secrets import get_secret
    from ziro.state.env_store import provider_env

    return get_secret(provider_env(provider)["key"], secret_store)


def headless_problem(agent: str | None = None, thread_id: str | None = None, model: str | None = None) -> str | None:
    """Why a headless run cannot send, as a text for the user. ``None`` when it can.

    It looks at the pair the run resolves to, as ``TurnRunner`` does: the chat's stored choice,
    then the agent's pin, then the global default. An unknown agent falls back to the default
    provider; ``print_once`` reports the bad agent name itself."""
    from ziro.core.agent_profiles import get_agent_profile
    from ziro.llm.capabilities import model_owner
    from ziro.llm.catalog import catalog_entry
    from ziro.llm.custom import load_custom_providers, provider_ready
    from ziro.state.env_store import DEFAULT_PROVIDER_ENV, PROVIDER_ENV, provider_env
    from ziro.state.threads_index import thread_llm

    try:
        profile = get_agent_profile(agent)
    except ValueError:
        profile = None
    pinned = profile.provider if profile else None
    stored_provider, stored_model = thread_llm(thread_id) if thread_id else (None, None)
    provider = stored_provider or pinned or get_default_provider()
    if chosen := model or stored_model:
        provider = stored_provider or model_owner(chosen, provider)
    row = catalog_entry(provider)
    name = row.name if row else provider
    if not provider_ready(provider):
        if provider == "openrouter" and not (stored_provider or pinned or chosen or os.getenv(DEFAULT_PROVIDER_ENV)):
            return "No provider is connected. Run `ziro login`, or export a key such as OPENROUTER_API_KEY."
        if provider in PROVIDER_ENV or (row is None and provider in load_custom_providers()):
            return (f"{provider_env(provider)['key']} is not set. Run `ziro login {provider}`, or export the key.")
        return f"{name} is not connected. Run `ziro login {provider}`."
    if chosen or (profile and compatible_model(profile.model, provider, pinned)) or get_default_model(provider):
        return None
    return f"No model is picked for {name}. Run `ziro login {provider}`."


def get_default_model(provider: str | None = None) -> str:
    """The CURRENT default model for ``provider`` (default: the global default
    provider) — re-read from os.environ so an in-session change takes effect.
    ``provider`` may be a built-in or a dynamic custom label (resolved via
    ``provider_env``): its entry's first model, and empty when a catalog provider has
    no model picked yet."""
    from ziro.llm.catalog import catalog_entry
    from ziro.llm.custom import entry_model, linked_entry, load_custom_providers
    from ziro.state.env_store import provider_env

    prov = provider or get_default_provider()
    if prov in PROVIDER_DEFAULT_MODEL:
        return os.getenv(provider_env(prov)["model"], PROVIDER_DEFAULT_MODEL[prov])
    of_catalog = linked_entry(prov) or (catalog_entry(prov) and prov not in load_custom_providers())
    return entry_model(prov) or ("" if of_catalog else PROVIDER_DEFAULT_MODEL["openrouter"])


def compatible_model(pinned: str | None, provider: str, named_with: str | None = None) -> str:
    """Resolve an agent or policy pin. Native providers still reject another vendor's ids."""
    from ziro.llm.capabilities import model_owner, provider_of_model
    from ziro.llm.model_tiers import TIER_TOKENS, resolve_tier_model

    if pinned and pinned in TIER_TOKENS:
        return resolve_tier_model(TIER_TOKENS[pinned], provider)
    if not pinned or (named_with and named_with != provider):
        return get_default_model(provider)
    owner = model_owner(pinned, provider) if named_with else provider_of_model(pinned)
    return pinned if owner in (None, provider) else get_default_model(provider)


def get_reasoning_effort_default() -> str:
    # ZIRO_* (generic) wins; OPENROUTER_* kept as a back-compat fallback.
    return os.getenv(
        "ZIRO_REASONING_EFFORT",
        os.getenv("OPENROUTER_REASONING_EFFORT", OPENROUTER_REASONING_EFFORT),
    )


def get_database_url() -> str:
    return os.getenv("DATABASE_URL", DATABASE_URL)


def use_production() -> bool:
    return bool(get_database_url())

# App identity OpenRouter shows on its activity/rankings pages. Pulled from .env so
# the title + URL are configurable per deployment; defaults preserve prior behavior.
OPENROUTER_APP_TITLE = os.getenv("OPENROUTER_APP_TITLE", "Ziro")
OPENROUTER_APP_URL = os.getenv("OPENROUTER_APP_URL", "https://ziro-agent.com")
# Header names per OpenRouter spec; sent on every ChatOpenAI call below.
OPENROUTER_HEADERS = {
    "HTTP-Referer": OPENROUTER_APP_URL,
    "X-OpenRouter-Title": OPENROUTER_APP_TITLE,
}

LANGFUSE_PUBLIC_KEY = os.getenv("LANGFUSE_PUBLIC_KEY", "")
LANGFUSE_SECRET_KEY = os.getenv("LANGFUSE_SECRET_KEY", "")
LANGFUSE_HOST = os.getenv("LANGFUSE_HOST", "https://cloud.langfuse.com")


def _load_yaml_or_data(
    path: str | Path | None, data: dict | None
) -> dict | None:
    """Shared read seam for the dual-read config loaders (config consolidation).

    Returns the raw config dict, or ``None`` when no path is given or no file exists
    (the caller then substitutes its model default). Never reads the current folder:
    a cloned repo's root ``hooks.yaml`` would run before any trust check. A
    provided ``data`` (a pre-merged ``settings.yaml`` section) wins over any file
    and is deep-copied so a loader that mutates it in place (e.g. MCP token
    interpolation) never touches the caller's dict."""
    if data is not None:
        import copy

        return copy.deepcopy(data)
    if path is None or not (p := Path(path)).exists():
        return None
    with p.open() as f:
        return yaml.safe_load(f) or {}


DEFAULT_LONG_CONTEXT_TOKENS = 200_000
BOOL_CAP_FIELDS: tuple[str, ...] = ("vision", "reasoning", "tools", "long_context")
INT_CAP_FIELDS: tuple[str, ...] = ("context_length", "max_output")


@dataclass(frozen=True)
class ModelsConfig:
    """``models.yaml`` merged across the config layers (F43). ``capabilities`` is
    ``provider -> model -> {field: value}``; ``tiers`` is ``provider -> tier ->
    model`` with ``tier_layers`` naming the layer each pin came from; ``cache`` is
    passed through raw for F54/#208, which read it with ``.get(key, default)``."""

    long_context_tokens: int = DEFAULT_LONG_CONTEXT_TOKENS
    capabilities: Mapping[str, Mapping[str, Mapping[str, bool | int]]] = field(
        default_factory=dict
    )
    cache: Mapping[str, object] = field(default_factory=dict)
    tiers: Mapping[str, Mapping[str, str]] = field(default_factory=dict)
    tier_layers: Mapping[tuple[str, str], str] = field(default_factory=dict)


def models_yaml_layers() -> list[tuple[Path, str, bool]]:
    """``(path, layer_name, untrusted)`` for each ``<layer>/models.yaml`` that
    exists, most specific first. Layer names follow the config doctor."""
    from ziro.core.agent_profiles import _is_within, _untrusted_project_ziro
    from ziro.core.paths import PACKAGE_ROOT, project_config_dir, resolve_config_layers

    untrusted = _untrusted_project_ziro()
    project = project_config_dir()
    out: list[tuple[Path, str, bool]] = []
    for layer in resolve_config_layers():
        path = layer / "models.yaml"
        if not path.is_file():
            continue
        if layer == PACKAGE_ROOT:
            name = "bundled"
        elif project is not None and layer.resolve() == project.resolve():
            name = "project"
        else:
            name = "user"
        out.append((path, name, _is_within(layer, untrusted)))
    return out


def _positive_int(value: object) -> int | None:
    if isinstance(value, int) and not isinstance(value, bool) and value > 0:
        return value
    return None


def _cap_value(key: str, value: object, untrusted: bool) -> bool | int | None:
    """An override field's kept value, ``None`` when dropped. An untrusted layer
    may only narrow: bool fields to ``False``, never an int field."""
    if key in BOOL_CAP_FIELDS and isinstance(value, bool):
        return None if untrusted and value else value
    if key in INT_CAP_FIELDS and not untrusted:
        return _positive_int(value)
    return None


# The last merge, keyed by the layers' bytes (not mtime: a same-size rewrite
# can land in the same mtime tick) and the configured providers.
_MODELS_CACHE: tuple[object, ModelsConfig] | None = None


def load_models_config() -> ModelsConfig:
    """Merge ``models.yaml`` across the config layers, most specific winning per
    key. Never raises on content: a file that fails to parse or is not a mapping
    skips that layer, a wrongly typed entry is dropped. Re-parsed only when a
    layer's bytes, its trust, or the configured providers change."""
    global _MODELS_CACHE
    from loguru import logger

    from ziro.llm.registry import available_providers
    from ziro.state.env_store import MODEL_TIERS

    layers: list[tuple[Path, str, bool, bytes]] = []
    for path, name, untrusted in reversed(models_yaml_layers()):
        try:
            layers.append((path, name, untrusted, path.read_bytes()))
        except OSError as exc:
            logger.warning("ignoring {}: {}", path, exc)
    known = frozenset(available_providers())
    key = (known, tuple(layers))
    if _MODELS_CACHE is not None and _MODELS_CACHE[0] == key:
        return _MODELS_CACHE[1]
    long_ctx = DEFAULT_LONG_CONTEXT_TOKENS
    caps: dict[str, dict[str, dict[str, bool | int]]] = {}
    cache: dict[str, object] = {}
    tiers: dict[str, dict[str, str]] = {}
    tier_layers: dict[tuple[str, str], str] = {}
    for path, name, untrusted, raw in layers:
        try:
            doc = yaml.safe_load(raw.decode("utf-8")) or {}
        except (ValueError, yaml.YAMLError) as exc:
            logger.warning("ignoring {}: {}", path, exc)
            continue
        if not isinstance(doc, dict):
            logger.warning("ignoring {}: not a mapping", path)
            continue
        n = _positive_int(doc.get("long_context_tokens"))
        # A lower threshold widens long_context, so an untrusted layer may only raise it.
        if n is not None and (not untrusted or n > long_ctx):
            long_ctx = n
        section = doc.get("capabilities")
        for provider, models in section.items() if isinstance(section, dict) else ():
            for model, entry in models.items() if isinstance(models, dict) else ():
                for key, value in entry.items() if isinstance(entry, dict) else ():
                    kept = _cap_value(str(key), value, untrusted)
                    if kept is not None:
                        caps.setdefault(str(provider), {}).setdefault(str(model), {})[
                            str(key)
                        ] = kept
        section = doc.get("cache")
        if isinstance(section, dict) and not untrusted:
            cache.update({str(k): v for k, v in section.items()})
        section = doc.get("tiers")
        # An untrusted pin widens the model choice, and vetting it would fetch a model list.
        for provider, pins in section.items() if isinstance(section, dict) and not untrusted else ():
            if provider not in known or not isinstance(pins, dict):
                continue
            for tier, model in pins.items():
                if tier not in MODEL_TIERS or not isinstance(model, str) or not model:
                    continue
                tiers.setdefault(provider, {})[tier] = model
                tier_layers[(provider, tier)] = name
    cfg = ModelsConfig(
        long_context_tokens=long_ctx,
        capabilities=caps,
        cache=cache,
        tiers=tiers,
        tier_layers=tier_layers,
    )
    _MODELS_CACHE = (key, cfg)
    return cfg


def load_agent_config(
    path: str | Path | None = None, *, data: dict | None = None
) -> "PersonaConfig":
    """Persona (``agent_config.yaml`` or a ``settings.yaml`` ``persona`` section).
    Never raises on content: a missing or malformed file gives the defaults and
    an invalid field falls back to its default, with a ``ziro.config`` warning."""
    from ziro.core.agent_models import PersonaConfig
    from ziro.schemas.lenient import logger, validate_lenient

    raw: object
    try:
        raw = _load_yaml_or_data(path, data)
    except yaml.YAMLError as exc:
        logger.warning("ignoring %s: %s", path or "agent_config.yaml", exc)
        raw = None
    return validate_lenient(PersonaConfig, raw, source="settings.yaml[persona]")


def load_mcp_config(
    path: str | Path | None = None, *, data: dict | None = None
) -> "McpSelector":
    """Load mcp_servers.yaml or a settings.yaml ``mcp`` section into an ``McpSelector``.

    Interpolates two classes of token into every string field of a server entry
    (``args``, ``url``, and the values of ``env`` / ``headers``):

    - **Path tokens** — ``${PROJECT_ROOT}``, ``${AGENTS_DIR}``, ``${SKILLS_DIR}``,
      ``${DATA_DIR}`` → absolute paths.
    - **Environment variables** — any other ``${VAR}`` is expanded from the process
      environment (``.env`` is loaded at import). An unset var is left untouched and
      a warning is logged, so a missing secret surfaces instead of silently passing
      the literal ``${VAR}`` to the server.
    """
    import re

    from ziro.tools.mcp_models import McpSelector, validate_mcp

    data = _load_yaml_or_data(path, data)
    if data is None:
        return McpSelector()

    from ziro.core.paths import PROJECT_ROOT, AGENTS_DIR, SKILLS_DIR, resolve_workspace_data_dir
    tokens = {
        "${PROJECT_ROOT}": str(PROJECT_ROOT),
        "${AGENTS_DIR}": str(AGENTS_DIR),
        "${SKILLS_DIR}": str(SKILLS_DIR),
        "${DATA_DIR}": str(resolve_workspace_data_dir()),
    }

    def _interp(value: str) -> str:
        for token, repl in tokens.items():
            value = value.replace(token, repl)
        # ${VAR} / $VAR from the environment; os.path.expandvars leaves unset vars as-is.
        value = os.path.expandvars(value)
        for unresolved in re.findall(r"\$\{[A-Za-z_][A-Za-z0-9_]*\}", value):
            from loguru import logger

            logger.warning(
                "MCP config: environment variable {} is unset, left unexpanded", unresolved
            )
        return value

    def _interp_field(field: object) -> object:
        if isinstance(field, str):
            return _interp(field)
        if isinstance(field, list):
            return [_interp(x) if isinstance(x, str) else x for x in field]
        if isinstance(field, dict):
            return {k: _interp(v) if isinstance(v, str) else v for k, v in field.items()}
        return field

    servers = data.get("servers") if isinstance(data, dict) else None
    for server_cfg in servers.values() if isinstance(servers, dict) else ():
        if not isinstance(server_cfg, dict):
            continue
        for key in ("args", "url", "env", "headers", "command"):
            if key in server_cfg:
                server_cfg[key] = _interp_field(server_cfg[key])

    return validate_mcp(McpSelector, data, source="settings.yaml[mcp]")


def load_tool_policy(
    path: str | Path | None = None, *, data: dict | None = None
) -> "ToolPolicy":
    """``tool_policy.yaml`` or a ``settings.yaml`` ``tools`` section. An invalid
    value falls back to its default with a ``ziro.config`` warning; a YAML syntax
    error still raises (skipping a broken layer could drop its ``denylist``)."""
    from ziro.core.agent_models import ToolPolicy
    from ziro.schemas.lenient import validate_lenient

    raw = _load_yaml_or_data(path, data)
    return validate_lenient(ToolPolicy, raw, source="settings.yaml[tools]")


def load_compaction_config(path: str | Path | None = None, *, data: dict | None = None):
    """Load ``compaction_policy.yaml`` → ``CompactionConfig``.

    Mirrors ``load_policies()`` / ``load_tool_policy()``: a missing file yields
    library defaults (feature on, 0.75/0.50 band). The band validator on
    ``CompactionConfig`` rejects a misconfigured hysteresis gap.
    """
    from ziro.compaction.models import CompactionConfig

    data = _load_yaml_or_data(path, data)
    return CompactionConfig() if data is None else CompactionConfig(**data)


def load_attachment_config(path: str | Path | None = None, *, data: dict | None = None):
    """Load ``attachment_policy.yaml`` → ``AttachmentConfig``.

    Mirrors ``load_tool_policy`` / ``load_compaction_config``: a missing file yields
    library defaults (feature on, per-kind caps).
    """
    import logging
    from dataclasses import fields

    from ziro.io.attachments import AttachmentConfig, _default_caps

    data = _load_yaml_or_data(path, data)
    if data is None:
        return AttachmentConfig()
    data = dict(data)
    # Pre-@ keys: fold the image cap into max_bytes, drop the retired notices.
    legacy_cap = data.pop("max_image_bytes", None)
    for retired in ("allowed_image_types", "vision_unsupported_notice",
                    "oversize_notice", "unreadable_notice"):
        data.pop(retired, None)
    known = {f.name for f in fields(AttachmentConfig)}
    for key in [k for k in data if k not in known]:
        logging.getLogger("ziro.config").warning("ignoring unknown attachments.%s", key)
        del data[key]
    cfg = AttachmentConfig(**data)
    # A partial max_bytes mapping overrides per kind; the rest keep their defaults.
    cfg.max_bytes = {**_default_caps(), **cfg.max_bytes}
    if legacy_cap is not None:
        try:
            cfg.max_bytes["image"] = int(legacy_cap)
        except (TypeError, ValueError):
            logging.getLogger("ziro.config").warning(
                "ignoring invalid attachments.max_image_bytes: %r", legacy_cap)
    return cfg


def load_handoff_config(path: str | Path | None = None, *, data: dict | None = None):
    """Load ``handoff_policy.yaml`` → ``HandoffConfig`` (F07 Human Handoff).

    Mirrors ``load_compaction_config()`` / ``load_attachment_config()``: a missing
    file yields library defaults (feature on). Resolved per-agent (with project-root
    fallback) by ``AgentProfile.load_handoff_config``.
    """
    from ziro.handoff.models import HandoffConfig

    data = _load_yaml_or_data(path, data)
    return HandoffConfig() if data is None else HandoffConfig(**data)


def load_webfetch_config(
    path: str | Path | None = None, overrides: dict | None = None, *, data: dict | None = None
):
    """Load ``webfetch_policy.yaml`` → ``WebFetchConfig`` (F-webfetch).

    Mirrors ``load_handoff_config()``: a missing file yields library defaults
    (feature on). Resolved per-agent (with project-root fallback) by
    ``AgentProfile.load_webfetch_config``.

    ``overrides`` (flavour-core, Task A3) is merged onto the parsed dict before
    the config is built — ``{**data, **overrides}``, so a flavour can turn the
    feature on/off or tweak it even with no file on disk. ``None``/``{}`` (no
    active flavour) leaves behaviour byte-identical to before this parameter.
    """
    from ziro.webfetch.models import WebFetchConfig

    merged = _load_yaml_or_data(path, data) or {}
    if overrides:
        merged = {**merged, **overrides}
    return WebFetchConfig(**merged)


def load_websearch_config(
    path: str | Path | None = None, overrides: dict | None = None, *, data: dict | None = None
):
    """Load ``websearch_policy.yaml`` → ``WebSearchConfig`` (native web_search).

    Mirrors ``load_webfetch_config()``: a missing file yields library defaults
    (feature on, DuckDuckGo backend). Resolved per-agent (with project-root
    fallback) by ``AgentProfile.load_websearch_config``. ``overrides`` follows the
    same flavour-merge contract as ``load_webfetch_config``.
    """
    from ziro.websearch.models import WebSearchConfig

    merged = _load_yaml_or_data(path, data) or {}
    if overrides:
        merged = {**merged, **overrides}
    return WebSearchConfig(**merged)


def load_agents_md_config(
    path: str | Path | None = None, overrides: dict | None = None, *, data: dict | None = None
):
    """Load ``agents_md_policy.yaml`` → ``AgentsMdConfig`` (F31).

    Mirrors ``load_webfetch_config()``: a missing file yields library defaults
    (feature on). Resolved per-agent (with project-root fallback) by
    ``AgentProfile.load_agents_md_config``.
    """
    from ziro.agents_md import AgentsMdConfig

    merged = _load_yaml_or_data(path, data) or {}
    if overrides:
        merged = {**merged, **overrides}
    return AgentsMdConfig(**merged)


def load_clarify_config(path: str | Path | None = None, *, data: dict | None = None):
    """Load ``clarify_policy.yaml`` → ``ClarifyConfig`` (ask_user_question tool).

    Mirrors ``load_webfetch_config()``: a missing file yields library defaults
    (feature on). Resolved per-agent (with project-root fallback) by
    ``AgentProfile.load_clarify_config``.
    """
    from ziro.clarify.models import ClarifyConfig

    data = _load_yaml_or_data(path, data)
    return ClarifyConfig() if data is None else ClarifyConfig(**data)


def load_system_info_config(path: str | Path | None = None, *, data: dict | None = None):
    """Load ``system_info_policy.yaml`` -> ``SystemInfoConfig`` (system_info tool).

    Mirrors ``load_clarify_config()``: a missing file yields library defaults
    (tool on, identity off). Resolved per-agent (with project-root fallback) by
    ``AgentProfile.load_system_info_config``.
    """
    from ziro.tools.system_info_models import SystemInfoConfig

    data = _load_yaml_or_data(path, data)
    return SystemInfoConfig() if data is None else SystemInfoConfig(**data)


def load_fs_config(path: str | Path | None = None, *, data: dict | None = None):
    """Load ``fs_policy.yaml`` → ``FsConfig`` (read_file / grep / glob_files).

    Mirrors ``load_webfetch_config()``: a missing file yields library defaults
    (feature on). Resolved per-agent (with project-root fallback) by
    ``AgentProfile.load_fs_config``.
    """
    from ziro.fs.models import FsConfig

    data = _load_yaml_or_data(path, data)
    return FsConfig() if data is None else FsConfig(**data)


def load_plugin_config(
    path: str | Path | None = None, overrides: dict | None = None, *, data: dict | None = None
) -> "PluginConfig":
    """Load ``plugin_config.yaml`` → ``PluginConfig`` (plugin policy).

    A missing file yields ``PluginConfig()`` — every field unset, so the caller's
    surface default applies. Both surfaces default OFF and substitute their own
    ``PluginConfig(enabled=False)`` rather than pass this through: ``AgentProfile``
    when no config layer supplies the file, ``SpecProfile`` when ``plugins=`` is
    unset.

    **Deliberately fails CLOSED, unlike every other loader in this module.** A
    malformed file yields ``PluginConfig(enabled=False)`` plus one ``ziro.config`` warning (never
    printed: this runs on the graph build thread):
    the file existing at all means the author intended to constrain something, and
    deferring to the next layer on a YAML typo would silently hand back the plugins
    they were fencing off. The cost — a typo disables all plugins until fixed — is
    acceptable because it is reported.
    """
    from pydantic import ValidationError

    from ziro.schemas.lenient import logger
    from ziro.spec import PluginConfig, PluginsSection

    path = Path(path) if path is not None else Path("plugin_config.yaml")
    try:
        if data is not None:
            import copy

            parsed: object = copy.deepcopy(data)
        elif path.exists():
            with path.open(encoding="utf-8") as f:
                parsed = yaml.safe_load(f) or {}
        else:
            parsed = {}
        if not isinstance(parsed, dict):
            raise TypeError(f"expected a mapping, got {type(parsed).__name__}")
        if overrides:
            parsed = {**parsed, **overrides}
        sec = PluginsSection.model_validate(parsed)
    except (OSError, ValueError, TypeError, yaml.YAMLError, ValidationError) as exc:
        # Fail closed, see the docstring. ValidationError is a ValueError; listed for clarity.
        logger.warning(
            "ignoring %s: %s; disabling all plugins for this agent until it is fixed", path, exc
        )
        return PluginConfig(enabled=False)
    globs = [entry for entry in sec.agent_shell if "*" in entry and entry != "*"]
    if globs:
        logger.warning("plugin_config.yaml agent_shell takes exact plugin ids or \"*\"; no match for %s", globs)
    return PluginConfig(
        enabled=sec.enabled,
        allow=tuple(sec.allow),
        deny=tuple(sec.deny),
        preapproved_marketplaces=tuple(sec.preapproved_marketplaces),
        agent_shell=tuple(sec.agent_shell),
        monitor_wake=sec.monitor_wake,
    )


def load_shell_config(
    path: str | Path | None = None,
    overrides: dict | None = None,
    *,
    data: dict | None = None,
    sandbox: "SandboxConfig | None" = None,
):
    """Load ``shell_policy.yaml`` → ``ShellConfig`` (F10 Shell Execution).

    Mirrors ``load_webfetch_config()`` / ``load_handoff_config()``: a missing file
    yields ``ShellConfig()`` — ``enabled=False``. **No file ⇒ no shell.** Resolved
    per-agent (with project-root fallback) by ``AgentProfile.load_shell_config``.

    ``overrides`` (flavour-core, Task A3) is merged onto the parsed dict before
    the config is built — see ``load_webfetch_config`` for the exact contract.

    ``sandbox`` (F53) is the agent's resolved ``sandbox:`` section, passed into the
    constructor so ``_check`` sees it. A ``sandbox`` key inside ``shell:`` (or in a
    flavour overlay) is dropped: the section is the only source.
    """
    from ziro.sandbox.config import SandboxConfig
    from ziro.tools.shell_models import ShellConfig

    merged = _load_yaml_or_data(path, data) or {}
    if overrides:
        merged = {**merged, **overrides}
    merged.pop("sandbox", None)
    return ShellConfig(**merged, sandbox=sandbox or SandboxConfig())


def load_voice_config(
    path: str | Path | None = None, overrides: dict | None = None, *, data: dict | None = None
):
    """Load ``voice_policy.yaml`` → ``VoiceConfig`` (F11 Voice I/O).

    Mirrors ``load_shell_config()`` / ``load_webfetch_config()``: a missing file
    yields ``VoiceConfig()`` — ``enabled=False``. **No file ⇒ no voice.** Resolved
    per-agent (with project-root fallback) by ``AgentProfile.load_voice_config``.

    ``overrides`` (flavour-core, Task A3) is merged onto the parsed dict before
    the config is built — see ``load_webfetch_config`` for the exact contract.
    """
    from ziro.voice.models import VoiceConfig

    merged = _load_yaml_or_data(path, data) or {}
    if overrides:
        merged = {**merged, **overrides}
    return VoiceConfig(**merged)


def load_queue_config(path: str | Path | None = None, *, data: dict | None = None):
    """Load ``queue_policy.yaml`` → ``QueueConfig`` (F13 Chat Queue).

    Mirrors ``load_shell_config()``: a missing file yields ``QueueConfig()`` — the
    worker queue disabled, the session queue default-sized. **No file ⇒ worker
    off** (the session queue still reads ``inflight_max_depth`` in interactive
    mode). Resolved per-agent (with project-root fallback) by
    ``AgentProfile.load_queue_config``.
    """
    from ziro.queue.models import QueueConfig

    data = _load_yaml_or_data(path, data)
    return QueueConfig() if data is None else QueueConfig(**data)


def load_hooks_config(path: str | Path | None = None, *, data: dict | None = None):
    """Load ``hooks.yaml`` → ``HooksConfig``.

    Mirrors ``load_compaction_config()`` / ``load_tool_policy()``: a missing file
    yields library defaults (feature on, empty hook list → no-op runner).
    """
    from ziro.hooks.models import HooksConfig

    data = _load_yaml_or_data(path, data)
    return HooksConfig() if data is None else HooksConfig(**data)


def load_permissions_policy(path: str | Path | None = None, *, data: dict | None = None):
    """Load ``permissions.yaml`` → ``PermissionPolicy``.

    Mirrors ``load_compaction_config()`` / ``load_hooks_config()``: a missing file
    yields safe defaults (enabled, default ``allow``, ``shell:*`` default-deny) —
    behavior identical to today until an operator writes rules.
    """
    from ziro.permissions.models import PermissionPolicy

    data = _load_yaml_or_data(path, data)
    return PermissionPolicy() if data is None else PermissionPolicy(**data)


def load_memory_config(path: str | Path | None = None, *, data: dict | None = None):
    """Load ``memory_policy.yaml`` → ``MemoryConfig``.

    Mirrors ``load_compaction_config()``: a missing file yields library defaults
    (feature on). The validators on ``MemoryConfig`` reject out-of-range tuning.
    """
    from ziro.memory.models import MemoryConfig

    data = _load_yaml_or_data(path, data)
    return MemoryConfig() if data is None else MemoryConfig(**data)


def load_subagent_policy(path: str | Path | None = None, *, data: dict | None = None):
    """Load ``subagent_policy.yaml`` → ``SpawnPolicy`` (F09 Subagents).

    Mirrors ``load_compaction_config()`` / ``load_permissions_policy()``: a missing
    file yields library defaults (feature on, ``max_depth=1``, parallel off). Resolved
    per-agent (with project-root fallback) by ``AgentProfile.load_subagent_policy``.
    """
    from ziro.subagents.models import SpawnPolicy

    data = _load_yaml_or_data(path, data)
    return SpawnPolicy() if data is None else SpawnPolicy(**data)


def load_modes_config(path: str | Path | None = None, *, data: dict | None = None):
    """Load ``modes_policy.yaml`` → ``ModesConfig`` (per-agent execution modes).

    Mirrors ``load_permissions_policy()``: opt-in, not backward-compatible-on —
    a missing file yields ``ModesConfig(enabled=False)`` (no modes, no Shift+Tab,
    no badge), and a malformed file fails safe the same way (+ a ``ziro.config`` warning),
    never applying a broken overlay.
    """
    from ziro.modes.models import ModesConfig
    from ziro.schemas.lenient import logger as config_log

    source = "settings.yaml[modes]"
    if data is None:
        if path is None or not (p := Path(path)).is_file():
            return ModesConfig(enabled=False)
        source = p.name
        try:
            data = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
        except Exception as e:  # noqa: BLE001 — a broken overlay must fail safe
            config_log.warning("ignoring malformed %s: %s", source, e)
            return ModesConfig(enabled=False)
    try:
        return ModesConfig(**data)
    except Exception as e:  # noqa: BLE001 — a broken overlay must fail safe, not apply
        config_log.warning("ignoring malformed %s: %s", source, e)
        return ModesConfig(enabled=False)


def _background_model(
    setting: str | None, model: str | None, provider: str | None, resolved_provider: str,
) -> str:
    # A live pair may already be a tier result. Only check standalone model settings.
    if not setting and model and provider:
        from ziro.llm.model_tiers import resolve_model_token

        return resolve_model_token(model, provider) or model
    return compatible_model(setting or model, resolved_provider)


def get_reflection_llm(
    cfg,
    model: str | None = None,
    retry_cfg: "RetryConfig | None" = None,
    provider: str | None = None,
    secret_store: "SecretStore | None" = None,
    on_usage: "UsageListener | None" = None,
):
    """Clean, tool-free LLMAdapter for the memory reflection pass — mirrors
    ``get_summary_llm``.

    Must NOT be the agent's tool-bound LLM: a bound model can emit tool calls
    instead of JSON, and the reasoning-configured ``get_llm()`` adds latency the
    pass doesn't need — so reasoning is always off here. Model
    precedence: ``cfg.reflect_model`` → ``model`` (the agent's ``meta.yaml``
    model) → ``OPENROUTER_MODEL``.
    """
    from ziro.llm.registry import build_adapter

    # One resolution: the adapter, its credentials and the model all come from this pair.
    resolved_provider = provider or get_default_provider(secret_store)
    return build_adapter(
        resolved_provider,
        model=_background_model(cfg.reflect_model, model, provider, resolved_provider),
        max_tokens=cfg.reflect_max_tokens,
        reasoning_effort="off",  # some providers think unless told not to, and use up the cap
        temperature=0.0,
        retry_cfg=retry_cfg,
        secret_store=secret_store,
        on_usage=on_usage,
    )


def load_retry_config(path: str | Path | None = None, *, data: dict | None = None):
    """Load a ``retry:`` block from a meta-style file → ``RetryConfig``.

    Precedence per field: explicit ``meta.yaml`` ``retry.*`` > ``OPENROUTER_*`` env
    > library default. A missing file/section yields env-or-default values. Mirrors
    ``load_compaction_config()`` so retry follows the established per-agent loader
    pattern (resolved against the agent's ``meta.yaml`` by ``AgentProfile``).

    ``data`` is the merged ``meta`` section from a ``settings.yaml`` — its
    ``retry:`` sub-block is used, mirroring the file's ``retry:`` key.
    """
    from ziro.core.retry import RetryConfig

    if data is not None:
        data = dict((data.get("retry") or {}))
    else:
        path = Path(path) if path is not None else None
        data = {}
        if path is not None and path.exists():
            with path.open() as f:
                doc = yaml.safe_load(f) or {}
            data = doc.get("retry", {}) or {}

    # Env fallback fills any field the YAML omits (operator-global override).
    # ZIRO_* (generic) wins; OPENROUTER_* kept as a back-compat fallback.
    data.setdefault(
        "max_attempts",
        int(os.getenv("ZIRO_MAX_RETRIES", os.getenv("OPENROUTER_MAX_RETRIES", "3"))),
    )
    data.setdefault(
        "base_delay",
        float(os.getenv("ZIRO_RETRY_BASE_DELAY", os.getenv("OPENROUTER_RETRY_BASE_DELAY", "1.0"))),
    )
    return RetryConfig(**data)


def get_summary_llm(
    cfg,
    model: str | None = None,
    retry_cfg: "RetryConfig | None" = None,
    provider: str | None = None,
    secret_store: "SecretStore | None" = None,
    on_usage: "UsageListener | None" = None,
):
    """Build a clean, tool-free LLMAdapter for running-summary generation.

    Must NOT be the agent's ``llm.bind_tools(...)`` instance — a bound LLM can
    emit tool calls instead of prose, and the reasoning-configured ``get_llm()``
    adds latency the summary doesn't need. So: no tools bound, reasoning off,
    ``max_tokens=cfg.summary_max_tokens``. Model precedence:
    ``cfg.summary_model`` → ``model`` (the agent's ``meta.yaml`` model) →
    ``OPENROUTER_MODEL``.
    """
    from ziro.llm.registry import build_adapter

    # One resolution: the adapter, its credentials and the model all come from this pair.
    resolved_provider = provider or get_default_provider(secret_store)
    return build_adapter(
        resolved_provider,
        model=_background_model(cfg.summary_model, model, provider, resolved_provider),
        max_tokens=cfg.summary_max_tokens,
        reasoning_effort="off",  # some providers think unless told not to, and use up the cap
        temperature=0.0,
        retry_cfg=retry_cfg,
        secret_store=secret_store,
        on_usage=on_usage,
    )


def get_llm(
    model: str | None = None,
    max_tokens: int | None = None,
    reasoning_effort: str | None = None,
    retry_cfg: "RetryConfig | None" = None,
    provider: str | None = None,
    secret_store: "SecretStore | None" = None,
    on_usage: "UsageListener | None" = None,
):
    """Build the chat LLMAdapter.

    Args:
        model: OpenRouter model id to use. When None, falls back to the
            ``OPENROUTER_MODEL`` env var. Per-agent overrides come from each
            agent's ``meta.yaml`` ``model`` field (see ``AgentProfile.model``).
        max_tokens: hard cap on the reply, bounding output the same way the
            compaction budget reserves it. Resolved from the model's OpenRouter
            ``max_completion_tokens`` (see ``compaction.window.resolve_output_budget``)
            so a reasoning-heavy model can't silently consume its whole output
            allowance on thinking and return an empty message. ``None`` leaves
            the reply unbounded (provider default).
        reasoning_effort: per-build reasoning effort ("high"/"medium"/"low"/"off").
            When None, falls back to the ``OPENROUTER_REASONING_EFFORT`` env var.
            "off" (or "") disables reasoning for this build even if the env enables
            it. Sent only when the model advertises ``reasoning`` support (F15).
        retry_cfg: transport retry policy. ``None`` → ``RetryConfig()`` defaults
            (retry ON) — every adapter call is retried unless explicitly disabled.
        provider: LLM provider id (``ziro.llm.registry``). ``None`` →
            ``"openrouter"``.
        secret_store: where the provider key comes from (the agent's store, passed
            by the host). ``None`` → the process default store.

    Request params (``max_tokens``, ``reasoning``) are gated by the model's
    advertised ``supported_parameters``: we only send a param the model accepts,
    and stay permissive when the catalog is unavailable. That gating, and the
    actual ``ChatOpenAI`` construction + retry wrap, now live in
    ``OpenrouterAdapter.build()`` — this function only resolves env-fallback
    precedence (model, reasoning effort) before delegating.
    """
    from ziro.llm.catalog import catalog_entry
    from ziro.llm.registry import build_adapter

    row = catalog_entry(provider or "")
    # With no model picked, another provider's model name must not go out.
    resolved_model = model or ("" if row and not row.builtin else OPENROUTER_MODEL)
    effort = (
        reasoning_effort if reasoning_effort is not None
        else get_reasoning_effort_default()
    )
    return build_adapter(
        provider,
        model=resolved_model,
        max_tokens=max_tokens,
        reasoning_effort=effort,
        retry_cfg=retry_cfg,
        secret_store=secret_store,
        on_usage=on_usage,
    )


def get_agent_llm(
    profile, reasoning_effort: str | None = None, secret_store: "SecretStore | None" = None,
    on_usage: "UsageListener | None" = None,
):
    """Build the chat LLMAdapter for an ``AgentProfile`` with a model-aware output
    cap, the agent's retry policy, and the agent's LLM provider.

    Resolves the reply budget from the agent's compaction policy + the model's
    OpenRouter ``max_completion_tokens`` (the same number compaction reserves out
    of the input budget) and binds it as ``max_tokens`` — keeping reserved and
    usable output in lock-step so a turn always has room to answer.

    ``reasoning_effort`` (F15): a live override of the effort. Precedence is
    explicit override > the agent's ``meta.yaml`` default > env (handled in
    ``get_llm``). ``None`` reproduces the agent's pinned default (or env).
    """
    from ziro.compaction.window import resolve_output_budget

    provider = profile.provider or get_default_provider(secret_store)
    model = compatible_model(profile.model, provider, profile.provider)
    cfg = profile.load_compaction_config()
    max_out = resolve_output_budget(model, cfg, provider)
    effort = (
        reasoning_effort if reasoning_effort is not None
        else getattr(profile, "reasoning_effort", None)
    )
    return get_llm(
        model,
        max_tokens=max_out,
        reasoning_effort=effort,
        retry_cfg=profile.load_retry_config(),
        provider=provider,
        secret_store=secret_store,
        on_usage=on_usage,
    )


def get_embeddings():
    """The shared sentence-transformers embedding model (process-wide singleton).

    F24: delegates to :class:`ziro.core.embeddings.EmbeddingsProvider`. Returns the
    loaded model, **blocking until** the background warm (started at launch) settles,
    or loading inline if nothing warmed it. The blocking-until-ready contract means a
    warmup-time caller *waits* for the real model — it is never handed a degraded
    substitute. Returns ``None`` only on permanent load failure, so callers can take
    their documented offline fallback (keyword search / substring dedup).
    """
    from ziro.core.embeddings import get_provider

    return get_provider().get()


def _resolve_langfuse_creds() -> tuple[str, str, str]:
    """The CURRENT langfuse creds — re-read from os.environ so an in-session key
    change (/settings, F28) takes effect on the next handler build. Falls back to
    the import-time constants (mirrors ``get_api_key()``)."""
    return (
        os.getenv("LANGFUSE_PUBLIC_KEY", LANGFUSE_PUBLIC_KEY),
        os.getenv("LANGFUSE_SECRET_KEY", LANGFUSE_SECRET_KEY),
        os.getenv("LANGFUSE_HOST", LANGFUSE_HOST),
    )


def get_langfuse_handler():
    public_key, secret_key, host = _resolve_langfuse_creds()
    if not (public_key and secret_key):
        return None
    import langfuse
    from langfuse.langchain import CallbackHandler

    langfuse.Langfuse(
        public_key=public_key,
        secret_key=secret_key,
        host=host,
        mask=_langfuse_mask,  # F57: no secret value leaves for the trace backend
    )
    return CallbackHandler(public_key=public_key)


def _langfuse_mask(*, data: object, **_: object) -> object:
    from ziro.redact import redact

    if isinstance(data, str):
        return redact(data)
    if isinstance(data, dict):
        return {k: _langfuse_mask(data=v) for k, v in data.items()}
    if isinstance(data, list | tuple):
        return [_langfuse_mask(data=v) for v in data]
    return data


def reset_langfuse_handler():
    """Flush the langfuse client and return a FRESH callback handler (or None if
    langfuse is unconfigured — checked against the CURRENT env, same as
    ``get_langfuse_handler``, so this also turns tracing on/off if the keys
    were added/removed mid-session).

    A turn cancelled mid-flight (the /stop command) never runs langchain's error
    callbacks — CancelledError is a BaseException, so ``on_llm_error`` /
    ``on_chain_error`` are skipped — which leaves the langfuse handler's spans
    unended and permanently leaks its run-state maps and an un-detached OTEL context
    token. That corruption rides the shared handler into every later turn, so after a
    stop we flush any completed spans and hand subsequent turns a clean handler."""
    public_key, secret_key, _host = _resolve_langfuse_creds()
    if not (public_key and secret_key):
        return None
    try:
        import langfuse

        langfuse.get_client().flush()
    except Exception:  # noqa: BLE001 — flush is best-effort; never block a stop
        pass
    return get_langfuse_handler()
