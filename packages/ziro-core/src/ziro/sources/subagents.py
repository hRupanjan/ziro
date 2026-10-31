from __future__ import annotations

import hashlib
import threading
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Protocol

from loguru import logger

from ziro.sources.base import Diagnostic, Origin, Source, next_token, safe_id

if TYPE_CHECKING:
    from ziro.compaction.models import CompactionConfig
    from ziro.agents_md import AgentsMdConfig
    from ziro.core.agent_md import AgentDefinition
    from ziro.core.agent_models import PersonaConfig, ToolPolicy
    from ziro.core.retry import RetryConfig
    from ziro.fs.models import FsConfig
    from ziro.guardrails.models import PolicyConfig
    from ziro.hooks.models import HooksConfig
    from ziro.io.attachments import AttachmentConfig
    from ziro.memory.models import MemoryConfig
    from ziro.permissions.models import PermissionPolicy
    from ziro.sources.skills import SkillDiscovery, SkillLibrary
    from ziro.spec import AgentSpec
    from ziro.tools.shell_models import ShellConfig


class ProfileLike(Protocol):
    @property
    def agent_id(self) -> str: ...
    @property
    def name(self) -> str: ...
    @property
    def description(self) -> str: ...
    @property
    def enabled(self) -> bool: ...
    @property
    def model(self) -> str | None: ...
    @property
    def provider(self) -> str | None: ...
    @property
    def reasoning_effort(self) -> str | None: ...
    @property
    def skills(self) -> list[str]: ...
    @property
    def skill_library(self) -> "SkillLibrary": ...
    @property
    def subagent_library(self) -> "SubagentLibrary": ...
    @property
    def skill_discovery(self) -> "SkillDiscovery": ...
    @property
    def skill_catalog_limits(self) -> tuple[int, int]: ...
    def load_tool_policy(self) -> ToolPolicy: ...
    def load_agent_config(self) -> PersonaConfig: ...
    def load_compaction_config(self) -> CompactionConfig: ...
    def load_retry_config(self) -> RetryConfig: ...
    def load_hooks_config(self) -> HooksConfig: ...
    def load_permissions(self) -> PermissionPolicy: ...
    def load_policies(self) -> PolicyConfig: ...
    def load_fs_config(self) -> FsConfig: ...
    def load_attachment_config(self) -> AttachmentConfig: ...
    def load_memory_config(self) -> MemoryConfig: ...
    def load_shell_config(self) -> ShellConfig: ...
    @property
    def omit_agents_md(self) -> bool: ...
    def load_agents_md_config(self) -> AgentsMdConfig: ...


@dataclass(frozen=True)
class AgentMeta:
    agent_id: str
    name: str
    description: str
    enabled: bool
    source_id: str
    origin: Origin
    plugin: str | None


