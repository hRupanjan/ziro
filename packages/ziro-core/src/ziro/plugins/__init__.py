"""ziro.plugins — canonical plugin model + Claude-Code adapters (Track J).

Read foreign (Claude Code) plugins into a canonical model; surface them into the
running registries (F33); install/marketplace (F34/F35). This package is
import-light: models + stdlib parsing only, no torch/graph stack.
"""

from ziro.plugins.models import (
    Grant,
    Marketplace,
    Plugin,
    PluginComponent,
    PluginSource,
)
from ziro.plugins.registry import PluginRegistry

__all__ = [
    "Grant",
    "Marketplace",
    "Plugin",
    "PluginComponent",
    "PluginRegistry",
    "PluginSource",
]
