"""The ``#`` palette entries for plugin skills and commands, and their rendering.

Pure and import-light: no UI, no shell runs here. ``render_invocable`` turns a body
into text plus the shell commands a trusted plugin may run; the front end runs them
(``shell_blocks``) and calls ``fill_shell_outputs``. Shell blocks are split out of
the body BEFORE arguments are substituted, so argument text can never become one.
"""

from __future__ import annotations

import re
import shlex
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from loguru import logger

from ziro.plugins.model_map import cc_effort_to_ziro, cc_model_to_token
from ziro.plugins.models import Plugin, PluginComponent
from ziro.plugins.text import printable_ascii
from ziro.plugins.tool_map import cc_to_ziro
from ziro.plugins.user_config import markdown_values
from ziro.plugins.vars import expand_plugin_vars
from ziro.skills.frontmatter import (
    ShellKind,
    SkillFrontmatter,
    _substitute,
    inside_quote,
    parse_agent_frontmatter,
    parse_skill_frontmatter,
    split_args,
)

_BLOCK = re.compile(r"```!(.*?)```|!`([^`]*)`", re.DOTALL)
_VARS = re.compile(
    r"\$\{(CLAUDE_(?:PLUGIN_ROOT|PLUGIN_DATA|PROJECT_DIR|SKILL_DIR|SESSION_ID|EFFORT)|user_config\.[A-Za-z_][A-Za-z0-9_]*)\}")
_MARKER_CHAR = "\x01"
_MARKERS = re.compile(f"{_MARKER_CHAR}ZIRO_SHELL_(\\d+){_MARKER_CHAR}")
_SAFE_NAME = re.compile(r"[a-z0-9][a-z0-9_.:-]*")  # what a user can type after `#`
_ESCAPED_DOLLAR = "\x00"  # stands in for `\$` while variables and blocks are processed
_SHELL_AGENT_LINE = (
    "shell follows Ziro's subagent rules (parent rights, spawn ceiling, the child's own permission policy) "
    "and can be denied where Claude Code allows it; list the plugin in plugin_config.yaml agent_shell "
    "to use the parent's shell rules"
)


@dataclass(frozen=True)
class PluginInvocable:
    name: str
    kind: Literal["skill", "command"]
    plugin_id: str
    plugin_root: Path
    body: str
    frontmatter: SkillFrontmatter
    description: str
    argument_hint: str
    skill_dir: Path | None
    trust_entry: dict[str, object] | None = None


@dataclass(frozen=True)
class RenderedInvocable:
    text: str
    commands: tuple[str, ...] = ()
    shell: ShellKind = "bash"
    notes: tuple[str, ...] = ()


@dataclass(frozen=True)
class PendingMacro:
    invocable: PluginInvocable
    args: str
    rendered: RenderedInvocable


def shell_marker(i: int) -> str:
    return f"{_MARKER_CHAR}ZIRO_SHELL_{i}{_MARKER_CHAR}"


def has_shell_blocks(text: str) -> bool:
    return _BLOCK.search(text) is not None


def _segment(plugin_id: str) -> str:
    return plugin_id.rsplit("/", 1)[-1]


def _frontmatter(comp: PluginComponent) -> SkillFrontmatter:
    raw = comp.payload.get("frontmatter")
    return parse_skill_frontmatter(raw if isinstance(raw, dict) else {})


def _unprefixed(name: str, seg: str) -> str:
    return printable_ascii(name if name.lower().startswith(f"{seg.lower()}:") else f"{seg}:{name}")


