"""Policy model for the F54 ``system_info`` tool.

Loaded by ``load_system_info_config()`` from a per-agent ``system_info_policy.yaml``.
A missing file yields these defaults (tool on, identity off).
"""

from __future__ import annotations

from pydantic import BaseModel


class SystemInfoConfig(BaseModel):
    enabled: bool = True  # off: system_info is not registered; the <env> block stays
    include_identity: bool = False  # hostname and username are opt-in
