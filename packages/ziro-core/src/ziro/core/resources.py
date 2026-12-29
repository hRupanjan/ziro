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
import math
from collections.abc import Iterator
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, Field, model_validator

from ziro.core.agent_models import _StrList
from ziro.core.paths import resolve_config_layers
from ziro.schemas.lenient import validate_lenient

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


class SecurityConfig(BaseModel):
    """The layer-root ``security`` section: a floor every agent inherits."""

    fs_deny_paths: _StrList = Field(
        default_factory=list,
        description="Path globs added to the built-in fs deny list for every agent. "
        "The built-in entries can never be removed, and every layer's list adds to the others.",
    )


class DataConfig(BaseModel):
    """The ``data`` section, read from the USER's ``~/.ziro/settings.yaml`` only
    (``paths.data_location``). A project's own settings file cannot set it."""

    location: Literal["home", "project"] = Field(
        default="home",
        description="Where a project's saved chats live. home (default): ~/.ziro/projects/<key>/data. "
        "project: <project>/.ziro/data, used only in a trusted folder. A chat saved in the folder can "
        "carry approvals, so pick project only for folders whose chats you made. The env var "
        "ZIRO_DATA_LOCATION wins and applies in any folder. Ignored in a project's settings.",
    )


class SkillsConfig(BaseModel):
    """The layer-root ``skills`` section."""

    ref_extensions: _StrList | None = Field(
        default=None,
        description='File types load_skill_ref may list and read, e.g. [".md", ".py", ""] '
        '("" means no extension). Unset uses the built-in list. Ignored from an untrusted project.',
    )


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


def _layer_sections(name: str, *, skip_untrusted: bool = False) -> Iterator[tuple[Path, dict]]:
    """``(layer, section)`` for each ``<layer>/settings.yaml`` that sets ``name:``,
    most-specific-last. ``skip_untrusted`` drops an untrusted project layer, for a
    section that could widen what the agent may do."""
    untrusted = None
    if skip_untrusted:
        from ziro.core.agent_profiles import _untrusted_project_ziro

        untrusted = _untrusted_project_ziro()
    for layer in reversed(resolve_config_layers()):  # bundled → user → project
        if untrusted is not None and layer.resolve() == untrusted.resolve():
            continue
        path = layer / "settings.yaml"
        if not path.exists():
            continue
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        section = data.get(name)
        if isinstance(section, dict):
            yield layer, section


def _layer_section(name: str, *, skip_untrusted: bool = False) -> dict:
    """The ``name:`` section merged across every layer (project overrides user
    overrides bundled). Only explicitly-set keys appear."""
    merged: dict = {}
    for _, section in _layer_sections(name, skip_untrusted=skip_untrusted):
        merged = _deep_merge(merged, section)
    return merged


def _merged_resources_dict(*, skip_untrusted: bool = False) -> dict:
    """The ``resources:`` section across the layers — the raw source of truth
    behind both :func:`load_resources_config` and :func:`resource_override`."""
    return _layer_section("resources", skip_untrusted=skip_untrusted)


def load_resources_config() -> ResourcesConfig:
    """The merged ``resources:`` config; missing files/section fall through to
    model defaults."""
    return ResourcesConfig(**_merged_resources_dict())


def resource_override(*path: str, skip_untrusted: bool = False):
    """The explicitly-set ``resources.<path>`` value, or ``None`` if no layer set
    it. Lets a consumer prefer the top-level instance value when present and fall
    back to the legacy per-agent field otherwise (the transition contract until
    the per-agent knobs are removed). ``skip_untrusted`` leaves out an untrusted
    project layer."""
    node: object = _merged_resources_dict(skip_untrusted=skip_untrusted)
    for key in path:
        if not isinstance(node, dict) or key not in node:
            return None
        node = node[key]
    return node


# Keys an untrusted project may not set at all: either way they move when data is
# deleted (the launch sweep covers every project's scratch; a short job TTL would
# delete the user's finished jobs).
UNTRUSTED_IGNORED_RESOURCES: frozenset[tuple[str, str]] = frozenset(
    {("scratch", "ttl_days"), ("scratch", "clear_on_resume"), ("jobs", "result_ttl_days")}
)


def _resource(fallback: object, section: str, key: str):
    """``resources.<section>.<key>`` when a trusted layer sets it, else ``fallback``
    (the legacy per-agent field); a non-finite number counts as unset. An untrusted
    project's value may only lower it (to 1 at least), a boolean towards off (#222,
    #223), and is ignored for ``UNTRUSTED_IGNORED_RESOURCES`` or when not a finite
    number."""
    trusted = resource_override(section, key, skip_untrusted=True)
    base = fallback if trusted is None or (isinstance(trusted, float) and not math.isfinite(trusted)) else trusted
    value = resource_override(section, key)  # ``trusted`` unless an untrusted project sets it
    if (section, key) in UNTRUSTED_IGNORED_RESOURCES:
        return base
    if isinstance(base, int | float) and isinstance(value, int | float) and math.isfinite(value):
        # A non-positive value is unbounded to some readers (``asyncio.Queue(maxsize=0)``)
        # and ``bool(-1)`` is True, so the floor is 1, or off for a boolean.
        return type(base)(min(base, value > 0 if isinstance(base, bool) else max(value, 1)))
    return base