def plugin_invocables() -> list[PluginInvocable]:
    from ziro.plugins import discovery

    out: list[PluginInvocable] = []
    for plugin in discovery._surface_plugins():
        root = discovery._plugin_dir(plugin)
        if root is None:
            continue
        seg = _segment(plugin.id)
        taken: set[str] = set()
        for kind in ("skill", "command"):
            for comp in plugin.components:
                if comp.kind != kind:
                    continue
                try:
                    fm = _frontmatter(comp)
                    if kind == "skill":
                        name = _unprefixed(fm.name or comp.name, seg).lower()
                        body = str(comp.payload.get("body") or "")
                        skill_dir: Path | None = root / Path(comp.path).parent
                    else:
                        head, sep, _ = comp.name.rpartition(":")
                        local = f"{head}{sep}{fm.name}" if fm.name else comp.name
                        name = _unprefixed(local, seg).lower()
                        body = str(comp.payload.get("template") or "")
                        skill_dir = None
                    if not fm.user_invocable or not _SAFE_NAME.fullmatch(name):
                        continue
                    if name in taken:
                        note = f'command "{name}" is shadowed by a skill of the same name'
                        if kind == "command" and note not in plugin.import_errors:
                            plugin.import_errors.append(note)
                        continue
                    taken.add(name)
                    out.append(PluginInvocable(
                        name=name, kind=kind, plugin_id=plugin.id, plugin_root=root, body=body, frontmatter=fm,
                        description=printable_ascii(fm.description or str(comp.payload.get("description") or "")),
                        argument_hint=printable_ascii(fm.argument_hint), skill_dir=skill_dir,
                        trust_entry=plugin.trust_entry,
                    ))
                except Exception:  # noqa: BLE001 - one bad component must not empty the palette
                    logger.debug("plugin invocable skipped {} {}", comp.kind, printable_ascii(comp.name))
    return out


def _powershell_quote(value: str) -> str:
    # PowerShell also closes a string on the typographic single quotes
    return "'" + re.sub("(['\u2018\u2019\u201a\u201b])", r"\1\1", value) + "'"


def render_invocable(
    inv: PluginInvocable,
    args: str,
    *,
    thread_id: str,
    effort: str,
    project_dir: Path | None,
    trusted: bool,
    inline: Callable[[str], str] | None = None,
) -> RenderedInvocable:
    from ziro.plugins.discovery import _strip_shell_blocks

    args = args.replace(_ESCAPED_DOLLAR, "").replace(_MARKER_CHAR, "")  # reserved characters, never user text
    text = inv.body.replace("\\$", _ESCAPED_DOLLAR)
    skill_dir = inv.skill_dir.as_posix() if inv.skill_dir is not None else ""
    local = {"CLAUDE_SKILL_DIR": skill_dir, "CLAUDE_SESSION_ID": thread_id, "CLAUDE_EFFORT": effort}

    shell = inv.frontmatter.shell
    names = inv.frontmatter.arguments
    parts = split_args(args)
    quote = _powershell_quote if shell == "powershell" else shlex.quote
    if not trusted:
        text = _strip_shell_blocks(text)

    def expand(piece: str, quoter: Callable[[str], str] | None, rejected: list[str]) -> str:
        def sub(match: re.Match[str]) -> str:
            token = match.group(0)
            value = local[match.group(1)] if match.group(1) in local else expand_plugin_vars(
                token, plugin_root=inv.plugin_root, plugin_id=inv.plugin_id, project_dir=project_dir,
                user_config=markdown_values(inv.plugin_id) if match.group(1).startswith("user_config.") else None,
                allow_sensitive=False)
            if value == token:
                return token
            if quoter is None:
                return value
            if inside_quote(piece, match.start(), posix=shell != "powershell"):
                rejected.append(token)
                return token
            return quoter(value).replace("$", _ESCAPED_DOLLAR)  # a path never becomes a placeholder
        return _VARS.sub(sub, piece)

    # split first: substituted argument text is never scanned for blocks
    pieces: list[tuple[bool, str]] = []
    position = 0
    for match in _BLOCK.finditer(text) if trusted else ():
        pieces.append((False, text[position:match.start()]))
        pieces.append((True, match.group(1).strip("\n") if match.group(1) is not None else match.group(2)))
        position = match.end()
    pieces.append((False, text[position:]))

    consumed = False
    commands: list[str] = []
    rendered: list[str] = []
    rejected: list[str] = []
    for is_block, piece in pieces:
        if is_block:
            command, used = _substitute(expand(piece, quote, rejected), args, parts, names=names, quote=quote, rejected=rejected, posix=shell != "powershell")
            if shell == "powershell":
                command = "pwsh -NoProfile -NonInteractive -Command " + shlex.quote(command)
            rendered.append(shell_marker(len(commands)))
            commands.append(command.replace(_ESCAPED_DOLLAR, "$"))
        else:
            substituted, used = _substitute(expand(piece, None, rejected), args, parts, names=names, quote=None)
            rendered.append(inline(substituted) if inline is not None else substituted)
        consumed = consumed or used
    result = "".join(rendered)
    if args.strip() and not consumed:
        result += f"\n\nARGUMENTS: {args}"
    notes = tuple(f"{token} inside quotes in a shell block was not substituted; use it unquoted" for token in dict.fromkeys(rejected))
    return RenderedInvocable(text=result.replace(_ESCAPED_DOLLAR, "$"), commands=tuple(commands), shell=shell, notes=notes)


