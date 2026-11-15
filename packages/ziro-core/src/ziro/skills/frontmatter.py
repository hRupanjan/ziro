"""The one YAML-frontmatter splitter (D86) for skills, commands and agents.

Stdlib, ``pydantic`` and ``yaml`` only: the skills loader and the plugin manifest both import it,
so it must not pull in ``ziro.sources``, ``ziro.plugins`` or langchain.
"""

from __future__ import annotations

import re
import shlex
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Literal, cast

import yaml
from pydantic import BaseModel, ConfigDict

from ziro.core.readonly import read_text_capped
from ziro.core.safe_yaml import safe_load


ShellKind = Literal["bash", "powershell"]
CC_COLORS: frozenset[str] = frozenset({"red", "blue", "green", "yellow", "purple", "orange", "pink", "cyan"})
UNSUPPORTED_AGENT_KEYS: tuple[str, ...] = ("isolation", "experimental")
# Claude Code's agent ``permissionMode`` values; ``resolve_child_mode`` maps them to ziro presets.
PERMISSION_MODES: frozenset[str] = frozenset(
    {"default", "manual", "plan", "dontAsk", "acceptEdits", "auto", "bypassPermissions"})
OPEN_STANDARD_NAME = re.compile(r"^[a-z0-9]+(-[a-z0-9]+)*$")


def split_frontmatter(text: str) -> tuple[dict[str, object], str]:
    """Split text into frontmatter and body, degrading malformed YAML to empty."""
    frontmatter: dict[str, object] = {}
    body = text

    stripped = text.lstrip()
    if stripped.startswith("---"):
        # Drop any leading blank lines the lstrip consumed, then split on fences.
        rest = stripped[3:]
        end = rest.find("\n---")
        if end != -1:
            fm_text = rest[:end]
            body = rest[end + 4:]  # skip the closing "\n---"
            # Trim a single trailing newline left after the closing fence line.
            if body.startswith("\n"):
                body = body[1:]
            try:
                loaded = safe_load(fm_text)
                if isinstance(loaded, dict) and all(isinstance(key, str) for key in loaded):
                    frontmatter = loaded
            except (yaml.YAMLError, ValueError, RecursionError):  # e.g. a date of month 13, YAML nested too deep
                frontmatter = {}

    return frontmatter, body.strip()


def read_frontmatter(path: Path) -> tuple[dict[str, object], str]:
    """``split_frontmatter`` of a file; an unreadable or non-UTF-8 file gives ``({}, "")``."""
    try:
        return split_frontmatter(read_text_capped(path))
    except (OSError, ValueError, RecursionError):  # ValueError: not UTF-8
        return {}, ""


def tool_list(value: object) -> tuple[str, ...] | None:
    """Parse an ``allowed-tools`` / ``tools`` value (string or YAML list); ``None`` stays ``None``.

    A string splits on commas and whitespace outside parentheses, so
    ``Bash(git add:*, git status)`` stays one entry.
    """
    if value is None:
        return None
    if isinstance(value, str):
        return tuple(re.findall(r"[^\s,(]+(?:\([^)]*\))?", value))
    if isinstance(value, list):
        return tuple(s for item in value if isinstance(item, str) and (s := item.strip()))
    return ()


def _text(value: object, default: str = "") -> str:
    if isinstance(value, (str, int, float)) and not isinstance(value, bool):
        return str(value).strip()
    return default


def _optional_text(value: object) -> str | None:
    result = _text(value)
    return result or None


def _bool(value: object, default: bool) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, str) and value.lower() in ("true", "false"):
        return value.lower() == "true"
    return default


def _hide_flag(value: object) -> bool:
    """A safety flag fails closed: only an explicit false (or nothing) leaves it off."""
    if isinstance(value, str):
        text = value.strip().lower()
        return bool(text) and text not in ("false", "no", "0", "off")
    return bool(value)


MIN_COMPACT_WINDOW = 8000  # below this the trigger math hits zero and compaction fires every call


def _positive_int(value: object) -> int | None:
    if isinstance(value, int) and not isinstance(value, bool) and value > 0:
        return value
    if isinstance(value, str) and re.fullmatch(r"[0-9]{1,18}", value):
        parsed = int(value)
        return parsed if parsed > 0 else None
    return None


def _strings(value: object, *, limit: int | None = None) -> tuple[str, ...]:
    if not isinstance(value, list):
        return ()
    values = tuple(item.strip() for item in value if isinstance(item, str) and item.strip())
    return values[:limit] if limit is not None else values


def _arguments(value: object) -> tuple[str, ...]:
    if isinstance(value, str):
        return tuple(value.split())
    return _strings(value)


