"""``CapabilitiesHandle`` — add / remove / inspect agent capabilities (F23 wires
the F21 manager onto the runner).

Reachable via ``Ziro.capabilities``; the session must be open (the manager reads
the live ``ToolRegistry`` off the runner). Capability ops are synchronous and
serialized by the manager's own lock.
"""
from __future__ import annotations

from typing import Any, Optional


class CapabilitiesHandle:
    """Add / remove / inspect agent capabilities (voice, guardrails, shell,
    webfetch, fs_write) over the F21 CapabilityManager bound to this session."""

    def __init__(self, runner: Any) -> None:
        self._runner = runner

    def _manager(self) -> Any:
        from ziro.capabilities.manager import build_session_manager

        r = self._runner
        return build_session_manager(r.profile, getattr(r, "_registry", None), getattr(r, "_store", None))

    def list(self) -> list[str]:
        """The capability ids available (registry-declared)."""
        from ziro.capabilities.registry import build_capability_registry

        return [c.id for c in build_capability_registry().all()]

    def status(self, capability_id: Optional[str] = None) -> dict:
        """Per-capability state (deps/models/enabled/ready). Pure — no heavy import."""
        return {cid: st for cid, st in self._manager().status(capability_id).items()}

    def add(self, capability_id: str, *, mode: str = "auto") -> Any:
        """Install deps (managed/guided) + download models + flip policy + hot-load."""
        return self._manager().add(capability_id, mode=mode)

    def remove(self, capability_id: str, *, purge_models: bool = False) -> Any:
        return self._manager().remove(capability_id, purge_models=purge_models)
