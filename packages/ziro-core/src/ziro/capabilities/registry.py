"""CapabilityRegistry — built-ins + a forward-compat entry-point seam (F21)."""
from __future__ import annotations

from ziro.capabilities.models import Capability


class CapabilityRegistry:
    def __init__(self) -> None:
        self._caps: dict[str, Capability] = {}

    def register(self, cap: Capability) -> None:
        self._caps[cap.id] = cap

    def get(self, id: str) -> Capability:
        try:
            return self._caps[id]
        except KeyError:
            available = ", ".join(sorted(self._caps)) or "(none)"
            raise ValueError(f"Unknown capability '{id}'. Available: {available}") from None

    def has(self, id: str) -> bool:
        return id in self._caps

    def all(self) -> list[Capability]:
        return [self._caps[k] for k in sorted(self._caps)]


def build_capability_registry() -> CapabilityRegistry:
    from ziro.capabilities.builtins import BUILTIN_CAPABILITIES

    reg = CapabilityRegistry()
    for cap in BUILTIN_CAPABILITIES:  # guardrails-local, voice-local, shell, webfetch, fs_write
        reg.register(cap)
    _load_entrypoint_capabilities(reg)
    return reg


def _load_entrypoint_capabilities(reg: CapabilityRegistry) -> None:
    """SEAM (no-op today): third-party packages may publish capabilities under the
    ``ziro.capabilities`` entry-point group. Forward-compat to the plugin model;
    nothing ships one yet, so this is a guarded walk that registers whatever is
    found and swallows a bad plugin rather than failing startup."""
    try:
        from importlib.metadata import entry_points

        eps = entry_points(group="ziro.capabilities")
    except Exception:  # noqa: BLE001 — discovery must never break startup
        return
    for ep in eps:
        try:
            cap = ep.load()
            if isinstance(cap, Capability):
                reg.register(cap)
        except Exception:  # noqa: BLE001 — a bad plugin is skipped, not fatal
            from loguru import logger

            logger.warning("capability entry-point '{}' failed to load; skipped", ep.name)
