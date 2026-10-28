"""Ziro — the public, semver'd Python SDK.

``import ziro`` is the ONLY supported, documented surface. Everything else (the
engine subpackages such as ``ziro.graph``, and the CLI's ``ziro_cli.*``) is
internal and may change without a major-version bump. The SDK is a
thin facade over the F12 ``TurnRunner`` shared turn core: it resolves a profile,
builds the graph, and drives turns through the one resume loop the CLI also uses.

Imports are **lazy** (PEP 562 module ``__getattr__``): ``import ziro`` pulls no
torch / graph stack — those load only when you touch ``ziro.Ziro`` (i.e. when you
actually build an agent). This keeps the SDK cheap to import in a host app.
"""
from __future__ import annotations

from typing import TYPE_CHECKING

__all__ = [
    "Ziro",
    "CapabilitiesHandle",
    "TurnResult",
    "StreamEvent",
    "create_agent",
    "Agent",
    "AgentSpec",
    "ToolConfig",
    "Guardrails",
    "PluginConfig",
    "fork_thread",
]

try:
    # Written at build time by hatch-vcs from the git tag (see pyproject.toml).
    from ziro._version import __version__
except ImportError:  # raw source tree with no tag / no VCS metadata
    __version__ = "0.0.0+unknown"

if TYPE_CHECKING:  # for type-checkers / IDEs only — no runtime import cost
    from ziro.agent import Agent, Ziro, create_agent
    from ziro.capabilities.handle import CapabilitiesHandle
    from ziro.spec import AgentSpec, Guardrails, PluginConfig, ToolConfig
    from ziro.state.fork import fork_thread
    from ziro.types import StreamEvent, TurnResult


def __getattr__(name: str):
    if name in ("Ziro", "Agent", "create_agent"):
        from ziro import agent

        return getattr(agent, name)
    if name in ("AgentSpec", "ToolConfig", "Guardrails", "PluginConfig"):
        from ziro import spec

        return getattr(spec, name)
    if name == "CapabilitiesHandle":
        from ziro.capabilities.handle import CapabilitiesHandle

        return CapabilitiesHandle
    if name in ("TurnResult", "StreamEvent"):
        from ziro import types

        return getattr(types, name)
    if name == "fork_thread":
        from ziro.state.fork import fork_thread

        return fork_thread
    raise AttributeError(f"module 'ziro' has no attribute {name!r}")


def __dir__() -> list[str]:
    return sorted(__all__)
