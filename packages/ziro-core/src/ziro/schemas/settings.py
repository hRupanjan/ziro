"""Root models for the two kinds of ``settings.yaml``.

They exist to generate the published schemas. Each field reuses the model its
loader validates with. Every section has a model; the flavour manifest and
themes are typed in rollout PR 6.
"""
from __future__ import annotations

from pydantic import BaseModel, ConfigDict

from ziro.agents_md import AgentsMdConfig
from ziro.clarify.models import ClarifyConfig
from ziro.code.config import CodeConfig
from ziro.compaction.models import CompactionConfig
from ziro.core.agent_models import MetaConfig, PersonaConfig, ToolPolicy
from ziro.core.resources import DataConfig, ResourcesConfig, SecurityConfig, SkillsConfig
from ziro.fs.models import FsConfig
from ziro.guardrails.models import PolicyConfig
from ziro.handoff.models import HandoffConfig
from ziro.hooks.models import HooksConfig
from ziro.io.attachments import AttachmentConfig
from ziro.memory.models import MemoryConfig
from ziro.modes.models import ModesConfig
from ziro.permissions.models import PermissionPolicy
from ziro.queue.models import QueueConfig
from ziro.sandbox.config import SandboxConfig
from ziro.spec import PluginsSection
from ziro.subagents.models import SpawnPolicy
from ziro.tools.mcp_models import McpCatalog, McpSelector
from ziro.tools.shell_models import ShellConfig
from ziro.tools.system_info_models import SystemInfoConfig
from ziro.voice.models import VoiceConfig
from ziro.webfetch.models import WebFetchConfig
from ziro.websearch.models import WebSearchConfig


class AgentSettings(BaseModel):
    """One agent's config: <layer>/agents/<id>/settings.yaml. Every section is
    optional; a layer may override just one of them."""

    model_config = ConfigDict(title="Ziro agent settings")

    meta: MetaConfig | None = None
    persona: PersonaConfig | None = None
    tools: ToolPolicy | None = None
    mcp: McpSelector | None = None
    guardrails: PolicyConfig | None = None
    compaction: CompactionConfig | None = None
    attachments: AttachmentConfig | None = None
    hooks: HooksConfig | None = None
    permissions: PermissionPolicy | None = None
    modes: ModesConfig | None = None
    handoff: HandoffConfig | None = None
    memory: MemoryConfig | None = None
    subagents: SpawnPolicy | None = None
    webfetch: WebFetchConfig | None = None
    websearch: WebSearchConfig | None = None
    clarify: ClarifyConfig | None = None
    system_info: SystemInfoConfig | None = None
    agents_md: AgentsMdConfig | None = None
    fs: FsConfig | None = None
    plugins: PluginsSection | None = None
    sandbox: SandboxConfig | None = None
    shell: ShellConfig | None = None
    voice: VoiceConfig | None = None
    queue: QueueConfig | None = None
    code: CodeConfig | None = None


class LayerSettings(BaseModel):
    """Host-level config shared by every agent in a layer: <layer>/settings.yaml."""

    model_config = ConfigDict(title="Ziro layer settings")

    resources: ResourcesConfig | None = None
    security: SecurityConfig | None = None
    skills: SkillsConfig | None = None
    mcp: McpCatalog | None = None
    data: DataConfig | None = None
