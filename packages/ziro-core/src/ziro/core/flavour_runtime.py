"""The process-level active flavour (flavour-core, Phase A).

A flavour is selected once at session start (and re-selected via ``/flavour``,
Phase C) and held here as a single process-global — mirroring the active-theme
singleton (``app/tui/theme.py``). Reading it never touches disk; ``FlavourManifest``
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
    targets neither.
    """
    manifest = _ACTIVE
    if manifest is None:
        return {}
    shared = manifest.shared_policies.get(filename, {}) or {}
    per_agent = manifest.policies.get(f"{agent_id}/{filename}", {}) or {}
    return {**shared, **per_agent}
