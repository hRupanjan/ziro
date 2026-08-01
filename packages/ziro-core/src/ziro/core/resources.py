"""Top-level (app/instance) resource tier for the consolidated config.

Host-resource / concurrency knobs that bound the *application*, not a persona:
subagent fan-out, the job pool, scratch GC, durable background-shell GC. They
live in the ``resources:`` section of a **layer-root** ``settings.yaml`` and are
merged across config layers most-specific-last (project overrides user overrides
bundled).

Lifting these off the per-agent tier removes the "which agent's policy wins"
ambiguity: a ziro thread can switch agents mid-conversation, so a per-agent
fan-out cap has no principled resolution when two policies meet.

Design: docs/superpowers/specs/2026-07-31-config-consolidation-design.md
"""
from __future__ import annotations

import logging

import yaml
from pydantic import BaseModel, Field, model_validator

from ziro.core.paths import resolve_config_layers

logger = logging.getLogger(__name__)


class SubagentResources(BaseModel):
    max_parallel: int = 3  # fan-out semaphore width
    max_background: int = 4  # concurrent detached children


class JobResources(BaseModel):
    workers: int = 2
    max_depth: int = 32
    inflight_max_depth: int = 16
    job_recursion_limit: int = 50
    result_ttl_days: int = 7


class ScratchResources(BaseModel):
    ttl_days: int = 7
    clear_on_resume: bool = False
    max_scratch_bytes: int = 268_435_456  # 256 MB per thread


class BackgroundShellResources(BaseModel):
    ttl_hours: int = 24
    persist_default: bool = False


class ResourcesConfig(BaseModel):
    subagents: SubagentResources = Field(default_factory=SubagentResources)
    jobs: JobResources = Field(default_factory=JobResources)
    scratch: ScratchResources = Field(default_factory=ScratchResources)
    background_shells: BackgroundShellResources = Field(
        default_factory=BackgroundShellResources
    )

    @model_validator(mode="after")
    def _clamp_parallel(self) -> ResourcesConfig:
        # Single-source invariant (was SpawnPolicy._clamp_parallel, a cross-file
        # band-aid): a fan-out wider than the background budget can never run.
        if self.subagents.max_parallel > self.subagents.max_background:
            logger.warning(
                "resources.subagents: max_parallel=%s exceeds max_background=%s; "
                "clamping max_parallel down",
                self.subagents.max_parallel,
                self.subagents.max_background,
            )
            self.subagents.max_parallel = self.subagents.max_background
        return self


def _deep_merge(base: dict, override: dict) -> dict:
    """Recursive dict merge — ``override`` wins per key; nested dicts merge, other
    values (incl. lists) replace. Returns a new dict, mutates neither input."""
    out = dict(base)
    for key, val in override.items():
        if isinstance(val, dict) and isinstance(out.get(key), dict):
            out[key] = _deep_merge(out[key], val)
        else:
            out[key] = val
    return out


def _merged_resources_dict() -> dict:
    """The ``resources:`` section merged across every layer's
    ``<layer>/settings.yaml``, most-specific-last (project overrides user
    overrides bundled). Only explicitly-set keys appear — the raw source of truth
    behind both :func:`load_resources_config` and :func:`resource_override`."""
    merged: dict = {}
    for layer in reversed(resolve_config_layers()):  # bundled → user → project
        path = layer / "settings.yaml"
        if not path.exists():
            continue
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        section = data.get("resources")
        if isinstance(section, dict):
            merged = _deep_merge(merged, section)
    return merged


def load_resources_config() -> ResourcesConfig:
    """The merged ``resources:`` config; missing files/section fall through to
    model defaults."""
    return ResourcesConfig(**_merged_resources_dict())


def resource_override(*path: str):
    """The explicitly-set ``resources.<path>`` value, or ``None`` if no layer set
    it. Lets a consumer prefer the top-level instance value when present and fall
    back to the legacy per-agent field otherwise (the transition contract until
    the per-agent knobs are removed)."""
    node: object = _merged_resources_dict()
    for key in path:
        if not isinstance(node, dict) or key not in node:
            return None
        node = node[key]
    return node


def subagent_caps(policy) -> tuple[int, int]:
    """Effective ``(max_parallel, max_background)`` for subagent fan-out.
    ``resources.subagents.*`` wins when set; else the per-agent ``SpawnPolicy``
    field (legacy fallback). Clamps parallel to background so a wide fan-out can
    never exceed the background budget."""
    mp = resource_override("subagents", "max_parallel")
    mb = resource_override("subagents", "max_background")
    max_parallel = policy.max_parallel if mp is None else int(mp)
    max_background = policy.max_background if mb is None else int(mb)
    if max_parallel > max_background:
        logger.warning(
            "resources.subagents: max_parallel=%s exceeds max_background=%s; "
            "clamping max_parallel down",
            max_parallel,
            max_background,
        )
        max_parallel = max_background
    return max_parallel, max_background


def job_setting(cfg, name: str):
    """Effective queue/job knob: ``resources.jobs.<name>`` when set, else the
    legacy per-agent ``QueueConfig`` field."""
    override = resource_override("jobs", name)
    return getattr(cfg, name) if override is None else override