def subagent_caps(policy) -> tuple[int, int]:
    """Effective ``(max_parallel, max_background)`` for subagent fan-out.
    ``resources.subagents.*`` wins when set; else the per-agent ``SpawnPolicy``
    field (legacy fallback). Clamps parallel to background so a wide fan-out
    can never exceed the background budget."""
    max_parallel, max_background = (
        int(_resource(getattr(policy, key), "subagents", key)) for key in ("max_parallel", "max_background")
    )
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
    return _resource(getattr(cfg, name), "jobs", name)


def scratch_setting(cfg, name: str):
    """Effective scratch-GC knob (``ttl_days`` / ``clear_on_resume`` /
    ``max_scratch_bytes``): ``resources.scratch.<name>`` when set, else the legacy
    per-agent ``FsConfig`` field. ``scratch_enabled`` stays per-agent (a persona
    may forgo scratch) and is not routed here."""
    return _resource(getattr(cfg, name), "scratch", name)


def bg_shell_ttl_hours(cfg) -> int:
    """Effective durable-bg-shell GC TTL: ``resources.background_shells.ttl_hours``
    when set, else the legacy per-agent ``ShellConfig.bg_shell_ttl_hours``."""
    return int(_resource(cfg.bg_shell_ttl_hours, "background_shells", "ttl_hours"))


def bg_shell_persist(cfg) -> bool:
    """Effective durable-bg-shell persist default:
    ``resources.background_shells.persist_default`` when set, else the legacy
    per-agent ``ShellConfig.persist_background``."""
    return bool(_resource(cfg.persist_background, "background_shells", "persist_default"))


def fs_deny_floor() -> list[str]:
    """The instance-wide fs deny-path FLOOR: the shipped sensitive-path defaults
    (a code constant, so non-removable) plus any ``security.fs_deny_paths`` from
    every layer. A layer may EXTEND the floor, never shrink it, so an untrusted
    project adding entries is safe and needs no trust gate."""
    from ziro.fs.models import SENSITIVE_DENY_DEFAULTS

    floor = list(SENSITIVE_DENY_DEFAULTS)
    for _, section in _layer_sections("security"):
        floor += validate_lenient(SecurityConfig, section, source="settings.yaml[security]").fs_deny_paths
    return list(dict.fromkeys(floor))


# The text types skills keep for the agent to read: docs, scripts, and the data
# files the Agent Skills spec expects in assets/ (mcp-integration's
# examples/*.json). "" is extensionless (bash helpers like executing-plans'
# scripts/task-done).
DEFAULT_SKILL_REF_EXTENSIONS = (
    ".md", ".txt", ".py", ".sh", ".ps1", ".js", ".mjs", ".cjs", ".ts", ".html", ".dot",
    ".json", ".yaml", ".yml", "",
)


def _normalise_ext(entry: object) -> str:
    e = str(entry).strip().lower()
    if e in ("", "."):
        return ""  # extensionless
    return e if e.startswith(".") else f".{e}"


def skill_ref_extensions() -> frozenset[str]:
    """File extensions ``load_skill_ref`` may list and read from anywhere in a
    skill's folder: ``skills.ref_extensions`` from the
    layers (the most-specific layer's list replaces, it does not extend), else
    :data:`DEFAULT_SKILL_REF_EXTENSIONS`. Entries normalise to a lowercase
    ``.ext``, so ``"MD"`` and ``".md"`` are the same; ``""`` allows files with no
    extension. An untrusted project's ``skills:`` section is ignored: the list
    applies to user and bundled skills too, so a cloned repo must not widen what
    the agent reads from them."""
    sec = validate_lenient(
        SkillsConfig, _layer_section("skills", skip_untrusted=True), source="settings.yaml[skills]"
    )
    raw = sec.ref_extensions if sec.ref_extensions is not None else list(DEFAULT_SKILL_REF_EXTENSIONS)
    return frozenset(_normalise_ext(e) for e in raw)


def effective_fs_deny_paths(cfg) -> list[str]:
    """The deny-path set an fs tool must enforce: the non-removable floor unioned
    with the agent's own ``deny_paths`` (extend-only). An agent can ADD denials or
    replace the per-agent list, but can never shrink below the security floor."""
    return list(dict.fromkeys([*fs_deny_floor(), *cfg.deny_paths]))
