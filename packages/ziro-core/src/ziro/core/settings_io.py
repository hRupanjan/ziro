"""Write-side + migration for the consolidated ``settings.yaml``.

``write_section`` is the single seam every config-mutation surface should route
through (so writes land in ``settings.yaml`` sections, not new split files).
``fold_agent_dir`` folds an agent's legacy split ``*.yaml`` files into one
``settings.yaml`` and backs the originals up, driving ``ziro migrate-config``.

Design: docs/superpowers/specs/2026-07-31-config-consolidation-design.md
"""
from __future__ import annotations

from pathlib import Path

import yaml

# Legacy per-agent filename → settings.yaml section key (file stem minus the
# ``_policy``/``_servers``/``_config`` suffixes). The inverse of the mapping the
# dual-read loaders use in AgentProfile._cfg.
SECTION_MAP: dict[str, str] = {
    "meta.yaml": "meta",
    "agent_config.yaml": "persona",
    "tool_policy.yaml": "tools",
    "mcp_servers.yaml": "mcp",
    "guardrails_policy.yaml": "guardrails",
    "compaction_policy.yaml": "compaction",
    "attachment_policy.yaml": "attachments",
    "hooks.yaml": "hooks",
    "permissions.yaml": "permissions",
    "modes_policy.yaml": "modes",
    "handoff_policy.yaml": "handoff",
    "memory_policy.yaml": "memory",
    "subagent_policy.yaml": "subagents",
    "webfetch_policy.yaml": "webfetch",
    "websearch_policy.yaml": "websearch",
    "clarify_policy.yaml": "clarify",
    "agents_md_policy.yaml": "agents_md",
    "fs_policy.yaml": "fs",
    "plugin_config.yaml": "plugins",
    "shell_policy.yaml": "shell",
    "voice_policy.yaml": "voice",
    "queue_policy.yaml": "queue",
}

_SETTINGS = "settings.yaml"


class _BlockDumper(yaml.SafeDumper):
    """Dump multi-line strings as readable block literals (``|``) instead of the
    default double-quoted ``\\n``-escaped one-liners."""


def _represent_str(dumper: yaml.SafeDumper, data: str):
    style = "|" if "\n" in data else None
    return dumper.represent_scalar("tag:yaml.org,2002:str", data, style=style)


_BlockDumper.add_representer(str, _represent_str)


def _dump(doc: dict) -> str:
    return yaml.dump(
        doc, Dumper=_BlockDumper, sort_keys=False, allow_unicode=True,
        default_flow_style=False, width=100,
    )


def read_settings(agent_dir: str | Path) -> dict:
    """Parse ``<agent_dir>/settings.yaml`` (or ``{}`` when absent/empty)."""
    path = Path(agent_dir) / _SETTINGS
    if not path.exists():
        return {}
    return yaml.safe_load(path.read_text(encoding="utf-8")) or {}


def write_section(agent_dir: str | Path, section: str, data: dict) -> None:
    """Set one ``settings.yaml`` section in ``agent_dir`` and rewrite the file,
    leaving the other sections untouched. The single write-seam for config
    mutation."""
    doc = read_settings(agent_dir)
    doc[section] = data
    d = Path(agent_dir)
    d.mkdir(parents=True, exist_ok=True)
    (d / _SETTINGS).write_text(
        _dump(doc), encoding="utf-8"
    )


def fold_agent_dir(
    agent_dir: str | Path, *, dry_run: bool = False, backup: bool = True
) -> list[str]:
    """Fold every legacy split file in ``agent_dir`` into its ``settings.yaml``
    section. Returns the folded section names (sorted). ``dry_run`` reports what
    would fold without writing. When writing, each folded file is renamed to
    ``<name>.migrated`` (``backup=True``) or deleted, so the dual-read no longer
    sees a competing split file."""
    d = Path(agent_dir)
    folded: dict[str, dict] = {}
    for filename, section in SECTION_MAP.items():
        path = d / filename
        if not path.exists():
            continue
        folded[section] = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    if not folded:
        return []
    if dry_run:
        return sorted(folded)
    doc = read_settings(d)
    doc.update(folded)  # folded split files win over any existing section
    (d / _SETTINGS).write_text(
        _dump(doc), encoding="utf-8"
    )
    for filename, section in SECTION_MAP.items():
        if section not in folded:
            continue
        path = d / filename
        if backup:
            path.rename(path.with_suffix(path.suffix + ".migrated"))
        else:
            path.unlink()
    return sorted(folded)
