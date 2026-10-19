"""Claude Code hook matching, handler model and import notes (D42 to D49).

Pure and import-light: ``ziro.plugins.*`` is imported inside functions. Nothing here raises on
plugin-controlled input; a bad pattern or rule never matches and surfaces as an import note.
"""

from __future__ import annotations

import fnmatch
import re
from collections.abc import Mapping
from functools import lru_cache
from typing import TYPE_CHECKING

from ziro.hooks.models import CcHandler, HookContext, HookEvent, HookSpec

if TYPE_CHECKING:
    from ziro.plugins.models import Grant

__all__ = [
    "CC_EVENT_MAP", "CC_HANDLER_TYPES", "CcHandler", "cc_event_name", "cc_handler", "cc_hook_grants",
    "cc_hook_import_notes", "cc_hook_matches", "cc_matcher_note", "cc_tool_name", "effective_timeout",
    "if_rule_matches", "is_tool_failure", "match_cc_matcher", "parse_if_rule", "primary_argument",
]

_E = HookEvent
CC_EVENT_MAP: dict[str, HookEvent] = {
    "SessionStart": _E.session_start, "UserPromptSubmit": _E.pre_turn, "Stop": _E.post_turn,
    "PreToolUse": _E.pre_tool, "PostToolUse": _E.post_tool, "PostToolUseFailure": _E.post_tool,
    "PermissionRequest": _E.permission_request, "PreCompact": _E.pre_compact,
    "PostCompact": _E.post_compact, "SubagentStart": _E.subagent_start, "SubagentStop": _E.subagent_stop,
    "Notification": _E.notification, "SessionEnd": _E.session_end,
    # D78
    "Setup": _E.setup, "UserPromptExpansion": _E.prompt_expansion, "PermissionDenied": _E.permission_denied,
    "PostToolBatch": _E.post_tool_batch, "MessageDisplay": _E.message_display,
    "TaskCreated": _E.task_created, "TaskCompleted": _E.task_completed, "StopFailure": _E.stop_failure,
    "InstructionsLoaded": _E.instructions_loaded, "PreModelSwitch": _E.pre_model_switch,
    "PostModelSwitch": _E.post_model_switch,
}

_EVENT_NAME: dict[HookEvent, str] = {e: n for n, e in reversed(CC_EVENT_MAP.items())}  # first name wins

_ALL = frozenset({"command", "http", "mcp_tool", "prompt"})
_NO_PROMPT = frozenset({"command", "http", "mcp_tool"})
# D79: which handler types each event accepts.
CC_HANDLER_TYPES: dict[str, frozenset[str]] = {
    **{e: _ALL for e in (
        "PreToolUse", "PostToolUse", "PostToolUseFailure", "PostToolBatch", "PermissionDenied", "Stop",
        "SubagentStop", "TaskCreated", "TaskCompleted", "UserPromptSubmit", "UserPromptExpansion",
        "PermissionRequest")},
    **{e: _NO_PROMPT for e in (
        "Notification", "PreCompact", "PostCompact", "PreModelSwitch", "PostModelSwitch", "SessionEnd",
        "StopFailure", "SubagentStart", "InstructionsLoaded", "MessageDisplay")},
    "SessionStart": frozenset({"command", "mcp_tool"}),
    "Setup": frozenset({"command"}),
}

_SIMPLE_MATCHER = re.compile(r"[A-Za-z0-9_\- ,|]*")
_IF_RULE = re.compile(r"^\s*([A-Za-z0-9_]+)\s*(?:\((.*)\))?\s*$")
_PRIMARY_KEYS = ("command", "file_path", "path", "pattern", "url", "query", "notebook_path")
_MAX_PATTERN = 200
_MAX_VALUE = 256
_MAX_UNBOUNDED = 3
_MODEL_SUFFIX = re.compile(r"\[[^\]]*\]$")


def is_tool_failure(ctx: HookContext) -> bool:
    return bool(ctx.tool_error or getattr(ctx.tool_result, "status", None) == "error")


