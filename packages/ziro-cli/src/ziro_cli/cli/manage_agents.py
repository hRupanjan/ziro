"""Manage agents for the multi-agent system.

Every change goes to the user's own config layer (``~/.ziro/agents/<id>/settings.yaml``),
which overrides the bundled agents and survives an upgrade. ``agents/registry.yaml`` there
holds the ``default`` agent id. New agents are copied from an existing template agent (the
default agent unless ``--template`` is given).

Subagents are different: single-file ``.subagents/<id>.agent.md`` definitions
(spawn-only, never in the top-level picker), scaffolded with ``add-subagent``.

Usage (``ziro agents ...`` or ``manage-agents ...``):
    list
    add <agent_id> [--name NAME] [--description DESC] [--model M] [--template ID] [--no-copy]
    remove <agent_id>
    enable <agent_id>
    disable <agent_id>
    set-default <agent_id>
    set-model <agent_id> <model|none>
    set-provider <agent_id> <provider|none>
    sync-launch
    add-subagent <agent_id> [--name N] [--description D] [--model M] [--tools a,b] [--namespaces rag,memory] [--skills x,y]
    remove-subagent <agent_id>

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
    AgentProfile,
    all_agent_profiles,
    all_subagent_profiles,
    default_agent_id,
)
from ziro.core.paths import resolve_user_root
from ziro.core.resources import _deep_merge
from ziro.core.settings_io import SECTION_MAP, dump_config, read_settings, schema_for, write_section
from ziro.state.fileio import atomic_write_text


def _agents_root() -> Path:
    """The user layer's agents. Never the bundled ones: an upgrade replaces those."""
    return resolve_user_root() / "agents"


def _subagents_root() -> Path:
    return resolve_user_root() / ".subagents"


def _bad_id(agent_id: str) -> bool:
    """True (and says so) for an id that is not a plain folder name."""
    if agent_id and agent_id == Path(agent_id).name and "\\" not in agent_id and not agent_id.startswith((".", "_")):
        return False
    print(f"'{agent_id}' is not a valid agent id: use a plain name.", file=sys.stderr)
    return True


def _effective(agent_id: str) -> AgentProfile | None:
    return next((p for p in all_agent_profiles() if p.agent_id == agent_id), None)


def _read_manifest() -> dict:
    path = _agents_root() / "registry.yaml"
    return (yaml.safe_load(path.read_text(encoding="utf-8")) or {}) if path.exists() else {}


def _write_manifest(data: dict) -> None:
    path = _agents_root() / "registry.yaml"
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_text(path, dump_config(data, schema_for(path), allow_unicode=False))


def _autosync_launch() -> None:
    """Best-effort: keep the VS Code agent picker (launch.json) in sync after an
    agent change. Never fails the command — a missing/odd launch.json (or a non-VS
    Code setup) just leaves the dropdown untouched."""
    try:
        from ziro_cli.cli.launch_sync import sync_launch_inputs

        sync_launch_inputs(quiet=True)
    except Exception:  # noqa: BLE001 — agent management must not depend on VS Code files
        pass


def _set_meta(agent_id: str, key: str, value: str | bool | None) -> bool:
    """Set one ``meta`` key in the user layer; ``None`` clears a value a lower layer pins.
    False (and says why) when the agent is unknown or this project overrides the key."""
    if _effective(agent_id) is None:
        print(f"Agent '{agent_id}' not found.", file=sys.stderr)
        return False
    agent_dir = _agents_root() / agent_id
    legacy = agent_dir / "meta.yaml"  # settings.yaml's section replaces it, so carry it over
    old = read_settings(agent_dir).get("meta")
    if old is None and legacy.exists():
        old = yaml.safe_load(legacy.read_text(encoding="utf-8"))
    write_section(agent_dir, "meta", {**(old or {}), key: value})
    now = _effective(agent_id)
    if now is None or getattr(now, key) != value:
        print(f"Saved to {agent_dir / 'settings.yaml'}, but this project's .ziro/agents/{agent_id} "
              f"sets '{key}' itself, so it does not change here.", file=sys.stderr)
        return False
    return True


def _set_enabled(agent_id: str, enabled: bool) -> int:
    if not _set_meta(agent_id, "enabled", enabled):
        return 1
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


def _template_settings(template_id: str) -> dict:
    """The template's settings, bundled then user. A project's own changes are left out:
    copying them into the user layer would apply an untrusted project's rules everywhere."""
    doc: dict = {}
    for agent_dir in (AGENTS_DIR / template_id, _agents_root() / template_id):
        layer: dict = {}
        for filename, section in SECTION_MAP.items():
            path = agent_dir / filename
            if path.exists():
                layer[section] = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        doc = _deep_merge(doc, {**layer, **read_settings(agent_dir)})
    return doc


