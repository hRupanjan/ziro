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
from typing import TYPE_CHECKING, Literal

from app.core.flavours import FlavourManifest

if TYPE_CHECKING:
    from app.capabilities.manager import CapabilityManager
    from app.capabilities.models import AddResult
    from app.commands.session import ChatSession


@dataclass
class ApplyFlavourResult:
    flavour: FlavourManifest
    capability_results: list["AddResult"] = field(default_factory=list)
    pending: list[str] = field(default_factory=list)  # capability ids not yet ready (guided)
    notices: list[str] = field(default_factory=list)


async def apply_flavour(
    manifest: FlavourManifest,
    session: "ChatSession",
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
        if isinstance(patch, dict):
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
        await session.rebuild_for_model(manifest.model)
    if manifest.reasoning_effort:
        await session.rebuild_for_effort(manifest.reasoning_effort)

    return result
