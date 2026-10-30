"""D6 Claude Code tool names and inputs mapped to Ziro, fail closed."""

from collections.abc import Iterable, Mapping


CC_TOOL_MAP: dict[str, tuple[str, ...]] = {
    "Read": ("fs:read_file",),
    "NotebookRead": ("fs:read_file",),
    "Glob": ("fs:glob_files",),
    "LS": ("fs:glob_files",),
    "Grep": ("fs:grep",),
    "Write": ("fs_write:write_file",),
    "Edit": ("fs_write:edit_file",),
    "MultiEdit": ("fs_write:edit_file",),
    "NotebookEdit": (),
    "Bash": ("shell:run_shell",),
    "PowerShell": ("shell:run_shell",),
    "BashOutput": ("shell:read_shell",),
    "KillShell": ("shell:kill_shell",),
    "KillBash": ("shell:kill_shell",),
    "WebFetch": ("webfetch:web_fetch",),
    "WebSearch": ("websearch:web_search",),
    "Agent": ("subagent:*",),
    "Task": ("subagent:*",),
    "TodoWrite": ("tasks:write_todos", "tasks:update_todo"),
    "Skill": ("rag:search_skills", "rag:load_skill_ref"),
    "LSP": ("lsp:*",),
    "AskUserQuestion": (),
    "EnterPlanMode": (),
    "ExitPlanMode": (),
    "ScheduleWakeup": (),
    "Workflow": (),
}

ALWAYS_DROPPED: frozenset[str] = frozenset(
    {"AskUserQuestion", "EnterPlanMode", "ExitPlanMode", "ScheduleWakeup", "Workflow"}
)
LOCAL_NAMESPACES: frozenset[str] = frozenset(
    {"rag", "memory", "tasks", "fs", "fs_write", "handoff", "webfetch", "websearch",
     "clarify", "mode", "shell", "subagent", "lsp", "system"}
)
INHERIT_CORE: tuple[str, ...] = tuple(
    sorted({tool.split(":", 1)[0] + ":*" for tools in CC_TOOL_MAP.values() for tool in tools})
)

_ARGS: dict[str, tuple[str, dict[str, str]]] = {
    "fs:read_file": ("Read", {"path": "file_path", "offset": "offset", "limit": "limit"}),
    "fs:grep": ("Grep", {
        "pattern": "pattern", "path": "path", "glob": "glob", "output_mode": "output_mode",
        "case_insensitive": "-i",
    }),
    "fs:glob_files": ("Glob", {"pattern": "pattern", "path": "path"}),
    "fs_write:write_file": ("Write", {"path": "file_path", "content": "content"}),
    "fs_write:edit_file": ("Edit", {
        "path": "file_path", "old": "old_string", "new": "new_string", "count": "replace_all",
    }),
    "shell:run_shell": ("Bash", {"command": "command", "background": "run_in_background"}),
    "shell:read_shell": ("BashOutput", {"handle": "bash_id"}),
    "shell:kill_shell": ("KillShell", {"handle": "shell_id"}),
    "webfetch:web_fetch": ("WebFetch", {"url": "url"}),
    "websearch:web_search": ("WebSearch", {"query": "query"}),
    "subagent:spawn_subagent": ("Agent", {
        "agent_id": "subagent_type", "task": "prompt", "background": "run_in_background",
    }),
    "tasks:write_todos": ("TodoWrite", {"todos": "todos"}),
}


def _cc_base_name(name: str) -> str:
    return name.split("(", 1)[0]


def _mcp_to_ziro(name: str) -> str | None:
    if not name.startswith("mcp__"):
        return None
    body = name[5:]
    if body.startswith("plugin_"):
        plugin_body = body[7:]
        server, separator, tool = plugin_body.partition("__")
        if separator:
            plugin, separator, server = server.partition("_")
            if separator and plugin and server and tool:
                return f"{plugin}:{server}:{tool}"
        return None
    server, separator, tool = body.partition("__")
    if not server:
        return None
    if not separator:
        return f"{server}:*"
    return f"{server}:{tool}" if tool else None


