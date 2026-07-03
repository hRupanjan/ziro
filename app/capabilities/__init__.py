"""Capability plane (F21) — one uniform add/remove/status surface over the
optional features (voice, guardrails, shell, webfetch, fs_write).

The manager only flips policy YAML (which the existing loaders read) and
re-registers tools through existing seams — no graph topology or AgentState change.
"""
from __future__ import annotations

from app.capabilities.context import CapabilityContext
from app.capabilities.manager import CapabilityManager
from app.capabilities.models import (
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
from app.capabilities.registry import CapabilityRegistry, build_capability_registry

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
