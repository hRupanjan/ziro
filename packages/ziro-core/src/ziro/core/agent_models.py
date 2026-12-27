"""Models for an agent's identity and tool config: the ``meta``, ``persona`` and
``tools`` sections of ``agents/<id>/settings.yaml`` (legacy ``meta.yaml`` /
``agent_config.yaml`` / ``tool_policy.yaml``) and the ``agents/registry.yaml``
manifest.

These replaced plain-dict reads, so the coercions below reproduce what the dict
code did (``bool(x)``, ``x or None``, a null read as unset). Loaders validate
through ``validate_lenient``: an invalid value falls back to its default with a
``ziro.config`` warning instead of failing the load.

Design: docs/superpowers/specs/2026-10-01-config-json-schemas-design.md (section 3)
"""
from __future__ import annotations

from typing import Annotated

from pydantic import BaseModel, BeforeValidator, Field

from ziro.core.retry import RetryConfig
from ziro.schemas.lenient import validate_lenient


def _scalar_to_str(value: object) -> object:
    # YAML reads ``name: 2024`` as an int; the dict loaders used it as text.
    return str(value) if isinstance(value, (int, float)) else value


def _text(value: object) -> object:
    # Falsy reads as unset, as every consumer treated it: an unquoted ``no`` or
    # ``off`` is YAML false and must not become the text "False".
    return _scalar_to_str(value) if value else ""


def _optional(value: object) -> object:
    # The dict loaders read these as ``value or None``.
    return _scalar_to_str(value) if value else None


_Text = Annotated[str, BeforeValidator(_text)]
_OptionalText = Annotated[str | None, BeforeValidator(_optional)]
# ``bool(x)``, not pydantic's parse: the string "false" has always been truthy.
_Truthy = Annotated[bool, BeforeValidator(bool)]


def _str_list(value: object) -> object:
    # Restrictive lists must never be dropped: an empty denylist denies nothing
    # and an empty allowlist exposes every tool. So every shape becomes strings:
    # one string is one entry (it used to be iterated per character), a mapping
    # gives its keys (the old ``set(value)``), and a stray item becomes text that
    # matches no real name, so a bad entry still fails closed.
    if value is None:
        return []
    if isinstance(value, str):
        return [value]
    if isinstance(value, (list, tuple, set, dict)):
        return [v if isinstance(v, str) else str(v) for v in value]
    return [str(value)]


# The schema advertises the accepted input shapes, not only the stored list.
_StrList = Annotated[
    list[str], BeforeValidator(_str_list, json_schema_input_type=list[str] | str | None)
]


class MetaConfig(BaseModel):
    """An agent's ``meta`` section: identity, on/off switch and LLM selection."""

    name: _OptionalText = Field(
        default=None, description="Display name. Defaults to the agent's folder name."
    )
    description: _Text = Field(default="", description="One line shown in the agent picker.")
    enabled: _Truthy = Field(
        default=True, description="A disabled agent is hidden from the picker and cannot be selected."
    )
    model: _OptionalText = Field(
        default=None,
        description="Model id, or a tier token such as ${PLANNING_MODEL}. "
        "Unset uses the provider's default model from the environment.",
    )
    provider: _OptionalText = Field(
        default=None, description="LLM provider id. Unset uses ZIRO_LLM_PROVIDER, else the first provider with an API key."
    )
    reasoning_effort: _OptionalText = Field(
        default=None,
        description='high, medium, low, xhigh, max or "off". Quote "off": bare off is YAML false and '
        "reads as unset. Unset uses the environment default.",
    )
    retry: RetryConfig | None = Field(
        default=None, description="Retry policy for this agent's provider calls."
    )


class PersonaConfig(BaseModel):
    """An agent's ``persona`` section: the prompt text that gives it a voice."""

    intro: _Text = Field(default="", description="Opening identity line of the system prompt.")
    system_prompt: _Text = Field(
        default="", description="Instructions appended to the system prompt under 'Additional Instructions'."
    )
    soul_prompt: _Text = Field(default="", description="Short description of the agent's character.")
    fallback_messages: list[str] | str | None = Field(
        default=None,
        description="Reply used when the model returns nothing. One is picked at random from a list.",
    )


class ToolPolicy(BaseModel):
    """An agent's ``tools`` section: what is bound every turn and how discovery behaves."""

    core_tools: list[str] = Field(
        default_factory=list,
        description="Tools bound every turn: qualified names (rag:search_rag) or a whole "
        "namespace (rag or rag:*).",
    )
    search_k: int = Field(default=5, description="Results returned by search_tools.")
    max_active: int = Field(
        default=20, description="Most tools loaded at once; the oldest is unloaded first."
    )
    denylist: _StrList = Field(
        default_factory=list, description="Qualified tool names that discovery never offers."
    )
    soft_tool_round_budget: int | None = Field(
        default=None, description="Tool rounds in one turn before the agent is nudged to wrap up."
    )
    hard_tool_round_budget: int | None = Field(
        default=None, description="Tool rounds in one turn after which tools are withheld."
    )
    recursion_limit: int | None = Field(
        default=None,
        ge=1,
        description="Graph steps one turn may take, about two per tool round. Unset means 80. "
        "The ZIRO_RECURSION_LIMIT environment variable overrides it.",
    )


class RegistrySpec(BaseModel):
    """The ``agents/registry.yaml`` manifest."""

    default: str = Field(
        default="default",
        description="Agent id used when none is named. If that agent is disabled, "
        "the first enabled agent is used.",
    )


def parse_meta(data: object, *, source: str) -> MetaConfig:
    """Lenient ``MetaConfig`` from a raw meta mapping. ``retry`` is left out: it is
    loaded by ``load_retry_config``, which raises on a bad value, so a warning
    here must not claim it was ignored."""
    if isinstance(data, dict):
        data = {k: v for k, v in data.items() if k != "retry"}
    return validate_lenient(MetaConfig, data, source=source)