class SubagentLibrary:
    sources: tuple[Source, ...]
    specs: tuple[AgentSpec, ...]
    _root: SubagentLibrary
    _entries: dict[str, tuple[AgentMeta, Source, Path | None, dict[str, object], str]]
    _spec_metas: dict[str, AgentMeta]

    def __init__(self, sources: Sequence[Source], specs: Sequence[AgentSpec] = (), *, max_entries: int = 500) -> None:
        self.sources = tuple(sources)
        self.specs = tuple(specs)
        self.max_entries = max_entries
        self.token = next_token()
        self._root = self
        self._lock = threading.RLock()
        self._source_versions: dict[int, str] = {}
        self._source_entries: dict[int, dict[str, tuple[AgentMeta, Source, Path | None, dict[str, object], str]]] = {}
        self._entries = {}
        self._spec_metas = {}
        self._diagnostics: list[Diagnostic] = []

    def _read_source(self, source: Source, diagnostics: list[Diagnostic]) -> dict[str, tuple[AgentMeta, Source, Path | None, dict[str, object], str]]:
        from ziro.core.agent_md import parse_agent_md, parse_agent_md_text

        found: list[tuple[str, Path | None, Origin, str | None, dict[str, object], str]] = []
        specialized = getattr(source, "subagent_entries", None)
        if callable(specialized):
            for agent_id, path, origin, plugin in specialized():
                try:
                    fm, body = parse_agent_md(path)
                except OSError as exc:
                    diagnostics.append(Diagnostic(source.id, str(path), str(exc)))
                    continue
                found.append((agent_id, path, origin, plugin, fm, body))
        else:
            for rel in source.files("agents/"):
                parts = rel.split("/")
                if len(parts) != 2 or not parts[1].endswith(".agent.md"):
                    continue
                agent_id = parts[1][:-len(".agent.md")]
                if not safe_id(agent_id):
                    continue
                try:
                    text = source.read(rel)
                except Exception as exc:
                    diagnostics.append(Diagnostic(source.id, rel, str(exc)))
                    continue
                fm, body = parse_agent_md_text(text)
                local_path = getattr(source, "local_path", None)
                path = local_path(rel) if callable(local_path) else None
                found.append((agent_id, path, "host", None, fm, body))
        entries: dict[str, tuple[AgentMeta, Source, Path | None, dict[str, object], str]] = {}
        for agent_id, path, origin, plugin, fm, body in found[: self.max_entries]:
            from ziro.core.agent_profiles import _fm_str

            name = _fm_str(fm, "name") or agent_id
            description = _fm_str(fm, "description") or ""
            enabled = bool(fm.get("enabled", True))
            meta = AgentMeta(agent_id, name, description, enabled, source.id, origin, plugin)
            entries[agent_id] = (meta, source, path, fm, body)
        if len(found) > self.max_entries:
            diagnostics.append(Diagnostic(source.id, "agents/", f"skipped after max_entries={self.max_entries}"))
        return entries

    def _refresh(self) -> None:
        from ziro.core.agent_profiles import _fm_str
        from ziro.core.agent_md import parse_agent_md_text

        with self._lock:
            diagnostics: list[Diagnostic] = []
            merged: dict[str, tuple[AgentMeta, Source, Path | None, dict[str, object], str]] = {}
            for idx, source in enumerate(self.sources):
                old = self._source_entries.get(idx)
                try:
                    version = source.version()
                except Exception as exc:
                    logger.warning("subagent source {} version failed: {}", source.id, exc)
                    diagnostics.append(Diagnostic(source.id, "", str(exc)))
                    entries = old or {}
                else:
                    if old is not None and self._source_versions.get(idx) == version:
                        entries = old
                    else:
                        try:
                            entries = self._read_source(source, diagnostics)
                        except Exception as exc:
                            logger.warning("subagent source {} listing failed: {}", source.id, exc)
                            diagnostics.append(Diagnostic(source.id, "", str(exc)))
                            entries = old or {}
                        else:
                            self._source_entries[idx] = entries
                            self._source_versions[idx] = version
                for agent_id, entry in entries.items():
                    merged.setdefault(agent_id, entry)
            spec_profiles: dict[str, ProfileLike] = {}
            spec_metas: dict[str, AgentMeta] = {}
            from ziro.profiles.spec_profile import _slug

            for spec in self.specs:
                agent_id = _slug(spec.name)
                profile = self._spec_profile(spec)
                spec_profiles[agent_id] = profile
                spec_metas[agent_id] = AgentMeta(agent_id, profile.name, profile.description, profile.enabled, "spec", "host", None)
            for agent_id in spec_profiles:
                merged.pop(agent_id, None)
            self._entries = merged
            self._spec_metas = spec_metas
            self._diagnostics = diagnostics

    @staticmethod
    def _spec_profile(spec: AgentSpec) -> ProfileLike:
        from ziro.profiles.spec_profile import SpecProfile

        return SpecProfile(spec)

    def catalog(self, include_disabled: bool = True) -> list[AgentMeta]:
        self._refresh()
        metas = list(self._spec_metas.values()) + [entry[0] for entry in self._entries.values()]
        return [meta for meta in metas if include_disabled or meta.enabled]

    def profile(self, agent_id: str) -> ProfileLike:
        self._refresh()
        return self._profile(agent_id)

    def _profile(self, agent_id: str) -> ProfileLike:
        from ziro.core.agent_md import AgentDefinition, parse_agent_md
        from ziro.core.agent_profiles import subagent_profile
        from ziro.profiles.spec_profile import _slug

        for spec in self.specs:
            if _slug(spec.name) == agent_id:
                return self._spec_profile(spec)
        entry = self._entries.get(agent_id)
        if entry is None:
            ids = ", ".join(meta.agent_id for meta in self.catalog()) or "(none)"
            raise ValueError(f"Unknown subagent '{agent_id}'. Available: {ids}")
        meta, _, path, frontmatter, body = entry
        if path is not None:
            frontmatter, body = parse_agent_md(path)
            if meta.origin == "plugin":
                from ziro.plugins.discovery import expand_plugin_agent_body

                definition = AgentDefinition(frontmatter, expand_plugin_agent_body(agent_id, body), meta.source_id)
                return subagent_profile(agent_id, frontmatter, agent_md_path=path, definition=definition, origin=meta.origin)
            return subagent_profile(agent_id, frontmatter, agent_md_path=path, origin=meta.origin)
        definition = AgentDefinition(frontmatter, body, meta.source_id)
        return subagent_profile(agent_id, frontmatter, definition=definition, origin=meta.origin)

    def profiles(self, include_disabled: bool = True) -> list[ProfileLike]:
        # catalog() refreshes once: a refresh per profile re-scanned every plugin's skills each time (~14 s at
        # 65 profiles and 58 plugins on Windows)
        return [self._profile(meta.agent_id) for meta in self.catalog(include_disabled) if include_disabled or meta.enabled]

    def version(self) -> str:
        parts: list[str] = []
        for source in self.sources:
            try:
                parts.append(f"{source.id}={source.version()}")
            except Exception:
                parts.append(f"{source.id}=error")
        return hashlib.sha256("\n".join(parts).encode()).hexdigest()

    def diagnostics(self) -> list[Diagnostic]:
        self._refresh()
        return list(self._diagnostics)


_default_library: SubagentLibrary | None = None
_default_lock = threading.Lock()


def default_subagent_library() -> SubagentLibrary:
    global _default_library
    if _default_library is None:
        with _default_lock:
            if _default_library is None:
                from ziro.sources.defaults import ZiroDefaults

                _default_library = SubagentLibrary([ZiroDefaults()])
    return _default_library
