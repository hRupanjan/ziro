"""``CapabilitiesHandle`` — STUB interface for F20.

The public method NAMES are locked here so F21 (the capability registry +
manager) fills the bodies without changing ``ziro.__all__``. Until F21 ships,
every method raises ``NotImplementedError`` — ``Ziro.capabilities`` is reachable,
but managing capabilities is not yet wired.
"""
from __future__ import annotations

from typing import Any

_F21 = "capability management lands in F21 (app/capabilities/)"


class CapabilitiesHandle:
    """Add / remove / inspect agent capabilities (voice, guardrails, shell,
    webfetch, fs_write). Stub in F20; real impl in F21."""

    def __init__(self, runner: Any) -> None:
        # F21 reads the live ToolRegistry + AgentProfile off the runner to build a
        # CapabilityContext. Held now so the constructor signature is stable.
        self._runner = runner

    def list(self) -> list[str]:
        raise NotImplementedError(_F21)

    def status(self, capability_id: str | None = None) -> dict:
        raise NotImplementedError(_F21)

    def add(self, capability_id: str, *, mode: str = "auto") -> Any:
        raise NotImplementedError(_F21)

    def remove(self, capability_id: str, *, purge_models: bool = False) -> Any:
        raise NotImplementedError(_F21)
