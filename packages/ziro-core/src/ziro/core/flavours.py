"""FlavourManifest — a preset capability bundle (agents + capabilities + policies).

A flavour is a folder ``flavours/<name>/`` containing ``flavour.yaml`` (the
manifest) and an optional sibling ``persona.md`` (the flavour-wide voice). The
layer walk that picks WHICH folder lives in ``agent_profiles.py``
(``all_flavours`` / ``get_flavour``), mirroring ``_load_profile_dir`` (builder)
vs ``all_agent_profiles`` (walker). Parsing degrades, never raises, like
``parse_agent_md``; invalid values fall back with a ``ziro.config`` warning.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Annotated, Any, Optional

import yaml
from pydantic import BaseModel, BeforeValidator, Field

from ziro.core.agent_models import _OptionalText, _StrList
from ziro.schemas.lenient import logger, prune_invalid, validate_lenient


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


def _text(value: object) -> object:
    return "" if value is None else str(value)


def _overlays(value: object) -> object:
    return {} if value is None else value


_Overlays = Annotated[dict[str, Any], BeforeValidator(_overlays)]


class FlavourSpec(BaseModel):
    """``flavours/<name>/flavour.yaml``. Overlays are validated per section at
    use (``prune_overlay``) and kept as written, never filled with defaults."""

    name: _OptionalText = Field(default=None, description="Flavour id. Defaults to the folder name.")
    description: Annotated[str, BeforeValidator(_text, json_schema_input_type=str | None)] = Field(
        default="", description="One line shown in the flavour picker."
    )
    default_agent: _OptionalText = Field(
        default=None, description="Agent selected when the flavour starts. Defaults to default."
    )
    agents: _StrList = Field(default_factory=list, description="Agent ids this flavour shows.")
    capabilities: _StrList = Field(
        default_factory=list, description="Capabilities ensured when the flavour is applied."
    )
    policies: _Overlays = Field(
        default_factory=dict,
        description="Per-agent overlays keyed <agent_id>/<file>.yaml (a bare <file>.yaml applies "
        "to default_agent). They win over shared_policies.",
    )
    shared_policies: _Overlays = Field(
        default_factory=dict, description="Overlays for every member agent, keyed <file>.yaml."
    )
    model: _OptionalText = Field(default=None, description="Model the flavour switches to.")
    provider: _OptionalText = Field(default=None, description="Provider for model.")
    reasoning_effort: _OptionalText = Field(
        default=None,
        description="Reasoning effort (low, medium, high, xhigh, max or off) the flavour sets.",
    )


def _overlay_file(key: str) -> str:
    return key.rpartition("/")[2]


def prune_overlay(filename: str, patch: object, *, source: str) -> dict:
    """``patch`` minus every value its section's model rejects, still partial.
    ``{}`` for a non-mapping or an unknown filename."""
    from ziro.core.settings_io import SECTION_MAP

    section = SECTION_MAP.get(filename)
    if section is None or not isinstance(patch, dict):
        return {}
    from ziro.schemas.sections import section_model

    probe = dict(patch)
    filled: set[str] = set()
    if section == "guardrails" and isinstance(probe.get("backends"), dict):
        # The loader defaults a backend's type to openai before validating, so
        # judge the overlay the same way; the written dict stays untouched.
        backends = {}
        for name, cfg in probe["backends"].items():
            if isinstance(cfg, dict) and "type" not in cfg:
                cfg = {**cfg, "type": "openai"}
                filled.add(name)
            backends[name] = cfg
        probe["backends"] = backends
    out = prune_invalid(section_model(section), probe, source=source)
    for name in filled:
        cfg = out.get("backends", {}).get(name)
        if isinstance(cfg, dict):
            out["backends"][name] = {k: v for k, v in cfg.items() if k != "type"}
    # Overlays replace whole top-level keys, so a list or mapping emptied by
    # pruning would wipe the agent's own value (an emptied deny list opens it
    # up). Drop the key instead, so the agent's own value stands.
    return {
        k: v for k, v in out.items()
        if not (isinstance(v, (list, dict)) and not v and patch.get(k))
    }


def _clean_overlays(raw: dict, *, source: str) -> dict:
    """Drop entries that are not a mapping or name an unknown file; values are
    pruned later, at use, so loading stays light."""
    from ziro.core.settings_io import SECTION_MAP

    out: dict = {}
    for key, patch in raw.items():
        if str(key).count("/") > 1 or _overlay_file(str(key)) not in SECTION_MAP:
            logger.warning("ignoring %s.%s: unknown policy file", source, key)
        elif not isinstance(patch, dict):
            logger.warning("ignoring %s.%s: expected a mapping", source, key)
        else:
            out[str(key)] = patch
    return out


def load_flavour(path: Path, *, source_layer: Optional[Path] = None) -> FlavourManifest:
    """Parse a single flavour YAML. ``name`` defaults to the parent folder name (the
    flavour's folder, e.g. ``flavours/chat/flavour.yaml`` -> ``chat``) so a manifest
    that omits it (or is malformed) still resolves by its containing folder.

    Also loads a sibling ``persona.md`` (same folder as ``flavour.yaml``), if present,
    into ``persona`` (utf-8, stripped). Missing/unreadable -> ``""``, never raises."""
    raw: object = None
    try:
        with path.open(encoding="utf-8") as f:
            raw = yaml.safe_load(f)
    except (OSError, ValueError, yaml.YAMLError) as exc:
        logger.warning("ignoring %s: %s", path, exc)
    spec = validate_lenient(FlavourSpec, raw, source=str(path))
    name = spec.name or path.parent.name
    from ziro.memory.scopes import check_reserved

    check_reserved(name, "flavour")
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
        description=spec.description,
        default_agent=spec.default_agent or "default",
        agents=tuple(spec.agents),
        capabilities=tuple(spec.capabilities),
        policies=_clean_overlays(spec.policies, source=f"{path}[policies]"),
        shared_policies=_clean_overlays(spec.shared_policies, source=f"{path}[shared_policies]"),
        persona=persona,
        model=spec.model,
        provider=spec.provider,
        reasoning_effort=spec.reasoning_effort,
        source_layer=source_layer,
    )
