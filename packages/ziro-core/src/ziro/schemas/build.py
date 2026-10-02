"""Build every published config schema except the TUI theme (that model lives in
``app/`` and is added by ``ziro schema``)."""
from __future__ import annotations

from ziro.core.agent_models import RegistrySpec
from ziro.core.settings_io import SECTION_MAP
from ziro.schemas.finalize import (
    DRAFT,
    JsonSchema,
    accept_missing_discriminator,
    finalize_schema,
    schema_url,
)
from ziro.schemas.settings import AgentSettings, LayerSettings

def _section_wrapper(section: str, filename: str) -> JsonSchema:
    # A legacy split file holds one section's body. Point at that property of the
    # agent schema (a cross-file $ref every validator resolves). The property is
    # nullable, which is right: an empty file loads as null.
    return {
        "$schema": DRAFT,
        "$id": schema_url(f"sections/{section}"),
        "title": f"Ziro {filename}",
        "description": f"Legacy split file for the '{section}' section of settings.yaml.",
        "$ref": f"{schema_url('agent-settings')}#/properties/{section}",
    }


def _open(name: str, title: str, description: str) -> JsonSchema:
    # Published before its model exists, so the URL is stable; later PRs tighten
    # it additively.
    return finalize_schema({"type": "object"}, name=name, title=title, description=description)


def build_schemas() -> dict[str, JsonSchema]:
    """Every core schema, keyed by its path under the version directory without
    ``.schema.json`` (``agent-settings``, ``sections/shell``, ...)."""
    # Guardrail backends are discriminated on ``type``, which a file may omit:
    # the loader defaults it to openai, and a partial overlay inherits it.
    # Per-agent MCP servers are discriminated on ``transport``, which an agent
    # overlay may omit (it deep-merges onto a lower layer's entry). The layer-root
    # catalog replaces entries per id, so there a missing transport means stdio.
    agent_raw = accept_missing_discriminator(
        accept_missing_discriminator(AgentSettings.model_json_schema(mode="validation"), prop="type"),
        prop="transport",
    )
    out: dict[str, JsonSchema] = {
        "agent-settings": finalize_schema(
            agent_raw,
            name="agent-settings",
            title="Ziro agent settings",
            description="One agent's config: <layer>/agents/<id>/settings.yaml.",
        ),
        "layer-settings": finalize_schema(
            LayerSettings.model_json_schema(mode="validation"),
            name="layer-settings",
            title="Ziro layer settings",
            description="Host-level config shared by every agent in a layer: <layer>/settings.yaml.",
        ),
        "flavour": _open("flavour", "Ziro flavour", "A flavour manifest: flavours/<name>/flavour.yaml."),
        "registry": finalize_schema(
            RegistrySpec.model_json_schema(mode="validation"),
            name="registry",
            title="Ziro agent registry",
            description="The agent manifest: agents/registry.yaml.",
        ),
    }
    for filename, section in sorted(SECTION_MAP.items(), key=lambda kv: kv[1]):
        out[f"sections/{section}"] = _section_wrapper(section, filename)
    return out
