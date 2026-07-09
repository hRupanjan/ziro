"""CapabilityContext — what the manager + hooks need without reaching into globals."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Callable, Optional

if TYPE_CHECKING:
    from langgraph.store.base import BaseStore

    from ziro.core.agent_profiles import AgentProfile
    from ziro.tools.registry import ToolRegistry


@dataclass
class CapabilityContext:
    """The handle a ``CapabilityManager`` / hook operates through.

    ``models_dir`` and ``layer_root`` are passed in (not computed inside) so tests
    can point them at ``tmp_path``. In production ``models_dir = resolve_models_dir()``
    and ``layer_root = resolve_config_layers()[0]`` (the project layer, F19)."""

    profile: "AgentProfile"                # the active agent (whose policy files we flip)
    registry: "ToolRegistry"               # the LIVE tool registry (shell/webfetch/fs_write re-register into it)
    store: "Optional[BaseStore]"           # so on_enable can rebuild memory/rag tools like bootstrap does
    models_dir: Path                       # resolve_models_dir() — artifact root + presence check
    layer_root: Path                       # project layer to write policy into (./.ziro or override)
    rebuild: Optional[Callable[[], None]] = None  # refresh session bound-tools/graph; None = headless