def _hooks(value: object) -> dict[str, list[dict[str, object]]]:
    if not isinstance(value, dict):
        return {}
    return {
        key: item
        for key, item in value.items()
        if isinstance(key, str) and isinstance(item, list)
        and all(isinstance(entry, dict) for entry in item)
    }


def _metadata(value: object) -> dict[str, str]:
    if not isinstance(value, dict):
        return {}
    return {key: str(item) for key, item in value.items() if isinstance(key, str)}


class SkillFrontmatter(BaseModel):
    model_config = ConfigDict(frozen=True, extra="ignore")

    name: str | None = None
    description: str = ""
    license: str | None = None
    compatibility: str | None = None
    metadata: dict[str, str] = {}
    allowed_tools: tuple[str, ...] = ()
    when_to_use: str = ""
    argument_hint: str = ""
    arguments: tuple[str, ...] = ()
    disable_model_invocation: bool = False
    user_invocable: bool = True
    disallowed_tools: tuple[str, ...] = ()
    model: str | None = None
    effort: str | None = None
    context: Literal["inline", "fork"] = "inline"
    agent: str | None = None
    background: bool = True
    hooks: dict[str, list[dict[str, object]]] = {}
    shell: ShellKind = "bash"
    paths: tuple[str, ...] = ()

    def catalog_description(self) -> str:
        return (f"{self.description} {self.when_to_use}").strip()[:1536]


class AgentFrontmatter(BaseModel):
    model_config = ConfigDict(frozen=True, extra="ignore")

    name: str | None = None
    description: str = ""
    tools: tuple[str, ...] | None = None
    disallowed_tools: tuple[str, ...] = ()
    model: str | None = None
    effort: str | None = None
    max_turns: int | None = None
    skills: tuple[str, ...] = ()
    background: bool = False
    color: str | None = None
    omit_claude_md: bool = False
    auto_compact_window: int | None = None
    memory: Literal["user", "project", "local"] | None = None
    permission_mode: str | None = None
    hooks: dict[str, list[dict[str, object]]] = {}
    unsupported: tuple[str, ...] = ()


def parse_skill_frontmatter(fm: Mapping[str, object]) -> SkillFrontmatter:
    context = _text(fm.get("context"))
    shell = _text(fm.get("shell"))
    context_value = cast(Literal["inline", "fork"], context if context in ("inline", "fork") else "inline")
    shell_value = cast(ShellKind, shell if shell in ("bash", "powershell") else "bash")
    return SkillFrontmatter(
        name=_optional_text(fm.get("name")),
        description=_text(fm.get("description")),
        license=_optional_text(fm.get("license")),
        compatibility=_optional_text(fm.get("compatibility")),
        metadata=_metadata(fm.get("metadata")),
        allowed_tools=tool_list(fm.get("allowed-tools", fm.get("allowedTools"))) or (),
        when_to_use=_text(fm.get("when_to_use", fm.get("when-to-use"))),
        argument_hint=_text(fm.get("argument-hint", fm.get("argumentHint"))),
        arguments=_arguments(fm.get("arguments")),
        disable_model_invocation=_hide_flag(fm.get("disable-model-invocation")),
        user_invocable=_bool(fm.get("user-invocable"), True),
        disallowed_tools=tool_list(fm.get("disallowed-tools", fm.get("disallowedTools"))) or (),
        model=_optional_text(fm.get("model")),
        effort=_optional_text(fm.get("effort")),
        context=context_value,
        agent=_optional_text(fm.get("agent")),
        background=_bool(fm.get("background"), True),
        hooks=_hooks(fm.get("hooks")),
        shell=shell_value,
        paths=_strings(fm.get("paths")),
    )


def parse_agent_frontmatter(fm: Mapping[str, object]) -> AgentFrontmatter:
    window = _positive_int(fm.get("autoCompactWindow"))
    tools_value = fm.get("tools")
    tools: tuple[str, ...] | None = None if tools_value is None else (tool_list(tools_value) or ())
    memory = _text(fm.get("memory")).lower()
    memory_value = cast(Literal["user", "project", "local"] | None,
                        memory if memory in ("user", "project", "local") else None)
    mode = fm.get("permissionMode")
    return AgentFrontmatter(
        name=_optional_text(fm.get("name")),
        description=_text(fm.get("description")),
        tools=tools,
        disallowed_tools=tool_list(fm.get("disallowedTools", fm.get("disallowed-tools"))) or (),
        model=_optional_text(fm.get("model")),
        effort=_optional_text(fm.get("effort")),
        max_turns=_positive_int(fm.get("maxTurns")),
        skills=_strings(fm.get("skills"), limit=32),
        background=_bool(fm.get("background"), False),
        color=_text(fm.get("color")) if _text(fm.get("color")) in CC_COLORS else None,
        omit_claude_md=_bool(fm.get("omitClaudeMd"), False),
        auto_compact_window=window if window is not None and window >= MIN_COMPACT_WINDOW else None,
        memory=memory_value,
        permission_mode=mode if isinstance(mode, str) and mode in PERMISSION_MODES else None,
        hooks=_hooks(fm.get("hooks")),
        unsupported=tuple(key for key in UNSUPPORTED_AGENT_KEYS if key in fm),
    )


