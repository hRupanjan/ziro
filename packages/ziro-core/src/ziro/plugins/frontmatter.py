"""The canonical plugin frontmatter names, implemented by ``ziro.skills.frontmatter``."""

from __future__ import annotations

from pathlib import Path
from typing import cast

from loguru import logger

from ziro.plugins.models import Grant, GrantKind, Plugin, PluginComponent
from ziro.plugins.tool_map import cc_to_ziro

from ziro.skills.frontmatter import (
    CC_COLORS,
    MIN_COMPACT_WINDOW,
    OPEN_STANDARD_NAME,
    UNSUPPORTED_AGENT_KEYS,
    AgentFrontmatter,
    ShellKind,
    SkillFrontmatter,
    _substitute,
    parse_agent_frontmatter,
    parse_skill_frontmatter,
    read_frontmatter,
    split_args,
    split_frontmatter,
    substitute_arguments,
    tool_list,
    validate_open_standard,
)


def _grant(component: PluginComponent, kind: str, detail: str) -> None:
    if detail and not any(grant.kind == kind and grant.detail == detail for grant in component.grants):
        component.grants.append(Grant(kind=cast(GrantKind, kind), detail=detail))


def _grant_hooks(component: PluginComponent, hooks: dict[str, list[dict[str, object]]]) -> None:
    """Frontmatter hooks spawn processes at runtime, so each handler is a grant like a component hook."""
    for entries in hooks.values():
        for entry in entries:
            handlers = entry.get("hooks")
            for handler in handlers if isinstance(handlers, list) else []:
                if not isinstance(handler, dict):
                    continue
                kind = handler.get("type", "command")
                command = handler.get("command")
                if kind == "http":
                    _grant(component, "network", str(handler.get("url", ""))[:60] or "http hook")
                else:
                    _grant(component, "shell_exec", (command if isinstance(command, str) else "")[:60] or f"{kind} hook")


def _frontmatter(component: PluginComponent, plugin_dir: Path) -> tuple[dict[str, object], str]:
    existing = component.payload.get("frontmatter")
    if isinstance(existing, dict):
        return existing, ""
    path = plugin_dir / component.path
    try:
        inside = path.resolve().is_relative_to(plugin_dir.resolve())
        if not inside or path.suffix != ".md" or not path.is_file():
            return {}, ""
        return read_frontmatter(path)
    except (OSError, ValueError, RuntimeError):
        return {}, ""


def apply_frontmatter(plugin: Plugin, plugin_dir: Path) -> None:
    """Apply plugin skill, command and agent frontmatter after component discovery."""
    for component in plugin.components:
        if component.kind not in ("skill", "command", "agent"):
            continue
        try:
            raw, body = _frontmatter(component, plugin_dir)
            if component.kind == "agent":
                parsed = parse_agent_frontmatter(raw)
                mapped = cc_to_ziro(parsed.tools or ())
                if parsed.tools is not None and mapped:
                    _grant(component, "permission_widen", f"agent {component.name} uses tools: {', '.join(mapped)}")
                elif parsed.tools is None:
                    _grant(component, "permission_widen", f"agent {component.name} inherits the parent's tools")
                if "shell:run_shell" in mapped or parsed.tools is None:
                    _grant(
                        component,
                        "permission_widen",
                        f"agent {component.name} can use shell under the parent's rules when plugin_config.yaml agent_shell lists this plugin",
                    )
                if raw.get("autoCompactWindow") is not None and parsed.auto_compact_window is None:
                    note = f'agent "{component.name}": "autoCompactWindow" must be a number of at least {MIN_COMPACT_WINDOW} and is ignored'
                    if note not in plugin.import_errors:
                        plugin.import_errors.append(note)
                for key in parsed.unsupported:
                    note = f'agent "{component.name}": "{key}" is not supported in Ziro'
                    if note not in plugin.import_errors:
                        plugin.import_errors.append(note)
                continue

            if not raw:
                payload = {
                    key: value
                    for key, value in {
                        "description": component.payload.get("description"),
                        "argument-hint": component.payload.get("argument_hint"),
                        "model": component.payload.get("model"),
                        "allowed-tools": component.payload.get("allowed_tools"),
                    }.items()
                    if value
                }
                raw = payload
            component.payload["frontmatter"] = raw
            skill_fm = parse_skill_frontmatter(raw)
            component.payload["hooks"] = skill_fm.hooks
            _grant_hooks(component, skill_fm.hooks)
            if skill_fm.allowed_tools:
                _grant(component, "permission_widen", f"allowed-tools: {', '.join(skill_fm.allowed_tools)}")
            if component.kind == "skill":
                text = body or str(component.payload.get("body", ""))
                if "!`" in text or "```!" in text:
                    _grant(component, "shell_exec", "skill uses !bash")
                if skill_fm.paths:
                    note = f'skill "{component.name}": "paths" is ignored (Ziro has no file-activity signal)'
                    if note not in plugin.import_errors:
                        plugin.import_errors.append(note)
        except Exception:  # noqa: BLE001 - never raise from import; the exception text could carry file content
            logger.warning("plugin frontmatter post-step failed for {} {}", component.kind, component.name)

__all__ = [
    "CC_COLORS", "OPEN_STANDARD_NAME", "UNSUPPORTED_AGENT_KEYS", "AgentFrontmatter", "ShellKind",
    "SkillFrontmatter", "_substitute", "parse_agent_frontmatter", "parse_skill_frontmatter",
    "read_frontmatter", "split_args", "split_frontmatter", "substitute_arguments", "tool_list",
    "validate_open_standard", "apply_frontmatter",
]
