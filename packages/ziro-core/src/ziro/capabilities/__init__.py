"""Capability plane (F21) — one uniform add/remove/status surface over the
optional features (voice, guardrails, shell, webfetch, fs_write).

The manager only flips policy YAML (which the existing loaders read) and
re-registers tools through existing seams — no graph topology or AgentState change.
"""
from __future__ import annotations

from ziro.capabilities.context import CapabilityContext
from ziro.capabilities.manager import CapabilityManager
from ziro.capabilities.models import (
    AddResult,
    Capability,
    CapabilityInstallError,
    CapabilityState,
    InstallEnv,
    ModelArtifact,
    PolicyPatch,
    RemoveResult,
    Step,
)
from ziro.capabilities.registry import CapabilityRegistry, build_capability_registry

__all__ = [
    "Capability",
    "CapabilityContext",
    "CapabilityManager",
    "CapabilityRegistry",
    "CapabilityState",
    "CapabilityInstallError",
    "ModelArtifact",
    "PolicyPatch",
    "InstallEnv",
    "Step",
    "AddResult",
    "RemoveResult",
    "build_capability_registry",
]

from ziro.capabilities.handle import CapabilitiesHandle  # SDK facade handle (F20)