def cmd_add(args: argparse.Namespace) -> int:
    if _bad_id(args.agent_id):
        return 1
    if _effective(args.agent_id) is not None:
        print(f"Agent '{args.agent_id}' already exists.", file=sys.stderr)
        return 1
    template_id = args.template or default_agent_id()
    doc: dict = {} if args.no_copy else _template_settings(template_id)
    if not args.no_copy and not doc:
        print(f"Template agent '{template_id}' not found among the built-in agents and yours.", file=sys.stderr)
        return 1
    doc["meta"] = {
        **(doc.get("meta") or {}),
        "name": args.name or args.agent_id,
        "description": args.description or "",
        "enabled": True,
    }
    if args.model:
        doc["meta"]["model"] = args.model
    path = _agents_root() / args.agent_id / "settings.yaml"
    path.parent.mkdir(parents=True)
    atomic_write_text(path, dump_config(doc, schema_for(path)))
    _autosync_launch()  # the new agent appears in the VS Code picker
    origin = "with its meta section only" if args.no_copy else f"copied from '{template_id}'"
    print(f"Created agent '{args.agent_id}' (enabled), {origin}: {path}")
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
    if _bad_id(args.agent_id):
        return 1
    _subagents_root().mkdir(parents=True, exist_ok=True)
    md_path = _subagents_root() / f"{args.agent_id}.agent.md"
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
    if _bad_id(args.agent_id):
        return 1
    md_path = _subagents_root() / f"{args.agent_id}.agent.md"
    if not md_path.exists():
        print(f"Subagent '{args.agent_id}' not found.", file=sys.stderr)
        return 1
    md_path.unlink()
    print(f"Removed subagent '{args.agent_id}'.")
    return 0


def cmd_remove(args: argparse.Namespace) -> int:
    if _bad_id(args.agent_id):
        return 1
    agent_dir = _agents_root() / args.agent_id
    if not agent_dir.is_dir():
        hint = ("it is not one of yours. Turn it off with: ziro agents disable " + args.agent_id
                if _effective(args.agent_id) else "not found.")
        print(f"Agent '{args.agent_id}': {hint}", file=sys.stderr)
        return 1
    shutil.rmtree(agent_dir)
    print(f"Removed {agent_dir}.")
    if _effective(args.agent_id) is not None:
        print(f"Agent '{args.agent_id}' is back to its built-in or project settings.")
    else:
        manifest = _read_manifest()
        if manifest.pop("default", None) == args.agent_id:
            _write_manifest(manifest)
            print(f"Default agent reset to '{default_agent_id()}'.")
    _autosync_launch()  # the removed agent drops out of the VS Code picker
    return 0


def cmd_enable(args: argparse.Namespace) -> int:
    return _set_enabled(args.agent_id, True)


def cmd_disable(args: argparse.Namespace) -> int:
    return _set_enabled(args.agent_id, False)


def _cleared(value: str) -> bool:
    return not value or value.lower() in ("none", "null", "default")


def cmd_set_model(args: argparse.Namespace) -> int:
    model = None if _cleared(args.model) else args.model
    if not _set_meta(args.agent_id, "model", model):
        return 1
    print(f"Agent '{args.agent_id}' " + (f"model set to '{model}'." if model else "now uses its provider's default model."))
    return 0


def cmd_set_provider(args: argparse.Namespace) -> int:
    provider = None if _cleared(args.provider) else args.provider
    if not _set_meta(args.agent_id, "provider", provider):
        return 1
    print(f"Agent '{args.agent_id}' " + (f"provider set to '{provider}'." if provider else "now uses the default provider."))
    return 0


def cmd_set_default(args: argparse.Namespace) -> int:
    ids = {p.agent_id for p in all_agent_profiles()}
    if args.agent_id not in ids:
        print(
            f"Agent '{args.agent_id}' not found. Available: {', '.join(sorted(ids))}",
            file=sys.stderr,
        )
        return 1
    _write_manifest({**_read_manifest(), "default": args.agent_id})
    _autosync_launch()  # the picker's pre-selected default tracks the manifest
    if default_agent_id() != args.agent_id:
        print("Saved, but this project's .ziro/agents/registry.yaml sets its own default agent.", file=sys.stderr)
        return 1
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
        help="Model id for this agent (omit to keep the template's).",
    )
    p_add.add_argument(
        "--template",
        default=None,
        help="Agent id to copy settings from (default: the manifest default agent).",
    )
    p_add.add_argument(
        "--no-copy",
        action="store_true",
        help="Create with a meta section only.",
    )
    p_add.set_defaults(func=cmd_add)

    p_rm = sub.add_parser("remove", help="Delete one of your agents, or your changes to a built-in one")
    p_rm.add_argument("agent_id")
    p_rm.set_defaults(func=cmd_remove)

    p_addsub = sub.add_parser(
        "add-subagent", help="Scaffold a single-file subagent (.subagents/<id>.agent.md)"
    )
    p_addsub.add_argument("agent_id")
    p_addsub.add_argument("--name", default=None)
    p_addsub.add_argument("--description", default=None)
    p_addsub.add_argument(
        "--model", default=None, help="Model id (omit to use the provider's default)."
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
    p_model.add_argument("model", help="Model id, or 'none' to clear the override")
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
