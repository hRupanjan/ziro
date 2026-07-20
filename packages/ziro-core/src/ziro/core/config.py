import os
import warnings
from pathlib import Path
from typing import TYPE_CHECKING

import yaml
from pydantic import SecretStr

if TYPE_CHECKING:
    from ziro.core.retry import RetryConfig
    from ziro.spec import PluginConfig


def _load_env() -> None:
    """Load env layers (F19b trust + F28 user layer): real env vars > trusted
    project ``.env`` > ``~/.ziro/.env``; dev checkout loads the repo ``.env``
    first, unchanged. Single source of truth: ziro.state.env_store."""
    from ziro.state.env_store import load_env_layers

    load_env_layers()


_load_env()

OPENROUTER_API_KEY = os.getenv("OPENROUTER_API_KEY", "")


def get_api_key() -> str:
    """The CURRENT key — re-read from os.environ so an in-session key change
    (/settings, F28) takes effect on the next LLM (re)build. Falls back to the
    import-time constant."""
    return os.getenv("OPENROUTER_API_KEY", OPENROUTER_API_KEY)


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
VALID_REASONING_EFFORTS = ("high", "medium", "low", "off", "")
DATABASE_URL = os.getenv("DATABASE_URL", "")
USE_PRODUCTION = bool(DATABASE_URL)


def get_default_provider() -> str:
    """The global default provider for agents that don't pin their own."""
    from ziro.state.env_store import default_provider

    return default_provider()


def provider_api_key(provider: str) -> str:
    """The current API key for ``provider`` (re-read from env at call time).
    ``provider`` may be a built-in or a dynamic custom label (resolved via
    ``provider_env``)."""
    from ziro.state.env_store import provider_env

    entry = provider_env(provider)
    return os.getenv(entry["key"], "")


def get_default_model(provider: str | None = None) -> str:
    """The CURRENT default model for ``provider`` (default: the global default
    provider) — re-read from os.environ so an in-session change takes effect.
    ``provider`` may be a built-in or a dynamic custom label (resolved via
    ``provider_env``)."""
    from ziro.state.env_store import provider_env

    prov = provider or get_default_provider()
    entry = provider_env(prov)
    fallback = PROVIDER_DEFAULT_MODEL.get(prov, PROVIDER_DEFAULT_MODEL["openrouter"])
    return os.getenv(entry["model"], fallback)


def compatible_model(pinned: str | None, provider: str) -> str:
    """The model to use for ``provider``: the pinned model when it belongs to
    ``provider`` (or an unknown vendor), else the provider's default.
    ``pinned`` is resolved through the model-tier token map FIRST (e.g.
    ``"${EXECUTION_MODEL}"`` -> a concrete id for ``provider``), so a tier
    token in a meta.yaml / AgentSpec.llm model field always resolves against
    the ACTIVE provider's own tier default before the provider-match check
    below runs. The single "pin-vs-provider-default" decision shared by
    ``get_agent_llm`` and the runner — keeps provider+model from desyncing
    when an agent pins a model for a different provider than the active one.
    """
    from ziro.llm.capabilities import provider_of_model
    from ziro.llm.model_tiers import resolve_model_token

    pinned = resolve_model_token(pinned, provider)
    if pinned and provider_of_model(pinned) in (None, provider):
        return pinned
    return get_default_model(provider)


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
OPENROUTER_APP_URL = os.getenv("OPENROUTER_APP_URL", "https://www.langchain.com/langgraph")
# Header names per OpenRouter spec; sent on every ChatOpenAI call below.
OPENROUTER_HEADERS = {
    "HTTP-Referer": OPENROUTER_APP_URL,
    "X-OpenRouter-Title": OPENROUTER_APP_TITLE,
}

LANGFUSE_PUBLIC_KEY = os.getenv("LANGFUSE_PUBLIC_KEY", "")
LANGFUSE_SECRET_KEY = os.getenv("LANGFUSE_SECRET_KEY", "")
LANGFUSE_HOST = os.getenv("LANGFUSE_HOST", "https://cloud.langfuse.com")


