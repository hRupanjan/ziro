"""Manage agents for the multi-agent system.

Agents are folders under ``agents/``; each carries its own config set and an
``enabled`` flag in ``meta.yaml`` (per-agent plug-and-play). ``agents/registry.yaml``
holds only the ``default`` agent id. This CLI scaffolds, lists, removes, and
toggles individual agents — no code changes required. New agents are seeded from
an existing template agent (the default agent unless ``--template`` is given).

Subagents are different: single-file ``.subagents/<id>.agent.md`` definitions
(spawn-only, never in the top-level picker), scaffolded with ``add-subagent``.

Usage:
    python -m ziro_cli.cli.manage_agents list
    python -m ziro_cli.cli.manage_agents add <agent_id> [--name NAME] [--description DESC] [--template ID] [--no-copy]
    python -m ziro_cli.cli.manage_agents remove <agent_id>
    python -m ziro_cli.cli.manage_agents enable <agent_id>
    python -m ziro_cli.cli.manage_agents disable <agent_id>
    python -m ziro_cli.cli.manage_agents set-default <agent_id>
    python -m ziro_cli.cli.manage_agents sync-launch
    python -m ziro_cli.cli.manage_agents add-subagent <agent_id> [--name N] [--description D] [--model M] [--tools a,b] [--namespaces rag,memory] [--skills x,y]
    python -m ziro_cli.cli.manage_agents remove-subagent <agent_id>

The VS Code agent picker in ``.vscode/launch.json`` is kept in sync automatically
on add/remove/enable/disable/set-default; ``sync-launch`` regenerates it on demand
(e.g. after hand-editing agent folders).
"""

from __future__ import annotations

import argparse
import shutil
import sys
from pathlib import Path

import yaml

from ziro.core.agent_profiles import (
    AGENTS_DIR,
    MANIFEST,
    SUBAGENTS_DIR,
    all_agent_profiles,
    all_subagent_profiles,
    default_agent_id,
)
from ziro.core.settings_io import dump_config, schema_for

_CONFIG_FILES = (
    "agent_config.yaml",
    "tool_policy.yaml",
    "mcp_servers.yaml",
    "guardrails_policy.yaml",
    "memory_policy.yaml",
)


def _read_manifest() -> dict:
    if not MANIFEST.exists():
        return {"default": "default"}
    with MANIFEST.open() as f:
        return yaml.safe_load(f) or {}


def _write_manifest(data: dict) -> None:
    AGENTS_DIR.mkdir(exist_ok=True)
    MANIFEST.write_text(dump_config(data, schema_for(MANIFEST), allow_unicode=False), encoding="utf-8")


def _autosync_launch() -> None:
    """Best-effort: keep the VS Code agent picker (launch.json) in sync after an
    agent change. Never fails the command — a missing/odd launch.json (or a non-VS
    Code setup) just leaves the dropdown untouched."""
    try:
        from ziro_cli.cli.launch_sync import sync_launch_inputs

        sync_launch_inputs(quiet=True)
    except Exception:  # noqa: BLE001 — agent management must not depend on VS Code files
        pass


def _read_meta(agent_dir: Path) -> dict:
    meta_path = agent_dir / "meta.yaml"
    if meta_path.exists():
        with meta_path.open() as f:
            return yaml.safe_load(f) or {}
    return {}


def _write_meta(agent_dir: Path, meta: dict) -> None:
    path = agent_dir / "meta.yaml"
    path.write_text(dump_config(meta, schema_for(path), allow_unicode=False), encoding="utf-8")


def _set_enabled(agent_id: str, enabled: bool) -> int:
    agent_dir = AGENTS_DIR / agent_id
    if not agent_dir.exists():
        print(f"Agent '{agent_id}' not found.", file=sys.stderr)
        return 1
    meta = _read_meta(agent_dir)
    meta.setdefault("name", agent_id)
    meta["enabled"] = enabled
    _write_meta(agent_dir, meta)
    _autosync_launch()  # enable/disable changes which agents the picker offers
    print(f"Agent '{agent_id}' is now {'ON' if enabled else 'OFF'}.")
    return 0


