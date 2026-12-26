"""Subagent routes (F43 phase 3): where a parent may run a child.

A route is ``instance:tier``: a provider label credentialed in the current home
and one of ``MODEL_TIERS``. Its model always comes from
``resolve_tier_model(tier, instance)``, so provider and model resolve as one
pair. The parent LLM supplies the raw string, so every value is checked against
the enumerated allowlist before it reaches an env var name or a model lookup.
Routing changes the model only, never the child's tools or permissions.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal

from ziro.llm.capabilities import ModelCapabilities, model_capabilities
from ziro.llm.model_tiers import resolve_tier_model
from ziro.state.env_store import MODEL_TIERS, PROVIDER_ENV
from ziro.subagents.models import SpawnPolicy

if TYPE_CHECKING:
    from ziro.secrets import SecretStore

MENU_CAP = 24

Check = Literal["parse", "credential", "policy", "requires", "tools", "effort"]


@dataclass(frozen=True)
class Route:
    instance: str
    tier: str  # one of MODEL_TIERS, or "default" for a child's no-route default
    model: str
    caps: ModelCapabilities

    @property
    def name(self) -> str:
        return f"{self.instance}:{self.tier}"


@dataclass(frozen=True)
class Refusal:
    check: Check
    detail: str


def credentialed_instances(store: SecretStore | None = None) -> list[str]:
    """Built-ins whose key is set now (``PROVIDER_ENV`` order), then custom
    labels whose key is set now, sorted. Only the current home's env and
    providers file are read. A label containing ``:`` cannot be routed and is
    left out."""
    from ziro.core.config import provider_api_key
    from ziro.llm.custom import load_custom_providers
    from ziro.llm.registry import available_providers

    names = available_providers()
    builtins = [p for p in PROVIDER_ENV if p in names and provider_api_key(p, store)]
    # The registry is filled at import; a label not in this home's file belongs to another home.
    on_file = load_custom_providers()
    custom = sorted(
        p for p in names
        if p not in PROVIDER_ENV and p in on_file and ":" not in p and provider_api_key(p, store)
    )
    return builtins + custom


def _allowed(policy: SpawnPolicy, instance: str, tier: str) -> bool:
    r = policy.routing
    return (
        r.enabled
        and (not r.allowed_providers or instance in r.allowed_providers)
        and (not r.allowed_tiers or tier in r.allowed_tiers)
    )


def _route(instance: str, tier: str) -> Route:
    model = resolve_tier_model(tier, instance)
    return Route(instance, tier, model, model_capabilities(model, instance))


def enumerate_routes(policy: SpawnPolicy, store: SecretStore | None = None) -> list[Route]:
    """Every route policy allows: credentialed instances x ``MODEL_TIERS``,
    minus models known not to support tools."""
    if not policy.routing.enabled:
        return []
    routes = [
        _route(i, t)
        for i in credentialed_instances(store)
        for t in MODEL_TIERS
        if _allowed(policy, i, t)
    ]
    return [r for r in routes if r.caps.tools is not False]


def _meets(caps: ModelCapabilities, requires: Sequence[str]) -> bool:
    # Unknown (None) never satisfies a requirement.
    return all(getattr(caps, req, None) is True for req in requires)


def missing_requires(model: str, provider: str, requires: Sequence[str]) -> list[str]:
    """The ``requires`` values ``model`` on ``provider`` is not known to have."""
    caps = model_capabilities(model, provider)
    return [req for req in requires if getattr(caps, req, None) is not True]


def legal_routes(routes: Sequence[Route], requires: Sequence[str]) -> list[Route]:
    return [r for r in routes if _meets(r.caps, requires)]


def _parse(raw: str, parent_provider: str) -> tuple[str, str] | Refusal:
    parts = raw.strip().split(":")
    if len(parts) == 1:
        parts = [parent_provider, parts[0]]
    if len(parts) != 2 or not all(parts):
        return Refusal("parse", f"route {raw!r} is not instance:tier")
    instance, tier = parts[0], parts[1].lower()
    if tier not in MODEL_TIERS:
        return Refusal("parse", f"tier {parts[1]!r} is not one of {', '.join(MODEL_TIERS)}")
    return instance, tier


def validate_route(
    raw: str | None,
    effort: str | None,
    *,
    requires: Sequence[str],
    policy: SpawnPolicy,
    parent_provider: str,
    default_model: str | None = None,
    store: SecretStore | None = None,
) -> Route | Refusal:
    """Check a parent's ``route``/``effort`` in order: parse, credential,
    policy, requires, tools, effort. ``raw=None`` checks the child's default
    model on the parent's provider (``tier == "default"``) and skips the first
    three: there is no route to parse or allow."""
    from ziro.core.config import VALID_REASONING_EFFORTS

    if raw is None:
        model = default_model or resolve_tier_model("execution", parent_provider)
        route = Route(parent_provider, "default", model, model_capabilities(model, parent_provider))
    else:
        parsed = _parse(raw, parent_provider)
        if isinstance(parsed, Refusal):
            return parsed
        instance, tier = parsed
        # Checked before resolve_tier_model builds an env var name from it.
        if instance not in credentialed_instances(store):
            return Refusal("credential", f"instance {instance!r} has no credential in this home")
        if not _allowed(policy, instance, tier):
            return Refusal("policy", f"route {instance}:{tier} is not allowed by subagent policy")
        route = _route(instance, tier)
    missing = [req for req in requires if getattr(route.caps, req, None) is not True]
    if missing:
        return Refusal("requires", f"{route.model} is not known to have {', '.join(missing)}")
    if route.caps.tools is False:
        return Refusal("tools", f"{route.model} does not support tools")
    if effort is not None:
        if not effort or effort not in VALID_REASONING_EFFORTS:
            choices = ", ".join(e for e in VALID_REASONING_EFFORTS if e)
            return Refusal("effort", f"effort {effort!r} is not one of {choices}")
        if effort != "off" and route.caps.reasoning is False:
            return Refusal("effort", f"{route.model} does not support reasoning; use effort off")
    return route


def _mark(value: bool | None) -> str:
    return "?" if value is None else ("✓" if value else "✗")


def _line(r: Route) -> str:
    n = r.caps.context_length
    ctx = f"{n // 1000}k" if n is not None else "?"
    return (
        f"  {r.name} -> {r.model} · {ctx} · "
        f"reasoning {_mark(r.caps.reasoning)} vision {_mark(r.caps.vision)}"
    )


def render_route_menu(routes: Sequence[Route], cap: int = MENU_CAP) -> str:
    """The menu appended to the spawn tool description, grouped by instance.
    The first ``cap`` routes are listed; each instance with hidden routes gets
    one ``+N more`` line."""
    shown = list(routes[:cap])
    lines = ['Routes (route="instance:tier"):']
    for instance in dict.fromkeys(r.instance for r in routes):
        lines += [_line(r) for r in shown if r.instance == instance]
        hidden = sum(r.instance == instance for r in routes[cap:])
        if hidden:
            lines.append(f"  {instance}: +{hidden} more")
    return "\n".join(lines)


def refusal_text(agent_id: str, refusal: Refusal, legal: Sequence[Route]) -> str:
    names = ", ".join(r.name for r in legal)
    return (
        f"[route refused: {refusal.check}] {refusal.detail}. "
        f"Legal routes for {agent_id}: {names or 'none'}."
    )
