"""Shared foreground/background routing for shell commands and subagents.

One function, deliberately. Both surfaces resolve detachment the same way so a
reader of either policy file can rely on identical semantics. Lives in
``core`` rather than in ``tools`` or ``subagents`` so neither surface has to
import the other.
"""

from __future__ import annotations

from typing import Literal

BackgroundMode = Literal["auto", "always", "never"]


def resolve_background(mode: BackgroundMode, param: bool) -> bool:
    """Decide whether a run detaches.

    ``auto`` honors the model's ``background`` param. ``always`` and ``never``
    override it, which is the point of the config: once an operator has set
    one of them, the model's param carries no authority.
    """
    if mode == "always":
        return True
    if mode == "never":
        return False
    return param