def cmd_sync_launch(_args: argparse.Namespace) -> int:
    """Regenerate the VS Code agent picker (.vscode/launch.json) from the folders."""
    from ziro_cli.cli.launch_sync import sync_launch_inputs

    sync_launch_inputs()
    return 0


def cmd_list(_args: argparse.Namespace) -> int:
    default_id = default_agent_id()
    print(f"Default agent: {default_id}\n")
    print("Agents:")
    for profile in all_agent_profiles():
        state = "ON " if profile.enabled else "OFF"
        marker = " (default)" if profile.agent_id == default_id else ""
        src = "root config" if profile.config_dir is None else str(profile.config_dir)
        desc = f" - {profile.description}" if profile.description else ""
        model = profile.model or "env default"
        print(f"  [{state}] {profile.agent_id}: {profile.name}{marker}{desc}")
        print(f"          model: {model}  |  source: {src}")

    subagents = all_subagent_profiles()
    if subagents:
        print("\nSubagents (spawn-only, .subagents/*.agent.md):")
        for profile in subagents:
            state = "ON " if profile.enabled else "OFF"
            desc = f" - {profile.description}" if profile.description else ""
            scope = f"  |  skills: {', '.join(profile.skills)}" if profile.skills else ""
            print(f"  [{state}] {profile.agent_id}: {profile.name}{desc}{scope}")
    return 0


def cmd_add(args: argparse.Namespace) -> int:
    agent_dir = AGENTS_DIR / args.agent_id
    if agent_dir.exists():
        print(f"Agent '{args.agent_id}' already exists at {agent_dir}", file=sys.stderr)
        return 1
    agent_dir.mkdir(parents=True)

    meta = {
        "name": args.name or args.agent_id,
        "description": args.description or "",
        "enabled": True,
    }
    if args.model:
        meta["model"] = args.model
    _write_meta(agent_dir, meta)
    _autosync_launch()  # the new agent appears in the VS Code picker

    # Seed config files from a template agent (default: the manifest's default
    # agent), so a new agent starts as a working copy it can then customize.
    template_id = args.template or default_agent_id()
    template_dir = AGENTS_DIR / template_id
    if not args.no_copy:
        if not template_dir.exists():
            print(
                f"Template agent '{template_id}' not found; created '{args.agent_id}' "
                f"with meta.yaml only. Add config files manually: "
                + ", ".join(_CONFIG_FILES)
            )
            return 0
        for filename in _CONFIG_FILES:
            src = template_dir / filename
            if src.exists():
                shutil.copy(src, agent_dir / filename)
        print(f"Created agent '{args.agent_id}' (enabled), seeded from '{template_id}'.")
    else:
        print(
            f"Created agent '{args.agent_id}' (enabled) with meta.yaml only.\n"
            "Add any of these config files to the folder: " + ", ".join(_CONFIG_FILES)
        )
    return 0


def _csv(value: str | None) -> list[str]:
    """Split a comma-separated CLI value into a clean list (``None`` → ``[]``)."""
    if not value:
        return []
    return [item.strip() for item in value.split(",") if item.strip()]


