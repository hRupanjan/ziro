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


def load_resources_config() -> ResourcesConfig:
    """Merge the ``resources:`` section of each layer's ``<layer>/settings.yaml``,
    most-specific-last (project overrides user overrides bundled). Missing files
    or section fall through to model defaults."""
    merged: dict = {}
    for layer in reversed(resolve_config_layers()):  # bundled → user → project
        path = layer / "settings.yaml"
        if not path.exists():
            continue
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        section = data.get("resources")
        if isinstance(section, dict):
            merged = _deep_merge(merged, section)
    return ResourcesConfig(**merged)
