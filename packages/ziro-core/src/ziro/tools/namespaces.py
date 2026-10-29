"""The namespaces built-in tools register under (no imports, so light modules can use it)."""

# Every namespace a built-in tool registers under, enabled or not: the one list the MCP
# reservation (tools/bootstrap.py), the trust checks (permissions/validate.py) and the hook
# tool names (plugins/tool_map.py) share. tests/test_reserved_namespaces.py checks it
# against every register call in the source.
BUILTIN_NAMESPACES: frozenset[str] = frozenset(
    {"rag", "memory", "tasks", "fs", "fs_write", "handoff", "webfetch", "websearch",
     "clarify", "mode", "shell", "subagent", "lsp", "system"}
)