def cc_event_name(ctx: HookContext) -> str:
    if ctx.event is HookEvent.post_tool and is_tool_failure(ctx):
        return "PostToolUseFailure"
    return _EVENT_NAME.get(ctx.event, ctx.event.value)


_BRACE_QUANTIFIER = re.compile(r"\{(?=[\d,])\d*,?\d*\}")


def _quantifier_len(pattern: str, i: int) -> int:
    """Length of a repeat (``*``, ``+``, ``{n}``, ``{n,}``, ``{n,m}``; not ``?``) at ``i``, else 0."""
    if pattern[i] in "*+":
        return 1
    m = _BRACE_QUANTIFIER.match(pattern, i) if pattern[i] == "{" else None
    return len(m.group(0)) if m else 0


def _unsafe_pattern(pattern: str) -> bool:
    """Heuristic ReDoS guard: a repeated group holding a repeat or alternation, or too many repeats.

    shortcut: heuristic, not a full analysis (``(a|aa)+`` style overlap through a bounded group
    can slip past); upgrade to a linear-time engine if plugins start shipping hostile matchers.
    """
    risky = [False]  # per open group: contains a repeat or an alternation
    unbounded = 0
    i = 0
    while i < len(pattern):
        c = pattern[i]
        if c == "\\":
            i += 2
            continue
        if c == "[":  # skip a character class
            j = i + 1
            if j < len(pattern) and pattern[j] == "^":
                j += 1
            if j < len(pattern) and pattern[j] == "]":
                j += 1
            while j < len(pattern) and pattern[j] != "]":
                j += 2 if pattern[j] == "\\" else 1
            i = j + 1
            continue
        if c == "(":
            risky.append(False)
        elif c == "|":
            risky[-1] = True
        elif c == ")":
            inner = risky.pop() if len(risky) > 1 else False
            q = _quantifier_len(pattern, i + 1) if i + 1 < len(pattern) else 0
            if q and inner:
                return True
            risky[-1] = risky[-1] or inner or bool(q)
            unbounded += bool(q)
            i += 1 + q
            continue
        elif n := _quantifier_len(pattern, i):
            risky[-1] = True
            unbounded += 1
            i += n
            continue
        i += 1
    return unbounded > _MAX_UNBOUNDED


@lru_cache(maxsize=256)
def _compile_matcher(matcher: str) -> re.Pattern[str] | None:
    if len(matcher) > _MAX_PATTERN or _unsafe_pattern(matcher):
        return None
    try:
        return re.compile(matcher)
    except (re.error, RecursionError, OverflowError, ValueError):
        return None


def match_cc_matcher(matcher: str | None, value: str) -> bool:
    """D43: empty or ``*`` match all; letters, ``|`` and ``,`` lists are exact; else a regex search."""
    if matcher is None or matcher in ("", "*"):
        return True
    if _SIMPLE_MATCHER.fullmatch(matcher):
        return value in [p.strip() for p in re.split(r"[|,]", matcher)]
    pattern = _compile_matcher(matcher)
    return pattern is not None and len(value) <= _MAX_VALUE and pattern.search(value) is not None


def cc_matcher_note(matcher: object) -> str | None:
    """An import note for a matcher that can never match (invalid, too long or backtracking-prone)."""
    if not isinstance(matcher, str) or matcher in ("", "*") or _SIMPLE_MATCHER.fullmatch(matcher):
        return None
    if _compile_matcher(matcher) is not None:
        return None
    from ziro.plugins.text import printable_ascii

    return f"hook matcher {printable_ascii(matcher[:60])} is not usable in Ziro; the hook never matches"


def cc_tool_name(name: str | None, source: str | None = None) -> str | None:
    """D22: the Claude Code name of a Ziro tool, ``None`` when it has none."""
    if not name:
        return None
    if source == "mcp":
        parts = name.split(":")
        if not all(parts):
            return None
        if len(parts) == 2:
            return f"mcp__{parts[0]}__{parts[1]}"
        return f"mcp__plugin_{parts[0]}_{parts[1]}__{parts[2]}" if len(parts) == 3 else None
    from ziro.plugins.tool_map import ziro_to_cc

    mapped = ziro_to_cc(name)
    # a non-MCP tool never has an MCP name (ziro_to_cc guesses one for any unknown "ns:tool")
    return None if mapped is not None and mapped.startswith("mcp__") else mapped