def cmd_add_subagent(args: argparse.Namespace) -> int:
    """Scaffold a single-file subagent: ``.subagents/<id>.agent.md``.

    Subagents are spawn-only (never in the top-level picker) and self-contained —
    persona in the body, metadata + allowed tools/namespaces + scoped skills in the
    frontmatter. All other policies fall back to library defaults.
    """
    SUBAGENTS_DIR.mkdir(parents=True, exist_ok=True)
    md_path = SUBAGENTS_DIR / f"{args.agent_id}.agent.md"
    if md_path.exists():
        print(f"Subagent '{args.agent_id}' already exists at {md_path}", file=sys.stderr)
        return 1

    name = args.name or args.agent_id
    tools = _csv(args.tools) or [
        "rag:search_rag",
        "rag:search_skills",
        "rag:load_skill_ref",
        "memory:save_memory",
    ]
    frontmatter: dict = {
        "name": name,
        "description": args.description or "",
        "enabled": True,
        "model": args.model or None,
        "tools": tools,
    }
    namespaces = _csv(args.namespaces)
    if namespaces:
        frontmatter["namespaces"] = namespaces
    frontmatter["skills"] = _csv(args.skills)
    frontmatter["soul"] = f"A focused {name} subagent."

    body = (
        f"You are {name}, a focused subagent.\n\n"
        "Describe the job here: this Markdown body becomes the system prompt. You "
        "run in ISOLATION: everything you need is in the task handed to you.\n\n"
        "- Consult your scoped skills (search_skills) before non-trivial work.\n"
        "- Be concise; lead with the answer.\n"
        "- End your reply with a line beginning `HANDOFF:` containing the result the "
        "parent should receive.\n"
    )

    fm_text = yaml.safe_dump(frontmatter, sort_keys=False).rstrip()
    md_path.write_text(f"---\n{fm_text}\n---\n{body}", encoding="utf-8")
    print(f"Created subagent '{args.agent_id}' at {md_path}.")
    print("Edit the frontmatter (tools/namespaces/skills) and persona body to taste.")
    return 0


def cmd_remove_subagent(args: argparse.Namespace) -> int:
    md_path = SUBAGENTS_DIR / f"{args.agent_id}.agent.md"
    if not md_path.exists():
        print(f"Subagent '{args.agent_id}' not found.", file=sys.stderr)
        return 1
    md_path.unlink()
    print(f"Removed subagent '{args.agent_id}'.")
    return 0


def cmd_remove(args: argparse.Namespace) -> int:
    agent_dir = AGENTS_DIR / args.agent_id
    if not agent_dir.exists():
        print(f"Agent '{args.agent_id}' not found.", file=sys.stderr)
        return 1
    shutil.rmtree(agent_dir)
    print(f"Removed agent '{args.agent_id}'.")
    manifest = _read_manifest()
    if manifest.get("default") == args.agent_id:
        manifest["default"] = "default"
        _write_manifest(manifest)
        print("Default agent reset to 'default'.")
    _autosync_launch()  # the removed agent drops out of the VS Code picker
    return 0


def cmd_enable(args: argparse.Namespace) -> int:
    return _set_enabled(args.agent_id, True)


def cmd_disable(args: argparse.Namespace) -> int:
    return _set_enabled(args.agent_id, False)


def cmd_set_model(args: argparse.Namespace) -> int:
    agent_dir = AGENTS_DIR / args.agent_id
    if not agent_dir.exists():
        print(f"Agent '{args.agent_id}' not found.", file=sys.stderr)
        return 1
    meta = _read_meta(agent_dir)
    meta.setdefault("name", args.agent_id)
    # An empty/"none" value clears the override so the agent uses the env default.
    if not args.model or args.model.lower() in ("none", "null", "default"):
        meta.pop("model", None)
        _write_meta(agent_dir, meta)
        print(f"Agent '{args.agent_id}' now uses the OPENROUTER_MODEL env default.")
    else:
        meta["model"] = args.model
        _write_meta(agent_dir, meta)
        print(f"Agent '{args.agent_id}' model set to '{args.model}'.")
    return 0


def cmd_set_provider(args: argparse.Namespace) -> int:
    agent_dir = AGENTS_DIR / args.agent_id
    if not agent_dir.exists():
        print(f"Agent '{args.agent_id}' not found.", file=sys.stderr)
        return 1
    meta = _read_meta(agent_dir)
    meta.setdefault("name", args.agent_id)
    # An empty/"none" value clears the override so the agent uses the default provider.
    if not args.provider or args.provider.lower() in ("none", "null", "default"):
        meta.pop("provider", None)
        _write_meta(agent_dir, meta)
        print(f"Agent '{args.agent_id}' now uses the default provider (openrouter).")
    else:
        meta["provider"] = args.provider
        _write_meta(agent_dir, meta)
        print(f"Agent '{args.agent_id}' provider set to '{args.provider}'.")
    return 0