def cc_to_ziro(names: Iterable[str]) -> list[str]:
    result: list[str] = []
    seen: set[str] = set()
    for raw_name in names:
        name = _cc_base_name(raw_name)
        mapped = _mcp_to_ziro(name) if name.startswith("mcp__") else None
        if mapped is None:
            mapped_names = () if name in ALWAYS_DROPPED else CC_TOOL_MAP.get(name, ())
        else:
            mapped_names = (mapped,)
        for ziro_name in mapped_names:
            if ziro_name not in seen:
                seen.add(ziro_name)
                result.append(ziro_name)
    return result


def _output_mode_to_cc(value: object) -> object:
    return "files_with_matches" if value == "files" else value


def _count_to_cc(value: object) -> object:
    return value <= 0 if isinstance(value, int) and not isinstance(value, bool) else value


def _output_mode_to_ziro(value: object) -> object:
    return "files" if value == "files_with_matches" else value


def _replace_all_to_count(value: object) -> object:
    return 1 if value is False else 0 if value is True else value


def cc_tool_input(ziro_name: str, args: Mapping[str, object]) -> dict[str, object]:
    table = _ARGS.get(ziro_name)
    if table is None:
        return dict(args)
    _, mapping = table
    result: dict[str, object] = {}
    for ziro_arg, value in args.items():
        cc_arg = mapping.get(ziro_arg)
        if cc_arg is None:
            continue
        if ziro_name == "fs:grep" and ziro_arg == "output_mode":
            value = _output_mode_to_cc(value)
        elif ziro_name == "fs_write:edit_file" and ziro_arg == "count":
            value = _count_to_cc(value)
        result[cc_arg] = value
    return result


def _first_ziro_for_cc(name: str) -> tuple[str, dict[str, str]] | None:
    base_name = _cc_base_name(name)
    for ziro_name, (cc_name, mapping) in _ARGS.items():
        if cc_name == base_name:
            return ziro_name, mapping
    return None


def ziro_replaced_args(cc_name: str) -> list[str] | None:
    """The Ziro argument names a Claude Code ``updatedInput`` for ``cc_name`` speaks for; ``None`` when it speaks
    for every argument (an unmapped or MCP tool). Ziro-only arguments are not part of the CC input."""
    table = _first_ziro_for_cc(cc_name)
    return None if table is None else list(table[1])


def ziro_tool_args(cc_name: str, tool_input: Mapping[str, object]) -> dict[str, object]:
    table = _first_ziro_for_cc(cc_name)
    if table is None:
        return dict(tool_input)
    ziro_name, mapping = table
    reverse = {cc_arg: ziro_arg for ziro_arg, cc_arg in mapping.items()}
    result: dict[str, object] = {}
    for cc_arg, value in tool_input.items():
        ziro_arg = reverse.get(cc_arg)
        if ziro_arg is None:
            continue
        if ziro_name == "fs:grep" and ziro_arg == "output_mode":
            value = _output_mode_to_ziro(value)
        elif ziro_name == "fs_write:edit_file" and ziro_arg == "count":
            value = _replace_all_to_count(value)
        result[ziro_arg] = value
    return result


def ziro_to_cc(name: str) -> str | None:
    for ziro_name, (cc_name, _) in _ARGS.items():
        if ziro_name == name:
            return cc_name
    if name in {"tasks:update_todo", "tasks:write_todos"}:
        return "TodoWrite"
    if name in {"rag:search_skills", "rag:load_skill_ref"}:
        return "Skill"
    if name in {"subagent:dispatch_subagents"}:
        return "Agent"
    if ":" not in name:
        return None
    parts = name.split(":")
    if len(parts) == 3:
        plugin, server, tool = parts
        if not plugin or not server or not tool:
            return None
        return f"mcp__plugin_{plugin}_{server}__{tool}"
    if len(parts) != 2:
        return None
    namespace, tool = parts
    if not namespace or not tool:
        return None
    if namespace in LOCAL_NAMESPACES:
        if namespace == "lsp":
            return "LSP"
        return None
    return f"mcp__{namespace}__{tool}"
