"""Each settings.yaml section's model, imported on demand.

``ziro.schemas.settings`` imports every section model (about 1.4 s, langgraph
included), too heavy for the launch flavour picker. This imports only the one
asked for. ``tests/test_schema_sections.py`` keeps the table equal to
``AgentSettings``.
"""
from __future__ import annotations

import importlib

_MODELS: dict[str, str] = {
    "meta": "ziro.core.agent_models:MetaConfig",
    "persona": "ziro.core.agent_models:PersonaConfig",
    "tools": "ziro.core.agent_models:ToolPolicy",
    "mcp": "ziro.tools.mcp_models:McpSelector",
    "guardrails": "ziro.guardrails.models:PolicyConfig",
    "compaction": "ziro.compaction.models:CompactionConfig",
    "attachments": "ziro.io.attachments:AttachmentConfig",
    "hooks": "ziro.hooks.models:HooksConfig",
    "permissions": "ziro.permissions.models:PermissionPolicy",
    "modes": "ziro.modes.models:ModesConfig",
    "handoff": "ziro.handoff.models:HandoffConfig",
    "memory": "ziro.memory.models:MemoryConfig",
    "subagents": "ziro.subagents.models:SpawnPolicy",
    "webfetch": "ziro.webfetch.models:WebFetchConfig",
    "websearch": "ziro.websearch.models:WebSearchConfig",
    "clarify": "ziro.clarify.models:ClarifyConfig",
    "system_info": "ziro.tools.system_info_models:SystemInfoConfig",
    "agents_md": "ziro.agents_md:AgentsMdConfig",
    "fs": "ziro.fs.models:FsConfig",
    "plugins": "ziro.spec:PluginsSection",
    "sandbox": "ziro.sandbox.config:SandboxConfig",
    "shell": "ziro.tools.shell_models:ShellConfig",
    "voice": "ziro.voice.models:VoiceConfig",
    "queue": "ziro.queue.models:QueueConfig",
    "code": "ziro.code.config:CodeConfig",
}


def section_model(section: str) -> type:
    """The model for one section, e.g. ``shell`` -> ``ShellConfig``. Usually a
    ``BaseModel``; ``AttachmentConfig`` is a dataclass, so validate through a
    ``TypeAdapter``."""
    module, _, name = _MODELS[section].partition(":")
    model = getattr(importlib.import_module(module), name)
    assert isinstance(model, type)
    return model
