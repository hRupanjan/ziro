"""apply_flavour — set the active agent + ensure capabilities + apply overrides (F22).

Pure orchestration over three existing seams — no graph or AgentState change:
  - F19  project-layer per-file policy override (manager.apply_policy_override)
  - F21  CapabilityManager.add / .status (capability ensure, guided fallback)
  - F14/F15  ChatSession.rebuild_for_agent (+ rebuild_for_model / rebuild_for_effort
             when the manifest sets a model / provider / reasoning_effort — C9)

An unavailable capability NEVER hard-fails the switch: its guided steps surface in
``ApplyFlavourResult.pending`` and the agent swap still completes.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Literal, Protocol

from ziro.core.flavours import FlavourManifest

if TYPE_CHECKING:
    from ziro.capabilities.manager import CapabilityManager
    from ziro.capabilities.models import AddResult


class FlavourSession(Protocol):
    """The session surface apply_flavour drives — the F14/F15 rebuild seams. Both the
    REPL's ChatSession and the TUI's TurnRunner satisfy it structurally, so a flavour
    applies identically through either front-end without a concrete import."""

    async def rebuild_for_agent(self, agent_id: str) -> None: ...
    async def rebuild_for_model(self, model: str, provider: str | None = None) -> None: ...
    async def rebuild_for_effort(self, effort: str) -> None: ...


@dataclass
class ApplyFlavourResult:
    flavour: FlavourManifest
    capability_results: list["AddResult"] = field(default_factory=list)
    pending: list[str] = field(default_factory=list)  # capability ids not yet ready (guided)
    notices: list[str] = field(default_factory=list)


async def apply_flavour(
    manifest: FlavourManifest,
    session: "FlavourSession",
    manager: "CapabilityManager",
    *,
    mode: Literal["auto", "guided"] = "auto",
) -> ApplyFlavourResult:
    """Apply a flavour to a live session. See module docstring for the contract."""
    result = ApplyFlavourResult(flavour=manifest)

    # 1) policy overrides into the project layer BEFORE the rebuild reads them.
    for target, patch in manifest.policies.items():
        agent_id, _, policy_file = target.partition("/")
        if not policy_file:  # a bare filename → applies to the default agent
            agent_id, policy_file = manifest.default_agent, agent_id
        from ziro.core.flavours import prune_overlay

        patch = prune_overlay(policy_file, patch, source=f"flavour {manifest.name} policies.{target}")
        for key, value in patch.items():
            manager.apply_policy_override(agent_id, policy_file, key, value)

    # 2) ensure each capability via the F21 manager (auto in a venv, else guided).
    for cap_id in manifest.capabilities:
        try:
            add = manager.add(cap_id, mode=mode)
        except ValueError:
            result.notices.append(f"Unknown capability '{cap_id}' (skipped).")
            continue
        result.capability_results.append(add)
        if not add.state.ready:
            result.pending.append(cap_id)

    # 3) swap the agent — reuse the F14 rebuild (re-reads the overridden policies).
    await session.rebuild_for_agent(manifest.default_agent)

    # 4) C9: apply the manifest's model / reasoning effort on top of the swap (the
    # agent swap alone takes the model from the NEW agent's meta, so a flavour model
    # would otherwise be dead). rebuild_for_model / rebuild_for_effort exist (F14/F15).
    if manifest.model:
        await session.rebuild_for_model(manifest.model, manifest.provider)
    if manifest.reasoning_effort:
        await session.rebuild_for_effort(manifest.reasoning_effort)

    return result
