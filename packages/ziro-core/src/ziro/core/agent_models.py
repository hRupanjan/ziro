"""Models for an agent's identity config: the ``meta`` and ``persona`` sections
of ``agents/<id>/settings.yaml`` (legacy ``meta.yaml`` / ``agent_config.yaml``)
and the ``agents/registry.yaml`` manifest.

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
        default=None, description="LLM provider id. Unset uses ZIRO_LLM_PROVIDER, else openrouter."
    )
    reasoning_effort: _OptionalText = Field(
        default=None,
        description='high, medium, low or "off". Quote "off": bare off is YAML false and '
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