def load_agent_config(path: str | Path | None = None) -> dict:
    path = Path(path) if path is not None else Path("agent_config.yaml")
    if not path.exists():
        return {}
    with path.open() as f:
        return yaml.safe_load(f) or {}


def load_mcp_config(path: str | Path | None = None) -> dict:
    """Load mcp_servers.yaml; returns {'servers': {}} if missing.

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

    path = Path(path) if path is not None else Path("mcp_servers.yaml")
    if not path.exists():
        return {"servers": {}}
    with path.open() as f:
        data = yaml.safe_load(f) or {}
    data.setdefault("servers", {})

    from ziro.core.paths import PROJECT_ROOT, AGENTS_DIR, SKILLS_DIR, DATA_DIR
    tokens = {
        "${PROJECT_ROOT}": str(PROJECT_ROOT),
        "${AGENTS_DIR}": str(AGENTS_DIR),
        "${SKILLS_DIR}": str(SKILLS_DIR),
        "${DATA_DIR}": str(DATA_DIR),
    }

    def _interp(value: str) -> str:
        for token, repl in tokens.items():
            value = value.replace(token, repl)
        # ${VAR} / $VAR from the environment; os.path.expandvars leaves unset vars as-is.
        value = os.path.expandvars(value)
        for unresolved in re.findall(r"\$\{[A-Za-z_][A-Za-z0-9_]*\}", value):
            from loguru import logger

            logger.warning(
                "MCP config: environment variable {} is unset — left unexpanded", unresolved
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

    for server_cfg in data.get("servers", {}).values():
        if not isinstance(server_cfg, dict):
            continue
        for key in ("args", "url", "env", "headers", "command"):
            if key in server_cfg:
                server_cfg[key] = _interp_field(server_cfg[key])

    return data


def load_tool_policy(path: str | Path | None = None) -> dict:
    path = Path(path) if path is not None else Path("tool_policy.yaml")
    if not path.exists():
        return {
            "core_tools": [],
            "search_k": 5,
            "max_active": 20,
            "denylist": [],
            "soft_tool_round_budget": None,
            "hard_tool_round_budget": None,
        }
    with path.open() as f:
        data = yaml.safe_load(f) or {}
    data.setdefault("core_tools", [])
    data.setdefault("search_k", 5)
    data.setdefault("max_active", 20)
    data.setdefault("denylist", [])
    data.setdefault("soft_tool_round_budget", None)
    data.setdefault("hard_tool_round_budget", None)
    return data


def load_compaction_config(path: str | Path | None = None):
    """Load ``compaction_policy.yaml`` → ``CompactionConfig``.

    Mirrors ``load_policies()`` / ``load_tool_policy()``: a missing file yields
    library defaults (feature on, 0.75/0.50 band). The band validator on
    ``CompactionConfig`` rejects a misconfigured hysteresis gap.
    """
    from ziro.compaction.models import CompactionConfig

    path = Path(path) if path is not None else Path("compaction_policy.yaml")
    if not path.exists():
        return CompactionConfig()
    with path.open() as f:
        data = yaml.safe_load(f) or {}
    return CompactionConfig(**data)


def load_attachment_config(path: str | Path | None = None):
    """Load ``attachment_policy.yaml`` → ``AttachmentConfig``.

    Mirrors ``load_tool_policy`` / ``load_compaction_config``: a missing file yields
    library defaults (feature on, 4MB raw-image cap).
    """
    from ziro.io.attachments import AttachmentConfig

    path = Path(path) if path is not None else Path("attachment_policy.yaml")
    if not path.exists():
        return AttachmentConfig()
    with path.open() as f:
        data = yaml.safe_load(f) or {}
    return AttachmentConfig(**data)


def load_handoff_config(path: str | Path | None = None):
    """Load ``handoff_policy.yaml`` → ``HandoffConfig`` (F07 Human Handoff).

    Mirrors ``load_compaction_config()`` / ``load_attachment_config()``: a missing
    file yields library defaults (feature on). Resolved per-agent (with project-root
    fallback) by ``AgentProfile.load_handoff_config``.
    """
    from ziro.handoff.models import HandoffConfig

    path = Path(path) if path is not None else Path("handoff_policy.yaml")
    if not path.exists():
        return HandoffConfig()
    with path.open() as f:
        data = yaml.safe_load(f) or {}
    return HandoffConfig(**data)


def load_webfetch_config(path: str | Path | None = None, overrides: dict | None = None):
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

    path = Path(path) if path is not None else Path("webfetch_policy.yaml")
    data: dict = {}
    if path.exists():
        with path.open() as f:
            data = yaml.safe_load(f) or {}
    if overrides:
        data = {**data, **overrides}
    return WebFetchConfig(**data)


def load_websearch_config(path: str | Path | None = None, overrides: dict | None = None):
    """Load ``websearch_policy.yaml`` → ``WebSearchConfig`` (native web_search).

    Mirrors ``load_webfetch_config()``: a missing file yields library defaults
    (feature on, DuckDuckGo backend). Resolved per-agent (with project-root
    fallback) by ``AgentProfile.load_websearch_config``. ``overrides`` follows the
    same flavour-merge contract as ``load_webfetch_config``.
    """
    from ziro.websearch.models import WebSearchConfig

    path = Path(path) if path is not None else Path("websearch_policy.yaml")
    data: dict = {}
    if path.exists():
        with path.open() as f:
            data = yaml.safe_load(f) or {}
    if overrides:
        data = {**data, **overrides}
    return WebSearchConfig(**data)


def load_agents_md_config(path: str | Path | None = None, overrides: dict | None = None):
    """Load ``agents_md_policy.yaml`` → ``AgentsMdConfig`` (F31).

    Mirrors ``load_webfetch_config()``: a missing file yields library defaults
    (feature on). Resolved per-agent (with project-root fallback) by
    ``AgentProfile.load_agents_md_config``.
    """
    from ziro.agents_md import AgentsMdConfig

    path = Path(path) if path is not None else Path("agents_md_policy.yaml")
    data: dict = {}
    if path.exists():
        with path.open() as f:
            data = yaml.safe_load(f) or {}
    if overrides:
        data = {**data, **overrides}
    return AgentsMdConfig(**data)


def load_clarify_config(path: str | Path | None = None):
    """Load ``clarify_policy.yaml`` → ``ClarifyConfig`` (ask_user_question tool).

    Mirrors ``load_webfetch_config()``: a missing file yields library defaults
    (feature on). Resolved per-agent (with project-root fallback) by
    ``AgentProfile.load_clarify_config``.
    """
    from ziro.clarify.models import ClarifyConfig

    path = Path(path) if path is not None else Path("clarify_policy.yaml")
    if not path.exists():
        return ClarifyConfig()
    with path.open() as f:
        data = yaml.safe_load(f) or {}
    return ClarifyConfig(**data)


def load_fs_config(path: str | Path | None = None):
    """Load ``fs_policy.yaml`` → ``FsConfig`` (read_file / grep / glob_files).

    Mirrors ``load_webfetch_config()``: a missing file yields library defaults
    (feature on). Resolved per-agent (with project-root fallback) by
    ``AgentProfile.load_fs_config``.
    """
    from ziro.fs.models import FsConfig

    path = Path(path) if path is not None else Path("fs_policy.yaml")
    if not path.exists():
        return FsConfig()
    with path.open() as f:
        data = yaml.safe_load(f) or {}
    return FsConfig(**data)


def load_plugin_config(path: str | Path | None = None, overrides: dict | None = None) -> "PluginConfig":
    """Load ``plugin_config.yaml`` → ``PluginConfig`` (plugin policy).

    A missing file yields ``PluginConfig()`` — every field unset, so the caller's
    surface default applies. Both surfaces default OFF and substitute their own
    ``PluginConfig(enabled=False)`` rather than pass this through: ``AgentProfile``
    when no config layer supplies the file, ``SpecProfile`` when ``plugins=`` is
    unset.

    **Deliberately fails CLOSED, unlike every other loader in this module.** A
    malformed file yields ``PluginConfig(enabled=False)`` plus one loud warning:
    the file existing at all means the author intended to constrain something, and
    deferring to the next layer on a YAML typo would silently hand back the plugins
    they were fencing off. The cost — a typo disables all plugins until fixed — is
    acceptable because it is loud.
    """
    from ziro.spec import PluginConfig

    def _str_list(value: object, field: str) -> tuple[str, ...]:
        """A YAML list of strings is the only valid shape for a ``plugin_config.yaml``
        list field. Reject a bare scalar (e.g. ``allow: cc/ralph-loop``) instead of
        letting ``tuple(...)`` silently iterate a string into single-character
        garbage — that's a typo, not a one-element list. Reject non-string items
        too (e.g. ``allow: [foo, [nested, list]]``): coercing every item through
        ``str()`` would turn a nested list or number into a plausible-looking but
        wrong plugin id/glob — the same silent-misparse failure the list-shape
        check above exists to prevent, one level deeper."""
        if value is None:
            return ()
        if not isinstance(value, list):
            raise TypeError(f"{field!r} must be a list, got {type(value).__name__}")
        for item in value:
            if not isinstance(item, str):
                raise TypeError(
                    f"{field!r} items must all be strings, got {type(item).__name__}"
                )
        return tuple(value)

    path = Path(path) if path is not None else Path("plugin_config.yaml")
    data: dict = {}
    try:
        if path.exists():
            with path.open(encoding="utf-8") as f:
                data = yaml.safe_load(f) or {}
            if not isinstance(data, dict):
                raise TypeError(f"expected a mapping, got {type(data).__name__}")
        if overrides:
            data = {**data, **overrides}
        unknown = set(data) - {"enabled", "allow", "deny", "preapproved_marketplaces"}
        if unknown:
            raise ValueError(f"unknown key(s): {', '.join(sorted(unknown))}")
        enabled = data.get("enabled")
        if enabled is not None and not isinstance(enabled, bool):
            raise TypeError(f"'enabled' must be a boolean, got {type(enabled).__name__}")
        return PluginConfig(
            enabled=enabled,
            allow=_str_list(data.get("allow"), "allow"),
            deny=_str_list(data.get("deny"), "deny"),
            preapproved_marketplaces=_str_list(
                data.get("preapproved_marketplaces"), "preapproved_marketplaces"
            ),
        )
    except Exception as exc:  # noqa: BLE001 — fail closed, loudly (see docstring)
        warnings.warn(
            f"Could not load {path}: {exc}. Disabling all plugins for safety "
            f"— fix the file to re-enable them.",
            UserWarning,
            stacklevel=2,
        )
        return PluginConfig(enabled=False)


def load_shell_config(path: str | Path | None = None, overrides: dict | None = None):
    """Load ``shell_policy.yaml`` → ``ShellConfig`` (F10 Shell Execution).

    Mirrors ``load_webfetch_config()`` / ``load_handoff_config()``: a missing file
    yields ``ShellConfig()`` — ``enabled=False``. **No file ⇒ no shell.** Resolved
    per-agent (with project-root fallback) by ``AgentProfile.load_shell_config``.

    ``overrides`` (flavour-core, Task A3) is merged onto the parsed dict before
    the config is built — see ``load_webfetch_config`` for the exact contract.
    """
    from ziro.tools.shell_models import ShellConfig

    path = Path(path) if path is not None else Path("shell_policy.yaml")
    data: dict = {}
    if path.exists():
        with path.open() as f:
            data = yaml.safe_load(f) or {}
    if overrides:
        data = {**data, **overrides}
    return ShellConfig(**data)


def load_voice_config(path: str | Path | None = None, overrides: dict | None = None):
    """Load ``voice_policy.yaml`` → ``VoiceConfig`` (F11 Voice I/O).

    Mirrors ``load_shell_config()`` / ``load_webfetch_config()``: a missing file
    yields ``VoiceConfig()`` — ``enabled=False``. **No file ⇒ no voice.** Resolved
    per-agent (with project-root fallback) by ``AgentProfile.load_voice_config``.

    ``overrides`` (flavour-core, Task A3) is merged onto the parsed dict before
    the config is built — see ``load_webfetch_config`` for the exact contract.
    """
    from ziro.voice.models import VoiceConfig

    path = Path(path) if path is not None else Path("voice_policy.yaml")
    data: dict = {}
    if path.exists():
        with path.open() as f:
            data = yaml.safe_load(f) or {}
    if overrides:
        data = {**data, **overrides}
    return VoiceConfig(**data)


def load_queue_config(path: str | Path | None = None):
    """Load ``queue_policy.yaml`` → ``QueueConfig`` (F13 Chat Queue).

    Mirrors ``load_shell_config()``: a missing file yields ``QueueConfig()`` — the
    worker queue disabled, the inflight buffer default-sized. **No file ⇒ worker
    off** (the inflight buffer still reads ``inflight_max_depth`` in interactive
    mode). Resolved per-agent (with project-root fallback) by
    ``AgentProfile.load_queue_config``.
    """
    from ziro.queue.models import QueueConfig

    path = Path(path) if path is not None else Path("queue_policy.yaml")
    if not path.exists():
        return QueueConfig()
    with path.open() as f:
        data = yaml.safe_load(f) or {}
    return QueueConfig(**data)


def load_hooks_config(path: str | Path | None = None):
    """Load ``hooks.yaml`` → ``HooksConfig``.

    Mirrors ``load_compaction_config()`` / ``load_tool_policy()``: a missing file
    yields library defaults (feature on, empty hook list → no-op runner).
    """
    from ziro.hooks.models import HooksConfig

    path = Path(path) if path is not None else Path("hooks.yaml")
    if not path.exists():
        return HooksConfig()
    with path.open() as f:
        data = yaml.safe_load(f) or {}
    return HooksConfig(**data)


def load_permissions_policy(path: str | Path | None = None):
    """Load ``permissions.yaml`` → ``PermissionPolicy``.

    Mirrors ``load_compaction_config()`` / ``load_hooks_config()``: a missing file
    yields safe defaults (enabled, default ``allow``, ``shell:*`` default-deny) —
    behavior identical to today until an operator writes rules.
    """
    from ziro.permissions.models import PermissionPolicy

    path = Path(path) if path is not None else Path("permissions.yaml")
    if not path.exists():
        return PermissionPolicy()
    with path.open() as f:
        data = yaml.safe_load(f) or {}
    return PermissionPolicy(**data)


def load_memory_config(path: str | Path | None = None):
    """Load ``memory_policy.yaml`` → ``MemoryConfig``.

    Mirrors ``load_compaction_config()``: a missing file yields library defaults
    (feature on). The validators on ``MemoryConfig`` reject out-of-range tuning.
    """
    from ziro.memory.models import MemoryConfig

    path = Path(path) if path is not None else Path("memory_policy.yaml")
    if not path.exists():
        return MemoryConfig()
    with path.open() as f:
        return MemoryConfig(**(yaml.safe_load(f) or {}))


def load_subagent_policy(path: str | Path | None = None):
    """Load ``subagent_policy.yaml`` → ``SpawnPolicy`` (F09 Subagents).

    Mirrors ``load_compaction_config()`` / ``load_permissions_policy()``: a missing
    file yields library defaults (feature on, ``max_depth=1``, parallel off). Resolved
    per-agent (with project-root fallback) by ``AgentProfile.load_subagent_policy``.
    """
    from ziro.subagents.models import SpawnPolicy

    path = Path(path) if path is not None else Path("subagent_policy.yaml")
    if not path.exists():
        return SpawnPolicy()
    with path.open() as f:
        data = yaml.safe_load(f) or {}
    return SpawnPolicy(**data)


def load_modes_config(path: str | Path | None = None):
    """Load ``modes_policy.yaml`` → ``ModesConfig`` (per-agent execution modes).

    Mirrors ``load_permissions_policy()``: opt-in, not backward-compatible-on —
    a missing file yields ``ModesConfig(enabled=False)`` (no modes, no Shift+Tab,
    no badge), and a malformed file fails safe the same way (+ a stderr warning),
    never applying a broken overlay.
    """
    from ziro.modes.models import ModesConfig

    path = Path(path) if path is not None else Path("modes_policy.yaml")
    if not path.is_file():
        return ModesConfig(enabled=False)
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        return ModesConfig(**data)
    except Exception as e:  # noqa: BLE001 — a broken overlay must fail safe, not apply
        import sys

        print(f"[ziro] ignoring malformed {path.name}: {e}", file=sys.stderr)
        return ModesConfig(enabled=False)


def get_reflection_llm(
    cfg,
    model: str | None = None,
    retry_cfg: "RetryConfig | None" = None,
    provider: str | None = None,
):
    """Clean, tool-free LLMAdapter for the memory reflection pass — mirrors
    ``get_summary_llm``.

    Must NOT be the agent's tool-bound LLM: a bound model can emit tool calls
    instead of JSON, and the reasoning-configured ``get_llm()`` adds latency the
    pass doesn't need — so ``reasoning_effort`` is never passed here. Model
    precedence: ``cfg.reflect_model`` → ``model`` (the agent's ``meta.yaml``
    model) → ``OPENROUTER_MODEL``.
    """
    from ziro.llm.model_tiers import resolve_model_token
    from ziro.llm.registry import build_adapter

    resolved_provider = provider or get_default_provider()
    return build_adapter(
        provider,
        model=resolve_model_token(cfg.reflect_model or model, resolved_provider) or OPENROUTER_MODEL,
        max_tokens=cfg.reflect_max_tokens,
        temperature=0.0,
        retry_cfg=retry_cfg,
    )


def load_retry_config(path: str | Path | None = None):
    """Load a ``retry:`` block from a meta-style file → ``RetryConfig``.

    Precedence per field: explicit ``meta.yaml`` ``retry.*`` > ``OPENROUTER_*`` env
    > library default. A missing file/section yields env-or-default values. Mirrors
    ``load_compaction_config()`` so retry follows the established per-agent loader
    pattern (resolved against the agent's ``meta.yaml`` by ``AgentProfile``).
    """
    from ziro.core.retry import RetryConfig

    path = Path(path) if path is not None else None
    data: dict = {}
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
):
    """Build a clean, tool-free LLMAdapter for running-summary generation.

    Must NOT be the agent's ``llm.bind_tools(...)`` instance — a bound LLM can
    emit tool calls instead of prose, and the reasoning-configured ``get_llm()``
    adds latency the summary doesn't need. So: no tools bound, reasoning off,
    ``max_tokens=cfg.summary_max_tokens``. Model precedence:
    ``cfg.summary_model`` → ``model`` (the agent's ``meta.yaml`` model) →
    ``OPENROUTER_MODEL``.
    """
    from ziro.llm.model_tiers import resolve_model_token
    from ziro.llm.registry import build_adapter

    resolved_provider = provider or get_default_provider()
    return build_adapter(
        provider,
        model=resolve_model_token(cfg.summary_model or model, resolved_provider) or OPENROUTER_MODEL,
        max_tokens=cfg.summary_max_tokens,
        temperature=0.0,
        retry_cfg=retry_cfg,
    )


def get_llm(
    model: str | None = None,
    max_tokens: int | None = None,
    reasoning_effort: str | None = None,
    retry_cfg: "RetryConfig | None" = None,
    provider: str | None = None,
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

    Request params (``max_tokens``, ``reasoning``) are gated by the model's
    advertised ``supported_parameters``: we only send a param the model accepts,
    and stay permissive when the catalog is unavailable. That gating, and the
    actual ``ChatOpenAI`` construction + retry wrap, now live in
    ``OpenrouterAdapter.build()`` — this function only resolves env-fallback
    precedence (model, reasoning effort) before delegating.
    """
    from ziro.llm.registry import build_adapter

    resolved_model = model or OPENROUTER_MODEL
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
    )


def get_agent_llm(profile, reasoning_effort: str | None = None):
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

    provider = profile.provider or get_default_provider()
    model = compatible_model(profile.model, provider)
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
    )
    return CallbackHandler(public_key=public_key)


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