def fill_shell_outputs(rendered: RenderedInvocable, outputs: Sequence[str]) -> str:
    def sub(match: re.Match[str]) -> str:
        i = int(match.group(1))
        # `\@` is never a reference: io/references._REF needs whitespace before `@`
        return outputs[i].rstrip("\n").replace("@", "\\@") if i < len(outputs) else match.group(0)

    # one pass: an output that contains another marker is never expanded again
    return _MARKERS.sub(sub, rendered.text)


def turn_overrides(inv: PluginInvocable) -> dict[str, object] | None:
    """D87: the model, effort and tool exclusions an inline ``#`` run applies to its whole turn."""
    fm = inv.frontmatter
    if fm.context != "inline":
        return None
    out: dict[str, object] = {}
    if (model := cc_model_to_token(fm.model)) is not None:
        out["model"] = model
    if (effort := cc_effort_to_ziro(fm.effort)) is not None:
        out["effort"] = effort
    if exclude := cc_to_ziro(fm.disallowed_tools):
        out["exclude_tools"] = list(exclude)
    return out or None


def component_detail_lines(plugin: Plugin) -> list[str]:
    """What ``/plugins info`` prints about skills, commands and agents beyond their names."""
    seg = _segment(plugin.id)
    lines: list[str] = []
    for kind in ("skill", "command"):
        for comp in plugin.components:
            if comp.kind != kind:
                continue
            try:
                fm = _frontmatter(comp)
                head, sep, _ = comp.name.rpartition(":")
                local = (fm.name or comp.name) if kind == "skill" else (f"{head}{sep}{fm.name}" if fm.name else comp.name)
                label = f"#{_unprefixed(local, seg).lower()}"
                if fm.allowed_tools:
                    mapped = ", ".join(cc_to_ziro(fm.allowed_tools)) or "nothing"
                    lines.append(printable_ascii(
                        f"{label}: allowed-tools {', '.join(fm.allowed_tools)} -> {mapped} "
                        "(recorded for consent, never auto-approved)"
                    ))
                if fm.context == "inline" and (fm.model or fm.effort or fm.disallowed_tools):
                    suffix = "; ignored when the model loads it" if kind == "skill" else ""
                    lines.append(f"{label}: model, effort and disallowed-tools apply to the turn it starts from #{suffix}")
                if fm.context == "fork":
                    lines.append(printable_ascii(
                        f"{label}: runs as a subagent ({fm.agent or 'generic child'}, background {str(fm.background).lower()})"))
                    if kind == "skill":
                        lines.append(f"{label}: context: fork applies only when run from #")
            except Exception:  # noqa: BLE001 - a bad component must not break /plugins info
                logger.debug("plugin detail lines skipped {} {}", comp.kind, printable_ascii(comp.name))
    for comp in plugin.components:
        if comp.kind != "agent":
            continue
        try:
            raw = comp.payload.get("frontmatter")
            agent = parse_agent_frontmatter(raw if isinstance(raw, dict) else {})
            agent_id = printable_ascii(f"{seg}:{comp.name}")
            granted = cc_to_ziro(agent.tools) if agent.tools is not None else None
            lines.append(printable_ascii(
                f"agent {agent_id}: tools {', '.join(granted) if granted is not None else 'inherited from parent'}, needs trust"))
            if granted is None or "shell:run_shell" in granted:
                lines.append(f"agent {agent_id}: {_SHELL_AGENT_LINE}")
        except Exception:  # noqa: BLE001
            logger.debug("plugin detail lines skipped agent {}", printable_ascii(comp.name))
    return lines