def validate_open_standard(fm: Mapping[str, object]) -> list[str]:
    warnings: list[str] = []
    raw_name = fm.get("name")
    name = raw_name if isinstance(raw_name, str) else None
    if not name:
        warnings.append("name is missing (the Agent Skills standard requires it)")
    else:
        if len(name) > 64 or len(name) < 1:
            warnings.append(f'name "{name}" must be 1 to 64 characters')
        if not OPEN_STANDARD_NAME.fullmatch(name):
            warnings.append(f'name "{name}" must use lowercase letters, digits and single hyphens, with no leading or trailing hyphen')
    description = fm.get("description")
    if not isinstance(description, str) or not description:
        warnings.append("description is missing (the Agent Skills standard requires it)")
    elif len(description) > 1024:
        warnings.append("description is longer than 1024 characters")
    if fm.get("license") is not None and not isinstance(fm["license"], str):
        warnings.append("license must be a string")
    compatibility = fm.get("compatibility")
    if compatibility is not None and (not isinstance(compatibility, str) or len(compatibility) > 500):
        warnings.append("compatibility must be a string of at most 500 characters")
    metadata = fm.get("metadata")
    if metadata is not None and (not isinstance(metadata, dict) or not all(
        isinstance(key, str) and isinstance(value, str) for key, value in metadata.items())):
        warnings.append("metadata must map strings to strings")
    return warnings


def split_args(args: str) -> list[str]:
    try:
        return shlex.split(args, posix=True)
    except ValueError:
        return [args] if args.strip() else []


def inside_quote(text: str, end: int, *, posix: bool = True) -> bool:
    """Whether ``text[:end]`` leaves a shell quote open (single, double; backslash escapes only for POSIX shells).

    shortcut: no heredocs, ``$'..'`` or backticks; a shell block using them just gets its placeholders left literal."""
    quote = ""
    i = 0
    while i < end:
        char = text[i]
        if quote == "'":
            quote = "" if char == "'" else quote
        elif posix and char == "\\":
            i += 1
        elif char in "\"'" and quote in ("", char):
            quote = "" if quote else char
        i += 1
    return bool(quote)


_PLACEHOLDER = re.compile(r"\\\$|\$ARGUMENTS\[(\d+)\]|\$ARGUMENTS(?![A-Za-z0-9_\[])|\$(\d+)|\$([A-Za-z_][A-Za-z0-9_]*)")


def _substitute(
    body: str,
    args: str,
    parts: Sequence[str],
    *,
    names: Sequence[str],
    quote: Callable[[str], str] | None,
    rejected: list[str] | None = None,
    posix: bool = True,
) -> tuple[str, bool]:
    """``rejected`` collects placeholders left as written because ``quote`` is set and they sit inside an open
    shell quote (there, the argument's own quoting would be defeated)."""
    consumed = False

    def replace(match: re.Match[str]) -> str:
        nonlocal consumed
        text = match.group(0)
        if text == r"\$":
            return "$"
        unknown_name = match.group(3) is not None and match.group(3) != "ARGUMENTS" and match.group(3) not in names
        if quote is not None and not unknown_name and inside_quote(body, match.start(), posix=posix):
            if rejected is not None:
                rejected.append(text)
            return text
        if text == "$ARGUMENTS":
            consumed = True
            return quote(args) if quote else args
        index: int | None = None
        if match.group(1) is not None or match.group(2) is not None:
            raw_index = match.group(1) or match.group(2)
            if len(raw_index) <= 18:
                index = int(raw_index)
        elif match.group(3) is not None:
            if match.group(3) == "ARGUMENTS":
                value = args
                consumed = True
                return quote(value) if quote else value
            if match.group(3) not in names:
                return match.group(0)
            index = names.index(match.group(3))
        value = parts[index] if index is not None and index < len(parts) else ""
        consumed = True
        return quote(value) if quote else value

    return _PLACEHOLDER.sub(replace, body), consumed


def substitute_arguments(body: str, args: str, *, names: Sequence[str]) -> str:
    parts = split_args(args)
    result, consumed = _substitute(body, args, parts, names=names, quote=None)
    if args.strip() and not consumed:
        result += f"\n\nARGUMENTS: {args}"
    return result
