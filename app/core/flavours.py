"""FlavourManifest — a preset capability bundle (agents + capabilities + policies).

A flavour is a folder ``flavours/<name>/`` containing ``flavour.yaml`` (the
manifest) and an optional sibling ``persona.md`` (the flavour-wide voice). The
layer walk that picks WHICH folder lives in ``agent_profiles.py``
(``all_flavours`` / ``get_flavour``), mirroring ``_load_profile_dir`` (builder)
vs ``all_agent_profiles`` (walker). Parsing degrades, never raises, like
``parse_agent_md``.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

import yaml


@dataclass(frozen=True)
class FlavourManifest:
    name: str
    description: str
    default_agent: str
    agents: tuple[str, ...] = ()
    capabilities: tuple[str, ...] = ()
    policies: dict = field(default_factory=dict)  # "<agent>/<file>.yaml" -> {key: value}
    # Flavour-wide overlay applied to every member agent: "<file>.yaml" -> {key: value}.
    # Per-agent `policies` wins over `shared_policies` on a key clash (flavour_runtime).
    shared_policies: dict = field(default_factory=dict)
    persona: str = ""                               # flavour-wide voice (sibling persona.md)
    model: Optional[str] = None                    # optional default OpenRouter model id
    provider: Optional[str] = None                 # C9: post-plan meta.yaml field
    reasoning_effort: Optional[str] = None         # C9: post-plan meta.yaml field
    source_layer: Optional[Path] = None            # the layer dir this file was read from


def load_flavour(path: Path, *, source_layer: Optional[Path] = None) -> FlavourManifest:
    """Parse a single flavour YAML. ``name`` defaults to the parent folder name (the
    flavour's folder, e.g. ``flavours/chat/flavour.yaml`` -> ``chat``) so a manifest
    that omits it (or is malformed) still resolves by its containing folder.

    Also loads a sibling ``persona.md`` (same folder as ``flavour.yaml``), if present,
    into ``persona`` (utf-8, stripped). Missing/unreadable -> ``""``, never raises."""
    data: dict = {}
    try:
        with path.open(encoding="utf-8") as f:
            loaded = yaml.safe_load(f)
        if isinstance(loaded, dict):
            data = loaded
    except (OSError, yaml.YAMLError):
        data = {}
    name = str(data.get("name") or path.parent.name)
    persona = ""
    try:
        persona_path = path.parent / "persona.md"
        if persona_path.is_file():
            persona = persona_path.read_text(encoding="utf-8").strip()
    except Exception:  # noqa: BLE001 — "parsing degrades, never raises": a persona.md
        # saved in a non-UTF-8 codepage raises UnicodeDecodeError (a ValueError, NOT
        # OSError), which would otherwise escape to the picker / /flavour / init.
        persona = ""
    return FlavourManifest(
        name=name,
        description=str(data.get("description", "")),
        default_agent=str(data.get("default_agent") or "default"),
        agents=tuple(data.get("agents", []) or ()),
        capabilities=tuple(data.get("capabilities", []) or ()),
        policies=dict(data.get("policies", {}) or {}),
        shared_policies=dict(data.get("shared_policies", {}) or {}),
        persona=persona,
        model=(data.get("model") or None),
        provider=(data.get("provider") or None),
        reasoning_effort=(data.get("reasoning_effort") or None),
        source_layer=source_layer,
    )
