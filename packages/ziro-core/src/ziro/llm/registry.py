"""Central LLM provider registry: provider name → ``ProviderSpec``.

The one place that knows every provider. Adding a provider is: write its folder
under ``ziro/llm/providers/<name>/`` and add one line to ``_PROVIDERS``.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from loguru import logger

from ziro.llm.models import GenParams, ProviderSpec
from ziro.llm.providers import anthropic, openai, openrouter

if TYPE_CHECKING:
    # Annotation-only here — importing the ABC pulls langchain_core (→ transformers
    # → torch). Keeping it out of the runtime import path is what makes reading the
    # registry / capability facade torch-free; only build_adapter loads an adapter.
    from ziro.core.retry import RetryConfig
    from ziro.llm.adapter import LLMAdapter
    from ziro.secrets import SecretStore
    from ziro.usage import UsageListener

DEFAULT_PROVIDER = "openrouter"
EFFORT_ORDER: tuple[str, ...] = ("low", "medium", "high", "xhigh", "max")
_CLAMP_LOGGED: set[tuple[str, str, str]] = set()


@dataclass(frozen=True)
class AdapterBuild:
    provider: str | None
    model: str
    max_tokens: int | None
    reasoning_effort: str | None
    temperature: float | None
    retry_cfg: RetryConfig | None
    secret_store: "SecretStore | None" = None  # a rebuild (more tokens, lower effort) keeps the agent's store
    on_usage: UsageListener | None = None

_PROVIDERS: dict[str, ProviderSpec] = {
    "openrouter": openrouter.PROVIDER,
    "anthropic": anthropic.PROVIDER,
    "openai": openai.PROVIDER,
}

# Fold in user-defined custom providers (~/.ziro/custom_providers.json). No
# import cycle here (ziro.llm.custom only imports models.py + env_store, never
# registry.py) — the import is placed below _PROVIDERS purely so the mutation
# happens after the dict exists, letting register_custom_providers skip a
# label that collides with a built-in instead of shadowing one.
from ziro.llm.custom import register_custom_providers  # noqa: E402

register_custom_providers(_PROVIDERS)

_credentials_generation = 0


def note_credentials_changed() -> None:
    """A key or an address changed: a compiled child graph holds the old adapter."""
    global _credentials_generation
    _credentials_generation += 1


def credentials_generation() -> int:
    return _credentials_generation


def get_provider(provider: str | None) -> ProviderSpec:
    """Resolve a provider descriptor. ``None`` → ``DEFAULT_PROVIDER``. Unknown
    provider fails fast — no silent fallback to a different provider."""
    resolved = provider or DEFAULT_PROVIDER
    spec = _PROVIDERS.get(resolved)
    if spec is None:
        raise ValueError(
            f"Unknown LLM provider '{resolved}'. Available: {sorted(_PROVIDERS)}"
        )
    return spec


def available_providers() -> list[str]:
    """Sorted names of registered, non-stub providers (for the provider picker).
    Torch-free — reads _PROVIDERS, never builds an adapter."""
    return sorted(name for name, spec in list(_PROVIDERS.items()) if not spec.stub)


def clamp_effort(
    effort: str | None,
    supported: frozenset[str],
    *,
    provider: str,
    model: str,
) -> str | None:
    """Lower a requested effort to the highest supported, non-rejected level."""
    if effort is None or effort in ("", "off") or effort not in EFFORT_ORDER:
        return effort
    from ziro.llm.capabilities import effort_rejected

    requested_index = EFFORT_ORDER.index(effort)
    selected = next(
        (
            level
            for level in reversed(EFFORT_ORDER[: requested_index + 1])
            if level in supported and not effort_rejected(model, provider, level)
        ),
        "",
    )
    if selected != effort:
        key = (provider, model, effort)
        if key not in _CLAMP_LOGGED:
            _CLAMP_LOGGED.add(key)
            logger.info(
                "reasoning effort {} not supported {} on {}; using {}",
                effort,
                supported,
                model,
                selected,
            )
    return selected


def build_adapter(
    provider: str | None,
    *,
    model: str,
    max_tokens: int | None = None,
    reasoning_effort: str | None = None,
    temperature: float | None = None,
    retry_cfg: RetryConfig | None = None,
    secret_store: "SecretStore | None" = None,
    on_usage: UsageListener | None = None,
) -> LLMAdapter:
    """Build the adapter for ``provider`` — resolve its connection from the
    provider's own resolver, then hand the adapter a clean ``Connection`` +
    ``GenParams``. The key comes from ``secret_store`` (None: the process default)."""
    spec = get_provider(provider)
    conn = spec.connection.resolve(secret_store)
    adapter_cls = spec.adapter_loader()
    gate = spec.gate
    resolved_effort = clamp_effort(
        reasoning_effort,
        adapter_cls.supported_efforts(model) if gate is None else gate.efforts(model) | {"off"},
        provider=spec.name,
        model=model,
    )
    params = GenParams(
        max_tokens=max_tokens,
        reasoning_effort=resolved_effort,
        temperature=temperature,
    )
    if gate is None:  # an adapter from elsewhere may not know the argument
        adapter = adapter_cls.build(model=model, connection=conn, params=params, retry_cfg=retry_cfg)
    else:
        adapter = adapter_cls.build(model=model, connection=conn, params=params, retry_cfg=retry_cfg, gate=gate)
    if client_attr := getattr(adapter, "client_attr", ""):
        from ziro.llm.usage_handler import UsageHandler, attach_usage

        attach_usage(getattr(adapter, client_attr), UsageHandler(
            spec.name, model, on_usage, takes_cost=spec.name == "openrouter",
        ))
    try:
        setattr(adapter, "_ziro_build", AdapterBuild(
            provider=spec.name,
            model=model,
            max_tokens=max_tokens,
            reasoning_effort=resolved_effort,
            temperature=temperature,
            retry_cfg=retry_cfg,
            secret_store=secret_store,
            on_usage=on_usage,
        ))
    except AttributeError:
        pass
    return adapter


def raise_max_tokens_adapter(adapter: LLMAdapter) -> LLMAdapter | None:
    """The same adapter with ``max_tokens`` doubled, up to the model's own cap.

    For a reply cut off at the limit (``finish_reason`` "length") with nothing in it:
    a reasoning model spent the whole budget thinking, so resending it unchanged
    fails the same way. None when there is no build record, no budget was set, or
    the budget is already at the model's cap."""
    build = getattr(adapter, "_ziro_build", None)
    if not isinstance(build, AdapterBuild) or not build.max_tokens:
        return None
    from ziro.llm.capabilities import get_max_completion_tokens

    cap = get_max_completion_tokens(build.model, build.provider)
    doubled = build.max_tokens * 2 if cap is None else min(build.max_tokens * 2, cap)
    if doubled <= build.max_tokens:
        return None
    return build_adapter(
        build.provider,
        model=build.model,
        max_tokens=doubled,
        reasoning_effort=build.reasoning_effort,
        temperature=build.temperature,
        retry_cfg=build.retry_cfg,
        secret_store=build.secret_store,
        on_usage=build.on_usage,
    )