def primary_argument(tool_input: Mapping[str, object]) -> str:
    for key in _PRIMARY_KEYS:
        if isinstance(value := tool_input.get(key), str):
            return value
    return next((v for v in tool_input.values() if isinstance(v, str)), "")


def parse_if_rule(rule: str) -> tuple[str, str | None] | None:
    if len(rule) > _MAX_PATTERN * 2 or not (m := _IF_RULE.match(rule)):
        return None
    return m.group(1), m.group(2)


def if_rule_matches(rule: str, cc_name: str, tool_input: Mapping[str, object]) -> bool:
    if not rule:
        return True
    if (parsed := parse_if_rule(rule)) is None:
        return False
    tool, glob = parsed
    return tool == cc_name and (glob is None or fnmatch.fnmatchcase(primary_argument(tool_input), glob))


def _str(value: object) -> str:
    return value if isinstance(value, str) else ""


def _str_list(value: object) -> list[str] | None:
    return [x for x in value if isinstance(x, str)] if isinstance(value, list) else None


def _hook_type(raw: Mapping[str, object]) -> str:
    kind = raw.get("type", "command")
    return kind if isinstance(kind, str) else ""


def cc_handler(event: str, raw: Mapping[str, object], *, plugin_root: str) -> CcHandler | None:
    """Build a handler from a hooks.json entry, ``None`` when Ziro cannot run it (see the import notes)."""
    kind = _hook_type(raw)
    if event not in CC_EVENT_MAP or kind not in CC_HANDLER_TYPES[event]:
        return None
    if_rule = raw.get("if", "")
    if if_rule and (not isinstance(if_rule, str) or parse_if_rule(if_rule) is None):
        return None
    timeout = raw.get("timeout")
    headers = raw.get("headers")
    tool_input = raw.get("input")
    shell = raw.get("shell")
    handler = CcHandler(
        cc_event=event,
        hook_type=kind,  # type: ignore[arg-type]  # narrowed by CC_HANDLER_TYPES above
        command=_str(raw.get("command")),
        args=_str_list(raw.get("args")),
        shell=shell if shell in ("bash", "powershell") else None,  # type: ignore[arg-type]
        timeout=float(timeout) if isinstance(timeout, (int, float)) and not isinstance(timeout, bool)
        and timeout > 0 else None,
        run_async=bool(raw.get("async") or raw.get("asyncRewake")),
        on_failure="block" if raw.get("onFailure") == "block" else "continue",
        status_message=_str(raw.get("statusMessage")),
        once=raw.get("once") is True,
        if_rule=if_rule if isinstance(if_rule, str) else "",
        url=_str(raw.get("url")),
        headers={k: v for k, v in headers.items() if isinstance(k, str) and isinstance(v, str)}
        if isinstance(headers, dict) else {},
        allowed_env_vars=_str_list(raw.get("allowedEnvVars")) or [],
        server=_str(raw.get("server")),
        tool=_str(raw.get("tool")),
        input={k: v for k, v in tool_input.items() if isinstance(k, str)} if isinstance(tool_input, dict) else {},
        prompt=_str(raw.get("prompt")),
        plugin_root=plugin_root,
    )
    required = {"command": handler.command, "http": handler.url, "prompt": handler.prompt,
                "mcp_tool": handler.server and handler.tool}
    return handler if required[kind] else None


def effective_timeout(h: CcHandler) -> float:
    """D49: the handler's own timeout, else 10 (MessageDisplay), 30 (prompt, UserPromptSubmit), 600."""
    if h.timeout is not None:
        return h.timeout
    if h.cc_event == "MessageDisplay":
        return 10.0
    if h.hook_type == "prompt" or h.cc_event == "UserPromptSubmit":
        return 30.0
    return 600.0


