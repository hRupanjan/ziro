"""The process-level active flavour (flavour-core, Phase A).

A flavour is selected once at session start (and re-selected via ``/flavour``,
Phase C) and held here as a single process-global — mirroring the active-theme
singleton (``ziro_cli/tui/theme.py``). Reading it never touches disk; ``FlavourManifest``
itself is the already-parsed, in-memory object (stdlib + yaml dataclass).

Config-free, torch-free: only ``FlavourManifest`` is imported, and only under
``TYPE_CHECKING`` so this module carries no runtime import of ``ziro.core.config``
or anything heavier — safe to import from the onboarding/TUI torch-free paths.

**Scope-only:** nothing here ever writes a policy file. ``flavour_overrides``
merely returns a dict to be merged in-memory by a policy loader; the merge
happens at the loader boundary (Task A3), never on disk.
"""
from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from ziro.core.flavours import FlavourManifest

_ACTIVE: "FlavourManifest | None" = None


def set_active_flavour(manifest: "FlavourManifest | None") -> None:
    """Set (or clear, with ``None``) the process-wide active flavour."""
    global _ACTIVE
    _ACTIVE = manifest


def active_flavour() -> "FlavourManifest | None":
    """The currently active flavour, or ``None`` if none is selected."""
    return _ACTIVE


def flavour_overrides(agent_id: str, filename: str) -> dict:
    """The in-memory policy overrides for ``(agent_id, filename)``.

    Merges the flavour-wide ``shared_policies[filename]`` with the per-agent
    ``policies["<agent_id>/<filename>"]`` — the per-agent entry wins on a key
    clash. Returns ``{}`` when no flavour is active, or when the active flavour
    targets neither. Values a section model rejects are dropped with a
    ``ziro.config`` warning; the overlay stays partial (no defaults added).
    """
    manifest = _ACTIVE
    if manifest is None:
        return {}
    from ziro.core.flavours import prune_overlay

    shared = prune_overlay(filename, manifest.shared_policies.get(filename) or {},
                           source=f"flavour {manifest.name} shared_policies.{filename}")
    key = f"{agent_id}/{filename}"
    per_agent = prune_overlay(filename, manifest.policies.get(key) or {},
                              source=f"flavour {manifest.name} policies.{key}")
    return {**shared, **per_agent}
