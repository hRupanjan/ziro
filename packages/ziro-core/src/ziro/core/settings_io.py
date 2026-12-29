"""Write-side + migration for the consolidated ``settings.yaml``.

``write_section`` is the single seam every config-mutation surface should route
through (so writes land in ``settings.yaml`` sections, not new split files).
``fold_agent_dir`` folds an agent's legacy split ``*.yaml`` files into one
``settings.yaml`` and backs the originals up, driving ``ziro migrate-config``.

Design: docs/superpowers/specs/2026-07-31-config-consolidation-design.md
"""
from __future__ import annotations

import hashlib
from pathlib import Path

import yaml

from ziro.schemas.finalize import schema_url
from ziro.state.fileio import atomic_write_text, file_lock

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
    "system_info_policy.yaml": "system_info",
    "agents_md_policy.yaml": "agents_md",
    "fs_policy.yaml": "fs",
    "plugin_config.yaml": "plugins",
    "sandbox_policy.yaml": "sandbox",
    "shell_policy.yaml": "shell",
    "voice_policy.yaml": "voice",
    "queue_policy.yaml": "queue",
    "code_policy.yaml": "code",
}

_SETTINGS = "settings.yaml"

# yaml-language-server reads this comment to find a file's schema. yaml.dump
# drops comments, so every config writer goes through dump_config to put it back.
MODELINE_PREFIX = "# yaml-language-server: $schema="


class _BlockDumper(yaml.SafeDumper):
    """Dump multi-line strings as readable block literals (``|``) instead of the
    default double-quoted ``\\n``-escaped one-liners."""


def _represent_str(dumper: yaml.SafeDumper, data: str):
    style = "|" if "\n" in data else None
    return dumper.represent_scalar("tag:yaml.org,2002:str", data, style=style)


_BlockDumper.add_representer(str, _represent_str)


def schema_for(path: Path) -> str | None:
    """The published schema for a config file, named as under the schema version
    directory (``agent-settings``, ``sections/shell``), or ``None`` for a file
    with no schema. Decided by file name; a ``settings.yaml`` directly inside an
    ``agents/<id>/`` directory is per-agent, any other is a layer's."""
    name = path.name
    if name == _SETTINGS:
        return "agent-settings" if path.parent.parent.name == "agents" else "layer-settings"
    if name == "registry.yaml":
        return "registry"
    if name == "flavour.yaml":
        return "flavour"
    section = SECTION_MAP.get(name)
    return f"sections/{section}" if section else None


def dump_config(
    doc: dict, schema: str | None, *, note: str | None = None, allow_unicode: bool = True
) -> str:
    """Text for a config YAML file: the schema modeline (when ``schema`` is set),
    a ``# note`` line (when set), then block-style YAML. ``allow_unicode=False``
    escapes non-ASCII, for files whose readers do not open them as UTF-8."""
    head = f"{MODELINE_PREFIX}{schema_url(schema)}\n" if schema is not None else ""
    if note:
        head += f"# {note}\n"
    return head + yaml.dump(
        doc, Dumper=_BlockDumper, sort_keys=False, allow_unicode=allow_unicode,
        default_flow_style=False, width=100,
    )


def read_settings(agent_dir: str | Path) -> dict:
    """Parse ``<agent_dir>/settings.yaml`` (or ``{}`` when absent/empty)."""
    path = Path(agent_dir) / _SETTINGS
    if not path.exists():
        return {}
    return yaml.safe_load(path.read_text(encoding="utf-8")) or {}


def settings_lock_path(path: Path) -> Path:
    """Where the lock file of a ``settings.yaml`` write lives.

    NOT next to the file it protects: a project's ``.ziro`` tree is HASHED
    (the project's trust record), so a ``settings.yaml.lock`` written into it
    would change the hash and silently revoke the project's trust. The lock
    therefore lives in the user root, keyed by the path it protects.

    The lock file holds no content (one byte), so nothing can be hidden in it
    and no loader ever reads it."""
    from ziro.core.paths import resolve_user_root

    digest = hashlib.sha256(str(Path(path).resolve()).encode("utf-8")).hexdigest()[:16]
    return resolve_user_root() / "locks" / f"{Path(path).name}.{digest}.lock"


def write_section(agent_dir: str | Path, section: str, data: dict) -> None:
    """Set one ``settings.yaml`` section in ``agent_dir`` and rewrite the file,
    leaving the other sections untouched. The single write-seam for config
    mutation. The file is rewritten through dump_config, so its schema modeline
    is kept, and it is written ATOMICALLY under the file lock (the same
    helpers the UI prefs use), so a config file (the ``plugins`` section's
    ``monitor_wake`` opt-in among them) is never half-written and two writers
    never lose a record.

    The read, the merge and the write all happen UNDER the lock, so two
    writers can never lose each other's section."""
    d = Path(agent_dir)
    d.mkdir(parents=True, exist_ok=True)
    path = d / _SETTINGS
    with file_lock(path, lock_path=settings_lock_path(path)):
        doc = read_settings(d)
        doc[section] = data
        _write_settings(path, doc)


def _write_settings(path: Path, doc: dict) -> None:
    """Write a settings.yaml atomically (the caller holds the lock).

    The write goes to a temp file in the same directory and is then renamed
    (``os.replace``), so a crash mid-write can never leave a truncated config.

    The lock file lives OUTSIDE the tree it protects (see
    ``settings_lock_path``): a lock file inside a hashed project tree would
    change its hash and revoke the project's trust."""
    text = dump_config(doc, "agent-settings")
    atomic_write_text(path, text)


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
    path = d / _SETTINGS
    # The read, the merge and the write happen under the lock, so a concurrent
    # writer cannot lose a section.
    with file_lock(path, lock_path=settings_lock_path(path)):
        doc = read_settings(d)
        doc.update(folded)  # folded split files win over any existing section
        _write_settings(path, doc)
    for filename, section in SECTION_MAP.items():
        if section not in folded:
            continue
        path = d / filename
        if backup:
            path.rename(path.with_suffix(path.suffix + ".migrated"))
        else:
            path.unlink()
    return sorted(folded)