def cc_hook_import_notes(event: str, raw: Mapping[str, object]) -> list[str]:
    """Why a handler is skipped or degraded (Decision 4 wording); plugin strings are made printable."""
    from ziro.plugins.text import printable_ascii

    safe_event = printable_ascii(event[:60])
    if event not in CC_EVENT_MAP:
        return [f"hook event {safe_event} is not supported in Ziro"]
    kind = _hook_type(raw)
    if kind == "agent":
        return ["agent hooks are not run in Ziro; use a prompt hook for a model decision"]
    if kind in _ALL and kind not in CC_HANDLER_TYPES[event]:
        return [f"{kind} hooks are not supported on {event}"]
    if kind not in _ALL:
        return [f'hook type "{printable_ascii(str(raw.get("type"))[:60])}" is not supported in Ziro']
    notes: list[str] = []
    if raw.get("asyncRewake"):
        notes.append("asyncRewake is not supported in Ziro; the hook runs as async")
    rule = raw.get("if", "")
    if rule and (not isinstance(rule, str) or parse_if_rule(rule) is None):
        shown = printable_ascii(rule[:60] if isinstance(rule, str) else "")
        notes.append(f'hook "if" rule {shown} is not supported in Ziro; the hook is skipped')
    elif event == "Setup" and "CLAUDE_ENV_FILE" in f"{_str(raw.get('command'))} {_str_list(raw.get('args')) or ''}":
        notes.append("CLAUDE_ENV_FILE is not provided to Setup hooks in Ziro")
    return notes


def cc_hook_grants(raw: Mapping[str, object]) -> list[Grant]:
    from ziro.plugins.models import Grant

    if _hook_type(raw) == "http":
        return [Grant(kind="network", detail=_str(raw.get("url"))[:60])]
    detail = _str(raw.get("command")) or _str(raw.get("tool")) or _str(raw.get("prompt"))
    return [Grant(kind="shell_exec", detail=detail[:60])]


def _event_target(ctx: HookContext) -> str | None:
    """The string a non-tool event's matcher is tested against, ``None`` when the event ignores it."""
    data = ctx.event_data
    ev = ctx.event
    if ev is HookEvent.session_start:
        return str(data.get("source", "startup"))
    if ev in (HookEvent.pre_compact, HookEvent.post_compact):
        return str(data.get("trigger", "auto"))
    if ev in (HookEvent.subagent_start, HookEvent.subagent_stop):
        return ctx.tool_name or ""
    keys = {HookEvent.notification: "notification_type", HookEvent.setup: "trigger",
            HookEvent.prompt_expansion: "command_name", HookEvent.stop_failure: "error",
            HookEvent.instructions_loaded: "load_reason", HookEvent.pre_model_switch: "to_model",
            HookEvent.post_model_switch: "to_model"}
    if (key := keys.get(ev)) is None:
        return None
    value = str(data.get(key, ""))
    return _MODEL_SUFFIX.sub("", value) if key == "to_model" else value


def cc_hook_matches(spec: HookSpec, ctx: HookContext) -> bool:
    """Does this plugin hook apply to the event in ``ctx`` (matcher, failure split, ``if`` rule)?"""
    handler = spec.cc
    if ctx.event not in (HookEvent.pre_tool, HookEvent.post_tool, HookEvent.permission_request,
                         HookEvent.permission_denied):
        target = _event_target(ctx)
        return target is None or match_cc_matcher(spec.matcher, target)
    if handler is not None and ctx.event is HookEvent.post_tool:
        if (handler.cc_event == "PostToolUseFailure") != is_tool_failure(ctx):
            return False
    qualified = ctx.qualified_name or ctx.tool_name
    name = cc_tool_name(qualified, ctx.tool_source)
    if name is None:  # no Claude Code name: only a match-all matcher applies
        return spec.matcher in (None, "", "*") and not (handler and handler.if_rule)
    if not match_cc_matcher(spec.matcher, name):
        return False
    if handler is None or not handler.if_rule:
        return True
    from ziro.plugins.tool_map import cc_tool_input

    tool_input = cc_tool_input(qualified or "", ctx.tool_args or {}) if ctx.tool_source != "mcp" \
        else dict(ctx.tool_args or {})
    return if_rule_matches(handler.if_rule, name, tool_input)
