"""Ziro — the public, semver'd Python SDK.

``import ziro`` is the ONLY supported, documented surface. Everything under
``app.*`` is internal and may change without a major-version bump. The SDK is a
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
]

__version__ = "0.1.0"  # SDK semver; tracks the wheel until the surface stabilizes

if TYPE_CHECKING:  # for type-checkers / IDEs only — no runtime import cost
    from ziro.agent import Ziro
    from ziro.capabilities import CapabilitiesHandle
    from ziro.types import StreamEvent, TurnResult


def __getattr__(name: str):
    if name == "Ziro":
        from ziro.agent import Ziro

        return Ziro
    if name == "CapabilitiesHandle":
        from ziro.capabilities import CapabilitiesHandle

        return CapabilitiesHandle
    if name in ("TurnResult", "StreamEvent"):
        from ziro import types

        return getattr(types, name)
    raise AttributeError(f"module 'ziro' has no attribute {name!r}")


def __dir__() -> list[str]:
    return sorted(__all__)