def cmd_set_default(args: argparse.Namespace) -> int:
    ids = {p.agent_id for p in all_agent_profiles()}
    if args.agent_id not in ids:
        print(
            f"Agent '{args.agent_id}' not found. Available: {', '.join(sorted(ids))}",
            file=sys.stderr,
        )
        return 1
    manifest = _read_manifest()
    manifest["default"] = args.agent_id
    _write_manifest(manifest)
    _autosync_launch()  # the picker's pre-selected default tracks the manifest
    print(f"Default agent set to '{args.agent_id}'.")
    return 0


def main() -> None:
    parser = argparse.ArgumentParser(description="Manage Ziro multi-agent profiles")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("list", help="List agents and their on/off state").set_defaults(func=cmd_list)

    p_add = sub.add_parser("add", help="Scaffold a new agent folder")
    p_add.add_argument("agent_id")
    p_add.add_argument("--name", default=None)
    p_add.add_argument("--description", default=None)
    p_add.add_argument(
        "--model",
        default=None,
        help="OpenRouter model id for this agent (omit to use the env default).",
    )
    p_add.add_argument(
        "--template",
        default=None,
        help="Agent id to copy config files from (default: the manifest default agent).",
    )
    p_add.add_argument(
        "--no-copy",
        action="store_true",
        help="Create with meta.yaml only; add config files manually.",
    )
    p_add.set_defaults(func=cmd_add)

    p_rm = sub.add_parser("remove", help="Delete an agent folder")
    p_rm.add_argument("agent_id")
    p_rm.set_defaults(func=cmd_remove)

    p_addsub = sub.add_parser(
        "add-subagent", help="Scaffold a single-file subagent (.subagents/<id>.agent.md)"
    )
    p_addsub.add_argument("agent_id")
    p_addsub.add_argument("--name", default=None)
    p_addsub.add_argument("--description", default=None)
    p_addsub.add_argument(
        "--model", default=None, help="OpenRouter model id (omit to use the env default)."
    )
    p_addsub.add_argument(
        "--tools", default=None,
        help="Comma-separated qualified tool names (default: rag + memory:save_memory).",
    )
    p_addsub.add_argument(
        "--namespaces", default=None,
        help="Comma-separated namespaces to allow whole (expanded to all their tools).",
    )
    p_addsub.add_argument(
        "--skills", default=None,
        help="Comma-separated skill names to scope this subagent to (default: none).",
    )
    p_addsub.set_defaults(func=cmd_add_subagent)

    p_rmsub = sub.add_parser("remove-subagent", help="Delete a .subagents/<id>.agent.md")
    p_rmsub.add_argument("agent_id")
    p_rmsub.set_defaults(func=cmd_remove_subagent)

    p_en = sub.add_parser("enable", help="Turn an agent ON")
    p_en.add_argument("agent_id")
    p_en.set_defaults(func=cmd_enable)

    p_dis = sub.add_parser("disable", help="Turn an agent OFF")
    p_dis.add_argument("agent_id")
    p_dis.set_defaults(func=cmd_disable)

    p_def = sub.add_parser("set-default", help="Set the default agent id")
    p_def.add_argument("agent_id")
    p_def.set_defaults(func=cmd_set_default)

    p_model = sub.add_parser("set-model", help="Set (or clear) an agent's model")
    p_model.add_argument("agent_id")
    p_model.add_argument("model", help="OpenRouter model id, or 'none' to clear the override")
    p_model.set_defaults(func=cmd_set_model)

    p_provider = sub.add_parser("set-provider", help="Set (or clear) an agent's LLM provider")
    p_provider.add_argument("agent_id")
    p_provider.add_argument(
        "provider",
        help="LLM provider id (e.g. 'openrouter'), or 'none' to clear the override",
    )
    p_provider.set_defaults(func=cmd_set_provider)

    sub.add_parser(
        "sync-launch",
        help="Regenerate the VS Code agent picker (.vscode/launch.json) from the folders",
    ).set_defaults(func=cmd_sync_launch)

    args = parser.parse_args()
    sys.exit(args.func(args))


if __name__ == "__main__":
    main()