def lower_effort_adapter(adapter: LLMAdapter, thread: str | None = None) -> LLMAdapter | None:
    """Record the current effort rejection and rebuild one level lower."""
    build = getattr(adapter, "_ziro_build", None)
    if not isinstance(build, AdapterBuild) or build.reasoning_effort not in EFFORT_ORDER:
        return None
    from ziro.llm.capabilities import mark_rejected

    # Effort support is learned per model, so the rebuilt adapter's clamp sees
    # this rejection on later threads too. Keep the optional thread fact for
    # callers that inspect the per-thread rejection ledger.
    mark_rejected(
        build.model,
        build.provider,
        {f"effort:{build.reasoning_effort}"},
    )
    if thread is not None:
        mark_rejected(
            build.model,
            build.provider,
            {f"effort:{build.reasoning_effort}"},
            thread,
        )
    index = EFFORT_ORDER.index(build.reasoning_effort)
    if index == 0:
        return build_adapter(
            build.provider,
            model=build.model,
            max_tokens=build.max_tokens,
            reasoning_effort="off",
            temperature=build.temperature,
            retry_cfg=build.retry_cfg,
            secret_store=build.secret_store,
            on_usage=build.on_usage,
        )
    return build_adapter(
        build.provider,
        model=build.model,
        max_tokens=build.max_tokens,
        reasoning_effort=EFFORT_ORDER[index - 1],
        temperature=build.temperature,
        retry_cfg=build.retry_cfg,
        secret_store=build.secret_store,
        on_usage=build.on_usage,
    )
