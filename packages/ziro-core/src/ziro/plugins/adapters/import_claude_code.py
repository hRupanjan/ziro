"""Import a Claude-Code plugin directory into the canonical Plugin model (F32).

Pure: filesystem read + parse only. No network, no graph, no surfacing.
"""

from __future__ import annotations

import json
from pathlib import Path

import yaml

from ziro.plugins.models import Grant, Plugin, PluginComponent, PluginSource


def _read_frontmatter(md_path: Path) -> tuple[dict, str]:
    """Parse leading `---` YAML frontmatter → (dict, body). Malformed → ({}, whole)."""
    try:
        text = md_path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return {}, ""
    if not text.startswith("---"):
        return {}, text.strip()
    end = text.find("\n---", 3)
    if end == -1:
        return {}, text.strip()
    try:
        fm = yaml.safe_load(text[3:end]) or {}
    except yaml.YAMLError:
        fm = {}
    body = text[end + 4 :].strip()
    return (fm if isinstance(fm, dict) else {}), body


def _skills(plugin_dir: Path) -> list[PluginComponent]:
    out: list[PluginComponent] = []
    skills_dir = plugin_dir / "skills"
    if not skills_dir.is_dir():
        return out
    for sk in sorted(skills_dir.glob("*/SKILL.md")):
        fm, body = _read_frontmatter(sk)
        name = str(fm.get("name") or sk.parent.name)
        out.append(PluginComponent(
            kind="skill", name=name, path=str(sk.relative_to(plugin_dir)),
            payload={"description": fm.get("description", ""), "body": body},
        ))
    return out


def _agents(plugin_dir: Path) -> list[PluginComponent]:
    out: list[PluginComponent] = []
    agents_dir = plugin_dir / "agents"
    if not agents_dir.is_dir():
        return out
    for ag in sorted(agents_dir.glob("*.md")):
        fm, body = _read_frontmatter(ag)
        name = str(fm.get("name") or ag.stem)
        out.append(PluginComponent(
            kind="agent", name=name, path=str(ag.relative_to(plugin_dir)),
            payload={"frontmatter": fm, "system_prompt": body},
        ))
    return out


def _commands(plugin_dir: Path) -> list[PluginComponent]:
    out: list[PluginComponent] = []
    cmd_dir = plugin_dir / "commands"
    if not cmd_dir.is_dir():
        return out
    for cm in sorted(cmd_dir.glob("*.md")):
        fm, body = _read_frontmatter(cm)
        # Claude-Code command templates run shell during expansion via two forms:
        # inline ``!`command``` (backtick-quoted, bang-prefixed) AND a fenced
        # ```` ```! … ``` ```` execution block (e.g. ralph-loop's setup-script call).
        # Either means invoking the command runs shell code — a shell_exec grant, so
        # it is filtered out of the prompt-macro ``#`` surface (ziro never executes the
        # block, so surfacing such a command would be hollow + misleading).
        runs_shell = "!`" in body or "```!" in body
        grants = [Grant(kind="shell_exec", detail="command uses !bash")] if runs_shell else []
        out.append(PluginComponent(
            kind="command", name=cm.stem, path=str(cm.relative_to(plugin_dir)),
            payload={"description": fm.get("description", ""), "template": body},
            grants=grants,
        ))
    return out


def _hooks(plugin_dir: Path) -> list[PluginComponent]:
    out: list[PluginComponent] = []
    hooks_json = plugin_dir / "hooks" / "hooks.json"
    if not hooks_json.is_file():
        return out
    try:
        data = json.loads(hooks_json.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return out
    if not isinstance(data, dict):
        return out
    hooks_field = data.get("hooks")
    if not isinstance(hooks_field, dict):
        return out
    for event, entries in hooks_field.items():
        if not isinstance(entries, list):
            continue
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            inner_hooks = entry.get("hooks", [])
            if not isinstance(inner_hooks, list):
                continue
            for h in inner_hooks:
                if not isinstance(h, dict):
                    continue
                cmd = h.get("command", "")
                cmd = cmd if isinstance(cmd, str) else ""
                grants = [Grant(kind="shell_exec", detail=cmd[:60])] if cmd else []
                out.append(PluginComponent(
                    kind="hook", name=f"{event}:{cmd[:20]}",
                    path=str(hooks_json.relative_to(plugin_dir)),
                    payload={"cc_event": event, "matcher": entry.get("matcher", "*"),
                             "command": cmd, "type": h.get("type", "command")},
                    grants=grants,
                ))
    return out


def _mcp_servers(plugin_dir: Path) -> list[PluginComponent]:
    out: list[PluginComponent] = []
    mcp_json = plugin_dir / ".mcp.json"
    if not mcp_json.is_file():
        return out
    try:
        data = json.loads(mcp_json.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return out
    if not isinstance(data, dict):
        return out
    servers = data.get("mcpServers")
    if not isinstance(servers, dict):
        return out
    for name, cfg in servers.items():
        if not isinstance(cfg, dict):
            cfg = {}
        grants = []
        if cfg.get("command"):
            args = cfg.get("args", [])
            if not isinstance(args, list):
                args = []
            spawn = " ".join([str(cfg["command"]), *(str(a) for a in args)])
            grants.append(Grant(kind="process_spawn", detail=spawn))
        out.append(PluginComponent(
            kind="mcp_server", name=name, path=".mcp.json",
            payload={"config": cfg}, grants=grants,
        ))
    return out


def import_claude_code(
    plugin_dir: Path, *, source: PluginSource | None = None, scope: str = "user"
) -> Plugin:
    """Parse a Claude-Code plugin directory into a canonical Plugin."""
    manifest_path = plugin_dir / ".claude-plugin" / "plugin.json"
    manifest: dict = {}
    if manifest_path.is_file():
        try:
            loaded = json.loads(manifest_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            loaded = {}
        manifest = loaded if isinstance(loaded, dict) else {}
    name = str(manifest.get("name") or plugin_dir.name)
    owner = "local"
    if source and source.kind == "git":
        parts = source.locator.rstrip("/").split("/")
        if len(parts) >= 2:
            owner = parts[-2]
    components = (
        _skills(plugin_dir) + _agents(plugin_dir) + _commands(plugin_dir)
        + _hooks(plugin_dir) + _mcp_servers(plugin_dir)
    )
    return Plugin(
        id=f"{owner}/{name}",
        name=name,
        version=str(manifest.get("version", "")),
        source=source,
        description=str(manifest.get("description", "")),
        author=str(manifest.get("author", "")),
        homepage=str(manifest.get("homepage", "")),
        components=components,
        scope=scope,  # type: ignore[arg-type]
    )
